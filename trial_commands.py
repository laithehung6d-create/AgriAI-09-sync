"""Operator commands for large backups, restores and Roboflow training exports."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from trial_features import VIETNAM, key_for, reviewed_set
from trial_store import KINDS, create_store, iterate_records, photo_key, record


FORMAT = "agriai07-trial-backup/1"
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def hash_file(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def dump(path, content):
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def backup(store, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    files = {}
    for kind in KINDS:
        metadata = destination / f"{kind}.jsonl"
        count = 0
        with metadata.open("w", encoding="utf-8") as output:
            for row in iterate_records(store, kind):
                if kind == "image":
                    photo_id = row["id"]
                    for thumbnail in (False, True):
                        key = photo_key(photo_id, thumbnail)
                        payload = store.get_object(key)
                        expected = row["body"].get("thumbnail_sha256") if thumbnail else photo_id
                        if expected and hashlib.sha256(payload).hexdigest() != expected:
                            raise ValueError("Ảnh trong kho không khớp mã kiểm tra.")
                        local_file = destination / key
                        local_file.parent.mkdir(parents=True, exist_ok=True)
                        local_file.write_bytes(payload)
                output.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                count += 1
        files[kind] = {"sha256": hash_file(metadata), "records": count}
    dump(destination / "manifest.json", {"format": FORMAT, "tables": files})
    return files


def read_records(path, kind):
    with path.open(encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            if (
                set(row) != {"id", "kind", "scope", "stamp", "photo_id", "body"}
                or row["kind"] != kind or not isinstance(row["body"], dict)
                or not isinstance(row["id"], str) or not re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{64}", row["id"])
                or any(not isinstance(row[key], str) for key in ("scope", "stamp", "photo_id"))
            ):
                raise ValueError(f"Dữ liệu bản sao không hợp lệ trong {kind}.jsonl.")
            yield row


def restore(store, source):
    source = Path(source)
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest["format"] != FORMAT or set(manifest["tables"]) != set(KINDS):
        raise ValueError("Thư mục sao lưu chưa hoàn tất hoặc sai định dạng.")
    # Verify the entire directory before modifying the target.
    for kind in KINDS:
        metadata = source / f"{kind}.jsonl"
        if hash_file(metadata) != manifest["tables"][kind]["sha256"]:
            raise ValueError(f"Tệp {kind}.jsonl đã thay đổi hoặc bị hỏng.")
        count = 0
        for row in read_records(metadata, kind):
            if kind == "image":
                photo_id = row["id"]
                image = source / photo_key(photo_id)
                thumbnail = source / photo_key(photo_id, True)
                if (
                    hash_file(image) != photo_id or image.stat().st_size != row["body"]["size"]
                    or row["body"]["mime"] not in EXTENSIONS or not thumbnail.is_file() or not thumbnail.stat().st_size
                    or (row["body"].get("thumbnail_sha256") and hash_file(thumbnail) != row["body"]["thumbnail_sha256"])
                ):
                    raise ValueError(f"Bản sao ảnh bị thiếu hoặc thay đổi: {photo_id}.")
            count += 1
        if count != manifest["tables"][kind]["records"]:
            raise ValueError(f"Số hồ sơ trong {kind}.jsonl không khớp manifest.")
    restored = {}
    for kind in KINDS:
        restored[kind] = 0
        for row in read_records(source / f"{kind}.jsonl", kind):
            existing = store.get(kind, row["id"])
            if kind == "image":
                photo_id = row["id"]
                for thumbnail in (False, True):
                    key = photo_key(photo_id, thumbnail)
                    if existing:
                        try:
                            store.get_object(key)
                            continue
                        except RuntimeError:
                            pass
                    store.put_object(key, (source / key).read_bytes(), "image/jpeg" if thumbnail else row["body"]["mime"])
            if existing:
                continue
            store.write(row)
            restored[kind] += 1
    return restored


def export_roboflow(store, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    train = destination / "train"
    train.mkdir()
    images, annotations = [], []
    from trial_store import image_bytes
    for index, review in enumerate(reviewed_set(store, "train"), start=1):
        photo_id = review["id"]
        name = photo_id + ".png"
        original, _ = image_bytes(store.get_object(photo_key(photo_id)))
        # Lossless export with the same EXIF orientation used for predictions and review.
        original.save(train / name, format="PNG")
        images.append({"id": index, "file_name": name, "width": original.width, "height": original.height})
        for box in review["body"]["boxes"]:
            width, height = box["x2"] - box["x1"], box["y2"] - box["y1"]
            annotations.append({
                "id": len(annotations) + 1, "image_id": index, "category_id": 1,
                "bbox": [box["x1"], box["y1"], width, height],
                "area": width * height, "iscrowd": 0,
            })
    dump(train / "_annotations.coco.json", {
        "images": images, "annotations": annotations, "categories": [{"id": 1, "name": "aphid"}],
    })
    return {"images": len(images), "boxes": len(annotations)}


def import_v07(store, source):
    """Read only the earliest 07 garden journal with an explicit operator action."""
    source = Path(source).resolve(strict=True)
    imported = 0
    with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='garden_observations'"
        ).fetchone()
        if not table:
            raise ValueError("Tệp nguồn không có nhật ký vườn của bản 07 trước đây.")
        for row in db.execute("SELECT * FROM garden_observations ORDER BY observed_at"):
            if store.get("observation", row["observation_id"]):
                continue
            when = datetime.fromisoformat(row["observed_at"])
            stamp = (when if when.tzinfo else when.replace(tzinfo=VIETNAM)).astimezone(timezone.utc).isoformat()
            plot_id = key_for(row["plot_name"].strip().casefold())
            plot = store.get("plot", plot_id)
            if not plot or plot["stamp"] < stamp:
                store.write(record("plot", plot_id, {"name": row["plot_name"]}, stamp=stamp), replace=True)
            store.write(record("observation", row["observation_id"], {
                "plot_name": row["plot_name"], "level": row["aphid_level"], "note": row["note"],
                "manual_count": None,
            }, stamp=stamp, scope=plot_id))
            imported += 1
    return {"observations": imported}


def copy_research_files(source, destination):
    hashes = {}
    for folder_name in ("uploads", "weights"):
        folder = source / folder_name
        if folder.is_symlink():
            raise ValueError("Thư mục sao lưu nghiên cứu cần là thư mục thông thường.")
        if folder.is_dir():
            for file in folder.rglob("*"):
                if file.is_symlink() or not file.is_file():
                    continue
                relative = file.relative_to(source)
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(file, target)
                hashes[relative.as_posix()] = hash_file(target)
    return hashes


def backup_research(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.is_relative_to(source / "uploads") or destination.is_relative_to(source / "weights"):
        raise ValueError("Chọn thư mục sao lưu ngoài kho ảnh và trọng số.")
    database = source / "agriai_demo.sqlite3"
    if not database.is_file():
        raise ValueError("Không tìm thấy cơ sở dữ liệu nghiên cứu.")
    destination.mkdir(parents=True, exist_ok=False)
    snapshot = destination / database.name
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db, closing(sqlite3.connect(snapshot)) as out:
        db.backup(out)
    hashes = copy_research_files(source, destination)
    dump(destination / "research-manifest.json", {
        "format": "agriai07-research-backup/1", "database_sha256": hash_file(snapshot),
        "files": len(hashes), "sha256_by_path": hashes,
    })
    return {"files": len(hashes)}


def restore_research(source, target):
    source, target = Path(source).resolve(), Path(target).resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ValueError("Đặt AGRIAI_DATA_DIR thành một thư mục trống để khôi phục nghiên cứu.")
    if target.is_relative_to(source):
        raise ValueError("Chọn thư mục khôi phục nằm ngoài thư mục sao lưu.")
    manifest = json.loads((source / "research-manifest.json").read_text(encoding="utf-8"))
    database = source / "agriai_demo.sqlite3"
    if manifest["format"] != "agriai07-research-backup/1" or hash_file(database) != manifest["database_sha256"]:
        raise ValueError("Bản sao nghiên cứu chưa hoàn tất hoặc cơ sở dữ liệu đã thay đổi.")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Bản sao cơ sở dữ liệu nghiên cứu không đọc được.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder) / "research"
        staged.mkdir()
        hashes = copy_research_files(source, staged)
        if len(hashes) != manifest["files"] or (
            "sha256_by_path" in manifest and hashes != manifest["sha256_by_path"]
        ):
            raise ValueError("Tệp trong bản sao không khớp manifest. Kiểm tra lại nguồn sao lưu.")
        snapshot = Path(shutil.copy2(database, staged / database.name))
        if hash_file(snapshot) != manifest["database_sha256"]:
            raise ValueError("Cơ sở dữ liệu đã thay đổi trong lúc khôi phục.")
        if target.exists():
            target.rmdir()  # Only remove an empty destination, including on a concurrent restore.
        staged.rename(target)
    return {"files": len(hashes)}


def main():
    parser = argparse.ArgumentParser(description="Sao lưu, khôi phục và xuất bộ huấn luyện AgriAI 07.")
    parser.add_argument("action", choices=(
        "backup", "restore", "export-roboflow", "import-v07", "backup-research", "restore-research",
    ))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    action = {
        "backup": backup, "restore": restore, "export-roboflow": export_roboflow, "import-v07": import_v07,
    }.get(args.action)
    try:
        app_root = Path(__file__).resolve().parent
        data_root = Path(os.environ.get("AGRIAI_DATA_DIR") or app_root).expanduser()
        if args.action == "backup-research":
            result = backup_research(data_root, args.directory)
        elif args.action == "restore-research":
            result = restore_research(args.directory, data_root)
        else:
            store = create_store(os.environ.get, app_root)
            result = action(store, args.directory)
    except (ValueError, RuntimeError, OSError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f"Thao tác chưa hoàn tất. {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
