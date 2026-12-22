from __future__ import annotations

import csv
import hashlib
import io
import json
import random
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
    normalize_ip_location,
    pick_best_evidence,
    region_matches_province,
    score_lead,
)
from .scoring_v4 import (
    DEFAULT_V4_VERSION_CODE,
    DIMENSION_META,
    DIMENSION_ORDER,
    ENGINE_V3,
    ENGINE_V4,
    LEGACY_V3_VERSION_CODE,
    V4_GRADES,
    classify_grade_change,
    default_v4_config,
    score_lead_v4,
    validate_v4_config,
)
from .xlsx import XlsxBuilder


VALID_STATUSES = ["new", "contacted", "following", "converted", "invalid"]
VALID_MODES = ["real", "demo"]
VALID_TASK_MODES = ["real", "demo"]
ACTIVE_TASK_STATUSES = ("queued", "running", "stopping")
TERMINAL_TASK_STATUSES = [
    "completed",
    "partial_success",
    "no_results",
    "all_filtered",
    "login_expired",
    "waiting_verification",
    "failed",
    "interrupted",
    "stopped",
]
TASK_STATUS_LABELS = {
    "queued": "排队中",
    "running": "采集中",
    "stopping": "停止中",
    "waiting_verification": "等待验证",
    "completed": "成功",
    "partial_success": "部分成功",
    "no_results": "无搜索结果",
    "all_filtered": "全部被过滤",
    "login_expired": "登录失效",
    "failed": "采集失败",
    "interrupted": "已中断",
    "stopped": "已停止",
}
VALID_SORT_TYPES = ("0", "1", "2")
VALID_PUBLISH_TIMES = ("0", "1", "7", "180")
NEED_ORDER = [label for label, _ in NEED_PATTERNS] + ["意向表达", "其他"]

# 人工标注六类（有序）。独立于自动评分，键名入库，展示用中文名。
ANNOTATION_LABELS = {
    "high_intent": "高意向",
    "normal_consult": "普通咨询",
    "invalid": "无效线索",
    "peer_org": "同行机构",
    "non_target": "非目标学生",
    "unknown": "无法判断",
}
GRADES = ("A", "B", "C")
# 盲标模式下从线索响应中移除的自动判定字段（防止人工标签被自动分级锚定）。
BLIND_HIDDEN_FIELDS = (
    "score", "grade", "signals", "advice", "scripts", "persona", "need_type",
    "year_tag", "tags", "is_creator", "is_noise", "manual_creator", "summary_text",
    "v4_preview",
)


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


def _parse_timestamp(value: Any) -> str:
    """把 Unix 秒/毫秒时间戳或 ISO 字符串规范化为 UTC ISO 8601 字符串。"""
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        if 946684800 <= ts <= 4102444800:  # 2000-01-01 ~ 2100-01-01
            return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    if re.fullmatch(r"\d{10,13}", raw):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        if 946684800 <= ts <= 4102444800:
            return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
    except ValueError:
        return ""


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
    # 优先使用稳定平台用户 ID：sec_uid > uid > platform_user_id > author_id > 主页链接中的 /user/<id>
    sec_uid_val = _clean_text(record.get("sec_uid"), 160)
    uid_val = _clean_text(record.get("uid"), 160)
    puid_val = _clean_text(record.get("platform_user_id"), 160)
    aid_val = _clean_text(record.get("author_id"), 160)
    author_id = sec_uid_val or uid_val or puid_val or aid_val
    profile_url = _clean_text(record.get("profile_url") or record.get("author_url"), 500)
    url_uid = ""
    if "/user/" in profile_url:
        url_uid = profile_url.split("/user/", 1)[1].split("?", 1)[0].strip("/")
    if not author_id and url_uid:
        author_id = url_uid
    alt_user_ids = list(dict.fromkeys(
        val for val in (sec_uid_val, uid_val, puid_val, aid_val, url_uid) if val
    ))
    raw_region = _clean_text(record.get("ip_location") or record.get("author_region") or record.get("ip_label") or record.get("region"), 40)
    ip_location = normalize_ip_location(raw_region)
    video_id = _clean_text(record.get("video_id") or record.get("aweme_id"), 80)
    video_url = _clean_text(record.get("video_url"), 500)
    if not video_url and video_id and data_mode != "demo":
        video_url = f"https://www.douyin.com/video/{video_id}"
    raw_cid = _clean_text(
        record.get("platform_comment_id") or record.get("comment_id") or record.get("cid") or record.get("_comment_id"),
        100,
    )
    platform_comment_id = "" if raw_cid.startswith("text:") else raw_cid
    if author_id:
        unique_key = author_id
    elif profile_url:
        unique_key = "url:" + _fingerprint([profile_url])[:20]
    else:
        # 缺失稳定用户 ID 与主页链接时，禁止按同名+属地误合并不同用户
        unique_key = "anon:" + _fingerprint([nickname, ip_location, video_id, platform_comment_id or text])[:20]
    captured_at = _parse_timestamp(record.get("captured_at")) or _now()
    comment_published_at = _parse_timestamp(
        record.get("comment_published_at") or record.get("published_at") or record.get("create_time")
    )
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
    if platform_comment_id:
        fingerprint = _fingerprint([platform, data_mode, "cid", platform_comment_id])
    else:
        fingerprint = _fingerprint([platform, data_mode, unique_key, video_id, text])
    return {
        "platform": platform,
        "data_mode": data_mode,
        "unique_key": unique_key,
        "platform_user_id": author_id,
        "alt_user_ids": alt_user_ids,
        "platform_comment_id": platform_comment_id,
        "nickname": nickname,
        "avatar_url": _clean_text(record.get("avatar_url"), 500),
        "profile_url": profile_url,
        "author_region": ip_location,
        "source_keyword": _clean_text(record.get("keyword") or record.get("source_keyword"), 80),
        "video_id": video_id,
        "video_url": video_url,
        "video_title": _clean_text(record.get("video_title") or record.get("title"), 300),
        "text": text,
        "like_count": like_count,
        "captured_at": captured_at,
        "comment_published_at": comment_published_at,
        "is_creator": is_creator,
        "raw_json": _dumps(raw)[:4000],
        "fingerprint": fingerprint,
    }


def _fetch_evidences(conn: sqlite3.Connection, lead_id: int) -> List[Dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        "SELECT e.id, e.lead_id, e.platform_comment_id, e.text, e.author_region, e.keyword, "
        "e.video_title, e.video_url, e.comment_published_at, e.captured_at, e.like_count, e.raw_json, l.nickname "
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
    ip_location = result.get("ip_location") or normalize_ip_location(lead["ip_location"] or "")
    mentioned_region = result.get("mentioned_region") or ""
    college_region = result.get("college_region") or ""
    # region 严格保持与真实 IP 属地一致，不再被评论提及地域覆盖
    region = ip_location
    best_ev = pick_best_evidence(evidences, settings)
    summary_text = str(best_ev.get("text") or "") if best_ev else ""
    summary_video_url = str(best_ev.get("video_url") or "") if best_ev else ""

    published_times = [str(ev.get("comment_published_at") or "") for ev in evidences if ev.get("comment_published_at")]
    captured_times = [str(ev.get("captured_at") or "") for ev in evidences if ev.get("captured_at")]
    collected_candidates = [t for t in [str(lead["last_collected_at"] or ""), *captured_times] if t]
    last_collected_at = max(collected_candidates) if collected_candidates else str(lead["last_seen"] or "")
    # 真实活跃时间仅来源于证据真实发布时间，缺失时保留为空，严禁回退为采集时间
    last_active_at = max(published_times) if published_times else ""
    seen_candidates = [t for t in [str(lead["last_seen"] or ""), last_collected_at] if t]
    last_seen = max(seen_candidates) if seen_candidates else str(lead["last_seen"] or "")

    conn.execute(
        "UPDATE leads SET score = ?, grade = ?, contact_json = ?, has_contact = ?, "
        "signals_json = ?, persona = ?, need_type = ?, year_tag = ?, tags_json = ?, "
        "region = ?, ip_location = ?, mentioned_region = ?, college_region = ?, "
        "is_creator = ?, is_noise = ?, summary_text = ?, summary_video_url = ?, "
        "last_collected_at = ?, last_active_at = ?, last_seen = ?, updated_at = ? WHERE id = ?",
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
            ip_location,
            mentioned_region,
            college_region,
            1 if effective_creator else 0,
            1 if result.get("is_noise") else 0,
            summary_text,
            summary_video_url,
            last_collected_at,
            last_active_at,
            last_seen,
            _now(),
            lead_id,
        ),
    )


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def _evidence_temporal_compatible(existing: sqlite3.Row, item: Dict[str, Any]) -> bool:
    """校验新旧评论的时间逻辑兼容性：
    1) 新评论真实发布时间明显晚于历史证据采集时间（允许 5 分钟时钟偏差）→ 不得合并；
    2) 历史证据已有真实发布时间且与新评论发布时间冲突（偏差超过 60 秒）→ 不得合并。
    """
    inc_pub = _parse_iso_dt(item.get("comment_published_at"))
    if inc_pub is None:
        return True
    ev_cap = _parse_iso_dt(existing["captured_at"])
    if ev_cap is not None and inc_pub > ev_cap + timedelta(minutes=5):
        return False
    ev_pub = _parse_iso_dt(existing["comment_published_at"])
    if ev_pub is not None and abs((inc_pub - ev_pub).total_seconds()) > 60:
        return False
    return True


