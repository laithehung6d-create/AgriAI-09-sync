"""Validate, seed, export or restore the versioned AgriAI research store."""
import argparse
import os
import re
import sqlite3
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from research09 import publish_research, read_head, restore_backup_zip
from sync09 import fetch_research_checkpoint
from trial_store import StorageError, SupabaseStore, create_store, photo_key


def validate_payload(payload, store=None):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        result = restore_backup_zip(root, payload)
        sources = {"observations": ("pre_image", "post_image"),
                   "photo_analyses": ("image_path", "annotated_image_path"),
                   "experiment_photos": ("image_path", "annotated_image_path")}
        with closing(sqlite3.connect(root / "agriai_demo.sqlite3")) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table, expected in sources.items():
                if table not in tables:
                    continue
                columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                for column in expected:
                    if column not in columns:
                        continue
                    for (name,) in db.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL"):
                        if not name.strip():
                            continue
                        target = (root / name).resolve()
                        if target.is_relative_to(root) and target.is_file():
                            continue
                        shared = re.fullmatch(r"uploads/shared/([0-9a-f]{64})\.(jpg|png|webp)", name)
                        if shared and store:
                            digest = shared[1]
                            if sha256(store.get_object(photo_key(digest))).hexdigest() == digest:
                                continue
                        raise ValueError(f"Missing or unsafe image reference in {table}.{column}. Restore all images before importing.")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "seed", "seed-checkpoint", "export", "restore"))
    parser.add_argument("source", help="ZIP path, output path for export, or checkpoint digest")
    parser.add_argument("--expected-revision", help="Required for explicitly restoring over a current head")
    args = parser.parse_args()
    try:
        if args.action == "validate":
            print(validate_payload(Path(args.source).read_bytes()))
            return
        store = create_store(os.environ.get, Path.cwd())
        if not isinstance(store, SupabaseStore):
            raise ValueError("Set AGRIAI_BACKEND=supabase for this operation.")
        current = read_head(store)
        if args.action == "export":
            if current is None:
                raise ValueError("No research head to export.")
            payload = fetch_research_checkpoint(store, current["digest"])
            with Path(args.source).open("xb") as file:
                file.write(payload)
            print(current)
            return
        if args.action in {"seed", "seed-checkpoint"} and current is not None:
            raise ValueError("Research head already exists. No records were overwritten.")
        if args.action == "restore" and (not current or args.expected_revision != current["revision"]):
            raise ValueError("Export the current head and pass its exact revision before restoring.")
        payload = (fetch_research_checkpoint(store, args.source) if args.action == "seed-checkpoint"
                   else Path(args.source).read_bytes())
        validate_payload(payload, store)
        print(publish_research(store, payload, current))
    except (StorageError, ValueError, OSError, sqlite3.Error, BadZipFile) as exc:
        parser.exit(1, f"Operation failed ({type(exc).__name__}): {exc}\n")


if __name__ == "__main__":
    main()
