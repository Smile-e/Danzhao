from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List

from .config import DB_PATH
from .scoring import (
    DEFAULT_TARGET_SCHOOL_ALIASES,
    DEFAULT_TARGET_SCHOOL_CITY,
    DEFAULT_TARGET_SCHOOL_COMPETITORS,
    DEFAULT_TARGET_SCHOOL_CORE_CITIES,
    DEFAULT_TARGET_SCHOOL_EXCLUDED_MAJORS,
    DEFAULT_TARGET_SCHOOL_MAJORS,
    DEFAULT_TARGET_SCHOOL_NAME,
)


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


def checkpoint_wal(
    db_path: Any = None,
    retries: int = 3,
    retry_delay: float = 0.25,
) -> Dict[str, Any]:
    """安全执行 SQLite WAL TRUNCATE 检查点，带有限重试；busy!=0 或异常时严格返回 ok=False。"""
    import time
    from pathlib import Path

    target = DB_PATH if db_path is None else db_path
    target_path = Path(target)
    if not target_path.exists():
        return {"ok": True, "skipped": True, "busy": 0, "log": 0, "checkpointed": 0, "attempts": 0}

    max_attempts = max(1, int(retries))
    last_result: Dict[str, Any] = {"ok": False, "busy": 1, "error": "SQLite WAL 检查点未执行"}
    for attempt in range(1, max_attempts + 1):
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(str(target_path), timeout=15)
            conn.execute("PRAGMA busy_timeout = 15000")
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            busy = int(row[0]) if row is not None else 1
            log_frames = int(row[1]) if row is not None else -1
            checkpointed = int(row[2]) if row is not None else 0
            if busy == 0 and (log_frames <= 0 or checkpointed >= log_frames):
                return {
                    "ok": True,
                    "busy": 0,
                    "log": log_frames,
                    "checkpointed": checkpointed,
                    "attempts": attempt,
                }
            last_result = {
                "ok": False,
                "busy": busy,
                "log": log_frames,
                "checkpointed": checkpointed,
                "attempts": attempt,
                "error": (
                    f"SQLite WAL 检查点未完成（busy={busy}，log={log_frames}，"
                    f"checkpointed={checkpointed}，已重试 {attempt}/{max_attempts} 次）"
                ),
            }
        except Exception as exc:
            last_result = {
                "ok": False,
                "busy": 1,
                "attempts": attempt,
                "error": f"SQLite WAL 检查点执行异常（第 {attempt}/{max_attempts} 次）：{exc}",
            }
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        if attempt < max_attempts and retry_delay > 0:
            time.sleep(retry_delay)
    return last_result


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
        "auto_complete_douyin_id": False,
        "xhs_site_edition": "cn",
        "xhs_allow_text_region_fallback": True,
        "target_school_name": DEFAULT_TARGET_SCHOOL_NAME,
        "target_school_aliases": DEFAULT_TARGET_SCHOOL_ALIASES,
        "target_school_city": DEFAULT_TARGET_SCHOOL_CITY,
        "target_school_core_cities": DEFAULT_TARGET_SCHOOL_CORE_CITIES,
        "target_school_majors": DEFAULT_TARGET_SCHOOL_MAJORS,
        "target_school_competitors": DEFAULT_TARGET_SCHOOL_COMPETITORS,
        "target_school_excluded_majors": DEFAULT_TARGET_SCHOOL_EXCLUDED_MAJORS,
        "target_school_logo": "",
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
    error TEXT,
    failure_reason TEXT NOT NULL DEFAULT '',
    failed_items_json TEXT NOT NULL DEFAULT '[]',
    parent_task_id INTEGER
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'douyin',
    data_mode TEXT NOT NULL DEFAULT 'real',
    unique_key TEXT NOT NULL,
    platform_user_id TEXT NOT NULL DEFAULT '',
    douyin_id TEXT NOT NULL DEFAULT '',
    douyin_uid TEXT NOT NULL DEFAULT '',
    sec_uid TEXT NOT NULL DEFAULT '',
    douyin_id_source TEXT NOT NULL DEFAULT '',
    douyin_id_status TEXT NOT NULL DEFAULT 'missing',
    douyin_id_error TEXT NOT NULL DEFAULT '',
    douyin_id_updated_at TEXT NOT NULL DEFAULT '',
    douyin_id_checked_at TEXT NOT NULL DEFAULT '',
    douyin_id_version INTEGER NOT NULL DEFAULT 0,
    douyin_id_lookup_result TEXT NOT NULL DEFAULT '',
    douyin_id_lookup_pid INTEGER,
    nickname TEXT NOT NULL,
    avatar_url TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    ip_location TEXT NOT NULL DEFAULT '',
    mentioned_region TEXT NOT NULL DEFAULT '',
    college_region TEXT NOT NULL DEFAULT '',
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
    last_collected_at TEXT NOT NULL DEFAULT '',
    last_active_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    deleted_reason TEXT NOT NULL DEFAULT '',
    first_task_id INTEGER,
    exported_at TEXT NOT NULL DEFAULT '',
    export_count INTEGER NOT NULL DEFAULT 0,
    last_export_batch TEXT NOT NULL DEFAULT '',
    school_fit TEXT NOT NULL DEFAULT 'general',
    school_fit_reasons_json TEXT NOT NULL DEFAULT '[]',
    matched_majors_json TEXT NOT NULL DEFAULT '[]',
    rejects_private INTEGER NOT NULL DEFAULT 0,
    dm_status TEXT NOT NULL DEFAULT 'unknown',
    dm_status_source TEXT NOT NULL DEFAULT '',
    dm_status_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(platform, data_mode, unique_key)
);

