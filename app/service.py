from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import db
from .config import APP_NAME
from .scoring import (
    CURRENT_SCORING_VERSION,
    NEED_ADVICE,
    NEED_PATTERNS,
    PERSONAS,
    PROVINCES,
    contacts_count,
    generate_scripts,
    looks_like_creator,
    merge_contacts,
    pick_best_evidence,
    region_matches_province,
    score_lead,
)
from .xlsx import XlsxBuilder


VALID_STATUSES = ["new", "contacted", "following", "converted", "invalid"]
VALID_MODES = ["real", "demo"]
VALID_TASK_MODES = ["real", "demo"]
TERMINAL_TASK_STATUSES = ["completed", "failed", "stopped"]
VALID_SORT_TYPES = ("0", "1", "2")
VALID_PUBLISH_TIMES = ("0", "1", "7", "180")
NEED_ORDER = [label for label, _ in NEED_PATTERNS] + ["意向表达", "其他"]


class ServiceError(ValueError):
    """可直接返回给前端的业务错误。"""


def _clean_text(value: Any, limit: int = 2000) -> str:
    text = str(value or "").replace("\x00", "")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text[:limit]


def _parse_json(value: Any, fallback: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _now() -> str:
    return db.now_iso()


def _local_today_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _fingerprint(parts: Iterable[Any]) -> str:
    raw = "|".join(str(part or "") for part in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _clean_manual_contact(raw: Any) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {"phones": [], "wechat": [], "qq": []}
    if not isinstance(raw, dict):
        return result
    for key in ("phones", "wechat", "qq"):
        value = raw.get(key)
        if isinstance(value, str):
            parts = re.split(r"[,，\n;/\s]+", value)
        elif isinstance(value, list):
            parts = [str(item) for item in value]
        else:
            parts = []
        cleaned: List[str] = []
        for part in parts:
            token = _clean_text(part, 40)
            if token and token not in cleaned:
                cleaned.append(token)
            if len(cleaned) >= 10:
                break
        result[key] = cleaned
    return result


def _normalize_record(record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(record, dict):
        return None
    text = _clean_text(record.get("text") or record.get("content") or record.get("comment"), 1500)
    if not text:
        return None
    nickname = _clean_text(record.get("nickname") or record.get("author_name") or record.get("author"), 80)
    if not nickname:
        nickname = "抖音用户"
    platform = _clean_text(record.get("platform") or "douyin", 20)
    data_mode = _clean_text(record.get("data_mode") or "real", 10)
    if data_mode not in VALID_MODES:
        data_mode = "real"
    author_id = _clean_text(
        record.get("author_id") or record.get("sec_uid") or record.get("uid") or record.get("platform_user_id"), 160
    )
    profile_url = _clean_text(record.get("profile_url") or record.get("author_url"), 500)
    if not author_id and "/user/" in profile_url:
        author_id = profile_url.split("/user/", 1)[1].split("?", 1)[0].strip("/")
    region = _clean_text(record.get("author_region") or record.get("ip_label") or record.get("region"), 40)
    if not author_id:
        unique_key = "name:" + _fingerprint([nickname, region])[:20]
    else:
        unique_key = author_id
    video_id = _clean_text(record.get("video_id") or record.get("aweme_id"), 80)
    video_url = _clean_text(record.get("video_url"), 500)
    if not video_url and video_id and data_mode != "demo":
        video_url = f"https://www.douyin.com/video/{video_id}"
    captured_at = _clean_text(record.get("captured_at"), 40) or _now()
    try:
        like_count = max(0, int(record.get("like_count") or 0))
    except (TypeError, ValueError):
        like_count = 0
    explicit_creator = bool(record.get("is_creator"))
    is_creator = explicit_creator or looks_like_creator(nickname)
    raw = {
        key: value
        for key, value in record.items()
        if key in ("source", "task_id", "reply_to", "video_id", "keyword", "is_creator", "source_url")
    }
    return {
        "platform": platform,
        "data_mode": data_mode,
        "unique_key": unique_key,
        "platform_user_id": author_id,
        "nickname": nickname,
        "avatar_url": _clean_text(record.get("avatar_url"), 500),
        "profile_url": profile_url,
        "author_region": region,
        "source_keyword": _clean_text(record.get("keyword") or record.get("source_keyword"), 80),
        "video_id": video_id,
        "video_url": video_url,
        "video_title": _clean_text(record.get("video_title") or record.get("title"), 300),
        "text": text,
        "like_count": like_count,
        "captured_at": captured_at,
        "is_creator": is_creator,
        "raw_json": _dumps(raw)[:4000],
        "fingerprint": _fingerprint([platform, data_mode, unique_key, video_id, text]),
    }


def _fetch_evidences(conn: sqlite3.Connection, lead_id: int) -> List[Dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        "SELECT e.id, e.lead_id, e.text, e.author_region, e.keyword, "
        "e.video_title, e.video_url, e.captured_at, e.like_count, e.raw_json, l.nickname "
        "FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE e.lead_id = ? ORDER BY e.id",
        (lead_id,),
    )]


def _rescore_lead(conn: sqlite3.Connection, lead_id: int, settings: Dict[str, Any]) -> None:
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if not lead:
        return
    evidences = _fetch_evidences(conn, lead_id)
    manual_creator = lead["manual_creator"]
    if manual_creator is not None:
        creator_arg: Optional[bool] = bool(manual_creator)
        effective_creator = bool(manual_creator)
    else:
        raw_creator = any(bool(_parse_json(ev.get("raw_json"), {}).get("is_creator")) for ev in evidences)
        creator_arg = True if raw_creator else None
        effective_creator = bool(raw_creator or looks_like_creator(lead["nickname"]))

    result = score_lead(evidences, settings, is_creator=creator_arg)
    manual_contact = _parse_json(lead["manual_contact_json"], {"phones": [], "wechat": [], "qq": []})
    merged_contacts = merge_contacts([result["contacts"], manual_contact])
    has_contact = 1 if contacts_count(merged_contacts) else 0
    tags = list(result.get("tags") or [])
    if has_contact and "留联系方式" not in tags:
        tags.append("留联系方式")
    region = result["region"] or lead["region"]
    best_ev = pick_best_evidence(evidences, settings)
    summary_text = str(best_ev.get("text") or "") if best_ev else ""
    summary_video_url = str(best_ev.get("video_url") or "") if best_ev else ""

    conn.execute(
        "UPDATE leads SET score = ?, grade = ?, contact_json = ?, has_contact = ?, "
        "signals_json = ?, persona = ?, need_type = ?, year_tag = ?, tags_json = ?, "
        "region = ?, is_creator = ?, is_noise = ?, summary_text = ?, summary_video_url = ?, "
        "updated_at = ? WHERE id = ?",
        (
            result["score"],
            result["grade"],
            _dumps(merged_contacts),
            has_contact,
            _dumps(result["signals"]),
            result.get("persona") or "未识别",
            result.get("need_type") or "其他",
            result.get("year_tag") or "未提及",
            _dumps(tags),
            region,
            1 if effective_creator else 0,
            1 if result.get("is_noise") else 0,
            summary_text,
            summary_video_url,
            _now(),
            lead_id,
        ),
    )


def ingest_records(
    conn: sqlite3.Connection,
    records: List[Dict[str, Any]],
    task_id: Optional[int] = None,
    commit_each: bool = False,
) -> Dict[str, int]:
    settings = db.get_settings(conn)
    stats = {
        "received": len(records), "new_leads": 0, "updated_leads": 0,
        "new_evidence": 0, "skipped": 0, "filtered_region": 0,
    }
    for raw_record in records:
        item = _normalize_record(raw_record)
        if not item:
            stats["skipped"] += 1
            continue
        if (
            settings.get("only_target_province", True)
            and item["data_mode"] == "real"
            and not region_matches_province(item["author_region"], str(settings.get("province", "湖南")))
        ):
            stats["filtered_region"] += 1
            continue
        existing_evidence = conn.execute(
            "SELECT id, lead_id FROM evidences WHERE fingerprint = ?", (item["fingerprint"],)
        ).fetchone()
        if existing_evidence:
            conn.execute(
                "UPDATE leads SET last_seen = MAX(last_seen, ?) WHERE id = ?",
                (item["captured_at"], existing_evidence["lead_id"]),
            )
            stats["skipped"] += 1
            continue

        lead = conn.execute(
            "SELECT * FROM leads WHERE platform = ? AND data_mode = ? AND unique_key = ?",
            (item["platform"], item["data_mode"], item["unique_key"]),
        ).fetchone()
        if lead is None:
            cursor = conn.execute(
                "INSERT INTO leads(platform, data_mode, unique_key, platform_user_id, nickname, avatar_url, "
                "profile_url, region, source_keyword, is_creator, first_seen, last_seen, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item["platform"], item["data_mode"], item["unique_key"], item["platform_user_id"],
                    item["nickname"], item["avatar_url"], item["profile_url"], item["author_region"],
                    item["source_keyword"], 1 if item["is_creator"] else 0, item["captured_at"],
                    item["captured_at"], _now(), _now(),
                ),
            )
            lead_id = int(cursor.lastrowid)
            stats["new_leads"] += 1
        else:
            lead_id = int(lead["id"])
            conn.execute(
                "UPDATE leads SET "
                "nickname = CASE WHEN nickname = '抖音用户' AND ? != '' THEN ? ELSE nickname END, "
                "avatar_url = CASE WHEN avatar_url = '' THEN ? ELSE avatar_url END, "
                "profile_url = CASE WHEN profile_url = '' THEN ? ELSE profile_url END, "
                "platform_user_id = CASE WHEN platform_user_id = '' THEN ? ELSE platform_user_id END, "
                "source_keyword = CASE WHEN source_keyword = '' THEN ? ELSE source_keyword END, "
                "is_creator = MAX(is_creator, ?), "
                "first_seen = MIN(first_seen, ?), last_seen = MAX(last_seen, ?), updated_at = ? "
                "WHERE id = ?",
                (
                    item["nickname"], item["nickname"], item["avatar_url"], item["profile_url"],
                    item["platform_user_id"], item["source_keyword"], 1 if item["is_creator"] else 0,
                    item["captured_at"], item["captured_at"], _now(), lead_id,
                ),
            )
            stats["updated_leads"] += 1
        conn.execute(
            "INSERT INTO evidences(lead_id, task_id, platform, video_id, video_url, video_title, keyword, "
            "text, author_region, like_count, captured_at, fingerprint, raw_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lead_id, task_id, item["platform"], item["video_id"], item["video_url"],
                item["video_title"], item["source_keyword"], item["text"], item["author_region"],
                item["like_count"], item["captured_at"], item["fingerprint"], item["raw_json"],
            ),
        )
        stats["new_evidence"] += 1
        _rescore_lead(conn, lead_id, settings)
        if commit_each:
            conn.commit()
    return stats


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _lead_filters(
    query: Optional[str] = None,
    grade: Optional[str] = None,
    status: Optional[str] = None,
    region: Optional[str] = None,
    keyword: Optional[str] = None,
    has_contact: Optional[str] = None,
    data_mode: Optional[str] = None,
    min_score: Optional[int] = None,
    max_score: Optional[int] = None,
    persona: Optional[str] = None,
    need_type: Optional[str] = None,
    year_tag: Optional[str] = None,
    ip_province: Optional[str] = None,
    hide_noise: Optional[Any] = None,
    hide_creator: Optional[Any] = None,
    due_follow: Optional[Any] = None,
) -> Tuple[str, List[Any]]:
    clauses: List[str] = ["1 = 1"]
    params: List[Any] = []
    if query:
        like = f"%{query.strip()}%"
        clauses.append(
            "(l.nickname LIKE ? OR l.region LIKE ? OR l.source_keyword LIKE ? OR l.platform_user_id LIKE ? "
            "OR l.note LIKE ? OR l.contact_json LIKE ? OR l.manual_contact_json LIKE ? OR l.persona LIKE ? "
            "OR l.need_type LIKE ? OR l.year_tag LIKE ? OR l.tags_json LIKE ? OR EXISTS ("
            "SELECT 1 FROM evidences e WHERE e.lead_id = l.id AND (e.text LIKE ? OR e.keyword LIKE ?)))"
        )
        params.extend([like] * 13)
    if grade:
        grades = [g.strip().upper() for g in str(grade).split(",") if g.strip().upper() in ("A", "B", "C")]
        if len(grades) == 1:
            clauses.append("l.grade = ?")
            params.append(grades[0])
        elif len(grades) > 1:
            marks = ",".join("?" for _ in grades)
            clauses.append(f"l.grade IN ({marks})")
            params.extend(grades)
    if status in VALID_STATUSES:
        clauses.append("l.status = ?")
        params.append(status)
    if region:
        clauses.append("l.region LIKE ?")
        params.append(f"%{region}%")
    if keyword:
        clauses.append(
            "(l.source_keyword = ? OR EXISTS (SELECT 1 FROM evidences e WHERE e.lead_id = l.id AND e.keyword = ?))"
        )
        params.extend([keyword, keyword])
    if has_contact in ("1", "0", True, False):
        clauses.append("l.has_contact = ?")
        params.append(1 if str(has_contact) in ("1", "True", "true") else 0)
    if data_mode in VALID_MODES:
        clauses.append("l.data_mode = ?")
        params.append(data_mode)
    if min_score is not None:
        clauses.append("l.score >= ?")
        params.append(int(min_score))
    if max_score is not None:
        clauses.append("l.score <= ?")
        params.append(int(max_score))
    if persona:
        clauses.append("l.persona = ?")
        params.append(persona)
    if need_type:
        clauses.append("l.need_type = ?")
        params.append(need_type)
    if year_tag:
        clauses.append("l.year_tag = ?")
        params.append(year_tag)
    if ip_province:
        clauses.append("(l.data_mode = 'demo' OR l.region LIKE ?)")
        params.append(f"{ip_province}%")
    if _truthy(hide_noise):
        clauses.append("l.is_noise = 0")
    if _truthy(hide_creator):
        clauses.append("l.is_creator = 0")
    if _truthy(due_follow):
        clauses.append(
            "(l.next_follow_at != '' AND substr(l.next_follow_at, 1, 10) <= ? "
            "AND l.status NOT IN ('converted', 'invalid'))"
        )
        params.append(_local_today_str())
    return " AND ".join(clauses), params