def _find_legacy_evidence_match(conn: sqlite3.Connection, item: Dict[str, Any]) -> Optional[sqlite3.Row]:
    """兼容历史无 platform_comment_id 证据与新带 ID 评论的去重匹配。
    仅在用户身份稳定、视频 ID 明确、候选唯一且通过时间逻辑校验时匹配；存在任何歧义或时间冲突时返回 None。
    """
    has_stable_user = bool(item["platform_user_id"]) or str(item["unique_key"]).startswith("url:")
    if not has_stable_user or not item["video_id"]:
        return None
    id_candidates = [
        val for val in dict.fromkeys([
            item["unique_key"],
            item["platform_user_id"],
            *item.get("alt_user_ids", []),
        ])
        if val and not val.startswith("anon:") and not val.startswith("name:")
    ]
    user_clauses: List[str] = []
    user_params: List[Any] = []
    if id_candidates:
        marks = ",".join("?" for _ in id_candidates)
        user_clauses.append(f"l.unique_key IN ({marks})")
        user_params.extend(id_candidates)
        user_clauses.append(f"l.platform_user_id IN ({marks})")
        user_params.extend(id_candidates)
    if item["profile_url"]:
        user_clauses.append("l.profile_url = ?")
        user_params.append(item["profile_url"])
    if not user_clauses:
        return None
    user_sql = "(" + " OR ".join(user_clauses) + ")"

    if item["platform_comment_id"]:
        # 新采集带原始评论 ID：仅匹配同一稳定用户、同一视频、同一正文且历史无原始 ID 的证据
        rows = conn.execute(
            "SELECT e.id, e.lead_id, e.platform_comment_id, e.comment_published_at, e.captured_at, l.deleted_at "
            "FROM evidences e JOIN leads l ON l.id = e.lead_id "
            f"WHERE e.platform = ? AND l.data_mode = ? AND {user_sql} "
            "AND e.platform_comment_id = '' AND e.video_id = ? AND e.text = ?",
            [item["platform"], item["data_mode"], *user_params, item["video_id"], item["text"]],
        ).fetchall()
        # 严格要求候选唯一且满足时间逻辑校验
        if len(rows) != 1:
            return None
        return rows[0] if _evidence_temporal_compatible(rows[0], item) else None

    # 反向兼容：DOM 兜底无评论 ID，但库内已有该稳定用户同视频同正文的带 ID 证据
    rows = conn.execute(
        "SELECT e.id, e.lead_id, e.platform_comment_id, e.comment_published_at, e.captured_at, l.deleted_at "
        "FROM evidences e JOIN leads l ON l.id = e.lead_id "
        f"WHERE e.platform = ? AND l.data_mode = ? AND {user_sql} "
        "AND e.platform_comment_id != '' AND e.video_id = ? AND e.text = ?",
        [item["platform"], item["data_mode"], *user_params, item["video_id"], item["text"]],
    ).fetchall()
    if len(rows) != 1:
        return None
    return rows[0] if _evidence_temporal_compatible(rows[0], item) else None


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
            "SELECT e.id, e.lead_id, e.platform_comment_id, e.comment_published_at, e.captured_at, l.deleted_at "
            "FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE e.fingerprint = ?",
            (item["fingerprint"],),
        ).fetchone()
        if existing_evidence and not item["platform_comment_id"] and not _evidence_temporal_compatible(existing_evidence, item):
            # 无 cid 但存在发布时间/采集时序冲突：视为新评论，用发布时间区分指纹避免误合并
            item["fingerprint"] = _fingerprint([
                item["platform"], item["data_mode"], item["unique_key"],
                item["video_id"], item["text"], item["comment_published_at"],
            ])
            existing_evidence = conn.execute(
                "SELECT e.id, e.lead_id, e.platform_comment_id, e.comment_published_at, e.captured_at, l.deleted_at "
                "FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE e.fingerprint = ?",
                (item["fingerprint"],),
            ).fetchone()
        if not existing_evidence and item["platform_comment_id"]:
            existing_evidence = conn.execute(
                "SELECT e.id, e.lead_id, e.platform_comment_id, e.comment_published_at, e.captured_at, l.deleted_at "
                "FROM evidences e JOIN leads l ON l.id = e.lead_id "
                "WHERE e.platform = ? AND l.data_mode = ? AND e.platform_comment_id = ? LIMIT 1",
                (item["platform"], item["data_mode"], item["platform_comment_id"]),
            ).fetchone()
        if not existing_evidence:
            existing_evidence = _find_legacy_evidence_match(conn, item)
        if existing_evidence:
            if str(existing_evidence["deleted_at"] or "") != "":
                stats["skipped"] += 1
                continue
            ev_id = int(existing_evidence["id"])
            lead_id = int(existing_evidence["lead_id"])
            backfilled_pub = False
            if item["platform_comment_id"] and not str(existing_evidence["platform_comment_id"] or ""):
                conn.execute(
                    "UPDATE evidences SET platform_comment_id = ? WHERE id = ?",
                    (item["platform_comment_id"], ev_id),
                )
            if item["comment_published_at"] and not str(existing_evidence["comment_published_at"] or ""):
                conn.execute(
                    "UPDATE evidences SET comment_published_at = ? WHERE id = ?",
                    (item["comment_published_at"], ev_id),
                )
                backfilled_pub = True
            # 重复采集旧评论：仅更新最近采集时间，严禁刷新真实活跃时间
            conn.execute(
                "UPDATE leads SET "
                "last_collected_at = MAX(CASE WHEN last_collected_at = '' THEN ? ELSE last_collected_at END, ?), "
                "last_seen = MAX(CASE WHEN last_seen = '' THEN ? ELSE last_seen END, ?) "
                "WHERE id = ?",
                (
                    item["captured_at"], item["captured_at"],
                    item["captured_at"], item["captured_at"],
                    lead_id,
                ),
            )
            if backfilled_pub:
                conn.execute(
                    "UPDATE leads SET last_active_at = COALESCE(("
                    "SELECT MAX(e.comment_published_at) FROM evidences e "
                    "WHERE e.lead_id = leads.id AND e.comment_published_at != ''"
                    "), '') WHERE id = ?",
                    (lead_id,),
                )
            stats["skipped"] += 1
            continue

        lead = conn.execute(
            "SELECT * FROM leads WHERE platform = ? AND data_mode = ? AND unique_key = ?",
            (item["platform"], item["data_mode"], item["unique_key"]),
        ).fetchone()
        if lead is not None and str(lead["deleted_at"] or "") != "":
            # 回收站中的线索不被静默复活，需用户显式恢复
            stats["skipped"] += 1
            continue
        if lead is None:
            cursor = conn.execute(
                "INSERT INTO leads(platform, data_mode, unique_key, platform_user_id, nickname, avatar_url, "
                "profile_url, region, ip_location, source_keyword, is_creator, "
                "first_seen, last_seen, last_collected_at, last_active_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item["platform"], item["data_mode"], item["unique_key"], item["platform_user_id"],
                    item["nickname"], item["avatar_url"], item["profile_url"], item["author_region"],
                    item["author_region"], item["source_keyword"], 1 if item["is_creator"] else 0,
                    item["captured_at"], item["captured_at"], item["captured_at"],
                    item["comment_published_at"], _now(), _now(),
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
                "ip_location = CASE WHEN ? != '' THEN ? ELSE ip_location END, "
                "region = CASE WHEN ? != '' THEN ? ELSE region END, "
                "source_keyword = CASE WHEN source_keyword = '' THEN ? ELSE source_keyword END, "
                "is_creator = MAX(is_creator, ?), "
                "first_seen = MIN(first_seen, ?), "
                "last_collected_at = MAX(CASE WHEN last_collected_at = '' THEN ? ELSE last_collected_at END, ?), "
                "last_active_at = CASE WHEN ? != '' THEN MAX(CASE WHEN last_active_at = '' THEN ? ELSE last_active_at END, ?) ELSE last_active_at END, "
                "last_seen = MAX(CASE WHEN last_seen = '' THEN ? ELSE last_seen END, ?), updated_at = ? "
                "WHERE id = ?",
                (
                    item["nickname"], item["nickname"], item["avatar_url"], item["profile_url"],
                    item["platform_user_id"], item["author_region"], item["author_region"],
                    item["author_region"], item["author_region"], item["source_keyword"],
                    1 if item["is_creator"] else 0,
                    item["captured_at"],
                    item["captured_at"], item["captured_at"],
                    item["comment_published_at"], item["comment_published_at"], item["comment_published_at"],
                    item["captured_at"], item["captured_at"],
                    _now(), lead_id,
                ),
            )
            stats["updated_leads"] += 1
        conn.execute(
            "INSERT INTO evidences(lead_id, task_id, platform, platform_comment_id, video_id, video_url, "
            "video_title, keyword, text, author_region, like_count, comment_published_at, captured_at, "
            "fingerprint, raw_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lead_id, task_id, item["platform"], item["platform_comment_id"], item["video_id"],
                item["video_url"], item["video_title"], item["source_keyword"], item["text"],
                item["author_region"], item["like_count"], item["comment_published_at"],
                item["captured_at"], item["fingerprint"], item["raw_json"],
            ),
        )
        stats["new_evidence"] += 1
        _rescore_lead(conn, lead_id, settings)
        if commit_each:
            conn.commit()
    return stats


def _annotation_label_keys(value: Any) -> List[str]:
    """把逗号分隔或多值的人工标签参数规整为合法键列表（去重保序）。"""
    if not value:
        return []
    raw = value if isinstance(value, (list, tuple)) else str(value).split(",")
    keys: List[str] = []
    for item in raw:
        key = str(item or "").strip().lower()
        if key in ANNOTATION_LABELS and key not in keys:
            keys.append(key)
    return keys


