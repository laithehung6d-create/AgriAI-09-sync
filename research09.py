"""Versioned research archive whose authoritative head lives in Supabase."""
import io
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from sync09 import fetch_research_checkpoint, save_research_checkpoint
from trial_store import StorageError, photo_key

HEAD_PATH = "rest/v1/agriai09_research_head"
HEAD_FILTER = {"id": "eq.1"}


def read_head(store):
    result = store.request("GET", HEAD_PATH, params={**HEAD_FILTER, "select": "revision,digest"})
    rows = store.rows(result)
    if not rows:
        return None
    if len(rows) != 1 or not all(re.fullmatch(pattern, str(rows[0].get(key, "")))
                                 for key, pattern in (("revision", r"[0-9a-f]{32}"), ("digest", r"[0-9a-f]{64}"))):
        raise StorageError("Supabase trả phiên bản nghiên cứu không hợp lệ.")
    return rows[0]


def publish_research(store, payload, expected, *, verified_chunks=()):
    if read_head(store) != expected:
        raise StorageError("Hồ sơ nghiên cứu đã đổi ở phiên khác. Hãy tải lại trước khi lưu.")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        entries = archive.infolist()
        if len(entries) > 5000 or sum(item.file_size for item in entries) > 250 * 1024 * 1024:
            raise ValueError("Kho nghiên cứu vượt giới hạn phục hồi của gói ZIP.")
    digest = hashlib.sha256(payload).hexdigest()
    if expected and digest == expected["digest"]:
        return expected
    save_research_checkpoint(store, payload, verified_chunks=verified_chunks)
    head = {"revision": uuid.uuid4().hex, "digest": digest}
    if expected is None:
        method = "POST"
        params = {"on_conflict": "id"}
        headers = {"Prefer": "resolution=ignore-duplicates,return=representation"}
        body = {"id": 1, **head}
    else:
        method = "PATCH"
        params = {**HEAD_FILTER, "revision": "eq." + expected["revision"]}
        headers = {"Prefer": "return=representation"}
        body = head
    try:
        rows = store.rows(store.request(method, HEAD_PATH, params=params, headers=headers, json=body))
        if len(rows) == 1 and all(rows[0].get(key) == value for key, value in head.items()):
            return head
    except StorageError:
        # A timeout can happen after the server committed the head.
        if read_head(store) == head:
            return head
        raise
    raise StorageError("Hồ sơ nghiên cứu đã đổi ở phiên khác. Thay đổi này chưa được lưu.")


def open_research(store, root, head, *, verified_chunks=None):
    if head is None:
        raise StorageError("Chưa nhập bản nghiên cứu ban đầu vào Supabase.")
    payload = fetch_research_checkpoint(store, head["digest"])
    result = restore_backup_zip(root, payload)
    if verified_chunks is not None:
        block_size = 5 * 1024 * 1024
        verified_chunks.update(hashlib.sha256(payload[i:i+block_size]).hexdigest()
                               for i in range(0, len(payload), block_size))
    return result