def _serialize_lead(row: sqlite3.Row, with_latest: bool = True) -> Dict[str, Any]:
    item = dict(row)
    item["contact"] = _parse_json(item.pop("contact_json", "{}"), {"phones": [], "wechat": [], "qq": []})
    item["manual_contact"] = _parse_json(item.pop("manual_contact_json", "{}"), {"phones": [], "wechat": [], "qq": []})
    item["signals"] = _parse_json(item.pop("signals_json", "[]"), [])
    item["tags"] = _parse_json(item.pop("tags_json", "[]"), [])
    item["advice"] = NEED_ADVICE.get(item.get("need_type") or "其他", NEED_ADVICE["其他"])
    item["is_creator"] = bool(item.get("is_creator"))
    item["manual_creator"] = None if item.get("manual_creator") is None else bool(item["manual_creator"])
    item["is_noise"] = bool(item.get("is_noise"))
    item["has_contact"] = bool(item.get("has_contact"))
    item["has_manual_contact"] = contacts_count(item["manual_contact"]) > 0
    item["next_follow_at"] = str(item.get("next_follow_at") or "")
    summary_text = str(item.pop("summary_text", "") or "")
    summary_video_url = str(item.pop("summary_video_url", "") or "")
    if with_latest:
        if summary_text:
            item["latest_text"] = summary_text
        if summary_video_url:
            item["latest_video_url"] = summary_video_url
    else:
        item.pop("latest_text", None)
        item.pop("latest_video_url", None)
    return item


