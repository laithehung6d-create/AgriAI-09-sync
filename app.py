from __future__ import annotations

import hashlib
import hmac
import html
import io
import json
import logging
import platform
from importlib.metadata import PackageNotFoundError, version
import os
import re
import shutil
import sqlite3
import unicodedata
import tempfile
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from statistics import stdev
from typing import Optional

import pandas as pd
import streamlit as st
from PIL import Image
from requests.exceptions import ConnectionError as RequestConnectionError, JSONDecodeError, Timeout

from trial_features import BASE_MODEL, DetectionError, RoboflowAPIError, RoboflowBatchError, key_for, model_candidates, run_detection, paint_boxes
from trial_store import StorageError, SupabaseStore, create_store, save_photo, photo_key, image_bytes
from trial_ui import render_garden, render_review
from smart09 import ASSESSMENT_COLORS, classify_pressure, comparable_densities, henderson_tilton_reduction
from smart_ui09 import assessment_badge, cost_panel, formulation_editor, formulation_rankings
from research09 import (backup_zip_bytes as research_backup, restore_backup_zip as research_restore,
                        open_research, publish_research, read_head)
from sync09 import garden_archive, paid_analysis_enabled, save_research_checkpoint, fetch_research_checkpoint
from sync_ui09 import render_shared_page, research_reuse_picker


def trial_setting(name):
    value = os.environ.get(name)
    if value is None:
        try:
            value = st.secrets.get(name)
        except (FileNotFoundError, KeyError):
            value = None
    return str(value).strip() if value else None

# -----------------------------------------------------------------------------
# AGRIAI – phiên bản nâng cấp
# Giữ nguyên cơ sở dữ liệu observations và thư mục uploads của bản cũ.
# -----------------------------------------------------------------------------
APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(trial_setting("AGRIAI_DATA_DIR") or APP_DIR).expanduser().resolve()
DB_PATH = DATA_DIR / "agriai_demo.sqlite3"
UPLOAD_DIR = DATA_DIR / "uploads"
WEIGHTS_DIR = DATA_DIR / "weights"
ROBOFLOW_MODEL_ID = BASE_MODEL
ROBOFLOW_API_URL = "https://serverless.roboflow.com"
if (trial_setting("AGRIAI_BACKEND") or "local").lower() != "supabase":
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    WEIGHTS_DIR.mkdir(exist_ok=True)

st.set_page_config(
    page_title="AgriAI 09 Sync | Theo dõi vườn & nghiên cứu",
    page_icon="🌿",
    layout="wide",
    initial_sidebar_state="collapsed",
)

REQUIRED_COLUMNS = [
    "record_id", "plant", "formula", "ratio", "group_type", "replicate",
    "time_hours", "aphids_alive", "aphids_dead",
    "leaf_damage_before_pct", "leaf_damage_after_pct",
    "pre_image", "post_image", "note", "source",
]