def _serialize_annotation(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    item = dict(row)
    key = str(item.get("label") or "")
    item["label_key"] = key
    item["label_text"] = ANNOTATION_LABELS.get(key, key)
    item["revision"] = int(item.get("revision") or 1)
    return item


def _annotation_map(conn: sqlite3.Connection, lead_ids: List[int]) -> Dict[int, Dict[str, Any]]:
    if not lead_ids:
        return {}
    placeholders = ",".join("?" for _ in lead_ids)
    rows = conn.execute(
        f"SELECT * FROM lead_annotations WHERE lead_id IN ({placeholders})", lead_ids
    ).fetchall()
    result: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        item = _serialize_annotation(row)
        if item:
            result[int(row["lead_id"])] = item
    return result


def get_annotation(conn: sqlite3.Connection, lead_id: int) -> Optional[Dict[str, Any]]:
    _require_lead(conn, lead_id)
    row = conn.execute("SELECT * FROM lead_annotations WHERE lead_id = ?", (lead_id,)).fetchone()
    return _serialize_annotation(row)


def _require_lead(conn: sqlite3.Connection, lead_id: int) -> sqlite3.Row:
    try:
        normalized = int(lead_id)
    except (TypeError, ValueError):
        raise ServiceError("线索 ID 必须是整数")
    row = conn.execute("SELECT id FROM leads WHERE id = ?", (normalized,)).fetchone()
    if not row:
        raise ServiceError("线索不存在")
    return row


def set_annotation(conn: sqlite3.Connection, lead_id: int, changes: Dict[str, Any]) -> Dict[str, Any]:
    """新增或修改人工标注。只写 lead_annotations，不触碰 leads/评分。"""
    if not isinstance(changes, dict):
        raise ServiceError("标注内容格式错误")
    _require_lead(conn, lead_id)
    lead_id = int(lead_id)
    existing = conn.execute("SELECT * FROM lead_annotations WHERE lead_id = ?", (lead_id,)).fetchone()
    label = changes.get("label")
    if label is None and existing is not None:
        label = existing["label"]
    label = str(label or "").strip()
    if label not in ANNOTATION_LABELS:
        raise ServiceError("人工标签无效，必须是六类之一")
    note = _clean_text(changes.get("note"), 1000) if "note" in changes else (existing["note"] if existing else "")
    annotator = (
        _clean_text(changes.get("annotator"), 60)
        if "annotator" in changes
        else (existing["annotator"] if existing else "")
    )
    now = _now()
    if existing is None:
        conn.execute(
            "INSERT INTO lead_annotations (lead_id, label, note, annotator, created_at, updated_at, revision) "
            "VALUES (?, ?, ?, ?, ?, ?, 1)",
            (lead_id, label, note, annotator, now, now),
        )
    else:
        conn.execute(
            "UPDATE lead_annotations SET label = ?, note = ?, annotator = ?, updated_at = ?, revision = revision + 1 "
            "WHERE lead_id = ?",
            (label, note, annotator, now, lead_id),
        )
    row = conn.execute("SELECT * FROM lead_annotations WHERE lead_id = ?", (lead_id,)).fetchone()
    return _serialize_annotation(row) or {}


def delete_annotation(conn: sqlite3.Connection, lead_id: int) -> bool:
    """清除人工标注（幂等）。返回是否确有删除。"""
    _require_lead(conn, lead_id)
    cursor = conn.execute("DELETE FROM lead_annotations WHERE lead_id = ?", (int(lead_id),))
    return cursor.rowcount > 0


def _strip_blind_fields(item: Dict[str, Any]) -> Dict[str, Any]:
    for key in BLIND_HIDDEN_FIELDS:
        item.pop(key, None)
    item["blind"] = True
    return item


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _province_scope_sql(settings: Dict[str, Any], alias: str = "l") -> Tuple[str, List[Any]]:
    """统一的目标省份过滤条件：仅依据真实 IP 属地（ip_location），确保列表、统计与导出完全一致。"""
    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    if only_ip:
        return f"({alias}.data_mode = 'demo' OR {alias}.ip_location LIKE ?)", [f"{province}%"]
    return "1 = 1", []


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
    deleted: Optional[Any] = None,
    annotation: Optional[str] = None,
    annotation_label: Optional[str] = None,
    blind: Optional[Any] = None,
) -> Tuple[str, List[Any]]:
    if _truthy(blind):
        # 盲标模式：自动分级、评分、画像、目标年份、噪音/创作者过滤均不参与筛选，
        # 防止通过收窄/排除条件反推自动等级或画像。
        grade = None
        min_score = None
        max_score = None
        persona = None
        need_type = None
        year_tag = None
        hide_noise = None
        hide_creator = None
    clauses: List[str] = ["1 = 1"]
    params: List[Any] = []
    if _truthy(deleted):
        clauses.append("l.deleted_at != ''")
    else:
        clauses.append("l.deleted_at = ''")
    if query:
        like = f"%{query.strip()}%"
        clauses.append(
            "(l.nickname LIKE ? OR l.ip_location LIKE ? OR l.mentioned_region LIKE ? OR l.college_region LIKE ? "
            "OR l.source_keyword LIKE ? OR l.platform_user_id LIKE ? "
            "OR l.note LIKE ? OR l.contact_json LIKE ? OR l.manual_contact_json LIKE ? OR l.persona LIKE ? "
            "OR l.need_type LIKE ? OR l.year_tag LIKE ? OR l.tags_json LIKE ? OR EXISTS ("
            "SELECT 1 FROM evidences e WHERE e.lead_id = l.id AND (e.text LIKE ? OR e.keyword LIKE ?)))"
        )
        params.extend([like] * 15)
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
        clauses.append("l.ip_location LIKE ?")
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
    if ip_province and not _truthy(deleted):
        clauses.append("(l.data_mode = 'demo' OR l.ip_location LIKE ?)")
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
    annotation = str(annotation or "").strip().lower()
    if annotation == "annotated":
        clauses.append("EXISTS (SELECT 1 FROM lead_annotations a WHERE a.lead_id = l.id)")
    elif annotation == "unannotated":
        clauses.append("NOT EXISTS (SELECT 1 FROM lead_annotations a WHERE a.lead_id = l.id)")
    label_keys = _annotation_label_keys(annotation_label)
    if label_keys:
        clauses.append(
            "EXISTS (SELECT 1 FROM lead_annotations a WHERE a.lead_id = l.id AND a.label IN ("
            + ",".join("?" for _ in label_keys) + "))"
        )
        params.extend(label_keys)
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
    item["ip_location"] = str(item.get("ip_location") or "")
    item["mentioned_region"] = str(item.get("mentioned_region") or "")
    item["college_region"] = str(item.get("college_region") or "")
    item["region"] = item["ip_location"]
    item["first_seen_at"] = str(item.get("first_seen") or "")
    item["last_collected_at"] = str(item.get("last_collected_at") or item.get("last_seen") or "")
    item["last_active_at"] = str(item.get("last_active_at") or "")
    item["deleted_at"] = str(item.get("deleted_at") or "")
    item["deleted_reason"] = str(item.get("deleted_reason") or "")
    item["is_deleted"] = bool(item["deleted_at"])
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
    deleted: Optional[Any] = None,
    sort: str = "score",
    page: int = 1,
    page_size: int = 20,
    annotation: Optional[str] = None,
    annotation_label: Optional[str] = None,
    blind: Optional[Any] = None,
) -> Dict[str, Any]:
    settings = db.get_settings(conn)
    is_blind = _truthy(blind)
    where, params = _lead_filters(
        query=query, grade=grade, status=status, region=region, keyword=keyword,
        has_contact=has_contact, data_mode=data_mode, min_score=min_score,
        persona=persona, need_type=need_type, year_tag=year_tag,
        hide_noise=hide_noise, hide_creator=hide_creator, due_follow=due_follow,
        deleted=deleted, annotation=annotation, annotation_label=annotation_label,
        blind=is_blind,
        ip_province=(
            str(settings.get("province") or "湖南")
            if settings.get("only_target_province", True) else None
        ),
    )
    order = {
        "score": "l.score DESC, CASE WHEN l.last_active_at = '' THEN 1 ELSE 0 END ASC, l.last_active_at DESC, l.last_collected_at DESC",
        "last_seen": "CASE WHEN l.last_active_at = '' THEN 1 ELSE 0 END ASC, l.last_active_at DESC, l.last_collected_at DESC, l.score DESC",
        "last_active": "CASE WHEN l.last_active_at = '' THEN 1 ELSE 0 END ASC, l.last_active_at DESC, l.last_collected_at DESC, l.score DESC",
        "last_collected": "CASE WHEN l.last_collected_at = '' THEN 1 ELSE 0 END ASC, l.last_collected_at DESC, l.score DESC",
        "created_at": "l.first_seen DESC, l.id DESC",
        "deleted_at": "l.deleted_at DESC, l.id DESC",
        "next_follow": "CASE WHEN l.next_follow_at = '' THEN 1 ELSE 0 END ASC, l.next_follow_at ASC, l.score DESC",
    }.get(
        sort,
        "l.deleted_at DESC, l.id DESC"
        if _truthy(deleted)
        else "l.score DESC, CASE WHEN l.last_active_at = '' THEN 1 ELSE 0 END ASC, l.last_active_at DESC, l.last_collected_at DESC",
    )
    if is_blind:
        # 盲标下排序不得按自动评分/等级隐含泄露分级：统一改为按采集时间倒序。
        order = "l.last_collected_at DESC, l.id DESC"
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
    items = [_serialize_lead(row) for row in rows]
    annotations = _annotation_map(conn, [int(item["id"]) for item in items])
    for item in items:
        item["annotation"] = annotations.get(int(item["id"]))
        if is_blind:
            _strip_blind_fields(item)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
        "blind": is_blind,
    }


def get_lead(
    conn: sqlite3.Connection,
    lead_id: int,
    blind: Optional[Any] = None,
    version_id: Optional[Any] = None,
) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if not row:
        raise ServiceError("线索不存在")
    settings = db.get_settings(conn)
    item = _serialize_lead(row, with_latest=False)
    evidences = conn.execute(
        "SELECT id, task_id, platform_comment_id, video_id, video_url, video_title, keyword, text, "
        "author_region, like_count, comment_published_at, captured_at "
        "FROM evidences WHERE lead_id = ? ORDER BY COALESCE(NULLIF(comment_published_at, ''), captured_at) DESC, id DESC",
        (lead_id,),
    ).fetchall()
    item["evidences"] = [dict(e) for e in evidences]
    logs = conn.execute(
        "SELECT id, action_type, status_from, status_to, note_from, note_to, "
        "next_follow_from, next_follow_to, source, content, next_follow_at, created_at "
        "FROM follow_logs WHERE lead_id = ? ORDER BY created_at DESC, id DESC LIMIT 50",
        (lead_id,),
    ).fetchall()
    item["follow_logs"] = [dict(log_row) for log_row in logs]
    item["scripts"] = generate_scripts(item, item["evidences"], settings)
    annotation = conn.execute("SELECT * FROM lead_annotations WHERE lead_id = ?", (lead_id,)).fetchone()
    item["annotation"] = _serialize_annotation(annotation)
    if _truthy(blind):
        _strip_blind_fields(item)
    else:
        v4_ver = None
        if version_id not in (None, ""):
            try:
                v4_ver = _get_compare_v4_version(conn, version_id)
            except ServiceError:
                v4_ver = None
        item["v4_preview"] = _score_lead_v4_preview(conn, row, item["evidences"], settings, v4_version=v4_ver)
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
    note_changed = ("note" in changes) and (new_note != old_note)
    next_changed = ("next_follow_at" in changes) and (new_next != old_next)
    if explicit_log or status_changed or note_changed or next_changed:
        changed_kinds = [
            kind
            for kind, flag in (
                ("status_change", status_changed),
                ("note_change", note_changed),
                ("next_follow_change", next_changed),
            )
            if flag
        ]
        if len(changed_kinds) > 1:
            action_type = "multi_update"
        elif len(changed_kinds) == 1:
            action_type = changed_kinds[0]
        else:
            action_type = "manual_log"

        parts: List[str] = []
        if explicit_log:
            parts.append(explicit_log)
        else:
            if note_changed:
                if new_note and not old_note:
                    parts.append(f"新增备注：{new_note}")
                elif not new_note and old_note:
                    parts.append(f"清空备注（原：{old_note[:80]}）")
                else:
                    parts.append(f"修改备注：{new_note}")
            if next_changed:
                if new_next and not old_next:
                    parts.append(f"设置回访时间：{new_next}")
                elif not new_next and old_next:
                    parts.append(f"清除回访时间（原：{old_next}）")
                else:
                    parts.append(f"修改回访时间：{old_next} → {new_next}")
        log_content = "；".join(parts)
        conn.execute(
            "INSERT INTO follow_logs("
            "lead_id, action_type, status_from, status_to, note_from, note_to, "
            "next_follow_from, next_follow_to, source, content, next_follow_at, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lead_id,
                action_type,
                old_status,
                new_status,
                old_note if note_changed else "",
                new_note if note_changed else "",
                old_next if next_changed else "",
                new_next if next_changed else "",
                "single",
                log_content,
                new_next if next_changed else "",
                _now(),
            ),
        )

    if needs_rescore:
        _rescore_lead(conn, lead_id, db.get_settings(conn))

    return get_lead(conn, lead_id)


def trash_leads(conn: sqlite3.Connection, ids: List[int], reason: str = "manual_delete") -> Dict[str, int]:
    """将线索移入回收站（软删除），避免误删导致不可恢复。"""
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    marks = ",".join("?" for _ in clean_ids)
    rows = conn.execute(
        f"SELECT id, status FROM leads WHERE id IN ({marks}) AND deleted_at = ''", clean_ids
    ).fetchall()
    if not rows:
        return {"affected": 0}
    now = _now()
    target_ids = [int(r["id"]) for r in rows]
    target_marks = ",".join("?" for _ in target_ids)
    conn.execute(
        f"UPDATE leads SET deleted_at = ?, deleted_reason = ?, updated_at = ? WHERE id IN ({target_marks})",
        [now, _clean_text(reason, 60), now] + target_ids,
    )
    reason_label = {"manual_delete": "单条移入回收站", "bulk_delete": "批量移入回收站", "expired_cleanup": "过期低意向清理移入回收站"}.get(reason, reason)
    for row in rows:
        conn.execute(
            "INSERT INTO follow_logs(lead_id, action_type, status_from, status_to, source, content, created_at) "
            "VALUES (?, 'trash', ?, ?, ?, ?, ?)",
            (int(row["id"]), row["status"], row["status"], "batch" if len(rows) > 1 else "single", reason_label, now),
        )
    return {"affected": len(target_ids)}


def restore_leads(conn: sqlite3.Connection, ids: List[int]) -> Dict[str, int]:
    """从回收站恢复线索。"""
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    marks = ",".join("?" for _ in clean_ids)
    rows = conn.execute(
        f"SELECT id, status FROM leads WHERE id IN ({marks}) AND deleted_at != ''", clean_ids
    ).fetchall()
    if not rows:
        return {"affected": 0}
    now = _now()
    target_ids = [int(r["id"]) for r in rows]
    target_marks = ",".join("?" for _ in target_ids)
    conn.execute(
        f"UPDATE leads SET deleted_at = '', deleted_reason = '', updated_at = ? WHERE id IN ({target_marks})",
        [now] + target_ids,
    )
    for row in rows:
        conn.execute(
            "INSERT INTO follow_logs(lead_id, action_type, status_from, status_to, source, content, created_at) "
            "VALUES (?, 'restore', ?, ?, ?, ?, ?)",
            (int(row["id"]), row["status"], row["status"], "batch" if len(rows) > 1 else "single", "从回收站恢复线索", now),
        )
    return {"affected": len(target_ids)}


