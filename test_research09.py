
import hashlib
import io
import zipfile
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from migrations.research_v1 import validate_payload
from research09 import backup_zip_bytes, open_research, publish_research, read_head
from trial_store import StorageError, SupabaseStore


class ResearchPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.remote = {"head": None, "objects": {}}
        self.first, self.second = self.client(), self.client()

    def client(self):
        return SupabaseStore("https://test.example", "test-only", "agriai07-private",
                             session=SimpleNamespace(request=self.request))

    def request(self, method, url, **kw):
        def response(status, data=None, content=b""):
            return SimpleNamespace(status_code=status, json=lambda: data, content=content)
        if url.endswith("/rest/v1/agriai07_records"):
            self.assertEqual(method, "GET")
            return response(200, [])
        if url.endswith("/rest/v1/agriai09_research_head"):
            head = self.remote["head"]
            if method == "GET":
                return response(200, [{k:v for k,v in head.items() if k != "id"}] if head else [])
            if method == "POST" and head is not None:
                return response(201, [])
            if method == "PATCH" and kw["params"]["revision"] != "eq." + head["revision"]:
                return response(200, [])
            self.remote["head"] = {**(head or {}), **kw["json"]}
            return response(201 if method == "POST" else 200, [self.remote["head"]])
        key = url.split("/agriai07-private/", 1)[1]
        if method == "POST":
            if key in self.remote["objects"]:
                return response(409)
            self.remote["objects"][key] = kw["data"]
            return response(200)
        return response(200, content=self.remote["objects"][key]) if key in self.remote["objects"] else response(404)

    def fixture(self):
        folder = self.root / "local"
        (folder / "uploads").mkdir(parents=True)
        (folder / "uploads" / "image.png").write_bytes(b"original")
        with closing(sqlite3.connect(folder / "agriai_demo.sqlite3")) as db:
            db.executescript("""
                CREATE TABLE observations(id TEXT PRIMARY KEY);
                CREATE TABLE experiment_groups(group_id TEXT PRIMARY KEY);
                CREATE TABLE experiment_photos(id TEXT PRIMARY KEY, group_id TEXT REFERENCES experiment_groups,
                                               image_path TEXT, manual_count INTEGER, ai_count INTEGER);
                CREATE TABLE experiment_formulation_costs(group_id TEXT PRIMARY KEY REFERENCES experiment_groups, payload TEXT);
                INSERT INTO observations VALUES ('historic');
                INSERT INTO experiment_groups VALUES ('stable-group');
                INSERT INTO experiment_photos VALUES ('stable-photo','stable-group','uploads/image.png',0,5);
                INSERT INTO experiment_formulation_costs VALUES ('stable-group','original');
            """)
        return folder

    def test_migration_then_write_and_restart_preserve_research(self):
        local = self.fixture()
        payload = backup_zip_bytes(local)
        self.assertEqual(validate_payload(payload)["database_tables"], 4)
        head = publish_research(self.first, payload, None)
        work = self.root / "worker"
        work.mkdir()
        open_research(self.second, work, read_head(self.second))
        with closing(sqlite3.connect(work / "agriai_demo.sqlite3")) as db, db:
            db.execute("UPDATE experiment_formulation_costs SET payload='changed'")
        changed = publish_research(self.second, backup_zip_bytes(work), head)
        with self.assertRaisesRegex(StorageError, "phiên khác"):
            publish_research(self.first, payload, head)
        with self.assertRaises(StorageError):
            publish_research(self.first, payload, None)
        restarted = self.root / "restarted"
        restarted.mkdir()
        self.assertEqual(read_head(self.client()), changed)
        open_research(self.client(), restarted, changed)
        self.assertEqual((restarted / "uploads" / "image.png").read_bytes(), b"original")
        with closing(sqlite3.connect(restarted / "agriai_demo.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT * FROM experiment_formulation_costs").fetchone(), ("stable-group", "changed"))
            self.assertEqual(db.execute("SELECT id,manual_count,ai_count FROM experiment_photos").fetchone(), ("stable-photo", 0, 5))
            self.assertEqual(db.execute("SELECT * FROM observations").fetchone(), ("historic",))

    def test_missing_archive_or_file_fails_closed(self):
        local = self.fixture()
        payload = backup_zip_bytes(local)
        (local / "uploads" / "image.png").unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            validate_payload(backup_zip_bytes(local))
        with self.assertRaises(StorageError):
            open_research(self.first, local, None)
        head = publish_research(self.first, payload, None)
        self.remote["objects"].clear()
        with self.assertRaises(StorageError):
            open_research(self.second, local, head)


    def test_app_supabase_mode_requires_seed_and_ignores_local_research(self):
        from streamlit.testing.v1 import AppTest

        local = self.fixture()
        first_app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=25)
        first_app.session_state["trial_access_fingerprint"] = hashlib.sha256(b"test").hexdigest()
        env = {"AGRIAI_BACKEND": "supabase", "AGRIAI_ACCESS_CODE": "test", "AGRIAI_DATA_DIR": str(local)}
        with patch.dict(os.environ, env), patch("trial_store.create_store", return_value=self.first):
            first_app.run()
            self.assertTrue(any("Chưa nhập bản nghiên cứu" in item.value for item in first_app.warning))
            self.assertTrue(first_app.sidebar.radio)
            self.assertTrue(any("Theo dõi vườn" in title.value for title in first_app.subheader))
            first_app.sidebar.radio(key="main_page").set_value("Quản lý thí nghiệm").run()
            self.assertFalse(first_app.exception)
            self.assertTrue(any("tạm khóa" in item.value for item in first_app.warning))
        with closing(sqlite3.connect(local / "agriai_demo.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT * FROM observations").fetchone(), ("historic",))

        # Seed a valid full schema from the app's normal local initialization.
        scratch = self.root / "complete"
        with patch.dict(os.environ, {"AGRIAI_BACKEND": "local", "AGRIAI_ACCESS_CODE": "", "AGRIAI_DATA_DIR": str(scratch)}):
            local_app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=25).run()
            self.assertFalse(local_app.exception)
        head = publish_research(self.first, backup_zip_bytes(scratch), None)
        for client in (self.first, self.second):
            app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=25)
            app.session_state["trial_access_fingerprint"] = hashlib.sha256(b"test").hexdigest()
            with patch.dict(os.environ, env), patch("trial_store.create_store", return_value=client):
                app.run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["research_revision"], head["revision"])
        self.assertEqual(read_head(self.first), head)

    def test_archive_limit_rejects_before_upload(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for index in range(5001):
                archive.writestr(f"uploads/{index}", b"")
        with self.assertRaisesRegex(ValueError, "giới hạn"):
            publish_research(self.first, data.getvalue(), None)
        self.assertFalse(self.remote["objects"])
        self.assertIsNone(read_head(self.first))

    def test_verified_shared_binary_is_reused_and_identical_snapshot_is_not_published(self):
        folder = self.fixture()
        payload = b"shared original"
        digest = hashlib.sha256(payload).hexdigest()
        cache = folder / "uploads" / "shared"
        cache.mkdir()
        image = cache / (digest + ".png")
        image.write_bytes(payload)
        with zipfile.ZipFile(io.BytesIO(backup_zip_bytes(folder, shared_store=self.first))) as archive:
            self.assertIn(image.relative_to(folder).as_posix(), archive.namelist())
        from trial_store import photo_key
        self.first.put_object(photo_key(digest), payload, "image/png")
        thin = backup_zip_bytes(folder, shared_store=self.first)
        with zipfile.ZipFile(io.BytesIO(thin)) as archive:
            self.assertNotIn(image.relative_to(folder).as_posix(), archive.namelist())
            self.assertIn("uploads/image.png", archive.namelist())
        self.assertEqual(thin, backup_zip_bytes(folder, shared_store=self.first))
        head = publish_research(self.first, thin, None)
        self.assertEqual(publish_research(self.second, thin, head), head)

    def test_stale_survey_write_rejected_without_replacing_current_body(self):
        row = {"id": "visit", "body": {"survey09": {"protocol": "initial"}}}
        remote = dict(row["body"])

        def request(method, url, **options):
            self.assertEqual(method, "PATCH")
            self.assertEqual(options["params"]["id"], "eq.visit")
            selector = options["params"]["body->>_write_revision"]
            expected = "eq." + remote["_write_revision"] if "_write_revision" in remote else "is.null"
            if selector != expected:
                return SimpleNamespace(status_code=200, json=lambda: [])
            remote.update(options["json"]["body"])
            return SimpleNamespace(status_code=200, json=lambda: [{"id": "visit"}])

        a = SupabaseStore("https://test.example", "test-only", "agriai07-private",
                          session=SimpleNamespace(request=request))
        committed = a.replace_observation_if_current(row, {**row, "body": {"survey09": {"protocol": "new"}}})
        with self.assertRaisesRegex(StorageError, "phiên khác"):
            a.replace_observation_if_current(row, row)
        self.assertEqual(remote, committed["body"])