CREATE TABLE IF NOT EXISTS follow_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    action_type TEXT NOT NULL DEFAULT 'update',
    status_from TEXT NOT NULL DEFAULT '',
    status_to TEXT NOT NULL DEFAULT '',
    note_from TEXT NOT NULL DEFAULT '',
    note_to TEXT NOT NULL DEFAULT '',
    next_follow_from TEXT NOT NULL DEFAULT '',
    next_follow_to TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'single',
    content TEXT NOT NULL DEFAULT '',
    next_follow_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    task_id INTEGER,
    platform TEXT NOT NULL DEFAULT 'douyin',
    platform_comment_id TEXT NOT NULL DEFAULT '',
    video_id TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    video_title TEXT NOT NULL DEFAULT '',
    keyword TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    author_region TEXT NOT NULL DEFAULT '',
    like_count INTEGER NOT NULL DEFAULT 0,
    comment_published_at TEXT NOT NULL DEFAULT '',
    captured_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

-- 人工标注：独立于自动评分，重新评分/重复采集不得覆盖。
-- 每条线索至多一条人工标注；线索被彻底删除时级联清理，软删保留。
CREATE TABLE IF NOT EXISTS lead_annotations (
    lead_id INTEGER PRIMARY KEY REFERENCES leads(id) ON DELETE CASCADE,
    label TEXT NOT NULL CHECK(label IN ('high_intent','normal_consult','invalid','peer_org','non_target','unknown')),
    note TEXT NOT NULL DEFAULT '',
    annotator TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);

-- 评分规则版本（P1-08）：独立保存旧版 v3 与新版 v4 100分制配置，支持版本管理与一键回退。
CREATE TABLE IF NOT EXISTS scoring_rule_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_code TEXT NOT NULL UNIQUE,
    engine TEXT NOT NULL CHECK(engine IN ('v3','v4')),
    name TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    note TEXT NOT NULL DEFAULT '',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- P1-09B 公开抖音号批量补全：后台任务队列与逐条明细（支持暂停/继续/停止/断点续跑/失败重试）
CREATE TABLE IF NOT EXISTS identity_batch_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL DEFAULT 'manual',
    scope_type TEXT NOT NULL DEFAULT 'filters',
    scope_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',
    pause_reason TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    current_lead_id INTEGER,
    current_nickname TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    source_task_id INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    run_version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS identity_batch_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES identity_batch_jobs(id) ON DELETE CASCADE,
    lead_id INTEGER NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    grade TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    douyin_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    run_version INTEGER NOT NULL DEFAULT 0,
    claim_version INTEGER NOT NULL DEFAULT 0,
    UNIQUE(job_id, lead_id)
);

-- 常盯视频/笔记清单：持久化本校/竞品高流量抖音视频或小红书笔记，支持一键回扫最新评论
CREATE TABLE IF NOT EXISTS watched_videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'douyin',
    video_id TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    unique_key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '常盯视频',
    note TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_scanned_at TEXT NOT NULL DEFAULT '',
    scan_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