def purge_leads(conn: sqlite3.Connection, ids: List[int]) -> Dict[str, int]:
    """彻底删除回收站中的线索（仅允许删除已软删除的线索）。"""
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    marks = ",".join("?" for _ in clean_ids)
    cursor = conn.execute(
        f"DELETE FROM leads WHERE id IN ({marks}) AND deleted_at != ''", clean_ids
    )
    return {"affected": cursor.rowcount}


def bulk_leads(conn: sqlite3.Connection, ids: List[int], action: str, value: Any = None) -> Dict[str, int]:
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    if action == "delete":
        return trash_leads(conn, clean_ids, reason="bulk_delete")
    if action == "restore":
        return restore_leads(conn, clean_ids)
    if action == "purge":
        return purge_leads(conn, clean_ids)
    if action == "status" and value in VALID_STATUSES:
        marks = ",".join("?" for _ in clean_ids)
        rows = conn.execute(
            f"SELECT id, status FROM leads WHERE id IN ({marks}) AND deleted_at = ''", clean_ids
        ).fetchall()
        if not rows:
            return {"affected": 0}
        now = _now()
        target_ids = [int(r["id"]) for r in rows]
        target_marks = ",".join("?" for _ in target_ids)
        cursor = conn.execute(
            f"UPDATE leads SET status = ?, updated_at = ? WHERE id IN ({target_marks})",
            [value, now] + target_ids,
        )
        for row in rows:
            old_status = str(row["status"])
            if old_status != value:
                conn.execute(
                    "INSERT INTO follow_logs("
                    "lead_id, action_type, status_from, status_to, source, content, created_at"
                    ") VALUES (?, 'batch_status', ?, ?, 'batch', ?, ?)",
                    (
                        int(row["id"]),
                        old_status,
                        value,
                        f"批量修改状态：{STATUS_LABELS.get(old_status, old_status)} → {STATUS_LABELS.get(value, value)}",
                        now,
                    ),
                )
        return {"affected": cursor.rowcount}
    raise ServiceError("不支持的批量操作")


def delete_demo_data(conn: sqlite3.Connection) -> Dict[str, int]:
    cursor = conn.execute("DELETE FROM leads WHERE data_mode = 'demo'")
    conn.execute("DELETE FROM tasks WHERE mode = 'demo'")
    return {"deleted_leads": cursor.rowcount}