def list_leads(
    conn: sqlite3.Connection,
    query: Optional[str] = None,
    grade: Optional[str] = None,
    status: Optional[str] = None,
    region: Optional[str] = None,
    keyword: Optional[str] = None,
    has_contact: Optional[str] = None,
    data_mode: Optional[str] = None,
    min_score: Optional[int] = None,
    persona: Optional[str] = None,
    need_type: Optional[str] = None,
    year_tag: Optional[str] = None,
    hide_noise: Optional[Any] = None,
    hide_creator: Optional[Any] = None,
    due_follow: Optional[Any] = None,
    sort: str = "score",
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    settings = db.get_settings(conn)
    where, params = _lead_filters(
        query=query, grade=grade, status=status, region=region, keyword=keyword,
        has_contact=has_contact, data_mode=data_mode, min_score=min_score,
        persona=persona, need_type=need_type, year_tag=year_tag,
        hide_noise=hide_noise, hide_creator=hide_creator, due_follow=due_follow,
        ip_province=(
            str(settings.get("province") or "湖南")
            if settings.get("only_target_province", True) else None
        ),
    )
    order = {
        "score": "l.score DESC, l.last_seen DESC",
        "last_seen": "l.last_seen DESC, l.score DESC",
        "created_at": "l.created_at DESC, l.id DESC",
        "next_follow": "CASE WHEN l.next_follow_at = '' THEN 1 ELSE 0 END ASC, l.next_follow_at ASC, l.score DESC",
    }.get(sort, "l.score DESC, l.last_seen DESC")
    page = max(1, int(page))
    page_size = min(100, max(1, int(page_size)))
    total = conn.execute(f"SELECT COUNT(*) AS c FROM leads l WHERE {where}", params).fetchone()["c"]
    rows = conn.execute(
        "SELECT l.*, "
        "(SELECT COUNT(*) FROM evidences e WHERE e.lead_id = l.id) AS evidence_count, "
        "(SELECT e.text FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_text, "
        "(SELECT e.video_url FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_video_url "
        f"FROM leads l WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
        params + [page_size, (page - 1) * page_size],
    ).fetchall()
    return {
        "items": [_serialize_lead(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
    }


def get_lead(conn: sqlite3.Connection, lead_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if not row:
        raise ServiceError("线索不存在")
    settings = db.get_settings(conn)
    item = _serialize_lead(row, with_latest=False)
    evidences = conn.execute(
        "SELECT id, task_id, video_id, video_url, video_title, keyword, text, author_region, "
        "like_count, captured_at FROM evidences WHERE lead_id = ? ORDER BY captured_at DESC, id DESC",
        (lead_id,),
    ).fetchall()
    item["evidences"] = [dict(e) for e in evidences]
    logs = conn.execute(
        "SELECT id, status_from, status_to, content, next_follow_at, created_at "
        "FROM follow_logs WHERE lead_id = ? ORDER BY created_at DESC, id DESC LIMIT 30",
        (lead_id,),
    ).fetchall()
    item["follow_logs"] = [dict(log_row) for log_row in logs]
    item["scripts"] = generate_scripts(item, item["evidences"], settings)
    return item


def update_lead(conn: sqlite3.Connection, lead_id: int, changes: Dict[str, Any]) -> Dict[str, Any]:
    existing = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if not existing:
        raise ServiceError("线索不存在")

    old_status = str(existing["status"])
    new_status = old_status
    old_note = str(existing["note"] or "")
    new_note = old_note
    old_next = str(existing["next_follow_at"] or "")
    new_next = old_next
    needs_rescore = False

    if "status" in changes:
        if changes["status"] not in VALID_STATUSES:
            raise ServiceError("无效的跟进状态")
        new_status = str(changes["status"])
        conn.execute("UPDATE leads SET status = ?, updated_at = ? WHERE id = ?", (new_status, _now(), lead_id))
    if "note" in changes:
        new_note = _clean_text(changes["note"], 1000)
        conn.execute(
            "UPDATE leads SET note = ?, updated_at = ? WHERE id = ?",
            (new_note, _now(), lead_id),
        )
    if "next_follow_at" in changes:
        raw_next = _clean_text(changes["next_follow_at"], 25)
        if raw_next and not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?", raw_next):
            raise ServiceError("回访时间格式不正确（示例：2027-01-15）")
        new_next = raw_next
        conn.execute(
            "UPDATE leads SET next_follow_at = ?, updated_at = ? WHERE id = ?",
            (new_next, _now(), lead_id),
        )
    if "manual_contact" in changes:
        cleaned_contact = _clean_manual_contact(changes["manual_contact"])
        conn.execute(
            "UPDATE leads SET manual_contact_json = ?, updated_at = ? WHERE id = ?",
            (_dumps(cleaned_contact), _now(), lead_id),
        )
        needs_rescore = True
    if "manual_creator" in changes:
        raw_mc = changes["manual_creator"]
        mc_val = None if raw_mc is None or raw_mc == "" else (1 if _truthy(raw_mc) else 0)
        conn.execute(
            "UPDATE leads SET manual_creator = ?, updated_at = ? WHERE id = ?",
            (mc_val, _now(), lead_id),
        )
        needs_rescore = True

    explicit_log = _clean_text(changes.get("follow_log"), 500) if "follow_log" in changes else ""
    status_changed = new_status != old_status
    note_changed = ("note" in changes) and (new_note != old_note) and bool(new_note)
    next_changed = ("next_follow_at" in changes) and (new_next != old_next) and bool(new_next)
    if explicit_log or status_changed or note_changed or next_changed:
        log_content = explicit_log or (new_note if note_changed else "")
        conn.execute(
            "INSERT INTO follow_logs(lead_id, status_from, status_to, content, next_follow_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (lead_id, old_status, new_status, log_content, new_next if next_changed else "", _now()),
        )

    if needs_rescore:
        _rescore_lead(conn, lead_id, db.get_settings(conn))

    return get_lead(conn, lead_id)


def bulk_leads(conn: sqlite3.Connection, ids: List[int], action: str, value: Any = None) -> Dict[str, int]:
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    marks = ",".join("?" for _ in clean_ids)
    if action == "delete":
        cursor = conn.execute(f"DELETE FROM leads WHERE id IN ({marks})", clean_ids)
        return {"affected": cursor.rowcount}
    if action == "status" and value in VALID_STATUSES:
        cursor = conn.execute(
            f"UPDATE leads SET status = ?, updated_at = ? WHERE id IN ({marks})", [value, _now()] + clean_ids
        )
        return {"affected": cursor.rowcount}
    raise ServiceError("不支持的批量操作")


def delete_demo_data(conn: sqlite3.Connection) -> Dict[str, int]:
    cursor = conn.execute("DELETE FROM leads WHERE data_mode = 'demo'")
    conn.execute("DELETE FROM tasks WHERE mode = 'demo'")
    return {"deleted_leads": cursor.rowcount}


def cleanup_expired_leads(conn: sqlite3.Connection, dry_run: bool = False) -> Dict[str, Any]:
    """按 keep_days 清理过期低意向（C 类、未跟进/无效、无备注、无联系方式）的真实线索。"""
    settings = db.get_settings(conn)
    keep_days = max(1, int(settings.get("keep_days", 90)))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(timespec="seconds")
    where = (
        "data_mode = 'real' AND grade = 'C' AND status IN ('new', 'invalid') "
        "AND note = '' AND has_contact = 0 AND last_seen < ?"
    )
    count = int(conn.execute(f"SELECT COUNT(*) AS c FROM leads WHERE {where}", (cutoff,)).fetchone()["c"])
    if dry_run:
        return {"count": count, "keep_days": keep_days, "cutoff": cutoff}
    cursor = conn.execute(f"DELETE FROM leads WHERE {where}", (cutoff,))
    return {"deleted": cursor.rowcount, "keep_days": keep_days, "cutoff": cutoff}


def _export_rows(conn: sqlite3.Connection, filters: Dict[str, Any]):
    filters.pop("sort", None)
    filters.pop("page", None)
    filters.pop("page_size", None)
    settings = db.get_settings(conn)
    where, params = _lead_filters(
        query=filters.get("query"), grade=filters.get("grade"), status=filters.get("status"),
        region=filters.get("region"), keyword=filters.get("keyword"), has_contact=filters.get("has_contact"),
        data_mode=filters.get("data_mode"), min_score=filters.get("min_score"),
        persona=filters.get("persona"), need_type=filters.get("need_type"), year_tag=filters.get("year_tag"),
        hide_noise=filters.get("hide_noise"), hide_creator=filters.get("hide_creator"),
        due_follow=filters.get("due_follow"),
        ip_province=(
            str(settings.get("province") or "湖南")
            if settings.get("only_target_province", True) else None
        ),
    )
    rows = conn.execute(
        "SELECT l.*, "
        "(SELECT e.text FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_text, "
        "(SELECT e.video_url FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_video_url "
        f"FROM leads l WHERE {where} ORDER BY l.score DESC, l.last_seen DESC",
        params,
    ).fetchall()
    return rows, settings


def _friendly_time(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(value or "")


STATUS_LABELS = {"new": "待跟进", "contacted": "已联系", "following": "跟进中", "converted": "已转化", "invalid": "无效"}
MODE_LABELS = {"real": "真实数据", "demo": "演示数据"}


def export_leads_csv(conn: sqlite3.Connection, **filters: Any) -> str:
    rows, _settings = _export_rows(conn, filters)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "线索ID", "昵称", "意向等级", "意向分", "跟进状态", "下次回访", "地域", "手机号", "微信号", "QQ",
        "抖音用户ID", "主页链接", "来源关键词", "代表评论", "评论视频", "评分依据",
        "人群分类", "核心需求", "目标年份", "详细标签", "建议跟进策略",
        "首次发现", "最近发现", "备注", "数据模式",
    ])
    for row in rows:
        item = _serialize_lead(row)
        contacts = item["contact"]
        writer.writerow([
            item["id"], item["nickname"], item["grade"], item["score"],
            STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""), item["region"],
            " / ".join(contacts.get("phones", [])), " / ".join(contacts.get("wechat", [])),
            " / ".join(contacts.get("qq", [])), item["platform_user_id"], item["profile_url"],
            item["source_keyword"], item.get("latest_text", ""), item.get("latest_video_url", ""),
            "；".join(f'{s["label"]}{s["points"]:+d}' for s in item["signals"]),
            item.get("persona", ""), item.get("need_type", ""), item.get("year_tag", ""),
            " / ".join(item.get("tags", [])), item.get("advice", ""),
            item["first_seen"], item["last_seen"], item["note"],
            MODE_LABELS.get(item["data_mode"], item["data_mode"]),
        ])
    return "\ufeff" + output.getvalue()


def export_leads_xlsx(conn: sqlite3.Connection, **filters: Any) -> bytes:
    """导出带格式的 Excel：线索明细 + 分类统计 + 导出说明。"""
    rows, settings = _export_rows(conn, dict(filters))
    overview_data = overview(conn)
    builder = XlsxBuilder()

    detail_headers = [
        "线索ID", "昵称", "意向等级", "意向分", "跟进状态", "下次回访", "人群分类", "核心需求", "目标年份",
        "IP属地/地域", "手机号", "微信号", "QQ", "抖音用户ID", "主页链接", "来源关键词",
        "代表评论", "评论视频", "详细标签", "评分依据", "建议跟进策略", "首次发现", "最近发现",
        "跟进备注", "数据模式",
    ]
    detail_rows: List[List[Any]] = [detail_headers]
    for row in rows:
        item = _serialize_lead(row)
        contacts = item["contact"]
        detail_rows.append([
            int(item["id"]), item["nickname"], item["grade"], int(item["score"]),
            STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""),
            item.get("persona", ""), item.get("need_type", ""), item.get("year_tag", ""),
            item["region"], " / ".join(contacts.get("phones", [])),
            " / ".join(contacts.get("wechat", [])), " / ".join(contacts.get("qq", [])),
            item["platform_user_id"], item["profile_url"], item["source_keyword"],
            item.get("latest_text", ""), item.get("latest_video_url", ""),
            " / ".join(item.get("tags", [])),
            "；".join(f'{s["label"]}{s["points"]:+d}' for s in item["signals"]),
            item.get("advice", ""), _friendly_time(item["first_seen"]),
            _friendly_time(item["last_seen"]), item["note"],
            MODE_LABELS.get(item["data_mode"], item["data_mode"]),
        ])
    builder.add_sheet(
        "线索明细", detail_rows,
        widths=[8, 18, 9, 8, 10, 14, 16, 12, 10, 13, 16, 16, 12, 22, 32, 16, 46, 32, 28, 40, 46, 18, 18, 26, 10],
        autofilter=True,
    )

    stats_rows: List[List[Any]] = [["统计维度", "分类", "数量"]]
    grade_labels = {"A": "A 高意向", "B": "B 可培育", "C": "C 低意向"}
    for key in ("A", "B", "C"):
        stats_rows.append(["意向等级", grade_labels[key], int(overview_data["grades"].get(key, 0))])
    for key, count in overview_data["statuses"].items():
        stats_rows.append(["跟进状态", STATUS_LABELS.get(key, key), int(count)])
    for item in overview_data.get("personas", []):
        stats_rows.append(["人群身份", item["name"], int(item["count"])])
    for item in overview_data.get("needs", []):
        stats_rows.append(["核心需求", item["name"], int(item["count"])])
    for item in overview_data.get("years", []):
        stats_rows.append(["目标年份", item["name"], int(item["count"])])
    for item in overview_data.get("regions", []):
        stats_rows.append(["地域分布", item["region"], int(item["count"])])
    for item in overview_data.get("keywords", []):
        stats_rows.append(["来源关键词", item["keyword"], int(item["count"])])
    builder.add_sheet("分类统计", stats_rows, widths=[16, 28, 12], autofilter=False)

    filter_labels = [
        ("意向等级", filters.get("grade")), ("跟进状态", filters.get("status")),
        ("人群分类", filters.get("persona")), ("核心需求", filters.get("need_type")),
        ("目标年份", filters.get("year_tag")), ("数据模式", filters.get("data_mode")),
        ("地域筛选", filters.get("region")), ("来源关键词", filters.get("keyword")),
        ("关键词搜索", filters.get("query")),
        ("隐藏水评", "是" if _truthy(filters.get("hide_noise")) else ""),
        ("排除机构号", "是" if _truthy(filters.get("hide_creator")) else ""),
        ("待回访", "是" if _truthy(filters.get("due_follow")) else ""),
    ]
    active_filters = [f"{label}={value}" for label, value in filter_labels if value]
    only_ip = bool(settings.get("only_target_province", True))
    ip_rule = (
        f"仅保留 IP 属地为{settings.get('province', '湖南')}的真实线索"
        + (f"（另有 {overview_data['kpis'].get('excluded_region', 0)} 条外省线索已隐藏）" if only_ip else "（当前未开启）")
    )
    k = overview_data["kpis"]
    info_rows: List[List[Any]] = [["项目", "内容"]]
    info_rows.extend([
        ["导出时间", datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")],
        ["本次导出线索数", len(rows)],
        ["当前范围线索总数", int(k["total"])],
        ["当前范围意向结构", f"A 高意向 {k['grade_a']} / B 可培育 {k['grade_b']} / C 低意向 {k['grade_c']}"],
        ["当前范围真实 / 演示", f"{k['real']} / {k['demo']}"],
        ["本次导出筛选条件", "；".join(active_filters) if active_filters else "无（导出当前范围内全部线索）"],
        ["IP 属地规则", ip_rule],
        ["目标届别", f"{settings.get('target_year', 2027)} 届 · {settings.get('province', '湖南')}"],
        ["说明-1", "「线索明细」按当前筛选条件导出；「分类统计」按当前系统范围（含 IP 限制）整体统计。"],
        ["说明-2", "抖音仅公开省级 IP 属地，系统不获取、不保存精确 IP 地址。"],
        ["说明-3", "联系方式包含公开评论提取及人工补录，请妥善保管本文件并在必要时及时删除。"],
    ])
    builder.add_sheet("导出说明", info_rows, widths=[22, 88], autofilter=False)
    return builder.to_bytes()


def list_keywords(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    if only_ip:
        scope_sql = "(l.data_mode = 'demo' OR l.region LIKE ?)"
        scope_params: List[Any] = [f"{province}%", f"{province}%"]
    else:
        scope_sql = "1 = 1"
        scope_params = []
    rows = conn.execute(
        "SELECT k.*, "
        f"(SELECT COUNT(*) FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE e.keyword = k.keyword AND {scope_sql}) AS evidence_count, "
        f"(SELECT COUNT(DISTINCT e.lead_id) FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE e.keyword = k.keyword AND {scope_sql} AND l.grade IN ('A','B')) AS qualified_count "
        "FROM keywords k ORDER BY k.enabled DESC, k.priority ASC, k.id DESC",
        scope_params,
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["enabled"] = bool(item["enabled"])
        result.append(item)
    return result


def add_keyword(conn: sqlite3.Connection, keyword: Any, priority: Any = 2, notes: Any = "") -> Dict[str, Any]:
    keyword = _clean_text(keyword, 40)
    if len(keyword) < 2:
        raise ServiceError("关键词至少 2 个字")
    try:
        priority = min(3, max(1, int(priority)))
    except (TypeError, ValueError):
        priority = 2
    try:
        cursor = conn.execute(
            "INSERT INTO keywords(keyword, enabled, priority, notes, created_at) VALUES (?, 1, ?, ?, ?)",
            (keyword, priority, _clean_text(notes, 120), _now()),
        )
    except sqlite3.IntegrityError:
        raise ServiceError("该关键词已存在")
    return dict(conn.execute("SELECT * FROM keywords WHERE id = ?", (cursor.lastrowid,)).fetchone())


def update_keyword(conn: sqlite3.Connection, keyword_id: int, changes: Dict[str, Any]) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM keywords WHERE id = ?", (keyword_id,)).fetchone()
    if not row:
        raise ServiceError("关键词不存在")
    if "enabled" in changes:
        conn.execute("UPDATE keywords SET enabled = ? WHERE id = ?", (1 if changes["enabled"] else 0, keyword_id))
    if "priority" in changes:
        conn.execute("UPDATE keywords SET priority = ? WHERE id = ?", (min(3, max(1, int(changes["priority"]))), keyword_id))
    if "notes" in changes:
        conn.execute("UPDATE keywords SET notes = ? WHERE id = ?", (_clean_text(changes["notes"], 120), keyword_id))
    return dict(conn.execute("SELECT * FROM keywords WHERE id = ?", (keyword_id,)).fetchone())


def delete_keyword(conn: sqlite3.Connection, keyword_id: int) -> None:
    conn.execute("DELETE FROM keywords WHERE id = ?", (keyword_id,))


def keyword_suggestions(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    settings = db.get_settings(conn)
    year = int(settings.get("target_year", 2027))
    province = settings.get("province", "湖南")
    suggestions = [
        f"{year}{province}单招", f"{year}{province}高职单招", f"{province}单招报名时间",
        f"{province}单招考试科目", f"{province}单招院校推荐", f"{province}单招分数线",
        f"中专升{province}大专", "职高升大专", f"往届生{province}单招", "社会考生单招",
        f"{province}对口升学", "单招备考", "单招报名流程", "高职单招面试",
    ]
    existing = {row["keyword"] for row in conn.execute("SELECT keyword FROM keywords")}
    seen = set()
    result = []
    for keyword in suggestions:
        if keyword not in existing and keyword not in seen:
            seen.add(keyword)
            result.append({"keyword": keyword, "exists": False})
    return result


def _task_defaults() -> Dict[str, Any]:
    settings = db.default_settings()
    return {
        "max_videos": int(settings["max_videos_per_keyword"]),
        "max_comments": int(settings["max_comments_per_video"]),
        "include_replies": True,
        "max_reply_expands": 5,
        "wait_captcha": True,
        "sort_type": "0",
        "publish_time": "0",
        "skip_recent_hours": 24,
    }


def _serialize_task(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    item["keywords"] = _parse_json(item.pop("keywords_json", "[]"), [])
    item["config"] = _parse_json(item.pop("config_json", "{}"), {})
    item["stats"] = _parse_json(item.pop("stats_json", "{}"), {})
    return item


def create_task(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
    mode = payload.get("mode") or "real"
    if mode not in VALID_TASK_MODES:
        raise ServiceError("无效的采集模式")
    if mode == "real":
        active_real = conn.execute(
            "SELECT id FROM tasks WHERE mode = 'real' AND status IN ('queued', 'running', 'stopping') "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if active_real:
            raise ServiceError(f"已有真实采集任务 #{active_real['id']} 正在运行，请等待它结束后再发起")
    raw_keywords = payload.get("keywords") or []
    if isinstance(raw_keywords, str):
        raw_keywords = [part.strip() for part in re.split(r"[,\n，]+", raw_keywords)]
    keywords: List[str] = []
    for keyword in raw_keywords:
        clean = _clean_text(keyword, 40)
        if clean and clean not in keywords:
            keywords.append(clean)
    if not keywords:
        keywords = [row["keyword"] for row in conn.execute(
            "SELECT keyword FROM keywords WHERE enabled = 1 ORDER BY priority, id"
        )]
    if not keywords:
        raise ServiceError("请至少选择一个启用中的关键词")
    settings = db.get_settings(conn)
    defaults = {
        "max_videos": int(settings.get("max_videos_per_keyword", 12)),
        "max_comments": int(settings.get("max_comments_per_video", 80)),
        "include_replies": True,
        "max_reply_expands": 5,
        "wait_captcha": True,
        "sort_type": "0",
        "publish_time": "0",
        "skip_recent_hours": 24,
    }
    incoming_config = payload.get("config") or {}
    config = dict(defaults)
    limits = {
        "max_videos": (1, 200),
        "max_comments": (1, 500),
        "skip_recent_hours": (0, 720),
        "max_reply_expands": (0, 20),
    }
    for key, (low, high) in limits.items():
        if key in incoming_config:
            try:
                config[key] = min(high, max(low, int(incoming_config[key])))
            except (TypeError, ValueError):
                pass
    for key in ("include_replies", "wait_captcha"):
        if key in incoming_config:
            config[key] = bool(incoming_config[key])
    if "sort_type" in incoming_config:
        val = str(incoming_config["sort_type"])
        if val in VALID_SORT_TYPES:
            config["sort_type"] = val
    if "publish_time" in incoming_config:
        val = str(incoming_config["publish_time"])
        if val in VALID_PUBLISH_TIMES:
            config["publish_time"] = val
    name = _clean_text(payload.get("name"), 80) or f"{'演示采集' if mode == 'demo' else '抖音采集'} · {datetime.now().strftime('%m-%d %H:%M')}"
    cursor = conn.execute(
        "INSERT INTO tasks(name, mode, keywords_json, config_json, status, stats_json, created_at) "
        "VALUES (?, ?, ?, ?, 'queued', '{}', ?)",
        (name, mode, _dumps(keywords), _dumps(config), _now()),
    )
    return get_task(conn, int(cursor.lastrowid))


def get_task(conn: sqlite3.Connection, task_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        raise ServiceError("任务不存在")
    return _serialize_task(row)


def list_tasks(conn: sqlite3.Connection, limit: int = 30) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_serialize_task(row) for row in rows]


def update_task(
    conn: sqlite3.Connection,
    task_id: int,
    status: Optional[str] = None,
    stats: Optional[Dict[str, Any]] = None,
    pid: Optional[int] = None,
    log_path: Optional[str] = None,
    error: Optional[str] = None,
    started: bool = False,
    finished: bool = False,
) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        raise ServiceError("任务不存在")
    current_stats = _parse_json(row["stats_json"], {})
    if stats:
        current_stats.update(stats)
    fields: List[str] = ["stats_json = ?"]
    params: List[Any] = [_dumps(current_stats)]
    if status is not None:
        fields.append("status = ?")
        params.append(status)
    if pid is not None:
        fields.append("pid = ?")
        params.append(pid)
    if log_path is not None:
        fields.append("log_path = ?")
        params.append(log_path)
    if error is not None:
        fields.append("error = ?")
        params.append(error)
    if started:
        fields.append("started_at = COALESCE(started_at, ?)")
        params.append(_now())
    if finished:
        fields.append("finished_at = ?")
        params.append(_now())
    params.append(task_id)
    conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?", params)
    return get_task(conn, task_id)


def recover_interrupted_tasks(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT id FROM tasks WHERE status IN ('queued','running','stopping')").fetchall()
    for row in rows:
        conn.execute(
            "UPDATE tasks SET status = 'interrupted', error = ?, finished_at = ? WHERE id = ?",
            ("服务重启，任务已中断，可重新发起采集", _now(), row["id"]),
        )
    return len(rows)


def task_log_path(task_id: int) -> str:
    return str(__import__("app.config", fromlist=["LOG_DIR"]).LOG_DIR / f"task-{task_id}.log")


def overview(conn: sqlite3.Connection) -> Dict[str, Any]:
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    if only_ip:
        scope = "(l.data_mode = 'demo' OR l.region LIKE ?)"
        scope_params: List[Any] = [f"{province}%"]
    else:
        scope = "1 = 1"
        scope_params = []
    total = conn.execute(f"SELECT COUNT(*) AS c FROM leads l WHERE {scope}", scope_params).fetchone()["c"]
    real = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.data_mode = 'real'", scope_params
    ).fetchone()["c"]
    demo = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.data_mode = 'demo'", scope_params
    ).fetchone()["c"]
    excluded_region = 0
    if only_ip:
        excluded_region = conn.execute(
            "SELECT COUNT(*) AS c FROM leads WHERE data_mode = 'real' AND region NOT LIKE ?",
            (f"{province}%",),
        ).fetchone()["c"]
    grade_rows = conn.execute(
        f"SELECT l.grade, COUNT(*) AS c FROM leads l WHERE {scope} GROUP BY l.grade", scope_params
    ).fetchall()
    grades = {"A": 0, "B": 0, "C": 0}
    for row in grade_rows:
        grades[row["grade"]] = row["c"]
    status_rows = conn.execute(
        f"SELECT l.status, COUNT(*) AS c FROM leads l WHERE {scope} GROUP BY l.status", scope_params
    ).fetchall()
    statuses = {key: 0 for key in VALID_STATUSES}
    for row in status_rows:
        statuses[row["status"]] = row["c"]
    today_new = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.created_at >= ?",
        scope_params + [db.local_today_start_utc()],
    ).fetchone()["c"]
    contact_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.has_contact = 1", scope_params
    ).fetchone()["c"]
    due_follow = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} "
        "AND l.next_follow_at != '' AND substr(l.next_follow_at, 1, 10) <= ? "
        "AND l.status NOT IN ('converted', 'invalid')",
        scope_params + [_local_today_str()],
    ).fetchone()["c"]
    priority_new = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} "
        "AND l.grade IN ('A', 'B') AND l.status = 'new' AND l.is_creator = 0",
        scope_params,
    ).fetchone()["c"]
    noise_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.is_noise = 1", scope_params
    ).fetchone()["c"]
    creator_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.is_creator = 1", scope_params
    ).fetchone()["c"]
    evidences = conn.execute(
        f"SELECT COUNT(*) AS c FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE {scope}",
        scope_params,
    ).fetchone()["c"]
    regions = [dict(row) for row in conn.execute(
        f"SELECT l.region AS region, COUNT(*) AS count FROM leads l WHERE {scope} AND l.region != '' "
        "GROUP BY l.region ORDER BY count DESC, l.region LIMIT 7",
        scope_params,
    )]
    keywords = [dict(row) for row in conn.execute(
        f"SELECT l.source_keyword AS keyword, COUNT(*) AS count FROM leads l WHERE {scope} "
        "AND l.source_keyword != '' GROUP BY l.source_keyword ORDER BY count DESC, l.source_keyword LIMIT 7",
        scope_params,
    )]
    persona_rows = {row["persona"]: row["count"] for row in conn.execute(
        f"SELECT l.persona AS persona, COUNT(*) AS count FROM leads l WHERE {scope} GROUP BY l.persona",
        scope_params,
    )}
    personas = [
        {"name": label, "count": int(persona_rows.get(label, 0))}
        for label in PERSONAS if int(persona_rows.get(label, 0)) > 0
    ]
    need_rows = {row["need_type"]: row["count"] for row in conn.execute(
        f"SELECT l.need_type AS need_type, COUNT(*) AS count FROM leads l WHERE {scope} GROUP BY l.need_type",
        scope_params,
    )}
    needs = [
        {"name": label, "count": int(need_rows.get(label, 0))}
        for label in NEED_ORDER if int(need_rows.get(label, 0)) > 0
    ]
    year_rows = {row["year_tag"]: row["count"] for row in conn.execute(
        f"SELECT l.year_tag AS year_tag, COUNT(*) AS count FROM leads l WHERE {scope} GROUP BY l.year_tag",
        scope_params,
    )}
    year_labels = [f"{settings.get('target_year', 2027)}届", "其他年份", "未提及"]
    years = [
        {"name": label, "count": int(year_rows.get(label, 0))}
        for label in year_labels if int(year_rows.get(label, 0)) > 0
    ]
    recent_tasks = list_tasks(conn, 5)
    enabled_keywords = conn.execute("SELECT COUNT(*) AS c FROM keywords WHERE enabled = 1").fetchone()["c"]
    total_keywords = conn.execute("SELECT COUNT(*) AS c FROM keywords").fetchone()["c"]
    conversion = round((statuses["converted"] / total) * 100, 1) if total else 0.0
    return {
        "app": {"name": APP_NAME},
        "kpis": {
            "total": total,
            "real": real,
            "demo": demo,
            "grade_a": grades["A"],
            "grade_b": grades["B"],
            "grade_c": grades["C"],
            "contact_count": contact_count,
            "has_contact": contact_count,
            "due_follow": due_follow,
            "priority_new": priority_new,
            "noise_count": noise_count,
            "creator_count": creator_count,
            "excluded_region": excluded_region,
            "today_new": today_new,
            "evidences": evidences,
            "converted": statuses["converted"],
            "conversion_rate": conversion,
        },
        "grades": grades,
        "statuses": statuses,
        "regions": regions,
        "keywords": keywords,
        "personas": personas,
        "needs": needs,
        "years": years,
        "tasks": recent_tasks,
        "keywords_stats": {"enabled": enabled_keywords, "total": total_keywords},
        "settings": settings,
        "ip_scope": {"only_target_province": only_ip, "province": province, "excluded_region": excluded_region},
        "meta": {"provinces": PROVINCES, "today": _local_today_str()},
    }