CREATE INDEX IF NOT EXISTS idx_lead_annotations_label ON lead_annotations(label);
CREATE INDEX IF NOT EXISTS idx_scoring_versions_active ON scoring_rule_versions(is_active, id DESC);
CREATE INDEX IF NOT EXISTS idx_identity_batch_jobs_status ON identity_batch_jobs(status, id DESC);
CREATE INDEX IF NOT EXISTS idx_identity_batch_items_job ON identity_batch_items(job_id, position, id);
CREATE INDEX IF NOT EXISTS idx_identity_batch_items_status ON identity_batch_items(job_id, status);
"""


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: List[tuple[str, str]]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for column_name, column_ddl in columns:
        if column_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_ddl}")


def init_db() -> None:
    with session() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        _ensure_columns(conn, "leads", [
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
            ("ip_location", "ip_location TEXT NOT NULL DEFAULT ''"),
            ("mentioned_region", "mentioned_region TEXT NOT NULL DEFAULT ''"),
            ("college_region", "college_region TEXT NOT NULL DEFAULT ''"),
            ("last_collected_at", "last_collected_at TEXT NOT NULL DEFAULT ''"),
            ("last_active_at", "last_active_at TEXT NOT NULL DEFAULT ''"),
            ("deleted_at", "deleted_at TEXT NOT NULL DEFAULT ''"),
            ("deleted_reason", "deleted_reason TEXT NOT NULL DEFAULT ''"),
            ("douyin_id", "douyin_id TEXT NOT NULL DEFAULT ''"),
            ("douyin_uid", "douyin_uid TEXT NOT NULL DEFAULT ''"),
            ("sec_uid", "sec_uid TEXT NOT NULL DEFAULT ''"),
            ("douyin_id_source", "douyin_id_source TEXT NOT NULL DEFAULT ''"),
            ("douyin_id_status", "douyin_id_status TEXT NOT NULL DEFAULT 'missing'"),
            ("douyin_id_error", "douyin_id_error TEXT NOT NULL DEFAULT ''"),
            ("douyin_id_updated_at", "douyin_id_updated_at TEXT NOT NULL DEFAULT ''"),
            ("douyin_id_checked_at", "douyin_id_checked_at TEXT NOT NULL DEFAULT ''"),
            ("douyin_id_version", "douyin_id_version INTEGER NOT NULL DEFAULT 0"),
            ("douyin_id_lookup_result", "douyin_id_lookup_result TEXT NOT NULL DEFAULT ''"),
            ("douyin_id_lookup_pid", "douyin_id_lookup_pid INTEGER"),
            ("first_task_id", "first_task_id INTEGER"),
            ("exported_at", "exported_at TEXT NOT NULL DEFAULT ''"),
            ("export_count", "export_count INTEGER NOT NULL DEFAULT 0"),
            ("last_export_batch", "last_export_batch TEXT NOT NULL DEFAULT ''"),
            ("school_fit", "school_fit TEXT NOT NULL DEFAULT 'general'"),
            ("school_fit_reasons_json", "school_fit_reasons_json TEXT NOT NULL DEFAULT '[]'"),
            ("matched_majors_json", "matched_majors_json TEXT NOT NULL DEFAULT '[]'"),
            ("rejects_private", "rejects_private INTEGER NOT NULL DEFAULT 0"),
            ("dm_status", "dm_status TEXT NOT NULL DEFAULT 'unknown'"),
            ("dm_status_source", "dm_status_source TEXT NOT NULL DEFAULT ''"),
            ("dm_status_note", "dm_status_note TEXT NOT NULL DEFAULT ''"),
        ])
        _ensure_columns(conn, "evidences", [
            ("platform_comment_id", "platform_comment_id TEXT NOT NULL DEFAULT ''"),
            ("comment_published_at", "comment_published_at TEXT NOT NULL DEFAULT ''"),
        ])
        _ensure_columns(conn, "follow_logs", [
            ("action_type", "action_type TEXT NOT NULL DEFAULT 'update'"),
            ("note_from", "note_from TEXT NOT NULL DEFAULT ''"),
            ("note_to", "note_to TEXT NOT NULL DEFAULT ''"),
            ("next_follow_from", "next_follow_from TEXT NOT NULL DEFAULT ''"),
            ("next_follow_to", "next_follow_to TEXT NOT NULL DEFAULT ''"),
            ("source", "source TEXT NOT NULL DEFAULT 'single'"),
        ])
        _ensure_columns(conn, "tasks", [
            ("failure_reason", "failure_reason TEXT NOT NULL DEFAULT ''"),
            ("failed_items_json", "failed_items_json TEXT NOT NULL DEFAULT '[]'"),
            ("parent_task_id", "parent_task_id INTEGER"),
        ])
        _ensure_columns(conn, "identity_batch_jobs", [
            ("run_version", "run_version INTEGER NOT NULL DEFAULT 0"),
        ])
        _ensure_columns(conn, "identity_batch_items", [
            ("run_version", "run_version INTEGER NOT NULL DEFAULT 0"),
            ("claim_version", "claim_version INTEGER NOT NULL DEFAULT 0"),
        ])
        _ensure_columns(conn, "watched_videos", [
            ("platform", "platform TEXT NOT NULL DEFAULT 'douyin'"),
        ])
        conn.execute("CREATE INDEX IF NOT EXISTS idx_watched_videos_platform ON watched_videos(platform, enabled)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_persona ON leads(persona)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_need ON leads(need_type)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_year ON leads(year_tag)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_noise ON leads(is_noise)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_next_follow ON leads(next_follow_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_ip_location ON leads(ip_location)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_deleted ON leads(deleted_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_last_active ON leads(last_active_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_douyin_id ON leads(douyin_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_sec_uid ON leads(sec_uid)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_douyin_uid ON leads(douyin_uid)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_douyin_id_status ON leads(douyin_id_status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_first_task ON leads(first_task_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_exported_at ON leads(exported_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_school_fit ON leads(school_fit)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_dm_status ON leads(dm_status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_keyword ON evidences(keyword)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_video ON evidences(video_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_task_lead ON evidences(task_id, lead_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidences_lead_time ON evidences(lead_id, captured_at DESC)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_evidences_platform_cid "
            "ON evidences(platform, platform_comment_id)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_follow_logs_lead ON follow_logs(lead_id, created_at DESC)")
        # 幂等回填历史首次采集任务归属（按最早一条带 task_id 的证据）
        conn.execute(
            "UPDATE leads SET first_task_id = ("
            "SELECT e.task_id FROM evidences e "
            "WHERE e.lead_id = leads.id AND e.task_id IS NOT NULL "
            "ORDER BY e.captured_at ASC, e.id ASC LIMIT 1"
            ") WHERE first_task_id IS NULL "
            "AND EXISTS (SELECT 1 FROM evidences e WHERE e.lead_id = leads.id AND e.task_id IS NOT NULL)"
        )
        # 幂等回填历史字段（非破坏性）
        conn.execute(
            "UPDATE leads SET platform_user_id = unique_key "
            "WHERE platform_user_id = '' "
            "AND unique_key NOT LIKE 'name:%' "
            "AND unique_key NOT LIKE 'anon:%' "
            "AND unique_key NOT LIKE 'url:%'"
        )
        # P1-09A：独立拆分历史 sec_uid / uid，严禁用 sec_uid 或 uid 冒充公开抖音号 douyin_id
        conn.execute(
            "UPDATE leads SET sec_uid = platform_user_id "
            "WHERE sec_uid = '' AND platform_user_id LIKE 'MS4wLjAB%'"
        )
        conn.execute(
            "UPDATE leads SET sec_uid = unique_key "
            "WHERE sec_uid = '' AND unique_key LIKE 'MS4wLjAB%'"
        )
        missing_sec_rows = conn.execute(
            "SELECT id, profile_url FROM leads WHERE sec_uid = '' AND profile_url LIKE '%/user/MS4wLjAB%'"
        ).fetchall()
        for row in missing_sec_rows:
            purl = str(row["profile_url"] or "")
            if "/user/" in purl:
                seg = purl.split("/user/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
                if seg.startswith("MS4wLjAB"):
                    conn.execute("UPDATE leads SET sec_uid = ? WHERE id = ?", (seg, int(row["id"])))
        conn.execute(
            "UPDATE leads SET douyin_uid = platform_user_id "
            "WHERE douyin_uid = '' AND platform_user_id != '' "
            "AND platform_user_id GLOB '[0-9]*' AND platform_user_id NOT GLOB '*[^0-9]*'"
        )
        conn.execute(
            "UPDATE leads SET profile_url = 'https://' || substr(profile_url, length('https://www.douyin.com//') + 1) "
            "WHERE profile_url LIKE 'https://www.douyin.com//www.douyin.com/%'"
        )
        conn.execute(
            "UPDATE leads SET profile_url = 'https:' || profile_url "
            "WHERE profile_url LIKE '//www.douyin.com/user/%'"
        )
        conn.execute("UPDATE leads SET douyin_id_status = 'missing' WHERE douyin_id_status = ''")
        conn.execute("UPDATE leads SET last_collected_at = last_seen WHERE last_collected_at = ''")
        # 真实活跃时间严格来源于评论真实发布时间（comment_published_at），禁止用采集时间冒充
        conn.execute(
            "UPDATE leads SET last_active_at = COALESCE(("
            "SELECT MAX(e.comment_published_at) FROM evidences e "
            "WHERE e.lead_id = leads.id AND e.comment_published_at != ''"
            "), '') "
            "WHERE last_active_at != COALESCE(("
            "SELECT MAX(e.comment_published_at) FROM evidences e "
            "WHERE e.lead_id = leads.id AND e.comment_published_at != ''"
            "), '')"
        )
        conn.execute(
            "UPDATE leads SET ip_location = COALESCE(("
            "SELECT e.author_region FROM evidences e "
            "WHERE e.lead_id = leads.id AND e.author_region != '' "
            "ORDER BY e.captured_at DESC, e.id DESC LIMIT 1"
            "), '') WHERE ip_location = ''"
        )
        conn.execute(
            "UPDATE tasks SET failure_reason = COALESCE(error, '') "
            "WHERE failure_reason = '' AND COALESCE(error, '') != ''"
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
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('scoring_version', '3')"
            )
        # 幂等初始化内置评分规则版本（先查后补，避免读路径反复 INSERT OR IGNORE 推高自增序号）
        from .scoring_v4 import (
            DEFAULT_V4_VERSION_CODE,
            ENGINE_V3,
            ENGINE_V4,
            LEGACY_V3_VERSION_CODE,
            SCHOOL_V4_VERSION_CODE,
            default_v4_config,
            school_v4_config,
        )
        existing_codes = {
            str(r["version_code"])
            for r in conn.execute("SELECT version_code FROM scoring_rule_versions").fetchall()
        }
        has_active = conn.execute(
            "SELECT 1 FROM scoring_rule_versions WHERE is_active = 1 LIMIT 1"
        ).fetchone() is not None
        now_ts = now_iso()
        if LEGACY_V3_VERSION_CODE not in existing_codes:
            conn.execute(
                "INSERT OR IGNORE INTO scoring_rule_versions "
                "(version_code, engine, name, config_json, note, is_builtin, is_active, created_at) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    LEGACY_V3_VERSION_CODE,
                    ENGINE_V3,
                    "旧版评分引擎（v3 基线）",
                    json.dumps({"grade_a": 32, "grade_b": 16}, ensure_ascii=False),
                    "保留既有 A/B/C 评分规则作为基线，支持随时一键回退",
                    0 if has_active else 1,
                    now_ts,
                ),
            )
        if DEFAULT_V4_VERSION_CODE not in existing_codes:
            conn.execute(
                "INSERT OR IGNORE INTO scoring_rule_versions "
                "(version_code, engine, name, config_json, note, is_builtin, is_active, created_at) "
                "VALUES (?, ?, ?, ?, ?, 1, 0, ?)",
                (
                    DEFAULT_V4_VERSION_CODE,
                    ENGINE_V4,
                    "新版 100 分制引擎（通用单招默认）",
                    json.dumps(default_v4_config(), ensure_ascii=False),
                    "7 维 100 分制（25/20/15/15/10/10/5），S/A/B/C 四级（75/50/25），地域独立筛选不加分",
                    now_ts,
                ),
            )
        if SCHOOL_V4_VERSION_CODE not in existing_codes:
            conn.execute(
                "INSERT OR IGNORE INTO scoring_rule_versions "
                "(version_code, engine, name, config_json, note, is_builtin, is_active, created_at) "
                "VALUES (?, ?, ?, ?, ?, 1, 0, ?)",
                (
                    SCHOOL_V4_VERSION_CODE,
                    ENGINE_V4,
                    "本校招生评分版（株洲科技职业学院）",
                    json.dumps(school_v4_config(), ensure_ascii=False),
                    "7 维 100 分制 + 本校直询(+25)/五大专业群与低分保底(+10~22)/竞品溢出(+8)，排斥民办封顶 C 类、未设专业封顶 B 类",
                    now_ts,
                ),
            )


INTERNAL_META_KEYS = {"schema_ready", "scoring_version", "compare_v4_version_id"}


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
