import base64
import io
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image
import requests

from trial_commands import backup, backup_research, export_roboflow, import_v07, restore, restore_research
from trial_features import (
    BASE_MODEL, RFDETR_CANDIDATE_MODEL, RoboflowAPIError, approve_model, approve_review, batch_photo_label, benchmark, density_facts, garden_facts, luna_order,
    model_candidates, reviewed_set, run_detection, run_detection_batch, run_key, save_observation,
)
from trial_store import SQLiteStore, StorageError, SupabaseStore, photo_key, save_photo


def picture(color="green"):
    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), color).save(buffer, "PNG")
    return buffer.getvalue()


def prediction(x=25):
    return {"class": "aphid", "confidence": 0.91, "x": x, "y": 20, "width": 12, "height": 10}


@contextmanager
def use_fake_sdk(helper):
    previous = sys.modules.get("inference_sdk")
    sys.modules["inference_sdk"] = helper
    try:
        yield
    finally:
        if previous is None:
            sys.modules.pop("inference_sdk", None)
        else:
            sys.modules["inference_sdk"] = previous


class TrialStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = SQLiteStore(self.root / "source")

    def test_restart_photos_zero_note_only_and_explanation(self):
        payload = picture()
        first = save_observation(
            self.store, name="Lô A", level="Không thấy rệp", note="", count="0", payload=payload,
        )
        second = save_observation(
            self.store, name="lô a", level=None, note="Cây không thay đổi đáng kể", count=None, payload=payload,
        )
        self.assertEqual(first["photo_id"], second["photo_id"])
        self.assertEqual(list((self.root / "source" / "originals").iterdir()), [
            self.root / "source" / photo_key(first["photo_id"])
        ])
        fresh = SQLiteStore(self.root / "source")
        self.assertEqual(fresh.get_object(photo_key(first["photo_id"])), payload)
        rows = fresh.list("observation", scope=first["scope"], limit=5)
        facts = "\n".join(garden_facts(rows))
        self.assertEqual(len(rows), 2)
        self.assertIn("chưa ghi mức rệp", facts)
        self.assertIn("Ghi chú của người quan sát: “Cây không thay đổi đáng kể”", facts)
        self.assertIn("Số đếm tay 0 con", facts)
        self.assertNotIn("0 → 0", facts)
        self.assertEqual(fresh.list("observation", scope=first["scope"], limit=1, offset=1)[0]["id"], first["id"])

    def test_density_normalizes_leaf_counts_and_skips_other_protocols(self):
        def sample(when, method, total, leaves):
            row = save_observation(
                self.store, name="Lô A", level=None, note="", count=None, sample_method=method,
                sample_total=total, sample_leaves=leaves,
            )
            row["stamp"] = when
            self.store.write(row, replace=True)
            return row

        first = sample("2026-12-14T01:00:00+00:00", "Tuyến A", 20, 10)
        other = sample("2026-12-15T01:00:00+00:00", "Tuyến B", 140, 10)
        last = sample("2026-12-16T01:00:00+00:00", "TUYẾN A", 72, 12)
        facts = " ".join(density_facts([last, other, first]))
        self.assertIn("2 → 6 con/lá", facts)
        self.assertIn("+2 con/lá/ngày", facts)
        self.assertIn("kiểm tra lại lô", facts)
        self.assertNotIn("14 →", facts)
        self.assertIn("Cần ít nhất hai mốc", " ".join(density_facts([last, other])))

        stale = {**last, "id": "ghichu", "body": {"leaf_sample": None}}
        facts = " ".join(density_facts([stale, last, other, first]))
        self.assertIn("Ghi nhận mới nhất chưa có mẫu", facts)
        self.assertNotIn("Ưu tiên", facts)

    def test_batch_saves_one_observation_and_deduplicates_before_numbering(self):
        start = picture()
        finish = picture("red")
        payloads = [start, start, finish]
        row = save_observation(
            self.store, name="Lô dài", level=None, note="", count=20,
            batch_payloads=iter(payloads), batch_mode="leaf", observation_id="b" * 32,
        )
        batch = row["body"]["photo_batch"]
        self.assertEqual(row["photo_id"], "")
        self.assertEqual(batch["duplicates_skipped"], 1)
        self.assertEqual(batch["mode"], "leaf")
        self.assertEqual(len(batch["photo_ids"]), 2)
        self.assertEqual(len(self.store.list("observation")), 1)
        self.assertEqual(len(self.store.list("image")), 2)
        self.assertEqual(self.store.get_object(photo_key(batch["photo_ids"][1])), finish)
        self.assertEqual(batch_photo_label("leaf", 2), "Ảnh 02 · C01 · L02")
        self.assertEqual(batch_photo_label("plant", 2), "Ảnh 02 · C02")
        self.assertEqual(batch_photo_label("plot", 2), "Ảnh 02")
        run_detection(
            self.store, batch["photo_ids"][0], BASE_MODEL, 25, Mock(return_value={"predictions": [prediction()]}),
        )
        self.assertIsNone(self.store.get("review_queue", batch["photo_ids"][0]))

        same = save_observation(
            self.store, name="Lô dài", level=None, note="", count=20,
            batch_payloads=iter(payloads), batch_mode="leaf", observation_id="b" * 32,
        )
        self.assertEqual(row, same)

    def test_repsap_is_counted_and_unlabeled_is_never_counted(self):
        photo_id = save_photo(self.store, picture())["id"]
        result = run_detection(self.store, photo_id, BASE_MODEL, 25, Mock(return_value={
            "predictions": [
                {"class": "repsap", "confidence": .91, "x": 20, "y": 20, "width": 10, "height": 10},
                {"class": "unlabeled", "confidence": .99, "x": 35, "y": 20, "width": 10, "height": 10},
            ],
        }))
        self.assertEqual(result["body"]["count"], 1)
        self.assertEqual(result["body"]["class_filter"], ["aphid", "rep", "repsap", "rệp"])

    def test_missing_metadata_and_unreadable_photo_leave_valid_result_available(self):
        good = save_photo(self.store, picture("green"))["id"]
        unreadable = save_photo(self.store, picture("blue"))["id"]
        (self.store.root / photo_key(unreadable)).write_bytes(b"not an image")
        missing = "a" * 64
        infer = Mock(return_value={"predictions": []})
        with self.assertRaisesRegex(ValueError, "A ·.*thiếu hồ sơ.*Còn 1 ảnh"):
            run_detection_batch(self.store, [missing, unreadable, good], BASE_MODEL, 25, infer)
        self.assertIsInstance(infer.call_args.args[0], Image.Image)
        self.assertEqual(self.store.get("run", run_key(good, BASE_MODEL, 25))["body"]["count"], 0)
        for photo_id in (missing, unreadable):
            self.assertIsNone(self.store.get("run", run_key(photo_id, BASE_MODEL, 25)))

    def test_failures_keep_stage_and_hide_storage_exception_details(self):
        photo_id = save_photo(self.store, picture())["id"]
        infer = Mock(return_value={"predictions": []})
        with patch.object(self.store, "get_many", side_effect=StorageError("private read")):
            with self.assertRaisesRegex(ValueError, "A ·.*StorageError") as read:
                run_detection(self.store, photo_id, BASE_MODEL, 25, infer)
            self.assertNotIn("private read", str(read.exception))
            infer.assert_not_called()
        with self.assertRaisesRegex(ValueError, "B ·.*HTTP 403"):
            run_detection(self.store, photo_id, BASE_MODEL, 25,
                          Mock(side_effect=RoboflowAPIError("HTTP 403")))
        with patch.object(self.store, "write", side_effect=sqlite3.OperationalError("private path")):
            with self.assertRaisesRegex(ValueError, "C ·.*OperationalError") as write:
                run_detection(self.store, photo_id, BASE_MODEL, 25, infer)
            self.assertNotIn("private path", str(write.exception))
        self.assertIsNone(self.store.get("run", run_key(photo_id, BASE_MODEL, 25)))
        self.assertEqual(run_detection(self.store, photo_id, BASE_MODEL, 25, infer)["body"]["count"], 0)

    def test_rfdetr_candidate_is_available_without_promoting_default(self):
        self.assertEqual(model_candidates(self.store, {}.get), (BASE_MODEL, [BASE_MODEL, RFDETR_CANDIDATE_MODEL]))
        settings = {"ROBOFLOW_MODEL_ID": RFDETR_CANDIDATE_MODEL}
        self.assertEqual(model_candidates(self.store, settings.get)[0], BASE_MODEL)

    def test_valid_results_in_a_partial_group_are_kept_and_reused(self):
        row = save_observation(
            self.store, name="Lô A", level=None, note="", count=None,
            batch_payloads=[picture("red"), picture("green"), picture("blue")],
            batch_mode="leaf",
        )
        ids = row["body"]["photo_batch"]["photo_ids"]
        empty = {"predictions": []}
        with self.assertRaisesRegex(ValueError, "C · Ảnh"):
            run_detection_batch(self.store, ids, BASE_MODEL, 25, Mock(return_value=[empty, {}, empty]))
        self.assertEqual(self.store.get("run", run_key(ids[0], BASE_MODEL, 25))["body"]["count"], 0)
        self.assertIsNone(self.store.get("run", run_key(ids[1], BASE_MODEL, 25)))
        self.assertIsNotNone(self.store.get("run", run_key(ids[2], BASE_MODEL, 25)))
        resume = Mock(return_value=empty)
        self.assertEqual([run["body"]["count"] for run in run_detection_batch(self.store, ids, BASE_MODEL, 25, resume)], [0, 0, 0])
        self.assertIsInstance(resume.call_args.args[0], Image.Image)
        self.assertEqual(resume.call_count, 1)

    def test_incomplete_batch_response_never_pairs_a_result_with_an_image(self):
        ids = [save_photo(self.store, picture(color))["id"] for color in ("green", "red")]
        bad_infer = Mock(return_value=[{"predictions": [prediction()]}])
        with self.assertRaisesRegex(ValueError, "số kết quả khác số ảnh"):
            run_detection_batch(self.store, ids, BASE_MODEL, 25, bad_infer)
        self.assertTrue(all(self.store.get("run", run_key(photo_id, BASE_MODEL, 25)) is None for photo_id in ids))

    def test_leaf_sample_accepts_zero_without_changing_manual_photo_count(self):
        baseline = save_observation(
            self.store, name="Lô B", level="Không thấy rệp", note="", count=None,
            sample_method="Mẫu A", sample_total="0", sample_leaves="10",
        )
        later = save_observation(
            self.store, name="Lô B", level=None, note="", count="2", payload=picture(),
            sample_method="Mẫu A", sample_total=15, sample_leaves=10,
        )
        before = {**baseline, "stamp": "2026-12-15T01:00:00+00:00"}
        after = {**later, "stamp": "2026-12-16T01:00:00+00:00"}
        self.assertIn("+1.5 con/lá/ngày", " ".join(density_facts([after, before])))
        self.assertIn("-1.5 con/lá/ngày", " ".join(density_facts([
            {**before, "stamp": after["stamp"]}, {**after, "stamp": before["stamp"]},
        ])))
        self.assertIn("Cần ít nhất hai mốc", " ".join(density_facts([after, {**before, "stamp": after["stamp"]}])))
        self.assertEqual(baseline["body"]["leaf_sample"]["total"], 0)
        self.assertIsNone(baseline["body"]["manual_count"])
        self.assertEqual(later["body"]["manual_count"], 2)
        run_detection(self.store, later["photo_id"], BASE_MODEL, 25, Mock(
            return_value={"predictions": [prediction(), prediction(45)]},
        ))
        self.assertIsNone(self.store.get("review_queue", later["photo_id"]))
        with self.assertRaisesRegex(ValueError, "số lá đã đếm lớn hơn 0"):
            save_observation(
                self.store, name="Lô B", level=None, note="", count=None,
                sample_method="Mẫu A", sample_total="0", sample_leaves="0",
            )

    def test_models_queue_held_out_benchmark_and_approval(self):
        observation = save_observation(
            self.store, name="Lô A", level="Ít rệp", note="", count=1, payload=picture()
        )
        photo = observation["photo_id"]
        infer = Mock(side_effect=[
            {"predictions": [prediction(), prediction(45)]},
            {"predictions": [prediction()]},
        ])
        candidate = "agriai/2"
        def settings(name):
            return {"ROBOFLOW_MODEL_ID": candidate, "ROBOFLOW_PREVIOUS_MODEL_ID": BASE_MODEL}.get(name)
        self.assertEqual(model_candidates(self.store, settings)[0], BASE_MODEL)
        old = run_detection(self.store, photo, BASE_MODEL, 25, infer)
        new = run_detection(self.store, photo, candidate, 25, infer)
        self.assertEqual(old["photo_id"], new["photo_id"])
        self.assertEqual(self.store.get("review_queue", photo)["body"]["manual_counts"], [1])
        run_detection(self.store, photo, candidate, 25, infer)
        self.assertEqual(infer.call_count, 2)
        review = approve_review(
            self.store, photo, "L1-C01", "test", [{"x1": 19, "y1": 15, "x2": 31, "y2": 25}], "HS 1",
        )
        self.assertEqual(list(reviewed_set(self.store, "test")), [review])
        second = save_photo(self.store, picture("red"))
        with self.assertRaisesRegex(ValueError, "thuộc tập khác"):
            approve_review(self.store, second["id"], "l1-c01", "train", [], "HS 2")
        approve_review(self.store, second["id"], "L1-C02", "train", [], "HS 2")
        self.assertEqual(benchmark(self.store, [review], [BASE_MODEL, candidate], 50)["matched"], 0)
        report = benchmark(self.store, [review], [BASE_MODEL, candidate], 25)
        self.assertEqual([(m["mae"], m["missed"], m["extra"]) for m in report["models"]], [(1, 0, 1), (0, 0, 0)])
        approve_model(self.store, report, "Nhóm thử")
        self.assertEqual(model_candidates(self.store, settings)[0], candidate)
        self.assertEqual(model_candidates(self.store, {"ROBOFLOW_MODEL_ID": BASE_MODEL}.get)[0], BASE_MODEL)
        exported = self.root / "roboflow"
        self.assertEqual(export_roboflow(self.store, exported)["images"], 1)
        self.assertFalse((exported / "train" / f"{photo}.png").exists())

    def test_backup_merge_with_original_and_validate_before_restore(self):
        original = picture()
        row = save_observation(
            self.store, name="Lô B", level=None, note="Đã ghi nhận", count="0", payload=original,
        )
        target = SQLiteStore(self.root / "target")
        other = save_observation(target, name="Lô khác", level="Vừa", note="", count=None)
        directory = self.root / "backup"
        backup(self.store, directory)
        self.assertEqual(restore(target, directory)["observation"], 1)
        self.assertEqual(restore(target, directory)["observation"], 0)
        self.assertIsNotNone(target.get("observation", other["id"]))
        self.assertEqual(target.get_object(photo_key(row["photo_id"])), original)
        (directory / photo_key(row["photo_id"], True)).write_bytes(b"broken")
        with self.assertRaises(ValueError):
            restore(SQLiteStore(self.root / "empty"), directory)

    def test_explicit_previous_v07_import(self):
        path = self.root / "old.sqlite3"
        db = sqlite3.connect(path)
        with db:
            db.execute(
                """CREATE TABLE garden_observations
                (observation_id TEXT, plot_key TEXT, plot_name TEXT, observed_at TEXT, aphid_level TEXT, note TEXT)"""
            )
            db.execute(
                "INSERT INTO garden_observations VALUES (?,?,?,?,?,?)",
                ("a" * 32, "lô x", "Lô X", "2026-12-15T07:00:00+07:00", None, "Ngày mưa"),
            )
        db.close()
        self.assertEqual(import_v07(self.store, path), {"observations": 1})
        self.assertEqual(import_v07(self.store, path), {"observations": 0})
        self.assertIsNone(self.store.get("observation", "a" * 32)["body"]["manual_count"])

    def test_research_folder_backup_preserves_existing_target(self):
        source = self.root / "research"
        (source / "uploads" / "experiment").mkdir(parents=True)
        (source / "uploads" / "experiment" / "original.png").write_bytes(picture())
        db = sqlite3.connect(source / "agriai_demo.sqlite3")
        with db:
            db.execute("CREATE TABLE observations(note TEXT)")
            db.execute("INSERT INTO observations VALUES ('Ghi nhận nghiên cứu')")
        db.close()
        dest = self.root / "research-backup"
        self.assertEqual(backup_research(source, dest), {"files": 1})
        with self.assertRaisesRegex(ValueError, "thư mục trống"):
            restore_research(dest, source)
        fresh = self.root / "research-restore"
        self.assertEqual(restore_research(dest, fresh), {"files": 1})
        self.assertEqual((fresh / "uploads" / "experiment" / "original.png").read_bytes(), picture())
        with closing(sqlite3.connect(fresh / "agriai_demo.sqlite3")) as copied:
            self.assertEqual(copied.execute("SELECT note FROM observations").fetchone()[0], "Ghi nhận nghiên cứu")
        (dest / "uploads" / "experiment" / "original.png").write_bytes(picture("red"))
        rejected = self.root / "rejected"
        with self.assertRaisesRegex(ValueError, "không khớp manifest"):
            restore_research(dest, rejected)
        self.assertFalse(rejected.exists())