def cleanup_expired_leads(
    conn: sqlite3.Connection,
    dry_run: bool = False,
    include_unknown_active: bool = False,
) -> Dict[str, Any]:
    """按 keep_days 将过期低意向真实线索移入回收站。
    默认禁止将真实活跃时间未知（last_active_at=''）的线索认定为长期未活跃；
    仅当显式开启 include_unknown_active=True 时，才补充按最近采集时间清理未知活跃时间线索。
    严格保护：有跟进历史、有回访计划（含未来回访）、有备注、有联系方式、存在人工标注，
    或非 C 类/已跟进线索。人工标注（无论标签为何、是否带备注）默认禁止被过期清理；
    预览（dry_run）与执行共用同一套条件，保证两者口径一致。
    手动移入回收站、恢复与彻底删除不在此限制内（彻底删除时标注级联删除）。
    """
    settings = db.get_settings(conn)
    keep_days = max(1, int(settings.get("keep_days", 90)))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(timespec="seconds")
    include_unknown = bool(include_unknown_active)

    base_c_where = "deleted_at = '' AND data_mode = 'real' AND grade = 'C'"
    protection_where = (
        "status IN ('new', 'invalid') "
        "AND note = '' "
        "AND has_contact = 0 "
        "AND next_follow_at = '' "
        "AND NOT EXISTS (SELECT 1 FROM follow_logs fl WHERE fl.lead_id = leads.id)"
        " AND NOT EXISTS (SELECT 1 FROM lead_annotations la WHERE la.lead_id = leads.id)"
    )
    active_time_cond = "(last_active_at != '' AND last_active_at < ?)"
    collected_time_cond = "(last_active_at = '' AND COALESCE(NULLIF(last_collected_at, ''), NULLIF(last_seen, '')) IS NOT NULL AND COALESCE(NULLIF(last_collected_at, ''), NULLIF(last_seen, '')) < ?)"

    if include_unknown:
        time_cond = f"({active_time_cond} OR {collected_time_cond})"
        time_params: Tuple[Any, ...] = (cutoff, cutoff)
    else:
        time_cond = active_time_cond
        time_params = (cutoff,)

    expired_c_where = f"{base_c_where} AND {time_cond}"
    eligible_where = f"{expired_c_where} AND {protection_where}"

    total_expired_c = int(
        conn.execute(f"SELECT COUNT(*) AS c FROM leads WHERE {expired_c_where}", time_params).fetchone()["c"]
    )
    eligible_rows = conn.execute(
        f"SELECT id, nickname, ip_location, grade, status, last_active_at, last_collected_at, last_seen, summary_text "
        f"FROM leads WHERE {eligible_where} "
        "ORDER BY COALESCE(NULLIF(last_active_at, ''), NULLIF(last_collected_at, ''), last_seen) ASC",
        time_params,
    ).fetchall()
    # 过期集合内因存在人工标注而受保护的条数（已计入 protected_count 分项）
    annotated_protected_count = int(
        conn.execute(
            f"SELECT COUNT(*) AS c FROM leads WHERE {expired_c_where} "
            "AND EXISTS (SELECT 1 FROM lead_annotations la WHERE la.lead_id = leads.id)",
            time_params,
        ).fetchone()["c"]
    )

    by_active_time_count = sum(1 for r in eligible_rows if str(r["last_active_at"] or "") != "")
    by_collected_time_count = len(eligible_rows) - by_active_time_count
    unknown_active_skipped_count = 0
    if not include_unknown:
        unknown_active_skipped_count = int(
            conn.execute(
                f"SELECT COUNT(*) AS c FROM leads WHERE {base_c_where} AND {collected_time_cond} AND {protection_where}",
                (cutoff,),
            ).fetchone()["c"]
        )

    count = len(eligible_rows)
    protected_count = max(0, total_expired_c - count)
    basis_parts = [f"按真实活跃时间 {by_active_time_count} 条"]
    if include_unknown:
        basis_parts.append(f"按最近采集时间（活跃时间未知）{by_collected_time_count} 条")
    elif unknown_active_skipped_count > 0:
        basis_parts.append(f"另有 {unknown_active_skipped_count} 条活跃时间未知线索默认受保护")
    basis_summary = "；".join(basis_parts)

    if dry_run:
        sample = []
        for r in eligible_rows[:10]:
            has_active = bool(str(r["last_active_at"] or ""))
            sample.append({
                "id": int(r["id"]),
                "nickname": r["nickname"],
                "ip_location": r["ip_location"],
                "last_active_at": str(r["last_active_at"] or ""),
                "last_collected_at": str(r["last_collected_at"] or r["last_seen"] or ""),
                "cleanup_basis": "last_active_at" if has_active else "last_collected_at",
                "cleanup_basis_label": "按真实活跃时间" if has_active else "按最近采集时间（活跃时间未知）",
                "summary_text": str(r["summary_text"] or "")[:80],
            })
        return {
            "count": count,
            "protected_count": protected_count,
            "annotated_protected_count": annotated_protected_count,
            "include_unknown_active": include_unknown,
            "by_active_time_count": by_active_time_count,
            "by_collected_time_count": by_collected_time_count,
            "unknown_active_skipped_count": unknown_active_skipped_count,
            "basis_summary": basis_summary,
            "keep_days": keep_days,
            "cutoff": cutoff,
            "sample": sample,
        }
    target_ids = [int(r["id"]) for r in eligible_rows]
    moved = trash_leads(conn, target_ids, reason="expired_cleanup")["affected"] if target_ids else 0
    return {
        "deleted": moved,
        "moved_to_trash": moved,
        "protected_count": protected_count,
        "annotated_protected_count": annotated_protected_count,
        "include_unknown_active": include_unknown,
        "by_active_time_count": by_active_time_count,
        "by_collected_time_count": by_collected_time_count,
        "unknown_active_skipped_count": unknown_active_skipped_count,
        "basis_summary": basis_summary,
        "keep_days": keep_days,
        "cutoff": cutoff,
    }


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
        annotation=filters.get("annotation"), annotation_label=filters.get("annotation_label"),
        ip_province=(
            str(settings.get("province") or "湖南")
            if settings.get("only_target_province", True) else None
        ),
    )
    rows = conn.execute(
        "SELECT l.*, "
        "(SELECT e.text FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_text, "
        "(SELECT e.video_url FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_video_url "
        f"FROM leads l WHERE {where} ORDER BY l.score DESC, CASE WHEN l.last_active_at = '' THEN 1 ELSE 0 END ASC, l.last_active_at DESC, l.last_collected_at DESC",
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
        "线索ID", "昵称", "意向等级", "意向分", "跟进状态", "下次回访",
        "IP属地", "评论提及地域", "意向院校地域",
        "手机号", "微信号", "QQ",
        "抖音用户ID", "主页链接", "来源关键词", "代表评论", "评论视频", "评分依据",
        "人群分类", "核心需求", "目标年份", "详细标签", "建议跟进策略",
        "首次发现", "最近采集", "真实活跃时间", "备注", "数据模式",
    ])
    for row in rows:
        item = _serialize_lead(row)
        contacts = item["contact"]
        writer.writerow([
            item["id"], item["nickname"], item["grade"], item["score"],
            STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""),
            item.get("ip_location", ""), item.get("mentioned_region", ""), item.get("college_region", ""),
            " / ".join(contacts.get("phones", [])), " / ".join(contacts.get("wechat", [])),
            " / ".join(contacts.get("qq", [])), item["platform_user_id"], item["profile_url"],
            item["source_keyword"], item.get("latest_text", ""), item.get("latest_video_url", ""),
            "；".join(f'{s["label"]}{s["points"]:+d}' for s in item["signals"]),
            item.get("persona", ""), item.get("need_type", ""), item.get("year_tag", ""),
            " / ".join(item.get("tags", [])), item.get("advice", ""),
            item["first_seen"], item.get("last_collected_at", ""), item.get("last_active_at") or "未知",
            item["note"],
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
        "IP属地", "评论提及地域", "意向院校地域",
        "手机号", "微信号", "QQ", "抖音用户ID", "主页链接", "来源关键词",
        "代表评论", "评论视频", "详细标签", "评分依据", "建议跟进策略",
        "首次发现", "最近采集", "真实活跃时间",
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
            item.get("ip_location", ""), item.get("mentioned_region", ""), item.get("college_region", ""),
            " / ".join(contacts.get("phones", [])),
            " / ".join(contacts.get("wechat", [])), " / ".join(contacts.get("qq", [])),
            item["platform_user_id"], item["profile_url"], item["source_keyword"],
            item.get("latest_text", ""), item.get("latest_video_url", ""),
            " / ".join(item.get("tags", [])),
            "；".join(f'{s["label"]}{s["points"]:+d}' for s in item["signals"]),
            item.get("advice", ""), _friendly_time(item["first_seen"]),
            _friendly_time(item.get("last_collected_at", "")),
            _friendly_time(item.get("last_active_at", "")) if item.get("last_active_at") else "未知", item["note"],
            MODE_LABELS.get(item["data_mode"], item["data_mode"]),
        ])
    builder.add_sheet(
        "线索明细", detail_rows,
        widths=[8, 18, 9, 8, 10, 14, 16, 12, 10, 12, 14, 14, 16, 16, 12, 22, 32, 16, 46, 32, 28, 40, 46, 18, 18, 18, 26, 10],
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
    prov_sql, prov_params = _province_scope_sql(settings, "l")
    scope_sql = f"l.deleted_at = '' AND {prov_sql}"
    scope_params = prov_params + prov_params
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


def is_task_active(task: Dict[str, Any]) -> bool:
    status = str(task.get("status") or "")
    if status in ACTIVE_TASK_STATUSES:
        return True
    return status == "waiting_verification" and not task.get("finished_at")


def evaluate_task_outcome(
    stats: Dict[str, Any],
    failed_items: Optional[List[Dict[str, Any]]] = None,
    login_expired: bool = False,
    verification_reason: str = "",
) -> Tuple[str, str, str]:
    """根据采集统计与失败明细精确判定任务终态，杜绝虚假成功。返回 (status, failure_reason, message)。"""
    failures = list(failed_items or [])
    if login_expired:
        reason = str(stats.get("login_reason") or "抖音登录态已失效或页面要求重新登录")
        return "login_expired", reason, "抖音登录态已失效，请重新登录后重试"
    if verification_reason:
        return "waiting_verification", verification_reason, f"等待验证未完成：{verification_reason}"

    ingested = int(stats.get("new_leads", 0)) + int(stats.get("updated_leads", 0)) + int(stats.get("new_evidence", 0))
    scanned_videos = int(stats.get("scanned_videos", 0))
    videos_succeeded = (
        int(stats["videos_succeeded"])
        if "videos_succeeded" in stats
        else scanned_videos
    )
    video_failures = [f for f in failures if isinstance(f, dict) and f.get("type") == "video"]
    videos_failed = (
        int(stats["videos_failed"])
        if "videos_failed" in stats
        else len(video_failures)
    )
    videos_attempted = (
        int(stats["videos_attempted"])
        if "videos_attempted" in stats
        else (videos_succeeded + videos_failed)
    )
    search_hits = int(stats.get("search_hits", 0))
    comments_seen = int(stats.get("comments_seen", 0))
    filtered_region = int(stats.get("filtered_region", 0))
    skipped_videos_region = int(stats.get("skipped_videos_region", 0))
    skipped_videos_dup = int(stats.get("skipped_videos_dup", 0))
    skipped_comments = int(stats.get("skipped", 0))
    error_count = max(len(failures), int(stats.get("errors", 0)), videos_failed)

    # 全部尝试视频失败且无任何成功处理的视频，必须判定为 failed（不得误判为 partial_success）
    if videos_attempted > 0 and videos_succeeded == 0 and (videos_failed > 0 or error_count > 0):
        first_reason = (video_failures[0].get("reason", "") if video_failures else (failures[0].get("reason", "") if failures else ""))
        reason = first_reason or f"全部 {videos_attempted} 个视频采集失败，无成功处理视频"
        return "failed", reason, f"采集失败：{reason}"

    if error_count > 0 and videos_succeeded == 0 and ingested == 0 and skipped_videos_region == 0 and skipped_videos_dup == 0:
        first_reason = failures[0].get("reason", "") if failures else ""
        reason = first_reason or f"全部关键词采集失败（异常 {error_count} 项）"
        return "failed", reason, f"采集失败：{reason}"

    if search_hits == 0 and videos_attempted == 0 and videos_succeeded == 0 and comments_seen == 0 and error_count == 0:
        reason = "所选关键词未搜索到任何可用视频结果"
        return "no_results", reason, "无搜索结果"

    if error_count > 0:
        reason = f"部分关键词或视频采集失败（成功视频 {videos_succeeded} 个，失败 {error_count} 项），其余已完成"
        return "partial_success", reason, f"部分成功：成功视频 {videos_succeeded} 个，{error_count} 项失败可重试"

    filtered_total = filtered_region + skipped_videos_region + skipped_videos_dup + skipped_comments
    if ingested == 0 and filtered_total > 0:
        parts = []
        if skipped_videos_region:
            parts.append(f"外省视频 {skipped_videos_region} 个")
        if skipped_videos_dup:
            parts.append(f"重复/冷却视频 {skipped_videos_dup} 个")
        if filtered_region:
            parts.append(f"外省或无属地评论 {filtered_region} 条")
        if skipped_comments:
            parts.append(f"重复评论 {skipped_comments} 条")
        reason = "本次扫描内容全部被过滤或去重（" + "，".join(parts) + "）"
        return "all_filtered", reason, "全部被过滤（无新增线索）"

    return "completed", "", "采集成功"


def _serialize_task(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    item["keywords"] = _parse_json(item.pop("keywords_json", "[]"), [])
    item["config"] = _parse_json(item.pop("config_json", "{}"), {})
    item["stats"] = _parse_json(item.pop("stats_json", "{}"), {})
    item["failed_items"] = _parse_json(item.pop("failed_items_json", "[]"), [])
    item["failure_reason"] = str(item.get("failure_reason") or item.get("error") or "")
    item["status_label"] = TASK_STATUS_LABELS.get(str(item.get("status") or ""), str(item.get("status") or ""))
    return item


def create_task(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
    mode = payload.get("mode") or "real"
    if mode not in VALID_TASK_MODES:
        raise ServiceError("无效的采集模式")
    if mode == "real":
        active_real = conn.execute(
            "SELECT id FROM tasks WHERE mode = 'real' AND ("
            "status IN ('queued', 'running', 'stopping') "
            "OR (status = 'waiting_verification' AND finished_at IS NULL)"
            ") ORDER BY id DESC LIMIT 1"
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
    if "retry_keywords" in incoming_config and isinstance(incoming_config.get("retry_keywords"), list):
        retry_kws = [
            _clean_text(kw, 40)
            for kw in incoming_config["retry_keywords"]
            if _clean_text(kw, 40)
        ]
        config["retry_keywords"] = list(dict.fromkeys(retry_kws))
    if isinstance(incoming_config.get("retry_videos"), list):
        clean_retry_videos: List[Dict[str, str]] = []
        seen_rvids: set[str] = set()
        for entry in incoming_config["retry_videos"]:
            if not isinstance(entry, dict):
                continue
            vid = _clean_text(entry.get("video_id"), 80)
            kw = _clean_text(entry.get("keyword"), 40)
            if vid and vid not in seen_rvids:
                seen_rvids.add(vid)
                clean_retry_videos.append({"video_id": vid, "keyword": kw})
        if clean_retry_videos:
            config["retry_videos"] = clean_retry_videos
            config["retry_video_ids"] = [item["video_id"] for item in clean_retry_videos]
    elif isinstance(incoming_config.get("retry_video_ids"), list):
        retry_videos = [
            _clean_text(vid, 80)
            for vid in incoming_config["retry_video_ids"]
            if _clean_text(vid, 80)
        ]
        if retry_videos:
            config["retry_video_ids"] = list(dict.fromkeys(retry_videos))
    if isinstance(incoming_config.get("exclude_video_ids"), list):
        excl_vids = [
            _clean_text(vid, 80)
            for vid in incoming_config["exclude_video_ids"]
            if _clean_text(vid, 80)
        ]
        if excl_vids:
            config["exclude_video_ids"] = list(dict.fromkeys(excl_vids))
    parent_task_id = payload.get("parent_task_id")
    if parent_task_id is not None:
        try:
            parent_task_id = int(parent_task_id)
        except (TypeError, ValueError):
            parent_task_id = None
    name = _clean_text(payload.get("name"), 80) or f"{'演示采集' if mode == 'demo' else '抖音采集'} · {datetime.now().strftime('%m-%d %H:%M')}"
    cursor = conn.execute(
        "INSERT INTO tasks(name, mode, keywords_json, config_json, status, stats_json, "
        "failure_reason, failed_items_json, parent_task_id, created_at) "
        "VALUES (?, ?, ?, ?, 'queued', '{}', '', '[]', ?, ?)",
        (name, mode, _dumps(keywords), _dumps(config), parent_task_id, _now()),
    )
    return get_task(conn, int(cursor.lastrowid))


def create_retry_task(conn: sqlite3.Connection, task_id: int) -> Dict[str, Any]:
    """精准重试原任务中失败的关键词和/或失败的视频（混合失败时分别处理，不丢弃视频 ID，不重复成功部分）。"""
    source = get_task(conn, task_id)
    if is_task_active(source):
        raise ServiceError("原任务仍在运行，请等待结束或先停止后再重试")
    failed_items = source.get("failed_items") or []
    retry_keywords: List[str] = []
    retry_videos: List[Dict[str, str]] = []
    seen_video_ids: set[str] = set()
    display_keywords: List[str] = []
    for entry in failed_items:
        if not isinstance(entry, dict):
            continue
        entry_type = str(entry.get("type") or "")
        kw = _clean_text(entry.get("keyword"), 40)
        vid = _clean_text(entry.get("video_id"), 80)
        if entry_type == "video" and vid:
            if vid not in seen_video_ids:
                seen_video_ids.add(vid)
                retry_videos.append({"video_id": vid, "keyword": kw})
            if kw and kw not in display_keywords:
                display_keywords.append(kw)
        elif kw:
            if kw not in retry_keywords:
                retry_keywords.append(kw)
            if kw not in display_keywords:
                display_keywords.append(kw)
    if not retry_keywords and not retry_videos:
        retry_keywords = list(source.get("keywords") or [])
        display_keywords = list(retry_keywords)
    if not display_keywords:
        display_keywords = list(source.get("keywords") or [])
    if not display_keywords and not retry_videos:
        raise ServiceError("原任务没有可重试的关键词或视频")
    retry_config = dict(source.get("config") or {})
    retry_config["skip_recent_hours"] = 0
    retry_config["retry_keywords"] = retry_keywords
    if retry_videos:
        retry_config["retry_videos"] = retry_videos
        retry_config["retry_video_ids"] = [item["video_id"] for item in retry_videos]
    else:
        retry_config.pop("retry_videos", None)
        retry_config.pop("retry_video_ids", None)

    # 汇总原任务已成功处理的视频 ID，在混合重试时排除，避免重复采集
    succeeded_vids: List[str] = []
    source_stats = source.get("stats") or {}
    if isinstance(source_stats.get("succeeded_video_ids"), list):
        for vid in source_stats["succeeded_video_ids"]:
            clean_vid = _clean_text(vid, 80)
            if clean_vid and clean_vid not in seen_video_ids and clean_vid not in succeeded_vids:
                succeeded_vids.append(clean_vid)
    for row in conn.execute(
        "SELECT DISTINCT video_id FROM evidences WHERE task_id = ? AND video_id != ''", (task_id,)
    ).fetchall():
        clean_vid = _clean_text(row["video_id"], 80)
        if clean_vid and clean_vid not in seen_video_ids and clean_vid not in succeeded_vids:
            succeeded_vids.append(clean_vid)
    if succeeded_vids:
        retry_config["exclude_video_ids"] = succeeded_vids[:1000]
    else:
        retry_config.pop("exclude_video_ids", None)
    retry_name = _clean_text(f"重试 #{task_id} · {source['name']}", 80)
    return create_task(conn, {
        "name": retry_name,
        "mode": source["mode"],
        "keywords": display_keywords or ["重试视频"],
        "config": retry_config,
        "parent_task_id": task_id,
    })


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
    failure_reason: Optional[str] = None,
    failed_items: Optional[List[Dict[str, Any]]] = None,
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
        if failure_reason is None and error:
            fields.append("failure_reason = ?")
            params.append(error)
    if failure_reason is not None:
        fields.append("failure_reason = ?")
        params.append(_clean_text(failure_reason, 500))
    if failed_items is not None:
        fields.append("failed_items_json = ?")
        params.append(_dumps(failed_items[:200]))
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
    rows = conn.execute(
        "SELECT id FROM tasks WHERE status IN ('queued','running','stopping') "
        "OR (status = 'waiting_verification' AND finished_at IS NULL)"
    ).fetchall()
    reason = "服务重启，任务已中断，可重新发起或重试失败部分"
    for row in rows:
        conn.execute(
            "UPDATE tasks SET status = 'interrupted', error = ?, failure_reason = ?, finished_at = ? WHERE id = ?",
            (reason, reason, _now(), row["id"]),
        )
    return len(rows)


def task_log_path(task_id: int) -> str:
    return str(__import__("app.config", fromlist=["LOG_DIR"]).LOG_DIR / f"task-{task_id}.log")


def overview(conn: sqlite3.Connection) -> Dict[str, Any]:
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    prov_sql, scope_params = _province_scope_sql(settings, "l")
    scope = f"l.deleted_at = '' AND {prov_sql}"
    total = conn.execute(f"SELECT COUNT(*) AS c FROM leads l WHERE {scope}", scope_params).fetchone()["c"]
    real = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.data_mode = 'real'", scope_params
    ).fetchone()["c"]
    demo = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.data_mode = 'demo'", scope_params
    ).fetchone()["c"]
    trash_count = conn.execute("SELECT COUNT(*) AS c FROM leads WHERE deleted_at != ''").fetchone()["c"]
    excluded_region = 0
    if only_ip:
        excluded_region = conn.execute(
            "SELECT COUNT(*) AS c FROM leads WHERE deleted_at = '' AND data_mode = 'real' AND ip_location NOT LIKE ?",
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
        f"SELECT l.ip_location AS region, COUNT(*) AS count FROM leads l WHERE {scope} AND l.ip_location != '' "
        "GROUP BY l.ip_location ORDER BY count DESC, l.ip_location LIMIT 7",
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
            "trash_count": trash_count,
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


def annotation_evaluation(conn: sqlite3.Connection, blind: Optional[Any] = None) -> Dict[str, Any]:
    """人工标注进度与自动分级评估。

    口径：
    - 范围：未删除 + 当前省份范围（only_target_province 生效时仅目标省）+ 仅真实数据（data_mode='real'）；
      演示数据单独隔离，不纳入评估（与随机抽样范围一致）。
    - 标注进度：已标注 = 存在人工标注（含“无法判断”）；未标注 = 无人工标注。覆盖率 = 已标注 / 评估范围总数。
    - 有效标注数 = 已标注 - 无法判断（即“可判断标注数”）。
    - 高意向精确率 = 该自动等级中人工标为“高意向”的条数 / 该等级有效标注数；未标注与“无法判断”均不进分母；
      有效标注数为 0 时返回 None（前端显示“—”）。
    - 误判（误报）：自动 A 且人工明确判为误判（普通咨询/无效线索/同行机构/非目标学生）的条数；
      “无法判断”单列（unknown_total，仅自动 A 类），不计入误判总数。
    - 漏判（漏报）：自动 B/C 但人工明确标为“高意向”的条数，按 B、C 分层给出；“无法判断”不计入漏判。
    - 盲标：不返回总数、自动分级分布、误判与漏判统计，仅返回范围、标签分布与标注进度。
    """
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    prov_sql, scope_params = _province_scope_sql(settings, "l")
    # 演示数据单独隔离：评估只统计真实线索
    scope = f"l.deleted_at = '' AND l.data_mode = 'real' AND {prov_sql}"
    rows = conn.execute(
        "SELECT l.grade AS grade, a.label AS label, COUNT(*) AS c "
        "FROM leads l LEFT JOIN lead_annotations a ON a.lead_id = l.id "
        f"WHERE {scope} GROUP BY l.grade, a.label",
        scope_params,
    ).fetchall()

    def blank() -> Dict[str, Any]:
        return {
            "total": 0,
            "annotated": 0,
            "unannotated": 0,
            "valid_annotated": 0,
            "labels": {key: 0 for key in ANNOTATION_LABELS},
            "high_intent": 0,
            "high_intent_rate": None,
            "coverage": 0.0,
        }

    grades = {g: blank() for g in GRADES}
    for row in rows:
        grade = str(row["grade"] or "")
        label = row["label"]
        count = int(row["c"] or 0)
        if grade not in grades:
            continue
        bucket = grades[grade]
        bucket["total"] += count
        if label:
            bucket["annotated"] += count
            if label in bucket["labels"]:
                bucket["labels"][label] += count
        else:
            bucket["unannotated"] += count

    overall = blank()
    for grade in GRADES:
        bucket = grades[grade]
        for key in ("total", "annotated", "unannotated"):
            overall[key] += bucket[key]
        for key in ANNOTATION_LABELS:
            overall["labels"][key] += bucket["labels"][key]
    for bucket in list(grades.values()) + [overall]:
        annotated = bucket["annotated"]
        unknown = bucket["labels"]["unknown"]
        valid_annotated = max(0, annotated - unknown)
        bucket["high_intent"] = bucket["labels"]["high_intent"]
        bucket["valid_annotated"] = valid_annotated
        # 高意向精确率：分母只含“可判断”的有效标注（已标注 − 无法判断）
        bucket["high_intent_rate"] = round(bucket["high_intent"] / valid_annotated, 4) if valid_annotated else None
        bucket["coverage"] = round(annotated / bucket["total"], 4) if bucket["total"] else 0.0

    # 误判只统计人工明确判为误判的四类；“无法判断”单列，不计入误判总数
    explicit_false_positive_keys = ("normal_consult", "invalid", "peer_org", "non_target")
    false_positive = {
        "A": sum(grades["A"]["labels"][key] for key in explicit_false_positive_keys)
    }
    missed = grades["B"]["labels"]["high_intent"] + grades["C"]["labels"]["high_intent"]
    # 误判明细：自动 A 且人工明确判为误判，按人工标签分布拆分（不含“无法判断”）。
    false_positive_labels = {
        key: grades["A"]["labels"][key] for key in explicit_false_positive_keys
    }
    missed_labels = {
        "B": grades["B"]["labels"]["high_intent"],
        "C": grades["C"]["labels"]["high_intent"],
    }
    is_blind = _truthy(blind)
    result: Dict[str, Any] = {
        "scope": {
            "province": province,
            "only_target_province": only_ip,
            "deleted_excluded": True,
            "data_mode": "real",
            "excluded_demo": True,
            "description": (
                f"{province}省范围未删除真实线索（演示数据单独隔离，不纳入评估）"
                if only_ip else "全部省份未删除真实线索（演示数据单独隔离，不纳入评估）"
            ),
        },
        "total": overall["total"],
        "annotated": overall["annotated"],
        "unannotated": overall["unannotated"],
        "valid_annotated": overall["valid_annotated"],
        "coverage": overall["coverage"],
        "high_intent": overall["high_intent"],
        "high_intent_rate": overall["high_intent_rate"],
        "labels": overall["labels"],
        "grades": grades,
        "overall": overall,
        "misjudged": {
            "false_positive_total": false_positive["A"],
            "false_positive_labels": false_positive_labels,
            "missed_total": missed,
            "missed_labels": missed_labels,
            # 仅自动 A 类中人工“无法判断”的条数（与误判卡片同一口径）；B/C 的无法判断不计入
            "unknown_total": grades["A"]["labels"]["unknown"],
            "definition": {
                "high_intent_rate": "该自动等级中人工标为高意向的条数 ÷ 该等级有效标注数（已标注 − 无法判断；未标注与无法判断不进分母）",
                "coverage": "该自动等级已标注条数 ÷ 该等级总数",
                "false_positive": "自动 A 但人工明确判为误判（普通咨询/无效线索/同行机构/非目标学生）；无法判断单列，不计入误判总数",
                "missed": "自动 B/C 但人工明确标为高意向；无法判断不计入漏判",
            },
        },
        "label_options": [{"key": k, "label": v} for k, v in ANNOTATION_LABELS.items()],
        "blind": is_blind,
    }
    if is_blind:
        # 盲标下不返回自动分级分布与误判统计，避免通过评估页反推自动等级。
        result = {
            "scope": result["scope"],
            "blind": True,
            "label_options": result["label_options"],
            "annotated": overall["annotated"],
            "unannotated": overall["unannotated"],
            "labels": overall["labels"],
        }
    return result


def sample_annotations(
    conn: sqlite3.Connection,
    grade: Optional[str] = None,
    limit: int = 10,
    seed: Optional[Any] = None,
    only_unannotated: Optional[Any] = None,
    blind: Optional[Any] = None,
) -> Dict[str, Any]:
    """分层随机抽样：在指定自动等级内按可复现随机顺序各取 limit 条。

    - grade 仅允许 B/C（A 类走“优先复核”固定入口），默认 B,C。
    - 同一 seed 下结果可复现；每层独立取前 limit 条，不重复、不超出该层数量。
    - only_unannotated 为真时只从未标注线索中抽。
    - 范围：未删除 + 当前省份范围 + 仅真实数据（data_mode='real'）；演示数据单独隔离，不参与抽样。
    - blind 为真时：忽略传入的 grade，始终混合 B/C 两层；items 去掉自动评分/分级/画像字段；
      合并各层样本后统一打乱；layers 恒为单条汇总元信息，不返回等级、总体数量与 ids
      （即使样本为空也同样处理，避免从空样本反推分层信息）。
    """
    settings = db.get_settings(conn)
    is_blind = _truthy(blind)
    if is_blind:
        # 盲标禁止单独抽 B 或 C：无论请求什么层级，都混合 B/C 两层
        grades = ["B", "C"]
    else:
        grades = [g.strip().upper() for g in str(grade or "B,C").split(",") if g.strip()]
        grades = [g for g in dict.fromkeys(grades) if g in ("B", "C")]
        if not grades:
            grades = ["B", "C"]
    try:
        per_layer = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        per_layer = 10
    raw_seed = seed
    if raw_seed in (None, ""):
        raw_seed = _now()
    seed_text = str(raw_seed)
    prov_sql, scope_params = _province_scope_sql(settings, "l")
    # 演示数据单独隔离：抽样只取真实线索，与评估范围一致
    scope = f"l.deleted_at = '' AND l.data_mode = 'real' AND {prov_sql}"
    layers: List[Dict[str, Any]] = []
    sampled_ids: List[int] = []
    for g in grades:
        rows = conn.execute(
            f"SELECT l.id FROM leads l WHERE {scope} AND l.grade = ? ORDER BY l.id ASC",
            scope_params + [g],
        ).fetchall()
        ids = [int(row["id"]) for row in rows]
        if _truthy(only_unannotated) and ids:
            placeholders = ",".join("?" for _ in ids)
            annotated = {
                int(r["lead_id"]) for r in conn.execute(
                    f"SELECT lead_id FROM lead_annotations WHERE lead_id IN ({placeholders})", ids
                ).fetchall()
            }
            ids = [i for i in ids if i not in annotated]
        rng = random.Random(f"{seed_text}:{g}")
        pool = list(ids)
        rng.shuffle(pool)
        picked = pool[:per_layer]
        sampled_ids.extend(picked)
        layers.append({"grade": g, "population": len(ids), "requested": per_layer, "sampled": len(picked), "ids": picked})
    if is_blind:
        # 盲标下不暴露各层等级、总体数量与分层顺序：合并后统一打乱，分层元信息只保留样本总数。
        # 空样本也必须走同一结构，否则 layers 里的 grade/population 会泄露分层信息。
        if sampled_ids:
            random.Random(f"{seed_text}:all").shuffle(sampled_ids)
        layers = [{"grade": "", "population": None, "requested": per_layer, "sampled": len(sampled_ids)}]
    annotations = _annotation_map(conn, sampled_ids)
    items: List[Dict[str, Any]] = []
    if sampled_ids:
        placeholders = ",".join("?" for _ in sampled_ids)
        rows = conn.execute(
            "SELECT l.*, "
            "(SELECT COUNT(*) FROM evidences e WHERE e.lead_id = l.id) AS evidence_count, "
            "(SELECT e.text FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_text, "
            "(SELECT e.video_url FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_video_url "
            f"FROM leads l WHERE l.id IN ({placeholders})",
            sampled_ids,
        ).fetchall()
        by_id = {int(row["id"]): _serialize_lead(row) for row in rows}
        for lead_id in sampled_ids:
            item = by_id.get(lead_id)
            if not item:
                continue
            item["annotation"] = annotations.get(lead_id)
            if is_blind:
                _strip_blind_fields(item)
            items.append(item)
    return {
        "seed": seed_text,
        "limit": per_layer,
        "only_unannotated": _truthy(only_unannotated),
        "layers": layers,
        "items": items,
        "blind": is_blind,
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


# ==================== P1-08 意向评分体系重构（并行对比 / 版本管理 / 一键回退） ====================


def _serialize_scoring_version(row: sqlite3.Row) -> Dict[str, Any]:
    item = dict(row)
    raw_cfg = _parse_json(item.pop("config_json", "{}"), {})
    if item.get("engine") == ENGINE_V4:
        try:
            cfg = validate_v4_config(raw_cfg)
        except ValueError:
            cfg = default_v4_config()
    else:
        cfg = raw_cfg if isinstance(raw_cfg, dict) else {"grade_a": 32, "grade_b": 16}
    return {
        "id": int(item["id"]),
        "version_code": str(item["version_code"]),
        "engine": str(item["engine"]),
        "name": str(item["name"]),
        "config": cfg,
        "note": str(item.get("note") or ""),
        "is_builtin": bool(item.get("is_builtin")),
        "is_active": bool(item.get("is_active")),
        "created_at": str(item.get("created_at") or ""),
    }


def _ensure_builtin_scoring_versions(conn: sqlite3.Connection) -> None:
    has_any = conn.execute("SELECT 1 FROM scoring_rule_versions LIMIT 1").fetchone()
    if has_any:
        return
    now_ts = _now()
    conn.execute(
        "INSERT OR IGNORE INTO scoring_rule_versions "
        "(version_code, engine, name, config_json, note, is_builtin, is_active, created_at) "
        "VALUES (?, ?, ?, ?, ?, 1, 1, ?)",
        (
            LEGACY_V3_VERSION_CODE,
            ENGINE_V3,
            "旧版评分引擎（v3 基线）",
            json.dumps({"grade_a": 32, "grade_b": 16}, ensure_ascii=False),
            "保留既有 A/B/C 评分规则作为基线，支持随时一键回退",
            now_ts,
        ),
    )
    conn.execute(
        "INSERT OR IGNORE INTO scoring_rule_versions "
        "(version_code, engine, name, config_json, note, is_builtin, is_active, created_at) "
        "VALUES (?, ?, ?, ?, ?, 1, 0, ?)",
        (
            DEFAULT_V4_VERSION_CODE,
            ENGINE_V4,
            "新版 100 分制引擎（默认权重）",
            json.dumps(default_v4_config(), ensure_ascii=False),
            "7 维 100 分制（25/20/15/15/10/10/5），S/A/B/C 四级（75/50/25），地域独立筛选不加分",
            now_ts,
        ),
    )


def _get_compare_v4_version(conn: sqlite3.Connection, version_id: Optional[Any] = None) -> Dict[str, Any]:
    """获取用于并行对比的 v4 规则版本（优先显式 version_id → 激活 v4 → 上次对比 v4 → 默认 v4.0）。"""
    _ensure_builtin_scoring_versions(conn)
    if version_id not in (None, ""):
        try:
            vid = int(version_id)
        except (TypeError, ValueError):
            raise ServiceError("规则版本 ID 必须是整数")
        row = conn.execute("SELECT * FROM scoring_rule_versions WHERE id = ?", (vid,)).fetchone()
        if not row:
            raise ServiceError("评分规则版本不存在")
        if str(row["engine"]) != ENGINE_V4:
            raise ServiceError("并行对比的新引擎规则版本必须是 v4 版本")
        return _serialize_scoring_version(row)

    active_v4 = conn.execute(
        "SELECT * FROM scoring_rule_versions WHERE is_active = 1 AND engine = ? ORDER BY id DESC LIMIT 1",
        (ENGINE_V4,),
    ).fetchone()
    if active_v4:
        return _serialize_scoring_version(active_v4)

    saved_compare_id = db.get_meta(conn, "compare_v4_version_id")
    if saved_compare_id:
        row = conn.execute(
            "SELECT * FROM scoring_rule_versions WHERE id = ? AND engine = ?",
            (int(saved_compare_id), ENGINE_V4),
        ).fetchone()
        if row:
            return _serialize_scoring_version(row)

    fallback = conn.execute(
        "SELECT * FROM scoring_rule_versions WHERE version_code = ? LIMIT 1",
        (DEFAULT_V4_VERSION_CODE,),
    ).fetchone()
    if not fallback:
        fallback = conn.execute(
            "SELECT * FROM scoring_rule_versions WHERE engine = ? ORDER BY id DESC LIMIT 1",
            (ENGINE_V4,),
        ).fetchone()
    return _serialize_scoring_version(fallback)


def list_scoring_versions(conn: sqlite3.Connection) -> Dict[str, Any]:
    _ensure_builtin_scoring_versions(conn)
    rows = conn.execute(
        "SELECT * FROM scoring_rule_versions ORDER BY is_active DESC, is_builtin ASC, id DESC"
    ).fetchall()
    versions = [_serialize_scoring_version(r) for r in rows]
    active_version = next((v for v in versions if v["is_active"]), None)
    if active_version is None and versions:
        active_version = versions[0]
    active_v4_version = _get_compare_v4_version(conn)
    return {
        "versions": versions,
        "active_version": active_version,
        "active_v4_version": active_v4_version,
        "default_v4_config": default_v4_config(),
        "dimension_meta": [DIMENSION_META[k] for k in DIMENSION_ORDER],
    }


def create_scoring_version(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
    """创建并保存一个新的 v4 评分规则版本（绝不覆盖历史旧评分和人工标注）。"""
    if not isinstance(payload, dict):
        raise ServiceError("规则版本内容格式错误")
    _ensure_builtin_scoring_versions(conn)

    raw_config = payload.get("config") if isinstance(payload.get("config"), dict) else {
        "weights": payload.get("weights"),
        "thresholds": payload.get("thresholds"),
    }
    try:
        validated = validate_v4_config(raw_config)
    except ValueError as exc:
        raise ServiceError(str(exc))

    custom_count = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM scoring_rule_versions WHERE engine = ? AND is_builtin = 0",
            (ENGINE_V4,),
        ).fetchone()["c"]
    )
    raw_code = _clean_text(payload.get("version_code"), 40)
    if raw_code:
        if not re.fullmatch(r"[A-Za-z0-9._-]{2,40}", raw_code):
            raise ServiceError("版本代号仅支持字母、数字、点、横线和下划线（2–40 位）")
        version_code = raw_code
    else:
        seq = custom_count + 1
        while True:
            candidate = f"v4.{seq}"
            exists = conn.execute(
                "SELECT 1 FROM scoring_rule_versions WHERE version_code = ?", (candidate,)
            ).fetchone()
            if not exists:
                version_code = candidate
                break
            seq += 1

    if conn.execute("SELECT 1 FROM scoring_rule_versions WHERE version_code = ?", (version_code,)).fetchone():
        raise ServiceError(f"版本代号「{version_code}」已存在")

    name = _clean_text(payload.get("name"), 80) or f"自定义规则 {version_code}"
    note = _clean_text(payload.get("note"), 300)
    activate = _truthy(payload.get("activate"))

    if activate:
        conn.execute("UPDATE scoring_rule_versions SET is_active = 0")

    cursor = conn.execute(
        "INSERT INTO scoring_rule_versions "
        "(version_code, engine, name, config_json, note, is_builtin, is_active, created_at) "
        "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
        (
            version_code,
            ENGINE_V4,
            name,
            json.dumps(validated, ensure_ascii=False),
            note,
            1 if activate else 0,
            _now(),
        ),
    )
    new_id = int(cursor.lastrowid)
    db.set_meta(conn, "compare_v4_version_id", new_id)
    row = conn.execute("SELECT * FROM scoring_rule_versions WHERE id = ?", (new_id,)).fetchone()
    return {
        "version": _serialize_scoring_version(row),
        **list_scoring_versions(conn),
    }


def rollback_scoring_version(conn: sqlite3.Connection, target: Any) -> Dict[str, Any]:
    """一键回退/切换到指定规则版本（支持传 ID 或 version_code，绝不覆盖旧评分或人工标注）。"""
    _ensure_builtin_scoring_versions(conn)
    prev_row = conn.execute(
        "SELECT * FROM scoring_rule_versions WHERE is_active = 1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
    previous_version = _serialize_scoring_version(prev_row) if prev_row else None

    row = None
    if isinstance(target, int) or (isinstance(target, str) and target.strip().isdigit()):
        row = conn.execute("SELECT * FROM scoring_rule_versions WHERE id = ?", (int(target),)).fetchone()
    else:
        code = _clean_text(target, 40)
        if code:
            row = conn.execute("SELECT * FROM scoring_rule_versions WHERE version_code = ?", (code,)).fetchone()
    if not row:
        raise ServiceError("目标评分规则版本不存在")

    conn.execute("UPDATE scoring_rule_versions SET is_active = 0")
    conn.execute("UPDATE scoring_rule_versions SET is_active = 1 WHERE id = ?", (int(row["id"]),))
    if str(row["engine"]) == ENGINE_V4:
        db.set_meta(conn, "compare_v4_version_id", int(row["id"]))

    updated = conn.execute("SELECT * FROM scoring_rule_versions WHERE id = ?", (int(row["id"]),)).fetchone()
    return {
        "version": _serialize_scoring_version(updated),
        "previous_version": previous_version,
        **list_scoring_versions(conn),
    }


def _score_lead_v4_preview(
    conn: sqlite3.Connection,
    lead_row: sqlite3.Row,
    evidences: List[Dict[str, Any]],
    settings: Dict[str, Any],
    v4_version: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    ver = v4_version or _get_compare_v4_version(conn)
    manual_creator = lead_row["manual_creator"] if "manual_creator" in lead_row.keys() else None
    if manual_creator is not None:
        effective_creator = bool(manual_creator)
    else:
        effective_creator = bool(lead_row["is_creator"]) if "is_creator" in lead_row.keys() else False
    result = score_lead_v4(
        evidences,
        settings,
        v4_config=ver["config"],
        is_creator=effective_creator,
        version_code=ver["version_code"],
    )
    result["rule_version_id"] = ver["id"]
    result["rule_version_name"] = ver["name"]
    result["grade_change"] = classify_grade_change(str(lead_row["grade"] or "C"), result["grade"])
    result["score_delta"] = int(result["score"]) - int(lead_row["score"] or 0)
    return result


def evaluate_scoring_text(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
    """无写入文本试算沙盒：对单条或多条评论并行输出旧版 v3 与新版 v4 100分制结果。"""
    if not isinstance(payload, dict):
        raise ServiceError("试算请求格式错误")
    settings = db.get_settings(conn)
    comments_raw = payload.get("comments")
    texts: List[str] = []
    if isinstance(comments_raw, list):
        texts = [_clean_text(item, 2000) for item in comments_raw if _clean_text(item, 2000)]
    text_single = _clean_text(payload.get("text"), 2000)
    if text_single and not texts:
        texts = [text_single]
    if not texts:
        raise ServiceError("请输入至少一条待试算的评论内容")

    nickname = _clean_text(payload.get("nickname"), 80) or "试算用户"
    author_region = _clean_text(payload.get("author_region"), 40)
    video_title = _clean_text(payload.get("video_title"), 200)
    comment_published_at = _clean_text(payload.get("comment_published_at"), 40)
    is_creator_raw = payload.get("is_creator")
    is_creator = None if is_creator_raw is None else _truthy(is_creator_raw)

    evidences = [
        {
            "text": t,
            "nickname": nickname,
            "author_region": author_region,
            "video_title": video_title,
            "comment_published_at": comment_published_at,
        }
        for t in texts
    ]

    v4_version = _get_compare_v4_version(conn, payload.get("version_id"))
    if payload.get("v4_config") is not None:
        try:
            v4_cfg = validate_v4_config(payload.get("v4_config"))
        except ValueError as exc:
            raise ServiceError(str(exc))
        version_code = (
            v4_version["version_code"]
            if v4_cfg == v4_version["config"]
            else f"{v4_version['version_code']}-preview"
        )
    else:
        v4_cfg = v4_version["config"]
        version_code = v4_version["version_code"]

    legacy_res = score_lead(evidences, settings, is_creator=is_creator)
    v4_res = score_lead_v4(
        evidences,
        settings,
        v4_config=v4_cfg,
        is_creator=is_creator,
        version_code=version_code,
    )
    return {
        "rule_version": v4_version,
        "legacy": {
            "engine": ENGINE_V3,
            "score": int(legacy_res["score"]),
            "grade": str(legacy_res["grade"]),
            "signals": legacy_res["signals"],
            "persona": legacy_res["persona"],
            "need_type": legacy_res["need_type"],
            "year_tag": legacy_res["year_tag"],
            "is_noise": bool(legacy_res["is_noise"]),
            "ip_location": legacy_res["ip_location"],
            "mentioned_region": legacy_res["mentioned_region"],
            "college_region": legacy_res["college_region"],
        },
        "v4": v4_res,
        "grade_change": classify_grade_change(str(legacy_res["grade"]), str(v4_res["grade"])),
        "score_delta": int(v4_res["score"]) - int(legacy_res["score"]),
    }


def compare_scoring(
    conn: sqlite3.Connection,
    version_id: Optional[Any] = None,
    data_mode: Optional[str] = None,
    change_type: Optional[str] = None,
    legacy_grade: Optional[str] = None,
    new_grade: Optional[str] = None,
    query: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    blind: Optional[Any] = None,
) -> Dict[str, Any]:
    """只读并行对比：保留旧评分，不写回 leads 表，输出新旧评分明细、等级变化统计与转移矩阵。"""
    settings = db.get_settings(conn)
    version_meta = list_scoring_versions(conn)
    v4_version = _get_compare_v4_version(conn, version_id)
    is_blind = _truthy(blind)
    if is_blind:
        return {
            "blind": True,
            "rule_version": v4_version,
            "active_version": version_meta["active_version"],
            "message": "盲标模式下已隐藏新旧自动评分对比，避免自动分级锚定人工标注。",
            "items": [],
            "total": 0,
            "page": 1,
            "pages": 1,
            "page_size": max(1, min(100, int(page_size or 20))),
        }

    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    mode_norm = str(data_mode or "").strip().lower()
    if mode_norm not in ("real", "demo"):
        mode_norm = ""

    clauses: List[str] = ["l.deleted_at = ''"]
    params: List[Any] = []
    if mode_norm:
        clauses.append("l.data_mode = ?")
        params.append(mode_norm)
    if only_ip:
        prov_sql, prov_params = _province_scope_sql(settings, "l")
        if mode_norm == "demo":
            # 显式查看演示数据时不受仅真实省份过滤阻挡
            pass
        elif mode_norm == "real":
            clauses.append(prov_sql)
            params.extend(prov_params)
        else:
            clauses.append(f"(l.data_mode = 'demo' OR {prov_sql})")
            params.extend(prov_params)

    rows = conn.execute(
        f"SELECT l.* FROM leads l WHERE {' AND '.join(clauses)} ORDER BY l.score DESC, l.id DESC",
        params,
    ).fetchall()

    lead_ids = [int(r["id"]) for r in rows]
    ev_map: Dict[int, List[Dict[str, Any]]] = {lid: [] for lid in lead_ids}
    if lead_ids:
        placeholders = ",".join("?" for _ in lead_ids)
        ev_rows = conn.execute(
            "SELECT lead_id, text, author_region, video_title, keyword, comment_published_at, captured_at "
            f"FROM evidences WHERE lead_id IN ({placeholders}) ORDER BY captured_at DESC, id DESC",
            lead_ids,
        ).fetchall()
        for ev in ev_rows:
            ev_map[int(ev["lead_id"])].append(dict(ev))
    ann_map = _annotation_map(conn, lead_ids)

    legacy_grades = {"A": 0, "B": 0, "C": 0}
    new_grades = {g: 0 for g in V4_GRADES}
    transition_matrix = {og: {ng: 0 for ng in V4_GRADES} for og in ("A", "B", "C")}
    upgraded = 0
    downgraded = 0
    unchanged = 0
    capped_count = 0
    penalized_count = 0
    video_year_ignored_count = 0
    legacy_score_sum = 0
    new_score_sum = 0

    # 若范围内存在人工标注，附带只读口径对照（不修改任何标注）
    ann_v3_a_valid = 0
    ann_v3_a_high = 0
    ann_v4_sa_valid = 0
    ann_v4_sa_high = 0

    all_compared: List[Dict[str, Any]] = []
    for row in rows:
        lid = int(row["id"])
        ev_list = ev_map.get(lid, [])
        for ev in ev_list:
            ev.setdefault("nickname", row["nickname"])
        old_score = int(row["score"] or 0)
        old_grade = str(row["grade"] or "C").upper()
        if old_grade not in legacy_grades:
            old_grade = "C"
        old_signals = _parse_json(row["signals_json"], [])

        manual_creator = row["manual_creator"]
        effective_creator = bool(manual_creator) if manual_creator is not None else bool(row["is_creator"])
        v4_res = score_lead_v4(
            ev_list,
            settings,
            v4_config=v4_version["config"],
            is_creator=effective_creator,
            version_code=v4_version["version_code"],
        )
        new_score = int(v4_res["score"])
        new_g = str(v4_res["grade"])
        change = classify_grade_change(old_grade, new_g)

        legacy_grades[old_grade] += 1
        new_grades[new_g] += 1
        transition_matrix[old_grade][new_g] += 1
        legacy_score_sum += old_score
        new_score_sum += new_score
        if change == "upgraded":
            upgraded += 1
        elif change == "downgraded":
            downgraded += 1
        else:
            unchanged += 1
        if v4_res["caps"]:
            capped_count += 1
        if v4_res["penalties"]:
            penalized_count += 1
        if any("视频标题" in s for s in v4_res["ignored_signals"]):
            video_year_ignored_count += 1

        ann = ann_map.get(lid)
        if ann and ann.get("label") and ann.get("label") != "unknown":
            is_hi = ann["label"] == "high_intent"
            if old_grade == "A":
                ann_v3_a_valid += 1
                if is_hi:
                    ann_v3_a_high += 1
            if new_g in ("S", "A"):
                ann_v4_sa_valid += 1
                if is_hi:
                    ann_v4_sa_high += 1

        latest_text = str(row["summary_text"] or (ev_list[0]["text"] if ev_list else ""))
        all_compared.append({
            "id": lid,
            "nickname": str(row["nickname"] or ""),
            "data_mode": str(row["data_mode"] or "real"),
            "ip_location": str(row["ip_location"] or row["region"] or ""),
            "mentioned_region": str(row["mentioned_region"] or ""),
            "college_region": str(row["college_region"] or ""),
            "latest_text": latest_text,
            "evidence_count": len(ev_list),
            "annotation": ann,
            "grade_change": change,
            "score_delta": new_score - old_score,
            "legacy": {
                "score": old_score,
                "grade": old_grade,
                "signals": old_signals,
                "persona": str(row["persona"] or ""),
                "need_type": str(row["need_type"] or ""),
                "year_tag": str(row["year_tag"] or ""),
            },
            "v4": {
                "score": new_score,
                "raw_positive": v4_res["raw_positive"],
                "total_penalty": v4_res["total_penalty"],
                "grade": new_g,
                "dimensions": v4_res["dimensions"],
                "penalties": v4_res["penalties"],
                "caps": v4_res["caps"],
                "matched_intents": v4_res["matched_intents"],
                "ignored_signals": v4_res["ignored_signals"],
                "explanation": v4_res["explanation"],
                "year_tag": v4_res["year_tag"],
                "persona": v4_res["persona"],
                "valid_inquiry_count": v4_res["valid_inquiry_count"],
            },
        })

    # 按展示筛选条件过滤明细列表（顶部汇总反映整个范围）
    filtered = all_compared
    ct = str(change_type or "").strip().lower()
    if ct in ("upgraded", "downgraded", "unchanged"):
        filtered = [i for i in filtered if i["grade_change"] == ct]
    lg = str(legacy_grade or "").strip().upper()
    if lg in ("A", "B", "C"):
        filtered = [i for i in filtered if i["legacy"]["grade"] == lg]
    ng = str(new_grade or "").strip().upper()
    if ng in V4_GRADES:
        filtered = [i for i in filtered if i["v4"]["grade"] == ng]
    q_text = _clean_text(query, 100).lower()
    if q_text:
        filtered = [
            i for i in filtered
            if q_text in i["nickname"].lower()
            or q_text in i["latest_text"].lower()
            or q_text in i["v4"]["explanation"].lower()
        ]

    # 按新评分倒序、分差绝对值倒序排列
    filtered.sort(key=lambda i: (-i["v4"]["score"], -abs(i["score_delta"]), -i["id"]))
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or 20)))
    filtered_total = len(filtered)
    pages = max(1, (filtered_total + page_size - 1) // page_size)
    if page > pages:
        page = pages
    start = (page - 1) * page_size
    page_items = filtered[start : start + page_size]

    total_scope = len(all_compared)
    mode_label = "演示数据" if mode_norm == "demo" else ("真实数据" if mode_norm == "real" else "全部未删数据")
    scope_desc = (
        f"{mode_label}（{'仅' + province + '真实IP' if only_ip and mode_norm != 'demo' else '不限省份'}，只读并行对比，不覆盖旧评分）"
    )

    return {
        "blind": False,
        "rule_version": v4_version,
        "active_version": version_meta["active_version"],
        "scope": {
            "province": province,
            "only_target_province": only_ip,
            "data_mode": mode_norm or "all",
            "description": scope_desc,
        },
        "summary": {
            "total": total_scope,
            "upgraded": upgraded,
            "downgraded": downgraded,
            "unchanged": unchanged,
            "legacy_grades": legacy_grades,
            "new_grades": new_grades,
            "transition_matrix": transition_matrix,
            "avg_legacy_score": round(legacy_score_sum / total_scope, 1) if total_scope else 0.0,
            "avg_new_score": round(new_score_sum / total_scope, 1) if total_scope else 0.0,
            "capped_count": capped_count,
            "penalized_count": penalized_count,
            "video_year_ignored_count": video_year_ignored_count,
            "annotation_alignment": {
                "v3_a_valid": ann_v3_a_valid,
                "v3_a_high_intent": ann_v3_a_high,
                "v3_a_precision": round(ann_v3_a_high / ann_v3_a_valid, 4) if ann_v3_a_valid else None,
                "v4_sa_valid": ann_v4_sa_valid,
                "v4_sa_high_intent": ann_v4_sa_high,
                "v4_sa_precision": round(ann_v4_sa_high / ann_v4_sa_valid, 4) if ann_v4_sa_valid else None,
            },
        },
        "items": page_items,
        "total": filtered_total,
        "page": page,
        "pages": pages,
        "page_size": page_size,
    }
