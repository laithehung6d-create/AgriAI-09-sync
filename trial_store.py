"""Persistent trial records and content-addressed original photos."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests
from PIL import Image, ImageOps, ImageFilter, ImageStat, UnidentifiedImageError


LEVELS = ("Không thấy rệp", "Ít rệp", "Vừa", "Nhiều rệp")
KINDS = ("image", "plot", "observation", "run", "plant", "photo_assignment", "review", "review_queue", "approval")
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_PIXELS = 30_000_000
IMAGE_MIMES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
RECORD_TABLE = "agriai07_records"


class StorageError(RuntimeError):
    pass


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def record(kind, record_id, body, *, scope="", photo_id="", stamp=None):
    return {
        "kind": kind,
        "id": record_id,
        "scope": scope,
        "photo_id": photo_id,
        "stamp": stamp or utc_now(),
        "body": body,
    }


def photo_key(photo_id, thumbnail=False):
    if not re.fullmatch(r"[0-9a-f]{64}", photo_id):
        raise ValueError("Mã ảnh không hợp lệ.")
    return f"thumbs/{photo_id}.jpg" if thumbnail else f"originals/{photo_id}"


def image_bytes(payload):
    if not payload or len(payload) > MAX_IMAGE_BYTES:
        raise ValueError("Chọn ảnh có dung lượng tối đa 15 MiB.")
    try:
        with Image.open(io.BytesIO(payload)) as raw:
            mime = IMAGE_MIMES.get(raw.format)
            if not mime or raw.width * raw.height > MAX_IMAGE_PIXELS:
                raise ValueError("Chọn ảnh JPG, PNG hoặc WEBP, tối đa 30 megapixel.")
            image = ImageOps.exif_transpose(raw).convert("RGB")
            image.load()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError("Không mở được ảnh đã chọn.") from exc
    return image, mime


def quality_metrics(image):
    """Preview-only heuristics; not a validated blur or leaf detector."""
    grey = image.convert("L")
    grey.thumbnail((256, 256), Image.Resampling.LANCZOS)
    brightness = ImageStat.Stat(grey).mean[0]
    edges = grey.filter(ImageFilter.FIND_EDGES)
    if min(edges.size) > 4:
        edges = edges.crop((2, 2, edges.width - 2, edges.height - 2))
    edge_sd = ImageStat.Stat(edges).stddev[0]
    pixels = grey.resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    bits = ''.join('1' if pixels[y*9+x] > pixels[y*9+x+1] else '0' for y in range(8) for x in range(8))
    return {"brightness": round(brightness, 2), "edge_sd": round(edge_sd, 2), "dhash": f"{int(bits, 2):016x}"}


def save_photo(store, payload):
    photo_id = hashlib.sha256(payload).hexdigest()
    existing = store.get("image", photo_id)
    if existing:
        return existing
    image, mime = image_bytes(payload)
    width, height = image.size
    quality = quality_metrics(image)
    image.thumbnail((400, 400), Image.Resampling.LANCZOS)
    thumb = io.BytesIO()
    image.save(thumb, format="JPEG", quality=82, optimize=True)
    thumbnail = thumb.getvalue()
    store.put_object(photo_key(photo_id), payload, mime)
    store.put_object(photo_key(photo_id, True), thumbnail, "image/jpeg")
    metadata = record(
        "image", photo_id, {
            "width": width, "height": height, "mime": mime, "size": len(payload),
            "thumbnail_sha256": hashlib.sha256(thumbnail).hexdigest(), "quality09": quality,
        }
    )
    store.write(metadata)
    return store.get("image", photo_id) or metadata


class SQLiteStore:
    label = "SQLite và thư mục ảnh"

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "records.sqlite3"
        with closing(self.connect()) as db, db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS agriai07_records (
                    kind TEXT NOT NULL, id TEXT NOT NULL, scope TEXT NOT NULL,
                    photo_id TEXT NOT NULL, stamp TEXT NOT NULL, body TEXT NOT NULL,
                    PRIMARY KEY (kind, id)
                );
                CREATE INDEX IF NOT EXISTS records_scope
                    ON agriai07_records(kind, scope, stamp DESC, id DESC);
                CREATE INDEX IF NOT EXISTS records_photo
                    ON agriai07_records(kind, photo_id, stamp DESC, id DESC);
                CREATE INDEX IF NOT EXISTS records_chronology
                    ON agriai07_records(kind, stamp DESC, id DESC);
                """
            )

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def decode(row):
        return {**dict(row), "body": json.loads(row["body"])}

    def get(self, kind, record_id):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM agriai07_records WHERE kind=? AND id=?", (kind, record_id)
            ).fetchone()
        return self.decode(row) if row else None

    def get_many(self, kind, ids):
        ids = list(dict.fromkeys(ids))
        out = {}
        with closing(self.connect()) as db:
            for start in range(0, len(ids), 100):
                chunk = ids[start:start+100]
                marks = ",".join("?" for _ in chunk)
                rows = db.execute(f"SELECT * FROM agriai07_records WHERE kind=? AND id IN ({marks})", (kind,*chunk))
                out.update((row["id"], self.decode(row)) for row in rows)
        return out

    def list(self, kind, *, scope=None, photo_id=None, limit=25, offset=0, after_id=None):
        filters, values = ["kind=?"], [kind]
        if scope is not None:
            filters.append("scope=?")
            values.append(scope)
        if photo_id is not None:
            filters.append("photo_id=?")
            values.append(photo_id)
        if after_id is not None:
            filters.append("id>?")
            values.append(after_id)
        order = "id" if after_id is not None else "stamp DESC, id DESC"
        where = " AND ".join(filters)
        with closing(self.connect()) as db:
            rows = db.execute(
                f"SELECT * FROM agriai07_records WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                (*values, limit, offset),
            ).fetchall()
        return [self.decode(row) for row in rows]

    def write(self, row, *, replace=False):
        conflict = (
            "DO UPDATE SET scope=excluded.scope, photo_id=excluded.photo_id, "
            "stamp=excluded.stamp, body=excluded.body" if replace else "DO NOTHING"
        )
        with closing(self.connect()) as db, db:
            db.execute(
                f"""
                INSERT INTO agriai07_records (kind,id,scope,photo_id,stamp,body)
                VALUES (?,?,?,?,?,?) ON CONFLICT (kind,id) {conflict}
                """,
                (
                    row["kind"], row["id"], row["scope"], row["photo_id"], row["stamp"],
                    json.dumps(row["body"], ensure_ascii=False, allow_nan=False),
                ),
            )

    def put_object(self, key, payload, mime):
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            return
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
                temporary = Path(temp.name)
                temp.write(payload)
                temp.flush()
                os.fsync(temp.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def get_object(self, key):
        try:
            return (self.root / key).read_bytes()
        except OSError as exc:
            raise StorageError("Không đọc được ảnh đã lưu.") from exc


class SupabaseStore:
    label = "Supabase và kho ảnh riêng tư"

    def __init__(self, url, secret, bucket, session=None):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.path not in ("", "/")
            or parsed.username or parsed.password or parsed.query or parsed.fragment
        ):
            raise StorageError("SUPABASE_URL phải là địa chỉ HTTPS gốc của dự án.")
        if not secret or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", bucket):
            raise StorageError("Kiểm tra khóa máy chủ và tên kho ảnh Supabase.")
        self.url = url.rstrip("/")
        self.bucket = bucket
        self.session = session or requests.Session()
        self.headers = {"apikey": secret}
        if secret.startswith("eyJ"):
            self.headers["Authorization"] = f"Bearer {secret}"

    def request(self, method, path, *, headers=None, allowed=(), **kwargs):
        try:
            response = self.session.request(
                method, f"{self.url}/{path}",
                headers={**self.headers, **(headers or {})}, timeout=(5, 25), allow_redirects=False,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise StorageError("Mất kết nối với Supabase. Kiểm tra đường truyền và thử lại.") from exc
        if not 200 <= response.status_code < 300 and response.status_code not in allowed:
            raise StorageError(f"Supabase trả mã {response.status_code}. Kiểm tra cấu hình máy chủ.")
        return response

    def check_connection(self):
        self.list("image", limit=1)
        self.request("GET", f"storage/v1/bucket/{quote(self.bucket, safe='')}")

    @staticmethod
    def rows(response):
        try:
            rows = response.json()
        except ValueError as exc:
            raise StorageError("Supabase trả dữ liệu bảng không hợp lệ.") from exc
        if not isinstance(rows, list):
            raise StorageError("Supabase trả dữ liệu bảng không hợp lệ.")
        return rows

    def get(self, kind, record_id):
        rows = self.rows(self.request(
            "GET", f"rest/v1/{RECORD_TABLE}",
            params={"kind": f"eq.{kind}", "id": f"eq.{record_id}", "limit": 1},
        ))
        return rows[0] if rows else None

    def get_many(self, kind, ids):
        ids = list(dict.fromkeys(ids))
        out = {}
        if any(not re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{64}", i) for i in ids):
            raise ValueError("Mã hồ sơ không hợp lệ.")
        for start in range(0, len(ids), 30):
            chunk = ids[start:start+30]
            rows = self.rows(self.request("GET", f"rest/v1/{RECORD_TABLE}", params={
                "kind": f"eq.{kind}", "id": "in.("+",".join(chunk)+")", "limit": len(chunk),
            }))
            out.update((row["id"], row) for row in rows)
        return out

    def list(self, kind, *, scope=None, photo_id=None, limit=25, offset=0, after_id=None):
        params = {"kind": f"eq.{kind}", "limit": limit, "offset": offset, "order": "stamp.desc,id.desc"}
        if scope is not None:
            params["scope"] = f"eq.{scope}"
        if photo_id is not None:
            params["photo_id"] = f"eq.{photo_id}"
        if after_id is not None:
            params.update({"id": f"gt.{after_id}", "order": "id.asc"})
        return self.rows(self.request("GET", f"rest/v1/{RECORD_TABLE}", params=params))

    def write(self, row, *, replace=False):
        resolution = "merge-duplicates" if replace else "ignore-duplicates"
        self.request(
            "POST", f"rest/v1/{RECORD_TABLE}", params={"on_conflict": "kind,id"},
            headers={"Prefer": f"resolution={resolution},return=minimal"}, json=row,
        )

    def replace_observation_if_current(self, original, updated):
        old_revision = original["body"].get("_write_revision")
        revision = uuid.uuid4().hex
        selector = f"eq.{old_revision}" if old_revision else "is.null"
        body = {**updated["body"], "_write_revision": revision}
        response = self.request(
            "PATCH", f"rest/v1/{RECORD_TABLE}",
            params={"kind": "eq.observation", "id": f"eq.{original['id']}",
                    "body->>_write_revision": selector, "select": "id"},
            headers={"Prefer": "return=representation"}, json={"body": body},
        )
        if len(self.rows(response)) != 1:
            raise StorageError("Lượt khảo sát đã đổi ở phiên khác. Tải lại trước khi lưu.")
        return {**updated, "body": body}

    def put_object(self, key, payload, mime):
        path = f"storage/v1/object/{self.bucket}/{quote(key, safe='/')}"
        result = self.request(
            "POST", path, headers={"Content-Type": mime, "x-upsert": "false"},
            data=payload, allowed=(400, 409),
        )
        if result.status_code in (400, 409) and self.get_object(key) != payload:
            raise StorageError("Đối tượng có sẵn trong kho ảnh khác với dữ liệu cần lưu.")

    def get_object(self, key):
        path = f"storage/v1/object/authenticated/{self.bucket}/{quote(key, safe='/')}"
        return self.request("GET", path).content


def create_store(get_setting, default_directory):
    mode = (get_setting("AGRIAI_BACKEND") or "local").lower()
    if mode == "local":
        root = Path(get_setting("AGRIAI_DATA_DIR") or default_directory).expanduser()
        return SQLiteStore(root / "agriai07_trial")
    if mode == "supabase":
        return SupabaseStore(
            get_setting("SUPABASE_URL") or "",
            get_setting("SUPABASE_SECRET_KEY") or get_setting("SUPABASE_SERVICE_ROLE_KEY") or "",
            get_setting("SUPABASE_BUCKET") or "agriai07-private",
        )
    raise StorageError("AGRIAI_BACKEND cần đặt thành local hoặc supabase.")


def iterate_records(store, kind):
    after = ""
    while rows := store.list(kind, after_id=after, limit=100):
        yield from rows
        after = rows[-1]["id"]