class ProviderContractTests(unittest.TestCase):
    def test_supabase_probe_is_read_only_and_recovers_after_timeout(self):
        session = Mock()
        session.request.side_effect = [
            requests.Timeout("private request details"),
            SimpleNamespace(status_code=200, json=lambda: []),
            SimpleNamespace(status_code=200),
        ]
        store = SupabaseStore("https://trial.example.supabase.co", "sb_secret_example", "agriai07-private", session)
        with self.assertRaisesRegex(StorageError, "Mất kết nối") as failure:
            store.check_connection()
        self.assertNotIn("private request details", str(failure.exception))
        store.check_connection()
        self.assertEqual([call.args[0] for call in session.request.call_args_list], ["GET"] * 3)
        self.assertTrue(session.request.call_args.args[1].endswith("/storage/v1/bucket/agriai07-private"))

    def test_supabase_rest_contract(self):
        session = Mock()
        session.request.return_value = SimpleNamespace(
            status_code=200, json=lambda: [], content=b"photo",
        )
        store = SupabaseStore("https://trial.example.supabase.co", "sb_secret_example", "agriai07-private", session)
        store.list("observation", scope="lô-test", limit=7, offset=6)
        self.assertEqual(session.request.call_args.kwargs["params"]["limit"], 7)
        self.assertFalse(session.request.call_args.kwargs["allow_redirects"])
        self.assertEqual(session.request.call_args.kwargs["headers"]["apikey"], "sb_secret_example")
        self.assertNotIn("sb_secret", session.request.call_args.args[1])
        store.write({"kind": "image", "id": "a"})
        self.assertEqual(session.request.call_args.kwargs["params"], {"on_conflict": "kind,id"})
        store.put_object("originals/test", b"photo", "image/png")
        self.assertEqual(session.request.call_args.kwargs["headers"]["x-upsert"], "false")
        self.assertEqual(store.get_object("originals/test"), b"photo")
        self.assertTrue(session.request.call_args.args[1].endswith("/object/authenticated/agriai07-private/originals/test"))

    def test_supabase_records_and_photos_persist_across_new_clients(self):
        remote_rows, remote_objects = {}, {}

        def route(method, url, **options):
            if "/rest/v1/" in url:
                if method == "POST":
                    row = options["json"]
                    key = row["kind"], row["id"]
                    if key not in remote_rows or "merge-duplicates" in options["headers"]["Prefer"]:
                        remote_rows[key] = row
                    return SimpleNamespace(status_code=201, content=b"")
                params = options["params"]
                rows = [
                    row for row in remote_rows.values()
                    if all(
                        row[name] == value[3:] if value.startswith("eq.") else row[name] > value[3:]
                        for name, value in params.items() if name in {"kind", "id", "scope", "photo_id"}
                    )
                ]
                rows.sort(key=lambda item: item["id"] if params.get("order") == "id.asc" else item["stamp"],
                          reverse=params.get("order") != "id.asc")
                start = params.get("offset", 0)
                return SimpleNamespace(status_code=200, json=lambda: rows[start:start + params["limit"]])
            key = url.split("/agriai07-private/", 1)[1]
            if method == "POST":
                if key in remote_objects:
                    return SimpleNamespace(status_code=409, content=b"")
                remote_objects[key] = options["data"]
                return SimpleNamespace(status_code=201, content=b"")
            return SimpleNamespace(
                status_code=200 if key in remote_objects else 404, content=remote_objects.get(key),
            )

        def reopen():
            return SupabaseStore("https://trial.example.supabase.co", "sb_secret_example", "agriai07-private",
                                 Mock(request=Mock(side_effect=route)))

        first = reopen()
        original = picture()
        obs = save_observation(first, name="Lô từ xa", level=None, note="Chưa thay đổi", count="0", payload=original)
        other = reopen()
        again = save_observation(other, name="Lô từ xa", level=None, note="Lần kế", count=None, payload=original)
        self.assertEqual(again["photo_id"], obs["photo_id"])
        self.assertEqual(len(remote_objects), 2)
        self.assertEqual(other.get_object(photo_key(obs["photo_id"])), original)
        self.assertEqual(other.get("observation", obs["id"])["body"]["manual_count"], 0)

    def test_luna_keeps_verified_facts(self):
        client = Mock()
        client.post.return_value.json.return_value = {
            "output": [{"content": [{"type": "output_text", "text": '{"order":[1,0]}'}]}]
        }
        facts = ["Chưa ghi mức rệp.", "Ghi chú của người dùng."]
        self.assertEqual(luna_order(facts, "test-key", session=client), list(reversed(facts)))
        payload = client.post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertFalse(payload["store"])
        self.assertEqual(json.loads(payload["input"])[0]["fact"], facts[0])
        client.post.return_value.json.return_value["output"][0]["content"][0]["text"] = '{"order":[0,0]}'
        with self.assertRaises(ValueError):
            luna_order(facts, "test-key", session=client)


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "Streamlit chưa cài trong môi trường kiểm thử")
class StreamlitTrialTests(unittest.TestCase):

    def test_formulation_cost_is_saved_and_reloaded_in_experiment_page(self):
        from streamlit.testing.v1 import AppTest
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AGRIAI_DATA_DIR": folder, "AGRIAI_BACKEND": "local", "AGRIAI_ACCESS_CODE": "",
            "ROBOFLOW_API_KEY": "",
        }):
            path = str(Path(__file__).with_name("app.py"))
            app = AppTest.from_file(path, default_timeout=25).run()
            db_path = Path(folder) / "agriai_demo.sqlite3"
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("""INSERT INTO experiments
                    (experiment_id, experiment_code, experiment_name, crop, start_date, created_at)
                    VALUES ('e', 'E1', 'Kiểm thử', 'Cây mẫu', '2026-01-01', '2026-01-01')""")
                db.execute("""INSERT INTO experiment_groups
                    (group_id, experiment_id, group_code, group_name, group_type, formula, created_at)
                    VALUES ('g', 'e', 'G1', 'Công thức kiểm thử', 'Xử lý', 'OT-1', '2026-01-01')""")
            app.sidebar.radio(key="main_page").set_value("So sánh công thức").run()
            self.assertFalse(app.exception, list(app.exception))
            values = {"Lượng O": 500., "Lượng T": 250., "Đơn giá O (₫/mL)": 20.,
                      "Đơn giá T (₫/mL)": 10., "Thể tích thành phẩm thực tế": 1.}
            for field in app.number_input:
                if field.label in values:
                    field.set_value(values[field.label])
            next(item for item in app.checkbox if item.label.startswith("Đã nhập đủ")).check()
            next(item for item in app.button if item.label == "Lưu chi phí công thức").click().run()
            self.assertFalse(app.exception, list(app.exception))
            with closing(sqlite3.connect(db_path)) as db:
                payload = json.loads(db.execute(
                    "SELECT payload FROM experiment_formulation_costs WHERE group_id='g'").fetchone()[0])
            self.assertEqual(payload["formulation_id"], "OT-1")
            self.assertEqual(payload["O"]["quantity"], 500.)
            payload["O"]["price"] = 20
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("UPDATE experiment_formulation_costs SET payload=?", (json.dumps(payload),))
            fresh = AppTest.from_file(path, default_timeout=25).run()
            fresh.sidebar.radio(key="main_page").set_value("So sánh công thức").run()
            self.assertTrue(any("12,500" in item.value for item in fresh.markdown), list(fresh.exception))

    def test_main_pages_and_zero_correction_use_the_same_observation(self):
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AGRIAI_DATA_DIR": folder, "AGRIAI_BACKEND": "local", "AGRIAI_ACCESS_CODE": "",
            "ROBOFLOW_API_KEY": "",
        }):
            store = SQLiteStore(Path(folder) / "agriai07_trial")
            row = save_observation(store, name="Lô kiểm thử", level=None, note="", count=5, payload=picture())
            app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=20).run()
            next(widget for widget in app.selectbox if widget.label == "Chọn lô").select(row["scope"]).run()
            next(field for field in app.text_input if field.label == "Số đếm tay của ảnh").set_value("0")
            next(button for button in app.button if button.label == "Lưu số đếm tay").click().run()
            self.assertEqual(store.get("observation", row["id"])["body"]["manual_count"], 0)
            pages = app.sidebar.radio(key="main_page").options
            for page in pages:
                with self.subTest(page=page):
                    app.sidebar.radio(key="main_page").set_value(page).run()
                    self.assertFalse(app.exception)

    def test_roboflow_sdk_load_failure_is_reported_without_sending_http(self):
        import builtins
        from streamlit.testing.v1 import AppTest

        real_import = builtins.__import__
        def failing_import(name, *args, **kwargs):
            if name == "inference_sdk":
                raise ImportError("libGL.so.1: private-path and local-test-only")
            return real_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AGRIAI_DATA_DIR": folder, "AGRIAI_BACKEND": "local", "AGRIAI_ACCESS_CODE": "",
            "ROBOFLOW_API_KEY": "local-test-only-sdk-import",
        }), patch("requests.adapters.HTTPAdapter.send") as send:
            app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=20).run()
            with patch("builtins.__import__", side_effect=failing_import):
                app.sidebar.button(key="roboflow_probe").click().run()
            self.assertFalse(app.exception)
            error = app.sidebar.error[0].value
            self.assertIn("Lỗi nạp SDK Roboflow", error)
            self.assertIn("libGL.so.1", error)
            self.assertNotIn("private-path", error)
            self.assertNotIn("local-test-only", error)
            self.assertFalse(app.sidebar.success)
            send.assert_not_called()

    def test_candidate_probe_uses_sdk_header_without_promotion_or_writes(self):
        from streamlit.testing.v1 import AppTest

        candidate = "lai-the-hung/agriai_aphid_detection-3-rfdetr-small-t1"
        key = "local-test-only"
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AGRIAI_DATA_DIR": folder, "AGRIAI_BACKEND": "local", "AGRIAI_ACCESS_CODE": "",
            "ROBOFLOW_MODEL_ID": "", "ROBOFLOW_CANDIDATE_MODEL_ID": "",
            "ROBOFLOW_PREVIOUS_MODEL_ID": "", "ROBOFLOW_API_KEY": key,
        }), patch("requests.adapters.HTTPAdapter.send") as send:
            def answer(request, **kwargs):
                self.assertEqual(request.headers["Authorization"], f"Bearer {key}")
                self.assertNotIn(key, request.url)
                self.assertNotIn("api_key", request.url)
                url = urlsplit(request.url)
                self.assertEqual(url.netloc, "serverless.roboflow.com")
                self.assertEqual(url.path, "/" + expected_model)
                params = parse_qs(url.query)
                self.assertEqual(params["confidence"], ["0.25"])
                self.assertEqual(params["format"], ["json"])
                self.assertEqual(params["disable_active_learning"][0].lower(), "true")
                body = request.body.encode() if isinstance(request.body, str) else request.body
                with Image.open(io.BytesIO(base64.b64decode(body))) as image:
                    self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", (256, 256)))
                response = requests.Response()
                response.status_code = status
                response.headers["Content-Type"] = "application/json"
                response._content = content
                response.url = request.url
                response.request = request
                return response

            send.side_effect = answer
            status, content = 200, b'{"predictions":[]}'
            expected_model = BASE_MODEL
            app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=20).run()
            self.assertFalse(app.exception)
            self.assertTrue(any(BASE_MODEL in text.value for text in app.sidebar.text))
            send.assert_not_called()
            app.sidebar.button(key="roboflow_probe").click().run()
            self.assertTrue(app.sidebar.success)
            expected_model = candidate
            app.sidebar.selectbox(key="roboflow_probe_model").set_value(candidate).run()
            self.assertFalse(app.sidebar.success)
            app.sidebar.button(key="roboflow_probe").click().run()
            self.assertTrue(any("ảnh thử: 0" in item.value for item in app.sidebar.success))
            app.run()
            self.assertEqual(send.call_count, 2)
            for status, content, expected in (
                (401, b'{"detail":"local-test-only"}', "HTTP 401"),
                (403, b'invalid JSON local-test-only', "HTTP 403"),
                (404, b'{"detail":"local-test-only"}', "HTTP 404"),
                (429, b'{}', "Đã chạm giới hạn lượt gọi"),
                (200, b'{}', "thiếu danh sách predictions"),
                (200, b'invalid JSON local-test-only', "C ·"),
            ):
                app.sidebar.button(key="roboflow_probe").click().run()
                errors = " ".join(item.value for item in app.sidebar.error)
                self.assertIn(expected, errors)
                self.assertNotIn(key, errors)
                self.assertFalse(app.sidebar.success)
            from inference_sdk.http.errors import InvalidModelIdentifier
            for failure, expected in (
                (requests.exceptions.Timeout("local-test-only"), "Lỗi kết nối"),
                (InvalidModelIdentifier("local-test-only"), "Lỗi mô hình"),
            ):
                send.side_effect = failure
                app.sidebar.button(key="roboflow_probe").click().run()
                errors = " ".join(item.value for item in app.sidebar.error)
                self.assertIn(expected, errors)
                self.assertNotIn("local-test-only", errors)
                self.assertFalse(app.sidebar.success)
            store = SQLiteStore(Path(folder) / "agriai07_trial")
            for kind in ("approval", "image", "run"):
                self.assertEqual(store.list(kind), [])

    def test_normal_ui_upload_prediction_note_zero_and_explanation_button(self):
        from streamlit.testing.v1 import AppTest
        fake = Mock()
        fake.return_value.configure.return_value.infer.return_value = {"predictions": [prediction()]}
        helper = SimpleNamespace(InferenceHTTPClient=fake, InferenceConfiguration=Mock())
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            os.environ, {
                "AGRIAI_DATA_DIR": folder, "AGRIAI_BACKEND": "local", "ROBOFLOW_API_KEY": "fake",
                "OPENAI_API_KEY": "", "AGRIAI_ACCESS_CODE": "",
            }
        ), use_fake_sdk(helper):
            script = str(Path(__file__).with_name("app.py").resolve())
            app = AppTest.from_file(script, default_timeout=20).run()
            self.assertFalse(app.exception)
            mode = next(item for item in app.selectbox if item.label == "Cách đánh mã ảnh trong lượt")
            self.assertEqual(mode.value, "leaf_plot")
            self.assertIn("Ảnh chứa nhiều lá · nhập số lá trong từng ảnh", mode.options)
            next(item for item in app.text_input if item.label == "Tên lô").input("Lô A")
            app.text_area[0].input("Cây không có thay đổi đáng kể")
            app.file_uploader[0].set_value(("leaf.png", picture(), "image/png"))
            next(item for item in app.text_input if item.label == "Số đếm tay").input("0")
            next(item for item in app.text_input if item.label == "Mã cách lấy mẫu").input("Tuyến A")
            next(item for item in app.text_input if item.label == "Số lá đã đếm").input("10")
            next(item for item in app.text_input if item.label == "Tổng số rệp trên mẫu lá").input("0")
            next(item for item in app.checkbox if item.label.startswith("Chạy AI")).check()
            next(item for item in app.button if item.label == "Lưu ghi nhận").click().run()
            self.assertFalse(app.exception, list(app.exception))
            self.assertTrue(any("0 con" in item.value for item in app.text))
            self.assertTrue(any("Mẫu Tuyến A: 0 con / 10 lá" in item.value for item in app.text))
            self.assertTrue(any("1 vị trí" in item.value for item in app.text))
            self.assertNotIn("Chưa có hai lần", "\n".join(item.value for item in app.text))
            next(item for item in app.button if item.label == "Giải thích kết quả").click().run()
            self.assertFalse(app.exception)
            self.assertIn("chưa ghi mức rệp", "\n".join(item.value for item in app.text))
            self.assertIn("Ghi chú của người quan sát", "\n".join(item.value for item in app.text))
            self.assertIn("Cần ít nhất hai mốc cùng lô", "\n".join(item.value for item in app.text))
            app.radio[0].set_value("Rà soát ảnh AI").run()
            self.assertFalse(app.exception)
            self.assertTrue(any("Cần rà soát" in item for item in app.selectbox[0].options))
            app.radio(key="main_page").set_value("Tổng quan").run()
            self.assertFalse(app.exception)
            self.assertEqual(app.subheader[0].value, "Tổng quan nghiên cứu")
            fresh = AppTest.from_file(script, default_timeout=20).run()
            self.assertFalse(fresh.exception)
            self.assertTrue(any("Cây không có thay đổi đáng kể" in item.value for item in fresh.text))

    def test_multiple_uploads_get_visit_codes_and_run_together_on_request(self):
        from streamlit.testing.v1 import AppTest
        fake = Mock()
        detector = fake.return_value.configure.return_value.infer
        response = {"predictions": [prediction(), {**prediction(45), "confidence": 0.32}]}
        detector.side_effect = lambda photos, **kwargs: [response for _ in photos] if isinstance(photos, list) else response
        helper = SimpleNamespace(InferenceHTTPClient=fake, InferenceConfiguration=Mock())
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            "AGRIAI_DATA_DIR": folder, "AGRIAI_BACKEND": "local", "ROBOFLOW_API_KEY": "fake_batch",
            "OPENAI_API_KEY": "", "AGRIAI_ACCESS_CODE": "",
        }), use_fake_sdk(helper):
            app = AppTest.from_file(str(Path(__file__).with_name("app.py").resolve()), default_timeout=20).run()
            self.assertFalse(app.exception)
            next(item for item in app.text_input if item.label == "Tên lô").input("Lô lớn")
            next(item for item in app.selectbox if item.label == "Cách đánh mã ảnh trong lượt").select("plant")
            app.file_uploader[0].set_value([
                ("tree_a.png", picture(), "image/png"),
                ("duplicate.png", picture(), "image/png"),
                ("tree_b.png", picture("red"), "image/png"),
            ])
            next(item for item in app.button if item.label == "Lưu ghi nhận").click().run()
            self.assertFalse(app.exception, list(app.exception))
            self.assertIn("Đã lưu một lượt gồm 2 ảnh.", " ".join(item.value for item in app.success))
            photos = next(item for item in app.selectbox if item.label == "Xem ảnh trong lượt")
            self.assertEqual(photos.options, ["Ảnh 01 · C01", "Ảnh 02 · C02"])
            self.assertEqual(detector.call_count, 0)
            next(item for item in app.button if item.label == "Phân tích cả lượt ảnh").click().run()
            self.assertFalse(app.exception, list(app.exception))
            self.assertEqual(detector.call_count, 1)
            self.assertEqual(len(detector.call_args.args[0]), 2)
            next(item for item in app.text_input if item.label.startswith("Số rệp đếm tay ·")).input("1")
            next(item for item in app.button if item.label == "Lưu số đếm của ảnh mẫu").click().run()
            self.assertFalse(app.exception, list(app.exception))
            next(item for item in app.button if item.label == "Gợi ý ngưỡng cho lượt").click().run()
            self.assertFalse(app.exception, list(app.exception))
            self.assertEqual(detector.call_count, 2)
            self.assertTrue(any("Gợi ý **35%**" in item.value for item in app.markdown))
            next(item for item in app.button if item.label == "Dùng ngưỡng gợi ý cho lượt").click().run()
            self.assertFalse(app.exception, list(app.exception))
            next(item for item in app.button if item.label == "Phân tích cả lượt ảnh").click().run()
            self.assertFalse(app.exception, list(app.exception))
            self.assertEqual(detector.call_count, 2)
            self.assertTrue(any("1 vị trí trong ảnh · ngưỡng 35%" in item.value for item in app.text))
            fresh = AppTest.from_file(str(Path(__file__).with_name("app.py").resolve()), default_timeout=20).run()
            self.assertFalse(fresh.exception, list(fresh.exception))
            self.assertEqual(next(item for item in fresh.slider if item.label == "Ngưỡng tin cậy chung (%)").value, 35)


if __name__ == "__main__":
    unittest.main()
