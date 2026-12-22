from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List

from .config import DB_PATH


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_today_start_utc() -> str:
    now_local = datetime.now().astimezone()
    start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start_local.astimezone(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def default_settings() -> Dict[str, Any]:
    target_year = datetime.now().astimezone().year + 1
    return {
        "target_year": target_year,
        "province": "湖南",
        "grade_a": 32,
        "grade_b": 16,
        "max_videos_per_keyword": 12,
        "max_comments_per_video": 80,
        "delay_min": 1.8,
        "delay_max": 4.2,
        "keep_days": 90,
        "only_target_province": True,
    }


SEED_KEYWORDS: List[Dict[str, Any]] = [
    {"keyword": "湖南单招", "priority": 1, "notes": "核心地域词"},
    {"keyword": "单招", "priority": 1, "notes": "大词，量大多元"},
    {"keyword": "2027湖南单招", "priority": 1, "notes": "目标年份"},
    {"keyword": "湖南高职单招", "priority": 1, "notes": "高职单招"},
    {"keyword": "湖南单招报名", "priority": 1, "notes": "报名意向"},
    {"keyword": "单招怎么报名", "priority": 1, "notes": "强问题意图"},
    {"keyword": "中专升大专", "priority": 1, "notes": "中职升学"},
    {"keyword": "湖南单招学校", "priority": 2, "notes": "院校选择"},
    {"keyword": "职高升大专", "priority": 2, "notes": "中职升学"},
    {"keyword": "长沙单招", "priority": 2, "notes": "重点城市"},
    {"keyword": "湖南对口升学", "priority": 2, "notes": "对口升学"},
    {"keyword": "单招备考", "priority": 3, "notes": "备考阶段"},
]


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 2,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'real',
    keywords_json TEXT NOT NULL DEFAULT '[]',
    config_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',
    stats_json TEXT NOT NULL DEFAULT '{}',
    log_path TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'douyin',
    data_mode TEXT NOT NULL DEFAULT 'real',
    unique_key TEXT NOT NULL,
    platform_user_id TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL,
    avatar_url TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    source_keyword TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    grade TEXT NOT NULL DEFAULT 'C',
    status TEXT NOT NULL DEFAULT 'new',
    contact_json TEXT NOT NULL DEFAULT '{}',
    manual_contact_json TEXT NOT NULL DEFAULT '{}',
    has_contact INTEGER NOT NULL DEFAULT 0,
    signals_json TEXT NOT NULL DEFAULT '[]',
    persona TEXT NOT NULL DEFAULT '',
    need_type TEXT NOT NULL DEFAULT '',
    year_tag TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    is_creator INTEGER NOT NULL DEFAULT 0,
    manual_creator INTEGER,
    is_noise INTEGER NOT NULL DEFAULT 0,
    next_follow_at TEXT NOT NULL DEFAULT '',
    summary_text TEXT NOT NULL DEFAULT '',
    summary_video_url TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(platform, data_mode, unique_key)
);

CREATE TABLE IF NOT EXISTS follow_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    status_from TEXT NOT NULL DEFAULT '',
    status_to TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    next_follow_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    task_id INTEGER,
    platform TEXT NOT NULL DEFAULT 'douyin',
    video_id TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    video_title TEXT NOT NULL DEFAULT '',
    keyword TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    author_region TEXT NOT NULL DEFAULT '',
    like_count INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(score DESC);
CREATE INDEX IF NOT EXISTS idx_leads_grade ON leads(grade);
CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);
CREATE INDEX IF NOT EXISTS idx_leads_contact ON leads(has_contact);
CREATE INDEX IF NOT EXISTS idx_leads_last_seen ON leads(last_seen DESC);
CREATE INDEX IF NOT EXISTS idx_evidences_lead ON evidences(lead_id);
CREATE INDEX IF NOT EXISTS idx_evidences_keyword ON evidences(keyword);
CREATE INDEX IF NOT EXISTS idx_evidences_video ON evidences(video_id);
CREATE INDEX IF NOT EXISTS idx_evidences_lead_time ON evidences(lead_id, captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_follow_logs_lead ON follow_logs(lead_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);
"""


def init_db() -> None:
    with session() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        existing_columns = {row["name"] for row in conn.execute("PRAGMA table_info(leads)")}
        for column_name, column_ddl in (
            ("persona", "persona TEXT NOT NULL DEFAULT ''"),
            ("need_type", "need_type TEXT NOT NULL DEFAULT ''"),
            ("year_tag", "year_tag TEXT NOT NULL DEFAULT ''"),
            ("tags_json", "tags_json TEXT NOT NULL DEFAULT '[]'"),
            ("manual_contact_json", "manual_contact_json TEXT NOT NULL DEFAULT '{}'"),
            ("manual_creator", "manual_creator INTEGER"),
            ("is_noise", "is_noise INTEGER NOT NULL DEFAULT 0"),
            ("next_follow_at", "next_follow_at TEXT NOT NULL DEFAULT ''"),
            ("summary_text", "summary_text TEXT NOT NULL DEFAULT ''"),
            ("summary_video_url", "summary_video_url TEXT NOT NULL DEFAULT ''"),
        ):
            if column_name not in existing_columns:
                conn.execute(f"ALTER TABLE leads ADD COLUMN {column_ddl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_persona ON leads(persona)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_need ON leads(need_type)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_year ON leads(year_tag)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_noise ON leads(is_noise)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_next_follow ON leads(next_follow_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_keyword ON evidences(keyword)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_video ON evidences(video_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_lead_time ON evidences(lead_id, captured_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_follow_logs_lead ON follow_logs(lead_id, created_at DESC)")
        # 一次性/幂等修复历史 platform_user_id 丢失缺陷
        conn.execute(
            "UPDATE leads SET platform_user_id = unique_key "
            "WHERE platform_user_id = '' AND unique_key NOT LIKE 'name:%'"
        )
        if conn.execute("SELECT 1 FROM settings WHERE key = 'schema_ready'").fetchone() is None:
            defaults = default_settings()
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
            for item in SEED_KEYWORDS:
                conn.execute(
                    "INSERT OR IGNORE INTO keywords(keyword, enabled, priority, notes, created_at) "
                    "VALUES (?, 1, ?, ?, ?)",
                    (item["keyword"], item["priority"], item["notes"], now_iso()),
                )
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('schema_ready', 'true')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('scoring_version', '2')"
            )


INTERNAL_META_KEYS = {"schema_ready", "scoring_version"}


def get_meta(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return row["value"]


def set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def get_settings(conn: sqlite3.Connection) -> Dict[str, Any]:
    result = default_settings()
    for row in conn.execute("SELECT key, value FROM settings"):
        if row["key"] in INTERNAL_META_KEYS:
            continue
        try:
            result[row["key"]] = json.loads(row["value"])
        except (TypeError, ValueError):
            result[row["key"]] = row["value"]
    return result


def update_settings(conn: sqlite3.Connection, changes: Dict[str, Any]) -> Dict[str, Any]:
    allowed = set(default_settings().keys())
    for key, value in changes.items():
        if key not in allowed:
            continue
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
    return get_settings(conn)