# CSS chỉ làm đẹp giao diện; không thay đổi phép tính hoặc kết quả nghiên cứu.
CUSTOM_CSS = """
<style>
:root { color-scheme: light; }
[data-testid="stAppViewContainer"] { background: #f5f8f5; color: #243b2a; }
[data-testid="stAppViewContainer"] h1, [data-testid="stAppViewContainer"] h2, [data-testid="stAppViewContainer"] h3, [data-testid="stAppViewContainer"] p, [data-testid="stAppViewContainer"] label { color: #243b2a; }
[data-testid="stHeader"] { background: rgba(245,248,245,.88); }
[data-testid="stAppViewContainer"] input, [data-testid="stAppViewContainer"] textarea { background: #ffffff; color: #243b2a; }
[data-testid="stSidebar"] { background: #edf4ee; border-right: 1px solid #dce8dd; }
[data-testid="stSidebar"] * { color: #243b2a; }
.block-container { padding-top: 1.6rem; padding-bottom: 3rem; max-width: 1500px; }
.hero { background: linear-gradient(115deg,#174d2d 0%,#2c8050 60%,#6b9c59 100%); padding: 1.35rem 1.6rem; border-radius: 18px; color: white; margin-bottom: 1.1rem; box-shadow: 0 8px 24px rgba(27,83,48,.12); }
.hero h1 { color: white !important; margin: 0 0 .25rem 0; font-size: 2rem; }
.hero p { color: #e7f4e8; margin: 0; font-size: .96rem; }
.section-note { color: #607267; font-size: .88rem; margin-top: -.35rem; }
div[data-testid="stMetric"] { background: white; border: 1px solid #e1eae2; padding: 15px 16px; border-radius: 14px; box-shadow: 0 2px 8px rgba(25,60,35,.035); }
div[data-testid="stMetricLabel"] p { color: #5e7163; }
div[data-testid="stMetricValue"] { color: #205d36; }
.stButton button, .stDownloadButton button { border-radius: 10px; min-height: 2.55rem; font-weight: 600; }
.stButton button[kind="primary"] { background: #287746; border-color: #287746; }
div[data-testid="stForm"] { background: white; padding: 1rem 1.1rem; border: 1px solid #e1eae2; border-radius: 14px; }
div[data-testid="stDataFrame"] { border: 1px solid #e1eae2; border-radius: 12px; overflow: hidden; }
hr { border-color: #e0e9e1; }
.small-muted { color: #687b6d; font-size: .82rem; }
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


@contextmanager
def db_connect():
    """Mở kết nối SQLite và luôn đóng sau mỗi thao tác."""
    if research_error or ((trial_setting("AGRIAI_BACKEND") or "local").lower() == "supabase" and research_head is None):
        raise StorageError("Hồ sơ nghiên cứu chưa khả dụng.")
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        schema = conn.execute("PRAGMA schema_version").fetchone()[0]
        yield conn
        changed = conn.total_changes or conn.execute("PRAGMA schema_version").fetchone()[0] != schema
        conn.commit()
        if changed and research_head is not None:
            commit_research()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def commit_research():
    global research_head
    try:
        payload = research_backup(DATA_DIR, shared_store=trial_store)
        if len(payload) >= 80 * 1024 * 1024:
            st.warning("Gói nghiên cứu đang gần giới hạn nén 100 MiB.")
        research_head = publish_research(trial_store, payload, research_head, verified_chunks=research_chunks)
    except (StorageError, OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        if isinstance(exc, (StorageError, ValueError)):
            st.error(str(exc))
        st.error("Chưa xác nhận lưu được nghiên cứu trên Supabase. Tải lại để kiểm tra phiên bản trước khi thử lại.")
        st.stop()
    st.session_state["research_revision"] = research_head["revision"]


def init_db() -> None:
    """Tạo bảng nếu chưa có; tuyệt đối không xóa bảng observations cũ."""
    with db_connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS garden_observations (
                observation_id TEXT PRIMARY KEY,
                plot_key TEXT NOT NULL,
                plot_name TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                aphid_level TEXT,
                note TEXT NOT NULL,
                CHECK (aphid_level IS NOT NULL OR length(trim(note)) > 0)
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS garden_observations_plot_time
            ON garden_observations(plot_key, observed_at)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS observations (
                record_id TEXT PRIMARY KEY,
                plant TEXT NOT NULL,
                formula TEXT NOT NULL,
                ratio TEXT NOT NULL,
                group_type TEXT NOT NULL,
                replicate INTEGER NOT NULL,
                time_hours INTEGER NOT NULL,
                aphids_alive INTEGER NOT NULL,
                aphids_dead INTEGER NOT NULL,
                leaf_damage_before_pct REAL NOT NULL,
                leaf_damage_after_pct REAL NOT NULL,
                pre_image TEXT,
                post_image TEXT,
                note TEXT,
                source TEXT NOT NULL DEFAULT 'user'
            )
            """
        )
        # Bảng mới để lưu kết quả phân tích ảnh. Không tác động dữ liệu observations cũ.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS photo_analyses (
                analysis_id TEXT PRIMARY KEY,
                plant TEXT NOT NULL,
                formula TEXT NOT NULL,
                ratio TEXT NOT NULL,
                group_type TEXT NOT NULL,
                replicate INTEGER NOT NULL,
                time_hours INTEGER NOT NULL,
                image_stage TEXT NOT NULL,
                analysis_type TEXT NOT NULL,
                image_path TEXT,
                detected_count INTEGER,
                damage_pct REAL,
                confidence REAL,
                model_file TEXT,
                note TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        # ------------------------------------------------------------------
        # PHASE 1-2: experiment registry, treatment/control groups, timepoints,
        # and image records. These are NEW additive tables. We do not rename,
        # drop, clear, or rewrite the legacy observations/photo_analyses tables.
        # ------------------------------------------------------------------
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiments (
                experiment_id TEXT PRIMARY KEY,
                experiment_code TEXT NOT NULL UNIQUE,
                experiment_name TEXT NOT NULL,
                crop TEXT NOT NULL,
                aphid_species TEXT NOT NULL DEFAULT 'Chưa xác nhận',
                start_date TEXT NOT NULL,
                location TEXT,
                time_unit TEXT NOT NULL DEFAULT 'ngày',
                notes TEXT,
                status TEXT NOT NULL DEFAULT 'Đang thực hiện',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiment_groups (
                group_id TEXT PRIMARY KEY,
                experiment_id TEXT NOT NULL,
                group_code TEXT NOT NULL,
                group_name TEXT NOT NULL,
                group_type TEXT NOT NULL,
                formula TEXT,
                ratio TEXT,
                batch_code TEXT,
                planned_replicates INTEGER NOT NULL DEFAULT 3,
                application_rate TEXT,
                application_method TEXT,
                application_interval TEXT,
                notes TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(experiment_id, group_code),
                FOREIGN KEY(experiment_id) REFERENCES experiments(experiment_id) ON DELETE RESTRICT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiment_timepoints (
                timepoint_id TEXT PRIMARY KEY,
                experiment_id TEXT NOT NULL,
                timepoint_code TEXT NOT NULL,
                timepoint_label TEXT NOT NULL,
                time_value REAL NOT NULL,
                time_unit TEXT NOT NULL,
                sort_order INTEGER NOT NULL,
                UNIQUE(experiment_id, timepoint_code),
                UNIQUE(experiment_id, time_value, time_unit),
                FOREIGN KEY(experiment_id) REFERENCES experiments(experiment_id) ON DELETE RESTRICT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS experiment_photos (
                photo_id TEXT PRIMARY KEY,
                experiment_id TEXT NOT NULL,
                group_id TEXT NOT NULL,
                timepoint_id TEXT NOT NULL,
                replicate_no INTEGER NOT NULL,
                plant_code TEXT NOT NULL,
                leaf_code TEXT NOT NULL,
                capture_date TEXT NOT NULL,
                capture_time TEXT,
                image_purpose TEXT NOT NULL,
                camera_view TEXT NOT NULL,
                original_filename TEXT NOT NULL,
                image_path TEXT NOT NULL,
                file_sha256 TEXT NOT NULL,
                image_width INTEGER,
                image_height INTEGER,
                ai_aphid_count INTEGER,
                manual_aphid_count INTEGER,
                ai_confidence REAL,
                ai_model TEXT,
                analysis_status TEXT NOT NULL DEFAULT 'Chưa phân tích',
                notes TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(experiment_id, file_sha256),
                FOREIGN KEY(experiment_id) REFERENCES experiments(experiment_id) ON DELETE RESTRICT,
                FOREIGN KEY(group_id) REFERENCES experiment_groups(group_id) ON DELETE RESTRICT,
                FOREIGN KEY(timepoint_id) REFERENCES experiment_timepoints(timepoint_id) ON DELETE RESTRICT
            )
            """
        )
        # Bổ sung cột kết quả AI cho ảnh gắn với hồ sơ thí nghiệm.
        # Migration chỉ thêm cột, không xóa hay ghi đè dữ liệu cũ.
        existing_exp_photo_columns = {row[1] for row in conn.execute("PRAGMA table_info(experiment_photos)").fetchall()}
        if "annotated_image_path" not in existing_exp_photo_columns:
            conn.execute("ALTER TABLE experiment_photos ADD COLUMN annotated_image_path TEXT")
        if "ai_note" not in existing_exp_photo_columns:
            conn.execute("ALTER TABLE experiment_photos ADD COLUMN ai_note TEXT")

        # Cột mới lưu ảnh đã khoanh vùng cho bảng AI độc lập; migration an toàn.
        existing_photo_columns = {row[1] for row in conn.execute("PRAGMA table_info(photo_analyses)").fetchall()}
        if "annotated_image_path" not in existing_photo_columns:
            conn.execute("ALTER TABLE photo_analyses ADD COLUMN annotated_image_path TEXT")
        # Decision-support thresholds: intentionally NULL until the researcher sets locally valid thresholds.
        existing_experiment_columns = {row[1] for row in conn.execute("PRAGMA table_info(experiments)").fetchall()}
        for column_name, column_type in [
            ("yellow_threshold_per_leaf", "REAL"),
            ("red_threshold_per_leaf", "REAL"),
            ("threshold_reference", "TEXT"),
            ("threshold_notes", "TEXT"),
        ]:
            if column_name not in existing_experiment_columns:
                conn.execute(f"ALTER TABLE experiments ADD COLUMN {column_name} {column_type}")

        existing_exp_photo_columns = {row[1] for row in conn.execute("PRAGMA table_info(experiment_photos)").fetchall()}
        if "ai_count_approved" not in existing_exp_photo_columns:
            conn.execute("ALTER TABLE experiment_photos ADD COLUMN ai_count_approved INTEGER NOT NULL DEFAULT 0")

        existing_group_columns = {row[1] for row in conn.execute("PRAGMA table_info(experiment_groups)").fetchall()}
        for column_name in ("application_rate", "application_method", "application_interval"):
            if column_name not in existing_group_columns:
                conn.execute(f"ALTER TABLE experiment_groups ADD COLUMN {column_name} TEXT")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS experiment_formulation_costs (
                group_id TEXT PRIMARY KEY REFERENCES experiment_groups(group_id) ON DELETE CASCADE,
                payload TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_obs_time_formula ON observations(time_hours, formula)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_photo_formula ON photo_analyses(formula, time_hours)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_exp_group ON experiment_groups(experiment_id, group_code)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_exp_time ON experiment_timepoints(experiment_id, sort_order)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_exp_photos_scope ON experiment_photos(experiment_id, group_id, timepoint_id)")




def display_text(value: object, fallback: str = "Chưa ghi") -> str:
    """Render nullable values without exposing the literal string 'nan'."""
    if value is None or pd.isna(value):
        return fallback
    cleaned = str(value).strip()
    return cleaned if cleaned else fallback


def parse_optional_aphid_count(value: object) -> Optional[int]:
    """Blank means fall back to AI; zero is a valid manual count."""
    cleaned = "" if value is None else str(value).strip()
    if not cleaned:
        return None
    try:
        count = int(cleaned)
    except (TypeError, ValueError):
        raise ValueError("Số rệp thủ công phải là số nguyên không âm hoặc để trống.")
    if count < 0:
        raise ValueError("Số rệp thủ công không được âm.")
    if count > 2**63 - 1:
        raise ValueError("Số rệp vượt giới hạn lưu trữ. Hãy kiểm tra lại số nhập.")
    return count


def normalize_group_type(value: object) -> str:
    """Chuẩn hóa cả dữ liệu cũ không dấu và dữ liệu mới có dấu."""
    raw = str(value or "").strip().lower().replace("đ", "d")
    normalized = "".join(
        ch for ch in unicodedata.normalize("NFD", raw)
        if unicodedata.category(ch) != "Mn"
    )
    if normalized in {"doi chung", "control", "blank", "khong xu ly"}:
        return "Đối chứng"
    return "Xử lý"


def read_data() -> pd.DataFrame:
    with db_connect() as conn:
        df = pd.read_sql_query(
            "SELECT * FROM observations ORDER BY time_hours, formula, replicate", conn
        )
    return df if not df.empty else pd.DataFrame(columns=REQUIRED_COLUMNS)




def save_uploaded_file(uploaded_file, prefix: str) -> Optional[str]:
    if uploaded_file is None:
        return None
    suffix = Path(uploaded_file.name).suffix.lower() or ".jpg"
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}{suffix}"
    target = UPLOAD_DIR / filename
    target.write_bytes(uploaded_file.getvalue())
    return str(target.relative_to(DATA_DIR))


def resolve_saved_path(relative_path: Optional[str]) -> Optional[Path]:
    if relative_path is None or pd.isna(relative_path):
        return None
    relative_path = str(relative_path).strip()
    if not relative_path:
        return None
    candidate = (DATA_DIR / relative_path).resolve()
    try:
        candidate.relative_to(DATA_DIR)
    except ValueError:
        return None
    if not candidate.is_file():
        m = re.fullmatch(r"uploads/shared/([0-9a-f]{64})\.(jpg|png|webp)",relative_path)
        if m and globals().get("trial_store"):
            try:
                data=trial_store.get_object(photo_key(m.group(1)))
                if hashlib.sha256(data).hexdigest()!=m.group(1):
                    return None
                candidate.parent.mkdir(parents=True,exist_ok=True)
                candidate.write_bytes(data)
            except (StorageError,OSError):
                return None
    return candidate if candidate.exists() and candidate.is_file() else None






def read_experiments() -> pd.DataFrame:
    with db_connect() as conn:
        return pd.read_sql_query(
            "SELECT * FROM experiments ORDER BY created_at DESC", conn
        )


def read_experiment_groups(experiment_id: Optional[str] = None) -> pd.DataFrame:
    query = "SELECT * FROM experiment_groups"
    params = ()
    if experiment_id:
        query += " WHERE experiment_id = ?"
        params = (experiment_id,)
    query += " ORDER BY CASE WHEN group_type = 'Đối chứng' THEN 0 ELSE 1 END, group_code"
    with db_connect() as conn:
        return pd.read_sql_query(query, conn, params=params)


def read_experiment_timepoints(experiment_id: Optional[str] = None) -> pd.DataFrame:
    query = "SELECT * FROM experiment_timepoints"
    params = ()
    if experiment_id:
        query += " WHERE experiment_id = ?"
        params = (experiment_id,)
    query += " ORDER BY sort_order"
    with db_connect() as conn:
        return pd.read_sql_query(query, conn, params=params)


def read_experiment_photos(experiment_id: Optional[str] = None) -> pd.DataFrame:
    query = """
        SELECT p.*, e.experiment_code, e.experiment_name, e.crop,
               e.aphid_species, g.group_code, g.group_name, g.group_type,
               g.formula, g.ratio, tp.timepoint_code, tp.timepoint_label,
               tp.time_value, tp.time_unit
        FROM experiment_photos p
        JOIN experiments e ON e.experiment_id = p.experiment_id
        JOIN experiment_groups g ON g.group_id = p.group_id
        JOIN experiment_timepoints tp ON tp.timepoint_id = p.timepoint_id
    """
    params = ()
    if experiment_id:
        query += " WHERE p.experiment_id = ?"
        params = (experiment_id,)
    query += " ORDER BY e.experiment_code, g.group_code, tp.sort_order, p.replicate_no, p.plant_code, p.leaf_code"
    with db_connect() as conn:
        return pd.read_sql_query(query, conn, params=params)


def create_experiment(
    *, experiment_code: str, experiment_name: str, crop: str,
    aphid_species: str, start_date: str, location: str,
    time_unit: str, followup_values: list[float],
    planned_replicates: int, notes: str,
) -> str:
    """Create an experiment, T0, user-defined follow-up timepoints and a default control group."""
    experiment_id = uuid.uuid4().hex
    created_at = datetime.now().isoformat(timespec="seconds")
    code = experiment_code.strip().upper()
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO experiments
               (experiment_id, experiment_code, experiment_name, crop, aphid_species,
                start_date, location, time_unit, notes, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Đang thực hiện', ?)""",
            (experiment_id, code, experiment_name.strip(), crop.strip(), aphid_species,
             start_date, location.strip(), time_unit, notes.strip(), created_at),
        )
        conn.execute(
            """INSERT INTO experiment_groups
               (group_id, experiment_id, group_code, group_name, group_type, formula,
                ratio, batch_code, planned_replicates, notes, created_at)
               VALUES (?, ?, 'CTRL', 'Đối chứng không xử lý', 'Đối chứng',
                       'Không xử lý', 'Không áp dụng', '', ?,
                       'Nhóm đối chứng mặc định; theo dõi tại cùng các mốc với nhóm xử lý.', ?)""",
            (uuid.uuid4().hex, experiment_id, int(planned_replicates), created_at),
        )
        timepoints = [("T0", "Trước xử lý (mốc ban đầu)", 0.0, 0)]
        for idx, value in enumerate(followup_values, start=1):
            unit_label = "giờ" if time_unit == "giờ" else "ngày"
            display_value = int(value) if float(value).is_integer() else value
            timepoints.append((f"T{idx}", f"Sau {display_value} {unit_label}", float(value), idx))
        for code_tp, label, value, order in timepoints:
            conn.execute(
                """INSERT INTO experiment_timepoints
                   (timepoint_id, experiment_id, timepoint_code, timepoint_label,
                    time_value, time_unit, sort_order)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (uuid.uuid4().hex, experiment_id, code_tp, label, value, time_unit, order),
            )
    return experiment_id


def create_experiment_group(
    *, experiment_id: str, group_code: str, group_name: str,
    group_type: str, formula: str, ratio: str,
    batch_code: str, planned_replicates: int, notes: str,
    application_rate: str = "", application_method: str = "", application_interval: str = "",
) -> None:
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO experiment_groups
               (group_id, experiment_id, group_code, group_name, group_type,
                formula, ratio, batch_code, planned_replicates,
                application_rate, application_method, application_interval, notes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid.uuid4().hex, experiment_id, group_code.strip().upper(),
             group_name.strip(), group_type, formula.strip(), ratio.strip(),
             batch_code.strip(), int(planned_replicates), application_rate.strip(),
             application_method.strip(), application_interval.strip(), notes.strip(),
             datetime.now().isoformat(timespec="seconds")),
        )


def render_group_form(selected_exp: str) -> None:
    existing_groups_for_exp = read_experiment_groups(selected_exp)
    ctrl_rows_for_exp = existing_groups_for_exp[existing_groups_for_exp["group_type"] == "Đối chứng"] if not existing_groups_for_exp.empty else pd.DataFrame()
    default_group_reps = int(ctrl_rows_for_exp.iloc[0]["planned_replicates"]) if not ctrl_rows_for_exp.empty else 3
    with st.form(f"add_group_{selected_exp}", clear_on_submit=True):
        st.markdown("**Thêm nhóm xử lý mới**")
        g1, g2 = st.columns(2)
        with g1:
            group_code = st.text_input("Mã nhóm", value="CT-A", help="Ví dụ: CT-A, CT-B. Nhóm CTRL đã được tạo sẵn.")
            group_name = st.text_input("Tên nhóm", value="Công thức A")
            group_type = st.selectbox("Loại nhóm", ["Xử lý", "Đối chứng"])
            formula = st.text_input("Mã công thức theo đề cương", value="CT-A")
        with g2:
            ratio = st.text_input("Mô tả tỷ lệ / phiên bản công thức", value="Chờ xác nhận theo đề cương")
            batch_code = st.text_input("Mã lô chế phẩm (nếu có)", value="")
            planned_reps = st.number_input("Số lần lặp dự kiến", min_value=1, max_value=100, value=default_group_reps)
            application_rate = st.text_input("Liều/nồng độ đã thử nghiệm", value="", help="Ghi đúng liều hoặc nồng độ đã dùng trong thí nghiệm; không điền ước lượng.")
            application_method = st.text_input("Cách áp dụng", value="", help="Ghi đúng cách xử lý đã thực hiện theo đề cương.")
            application_interval = st.text_input("Lịch/lần áp dụng", value="", help="Ghi số lần và khoảng cách áp dụng đúng theo thiết kế thí nghiệm.")
        group_notes = st.text_input("Ghi chú nhóm", value="")
        group_submitted = st.form_submit_button("Thêm nhóm", type="primary", use_container_width=True)
    if group_submitted:
        try:
            if not group_code.strip() or not group_name.strip():
                raise ValueError("Cần nhập mã nhóm và tên nhóm.")
            if group_code.strip().upper() == "CTRL":
                raise ValueError("Mã CTRL đã dành cho nhóm đối chứng mặc định.")
            create_experiment_group(
                experiment_id=selected_exp, group_code=group_code,
                group_name=group_name, group_type=group_type,
                formula=formula, ratio=ratio, batch_code=batch_code,
                planned_replicates=int(planned_reps), notes=group_notes,
                application_rate=application_rate, application_method=application_method,
                application_interval=application_interval,
            )
            st.success(f"Đã thêm nhóm {group_code.upper()}.")
            st.rerun()
        except sqlite3.IntegrityError:
            st.error("Mã nhóm này đã tồn tại trong thí nghiệm. Hãy nhập mã khác.")
        except Exception as exc:
            st.error(f"Không thêm được nhóm: {exc}")


def update_experiment_thresholds(
    experiment_id: str, yellow_threshold: float, red_threshold: float,
    reference: str, notes: str,
) -> None:
    """Save researcher-defined action thresholds; never invent universal thresholds."""
    yellow = float(yellow_threshold)
    red = float(red_threshold)
    if yellow <= 0 or red <= yellow:
        raise ValueError("Ngưỡng vàng phải lớn hơn 0 và ngưỡng đỏ phải lớn hơn ngưỡng vàng.")
    with db_connect() as conn:
        cursor = conn.execute(
            """UPDATE experiments
               SET yellow_threshold_per_leaf = ?, red_threshold_per_leaf = ?,
                   threshold_reference = ?, threshold_notes = ?
               WHERE experiment_id = ?""",
            (yellow, red, reference.strip(), notes.strip(), experiment_id),
        )
        if cursor.rowcount == 0:
            raise ValueError("Không tìm thấy thí nghiệm cần cấu hình ngưỡng.")


def delete_experiment(experiment_id: str) -> None:
    """Delete one experiment and its dependent records/files after explicit UI confirmation."""
    with db_connect() as conn:
        exp = conn.execute(
            "SELECT experiment_id FROM experiments WHERE experiment_id = ?", (experiment_id,)
        ).fetchone()
        if exp is None:
            raise ValueError("Không tìm thấy thí nghiệm cần xóa.")
        photo_paths = conn.execute(
            "SELECT image_path, annotated_image_path FROM experiment_photos WHERE experiment_id = ?",
            (experiment_id,),
        ).fetchall()
        conn.execute("DELETE FROM experiment_photos WHERE experiment_id = ?", (experiment_id,))
        conn.execute("DELETE FROM experiment_groups WHERE experiment_id = ?", (experiment_id,))
        conn.execute("DELETE FROM experiment_timepoints WHERE experiment_id = ?", (experiment_id,))
        conn.execute("DELETE FROM experiments WHERE experiment_id = ?", (experiment_id,))
    for row in photo_paths:
        _delete_file_if_unreferenced(row["image_path"])
        _delete_file_if_unreferenced(row["annotated_image_path"])


def delete_all_experiments() -> int:
    """Delete current experiments in one transaction."""
    with db_connect() as conn:
        paths = conn.execute("SELECT image_path, annotated_image_path FROM experiment_photos").fetchall()
        count = conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0]
        conn.execute("DELETE FROM experiment_photos")
        conn.execute("DELETE FROM experiment_groups")
        conn.execute("DELETE FROM experiment_timepoints")
        conn.execute("DELETE FROM experiments")
    for row in paths:
        _delete_file_if_unreferenced(row["image_path"])
        _delete_file_if_unreferenced(row["annotated_image_path"])
    return count


def delete_observation(record_id: str) -> None:
    """Delete one legacy observation and its image files only when no other row references them."""
    with db_connect() as conn:
        row = conn.execute(
            "SELECT pre_image, post_image FROM observations WHERE record_id = ?", (record_id,)
        ).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy bản ghi số liệu cũ.")
        conn.execute("DELETE FROM observations WHERE record_id = ?", (record_id,))
    _delete_file_if_unreferenced(row["pre_image"])
    _delete_file_if_unreferenced(row["post_image"])


def delete_all_legacy_photo_analyses() -> int:
    """Delete archived standalone AI analyses; experiment photo records are not affected."""
    with db_connect() as conn:
        rows = conn.execute("SELECT image_path, annotated_image_path FROM photo_analyses").fetchall()
        count = conn.execute("SELECT COUNT(*) FROM photo_analyses").fetchone()[0]
        conn.execute("DELETE FROM photo_analyses")
    for row in rows:
        _delete_file_if_unreferenced(row["image_path"])
        _delete_file_if_unreferenced(row["annotated_image_path"])
    return int(count)


def delete_all_legacy_observations() -> int:
    """Delete legacy observation rows and their no-longer-referenced images."""
    with db_connect() as conn:
        rows = conn.execute("SELECT pre_image, post_image FROM observations").fetchall()
        count = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        conn.execute("DELETE FROM observations")
    for row in rows:
        _delete_file_if_unreferenced(row["pre_image"])
        _delete_file_if_unreferenced(row["post_image"])
    return int(count)


def add_count_source_columns(photos: pd.DataFrame) -> pd.DataFrame:
    """Manual count overrides AI; if blank, use the AI result on the same photo record."""
    result = photos.copy()
    if result.empty:
        result["count_used"] = pd.Series(dtype="float64")
        result["count_source_used"] = pd.Series(dtype="object")
        return result
    manual_raw = result["manual_aphid_count"] if "manual_aphid_count" in result else pd.Series(pd.NA, index=result.index)
    ai_raw = result["ai_aphid_count"] if "ai_aphid_count" in result else pd.Series(pd.NA, index=result.index)
    manual = pd.to_numeric(manual_raw, errors="coerce")
    ai = pd.to_numeric(ai_raw, errors="coerce")
    use_manual = manual.notna()
    use_ai = (~use_manual) & ai.notna()
    result["count_used"] = pd.NA
    result.loc[use_manual, "count_used"] = manual[use_manual]
    result.loc[use_ai, "count_used"] = ai[use_ai]
    result["count_source_used"] = "Chưa có số đếm"
    result.loc[use_manual, "count_source_used"] = "Đếm thủ công"
    result.loc[use_ai, "count_source_used"] = "AI (dùng khi không có số thủ công)"
    result["count_used"] = pd.to_numeric(result["count_used"], errors="coerce")
    return result


def sample_count_table(photos: pd.DataFrame, group_id: str, timepoint_id: str) -> pd.DataFrame:
    """Collapse multiple photos of one leaf into one sampling unit to avoid pseudo-replication."""
    data = add_count_source_columns(photos)
    subset = data[
        (data["group_id"].astype(str) == str(group_id))
        & (data["timepoint_id"].astype(str) == str(timepoint_id))
    ].copy()
    usable = subset.dropna(subset=["count_used"]).copy()
    if usable.empty:
        return pd.DataFrame(columns=["replicate_no", "plant_code", "leaf_code", "count_used", "source_used", "image_n"])
    keys = ["replicate_no", "plant_code", "leaf_code"]
    usable["replicate_no"] = usable["replicate_no"].astype(str)
    usable["plant_code"] = usable["plant_code"].astype(str)
    usable["leaf_code"] = usable["leaf_code"].astype(str)
    sample_rows = []
    for key_values, sample in usable.groupby(keys, dropna=False, sort=False):
        manual_rows = sample[sample["count_source_used"] == "Đếm thủ công"]
        if not manual_rows.empty:
            chosen = pd.to_numeric(manual_rows["count_used"], errors="coerce").dropna()
            source = "Đếm thủ công"
        else:
            ai_rows = sample[sample["count_source_used"] == "AI (dùng khi không có số thủ công)"]
            chosen = pd.to_numeric(ai_rows["count_used"], errors="coerce").dropna()
            source = "AI"
        if chosen.empty:
            continue
        sample_rows.append({
            "replicate_no": key_values[0], "plant_code": key_values[1], "leaf_code": key_values[2],
            "count_used": float(chosen.mean()), "source_used": source,
            "image_n": int(len(sample)), "manual_n": int(len(manual_rows)),
            "ai_n": int((sample["count_source_used"] == "AI (dùng khi không có số thủ công)").sum()),
        })
    return pd.DataFrame(sample_rows, columns=["replicate_no", "plant_code", "leaf_code", "count_used", "source_used", "image_n", "manual_n", "ai_n"])


def group_timepoint_summary(photos: pd.DataFrame, group_id: str, timepoint_id: str) -> dict:
    """Summarize counts by leaf sampling unit, not by raw image count."""
    samples = sample_count_table(photos, group_id, timepoint_id)
    counts = pd.to_numeric(samples["count_used"], errors="coerce").dropna() if not samples.empty else pd.Series(dtype=float)
    return {
        "mean": float(counts.mean()) if len(counts) else None,
        "sd": float(counts.std(ddof=1)) if len(counts) > 1 else None,
        "n": int(len(counts)),
        "replicates": int(samples["replicate_no"].nunique()) if not samples.empty else 0,
        "manual_n": int((samples["source_used"] == "Đếm thủ công").sum()) if not samples.empty else 0,
        "ai_n": int((samples["source_used"] == "AI").sum()) if not samples.empty else 0,
        "total_photos": int(samples["image_n"].sum()) if not samples.empty else 0,
    }


def read_formulation_costs(experiment_id):
    with db_connect() as conn:
        rows = conn.execute("""
            SELECT c.group_id, c.payload
            FROM experiment_formulation_costs c JOIN experiment_groups g USING(group_id)
            WHERE g.experiment_id = ?
        """, (experiment_id,)).fetchall()
    return {row["group_id"]: json.loads(row["payload"]) for row in rows}


def save_formulation_cost(group_id, payload):
    with db_connect() as conn:
        conn.execute("""
            INSERT INTO experiment_formulation_costs(group_id, payload) VALUES (?, ?)
            ON CONFLICT(group_id) DO UPDATE SET payload=excluded.payload
        """, (group_id, json.dumps(payload, ensure_ascii=False, allow_nan=False)))


def replicate_densities(photos, group_id, timepoint_id):
    samples = sample_count_table(photos, group_id, timepoint_id)
    if samples.empty:
        return {}
    return samples.groupby("replicate_no")["count_used"].mean().to_dict()


def save_experiment_photo_file(uploaded_file, experiment_code: str, group_code: str,
                               timepoint_code: str, payload: bytes) -> str:
    """Save image below uploads/experiments using sanitized folder names."""
    def safe_part(value: str) -> str:
        value = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value).strip())
        return value.strip("_")[:48] or "item"

    suffix = Path(uploaded_file.name).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ValueError("Chỉ chấp nhận JPG, JPEG, PNG hoặc WEBP.")
    # One original in the common store, a local cache for the legacy research UI.
    if not globals().get("trial_store"):
        raise StorageError("Kho ảnh chung chưa kết nối; không lưu ảnh vào kho tạm.")
    meta=save_photo(trial_store,payload)
    suffix={"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}[meta["body"]["mime"]]
    folder=UPLOAD_DIR / "shared"
    folder.mkdir(parents=True,exist_ok=True)
    target=folder / (meta["id"]+suffix)
    if not target.exists(): target.write_bytes(payload)
    return target.relative_to(DATA_DIR).as_posix()


def experiment_photo_hash_exists(experiment_id: str, file_sha256: str) -> bool:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM experiment_photos WHERE experiment_id = ? AND file_sha256 = ? LIMIT 1",
            (experiment_id, file_sha256),
        ).fetchone()
    return row is not None


def add_experiment_photo(values: dict) -> None:
    columns = [
        "photo_id", "experiment_id", "group_id", "timepoint_id", "replicate_no",
        "plant_code", "leaf_code", "capture_date", "capture_time", "image_purpose",
        "camera_view", "original_filename", "image_path", "file_sha256", "image_width",
        "image_height", "ai_aphid_count", "manual_aphid_count", "ai_confidence",
        "ai_model", "analysis_status", "notes", "created_at",
        "annotated_image_path", "ai_note", "ai_count_approved",
    ]
    with db_connect() as conn:
        conn.execute(
            f"INSERT INTO experiment_photos ({','.join(columns)}) VALUES ({','.join(['?'] * len(columns))})",
            tuple(values.get(column) for column in columns),
        )


def update_experiment_photo(photo_id: str, values: dict) -> None:
    """Update only editable/AI fields for one experiment photo record."""
    allowed = {
        "group_id", "timepoint_id", "replicate_no", "plant_code", "leaf_code", "capture_date", "capture_time",
        "image_purpose", "camera_view", "manual_aphid_count",
        "notes", "ai_aphid_count", "ai_confidence", "ai_model",
        "analysis_status", "annotated_image_path", "ai_note", "ai_count_approved",
    }
    updates = {key: value for key, value in values.items() if key in allowed}
    if not updates:
        return
    with db_connect() as conn:
        current = conn.execute("SELECT experiment_id FROM experiment_photos WHERE photo_id = ?", (photo_id,)).fetchone()
        if current is None:
            raise ValueError("Không tìm thấy ảnh cần cập nhật.")
        experiment_id = current["experiment_id"]
        if "group_id" in updates:
            valid = conn.execute("SELECT 1 FROM experiment_groups WHERE group_id = ? AND experiment_id = ?", (updates["group_id"], experiment_id)).fetchone()
            if valid is None:
                raise ValueError("Nhóm được chọn không thuộc thí nghiệm của ảnh.")
        if "timepoint_id" in updates:
            valid = conn.execute("SELECT 1 FROM experiment_timepoints WHERE timepoint_id = ? AND experiment_id = ?", (updates["timepoint_id"], experiment_id)).fetchone()
            if valid is None:
                raise ValueError("Mốc thời gian được chọn không thuộc thí nghiệm của ảnh.")
        assignments = ", ".join(f"{key} = ?" for key in updates)
        cursor = conn.execute(
            f"UPDATE experiment_photos SET {assignments} WHERE photo_id = ?",
            tuple(updates.values()) + (photo_id,),
        )
        if cursor.rowcount == 0:
            raise ValueError("Không tìm thấy ảnh cần cập nhật.")


def _delete_file_if_unreferenced(relative_path: Optional[str]) -> None:
    """Delete a managed upload only when no remaining DB record references it."""
    if not relative_path:
        return
    with db_connect() as conn:
        checks = [
            ("experiment_photos", "image_path", relative_path),
            ("experiment_photos", "annotated_image_path", relative_path),
            ("photo_analyses", "image_path", relative_path),
            ("photo_analyses", "annotated_image_path", relative_path),
            ("observations", "pre_image", relative_path),
            ("observations", "post_image", relative_path),
        ]
        for table, column, value in checks:
            found = conn.execute(
                f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (value,)
            ).fetchone()
            if found:
                return
    path = resolve_saved_path(relative_path)
    if path and (UPLOAD_DIR.resolve() in path.resolve().parents):
        path.unlink(missing_ok=True)


def delete_experiment_photo(photo_id: str) -> None:
    with db_connect() as conn:
        row = conn.execute(
            "SELECT image_path, annotated_image_path FROM experiment_photos WHERE photo_id = ?",
            (photo_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Không tìm thấy ảnh cần xóa.")
        conn.execute("DELETE FROM experiment_photos WHERE photo_id = ?", (photo_id,))
    _delete_file_if_unreferenced(row["image_path"])
    _delete_file_if_unreferenced(row["annotated_image_path"])






def photo_path_exists(relative_path: Optional[str]) -> Optional[Path]:
    return resolve_saved_path(relative_path)


def clear_demo_data() -> None:
    with db_connect() as conn:
        conn.execute("DELETE FROM observations WHERE source='demo'")


def get_roboflow_api_key() -> Optional[str]:
    """Đọc khóa từ Streamlit Secrets hoặc biến môi trường; không ghi khóa vào mã nguồn."""
    key = None
    try:
        key = st.secrets.get("ROBOFLOW_API_KEY")
    except Exception:
        key = None
    key = key or os.environ.get("ROBOFLOW_API_KEY")
    return str(key).strip() if key else None


@st.cache_resource(show_spinner=False)
def load_roboflow_client(api_key: str, confidence_threshold: float):
    from inference_sdk import InferenceHTTPClient, InferenceConfiguration
    client = InferenceHTTPClient(
        api_url=ROBOFLOW_API_URL,
        api_key=api_key,
    )
    # Gửi ngưỡng tin cậy tới cả máy chủ Roboflow, không chỉ lọc ở giao diện.
    # Giữ API key trong header, không đưa khóa lên query string.
    configuration = InferenceConfiguration(
        api_key_transport="header",
        confidence_threshold=float(confidence_threshold),
        format="json",
        disable_active_learning=True,
        max_batch_size=3,
        max_concurrent_requests=3,
    )
    return client.configure(configuration)


def run_shared_research_model(payload, confidence_threshold):
    if not globals().get("trial_store"):
        raise DetectionError("A · Chưa kết nối kho ảnh chung.")
    try:
        meta = save_photo(trial_store, payload)
    except (StorageError, ValueError, OSError, sqlite3.Error) as exc:
        raise DetectionError(f"A · Chưa chuẩn bị được ảnh trong kho chung ({type(exc).__name__}).") from None
    threshold=int(round(float(confidence_threshold)*100))
    classes=trial_setting("ROBOFLOW_APHID_CLASSES") or "aphid,rệp,rep,repsap"
    run=run_detection(trial_store,meta["id"],ROBOFLOW_MODEL_ID,threshold,trial_infer if get_roboflow_api_key() else None,classes)
    boxes=run["body"]["boxes"]
    image=image_bytes(payload)[0]
    annotated=paint_boxes(image,image.size,boxes)
    avg=sum(b["confidence"] for b in boxes)/len(boxes) if boxes else None
    return run["body"]["count"],avg,annotated,f"Kho nhận diện chung · {ROBOFLOW_MODEL_ID} · ngưỡng {threshold}% · {run['id'][:12]}. Cần kiểm tra khung và số đếm."


def save_pil_image(image: Image.Image, prefix: str) -> str:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{prefix}_{uuid.uuid4().hex[:12]}.png"
    target = UPLOAD_DIR / filename
    image.convert("RGB").save(target, format="PNG", optimize=True)
    return str(target.relative_to(DATA_DIR))




def backup_zip_bytes():
    if research_head is not None:
        with db_connect() as conn:
            paths = conn.execute("SELECT DISTINCT image_path FROM experiment_photos").fetchall()
        for (path,) in paths:
            if path and path.startswith("uploads/shared/") and resolve_saved_path(path) is None:
                raise StorageError("Chưa tải đủ ảnh gốc từ kho chung để tạo ZIP nghiên cứu.")
    return research_backup(DATA_DIR)


def restore_backup_zip(payload):
    return research_restore(DATA_DIR, payload)


def file_status(path: Path) -> str:
    return "Đã có" if path.exists() else "Chưa có"


def check_trial_access():
    mode = (trial_setting("AGRIAI_BACKEND") or "local").lower()
    password = trial_setting("AGRIAI_ACCESS_CODE")
    if mode == "supabase" and not password:
        st.error("Đặt AGRIAI_ACCESS_CODE cho bản dùng kho Supabase riêng tư.")
        st.stop()
    if not password:
        return
    fingerprint = hashlib.sha256(password.encode()).hexdigest()
    if st.session_state.get("trial_access_fingerprint") == fingerprint:
        return
    with st.form("trial_access_form"):
        entered = st.text_input("Mã vào bản thử AgriAI", type="password")
        clicked = st.form_submit_button("Mở bản thử")
    if clicked:
        if hmac.compare_digest(entered.encode(), password.encode()):
            st.session_state["trial_access_fingerprint"] = fingerprint
            st.rerun()
        st.error("Mã vào bản thử chưa đúng.")
    st.stop()


def roboflow_import_message(error):
    # Only identifiers from this fixed list may appear in the UI or log.
    libraries = ("libGL.so.1", "libgthread-2.0.so.0", "libglib-2.0.so.0")
    dependency = next((name for name in libraries if name in str(error)), None)
    if dependency:
        hint = f"Thiếu thư viện hệ thống {dependency}. Kiểm tra cài đặt packages.txt trên Linux."
    else:
        module = (error.name or "").split(".", 1)[0] if isinstance(error, ImportError) else ""
        dependency = module if module in {"inference_sdk", "cv2", "numpy", "supervision", "av"} else "unknown"
        hint = "Kiểm tra cài đặt inference-sdk và các phiên bản đã khóa trong requirements.txt."
    try:
        sdk_version = version("inference-sdk")
    except PackageNotFoundError:
        sdk_version = "missing"
    logging.getLogger(__name__).warning(
        "Roboflow SDK import failed (%s, dependency=%s, Python=%s, inference-sdk=%s)",
        "ModuleNotFoundError" if isinstance(error, ModuleNotFoundError) else "ImportError",
        dependency, platform.python_version(), sdk_version,
    )
    return f"Lỗi nạp SDK Roboflow. {hint}"


def trial_infer(image, model, threshold):
    api_key = get_roboflow_api_key()
    if not api_key:
        raise RoboflowAPIError("Lỗi xác thực Roboflow. Chưa cấu hình ROBOFLOW_API_KEY.")
    try:
        client = load_roboflow_client(api_key, threshold)
    except (ImportError, OSError) as exc:
        raise RoboflowAPIError(roboflow_import_message(exc)) from None
    try:
        return client.infer(image, model_id=model)
    except ImportError as exc:
        raise RoboflowAPIError(roboflow_import_message(exc)) from None
    except Exception as exc:
        details = {
            400: "Kiểm tra mã mô hình, ảnh và tham số.",
            401: "Khóa API thiếu hoặc không hợp lệ.",
            402: "Kiểm tra số dư hoặc hạn mức Roboflow.",
            403: "Khóa API không có quyền truy cập.",
            404: "Không tìm thấy mô hình hoặc điểm cuối API.",
            422: "Kiểm tra định dạng ảnh và tham số.",
            423: "Kiểm tra trạng thái API của workspace.",
            429: "Đã chạm giới hạn lượt gọi.",
        }
        # SDK parsing errors can wrap the original HTTP error.
        error = exc
        seen = set()
        network_error = False
        model_error = False
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            sdk_type = type(error)
            sdk_error = sdk_type.__module__ == "inference_sdk.http.errors"
            network_error |= isinstance(error, (RequestConnectionError, Timeout)) or (
                sdk_error and sdk_type.__name__ == "HTTPServerConnectionError")
            model_error |= sdk_error and sdk_type.__name__ in {
                "InvalidModelIdentifier", "ModelNotSelectedError", "ModelNotInitializedError",
                "ModelTaskTypeNotSupportedError",
            }
            status = getattr(error, "status_code", None)
            if status is None:
                status = getattr(getattr(error, "response", None), "status_code", None)
            if type(status) is int and 400 <= status <= 599:
                detail = details.get(status, "Roboflow trả lỗi cho yêu cầu.")
                category = "xác thực" if status in (401, 403) else "mô hình" if status == 404 else "gọi API"
                raise RoboflowAPIError(f"Lỗi {category} Roboflow (HTTP {status}). {detail}") from None
            error = error.__cause__ or error.__context__
        if network_error:
            raise RoboflowAPIError("Lỗi kết nối Roboflow. Kiểm tra mạng, DNS hoặc thời gian chờ.") from None
        if model_error:
            raise RoboflowAPIError("Lỗi mô hình Roboflow. Kiểm tra mã và khả năng triển khai mô hình.") from None
        if isinstance(exc, JSONDecodeError):
            raise DetectionError("C · Phản hồi Roboflow không phải JSON hợp lệ (JSONDecodeError).") from None
        raise RoboflowAPIError(
            f"Lỗi gọi API Roboflow ({type(exc).__name__}). Kiểm tra kết nối và phiên bản inference-sdk."
        ) from None


def render_roboflow_probe(models, model_error):
    model = st.selectbox("Mô hình gọi thử", models, key="roboflow_probe_model")
    api_key = get_roboflow_api_key()
    fingerprint = key_for(model, api_key)
    previous = st.session_state.get("roboflow_probe_result")
    if st.button("Gọi thử Roboflow", key="roboflow_probe"):
        success = False
        if model_error:
            message = model_error
        else:
            try:
                with st.spinner("Đang gửi ảnh tổng hợp tới Roboflow..."):
                    result = trial_infer(Image.new("RGB", (256, 256), "#acc88e"), model, 0.25)
            except ValueError as exc:
                message = str(exc)
            else:
                success = isinstance(result, dict) and isinstance(result.get("predictions"), list)
                if success:
                    message = f"Đã kiểm tra Roboflow thành công. Số dự đoán trên ảnh thử: {len(result['predictions'])}."
                else:
                    message = "Phản hồi Roboflow thiếu danh sách predictions hợp lệ."
        previous = (fingerprint, success, message)
        st.session_state["roboflow_probe_result"] = previous
    if previous and previous[0] == fingerprint:
        (_, success, message) = previous
        (st.success if success else st.error)(message)
    else:
        st.caption("Chưa kiểm tra kết nối với mô hình đã chọn.")


check_trial_access()
trial_store = None
trial_error = None
model_error = None
trial_models = [BASE_MODEL]
try:
    trial_store = create_store(trial_setting, APP_DIR)
except (StorageError, ValueError, OSError, sqlite3.Error) as exc:
    trial_error = str(exc)
configured_roboflow_model = trial_setting("ROBOFLOW_MODEL_ID") or BASE_MODEL
try:
    ROBOFLOW_MODEL_ID, trial_models = model_candidates(trial_store, trial_setting)
except ValueError:
    model_error = "Lỗi chọn mô hình Roboflow. Kiểm tra mã mô hình trong cấu hình."
except (StorageError, OSError, sqlite3.Error):
    model_error = "Lỗi chọn mô hình Roboflow. Chưa kiểm tra được bản ghi duyệt mô hình."


# Điều hướng do nút trong Thư viện ảnh yêu cầu được áp dụng trước khi tạo widget radio.
_pending_page = st.session_state.pop("_pending_page", None)
if _pending_page:
    st.session_state["main_page"] = _pending_page

# -----------------------------------------------------------------------------
# SIDEBAR & HEADER
# -----------------------------------------------------------------------------
if st.session_state.get("main_page") in {"Phân tích tổn thương lá", "Nhập số liệu thí nghiệm"}:
    st.session_state["main_page"] = "Tổng quan"

with st.sidebar:
    st.markdown("## 🌿 AgriAI 09")
    st.caption("Bản đồng bộ · Engine thuật toán")
    if trial_setting("AGRIAI_ACCESS_CODE") and st.button("Đăng xuất", key="logout09"):
        st.session_state.clear()
        st.rerun()
    st.divider()
    page = st.radio(
        "DANH MỤC",
        [
            "Theo dõi vườn",
            "Rà soát ảnh AI",
            "Tổng quan",
            "Quản lý thí nghiệm",
            "Tải ảnh theo thời điểm",
            "Thư viện ảnh",
            "Phân tích ảnh rệp",
            "Đánh giá mức độ rệp",
            "So sánh công thức",
            "Dữ liệu & sao lưu",
        ],
        label_visibility="visible",
        key="main_page",
    )
    st.divider()
    st.markdown("**Trạng thái mô hình**")
    has_roboflow_key = bool(get_roboflow_api_key())
    st.caption("Roboflow đã có khóa API." if has_roboflow_key else "Roboflow chưa có khóa API.")
    st.text(f"Mô hình cấu hình\n{configured_roboflow_model}")
    st.text(f"Mô hình đang dùng\n{ROBOFLOW_MODEL_ID}")
    render_roboflow_probe(trial_models, model_error)
    if (trial_setting("AGRIAI_BACKEND") or "local").lower() == "supabase":
        if st.button("Kiểm tra kết nối Supabase", key="supabase_probe"):
            if isinstance(trial_store, SupabaseStore):
                try:
                    trial_store.check_connection()
                except StorageError as exc:
                    st.error(str(exc))
                else:
                    st.success("Đọc được bảng dữ liệu và thông tin kho ảnh Supabase.")
            else:
                st.error(trial_error or "Chưa khởi tạo được kết nối Supabase.")
    st.caption("AgriAI Engine: thuật toán nội bộ · không cần API phân tích")
    st.caption(f"OpenAI tùy chọn: {'Bật (có phí)' if paid_analysis_enabled(trial_setting) else 'Tắt'}")
    st.divider()

st.markdown(
    '<div class="hero"><h1>🌿 AgriAI 09 Sync</h1>'
    '<p>Theo dõi mật độ rệp, phân tích ảnh và so sánh hiệu quả các công thức xử lý.</p></div>',
    unsafe_allow_html=True,
)

# Each view explicitly separates observational surveys and controlled experiments.
shared_pages = {"Thư viện ảnh", "Phân tích ảnh rệp", "Đánh giá mức độ rệp"}
source_garden = False
if page in shared_pages:
    source_garden = st.radio("Nguồn dữ liệu", ["Khảo sát vườn", "Hồ sơ thí nghiệm"], horizontal=True, key="shared_source_"+page) == "Khảo sát vườn"
research_head = None
research_error = None
research_chunks = set()
if (trial_setting("AGRIAI_BACKEND") or "local").lower() == "supabase":
    try:
        if trial_store is None:
            raise StorageError("Chưa kết nối được kho Supabase.")
        research_head = read_head(trial_store)
        research_workspace = tempfile.TemporaryDirectory(prefix="agriai-research-")
        DATA_DIR = Path(research_workspace.name)
        DB_PATH = DATA_DIR / "agriai_demo.sqlite3"
        UPLOAD_DIR, WEIGHTS_DIR = DATA_DIR / "uploads", DATA_DIR / "weights"
        open_research(trial_store, DATA_DIR, research_head, verified_chunks=research_chunks)
        previous_revision = st.session_state.get("research_revision")
        st.session_state["research_revision"] = research_head["revision"]
        if previous_revision and previous_revision != research_head["revision"]:
            st.session_state["research_refresh_notice"] = True
            st.rerun()
        if st.session_state.pop("research_refresh_notice", False):
            st.warning("Hồ sơ nghiên cứu đã đổi ở phiên khác. Kiểm tra dữ liệu mới rồi thực hiện lại thao tác.")
        init_db()
    except (StorageError, OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        research_error = str(exc) if isinstance(exc, StorageError) else "Chưa mở được bản nghiên cứu từ Supabase."
else:
    init_db()

# Read after the sidebar actions so the screen refreshes from the database.
garden_available = page in {"Theo dõi vườn", "Rà soát ảnh AI"} or source_garden
if research_error:
    st.warning(f"Hồ sơ nghiên cứu tạm khóa. {research_error}")
if research_error and not garden_available:
    if page == "Tổng quan" and trial_store is not None:
        try:
            render_shared_page(trial_store, page, ROBOFLOW_MODEL_ID, trial_infer if has_roboflow_key else None, trial_setting)
        except (StorageError, ValueError, OSError):
            st.error("Chưa đọc được dữ liệu vườn.")
    st.stop()
if not garden_available:
    experiments_df = read_experiments()
    experiment_photos_df = read_experiment_photos()

# -----------------------------------------------------------------------------
# PAGE 1 – OVERVIEW
# -----------------------------------------------------------------------------
if page in {"Theo dõi vườn", "Rà soát ảnh AI"}:
    if trial_error:
        st.error(trial_error)
    else:
        if model_error and page == "Rà soát ảnh AI":
            st.warning(model_error)
        infer = trial_infer if has_roboflow_key else None
        try:
            if page == "Theo dõi vườn":
                render_garden(trial_store, ROBOFLOW_MODEL_ID, infer, trial_setting)
            else:
                render_review(trial_store, infer, trial_models, trial_setting)
        except (StorageError, ValueError) as exc:
            st.error(str(exc))
        except (OSError, sqlite3.Error):
            st.error("Chưa đọc hoặc ghi được dữ liệu cục bộ. Kiểm tra thư mục lưu trữ.")

elif source_garden:
    if trial_error:
        st.error(trial_error)
    else:
        try:
            render_shared_page(trial_store,page,ROBOFLOW_MODEL_ID,trial_infer if has_roboflow_key else None,trial_setting)
        except (StorageError,ValueError):
            st.error("Không đọc được kho dữ liệu chung. Kiểm tra kết nối và cấu hình, không dùng số 0 thay cho dữ liệu lỗi.")

elif page == "Tổng quan":
    st.subheader("Tổng quan nghiên cứu")
    st.markdown("### Tổng quan vườn · AgriAI Engine")
    if trial_error:
        st.error(trial_error)
    else:
        try:
            render_shared_page(trial_store,page,ROBOFLOW_MODEL_ID,trial_infer if has_roboflow_key else None,trial_setting)
        except (StorageError,ValueError):
            st.error("Không đọc được kho vườn. Kiểm tra kết nối.")
    st.divider()
    st.markdown("### Hồ sơ nghiên cứu")
    st.markdown('<p class="section-note">Theo dõi thí nghiệm, mật độ rệp và kết quả xử lý.</p>', unsafe_allow_html=True)
    c1, c2, c3 = st.columns(3)
    c1.metric("Thí nghiệm đã tạo", len(experiments_df))
    c2.metric("Nhóm xử lý/đối chứng", int(len(read_experiment_groups())))
    c3.metric("Ảnh trong hồ sơ thí nghiệm", len(experiment_photos_df))
    if len(experiments_df) > 0:
        st.caption("Dữ liệu thí nghiệm mới được quản lý riêng theo mã thí nghiệm, nhóm, mốc thời gian, cây/lá và lần lặp. Bảng dữ liệu cũ vẫn được giữ nguyên.")

    st.markdown("#### Trạng thái nhận diện rệp")
    if has_roboflow_key:
        st.caption("Đã cấu hình khóa Roboflow. Số đếm AI được dùng khi ô thủ công để trống.")
    else:
        st.warning("Chưa cấu hình ROBOFLOW_API_KEY. Bạn vẫn có thể lưu ảnh và nhập số đếm thủ công.")

# -----------------------------------------------------------------------------
# PAGE 2 – EXPERIMENT MANAGEMENT
# -----------------------------------------------------------------------------
elif page == "Quản lý thí nghiệm":
    st.subheader("Quản lý thí nghiệm")
    st.markdown('<p class="section-note">Tạo mã thí nghiệm, nhóm đối chứng/công thức và các mốc chụp. Mỗi thí nghiệm tự có một nhóm đối chứng mặc định.</p>', unsafe_allow_html=True)
    tab_create, tab_groups, tab_thresholds, tab_progress, tab_delete = st.tabs([
        "Tạo thí nghiệm", "Nhóm xử lý & đối chứng", "Ngưỡng xanh-vàng-đỏ",
        "Tiến độ thu thập ảnh", "Xóa thí nghiệm",
    ])

    with tab_create:
        st.markdown("#### Thông tin chung")
        with st.form("create_experiment_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                exp_code = st.text_input("Mã thí nghiệm", value="TN-001", help="Ví dụ: TN-001. Mã này không được trùng.")
                exp_name = st.text_input("Tên thí nghiệm", value="Theo dõi biến động rệp theo nhóm xử lý")
                crop = st.text_input("Cây trồng", value="Chưa xác định")
                aphid_species = st.selectbox(
                    "Loài/nhóm rệp",
                    ["Chưa xác nhận", "Aphis gossypii", "Myzus persicae", "Brevicoryne brassicae", "Rệp sáp / nhóm khác – cần xác minh"],
                )
            with c2:
                start_date = st.date_input("Ngày bắt đầu", value=datetime.now().date())
                location = st.text_input("Địa điểm / khu vực mẫu", value="")
                time_unit = st.selectbox("Đơn vị mốc theo dõi", ["ngày", "giờ"], index=0)
                initial_replicates = st.number_input("Số lần lặp dự kiến cho mỗi nhóm", min_value=1, max_value=100, value=3, help="Điều chỉnh theo đề cương đã được giáo viên/người phụ trách phê duyệt.")
            followup_text = st.text_input(
                "Các mốc sau T0, cách nhau bằng dấu phẩy",
                value="1, 3, 5, 7" if time_unit == "ngày" else "6, 24, 48, 72",
                help="Ví dụ nếu chọn ngày: 1, 3, 5, 7. T0 được tạo tự động là mốc trước xử lý. Hãy sửa theo lịch theo dõi thực tế đã được duyệt.",
            )
            exp_notes = st.text_area("Ghi chú / điều kiện nghiên cứu", value="")
            create_submitted = st.form_submit_button("Tạo thí nghiệm và các mốc theo dõi", type="primary", use_container_width=True)
        if create_submitted:
            try:
                if not exp_code.strip() or not exp_name.strip() or not crop.strip():
                    raise ValueError("Cần nhập mã thí nghiệm, tên thí nghiệm và cây trồng.")
                parsed_values = []
                for item in followup_text.split(","):
                    item = item.strip()
                    if not item:
                        continue
                    value = float(item)
                    if value <= 0:
                        raise ValueError("Các mốc sau T0 phải là số dương.")
                    if value in parsed_values:
                        raise ValueError("Mốc thời gian bị lặp. Hãy nhập mỗi mốc một lần.")
                    parsed_values.append(value)
                parsed_values.sort()
                if not parsed_values:
                    raise ValueError("Hãy nhập ít nhất một mốc theo dõi sau T0.")
                new_id = create_experiment(
                    experiment_code=exp_code, experiment_name=exp_name, crop=crop,
                    aphid_species=aphid_species, start_date=start_date.isoformat(),
                    location=location, time_unit=time_unit, followup_values=parsed_values,
                    planned_replicates=int(initial_replicates), notes=exp_notes,
                )
                st.success(f"Đã tạo thí nghiệm {exp_code.upper()} và tự tạo nhóm đối chứng CTRL cùng {len(parsed_values) + 1} mốc thời gian.")
                st.info("Tiếp theo, mở tab 'Nhóm xử lý & đối chứng' để thêm các công thức A, B, C theo đề cương.")
                st.rerun()
            except sqlite3.IntegrityError:
                st.error("Mã thí nghiệm đã tồn tại. Hãy chọn mã khác.")
            except Exception as exc:
                st.error(f"Chưa tạo được thí nghiệm: {exc}")

    with tab_groups:
        current_experiments = read_experiments()
        if current_experiments.empty:
            st.info("Chưa có thí nghiệm. Hãy tạo thí nghiệm ở tab đầu tiên.")
        else:
            exp_ids = current_experiments["experiment_id"].tolist()
            selected_exp = st.selectbox(
                "Chọn thí nghiệm",
                exp_ids,
                format_func=lambda x: f"{current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_code'].iloc[0]} – {current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_name'].iloc[0]}",
                key="group_manage_exp",
            )
            selected_exp_row = current_experiments[current_experiments["experiment_id"] == selected_exp].iloc[0]
            st.caption(f"Cây trồng: {selected_exp_row['crop']} · Loài rệp: {selected_exp_row['aphid_species']} · Bắt đầu: {selected_exp_row['start_date']}")
            render_group_form(selected_exp)

            groups_now = read_experiment_groups(selected_exp)
            times_now = read_experiment_timepoints(selected_exp)
            st.markdown("#### Các nhóm của thí nghiệm")
            if not groups_now.empty:
                group_cols = ["group_code", "group_name", "group_type", "formula", "ratio", "batch_code", "planned_replicates", "application_rate", "application_method", "application_interval"]
                st.dataframe(groups_now[group_cols], use_container_width=True, hide_index=True)
            st.markdown("#### Các mốc theo dõi")
            if not times_now.empty:
                st.dataframe(times_now[["timepoint_code", "timepoint_label", "time_value", "time_unit"]], use_container_width=True, hide_index=True)
            st.caption("Nhóm CTRL là đối chứng không xử lý và được theo dõi tại các mốc giống các nhóm xử lý. Không xóa hoặc bỏ qua đối chứng khi tổng hợp dữ liệu.")

    with tab_thresholds:
        current_experiments = read_experiments()
        if current_experiments.empty:
            st.info("Hãy tạo thí nghiệm trước khi cấu hình ngưỡng quản lý rệp.")
        else:
            threshold_exp_id = st.selectbox(
                "Thí nghiệm cần cấu hình ngưỡng", current_experiments["experiment_id"].tolist(),
                format_func=lambda x: f"{current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_code'].iloc[0]} – {current_experiments.loc[current_experiments['experiment_id'] == x, 'crop'].iloc[0]}",
                key="threshold_exp_id",
            )
            threshold_row = current_experiments[current_experiments["experiment_id"] == threshold_exp_id].iloc[0]
            st.info("Ngưỡng được cấu hình theo số rệp trung bình trên một lá/mẫu quan sát. AgriAI không tự đặt ngưỡng chung vì ngưỡng phụ thuộc cây trồng, giai đoạn và điều kiện canh tác.")
            with st.form("aphid_thresholds_form"):
                t1, t2 = st.columns(2)
                with t1:
                    yellow_value = st.number_input(
                        "Ngưỡng vàng (rệp/lá)", min_value=0.0, max_value=100000.0,
                        value=float(threshold_row.get("yellow_threshold_per_leaf")) if pd.notna(threshold_row.get("yellow_threshold_per_leaf")) else 0.0, step=1.0,
                        help="Mật độ bắt đầu cần theo dõi sát. Nhập theo tài liệu/hướng dẫn phù hợp với cây trồng.",
                    )
                with t2:
                    red_value = st.number_input(
                        "Ngưỡng đỏ (rệp/lá)", min_value=0.0, max_value=100000.0,
                        value=float(threshold_row.get("red_threshold_per_leaf")) if pd.notna(threshold_row.get("red_threshold_per_leaf")) else 0.0, step=1.0,
                        help="Ngưỡng hành động đã được người phụ trách nghiên cứu xác định.",
                    )
                threshold_reference = st.text_input(
                    "Nguồn xác định ngưỡng", value=str(threshold_row.get("threshold_reference")) if pd.notna(threshold_row.get("threshold_reference")) else "",
                    help="Ví dụ: tài liệu khuyến nông, hướng dẫn chuyên môn hoặc đề cương đã được phê duyệt.",
                )
                threshold_notes = st.text_area("Ghi chú về điều kiện áp dụng", value=str(threshold_row.get("threshold_notes")) if pd.notna(threshold_row.get("threshold_notes")) else "")
                threshold_submit = st.form_submit_button("Lưu ngưỡng cho thí nghiệm", type="primary")
            if threshold_submit:
                try:
                    update_experiment_thresholds(threshold_exp_id, yellow_value, red_value, threshold_reference, threshold_notes)
                    st.success("Đã lưu ngưỡng xanh – vàng – đỏ cho thí nghiệm.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Không lưu được ngưỡng: {exc}")
            if pd.notna(threshold_row.get("yellow_threshold_per_leaf")) and pd.notna(threshold_row.get("red_threshold_per_leaf")):
                st.caption(f"Đang áp dụng: Xanh < {threshold_row['yellow_threshold_per_leaf']:g}; Vàng từ {threshold_row['yellow_threshold_per_leaf']:g} đến dưới {threshold_row['red_threshold_per_leaf']:g}; Đỏ ≥ {threshold_row['red_threshold_per_leaf']:g} rệp/lá.")

    with tab_progress:
        current_experiments = read_experiments()
        if current_experiments.empty:
            st.info("Chưa có thí nghiệm để thống kê tiến độ.")
        else:
            selected_progress_exp = st.selectbox(
                "Thí nghiệm cần xem tiến độ", current_experiments["experiment_id"].tolist(),
                format_func=lambda x: f"{current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_code'].iloc[0]} – {current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_name'].iloc[0]}",
                key="progress_exp",
            )
            groups_now = read_experiment_groups(selected_progress_exp)
            times_now = read_experiment_timepoints(selected_progress_exp)
            photos_now = read_experiment_photos(selected_progress_exp)
            if groups_now.empty or times_now.empty:
                st.info("Thí nghiệm chưa có đủ nhóm hoặc mốc thời gian.")
            else:
                matrix = pd.DataFrame(0, index=groups_now["group_code"], columns=times_now["timepoint_code"])
                if not photos_now.empty:
                    counts = photos_now.groupby(["group_code", "timepoint_code"]).size()
                    for (gcode, tcode), count in counts.items():
                        if gcode in matrix.index and tcode in matrix.columns:
                            matrix.loc[gcode, tcode] = int(count)
                st.markdown("**Số ảnh đã tải theo từng nhóm và mốc**")
                st.dataframe(matrix, use_container_width=True)
                st.caption("Ô có số 0 nghĩa là chưa có ảnh được lưu tại nhóm/mốc đó. Đây là kiểm tra độ đầy đủ dữ liệu, không phải kết quả hiệu quả chế phẩm.")
                st.metric("Tổng ảnh đã lưu cho thí nghiệm", len(photos_now))

    with tab_delete:
        current_experiments = read_experiments()
        if current_experiments.empty:
            st.info("Không có thí nghiệm nào để xóa.")
        else:
            delete_exp_id = st.selectbox(
                "Chọn thí nghiệm cần xóa", current_experiments["experiment_id"].tolist(),
                format_func=lambda x: f"{current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_code'].iloc[0]} – {current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_name'].iloc[0]}",
                key="delete_exp_id",
            )
            delete_exp_row = current_experiments[current_experiments["experiment_id"] == delete_exp_id].iloc[0]
            exp_photo_count = int((read_experiment_photos(delete_exp_id)).shape[0])
            exp_group_count = int((read_experiment_groups(delete_exp_id)).shape[0])
            st.warning(f"Xóa thí nghiệm {delete_exp_row['experiment_code']} sẽ xóa {exp_group_count} nhóm, các mốc theo dõi, {exp_photo_count} hồ sơ ảnh và các tệp ảnh chỉ được hồ sơ đó sử dụng. Thao tác không thể hoàn tác.")
            delete_code_confirm = st.text_input("Nhập lại chính xác mã thí nghiệm để xác nhận", key="delete_exp_code_confirm")
            if st.button("Xóa toàn bộ thí nghiệm đã chọn", type="secondary", disabled=(delete_code_confirm.strip().upper() != str(delete_exp_row['experiment_code']).upper())):
                try:
                    delete_experiment(delete_exp_id)
                    st.success("Đã xóa thí nghiệm và dữ liệu phụ thuộc.")
                    st.rerun()
                except Exception as exc:
                    st.error(f"Không xóa được thí nghiệm: {exc}")

# -----------------------------------------------------------------------------
# PAGE 3 – UPLOAD PHOTOS BY EXPERIMENT / GROUP / TIMEPOINT
# -----------------------------------------------------------------------------
elif page == "Tải ảnh theo thời điểm":
    st.subheader("Tải ảnh theo nhóm và mốc thời gian")
    st.markdown('<p class="section-note">Ảnh được lưu trực tiếp vào hồ sơ thí nghiệm. Có thể yêu cầu AI phân tích ngay trong cùng lượt tải; kết quả sẽ xuất hiện ở Thư viện ảnh và có thể sửa/xóa tại đó.</p>', unsafe_allow_html=True)
    st.info("Tải ảnh đối chứng ở T0, T1, T2... giống như các nhóm xử lý. Mỗi lượt tải nên gồm ảnh cùng nhóm, cùng mốc và cùng mã cây/lá. Kết quả AI là tham khảo và cần kiểm tra thủ công.")
    st.warning("Lưu ý về mô hình hiện tại: qua thử nghiệm của bạn, mô hình Aphids – Jrichi99 nhận diện rệp trắng tốt hơn rệp đen. Ảnh rệp đen có thể bị bỏ sót; không coi kết quả 0 là bằng chứng chắc chắn không có rệp.")
    st.caption("Đơn vị lấy mẫu là tổ hợp lần lặp + mã cây + mã lá trong một nhóm và một mốc. Nhiều ảnh của cùng một lá được gộp thành một mẫu; lá khác nhau phải có mã lá riêng.")
    current_experiments = read_experiments()
    if current_experiments.empty:
        st.warning("Bạn chưa tạo thí nghiệm. Hãy vào 'Quản lý thí nghiệm' để tạo thí nghiệm, nhóm CTRL và lịch mốc trước.")
    else:
        exp_ids = current_experiments["experiment_id"].tolist()
        selected_exp = st.selectbox(
            "1. Chọn thí nghiệm", exp_ids,
            format_func=lambda x: f"{current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_code'].iloc[0]} – {current_experiments.loc[current_experiments['experiment_id'] == x, 'experiment_name'].iloc[0]}",
            key="upload_exp",
        )
        groups_now = read_experiment_groups(selected_exp)
        times_now = read_experiment_timepoints(selected_exp)
        if groups_now.empty or times_now.empty:
            st.warning("Thí nghiệm này chưa có nhóm hoặc mốc theo dõi. Hãy hoàn thiện ở trang Quản lý thí nghiệm.")
        else:
            only_controls = groups_now["group_type"].map(normalize_group_type).eq("Đối chứng").all()
            if only_controls:
                st.info("Thí nghiệm hiện chỉ có nhóm đối chứng CTRL. Mở mục bên dưới để thêm công thức rồi chọn nhóm cho ảnh.")
            with st.expander("Thêm nhóm xử lý / công thức cho thí nghiệm này", expanded=bool(only_controls)):
                render_group_form(selected_exp)
            shared_files=[]
            if trial_store:
                try:
                    shared_files=research_reuse_picker(trial_store)
                except (StorageError,ValueError):
                    st.warning("Không đọc được kho ảnh chung.")
            with st.form("experiment_photo_upload_form", clear_on_submit=True):
                c1, c2 = st.columns(2)
                with c1:
                    selected_group_id = st.selectbox(
                        "2. Nhóm xử lý / đối chứng", groups_now["group_id"].tolist(),
                        format_func=lambda x: f"{groups_now.loc[groups_now['group_id'] == x, 'group_code'].iloc[0]} – {groups_now.loc[groups_now['group_id'] == x, 'group_name'].iloc[0]}",
                    )
                    selected_timepoint_id = st.selectbox(
                        "3. Mốc thời gian", times_now["timepoint_id"].tolist(),
                        format_func=lambda x: f"{times_now.loc[times_now['timepoint_id'] == x, 'timepoint_code'].iloc[0]} – {times_now.loc[times_now['timepoint_id'] == x, 'timepoint_label'].iloc[0]}",
                    )
                    replicate_no = st.number_input("4. Lần lặp", min_value=1, max_value=100, value=1, step=1)
                    plant_code = st.text_input("5. Mã cây / mẫu", value="C01")
                    leaf_code = st.text_input("6. Mã lá", value="L01")
                with c2:
                    capture_date = st.date_input("Ngày chụp", value=datetime.now().date())
                    capture_time = st.time_input("Giờ chụp", value=datetime.now().time().replace(second=0, microsecond=0))
                    image_purpose = st.selectbox("Mục đích ảnh", ["Theo dõi mật độ rệp", "Đếm rệp", "Ảnh tư liệu"])
                    camera_view = st.selectbox("Góc / mặt chụp", ["Mặt dưới lá", "Mặt trên lá", "Toàn bộ lá", "Cận cảnh vùng có rệp", "Toàn cây", "Khác"])
                image_notes = st.text_area("Ghi chú ảnh", value="")
                manual_count_text = st.text_input(
                    "Số rệp đếm thủ công (không bắt buộc)",
                    value="",
                    placeholder="Để trống để dùng kết quả AI",
                    help="Nhập số rệp bạn tự đếm. Số 0 hợp lệ. Nếu để trống, hệ thống dùng số AI sau khi phân tích.",
                )
                uploaded_images = st.file_uploader(
                    "7. Chọn ảnh JPG / PNG / WEBP của cùng một mẫu lá",
                    type=["jpg", "jpeg", "png", "webp"], accept_multiple_files=True,
                    help="Các ảnh trong lượt tải dùng chung nhóm, mốc, lần lặp, mã cây và mã lá. Chỉ chọn nhiều ảnh nếu đó là nhiều góc chụp của cùng một lá; lá khác nhau cần mã lá riêng và lượt tải riêng.",
                )
                auto_ai_analyze = st.checkbox(
                    "Tự động gửi từng ảnh đến AI sau khi lưu", value=aphid_model_ready, disabled=not aphid_model_ready,
                    help="AI sẽ phân tích từng ảnh đã lưu và ghi kết quả vào đúng hồ sơ ảnh. Bỏ chọn nếu ảnh có rệp đen hoặc không phù hợp với mô hình hiện tại.",
                )
                auto_ai_confidence = st.slider(
                    "Ngưỡng tin cậy khi tự động phân tích", 0.05, 0.90, 0.25, 0.05,
                    help="Ngưỡng thấp có thể tăng nhận nhầm; không khắc phục được việc mô hình chưa học loại rệp trong ảnh.",
                )
                upload_submitted = st.form_submit_button("Lưu ảnh vào hồ sơ thí nghiệm", type="primary", use_container_width=True)

            if uploaded_images:
                st.caption(f"Đã chọn {len(uploaded_images)} ảnh. Tất cả ảnh trong lượt này sẽ gắn chung một mã lá; nếu là lá khác nhau, hãy tải từng lá trong lượt riêng.")
                preview_cols = st.columns(min(4, len(uploaded_images)))
                for idx, image_file in enumerate(uploaded_images[:4]):
                    try:
                        preview_cols[idx % len(preview_cols)].image(image_file, caption=image_file.name, use_container_width=True)
                    except Exception:
                        pass

            if upload_submitted:
                uploaded_images=list(uploaded_images or [])+shared_files
                try:
                    manual_count_value = parse_optional_aphid_count(manual_count_text)
                    manual_count_error = None
                except ValueError as count_exc:
                    manual_count_value = None
                    manual_count_error = str(count_exc)
                if manual_count_error:
                    st.error(manual_count_error)
                elif manual_count_value is not None and uploaded_images and len(uploaded_images) > 1:
                    st.error("Khi tải nhiều ảnh, hãy để trống số thủ công lúc tải. Sau khi lưu, nhập riêng cho từng ảnh ngay bên dưới.")
                elif not plant_code.strip() or not leaf_code.strip():
                    st.error("Cần nhập mã cây và mã lá trước khi lưu ảnh.")
                elif not uploaded_images:
                    st.error("Bạn chưa chọn ảnh.")
                else:
                    auto_ai_analyze = auto_ai_analyze and bool(get_roboflow_api_key())
                    exp_row = current_experiments[current_experiments["experiment_id"] == selected_exp].iloc[0]
                    group_row = groups_now[groups_now["group_id"] == selected_group_id].iloc[0]
                    time_row = times_now[times_now["timepoint_id"] == selected_timepoint_id].iloc[0]
                    saved_count = 0
                    duplicate_count = 0
                    ai_success_count = 0
                    ai_failed = []
                    failed = []
                    saved_photo_ids = []
                    for image_file in uploaded_images:
                        try:
                            payload = image_file.getvalue()
                            if len(payload) > 15 * 1024 * 1024:
                                failed.append(f"{image_file.name}: vượt quá 15 MiB.")
                                continue
                            image_hash = hashlib.sha256(payload).hexdigest()
                            if experiment_photo_hash_exists(selected_exp, image_hash):
                                duplicate_count += 1
                                continue
                            with Image.open(io.BytesIO(payload)) as check_image:
                                check_image.verify()
                            with Image.open(io.BytesIO(payload)) as check_image:
                                width, height = check_image.size
                                rgb_image = check_image.convert("RGB")

                            saved_path = save_experiment_photo_file(
                                image_file, exp_row["experiment_code"],
                                group_row["group_code"], time_row["timepoint_code"], payload,
                            )
                            photo_id = uuid.uuid4().hex
                            ai_aphid_count = None
                            ai_confidence = None
                            ai_model = None
                            ai_note = None
                            annotated_image_path = None
                            analysis_status = "Chưa phân tích"

                            if auto_ai_analyze:
                                try:
                                    ai_aphid_count, ai_confidence, annotated_image, ai_note = run_shared_research_model(
                                        payload, float(auto_ai_confidence)
                                    )
                                    annotated_image_path = save_pil_image(annotated_image, f"exp_ai_{photo_id[:10]}")
                                    ai_model = f"Roboflow: {ROBOFLOW_MODEL_ID}"
                                    analysis_status = "AI đã phân tích - cần kiểm tra"
                                    ai_success_count += 1
                                except Exception as ai_exc:
                                    analysis_status = "Đã lưu - AI chưa phân tích được"
                                    ai_note = "Chưa nhận được kết quả. Kiểm tra nhãn mô hình, API và kết nối."
                                    if isinstance(ai_exc, (DetectionError, RoboflowBatchError)):
                                        detail = str(ai_exc)
                                    else:
                                        detail = f"C · Chưa lưu được kết quả ({type(ai_exc).__name__})."
                                    ai_failed.append(f"{image_file.name}: {detail}")

                            try:
                                add_experiment_photo({
                                    "photo_id": photo_id,
                                    "experiment_id": selected_exp,
                                    "group_id": selected_group_id,
                                    "timepoint_id": selected_timepoint_id,
                                    "replicate_no": int(replicate_no),
                                    "plant_code": plant_code.strip(),
                                    "leaf_code": leaf_code.strip(),
                                    "capture_date": capture_date.isoformat(),
                                    "capture_time": capture_time.strftime("%H:%M:%S"),
                                    "image_purpose": image_purpose,
                                    "camera_view": camera_view,
                                    "original_filename": image_file.name,
                                    "image_path": saved_path,
                                    "file_sha256": image_hash,
                                    "image_width": int(width),
                                    "image_height": int(height),
                                    "ai_aphid_count": ai_aphid_count,
                                    "manual_aphid_count": manual_count_value,
                                    "ai_confidence": ai_confidence,
                                    "ai_model": ai_model,
                                    "ai_count_approved": 1 if ai_aphid_count is not None else 0,
                                    "analysis_status": analysis_status,
                                    "notes": image_notes.strip(),
                                    "created_at": datetime.now().isoformat(timespec="seconds"),
                                    "annotated_image_path": annotated_image_path,
                                    "ai_note": ai_note,
                                })
                                saved_count += 1
                                saved_photo_ids.append(photo_id)
                            except Exception:
                                saved_file = resolve_saved_path(saved_path)
                                if saved_file:
                                    saved_file.unlink(missing_ok=True)
                                if annotated_image_path:
                                    annotated_file = resolve_saved_path(annotated_image_path)
                                    if annotated_file:
                                        annotated_file.unlink(missing_ok=True)
                                raise
                        except Exception as exc:
                            failed.append(f"{image_file.name}: {exc}")

                    if saved_count:
                        st.session_state["recent_uploaded_photo_ids"] = saved_photo_ids
                        st.success(f"Đã lưu {saved_count} ảnh vào đúng thí nghiệm / nhóm / mốc thời gian.")
                    if auto_ai_analyze:
                        st.info(f"AI đã xử lý thành công {ai_success_count}/{saved_count} ảnh. Các kết quả được gắn vào chính hồ sơ ảnh, không tạo bản ghi ảnh rời.")
                    if duplicate_count:
                        st.warning(f"Bỏ qua {duplicate_count} ảnh trùng đã có trong thí nghiệm này.")
                    if ai_failed:
                        st.warning("Một số ảnh đã lưu nhưng AI chưa phân tích được:\n- " + "\n- ".join(ai_failed))
                    if failed:
                        st.error("Một số ảnh chưa lưu được:\n- " + "\n- ".join(failed))
                    if saved_count:
                        st.caption("Kết quả và ô nhập số đếm thủ công sẽ xuất hiện ngay bên dưới; không cần chuyển sang mục khác.")

            # Keep the latest upload results on this page so manual verification stays in the same workflow.
            recent_upload_ids = st.session_state.get("recent_uploaded_photo_ids", [])
            if recent_upload_ids:
                current_upload_records = read_experiment_photos(selected_exp)
                if not current_upload_records.empty:
                    current_upload_records = current_upload_records[
                        current_upload_records["photo_id"].astype(str).isin([str(x) for x in recent_upload_ids])
                    ]
                    if not current_upload_records.empty:
                        st.divider()
                        st.markdown("### Kết quả AI và nhập số đếm thủ công")
                        st.caption("Nhập số thủ công ngay tại đây nếu AI đếm sai. Để trống để dùng số AI. Dữ liệu được lưu vào cùng hồ sơ ảnh và tự đồng bộ với thư viện, đánh giá xanh–vàng–đỏ và so sánh công thức.")
                        for record in current_upload_records.to_dict("records"):
                            photo_id = str(record["photo_id"])
                            with st.container(border=True):
                                result_cols = st.columns([3, 2])
                                with result_cols[0]:
                                    marked_image = resolve_saved_path(record.get("annotated_image_path"))
                                    if marked_image:
                                        st.image(str(marked_image), caption="Kết quả nhận diện của AI", use_container_width=True)
                                    else:
                                        original = resolve_saved_path(record.get("image_path"))
                                        if original:
                                            st.image(str(original), caption="Ảnh gốc", use_container_width=True)
                                        if pd.notna(record.get("ai_aphid_count")):
                                            st.caption("Chưa tìm thấy ảnh đánh dấu đã lưu cho hồ sơ này.")
                                with result_cols[1]:
                                    ai_value = record.get("ai_aphid_count")
                                    manual_value = record.get("manual_aphid_count")
                                    st.write(f"**{record.get('original_filename', 'Ảnh')}**")
                                    if pd.notna(ai_value):
                                        st.metric("AI phát hiện", int(ai_value))
                                        if pd.notna(record.get("ai_confidence")):
                                            st.caption(f"Độ tin cậy trung bình: {float(record['ai_confidence']):.1%}")
                                    else:
                                        st.info("Ảnh chưa có kết quả AI. Bạn có thể nhập số thủ công tại đây hoặc chạy AI sau.")
                                    inline_manual_default = str(int(manual_value)) if pd.notna(manual_value) else ""
                                    with st.form(f"inline_manual_count_form_{photo_id}"):
                                        inline_manual_text = st.text_input(
                                            "Số rệp đếm thủ công (để trống để dùng AI)",
                                            value=inline_manual_default,
                                            placeholder="Để trống để dùng kết quả AI",
                                            key=f"inline_manual_count_{photo_id}",
                                        )
                                        inline_save = st.form_submit_button("Lưu số đếm cho ảnh này", type="primary")
                                    if inline_save:
                                        try:
                                            inline_count = parse_optional_aphid_count(inline_manual_text)
                                            update_experiment_photo(photo_id, {
                                                "manual_aphid_count": inline_count,
                                                "ai_count_approved": 1 if pd.notna(ai_value) else 0,
                                                "analysis_status": "Đã nhập số đếm thủ công" if inline_count is not None else ("AI được dùng khi không có số thủ công" if pd.notna(ai_value) else "Chưa có số đếm"),
                                            })
                                            st.success("Đã lưu số đếm. Các trang khác sẽ dùng đúng giá trị trong hồ sơ ảnh này.")
                                            st.rerun()
                                        except ValueError as count_exc:
                                            st.error(str(count_exc))
                                        except Exception as save_exc:
                                            st.error(f"Không lưu được số đếm: {save_exc}")

    st.divider()
    st.markdown("#### Ảnh đã lưu gần đây")
    recent_photos = read_experiment_photos()
    if not recent_photos.empty and "created_at" in recent_photos.columns:
        recent_photos = recent_photos.sort_values("created_at", ascending=False)
    if recent_photos.empty:
        st.info("Chưa có ảnh thuộc hồ sơ thí nghiệm.")
    else:
        display_cols = ["experiment_code", "group_code", "timepoint_code", "replicate_no", "plant_code", "leaf_code", "original_filename", "analysis_status", "ai_aphid_count", "manual_aphid_count"]
        st.dataframe(recent_photos[display_cols].head(20), use_container_width=True, hide_index=True)

# PAGE 4 – SAVED IMAGE GALLERY
# -----------------------------------------------------------------------------
elif page == "Thư viện ảnh":
    st.subheader("Thư viện ảnh đã lưu")
    st.caption("Nguồn hồ sơ thí nghiệm: xem ảnh gốc/kết quả AI, sửa thông tin, phân tích lại hoặc xóa hồ sơ ảnh.")
    with st.container():
        gallery_experiment_photos = read_experiment_photos()
        if gallery_experiment_photos.empty:
            st.info("Chưa có ảnh được lưu theo thí nghiệm. Hãy tải ảnh trong mục 'Tải ảnh theo thời điểm'.")
        else:
            search_exp_photo = st.text_input("Tìm ảnh theo thí nghiệm / nhóm / mốc / cây / lá / tên file", key="gallery_exp_search").strip().casefold()
            photo_rows = gallery_experiment_photos.to_dict("records")
            if search_exp_photo:
                photo_rows = [r for r in photo_rows if search_exp_photo in " ".join(str(r.get(k, "")) for k in ("experiment_code", "group_code", "timepoint_code", "plant_code", "leaf_code", "original_filename", "analysis_status")).casefold()]
            st.metric("Số hồ sơ ảnh", len(photo_rows))
            if photo_rows:
                per_page = st.selectbox("Số hồ sơ hiển thị mỗi trang", [4, 8, 12, 20], index=1, key="gallery_exp_per_page")
                max_page = max(1, (len(photo_rows) + int(per_page) - 1) // int(per_page))
                if int(st.session_state.get("gallery_exp_page", 1)) > max_page:
                    st.session_state["gallery_exp_page"] = 1
                page_no = st.number_input("Trang thư viện", min_value=1, max_value=max_page, value=int(st.session_state.get("gallery_exp_page", 1)), step=1, key="gallery_exp_page")
                start_row = (int(page_no) - 1) * int(per_page)
                photo_rows = photo_rows[start_row:start_row + int(per_page)]
            for row in photo_rows:
                photo_id = str(row["photo_id"])
                title = f"{row['experiment_code']} · {row['group_code']} · {row['timepoint_code']} · {row['plant_code']}/{row['leaf_code']}"
                with st.expander(f"{title} — {row['original_filename']} — {row['analysis_status']}", expanded=False):
                    img_col1, img_col2 = st.columns(2)
                    original_path = resolve_saved_path(row.get("image_path"))
                    annotated_path = resolve_saved_path(row.get("annotated_image_path"))
                    with img_col1:
                        if original_path:
                            st.image(str(original_path), caption="Ảnh gốc", use_container_width=True)
                        else:
                            st.warning("Không tìm thấy ảnh gốc trên máy chủ.")
                    with img_col2:
                        if annotated_path:
                            st.image(str(annotated_path), caption="Kết quả AI đã đánh dấu", use_container_width=True)
                        else:
                            st.info("Ảnh này chưa có ảnh AI đánh dấu.")
                    count_view = add_count_source_columns(pd.DataFrame([row])).iloc[0]
                    ai_cols = st.columns(4)
                    with ai_cols[0]:
                        st.metric("AI phát hiện", row.get("ai_aphid_count") if pd.notna(row.get("ai_aphid_count")) else "—")
                    with ai_cols[1]:
                        conf_value = row.get("ai_confidence")
                        st.metric("Độ tin cậy TB", f"{float(conf_value):.1%}" if pd.notna(conf_value) else "—")
                    with ai_cols[2]:
                        st.metric("Đếm thủ công", row.get("manual_aphid_count") if pd.notna(row.get("manual_aphid_count")) else "—")
                    with ai_cols[3]:
                        used_value = count_view.get("count_used")
                        used_source = str(count_view.get("count_source_used", ""))
                        st.metric("Số dùng thống kê", int(used_value) if pd.notna(used_value) else "—")
                        st.caption(used_source)
                    if row.get("ai_note") and pd.notna(row.get("ai_note")):
                        st.caption(f"Ghi chú AI: {row['ai_note']}")

                    with st.form(f"edit_exp_photo_form_{photo_id}"):
                        st.markdown("**Sửa thông tin hồ sơ ảnh**")
                        e1, e2, e3 = st.columns(3)
                        with e1:
                            edit_replicate = st.number_input("Lần lặp", min_value=1, max_value=100, value=int(row.get("replicate_no") or 1), key=f"edit_rep_{photo_id}")
                            edit_plant = st.text_input("Mã cây / mẫu", value=str(row.get("plant_code") or ""), key=f"edit_plant_{photo_id}")
                            edit_leaf = st.text_input("Mã lá", value=str(row.get("leaf_code") or ""), key=f"edit_leaf_{photo_id}")
                        edit_groups = read_experiment_groups(str(row.get("experiment_id")))
                        edit_timepoints = read_experiment_timepoints(str(row.get("experiment_id")))
                        with e2:
                            edit_group_options = edit_groups["group_id"].astype(str).tolist()
                            edit_time_options = edit_timepoints["timepoint_id"].astype(str).tolist()
                            current_group_id = str(row.get("group_id"))
                            current_timepoint_id = str(row.get("timepoint_id"))
                            edit_group_id = st.selectbox("Nhóm", edit_group_options, index=edit_group_options.index(current_group_id) if current_group_id in edit_group_options else 0, format_func=lambda x: f"{edit_groups.loc[edit_groups['group_id'].astype(str) == str(x), 'group_code'].iloc[0]} – {edit_groups.loc[edit_groups['group_id'].astype(str) == str(x), 'group_name'].iloc[0]}", key=f"edit_group_{photo_id}")
                            edit_timepoint_id = st.selectbox("Mốc thời gian", edit_time_options, index=edit_time_options.index(current_timepoint_id) if current_timepoint_id in edit_time_options else 0, format_func=lambda x: f"{edit_timepoints.loc[edit_timepoints['timepoint_id'].astype(str) == str(x), 'timepoint_code'].iloc[0]} – {edit_timepoints.loc[edit_timepoints['timepoint_id'].astype(str) == str(x), 'timepoint_label'].iloc[0]}", key=f"edit_tp_{photo_id}")
                            edit_date = st.text_input("Ngày chụp (YYYY-MM-DD)", value=str(row.get("capture_date") or ""), key=f"edit_date_{photo_id}")
                            edit_time = st.text_input("Giờ chụp (HH:MM:SS)", value=str(row.get("capture_time") or ""), key=f"edit_time_{photo_id}")
                            purpose_options = ["Theo dõi mật độ rệp", "Đếm rệp", "Ảnh tư liệu"]
                            current_purpose = str(row.get("image_purpose") or purpose_options[0])
                            if current_purpose not in purpose_options:
                                purpose_options.append(current_purpose)
                            edit_purpose = st.selectbox("Mục đích ảnh", purpose_options, index=purpose_options.index(current_purpose), key=f"edit_purpose_{photo_id}")
                        with e3:
                            view_options = ["Mặt dưới lá", "Mặt trên lá", "Toàn bộ lá", "Cận cảnh vùng có rệp", "Toàn cây", "Khác"]
                            current_view = str(row.get("camera_view") or view_options[0])
                            if current_view not in view_options:
                                view_options.append(current_view)
                            edit_view = st.selectbox("Góc / mặt chụp", view_options, index=view_options.index(current_view), key=f"edit_view_{photo_id}")
                            ai_count_value = row.get("ai_aphid_count")
                            current_manual_text = str(int(row.get("manual_aphid_count"))) if pd.notna(row.get("manual_aphid_count")) else ""
                            edit_manual_count_text = st.text_input(
                                "Số rệp đếm thủ công (để trống để dùng AI)",
                                value=current_manual_text,
                                placeholder="Để trống để dùng kết quả AI",
                                key=f"edit_manual_count_{photo_id}",
                            )
                            st.caption("Số thủ công được ưu tiên; để trống thì dùng kết quả AI nếu có.")
                        edit_notes = st.text_area("Ghi chú", value=str(row.get("notes") or ""), key=f"edit_notes_{photo_id}")
                        edit_submitted = st.form_submit_button("Lưu thay đổi", type="primary", use_container_width=True)
                    if edit_submitted:
                        try:
                            datetime.strptime(edit_date.strip(), "%Y-%m-%d")
                            if edit_time.strip():
                                datetime.strptime(edit_time.strip(), "%H:%M:%S")
                            edit_manual_count_value = parse_optional_aphid_count(edit_manual_count_text)
                            update_experiment_photo(photo_id, {
                                "group_id": str(edit_group_id), "timepoint_id": str(edit_timepoint_id),
                                "replicate_no": int(edit_replicate), "plant_code": edit_plant.strip(),
                                "leaf_code": edit_leaf.strip(), "capture_date": edit_date.strip(),
                                "capture_time": edit_time.strip(), "image_purpose": edit_purpose,
                                "camera_view": edit_view,
                                "manual_aphid_count": edit_manual_count_value,
                                "ai_count_approved": 1 if pd.notna(ai_count_value) else 0,
                                "notes": edit_notes.strip(),
                            })
                            st.success("Đã cập nhật thông tin ảnh.")
                            st.rerun()
                        except ValueError as exc:
                            st.error(f"Không lưu được. Kiểm tra ngày/giờ hoặc dữ liệu nhập: {exc}")

                    action1, action2 = st.columns(2)
                    with action1:
                        if st.button("Mở phân tích AI cho ảnh này", key=f"open_ai_{photo_id}", use_container_width=True):
                            st.session_state["selected_experiment_photo_id"] = photo_id
                            st.session_state.pop("saved_ai_photo_selector", None)
                            st.session_state["_pending_page"] = "Phân tích ảnh rệp"
                            st.rerun()
                    with action2:
                        confirm_delete = st.checkbox("Xác nhận xóa hồ sơ và tệp ảnh này", key=f"confirm_delete_{photo_id}")
                        if st.button("Xóa ảnh", key=f"delete_exp_photo_{photo_id}", type="secondary", use_container_width=True):
                            if not confirm_delete:
                                st.warning("Hãy đánh dấu xác nhận trước khi xóa.")
                            else:
                                try:
                                    delete_experiment_photo(photo_id)
                                    st.success("Đã xóa hồ sơ ảnh. Tệp ảnh chỉ bị xóa nếu không còn bản ghi khác sử dụng.")
                                    st.rerun()
                                except Exception as exc:
                                    st.error(f"Không xóa được ảnh: {exc}")

    st.caption("Ảnh và kết quả AI kiểu cũ vẫn được bảo lưu trong kho dữ liệu lịch sử; có thể xuất hoặc xóa trong mục 'Dữ liệu & sao lưu'.")

# PAGE 5 – APHID AI
# -----------------------------------------------------------------------------
elif page == "Phân tích ảnh rệp":
    st.subheader("Phân tích AI trên ảnh đã lưu")
    st.caption("Nguồn hồ sơ thí nghiệm đang chọn. Trang này xử lý ảnh đã có trong hồ sơ thí nghiệm. Kết quả được cập nhật vào đúng hồ sơ ảnh, không tạo bản ghi ảnh độc lập.")
    st.warning("Mô hình Aphids – Jrichi99 hiện nhận diện rệp trắng tốt hơn rệp đen theo thử nghiệm của bạn. Kết quả 0 hoặc khung nhận diện sai không được xem là số liệu thực tế nếu chưa kiểm tra.")
    saved_photos = read_experiment_photos()
    if saved_photos.empty:
        st.info("Chưa có ảnh trong hồ sơ thí nghiệm. Hãy tải ảnh tại mục 'Tải ảnh theo thời điểm' trước.")
    else:
        photo_ids = saved_photos["photo_id"].astype(str).tolist()
        preferred_id = st.session_state.get("selected_experiment_photo_id")
        if preferred_id not in photo_ids:
            preferred_id = photo_ids[0]
        selected_id = st.selectbox(
            "Chọn ảnh đã lưu", photo_ids,
            index=photo_ids.index(preferred_id),
            format_func=lambda pid: (lambda r: f"{r['experiment_code']} · {r['group_code']} · {r['timepoint_code']} · {r['plant_code']}/{r['leaf_code']} · {r['original_filename']}")(saved_photos[saved_photos["photo_id"].astype(str) == str(pid)].iloc[0]),
            key="saved_ai_photo_selector",
        )
        selected_row = saved_photos[saved_photos["photo_id"].astype(str) == str(selected_id)].iloc[0]
        image_path = resolve_saved_path(selected_row.get("image_path"))
        if image_path is None:
            st.error("Không tìm thấy tệp ảnh trên máy chủ. Hãy khôi phục ảnh từ bản sao lưu nếu có.")
        else:
            c1, c2 = st.columns([2, 1])
            with c1:
                st.image(str(image_path), caption=selected_row["original_filename"], use_container_width=True)
            with c2:
                st.write(f"**Thí nghiệm:** {selected_row['experiment_code']}")
                st.write(f"**Nhóm:** {selected_row['group_code']} – {selected_row['group_name']}")
                st.write(f"**Mốc:** {selected_row['timepoint_code']} – {selected_row['timepoint_label']}")
                st.write(f"**Trạng thái:** {selected_row['analysis_status']}")
                counted = add_count_source_columns(pd.DataFrame([selected_row])).iloc[0]
                accepted = counted["count_used"]
                manual = selected_row.get("manual_aphid_count")
                ai = selected_row.get("ai_aphid_count")
                st.write(f"AI **{int(ai) if pd.notna(ai) else '—'}** · "
                         f"Đếm tay **{int(manual) if pd.notna(manual) else '—'}** · "
                         f"Dùng **{int(accepted) if pd.notna(accepted) else '—'}**")
                experiment = experiments_df[experiments_df["experiment_id"] == selected_row["experiment_id"]]
                if not experiment.empty:
                    thresholds = experiment.iloc[0]
                    level = classify_pressure(accepted, thresholds.get("yellow_threshold_per_leaf"),
                                              thresholds.get("red_threshold_per_leaf"))
                    st.markdown(assessment_badge(level), unsafe_allow_html=True)
                    st.caption("Ngưỡng riêng của thí nghiệm. Ngưỡng chưa kiểm định chỉ dùng minh họa.")
            confidence = st.slider("Ngưỡng tin cậy", 0.05, 0.90, 0.10, 0.05, key="saved_photo_ai_confidence")
            if st.button("Chạy / phân tích lại ảnh này", type="primary", disabled=not bool(get_roboflow_api_key()), use_container_width=True):
                try:
                    with st.spinner("Đang gửi ảnh đến Roboflow..."):
                        try:
                            payload = image_path.read_bytes()
                        except OSError as exc:
                            raise DetectionError(f"A · Chưa đọc được ảnh ({type(exc).__name__}).") from None
                        ai_count, ai_conf, annotated, ai_note = run_shared_research_model(payload, confidence)
                        new_annotated_path = save_pil_image(annotated, f"exp_ai_{str(selected_id)[:10]}")
                        old_path = selected_row.get("annotated_image_path")
                        update_experiment_photo(str(selected_id), {
                            "ai_aphid_count": int(ai_count), "ai_confidence": ai_conf,
                            "ai_model": f"Roboflow: {ROBOFLOW_MODEL_ID}",
                            "ai_count_approved": 1,
                            "analysis_status": "AI đã phân tích – dùng AI nếu không có số thủ công",
                            "annotated_image_path": new_annotated_path, "ai_note": ai_note,
                        })
                        if old_path and pd.notna(old_path) and str(old_path) != new_annotated_path:
                            _delete_file_if_unreferenced(str(old_path))
                    st.success(f"Đã cập nhật {ai_count} dự đoán AI vào hồ sơ ảnh. Nếu để trống số thủ công, kết quả AI được dùng trong thống kê.")
                    st.rerun()
                except (DetectionError, RoboflowBatchError) as exc:
                    st.error(str(exc))
                except Exception as exc:
                    st.error(f"C · Chưa hoàn tất kết quả nghiên cứu ({type(exc).__name__}).")
            if not get_roboflow_api_key():
                st.error("Chưa cấu hình ROBOFLOW_API_KEY trong Streamlit Secrets.")
            if pd.notna(selected_row.get("ai_aphid_count")):
                with st.expander("Chi tiết nhận diện ảnh"):
                    st.text(display_text(selected_row.get("ai_model")))
                    if pd.notna(selected_row.get("ai_confidence")):
                        st.caption(f"Độ tin cậy trung bình: {float(selected_row['ai_confidence']):.1%}")
                    if pd.notna(selected_row.get("ai_note")):
                        st.text(str(selected_row["ai_note"]))
                marked = resolve_saved_path(selected_row.get("annotated_image_path"))
                if marked:
                    st.image(str(marked), caption="Ảnh đã được AI đánh dấu", use_container_width=True)

            st.divider()
            st.markdown("#### Số đếm thủ công (không bắt buộc)")
            ai_manual_current = selected_row.get("manual_aphid_count")
            ai_manual_default = str(int(ai_manual_current)) if pd.notna(ai_manual_current) else ""
            with st.form(f"ai_manual_override_form_{selected_id}"):
                ai_manual_text = st.text_input(
                    "Số rệp đếm thủ công",
                    value=ai_manual_default,
                    placeholder="Để trống để dùng kết quả AI",
                    help="Số thủ công thay thế số AI. Xóa ô và lưu để quay lại dùng số AI.",
                )
                ai_manual_save = st.form_submit_button("Lưu số đếm vào hồ sơ ảnh", type="primary")
            if ai_manual_save:
                try:
                    ai_manual_count = parse_optional_aphid_count(ai_manual_text)
                    update_experiment_photo(str(selected_id), {
                        "manual_aphid_count": ai_manual_count,
                        "ai_count_approved": 1 if pd.notna(selected_row.get("ai_aphid_count")) else 0,
                        "analysis_status": "Đã nhập số đếm thủ công" if ai_manual_count is not None else ("AI được dùng khi không có số thủ công" if pd.notna(selected_row.get("ai_aphid_count")) else "Chưa có số đếm"),
                    })
                    st.success("Đã lưu số đếm vào hồ sơ ảnh. Các trang thống kê sử dụng cùng giá trị này.")
                    st.rerun()
                except ValueError as count_exc:
                    st.error(str(count_exc))
                except Exception as save_exc:
                    st.error(f"Không lưu được số đếm: {save_exc}")

# -----------------------------------------------------------------------------
# PAGE 5 – COMPARISON
# -----------------------------------------------------------------------------
elif page == "Đánh giá mức độ rệp":
    st.subheader("Đánh giá mức độ rệp: xanh – vàng – đỏ")
    st.caption("Đánh giá dựa trên số rệp hiện diện trung bình theo mẫu lá đã được xác nhận. Nhiều ảnh cùng một mã lá được gộp thành một mẫu; không coi mỗi ảnh chụp cùng lá là một lần lặp độc lập.")
    experiments_for_risk = read_experiments()
    if experiments_for_risk.empty:
        st.info("Chưa có thí nghiệm. Hãy tạo thí nghiệm trong mục 'Quản lý thí nghiệm'.")
    else:
        risk_exp_id = st.selectbox(
            "Chọn thí nghiệm", experiments_for_risk["experiment_id"].tolist(),
            format_func=lambda x: f"{experiments_for_risk.loc[experiments_for_risk['experiment_id'] == x, 'experiment_code'].iloc[0]} – {experiments_for_risk.loc[experiments_for_risk['experiment_id'] == x, 'crop'].iloc[0]}",
            key="risk_exp_id",
        )
        risk_exp = experiments_for_risk[experiments_for_risk["experiment_id"] == risk_exp_id].iloc[0]
        risk_groups = read_experiment_groups(risk_exp_id)
        risk_times = read_experiment_timepoints(risk_exp_id)
        risk_photos = read_experiment_photos(risk_exp_id)
        if risk_groups.empty or risk_times.empty:
            st.info("Thí nghiệm chưa có nhóm hoặc mốc theo dõi.")
        else:
            risk_time_id = st.selectbox(
                "Mốc cần đánh giá", risk_times["timepoint_id"].astype(str).tolist(),
                format_func=lambda x: f"{risk_times.loc[risk_times['timepoint_id'].astype(str) == str(x), 'timepoint_code'].iloc[0]} – {risk_times.loc[risk_times['timepoint_id'].astype(str) == str(x), 'timepoint_label'].iloc[0]}",
                key="risk_time_id",
            )
            yellow = risk_exp.get("yellow_threshold_per_leaf")
            red = risk_exp.get("red_threshold_per_leaf")
            if pd.isna(yellow) or pd.isna(red):
                st.warning("Chưa có ngưỡng vàng/đỏ cho thí nghiệm này. Vào Quản lý thí nghiệm → Ngưỡng xanh-vàng-đỏ để nhập ngưỡng có căn cứ cho cây trồng và giai đoạn đang nghiên cứu.")
            if pd.notna(risk_exp.get("threshold_reference")) and str(risk_exp.get("threshold_reference")).strip():
                st.caption(f"Nguồn ngưỡng: {risk_exp['threshold_reference']}")
            risk_table = []
            ordered_times = risk_times.sort_values("sort_order").reset_index(drop=True)
            current_pos = ordered_times.index[ordered_times["timepoint_id"].astype(str) == str(risk_time_id)].tolist()[0]
            previous_time_id = str(ordered_times.iloc[current_pos - 1]["timepoint_id"]) if current_pos > 0 else None
            for group in risk_groups.to_dict("records"):
                current_summary = group_timepoint_summary(risk_photos, str(group["group_id"]), str(risk_time_id))
                planned_reps = int(pd.to_numeric(pd.Series([group.get("planned_replicates")]), errors="coerce").fillna(0).iloc[0])
                level = classify_pressure(current_summary["mean"], yellow, red)
                status = level or "Chưa phân loại"
                if current_summary["mean"] is not None and planned_reps > 0 and current_summary["replicates"] < planned_reps:
                    status = f"Chưa đủ mẫu ({current_summary['replicates']}/{planned_reps} lần lặp)"
                trend = "Chưa có mốc trước"
                if previous_time_id:
                    previous_summary = group_timepoint_summary(risk_photos, str(group["group_id"]), previous_time_id)
                    prev_mean = previous_summary["mean"]
                    curr_mean = current_summary["mean"]
                    if prev_mean is not None and curr_mean is not None:
                        if prev_mean == 0:
                            trend = "Tăng từ 0" if curr_mean > 0 else "Không đổi ở 0"
                        else:
                            change = (curr_mean - prev_mean) / prev_mean * 100
                            trend = f"Tăng {change:.1f}%" if change > 0 else (f"Giảm {abs(change):.1f}%" if change < 0 else "Không đổi")
                    else:
                        trend = "Thiếu số đếm ở mốc trước/hiện tại"
                mean_value = current_summary["mean"]
                risk_table.append({
                    "Mã nhóm": group["group_code"], "Tên nhóm": group["group_name"],
                    "Loại nhóm": group["group_type"],
                    "Rệp TB/lá mẫu": round(mean_value, 2) if mean_value is not None else None,
                    "Số mẫu lá có số đếm": current_summary["n"],
                    "Số lần lặp / dự kiến": f"{current_summary['replicates']} / {planned_reps}",
                    "Trong đó thủ công": current_summary["manual_n"],
                    "AI dùng dự phòng": current_summary["ai_n"],
                    "Xu hướng": trend, "Mức đánh giá": status,
                })
            risk_df = pd.DataFrame(risk_table)
            st.markdown("### Kết quả theo nhóm")
            for result_row in risk_table:
                level_text = str(result_row["Mức đánh giá"])
                level_color, level_background = ASSESSMENT_COLORS.get(level_text, ("#4b5563", "#f3f4f6"))
                safe_group = html.escape(str(result_row["Mã nhóm"]))
                safe_name = html.escape(str(result_row["Tên nhóm"]))
                safe_status = html.escape(level_text)
                safe_trend = html.escape(str(result_row["Xu hướng"]))
                density_value = result_row["Rệp TB/lá mẫu"]
                density_text = f"{density_value:.2f}" if density_value is not None else "—"
                st.markdown(
                    f"<div style='padding:10px 14px;margin:6px 0;background:{level_background};border:1px solid {level_color}55;border-radius:10px;'>"
                    f"<b>{safe_group} · {safe_name}</b> — "
                    f"<span style='color:{level_color};font-weight:800'>{safe_status}</span>"
                    f"<br><span style='color:#64748b'>Mật độ: {density_text} rệp/lá mẫu · Xu hướng: {safe_trend}</span>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
            st.dataframe(risk_df, use_container_width=True, hide_index=True)
            st.info("Số thủ công được ưu tiên; nếu để trống thì dùng kết quả AI khi có. Mô hình có thể bỏ sót rệp đen nên cần kiểm tra và nhập số thủ công khi AI nhận diện sai.")
            st.caption("Ngưỡng riêng của thí nghiệm áp dụng cho cùng đơn vị lá mẫu. Ngưỡng chưa kiểm định chỉ dùng minh họa, chưa đủ căn cứ quyết định xử lý.")

elif page == "So sánh công thức":
    st.subheader("So sánh công thức theo mức giảm mật độ rệp")
    st.info("Chỉ dùng mẫu thuộc thí nghiệm đã gán nhóm, mốc và lần lặp; không tự trộn lượt khảo sát vườn.")
    st.caption("Đánh giá mức giảm số rệp hiện diện; không suy diễn số rệp chết. Số thủ công được ưu tiên; nếu để trống thì dùng kết quả AI đã có.")
    compare_experiments = read_experiments()
    if compare_experiments.empty:
        st.info("Chưa có thí nghiệm để so sánh.")
    else:
        compare_exp_id = st.selectbox(
            "Chọn thí nghiệm", compare_experiments["experiment_id"].tolist(),
            format_func=lambda x: f"{compare_experiments.loc[compare_experiments['experiment_id'] == x, 'experiment_code'].iloc[0]} – {compare_experiments.loc[compare_experiments['experiment_id'] == x, 'crop'].iloc[0]}",
            key="compare_exp_id",
        )
        compare_groups = read_experiment_groups(compare_exp_id)
        compare_times = read_experiment_timepoints(compare_exp_id)
        compare_photos = read_experiment_photos(compare_exp_id)
        treatments = compare_groups[compare_groups["group_type"].apply(normalize_group_type) == "Xử lý"]
        cost_records = read_formulation_costs(compare_exp_id)
        if not treatments.empty:
            formulation_editor(treatments.to_dict("records"), compare_times.to_dict("records"),
                               cost_records, save_formulation_cost)
        if compare_times.empty or compare_groups.empty or compare_photos.empty:
            st.info("Cần có nhóm, mốc thời gian và ảnh đã nhập số đếm thủ công hoặc đã có kết quả AI.")
        else:
            ordered_compare_times = compare_times.sort_values("sort_order").reset_index(drop=True)
            baseline_id = str(ordered_compare_times.iloc[0]["timepoint_id"])
            if len(ordered_compare_times) < 2:
                st.warning("Thí nghiệm cần ít nhất một mốc sau xử lý ngoài T0.")
            else:
                compare_time_id = st.selectbox(
                    "Mốc sau xử lý cần so sánh", ordered_compare_times.iloc[1:]["timepoint_id"].astype(str).tolist(),
                    format_func=lambda x: f"{ordered_compare_times.loc[ordered_compare_times['timepoint_id'].astype(str) == str(x), 'timepoint_code'].iloc[0]} – {ordered_compare_times.loc[ordered_compare_times['timepoint_id'].astype(str) == str(x), 'timepoint_label'].iloc[0]}",
                    key="compare_time_id",
                )
                trend_rows = []
                for group in compare_groups.to_dict("records"):
                    segment = 0
                    for point in ordered_compare_times.to_dict("records"):
                        summary = group_timepoint_summary(compare_photos, group["group_id"], point["timepoint_id"])
                        if summary["n"] == 0:
                            segment += 1
                            continue
                        trend_rows.append({"Nhóm": group["group_code"], "Thời gian": point["time_value"],
                                           "Mốc": point["timepoint_code"], "Rệp TB/lá": summary["mean"],
                                           "Số lá": summary["n"], "Đoạn": segment})
                if trend_rows:
                    st.markdown("#### Mật độ rệp qua các mốc theo dõi")
                    density_line = {
                        "mark": {"type": "line", "point": True},
                        "encoding": {
                            "x": {"field": "Thời gian", "type": "quantitative", "title": f"Thời gian ({ordered_compare_times.iloc[0]['time_unit']})"},
                            "y": {"field": "Rệp TB/lá", "type": "quantitative", "scale": {"zero": True}},
                            "color": {"field": "Nhóm", "type": "nominal"},
                            "detail": {"field": "Đoạn", "type": "nominal"},
                            "tooltip": [{"field": k, "type": t} for k, t in
                                        [("Nhóm", "nominal"), ("Mốc", "nominal"), ("Rệp TB/lá", "quantitative"), ("Số lá", "quantitative")]],
                        },
                    }
                    layers = [density_line]
                    chart_exp = compare_experiments[compare_experiments["experiment_id"] == compare_exp_id].iloc[0]
                    for field, label, color in [
                        ("yellow_threshold_per_leaf", "Ngưỡng vàng", "#856900"),
                        ("red_threshold_per_leaf", "Ngưỡng đỏ", "#B91C1C"),
                    ]:
                        threshold = chart_exp.get(field)
                        if pd.notna(threshold):
                            layers.append({
                                "data": {"values": [{"Ngưỡng": float(threshold), "Mức": label}]},
                                "mark": {"type": "rule", "strokeDash": [5, 4], "color": color},
                                "encoding": {"y": {"field": "Ngưỡng", "type": "quantitative"},
                                             "tooltip": [{"field": "Mức"}, {"field": "Ngưỡng", "type": "quantitative"}]},
                            })
                    st.vega_lite_chart(pd.DataFrame(trend_rows), {"layer": layers}, use_container_width=True)
                controls = compare_groups[compare_groups["group_type"].apply(normalize_group_type) == "Đối chứng"]
                treatments = compare_groups[compare_groups["group_type"].apply(normalize_group_type) == "Xử lý"]
                if controls.empty:
                    st.error("Chưa có nhóm đối chứng không xử lý. Không thể hiệu chỉnh biến động tự nhiên của quần thể rệp.")
                else:
                    if len(controls) > 1:
                        control_id = st.selectbox(
                            "Chọn nhóm đối chứng không xử lý dùng để hiệu chỉnh",
                            controls["group_id"].astype(str).tolist(),
                            format_func=lambda x: f"{controls.loc[controls['group_id'].astype(str) == str(x), 'group_code'].iloc[0]} – {controls.loc[controls['group_id'].astype(str) == str(x), 'group_name'].iloc[0]}",
                            key="compare_control_group_id",
                        )
                        control = controls[controls["group_id"].astype(str) == str(control_id)].iloc[0]
                    else:
                        control = controls.iloc[0]
                        st.caption(f"Nhóm đối chứng dùng để hiệu chỉnh: {control['group_code']} – {control['group_name']}")
                    baseline = replicate_densities(compare_photos, str(control["group_id"]), baseline_id)
                    control_planned = int(control["planned_replicates"])
                    followups = ordered_compare_times.iloc[1:].to_dict("records")
                    groups = treatments.to_dict("records")
                    trend_effects, rows, replicate_rows = [], [], []
                    group_baselines = {str(group["group_id"]): replicate_densities(
                        compare_photos, str(group["group_id"]), baseline_id) for group in groups}
                    for point in followups:
                        point_id = str(point["timepoint_id"])
                        control_now = replicate_densities(compare_photos, str(control["group_id"]), point_id)
                        c0, cn = comparable_densities(baseline, control_now, control_planned)
                        cohorts = [(control, baseline, control_now)]
                        for group in groups:
                            group_id = str(group["group_id"])
                            pre = group_baselines[group_id]
                            post = replicate_densities(compare_photos, group_id, point_id)
                            cohorts.append((group, pre, post))
                            t0, tn = comparable_densities(pre, post, int(group["planned_replicates"]))
                            comparable_time = (point["time_unit"] == ordered_compare_times.iloc[0]["time_unit"]
                                               and point["time_value"] > 0 and ordered_compare_times.iloc[0]["time_value"] == 0)
                            effect = henderson_tilton_reduction(t0, tn, c0, cn) if comparable_time else None
                            trend_effects.append({"Nhóm": group["group_code"], "Mốc": point["timepoint_code"],
                                                  "Thời gian": point["time_value"], "Hiệu chỉnh (%)": effect})
                            if point_id == str(compare_time_id):
                                rows.append({
                                    "group_id": group_id,
                                    "group": group["group_code"],
                                    "formula": display_text(group.get("formula"), group["group_name"]),
                                    "before": sum(pre.values()) / len(pre) if pre else None,
                                    "after": sum(post.values()) / len(post) if post else None,
                                    "replicates": f"{len(pre)} / {len(post)} (dự kiến {group['planned_replicates']})",
                                    "efficacy": effect,
                                })
                        if point_id == str(compare_time_id):
                            for group, pre, post in cohorts:
                                for replicate in sorted(pre.keys() | post.keys()):
                                    replicate_rows.append({"Nhóm": group["group_code"], "Lần lặp": replicate,
                                                           "T0 (rệp/lá)": pre.get(replicate),
                                                           "Hiện tại (rệp/lá)": post.get(replicate)})
                                replicate_rows.append({
                                    "Nhóm": group["group_code"], "Lần lặp": "SD giữa lần lặp",
                                    "T0 (rệp/lá)": stdev(pre.values()) if len(pre) > 1 else None,
                                    "Hiện tại (rệp/lá)": stdev(post.values()) if len(post) > 1 else None,
                                })
                    if any(row["Hiệu chỉnh (%)"] is not None for row in trend_effects):
                        st.markdown("#### Hiệu lực qua các mốc")
                        st.vega_lite_chart(pd.DataFrame(trend_effects), {
                            "mark": {"type": "line", "point": True, "invalid": "break-paths-show-domains"},
                            "encoding": {"x": {"field": "Thời gian", "type": "quantitative"},
                                         "y": {"field": "Hiệu chỉnh (%)", "type": "quantitative"},
                                         "color": {"field": "Nhóm", "type": "nominal"},
                                         "tooltip": [{"field": field} for field in ("Nhóm", "Mốc", "Hiệu chỉnh (%)")]},
                        })
                    if replicate_rows:
                        with st.expander("Số đếm và biến động theo lần lặp"):
                            st.dataframe(pd.DataFrame(replicate_rows), hide_index=True)
                    selected_point = next(point for point in followups if str(point["timepoint_id"]) == str(compare_time_id))
                    formulation_rankings(rows, cost_records, selected_point)
    cost_panel()
# -----------------------------------------------------------------------------
# PAGE 6 – DATA, EXPORT & BACKUP
# -----------------------------------------------------------------------------
elif page == "Dữ liệu & sao lưu":
    st.subheader("Dữ liệu, dọn dữ liệu và sao lưu")
    tab_data, tab_cleanup, tab_backup = st.tabs(["Xuất dữ liệu", "Dọn dữ liệu không cần thiết", "Sao lưu / khôi phục"])

    with tab_data:
        current_experiments = read_experiments()
        current_photos = read_experiment_photos()
        st.markdown("#### Hồ sơ thí nghiệm và ảnh")
        st.metric("Thí nghiệm", len(current_experiments))
        st.metric("Hồ sơ ảnh", len(current_photos))
        if not current_experiments.empty:
            st.dataframe(current_experiments[[c for c in ["experiment_code", "experiment_name", "crop", "aphid_species", "start_date", "status"] if c in current_experiments.columns]], use_container_width=True, hide_index=True)
            st.download_button("Tải danh sách thí nghiệm CSV", current_experiments.to_csv(index=False).encode("utf-8-sig"), "agriai_experiments.csv", "text/csv")
        if not current_photos.empty:
            export_photos = add_count_source_columns(current_photos)
            display = [c for c in ["experiment_code", "group_code", "group_type", "timepoint_code", "timepoint_label", "replicate_no", "plant_code", "leaf_code", "original_filename", "analysis_status", "ai_aphid_count", "ai_count_approved", "manual_aphid_count", "count_used", "count_source_used", "ai_confidence", "ai_note"] if c in export_photos.columns]
            st.dataframe(export_photos[display], use_container_width=True, hide_index=True)
            csv_cols = [c for c in export_photos.columns if c not in {"image_path", "annotated_image_path", "leaf_damage_pct"}]
            st.download_button("Tải danh mục hồ sơ ảnh CSV", export_photos[csv_cols].to_csv(index=False).encode("utf-8-sig"), "agriai_experiment_photos.csv", "text/csv")
        legacy = read_data()
        if not legacy.empty:
            st.markdown("#### Dữ liệu nhập theo cấu trúc cũ (lưu trữ, không dùng cho đánh giá mới)")
            st.caption("Các bản ghi này dùng trường sống/chết nên không được trộn vào chỉ số giảm mật độ rệp hiện diện.")
            st.dataframe(legacy.drop(columns=["record_id"]), use_container_width=True, hide_index=True)
            st.download_button("Tải dữ liệu cũ CSV", legacy.to_csv(index=False).encode("utf-8-sig"), "agriai_legacy_observations.csv", "text/csv")

    with tab_cleanup:
        st.warning("Các thao tác xóa dưới đây không thể hoàn tác. Hãy tạo và tải ZIP sao lưu trước khi xóa dữ liệu nghiên cứu.")
        with db_connect() as conn:
            demo_count = int(conn.execute("SELECT COUNT(*) FROM observations WHERE source = 'demo'").fetchone()[0])
            old_obs_count = int(conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0])
            old_ai_count = int(conn.execute("SELECT COUNT(*) FROM photo_analyses").fetchone()[0])
            exp_count = int(conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0])
            exp_photo_count = int(conn.execute("SELECT COUNT(*) FROM experiment_photos").fetchone()[0])
        counts = st.columns(5)
        counts[0].metric("Thí nghiệm", exp_count)
        counts[1].metric("Ảnh hồ sơ mới", exp_photo_count)
        counts[2].metric("Bản ghi demo cũ", demo_count)
        counts[3].metric("Số liệu cũ", old_obs_count)
        counts[4].metric("Ảnh AI độc lập cũ", old_ai_count)

        st.markdown("#### Xóa toàn bộ thí nghiệm và ảnh theo thí nghiệm")
        st.caption("Thao tác này xóa tất cả thí nghiệm hiện tại, các nhóm, mốc thời gian, hồ sơ ảnh và ảnh đã lưu của hệ thống mới. Không xóa bảng dữ liệu cũ photo_analyses/observations.")
        if exp_count:
            confirm_all_experiments = st.text_input("Nhập XOA-TOAN-BO-THI-NGHIEM để xác nhận", key="confirm_delete_all_experiments")
            if st.button("Xóa toàn bộ thí nghiệm và ảnh", disabled=(confirm_all_experiments != "XOA-TOAN-BO-THI-NGHIEM"), type="secondary"):
                removed_experiments = delete_all_experiments()
                st.success(f"Đã xóa {removed_experiments} thí nghiệm và hồ sơ ảnh liên quan.")
                st.rerun()
        else:
            st.info("Không có thí nghiệm hiện tại để xóa.")

        st.divider()
        st.markdown("#### Xóa dữ liệu minh họa")
        if demo_count:
            confirm_demo = st.checkbox(f"Tôi xác nhận xóa {demo_count} bản ghi có source='demo'.", key="confirm_delete_demo")
            if st.button("Xóa dữ liệu minh họa", disabled=not confirm_demo, key="delete_demo_now"):
                clear_demo_data()
                st.success("Đã xóa các bản ghi minh họa; dữ liệu thí nghiệm mới không bị ảnh hưởng.")
                st.rerun()
        else:
            st.success("Không có bản ghi minh họa trong bảng số liệu cũ.")

        st.divider()
        st.markdown("#### Xóa từng bản ghi số liệu cũ")
        old_observations = read_data()
        if old_observations.empty:
            st.info("Không còn bản ghi số liệu cũ.")
        else:
            old_ids = old_observations["record_id"].astype(str).tolist()
            old_selected = st.selectbox("Chọn bản ghi cũ", old_ids, format_func=lambda rid: (lambda r: f"{r['plant']} · {r['formula']} · {r['time_hours']} giờ · {r['source']}")(old_observations[old_observations["record_id"].astype(str) == rid].iloc[0]), key="delete_old_observation_id")
            confirm_old = st.checkbox("Xác nhận xóa bản ghi số liệu cũ đã chọn", key="confirm_delete_old_observation")
            if st.button("Xóa bản ghi cũ đã chọn", disabled=not confirm_old):
                delete_observation(old_selected)
                st.success("Đã xóa bản ghi cũ.")
                st.rerun()

        st.divider()
        st.markdown("#### Xóa kho ảnh AI độc lập của phiên bản cũ")
        st.caption("Chỉ áp dụng bảng photo_analyses cũ. Không xóa ảnh trong hồ sơ experiment_photos của hệ thống mới.")
        if old_ai_count:
            confirm_old_ai = st.checkbox(f"Tôi hiểu thao tác này sẽ xóa {old_ai_count} bản ghi ảnh AI độc lập cũ.", key="confirm_delete_old_ai")
            if st.button("Xóa toàn bộ ảnh AI độc lập cũ", disabled=not confirm_old_ai, type="secondary"):
                removed = delete_all_legacy_photo_analyses()
                st.success(f"Đã xóa {removed} bản ghi ảnh AI độc lập cũ.")
                st.rerun()
        else:
            st.info("Không có bản ghi ảnh AI độc lập cũ.")

        st.divider()
        st.markdown("#### Xóa toàn bộ dữ liệu nhập theo cấu trúc cũ")
        st.caption("Chỉ dùng khi bạn chắc chắn không cần giữ bảng observations cũ. Chức năng này không xóa thí nghiệm và ảnh ở hệ thống mới.")
        if old_obs_count:
            confirm_all_old = st.text_input("Nhập XOA-DU-LIEU-CU để xác nhận", key="confirm_delete_all_old_obs")
            if st.button("Xóa toàn bộ số liệu cấu trúc cũ", disabled=(confirm_all_old != "XOA-DU-LIEU-CU"), type="secondary"):
                removed = delete_all_legacy_observations()
                st.success(f"Đã xóa {removed} bản ghi số liệu cũ.")
                st.rerun()

    with tab_backup:
        st.markdown("**Sao lưu cả kho vườn và nghiên cứu**")
        st.caption("Gói chung chứa garden/ (ảnh, lượt, khung AI, số sửa tay) và research.zip (hồ sơ thí nghiệm). Tối đa 100 MiB trên web; dùng công cụ dòng lệnh cho kho lớn.")
        if trial_store and st.button("Tạo ZIP toàn hệ thống",key="combined_backup09"):
            st.session_state.pop("combined_backup09_bytes",None)
            try:
                st.session_state["combined_backup09_bytes"]=garden_archive(trial_store,backup_zip_bytes())
            except (StorageError,ValueError,OSError) as exc:
                st.error(str(exc))
        if "combined_backup09_bytes" in st.session_state:
            st.download_button("Tải ZIP toàn hệ thống",st.session_state["combined_backup09_bytes"],"AgriAI09_combined.zip","application/zip",on_click="ignore")
        st.divider()
        st.markdown("**Tạo bản sao lưu nghiên cứu riêng**")
        st.caption("ZIP dành cho dữ liệu thí nghiệm, ảnh trong uploads và weights. Dùng gói toàn hệ thống ở trên để sao lưu cả nhật ký vườn.")
        if research_head is None:
            st.warning("Hãy tải ZIP định kỳ. Dữ liệu cục bộ có thể mất khi máy chủ khởi động lại.")
        if st.button("Tạo gói sao lưu ZIP", type="primary"):
            st.session_state.pop("backup_bytes", None)
            try:
                st.session_state["backup_bytes"] = backup_zip_bytes()
            except (StorageError, OSError, sqlite3.Error, ValueError):
                st.error("Chưa tạo được ZIP nghiên cứu. Kiểm tra kho ảnh và thử lại.")
        if "backup_bytes" in st.session_state:
            st.download_button("Tải bản sao lưu AgriAI", st.session_state["backup_bytes"], f"AgriAI_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.zip", "application/zip")
        st.divider()
        st.markdown("**Lưu điểm khôi phục nghiên cứu vào kho chung**")
        st.caption("Kho Supabase giữ phiên bản nghiên cứu hiện hành. Điểm khôi phục là bản lưu bổ sung, tối đa 100 MiB. Mã khôi phục là mã băm.")
        if trial_store and st.button("Lưu điểm khôi phục nghiên cứu",key="checkpoint09_save"):
            try:
                with st.spinner("Đang sao lưu nghiên cứu vào kho riêng tư..."):
                    code=save_research_checkpoint(trial_store,backup_zip_bytes())
                st.session_state["checkpoint09_code"]=code
            except (StorageError,ValueError,OSError):
                st.error("Chưa lưu được điểm khôi phục. Tải bản ZIP về máy và kiểm tra dung lượng/kết nối.")
        if st.session_state.get("checkpoint09_code"):
            st.success("Đã lưu điểm khôi phục. Hãy lưu mã này bên ngoài website.")
            st.code(st.session_state["checkpoint09_code"])
        code=st.text_input("Mã điểm khôi phục nghiên cứu (64 ký tự)",key="checkpoint09_get")
        if trial_store and st.button("Lấy ZIP từ điểm khôi phục",disabled=not code.strip(),key="checkpoint09_load"):
            st.session_state.pop("checkpoint09_retrieved",None)
            try:
                st.session_state["checkpoint09_retrieved"]=fetch_research_checkpoint(trial_store,code)
                st.success("Đã kiểm tra bản ZIP. Tải xuống trước; chưa thay đổi hồ sơ hiện tại.")
            except (StorageError,ValueError,OSError):
                st.error("Không lấy được bản sao. Kiểm tra mã và kho lưu trữ.")
        if "checkpoint09_retrieved" in st.session_state:
            st.download_button("Tải ZIP nghiên cứu từ kho chung",st.session_state["checkpoint09_retrieved"],"AgriAI_research_checkpoint.zip","application/zip",on_click="ignore")
        st.divider()
        st.markdown("**Khôi phục từ gói sao lưu ZIP**")
        st.warning("Khôi phục ZIP sẽ thay thế cơ sở dữ liệu, ảnh và thư mục weights hiện tại. Hãy tải một bản sao lưu mới trước khi khôi phục.")
        restore_upload = st.file_uploader("Chọn file AgriAI_backup.zip", type=["zip"], key="restore_zip_upload")
        restore_confirm = st.checkbox("Tôi xác nhận thay dữ liệu hiện tại bằng bản sao lưu đã chọn.", key="restore_confirm")
        if restore_upload is not None:
            st.caption(f"Tệp đã chọn: {restore_upload.name} · {restore_upload.size / (1024 * 1024):.2f} MB")
        if st.button("Khôi phục dữ liệu từ ZIP", type="primary", disabled=(restore_upload is None or not restore_confirm)):
            try:
                result = restore_backup_zip(restore_upload.getvalue())
                if research_head is not None:
                    commit_research()
                init_db()
                st.cache_resource.clear()
                st.session_state.pop("backup_bytes", None)
                st.success(f"Đã khôi phục thành công. Kiểm tra được {result['database_tables']} bảng và {result['restored_files']} tệp trong gói.")
                st.rerun()
            except Exception as exc:
                st.error(f"Không thể khôi phục gói ZIP: {exc}")