def rescore_all(conn: sqlite3.Connection) -> int:
    """按当前设置重新计算全部线索（评分、分级与详细分类）。"""
    settings = db.get_settings(conn)
    ids = [row["id"] for row in conn.execute("SELECT id FROM leads")]
    for lead_id in ids:
        _rescore_lead(conn, lead_id, settings)
    db.set_meta(conn, "scoring_version", CURRENT_SCORING_VERSION)
    return len(ids)


def refresh_unclassified(conn: sqlite3.Connection) -> int:
    """当评分规则版本升级或旧库缺少分类字段时补算，避免每次启动重复重算。"""
    current_version = int(db.get_meta(conn, "scoring_version", 0) or 0)
    if current_version < CURRENT_SCORING_VERSION:
        count = rescore_all(conn)
        return count
    rows = conn.execute(
        "SELECT id FROM leads WHERE persona = '' OR need_type = '' OR year_tag = ''"
    ).fetchall()
    if not rows:
        return 0
    settings = db.get_settings(conn)
    for row in rows:
        _rescore_lead(conn, int(row["id"]), settings)
    return len(rows)


SETTING_RULES = {
    "target_year": ("int", 2020, 2100),
    "province": ("province", None, None),
    "grade_a": ("int", 0, 100),
    "grade_b": ("int", 0, 100),
    "max_videos_per_keyword": ("int", 1, 200),
    "max_comments_per_video": ("int", 1, 500),
    "delay_min": ("float", 0.5, 30.0),
    "delay_max": ("float", 0.5, 60.0),
    "keep_days": ("int", 1, 3650),
    "only_target_province": ("bool", None, None),
}