def backup_zip_bytes(root, *, shared_store=None) -> bytes:
    DATA_DIR = Path(root)
    DB_PATH = DATA_DIR / 'agriai_demo.sqlite3'
    UPLOAD_DIR, WEIGHTS_DIR = DATA_DIR / 'uploads', DATA_DIR / 'weights'
    output = io.BytesIO()
    with tempfile.TemporaryDirectory() as temp_dir:
        snapshot = Path(temp_dir) / "agriai_demo.sqlite3"
        if DB_PATH.exists():
            src = sqlite3.connect(DB_PATH)
            dst = sqlite3.connect(snapshot)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        manifest = {"format": "AgriAI-backup", "backup_version": 2,
                    "includes": ["agriai_demo.sqlite3", "uploads/", "weights/"]}
        if shared_store is None:
            manifest["created_at"] = datetime.now().isoformat(timespec="seconds")
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            def write_deterministic(name, content):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                zf.writestr(info, content)

            for folder in (UPLOAD_DIR, WEIGHTS_DIR):
                for file_path in sorted(folder.rglob("*")):
                    if not file_path.is_file() or file_path.is_symlink():
                        continue
                    name = file_path.relative_to(DATA_DIR).as_posix()
                    shared = re.fullmatch(r"uploads/shared/([a-f0-9]{64})\.(jpg|png|webp)", name)
                    if shared_store is None:
                        write_deterministic(name, file_path.read_bytes())
                        continue
                    content = file_path.read_bytes()
                    if shared and hashlib.sha256(content).hexdigest() == shared[1]:
                        try:
                            if shared_store.get_object(photo_key(shared[1])) == content:
                                continue
                        except StorageError:
                            pass  # Keep the complete local copy when the remote copy is unverified.
                    write_deterministic(name, content)
            write_deterministic("manifest.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True))
            if snapshot.exists():
                write_deterministic("agriai_demo.sqlite3", snapshot.read_bytes())
    return output.getvalue()


def restore_backup_zip(root, zip_payload: bytes) -> dict:
    """Khôi phục trọn gói ZIP. Chỉ chấp nhận DB, uploads và weights; chặn ZIP path traversal."""
    DATA_DIR = Path(root)
    DB_PATH = DATA_DIR / 'agriai_demo.sqlite3'
    max_uncompressed = 250 * 1024 * 1024
    max_entries = 5000
    staging = DATA_DIR / f".agriai_restore_{uuid.uuid4().hex}"
    rollback = staging / "rollback"
    extracted = staging / "new"
    staging.mkdir(parents=True, exist_ok=False)
    extracted.mkdir()
    rollback.mkdir()
    try:
        with zipfile.ZipFile(io.BytesIO(zip_payload), "r") as zf:
            infos = [info for info in zf.infolist() if not info.is_dir()]
            if len({info.filename.replace(chr(92), "/") for info in infos}) != len(infos):
                raise ValueError("Gói ZIP có đường dẫn trùng.")
            if not infos or len(infos) > max_entries:
                raise ValueError("Gói ZIP rỗng hoặc chứa quá nhiều tệp.")
            if sum(info.file_size for info in infos) > max_uncompressed:
                raise ValueError("Gói sao lưu vượt giới hạn giải nén 250 MB.")
            for info in infos:
                raw_name = info.filename.replace("\\", "/")
                relative = PurePosixPath(raw_name)
                if relative.is_absolute() or ".." in relative.parts or ":" in raw_name:
                    raise ValueError("Gói ZIP có đường dẫn không an toàn.")
                if raw_name != "agriai_demo.sqlite3" and raw_name != "manifest.json" and not raw_name.startswith(("uploads/", "weights/")):
                    raise ValueError(f"Gói ZIP có tệp ngoài phạm vi cho phép: {raw_name}")
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    raise ValueError("Không chấp nhận liên kết tượng trưng trong gói ZIP.")
                target = (extracted / Path(*relative.parts)).resolve()
                target.relative_to(extracted.resolve())
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as source, target.open("wb") as destination:
                    shutil.copyfileobj(source, destination)

        staged_db = extracted / "agriai_demo.sqlite3"
        if not staged_db.exists():
            raise ValueError("Không tìm thấy agriai_demo.sqlite3 trong gói sao lưu.")
        check = sqlite3.connect(staged_db)
        try:
            integrity = check.execute("PRAGMA quick_check").fetchone()[0]
            foreign_error = check.execute("PRAGMA foreign_key_check").fetchone()
            tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            check.close()
        if integrity != "ok" or foreign_error or "observations" not in tables:
            raise ValueError("Cơ sở dữ liệu trong ZIP không hợp lệ hoặc không phải bản sao lưu AgriAI.")

        # Sao chép trạng thái hiện tại để có thể quay lui nếu thao tác chép thất bại.
        if DB_PATH.exists():
            shutil.copy2(DB_PATH, rollback / "agriai_demo.sqlite3")
        for folder_name in ("uploads", "weights"):
            live_folder = DATA_DIR / folder_name
            if live_folder.exists():
                shutil.copytree(live_folder, rollback / folder_name)

        try:
            temp_db = DATA_DIR / f".agriai_db_restore_{uuid.uuid4().hex}.sqlite3"
            shutil.copy2(staged_db, temp_db)
            os.replace(temp_db, DB_PATH)
            for folder_name in ("uploads", "weights"):
                live_folder = DATA_DIR / folder_name
                staged_folder = extracted / folder_name
                if live_folder.exists():
                    shutil.rmtree(live_folder)
                if staged_folder.exists():
                    shutil.copytree(staged_folder, live_folder)
                else:
                    live_folder.mkdir(parents=True, exist_ok=True)
        except Exception:
            # Khôi phục dữ liệu cũ nếu không thể thay toàn bộ gói.
            old_db = rollback / "agriai_demo.sqlite3"
            if old_db.exists():
                shutil.copy2(old_db, DB_PATH)
            for folder_name in ("uploads", "weights"):
                live_folder = DATA_DIR / folder_name
                old_folder = rollback / folder_name
                if live_folder.exists():
                    shutil.rmtree(live_folder)
                if old_folder.exists():
                    shutil.copytree(old_folder, live_folder)
                else:
                    live_folder.mkdir(parents=True, exist_ok=True)
            raise

        return {"database_tables": len(tables), "restored_files": sum(1 for _ in extracted.rglob("*") if _.is_file())}
    finally:
        shutil.rmtree(staging, ignore_errors=True)