def save_settings(conn: sqlite3.Connection, changes: Dict[str, Any]) -> Dict[str, Any]:
    clean: Dict[str, Any] = {}
    current = db.get_settings(conn)
    for key, value in changes.items():
        rule = SETTING_RULES.get(key)
        if not rule:
            continue
        kind, low, high = rule
        if kind == "int":
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                raise ServiceError(f"设置项 {key} 必须是整数")
            if low is not None and not (low <= parsed <= high):
                raise ServiceError(f"设置项 {key} 超出允许范围")
            clean[key] = parsed
        elif kind == "float":
            try:
                parsed = round(float(value), 2)
            except (TypeError, ValueError):
                raise ServiceError(f"设置项 {key} 必须是数字")
            if not (low <= parsed <= high):
                raise ServiceError(f"设置项 {key} 超出允许范围")
            clean[key] = parsed
        elif kind == "province":
            province = _clean_text(value, 10)
            if province and province not in PROVINCES:
                raise ServiceError("请选择有效的省份")
            clean[key] = province or current.get("province", "湖南")
        elif kind == "bool":
            if isinstance(value, str):
                clean[key] = value.strip().lower() in ("1", "true", "yes", "on")
            else:
                clean[key] = bool(value)
    if "grade_a" in clean or "grade_b" in clean:
        a = clean.get("grade_a", int(current["grade_a"]))
        b = clean.get("grade_b", int(current["grade_b"]))
        if a <= b:
            raise ServiceError("A 类阈值必须高于 B 类阈值")
    if "delay_min" in clean or "delay_max" in clean:
        low = clean.get("delay_min", float(current["delay_min"]))
        high = clean.get("delay_max", float(current["delay_max"]))
        if high < low:
            raise ServiceError("最大间隔不能小于最小间隔")
    saved = db.update_settings(conn, clean)
    scoring_keys = {"target_year", "province", "grade_a", "grade_b"}
    if scoring_keys.intersection(clean):
        rescore_all(conn)
    return saved


def health(conn: sqlite3.Connection) -> Dict[str, Any]:
    conn.execute("SELECT 1").fetchone()
    return {"ok": True, "app": APP_NAME, "db": "ok"}
