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
from urllib.parse import urlparse

from . import db
from .config import APP_NAME
from .scoring import (
    CITY_TO_PROVINCE,
    CURRENT_SCORING_VERSION,
    HUNAN_COLLEGES_RE,
    NEED_ADVICE,
    NEED_PATTERNS,
    PERSONAS,
    PROVINCES,
    SCHOOL_FIT_LABELS,
    SCHOOL_FIT_ORDER,
    VALID_SCHOOL_FITS,
    contacts_count,
    generate_scripts,
    looks_like_creator,
    merge_contacts,
    normalize_ip_location,
    parse_school_profile,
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
    SCHOOL_V4_VERSION_CODE,
    V4_GRADES,
    classify_grade_change,
    default_v4_config,
    school_v4_config,
    score_lead_v4,
    validate_v4_config,
)
from .xlsx import HyperlinkCell, TextCell, XlsxBuilder


VALID_STATUSES = ["new", "contacted", "following", "converted", "invalid"]
VALID_MODES = ["real", "demo"]
VALID_TASK_MODES = ["real", "demo"]
VALID_PLATFORMS = ("douyin", "xiaohongshu")
PLATFORM_LABELS = {"douyin": "抖音", "xiaohongshu": "小红书"}
VALID_XHS_EDITIONS = ("cn", "global")
VALID_DM_STATUSES = ("unknown", "open", "restricted")
DM_STATUS_LABELS = {"unknown": "未检测", "open": "可私信", "restricted": "关私信/受限"}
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
    "school_fit", "school_fit_label", "school_fit_reasons", "matched_majors", "rejects_private",
)

# P1-09A 公开抖音号与内部 ID 独立管理
DOUYIN_ID_MISSING_TEXT = "未获取"
VALID_DOUYIN_ID_STATUSES = ("missing", "pending", "resolved", "manual", "failed")
DOUYIN_ID_STATUS_LABELS = {
    "missing": "未获取",
    "pending": "补全中",
    "resolved": "已获取",
    "manual": "人工录入",
    "failed": "补全失败",
}
DOUYIN_ID_SOURCE_LABELS = {
    "": "未获取",
    "comment_api": "评论接口",
    "profile_api": "主页接口",
    "profile_page": "主页页面",
    "manual": "人工录入",
    "import": "数据导入",
}
# P1-09B 公开抖音号补全结果细分状态（成功、未公开、私密、注销、登录失效、验证码、身份冲突、解析失败等）
DOUYIN_LOOKUP_RESULT_LABELS = {
    "ok": "成功",
    "not_public": "未公开",
    "private": "私密账号",
    "deleted": "已注销",
    "banned": "已封禁",
    "unavailable": "不可用",
    "login_expired": "登录失效",
    "captcha": "验证码",
    "identity_conflict": "身份冲突",
    "parse_failed": "解析失败",
    "interrupted": "补全中断",
    "failed": "补全失败",
}
DOUYIN_LOOKUP_RESULT_ORDER = (
    "ok", "not_public", "private", "deleted", "banned", "unavailable",
    "login_expired", "captcha", "identity_conflict", "parse_failed", "interrupted", "failed",
)
DOUYIN_LOOKUP_AUTO_SKIP_CODES = ("private", "deleted")
DOUYIN_LOOKUP_FAILURE_CODES = tuple(
    code for code in DOUYIN_LOOKUP_RESULT_ORDER if code != "ok"
)
DOUYIN_LOOKUP_RETRY_CODES = (
    "not_public", "login_expired", "captcha", "identity_conflict",
    "parse_failed", "interrupted", "failed", "banned", "unavailable",
)
_DOUYIN_ID_PLACEHOLDERS = {"", "0", "null", "none", "undefined", "未获取", "未知", "-", "n/a", "na"}
_DOUYIN_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{2,40}$")
_SHORT_ID_PATTERN = re.compile(r"^[0-9]{5,25}$")
_DOUYIN_PROFILE_URL_PATTERN = re.compile(r"^https://(?:www\.)?douyin\.com/user/([^/?#\s]+)/?$", re.IGNORECASE)


def _escape_like(value: str) -> str:
    """转义 SQLite LIKE 通配符，配合 ESCAPE '\\' 防止 _ / % / \\ 误匹配。"""
    return str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def extract_profile_url_segment(profile_url: str) -> str:
    norm = normalize_profile_url(profile_url)
    if not norm:
        return ""
    parsed = urlparse(norm)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in ("douyin.com", "www.douyin.com"):
        return ""
    match = re.fullmatch(r"/user/([^/?#\s]+)/?", parsed.path or "")
    return match.group(1) if match else ""


def _clean_single_douyin_candidate(
    value: Any,
    *,
    sec_uid: str = "",
    uid: str = "",
    is_short_id: bool = False,
    allow_manual: bool = False,
) -> str:
    text = str(value or "").strip()
    if allow_manual and text.startswith("@"):
        text = text[1:].strip()
    if not text or text.lower() in _DOUYIN_ID_PLACEHOLDERS or text in _DOUYIN_ID_PLACEHOLDERS:
        return ""
    if text.upper().startswith("MS4WLJAB"):
        return ""
    if sec_uid and text == sec_uid:
        return ""
    if uid and text == uid:
        return ""
    if is_short_id:
        if not _SHORT_ID_PATTERN.fullmatch(text) or set(text) == {"0"}:
            return ""
        return text
    if not _DOUYIN_ID_PATTERN.fullmatch(text):
        return ""
    if text.isdigit() and set(text) == {"0"}:
        return ""
    return text


def normalize_douyin_id(
    raw: Any = "",
    *,
    unique_id: Any = "",
    short_id: Any = "",
    sec_uid: Any = "",
    uid: Any = "",
    allow_manual: bool = False,
) -> str:
    """严格规范化可搜索的公开抖音号：禁止猜测，禁止用 sec_uid/uid/占位值冒充。"""
    sec_clean = str(sec_uid or "").strip()
    uid_clean = str(uid or "").strip()
    for candidate, is_short in ((unique_id, False), (raw, False), (short_id, True)):
        cleaned = _clean_single_douyin_candidate(
            candidate, sec_uid=sec_clean, uid=uid_clean,
            is_short_id=is_short, allow_manual=allow_manual,
        )
        if cleaned:
            return cleaned
    return ""


def normalize_profile_url(url: str) -> str:
    """修复历史 DOM 采集产生的协议相对链接或双域名拼接问题，不伪造空链接。"""
    text = str(url or "").strip()
    if not text:
        return ""
    double_prefix = re.match(r"^https?://(?:www\.)?douyin\.com//((?:www\.)?douyin\.com/.+)$", text, re.IGNORECASE)
    if double_prefix:
        return "https://" + double_prefix.group(1)
    if text.startswith("//"):
        return "https:" + text
    if text.startswith("/user/"):
        return "https://www.douyin.com" + text
    return text


def is_valid_douyin_profile_url(url: str) -> bool:
    return bool(extract_profile_url_segment(url))


def extract_sec_uid_from_url(profile_url: str) -> str:
    text = str(profile_url or "").strip()
    if "/user/" not in text:
        return ""
    seg = text.split("/user/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
    return seg if seg.startswith("MS4wLjAB") else ""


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
    platform = _clean_text(record.get("platform") or "douyin", 20).lower()
    if platform not in VALID_PLATFORMS:
        platform = "douyin"
    nickname = _clean_text(record.get("nickname") or record.get("author_name") or record.get("author"), 80)
    if not nickname:
        nickname = "小红书用户" if platform == "xiaohongshu" else "抖音用户"
    data_mode = _clean_text(record.get("data_mode") or "real", 10)
    if data_mode not in VALID_MODES:
        data_mode = "real"
    # 优先使用稳定平台用户 ID：sec_uid > uid > platform_user_id > author_id > 主页链接中的 /user/<id> 或 /user/profile/<id>
    sec_uid_val = _clean_text(record.get("sec_uid"), 160)
    uid_val = _clean_text(record.get("uid"), 160)
    puid_val = _clean_text(record.get("platform_user_id"), 160)
    aid_val = _clean_text(record.get("author_id"), 160)
    author_id = sec_uid_val or uid_val or puid_val or aid_val
    profile_url = normalize_profile_url(_clean_text(record.get("profile_url") or record.get("author_url"), 500))
    url_uid = ""
    if "/user/profile/" in profile_url:
        url_uid = profile_url.split("/user/profile/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
    elif "/user/" in profile_url:
        url_uid = profile_url.split("/user/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
    if not author_id and url_uid:
        author_id = url_uid
    alt_user_ids = list(dict.fromkeys(
        val for val in (sec_uid_val, uid_val, puid_val, aid_val, url_uid) if val
    ))
    if platform == "xiaohongshu":
        sec_uid_clean = ""
        douyin_uid_clean = ""
        douyin_id_clean = ""
        douyin_id_source = ""
    else:
        # 独立存储 sec_uid / uid / 公开抖音号；严禁将 douyin_id/unique_id/short_id 写入 unique_key 或 alt_user_ids
        sec_uid_clean = sec_uid_val or (url_uid if url_uid.startswith("MS4wLjAB") else "")
        douyin_uid_clean = _clean_text(record.get("douyin_uid") or uid_val, 160)
        if douyin_uid_clean.upper().startswith("MS4WLJAB"):
            douyin_uid_clean = ""
        douyin_id_clean = normalize_douyin_id(
            raw=record.get("douyin_id"),
            unique_id=record.get("unique_id"),
            short_id=record.get("short_id"),
            sec_uid=sec_uid_clean or sec_uid_val,
            uid=douyin_uid_clean or uid_val,
        )
        raw_source = _clean_text(record.get("douyin_id_source"), 32)
        if douyin_id_clean:
            if raw_source in DOUYIN_ID_SOURCE_LABELS and raw_source:
                douyin_id_source = raw_source
            elif _clean_text(record.get("source"), 40) == "douyin_collector":
                douyin_id_source = "comment_api"
            else:
                douyin_id_source = "import"
        else:
            douyin_id_source = ""
    raw_region = _clean_text(record.get("ip_location") or record.get("author_region") or record.get("ip_label") or record.get("region"), 40)
    ip_location = normalize_ip_location(raw_region)
    video_id = _clean_text(record.get("video_id") or record.get("aweme_id") or record.get("note_id"), 80)
    video_url = _clean_text(record.get("video_url") or record.get("note_url"), 500)
    if not video_url and video_id and data_mode != "demo":
        if platform == "xiaohongshu":
            video_url = f"https://www.xiaohongshu.com/explore/{video_id}"
        else:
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
        if key in ("source", "task_id", "reply_to", "video_id", "keyword", "is_creator", "source_url", "note_region_hint")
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
        "douyin_id": douyin_id_clean,
        "douyin_uid": douyin_uid_clean,
        "sec_uid": sec_uid_clean,
        "douyin_id_source": douyin_id_source,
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


def _rescore_lead(
    conn: sqlite3.Connection,
    lead_id: int,
    settings: Dict[str, Any],
    scoring_version: Optional[Dict[str, Any]] = None,
) -> None:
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
    if manual_creator is None:
        effective_creator = bool(effective_creator or result.get("is_creator"))

    # 若线索池已应用 v4 评分版本（如 v4.0-school 株洲科技职业学院招生版），用 v4 计算主分数、S/A/B/C 等级与信号依据，
    # 同时完整保留画像、需求、联系方式、人机/机构标记与本校匹配详情。
    active_lead_ver = scoring_version if scoring_version is not None else get_lead_scoring_version(conn)
    final_score = result["score"]
    final_grade = result["grade"]
    final_signals = result["signals"]
    if active_lead_ver and active_lead_ver.get("engine") == ENGINE_V4:
        v4_res = score_lead_v4(
            evidences,
            settings,
            v4_config=active_lead_ver.get("config"),
            is_creator=effective_creator,
            version_code=str(active_lead_ver.get("version_code") or DEFAULT_V4_VERSION_CODE),
        )
        final_score = int(v4_res["score"])
        final_grade = str(v4_res["grade"])
        final_signals = list(v4_res.get("signals") or [])

    manual_contact = _parse_json(lead["manual_contact_json"], {"phones": [], "wechat": [], "qq": []})
    merged_contacts = merge_contacts([result["contacts"], manual_contact])
    has_contact = 1 if contacts_count(merged_contacts) else 0
    tags = list(result.get("tags") or [])
    if has_contact and "留联系方式" not in tags:
        tags.append("留联系方式")
    ip_location = result.get("ip_location") or normalize_ip_location(lead["ip_location"] or "")
    mentioned_region = result.get("mentioned_region") or ""
    if not mentioned_region and str(lead["platform"] or "") == "xiaohongshu":
        for ev in evidences:
            hint = _clean_text(_parse_json(ev.get("raw_json"), {}).get("note_region_hint"), 20)
            if hint:
                mentioned_region = hint
                break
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
        "is_creator = ?, is_noise = ?, school_fit = ?, school_fit_reasons_json = ?, "
        "matched_majors_json = ?, rejects_private = ?, summary_text = ?, summary_video_url = ?, "
        "last_collected_at = ?, last_active_at = ?, last_seen = ?, updated_at = ? WHERE id = ?",
        (
            final_score,
            final_grade,
            _dumps(merged_contacts),
            has_contact,
            _dumps(final_signals),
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
            result.get("school_fit") or "general",
            _dumps(result.get("school_fit_reasons") or []),
            _dumps(result.get("matched_majors") or []),
            1 if result.get("rejects_private") else 0,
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


def resolve_task_region_scope(
    settings: Dict[str, Any],
    *,
    requested_only_target_province: Any = None,
    requested_province: Optional[str] = None,
) -> Tuple[str, bool, bool]:
    """解析任务实际生效的属地范围：(target_province, only_target_province, locked_by_global)。

    口径（不做跨省优先）：
    - 当系统设置开启全局「仅保留目标省」(only_target_province=True) 时，属于强制限制，
      任务级不能关闭，标题筛选、评论入库与统计统一强制按目标省过滤；
    - 当系统设置关闭全局限制时，允许任务级自行决定 only_target_province，且标题筛选、入库与统计统一遵循该快照。
    """
    province = _clean_text(requested_province, 20) or str(settings.get("province") or "湖南").strip() or "湖南"
    global_only = bool(settings.get("only_target_province", True))
    if global_only:
        return province, True, True
    if requested_only_target_province is None:
        return province, False, False
    return province, bool(requested_only_target_province), False


def ingest_records(
    conn: sqlite3.Connection,
    records: List[Dict[str, Any]],
    task_id: Optional[int] = None,
    commit_each: bool = False,
    comment_max_age_days: int = 0,
    only_target_province: Optional[bool] = None,
    target_province: Optional[str] = None,
) -> Dict[str, int]:
    settings = db.get_settings(conn)
    task_only_prov: Any = only_target_province
    task_prov: Optional[str] = target_province
    if task_id and (task_only_prov is None or not task_prov):
        trow = conn.execute("SELECT config_json FROM tasks WHERE id = ?", (int(task_id),)).fetchone()
        if trow:
            tcfg = _parse_json(trow["config_json"], {})
            if isinstance(tcfg, dict):
                if task_only_prov is None and "only_target_province" in tcfg:
                    task_only_prov = bool(tcfg["only_target_province"])
                if not task_prov and tcfg.get("target_province"):
                    task_prov = str(tcfg.get("target_province"))
    eff_province, eff_only_prov, _ = resolve_task_region_scope(
        settings,
        requested_only_target_province=task_only_prov,
        requested_province=task_prov,
    )
    max_age_days = max(0, int(comment_max_age_days or 0))
    age_cutoff = (
        datetime.now(timezone.utc) - timedelta(days=max_age_days)
        if max_age_days > 0 else None
    )
    stats = {
        "received": len(records), "new_leads": 0, "updated_leads": 0,
        "new_evidence": 0, "skipped": 0, "filtered_region": 0,
        "filtered_old": 0,
    }
    for raw_record in records:
        item = _normalize_record(raw_record)
        if not item:
            stats["skipped"] += 1
            continue
        if (
            eff_only_prov
            and item["data_mode"] == "real"
            and not region_matches_province(item["author_region"], eff_province)
        ):
            target_prov = eff_province
            xhs_fallback_ok = False
            if (
                item["platform"] == "xiaohongshu"
                and not item["author_region"]
                and settings.get("xhs_allow_text_region_fallback", True)
            ):
                hint_prov = _clean_text(raw_record.get("note_region_hint"), 20)
                if hint_prov.startswith(target_prov) or target_prov in (item.get("text") or "") or target_prov in (item.get("video_title") or ""):
                    xhs_fallback_ok = True
            if not xhs_fallback_ok:
                stats["filtered_region"] += 1
                continue
        if age_cutoff is not None and item["data_mode"] == "real":
            pub_dt = _parse_iso_dt(item.get("comment_published_at"))
            if pub_dt is not None and pub_dt < age_cutoff:
                stats["filtered_old"] += 1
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
            # 重复采集旧评论：仅更新最近采集时间（及缺失的身份字段），严禁刷新真实活跃时间或改动评分/跟进/标注
            now_id_ts = _now()
            conn.execute(
                "UPDATE leads SET "
                "last_collected_at = MAX(CASE WHEN last_collected_at = '' THEN ? ELSE last_collected_at END, ?), "
                "last_seen = MAX(CASE WHEN last_seen = '' THEN ? ELSE last_seen END, ?), "
                "sec_uid = CASE WHEN sec_uid = '' THEN ? ELSE sec_uid END, "
                "douyin_uid = CASE WHEN douyin_uid = '' THEN ? ELSE douyin_uid END, "
                "douyin_id = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN ? ELSE douyin_id END, "
                "douyin_id_source = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN ? ELSE douyin_id_source END, "
                "douyin_id_status = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN 'resolved' ELSE douyin_id_status END, "
                "douyin_id_error = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN '' ELSE douyin_id_error END, "
                "douyin_id_lookup_result = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN 'ok' ELSE douyin_id_lookup_result END, "
                "douyin_id_updated_at = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN ? ELSE douyin_id_updated_at END, "
                "douyin_id_version = CASE WHEN douyin_id = '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' AND ? != '' THEN douyin_id_version + 1 ELSE douyin_id_version END "
                "WHERE id = ?",
                (
                    item["captured_at"], item["captured_at"],
                    item["captured_at"], item["captured_at"],
                    item["sec_uid"], item["douyin_uid"],
                    item["douyin_id"], item["douyin_id"],
                    item["douyin_id"], item["douyin_id_source"],
                    item["douyin_id"],
                    item["douyin_id"],
                    item["douyin_id"],
                    item["douyin_id"], now_id_ts,
                    item["douyin_id"],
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
            now_ts = _now()
            cursor = conn.execute(
                "INSERT INTO leads(platform, data_mode, unique_key, platform_user_id, "
                "douyin_id, douyin_uid, sec_uid, douyin_id_source, douyin_id_status, douyin_id_updated_at, "
                "nickname, avatar_url, profile_url, region, ip_location, source_keyword, is_creator, "
                "first_task_id, first_seen, last_seen, last_collected_at, last_active_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item["platform"], item["data_mode"], item["unique_key"], item["platform_user_id"],
                    item["douyin_id"], item["douyin_uid"], item["sec_uid"],
                    item["douyin_id_source"],
                    "resolved" if item["douyin_id"] else "missing",
                    now_ts if item["douyin_id"] else "",
                    item["nickname"], item["avatar_url"], item["profile_url"], item["author_region"],
                    item["author_region"], item["source_keyword"], 1 if item["is_creator"] else 0,
                    task_id, item["captured_at"], item["captured_at"], item["captured_at"],
                    item["comment_published_at"], now_ts, now_ts,
                ),
            )
            lead_id = int(cursor.lastrowid)
            stats["new_leads"] += 1
        else:
            lead_id = int(lead["id"])
            now_ts = _now()
            conn.execute(
                "UPDATE leads SET "
                "nickname = CASE WHEN nickname = '抖音用户' AND ? != '' THEN ? ELSE nickname END, "
                "avatar_url = CASE WHEN avatar_url = '' THEN ? ELSE avatar_url END, "
                "profile_url = CASE WHEN profile_url = '' THEN ? ELSE profile_url END, "
                "platform_user_id = CASE WHEN platform_user_id = '' THEN ? ELSE platform_user_id END, "
                "sec_uid = CASE WHEN sec_uid = '' THEN ? ELSE sec_uid END, "
                "douyin_uid = CASE WHEN douyin_uid = '' THEN ? ELSE douyin_uid END, "
                "douyin_id = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN ? ELSE douyin_id END, "
                "douyin_id_source = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN ? ELSE douyin_id_source END, "
                "douyin_id_status = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN 'resolved' ELSE douyin_id_status END, "
                "douyin_id_error = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN '' ELSE douyin_id_error END, "
                "douyin_id_lookup_result = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN 'ok' ELSE douyin_id_lookup_result END, "
                "douyin_id_updated_at = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN ? ELSE douyin_id_updated_at END, "
                "douyin_id_version = CASE WHEN ? != '' AND douyin_id_source != 'manual' AND douyin_id_status != 'manual' THEN douyin_id_version + 1 ELSE douyin_id_version END, "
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
                    item["platform_user_id"], item["sec_uid"], item["douyin_uid"],
                    item["douyin_id"], item["douyin_id"],
                    item["douyin_id"], item["douyin_id_source"],
                    item["douyin_id"],
                    item["douyin_id"],
                    item["douyin_id"],
                    item["douyin_id"], now_ts,
                    item["douyin_id"],
                    item["author_region"], item["author_region"],
                    item["author_region"], item["author_region"], item["source_keyword"],
                    1 if item["is_creator"] else 0,
                    item["captured_at"],
                    item["captured_at"], item["captured_at"],
                    item["comment_published_at"], item["comment_published_at"], item["comment_published_at"],
                    item["captured_at"], item["captured_at"],
                    now_ts, lead_id,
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
    """统一的目标省份过滤条件：抖音与大陆小红书严格按真实 IP 属地；海外小红书缺 IP 时可按文本地域兜底。"""
    province = str(settings.get("province") or "湖南")
    only_ip = bool(settings.get("only_target_province", True))
    if only_ip:
        if bool(settings.get("xhs_allow_text_region_fallback", True)):
            return (
                f"({alias}.data_mode = 'demo' OR {alias}.ip_location LIKE ? "
                f"OR ({alias}.platform = 'xiaohongshu' AND {alias}.ip_location = '' AND {alias}.mentioned_region LIKE ?))"
            ), [f"{province}%", f"{province}%"]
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
    platform: Optional[str] = None,
    min_score: Optional[int] = None,
    max_score: Optional[int] = None,
    persona: Optional[str] = None,
    need_type: Optional[str] = None,
    year_tag: Optional[str] = None,
    ip_province: Optional[str] = None,
    xhs_text_fallback: bool = True,
    hide_noise: Optional[Any] = None,
    hide_creator: Optional[Any] = None,
    due_follow: Optional[Any] = None,
    deleted: Optional[Any] = None,
    annotation: Optional[str] = None,
    annotation_label: Optional[str] = None,
    blind: Optional[Any] = None,
    douyin_id_status: Optional[str] = None,
    douyin_id: Optional[str] = None,
    task_id: Optional[Any] = None,
    task_scope: Optional[str] = None,
    export_status: Optional[str] = None,
    school_fit: Optional[str] = None,
    matched_major: Optional[str] = None,
    hide_mismatch: Optional[Any] = None,
    dm_status: Optional[str] = None,
    hide_dm_restricted: Optional[Any] = None,
    active_days: Optional[Any] = None,
) -> Tuple[str, List[Any]]:
    if _truthy(blind):
        # 盲标模式：自动分级、评分、画像、目标年份、本校匹配与噪音/创作者过滤均不参与筛选，
        # 防止通过收窄/排除条件反推自动等级或画像。
        grade = None
        min_score = None
        max_score = None
        persona = None
        need_type = None
        year_tag = None
        hide_noise = None
        hide_creator = None
        school_fit = None
        matched_major = None
        hide_mismatch = None
    clauses: List[str] = ["1 = 1"]
    params: List[Any] = []
    if _truthy(deleted):
        clauses.append("l.deleted_at != ''")
    else:
        clauses.append("l.deleted_at = ''")
    if query and str(query).strip():
        escaped = _escape_like(str(query).strip())
        like = f"%{escaped}%"
        clauses.append(
            "(l.nickname LIKE ? ESCAPE '\\' OR l.douyin_id LIKE ? ESCAPE '\\' "
            "OR l.douyin_uid LIKE ? ESCAPE '\\' OR l.sec_uid LIKE ? ESCAPE '\\' "
            "OR l.ip_location LIKE ? ESCAPE '\\' OR l.mentioned_region LIKE ? ESCAPE '\\' "
            "OR l.college_region LIKE ? ESCAPE '\\' OR l.source_keyword LIKE ? ESCAPE '\\' "
            "OR l.platform_user_id LIKE ? ESCAPE '\\' OR l.note LIKE ? ESCAPE '\\' "
            "OR l.contact_json LIKE ? ESCAPE '\\' OR l.manual_contact_json LIKE ? ESCAPE '\\' "
            "OR l.persona LIKE ? ESCAPE '\\' OR l.need_type LIKE ? ESCAPE '\\' "
            "OR l.year_tag LIKE ? ESCAPE '\\' OR l.tags_json LIKE ? ESCAPE '\\' OR EXISTS ("
            "SELECT 1 FROM evidences e WHERE e.lead_id = l.id AND ("
            "e.text LIKE ? ESCAPE '\\' OR e.keyword LIKE ? ESCAPE '\\')))"
        )
        params.extend([like] * 18)
    if douyin_id is not None and str(douyin_id).strip() != "":
        exact_did = str(douyin_id).strip()
        if exact_did.startswith("@"):
            exact_did = exact_did[1:].strip()
        if exact_did:
            clauses.append("l.douyin_id = ?")
            params.append(exact_did)
    if grade:
        grades = [g.strip().upper() for g in str(grade).split(",") if g.strip().upper() in ("S", "A", "B", "C")]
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
        if xhs_text_fallback:
            clauses.append(
                "(l.data_mode = 'demo' OR l.ip_location LIKE ? "
                "OR (l.platform = 'xiaohongshu' AND l.ip_location = '' AND l.mentioned_region LIKE ?))"
            )
            params.extend([f"{ip_province}%", f"{ip_province}%"])
        else:
            clauses.append("(l.data_mode = 'demo' OR l.ip_location LIKE ?)")
            params.append(f"{ip_province}%")
    if platform and str(platform).strip().lower() in VALID_PLATFORMS:
        clauses.append("l.platform = ?")
        params.append(str(platform).strip().lower())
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
    id_status = str(douyin_id_status or "").strip().lower()
    if id_status == "has_id":
        clauses.append("l.douyin_id != ''")
    elif id_status == "unfetched":
        clauses.append("l.douyin_id = ''")
    elif id_status == "missing":
        clauses.append("l.douyin_id = '' AND l.douyin_id_status IN ('', 'missing')")
    elif id_status == "pending":
        clauses.append("l.douyin_id_status = 'pending'")
    elif id_status == "resolved":
        clauses.append("l.douyin_id != '' AND l.douyin_id_status = 'resolved'")
    elif id_status == "manual":
        clauses.append("l.douyin_id != '' AND l.douyin_id_status = 'manual'")
    elif id_status == "failed":
        clauses.append("l.douyin_id = '' AND l.douyin_id_status = 'failed'")
    if task_id not in (None, ""):
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            tid = 0
        if tid > 0:
            scope_val = "all" if str(task_scope or "").strip().lower() == "all" else "new"
            if scope_val == "all":
                clauses.append(
                    "(l.first_task_id = ? OR EXISTS (SELECT 1 FROM evidences e WHERE e.lead_id = l.id AND e.task_id = ?))"
                )
                params.extend([tid, tid])
            else:
                clauses.append("l.first_task_id = ?")
                params.append(tid)
    exp_status = str(export_status or "").strip().lower()
    if exp_status == "unexported":
        clauses.append("l.exported_at = ''")
    elif exp_status == "exported":
        clauses.append("l.exported_at != ''")
    raw_fit = str(school_fit or "").strip().lower()
    if raw_fit:
        if raw_fit == "recommended":
            fit_values = ["direct", "high", "overflow"]
        else:
            fit_values = [f.strip() for f in raw_fit.split(",") if f.strip() in VALID_SCHOOL_FITS]
        if len(fit_values) == 1:
            clauses.append("l.school_fit = ?")
            params.append(fit_values[0])
        elif len(fit_values) > 1:
            marks = ",".join("?" for _ in fit_values)
            clauses.append(f"l.school_fit IN ({marks})")
            params.extend(fit_values)
    major_filter = str(matched_major or "").strip()
    if major_filter:
        clauses.append("l.matched_majors_json LIKE ? ESCAPE '\\'")
        params.append(f'%"{_escape_like(major_filter)}"%')
    if _truthy(hide_mismatch):
        clauses.append("l.school_fit != 'mismatch'")
    raw_dm = str(dm_status or "").strip().lower()
    if raw_dm in VALID_DM_STATUSES:
        clauses.append("COALESCE(NULLIF(l.dm_status, ''), 'unknown') = ?")
        params.append(raw_dm)
    if _truthy(hide_dm_restricted):
        clauses.append("COALESCE(NULLIF(l.dm_status, ''), 'unknown') != 'restricted'")
    if active_days not in (None, ""):
        try:
            days_val = int(active_days)
        except (TypeError, ValueError):
            days_val = 0
        if days_val > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=days_val)).isoformat(timespec="seconds")
            clauses.append("(l.last_active_at != '' AND l.last_active_at >= ?)")
            params.append(cutoff_iso)
    return " AND ".join(clauses), params


def _serialize_lead(row: sqlite3.Row, with_latest: bool = True) -> Dict[str, Any]:
    item = dict(row)
    item["platform"] = str(item.get("platform") or "douyin")
    item["platform_label"] = PLATFORM_LABELS.get(item["platform"], item["platform"])
    item["contact"] = _parse_json(item.pop("contact_json", "{}"), {"phones": [], "wechat": [], "qq": []})
    item["manual_contact"] = _parse_json(item.pop("manual_contact_json", "{}"), {"phones": [], "wechat": [], "qq": []})
    item["signals"] = _parse_json(item.pop("signals_json", "[]"), [])
    item["tags"] = _parse_json(item.pop("tags_json", "[]"), [])
    raw_fit = str(item.get("school_fit") or "general")
    if raw_fit not in VALID_SCHOOL_FITS:
        raw_fit = "general"
    item["school_fit"] = raw_fit
    item["school_fit_label"] = SCHOOL_FIT_LABELS.get(raw_fit, SCHOOL_FIT_LABELS["general"])
    item["school_fit_reasons"] = _parse_json(item.pop("school_fit_reasons_json", "[]"), [])
    item["matched_majors"] = _parse_json(item.pop("matched_majors_json", "[]"), [])
    item["rejects_private"] = bool(item.get("rejects_private"))
    raw_dm = str(item.get("dm_status") or "unknown").strip().lower()
    if raw_dm not in VALID_DM_STATUSES:
        raw_dm = "unknown"
    item["dm_status"] = raw_dm
    item["dm_status_label"] = DM_STATUS_LABELS.get(raw_dm, DM_STATUS_LABELS["unknown"])
    item["dm_status_source"] = str(item.get("dm_status_source") or "")
    item["dm_status_note"] = str(item.get("dm_status_note") or "")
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
    raw_first_task = item.get("first_task_id")
    item["first_task_id"] = int(raw_first_task) if raw_first_task not in (None, "") else None
    item["exported_at"] = str(item.get("exported_at") or "")
    item["export_count"] = int(item.get("export_count") or 0)
    item["last_export_batch"] = str(item.get("last_export_batch") or "")
    item["is_exported"] = bool(item["exported_at"])
    item["profile_url"] = normalize_profile_url(item.get("profile_url") or "")
    item["douyin_id"] = str(item.get("douyin_id") or "")
    item["douyin_id_display"] = item["douyin_id"] or DOUYIN_ID_MISSING_TEXT
    item["douyin_uid"] = str(item.get("douyin_uid") or "")
    item["sec_uid"] = str(item.get("sec_uid") or "")
    raw_id_source = str(item.get("douyin_id_source") or "")
    item["douyin_id_source"] = raw_id_source if raw_id_source in DOUYIN_ID_SOURCE_LABELS else ""
    item["douyin_id_source_label"] = DOUYIN_ID_SOURCE_LABELS.get(item["douyin_id_source"], DOUYIN_ID_MISSING_TEXT)
    raw_id_status = str(item.get("douyin_id_status") or "")
    if raw_id_status not in VALID_DOUYIN_ID_STATUSES:
        raw_id_status = "resolved" if item["douyin_id"] else "missing"
    item["douyin_id_status"] = raw_id_status
    item["douyin_id_status_label"] = DOUYIN_ID_STATUS_LABELS.get(raw_id_status, DOUYIN_ID_MISSING_TEXT)
    item["douyin_id_error"] = str(item.get("douyin_id_error") or "")
    item["douyin_id_updated_at"] = str(item.get("douyin_id_updated_at") or "")
    item["douyin_id_checked_at"] = str(item.get("douyin_id_checked_at") or "")
    item["douyin_id_version"] = int(item.get("douyin_id_version") or 0)
    item["douyin_id_lookup_result"] = str(item.get("douyin_id_lookup_result") or "")
    if item["douyin_id_lookup_result"] == "pending":
        item["douyin_id_lookup_result_label"] = "补全中"
    else:
        item["douyin_id_lookup_result_label"] = DOUYIN_LOOKUP_RESULT_LABELS.get(
            item["douyin_id_lookup_result"], item["douyin_id_lookup_result"]
        )
    item["douyin_id_lookup_pid"] = item.get("douyin_id_lookup_pid")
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
    platform: Optional[str] = None,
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
    douyin_id_status: Optional[str] = None,
    douyin_id: Optional[str] = None,
    task_id: Optional[Any] = None,
    task_scope: Optional[str] = None,
    export_status: Optional[str] = None,
    school_fit: Optional[str] = None,
    matched_major: Optional[str] = None,
    hide_mismatch: Optional[Any] = None,
    dm_status: Optional[str] = None,
    hide_dm_restricted: Optional[Any] = None,
    active_days: Optional[Any] = None,
) -> Dict[str, Any]:
    settings = db.get_settings(conn)
    is_blind = _truthy(blind)
    where, params = _lead_filters(
        query=query, grade=grade, status=status, region=region, keyword=keyword,
        has_contact=has_contact, data_mode=data_mode, platform=platform, min_score=min_score,
        persona=persona, need_type=need_type, year_tag=year_tag,
        hide_noise=hide_noise, hide_creator=hide_creator, due_follow=due_follow,
        deleted=deleted, annotation=annotation, annotation_label=annotation_label,
        blind=is_blind, douyin_id_status=douyin_id_status, douyin_id=douyin_id,
        task_id=task_id, task_scope=task_scope, export_status=export_status,
        school_fit=school_fit, matched_major=matched_major, hide_mismatch=hide_mismatch,
        dm_status=dm_status, hide_dm_restricted=hide_dm_restricted,
        active_days=active_days,
        ip_province=(
            str(settings.get("province") or "湖南")
            if settings.get("only_target_province", True) else None
        ),
        xhs_text_fallback=bool(settings.get("xhs_allow_text_region_fallback", True)),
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
    dm_changed_note = ""
    if "dm_status" in changes:
        new_dm = str(changes["dm_status"] or "unknown").strip().lower()
        if new_dm not in VALID_DM_STATUSES:
            raise ServiceError("无效的私信可达状态")
        old_dm = str(existing["dm_status"] or "unknown").strip().lower()
        dm_note_val = _clean_text(changes.get("dm_status_note"), 120) if "dm_status_note" in changes else (
            "人工标记关私信/需互关" if new_dm == "restricted" else ("人工确认可私信" if new_dm == "open" else "")
        )
        dm_src = "" if new_dm == "unknown" else "manual"
        conn.execute(
            "UPDATE leads SET dm_status = ?, dm_status_source = ?, dm_status_note = ?, updated_at = ? WHERE id = ?",
            (new_dm, dm_src, dm_note_val, _now(), lead_id),
        )
        if new_dm != old_dm:
            dm_changed_note = f"私信状态：{DM_STATUS_LABELS.get(old_dm, old_dm)} → {DM_STATUS_LABELS.get(new_dm, new_dm)}"

    explicit_log = _clean_text(changes.get("follow_log"), 500) if "follow_log" in changes else ""
    if dm_changed_note and not explicit_log:
        explicit_log = dm_changed_note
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


# ==================== P1-09A 抖音身份信息独立管理（单条补全 / 人工录入 / 进度统计） ====================


def _require_lead_row(conn: sqlite3.Connection, lead_id: int) -> sqlite3.Row:
    try:
        normalized = int(lead_id)
    except (TypeError, ValueError):
        raise ServiceError("线索 ID 必须是整数")
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (normalized,)).fetchone()
    if not row:
        raise ServiceError("线索不存在")
    return row


def get_lead_identity(conn: sqlite3.Connection, lead_id: int) -> Dict[str, Any]:
    row = _require_lead_row(conn, lead_id)
    item = _serialize_lead(row, with_latest=False)
    return {
        "lead_id": int(item["id"]),
        "nickname": item["nickname"],
        "data_mode": item["data_mode"],
        "is_deleted": item["is_deleted"],
        "unique_key": item["unique_key"],
        "platform_user_id": item["platform_user_id"],
        "douyin_id": item["douyin_id"],
        "douyin_id_display": item["douyin_id_display"],
        "douyin_uid": item["douyin_uid"],
        "sec_uid": item["sec_uid"],
        "profile_url": item["profile_url"],
        "douyin_id_source": item["douyin_id_source"],
        "douyin_id_source_label": item["douyin_id_source_label"],
        "douyin_id_status": item["douyin_id_status"],
        "douyin_id_status_label": item["douyin_id_status_label"],
        "douyin_id_error": item["douyin_id_error"],
        "douyin_id_updated_at": item["douyin_id_updated_at"],
        "douyin_id_checked_at": item["douyin_id_checked_at"],
        "douyin_id_version": item["douyin_id_version"],
        "douyin_id_lookup_result": item["douyin_id_lookup_result"],
        "douyin_id_lookup_result_label": item["douyin_id_lookup_result_label"],
    }


def _check_cross_lead_identity_conflict(
    conn: sqlite3.Connection,
    lead_id: int,
    *,
    sec_uid: str = "",
    douyin_uid: str = "",
    profile_url: str = "",
) -> None:
    """禁止将其他线索（含回收站线索）已绑定的内部 ID（sec_uid / uid）或主页链接关联到当前线索。"""
    norm_url = normalize_profile_url(profile_url)
    identifiers = {sec_uid, douyin_uid, extract_profile_url_segment(norm_url)} - {""}
    url_fp = "url:" + _fingerprint([norm_url])[:20] if norm_url else ""
    if not identifiers and not norm_url:
        return
    # 按完整、区分大小写的标识比较。主页链接可能带查询参数，不能用前缀匹配。
    rows = conn.execute(
        "SELECT id, sec_uid, douyin_uid, platform_user_id, unique_key, profile_url "
        "FROM leads WHERE id != ?", (int(lead_id),),
    )
    for row in rows:
        other_url = normalize_profile_url(row["profile_url"])
        other_ids = (row["sec_uid"], row["douyin_uid"], row["platform_user_id"], row["unique_key"])
        if (not identifiers.isdisjoint(other_ids)
                or extract_profile_url_segment(other_url) in identifiers
                or (norm_url and (other_url == norm_url or row["unique_key"] == url_fp))):
            raise ServiceError(f"该主页链接或其用户标识已被其他线索（#{row['id']}）绑定，禁止关联到当前线索")


def _validate_identity_consistency(
    *,
    unique_key: str,
    sec_uid: str,
    douyin_uid: str,
    profile_url: str,
) -> None:
    """校验 sec_uid / uid / 主页链接与线索稳定去重身份是否冲突。"""
    uk = str(unique_key or "").strip()
    uk_sec = uk if uk.startswith("MS4wLjAB") else ""
    uk_uid = uk if (uk and uk.isdigit()) else ""

    if uk_sec and sec_uid and sec_uid != uk_sec:
        raise ServiceError("sec_uid 与当前线索稳定去重身份（unique_key）冲突，禁止改为其他用户")
    if uk_uid and douyin_uid and douyin_uid != uk_uid:
        raise ServiceError("uid 与当前线索稳定去重身份（unique_key）冲突，禁止改为其他用户")

    if profile_url:
        seg = extract_profile_url_segment(profile_url)
        if not seg:
            raise ServiceError("主页链接格式不正确（仅支持 https://www.douyin.com/user/<ID>）")
        if uk.startswith("url:"):
            if "url:" + _fingerprint([normalize_profile_url(profile_url)])[:20] != uk:
                raise ServiceError("主页链接与当前线索稳定去重身份（unique_key）冲突，禁止改为其他用户")
        effective_sec = sec_uid or uk_sec
        effective_uid = douyin_uid or uk_uid
        if seg.startswith("MS4wLjAB"):
            if effective_sec and seg != effective_sec:
                raise ServiceError("主页链接中的 sec_uid 与当前线索稳定身份不一致，已拒绝保存")
        elif seg.isdigit():
            if effective_uid and seg != effective_uid:
                raise ServiceError("主页链接中的 uid 与当前线索稳定身份不一致，已拒绝保存")
            if effective_sec and not effective_uid:
                raise ServiceError("主页链接使用的是数字 ID，无法与当前线索的 sec_uid 确认一致，请核对后再保存")
        else:
            if effective_sec or effective_uid:
                raise ServiceError("主页链接中的标识与当前线索稳定身份格式不匹配，已拒绝保存")


def update_lead_identity(
    conn: sqlite3.Connection,
    lead_id: int,
    changes: Dict[str, Any],
    blind: Optional[Any] = None,
) -> Dict[str, Any]:
    """普通人工录入公开抖音号。
    严格约束：
    1) 已确认的内部 ID（sec_uid / uid / 主页链接）一律只读，普通人工录入仅允许修改公开抖音号；
    2) 禁止通过同时修改 uid、sec_uid、profile_url 绕过稳定身份约束；
    3) 禁止将其他线索（含回收站）已绑定的内部 ID 或主页链接关联到当前线索；
    4) 每次修改递增 douyin_id_version 使在途补全失效；禁止修改 unique_key、禁止合并、不重评分、不写 follow_logs。
    """
    existing = _require_lead_row(conn, lead_id)
    if "expected_version" in changes and changes.get("expected_version") not in (None, ""):
        try:
            exp_ver = int(changes["expected_version"])
        except (TypeError, ValueError):
            raise ServiceError("expected_version 必须是整数")
        if int(existing["douyin_id_version"] or 0) != exp_ver:
            raise ServiceError("抖音身份信息已被更新，请刷新后重试")

    now_ts = _now()
    updates: List[str] = []
    params: List[Any] = []

    existing_sec_uid = str(existing["sec_uid"] or "")
    existing_douyin_uid = str(existing["douyin_uid"] or "")
    existing_profile_url = normalize_profile_url(str(existing["profile_url"] or ""))
    unique_key = str(existing["unique_key"] or "")

    # 严格阻止普通人工录入篡改内部 ID / 主页链接（包含单独修改、清空或同时修改绕过）
    req_sec = _clean_text(changes.get("sec_uid"), 160) if "sec_uid" in changes else existing_sec_uid
    if "douyin_uid" in changes or "uid" in changes:
        raw_uid_input = changes.get("douyin_uid") if "douyin_uid" in changes else changes.get("uid")
        req_uid = _clean_text(raw_uid_input, 160)
    else:
        req_uid = existing_douyin_uid
    req_url = (
        normalize_profile_url(_clean_text(changes.get("profile_url"), 500))
        if "profile_url" in changes else existing_profile_url
    )

    changing_sec = "sec_uid" in changes and req_sec != existing_sec_uid
    changing_uid = ("douyin_uid" in changes or "uid" in changes) and req_uid != existing_douyin_uid
    changing_url = "profile_url" in changes and req_url != existing_profile_url

    if changing_sec or changing_uid or changing_url:
        # 先检查格式、跨线索绑定冲突及稳定身份一致性，给出精确的拒绝原因
        if changing_sec and req_sec and not req_sec.startswith("MS4wLjAB"):
            raise ServiceError("sec_uid 格式不正确（应以 MS4wLjAB 开头）")
        if changing_uid and req_uid and (req_uid.upper().startswith("MS4WLJAB") or not req_uid.isdigit()):
            raise ServiceError("uid 应为纯数字内部 ID，请勿填入 sec_uid")
        if changing_url and req_url and not is_valid_douyin_profile_url(req_url):
            raise ServiceError("主页链接格式不正确（仅支持 https://www.douyin.com/user/<ID>）")
        _check_cross_lead_identity_conflict(
            conn, int(lead_id),
            sec_uid=req_sec if changing_sec else "",
            douyin_uid=req_uid if changing_uid else "",
            profile_url=req_url if changing_url else "",
        )
        _validate_identity_consistency(
            unique_key=unique_key,
            sec_uid=req_sec,
            douyin_uid=req_uid,
            profile_url=req_url,
        )
        # 无论原有字段是否为空，也不论是否同时提交多个字段，普通人工录入均禁止修改内部 ID 与主页链接
        if (
            (changing_sec and existing_sec_uid)
            or (changing_uid and existing_douyin_uid)
            or (changing_url and existing_profile_url)
        ):
            raise ServiceError("已确认的内部 ID（uid / sec_uid）及主页链接为只读稳定身份，禁止人工修改或清空")
        raise ServiceError("普通人工录入仅允许修改公开抖音号，内部 ID（uid / sec_uid）与主页链接为只读字段")

    next_sec_uid = existing_sec_uid
    next_douyin_uid = existing_douyin_uid

    warning = ""
    if "douyin_id" in changes:
        raw_did = str(changes.get("douyin_id") if changes.get("douyin_id") is not None else "").strip()
        if raw_did == "":
            updates.extend([
                "douyin_id = ''",
                "douyin_id_source = ''",
                "douyin_id_status = 'missing'",
                "douyin_id_error = ''",
                "douyin_id_lookup_result = ''",
                "douyin_id_lookup_pid = NULL",
                "douyin_id_updated_at = ''",
            ])
        else:
            cleaned_did = normalize_douyin_id(
                raw=raw_did,
                sec_uid=next_sec_uid,
                uid=next_douyin_uid,
                allow_manual=True,
            )
            if not cleaned_did:
                raise ServiceError(
                    "抖音号格式无效：请填写可搜索的公开抖音号（2~40位字母/数字/._-），禁止填入 sec_uid、uid 或“未获取”"
                )
            updates.extend([
                "douyin_id = ?",
                "douyin_id_source = 'manual'",
                "douyin_id_status = 'manual'",
                "douyin_id_error = ''",
                "douyin_id_lookup_result = ''",
                "douyin_id_lookup_pid = NULL",
                "douyin_id_updated_at = ?",
            ])
            params.extend([cleaned_did, now_ts])
            dup_count = int(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM leads WHERE deleted_at = '' AND id != ? AND douyin_id = ?",
                    (int(lead_id), cleaned_did),
                ).fetchone()["c"]
            )
            if dup_count > 0:
                warning = f"提示：另有 {dup_count} 条线索记录了相同抖音号，系统不会按抖音号自动合并用户。"

    if not updates:
        return {"lead": get_lead(conn, lead_id, blind=blind), "warning": warning}

    updates.extend(["douyin_id_version = douyin_id_version + 1", "updated_at = ?"])
    params.append(now_ts)
    params.append(int(lead_id))
    conn.execute(f"UPDATE leads SET {', '.join(updates)} WHERE id = ?", params)
    return {"lead": get_lead(conn, lead_id, blind=blind), "warning": warning}


def prepare_identity_lookup(conn: sqlite3.Connection, lead_id: int) -> Dict[str, Any]:
    """校验单条线索是否满足按需补全条件，返回规范化的目标主页链接与身份校验基准。"""
    row = _require_lead_row(conn, lead_id)
    if str(row["deleted_at"] or "") != "":
        raise ServiceError("回收站中的线索不能发起补全，请先恢复")
    if str(row["data_mode"] or "") != "real":
        raise ServiceError("演示线索不对应真实抖音账号，无需发起主页查询（可人工录入体验）")
    confirmed_unavailable = str(row["douyin_id_lookup_result"] or "")
    if confirmed_unavailable in DOUYIN_LOOKUP_AUTO_SKIP_CODES:
        label = DOUYIN_LOOKUP_RESULT_LABELS.get(confirmed_unavailable, confirmed_unavailable)
        raise ServiceError(f"该账号已确认{label}，自动补全已跳过；如需记录请人工录入")
    if str(row["douyin_id"] or "") and (
        str(row["douyin_id_source"] or "") == "manual" or str(row["douyin_id_status"] or "") == "manual"
    ):
        raise ServiceError("该线索抖音号为人工录入，优先级最高，禁止自动覆盖；如需重新自动查询，请先清空抖音号")
    sec_uid = str(row["sec_uid"] or "") or extract_sec_uid_from_url(str(row["profile_url"] or ""))
    profile_url = normalize_profile_url(str(row["profile_url"] or ""))
    if not is_valid_douyin_profile_url(profile_url):
        if sec_uid:
            profile_url = f"https://www.douyin.com/user/{sec_uid}"
        else:
            raise ServiceError("该线索缺少主页链接和 sec_uid，无法按需查询，请人工录入")
    return {
        "lead_id": int(row["id"]),
        "nickname": str(row["nickname"] or ""),
        "sec_uid": sec_uid,
        "douyin_uid": str(row["douyin_uid"] or ""),
        "profile_url": profile_url,
    }


def mark_identity_lookup_pending(conn: sqlite3.Connection, lead_id: int) -> Dict[str, Any]:
    target = prepare_identity_lookup(conn, lead_id)
    now_ts = _now()
    conn.execute(
        "UPDATE leads SET douyin_id_status = 'pending', douyin_id_lookup_result = 'pending', "
        "douyin_id_lookup_pid = NULL, douyin_id_error = '', douyin_id_checked_at = ?, "
        "douyin_id_version = douyin_id_version + 1, updated_at = ? WHERE id = ?",
        (now_ts, now_ts, int(lead_id)),
    )
    ver_row = conn.execute("SELECT douyin_id_version FROM leads WHERE id = ?", (int(lead_id),)).fetchone()
    target["lookup_version"] = int(ver_row["douyin_id_version"] or 0) if ver_row else 0
    return target


def set_identity_lookup_pid(conn: sqlite3.Connection, lead_id: int, pid: int, expected_version: int) -> None:
    conn.execute(
        "UPDATE leads SET douyin_id_lookup_pid = ? WHERE id = ? AND douyin_id_version = ? AND douyin_id_status = 'pending'",
        (int(pid), int(lead_id), int(expected_version)),
    )


def apply_identity_lookup_result(
    conn: sqlite3.Connection,
    lead_id: int,
    *,
    douyin_id: str = "",
    douyin_uid: str = "",
    sec_uid: str = "",
    source: str = "profile_api",
    error: str = "",
    expected_version: Optional[int] = None,
    actual_profile_url: str = "",
    dom_only: bool = False,
    result_code: str = "",
    dm_status: str = "",
    dm_status_note: str = "",
) -> Dict[str, Any]:
    """写入单条主页查询结果：严格执行人工优先、请求版本并发保护、正向身份核验。
    绝不改变 unique_key、评分、跟进或标注。
    """
    # 查询已结束。把身份核对和写入放在同一写事务内，避免两个回调同时通过检查。
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    existing = _require_lead_row(conn, lead_id)
    now_ts = _now()
    existing_sec = str(existing["sec_uid"] or "") or extract_sec_uid_from_url(str(existing["profile_url"] or ""))
    existing_uid = str(existing["douyin_uid"] or "")
    uk = str(existing["unique_key"] or "")
    if not existing_sec and uk.startswith("MS4wLjAB"):
        existing_sec = uk
    if not existing_uid and uk and uk.isdigit():
        existing_uid = uk
    existing_did = str(existing["douyin_id"] or "")
    existing_source = str(existing["douyin_id_source"] or "")
    existing_status = str(existing["douyin_id_status"] or "missing")
    current_version = int(existing["douyin_id_version"] or 0)

    # 1) 人工录入优先级最高，禁止任何自动结果覆盖
    if existing_did and (existing_source == "manual" or existing_status == "manual"):
        return {
            "ok": False, "skipped": True, "manual_protected": True,
            "result": "stale", "lead_id": int(lead_id),
            "error": "该线索抖音号为人工录入，优先级最高，已禁止自动覆盖",
        }
    # 2) 请求版本保护：丢弃迟到/失效补全响应，禁止覆盖更新的手动清空/修改或新请求
    if expected_version is not None and current_version != int(expected_version):
        return {
            "ok": False, "skipped": True, "stale": True,
            "result": "stale", "lead_id": int(lead_id),
            "error": "检测到更新的修改或补全请求，已丢弃迟到结果",
        }

    incoming_sec = _clean_text(sec_uid, 160)
    incoming_uid = _clean_text(douyin_uid, 160)
    if incoming_uid.upper().startswith("MS4WLJAB") or (incoming_uid and not incoming_uid.isdigit()):
        incoming_uid = ""
    expected_url = normalize_profile_url(str(existing["profile_url"] or ""))

    effective_sec = existing_sec or incoming_sec
    effective_uid = existing_uid or incoming_uid
    incoming_code = str(result_code or "").strip().lower()
    valid_code = incoming_code if incoming_code in DOUYIN_LOOKUP_RESULT_LABELS else ""
    cleaned_did = ""
    if not error and incoming_code in ("", "ok"):
        cleaned_did = normalize_douyin_id(raw=douyin_id, sec_uid=effective_sec, uid=effective_uid)
    clean_source = source if source in ("profile_api", "profile_page") else "profile_api"

    # 3) 对非空写入严格正向校验身份一致性（sec_uid / uid / actual_profile_url）
    identity_error = ""
    if cleaned_did:
        if actual_profile_url:
            actual_seg = extract_profile_url_segment(actual_profile_url)
            target_seg = existing_sec or existing_uid or extract_profile_url_segment(expected_url)
            if not actual_seg or not target_seg or actual_seg != target_seg:
                identity_error = "实际访问的主页 URL 与目标线索身份不一致，已拒绝写入"
        elif dom_only:
            identity_error = "仅凭页面文本写入时缺少已校验的目标主页 URL，已拒绝写入"
        if not identity_error and existing_sec:
            if not incoming_sec and not dom_only:
                identity_error = "主页接口未返回 sec_uid，无法确认身份，已拒绝写入"
            elif incoming_sec and incoming_sec != existing_sec:
                identity_error = "主页返回的用户 sec_uid 与当前线索不一致，已放弃写入"
        if not identity_error and existing_uid:
            if not incoming_uid:
                identity_error = "未确认目标内部 uid，无法排除误识别风险，已拒绝写入"
            elif incoming_uid != existing_uid:
                identity_error = "主页返回的用户 uid 与当前线索不一致，已放弃写入"
        if not identity_error and not existing_sec and not existing_uid:
            expected_seg = extract_profile_url_segment(expected_url)
            if not expected_seg or (incoming_sec != expected_seg and incoming_uid != expected_seg):
                identity_error = "无法确认返回身份与目标主页 URL 一致，已拒绝写入"

    ver_clause = " AND douyin_id_version = ?" if expected_version is not None else ""
    ver_params: List[Any] = [int(expected_version)] if expected_version is not None else []

    if cleaned_did and not identity_error:
        # 旧版本可能在查询失败时写入过其他人的 ID，已有值也必须重新核验。
        try:
            _validate_identity_consistency(
                unique_key=uk, sec_uid=effective_sec, douyin_uid=effective_uid, profile_url=expected_url,
            )
            _check_cross_lead_identity_conflict(
                conn, int(lead_id),
                sec_uid=effective_sec, douyin_uid=effective_uid, profile_url=expected_url or actual_profile_url,
            )
        except ServiceError as exc:
            identity_error = str(exc)

    clean_dm = str(dm_status or "").strip().lower()
    if clean_dm not in ("open", "restricted"):
        clean_dm = ""
    clean_dm_note = _clean_text(dm_status_note, 120)

    def _apply_auto_dm_status() -> None:
        if not clean_dm:
            return
        conn.execute(
            "UPDATE leads SET dm_status = ?, dm_status_source = 'profile_check', dm_status_note = ?, updated_at = ? "
            "WHERE id = ? AND dm_status_source != 'manual'",
            (clean_dm, clean_dm_note, now_ts, int(lead_id)),
        )

    if cleaned_did and not identity_error:
        cursor = conn.execute(
            "UPDATE leads SET "
            "sec_uid = CASE WHEN sec_uid = '' THEN ? ELSE sec_uid END, "
            "douyin_uid = CASE WHEN douyin_uid = '' THEN ? ELSE douyin_uid END, "
            "douyin_id = ?, douyin_id_source = ?, douyin_id_status = 'resolved', "
            "douyin_id_lookup_result = 'ok', douyin_id_lookup_pid = NULL, "
            "douyin_id_error = '', douyin_id_updated_at = ?, douyin_id_checked_at = ?, "
            "douyin_id_version = douyin_id_version + 1, updated_at = ? "
            "WHERE id = ? AND NOT (douyin_id != '' AND (douyin_id_source = 'manual' OR douyin_id_status = 'manual'))"
            f"{ver_clause}",
            [
                incoming_sec, incoming_uid,
                cleaned_did, clean_source, now_ts, now_ts, now_ts,
                int(lead_id), *ver_params,
            ],
        )
        if cursor.rowcount == 0:
            return {
                "ok": False, "skipped": True, "stale": True,
                "result": "stale", "lead_id": int(lead_id),
                "error": "检测到更新的人工修改或并发请求，已丢弃本次自动结果",
            }
        _apply_auto_dm_status()
        return {"ok": True, "result": "ok", "douyin_id": cleaned_did, "source": clean_source, "lead_id": int(lead_id)}

    clean_error = identity_error or _clean_text(error, 300) or "主页未返回可搜索的公开抖音号"
    preserve_existing = bool(existing_did)
    next_status = "resolved" if preserve_existing else "failed"
    # 失败结果只记录查询状态，绝不将响应内容作为下一次查询的身份依据。
    if identity_error:
        if valid_code in ("ok", "identity_conflict"):
            final_result_code = "identity_conflict"
        elif valid_code and valid_code != "ok":
            final_result_code = valid_code
        else:
            final_result_code = "failed"
    elif valid_code and valid_code != "ok":
        final_result_code = valid_code
    elif valid_code == "ok":
        final_result_code = "failed"
    else:
        final_result_code = "failed"
    cursor = conn.execute(
        "UPDATE leads SET "
        "douyin_id_status = ?, douyin_id_lookup_result = ?, douyin_id_lookup_pid = NULL, "
        "douyin_id_error = ?, douyin_id_checked_at = ?, "
        "douyin_id_version = douyin_id_version + 1, updated_at = ? "
        "WHERE id = ? AND NOT (douyin_id != '' AND (douyin_id_source = 'manual' OR douyin_id_status = 'manual'))"
        f"{ver_clause}",
        [next_status, final_result_code, clean_error, now_ts, now_ts, int(lead_id), *ver_params],
    )
    if cursor.rowcount == 0:
        return {
            "ok": False, "skipped": True, "stale": True,
            "result": "stale", "lead_id": int(lead_id),
            "error": "检测到更新的人工修改或并发请求，未覆盖当前状态",
        }
    if not identity_error and final_result_code in ("private", "deleted", "banned", "unavailable", "not_public"):
        _apply_auto_dm_status()
    return {"ok": False, "result": final_result_code, "error": clean_error, "lead_id": int(lead_id)}


def recover_interrupted_identity_lookups(conn: sqlite3.Connection, *, job_id: Optional[int] = None) -> int:
    """服务重启或异常中断后，恢复所有失效的 pending 补全状态并递增版本以拦截孤儿进程迟到写入。"""
    sql = "SELECT id, douyin_id, douyin_id_source FROM leads WHERE douyin_id_status = 'pending'"
    if job_id is not None:
        sql += (
            " AND EXISTS (SELECT 1 FROM identity_batch_items i WHERE i.job_id = ? "
            "AND i.lead_id = leads.id AND i.status = 'running' AND i.claim_version = leads.douyin_id_version)"
        )
    rows = conn.execute(sql, (job_id,) if job_id is not None else ()).fetchall()
    if not rows:
        return 0
    now_ts = _now()
    msg = "补全任务因服务重启或异常中断而失效，请重新发起单条补全"
    for row in rows:
        has_id = bool(str(row["douyin_id"] or ""))
        is_manual = str(row["douyin_id_source"] or "") == "manual"
        next_status = "manual" if (has_id and is_manual) else ("resolved" if has_id else "failed")
        conn.execute(
            "UPDATE leads SET douyin_id_status = ?, douyin_id_lookup_result = 'interrupted', "
            "douyin_id_lookup_pid = NULL, douyin_id_error = ?, douyin_id_checked_at = ?, "
            "douyin_id_version = douyin_id_version + 1, updated_at = ? WHERE id = ? AND douyin_id_status = 'pending'",
            (next_status, msg, now_ts, now_ts, int(row["id"])),
        )
    return len(rows)


def identity_progress(
    conn: sqlite3.Connection,
    scope: str = "current",
    failed_limit: int = 20,
    *,
    blind: bool = False,
) -> Dict[str, Any]:
    """统计历史真实抖音线索的公开抖音号获取进度、细分状态、失败原因列表与待补全情况。"""
    settings = db.get_settings(conn)
    if scope == "all":
        where = "l.deleted_at = '' AND l.data_mode = 'real' AND l.platform = 'douyin'"
        params: List[Any] = []
        scope_label = "全部未删抖音真实线索"
    else:
        prov_sql, prov_params = _province_scope_sql(settings, "l")
        where = f"l.deleted_at = '' AND l.data_mode = 'real' AND l.platform = 'douyin' AND {prov_sql}"
        params = list(prov_params)
        scope_label = (
            f"{settings.get('province', '湖南')}抖音真实线索"
            if settings.get("only_target_province", True)
            else "全部未删抖音真实线索"
        )
    failure_marks = ",".join("?" for _ in DOUYIN_LOOKUP_FAILURE_CODES)
    failure_params = list(DOUYIN_LOOKUP_FAILURE_CODES)
    row = conn.execute(
        "SELECT "
        "COUNT(*) AS total, "
        "SUM(CASE WHEN l.douyin_id != '' AND l.douyin_id_status = 'resolved' THEN 1 ELSE 0 END) AS resolved, "
        "SUM(CASE WHEN l.douyin_id != '' AND l.douyin_id_status = 'manual' THEN 1 ELSE 0 END) AS manual, "
        "SUM(CASE WHEN l.douyin_id != '' THEN 1 ELSE 0 END) AS completed, "
        "SUM(CASE WHEN l.douyin_id = '' AND l.douyin_id_status IN ('', 'missing') THEN 1 ELSE 0 END) AS missing, "
        "SUM(CASE WHEN l.douyin_id_status = 'pending' THEN 1 ELSE 0 END) AS pending, "
        f"SUM(CASE WHEN (l.douyin_id = '' AND l.douyin_id_status = 'failed') OR l.douyin_id_lookup_result IN ({failure_marks}) THEN 1 ELSE 0 END) AS failed, "
        "SUM(CASE WHEN l.douyin_id_checked_at != '' THEN 1 ELSE 0 END) AS checked_count "
        f"FROM leads l WHERE {where}",
        failure_params + params,
    ).fetchone()
    total = int(row["total"] or 0)
    resolved = int(row["resolved"] or 0)
    manual = int(row["manual"] or 0)
    completed = int(row["completed"] or 0)
    missing = int(row["missing"] or 0)
    pending = int(row["pending"] or 0)
    failed = int(row["failed"] or 0)
    checked_count = int(row["checked_count"] or 0)
    progress_pct = round((completed / total) * 100, 1) if total else 0.0
    attempted_pct = round((min(total, completed + failed) / total) * 100, 1) if total else 0.0

    result_counts: Dict[str, int] = {}
    for r in conn.execute(
        "SELECT l.douyin_id_lookup_result AS code, COUNT(*) AS c "
        f"FROM leads l WHERE {where} AND l.douyin_id_lookup_result != '' "
        "GROUP BY l.douyin_id_lookup_result",
        params,
    ):
        code = str(r["code"] or "")
        if code and code != "pending":
            result_counts[code] = result_counts.get(code, 0) + int(r["c"] or 0)
    result_breakdown = [
        {
            "code": code,
            "label": DOUYIN_LOOKUP_RESULT_LABELS.get(code, code),
            "count": int(result_counts.get(code, 0)),
        }
        for code in DOUYIN_LOOKUP_RESULT_ORDER
        if int(result_counts.get(code, 0)) > 0
    ]

    limit = max(1, min(100, int(failed_limit)))
    failed_rows = conn.execute(
        "SELECT l.id, l.nickname, l.ip_location, l.grade, l.douyin_id, l.sec_uid, l.profile_url, "
        "l.douyin_id_lookup_result, l.douyin_id_error, l.douyin_id_checked_at "
        f"FROM leads l WHERE {where} "
        f"AND ((l.douyin_id = '' AND l.douyin_id_status = 'failed') OR l.douyin_id_lookup_result IN ({failure_marks})) "
        "ORDER BY l.douyin_id_checked_at DESC, l.id DESC LIMIT ?",
        params + failure_params + [limit],
    ).fetchall()
    failed_items = []
    for r in failed_rows:
        d = dict(r)
        if blind:
            d.pop("grade", None)
        d["has_existing_id"] = bool(str(d.get("douyin_id") or ""))
        d["lookup_result_label"] = DOUYIN_LOOKUP_RESULT_LABELS.get(
            str(d.get("douyin_id_lookup_result") or ""), str(d.get("douyin_id_lookup_result") or "")
        )
        failed_items.append(d)
    pending_rows = conn.execute(
        "SELECT l.id, l.nickname, l.ip_location, l.grade, l.douyin_id_checked_at "
        f"FROM leads l WHERE {where} AND l.douyin_id_status = 'pending' "
        "ORDER BY l.douyin_id_checked_at DESC, l.id DESC LIMIT 10",
        params,
    ).fetchall()
    return {
        "scope": "all" if scope == "all" else "current",
        "scope_label": scope_label,
        "summary": {
            "total": total,
            "completed": completed,
            "resolved": resolved,
            "manual": manual,
            "missing": missing,
            "pending": pending,
            "failed": failed,
            "checked_count": checked_count,
            "progress_pct": progress_pct,
            "attempted_pct": attempted_pct,
            "results": result_breakdown,
        },
        "failed_items": failed_items,
        "pending_items": [
            ({k: v for k, v in dict(r).items() if k != "grade"} if blind else dict(r))
            for r in pending_rows
        ],
        **({"blind": True} if blind else {}),
    }

# ==================== P1-09B 公开抖音号批量自动补全（任务队列 / 暂停继续 / 断点续跑 / 失败重试） ====================

IDENTITY_BATCH_STATUS_LABELS = {
    "queued": "排队中",
    "running": "补全中",
    "pausing": "正在暂停",
    "paused": "已暂停",
    "stopping": "正在停止",
    "stopped": "已停止",
    "completed": "已完成",
    "interrupted": "已中断",
}
IDENTITY_BATCH_PAUSE_LABELS = {
    "": "",
    "user": "用户暂停",
    "login_expired": "登录失效已暂停",
    "captcha": "触发平台验证码已暂停",
    "interrupted": "异常中断",
    "browser_error": "浏览器不可用已暂停",
    "completed": "已完成",
    "stopped": "用户停止",
}
IDENTITY_BATCH_SCOPE_LABELS = {
    "filters": "当前筛选结果",
    "grade": "按等级范围",
    "ids": "勾选线索",
    "all": "全部未删真实线索",
    "auto": "采集结束自动补全",
}
IDENTITY_BATCH_ACTIVE_STATUSES = ("queued", "running", "pausing", "stopping")
IDENTITY_BATCH_ITEM_FAILURE_CODES = (
    "not_public", "private", "deleted", "banned", "unavailable", "login_expired",
    "captcha", "identity_conflict", "parse_failed", "interrupted", "failed",
)
IDENTITY_BATCH_RETRYABLE_ITEM_CODES = tuple(
    code for code in IDENTITY_BATCH_ITEM_FAILURE_CODES if code not in DOUYIN_LOOKUP_AUTO_SKIP_CODES
)


def _identity_skip_reason(row: sqlite3.Row) -> str:
    """返回线索不能进入自动补全的原因；空字符串表示可补全。"""
    if str(row["deleted_at"] or ""):
        return "回收站线索"
    if str(row["platform"] or "douyin") != "douyin":
        return "非抖音线索（无需补全抖音号）"
    if str(row["data_mode"] or "") != "real":
        return "演示线索"
    if str(row["douyin_id_status"] or "") == "pending":
        return "正在补全中"
    existing_id = str(row["douyin_id"] or "")
    source = str(row["douyin_id_source"] or "")
    status = str(row["douyin_id_status"] or "")
    if existing_id:
        if source == "manual" or status == "manual":
            return "人工录入（已锁定）"
        return "已获取抖音号"
    code = str(row["douyin_id_lookup_result"] or "")
    if code == "private":
        return "已确认私密账号"
    if code == "deleted":
        return "已确认注销账号"
    return ""


def _identity_batch_scope_rows(
    conn: sqlite3.Connection,
    scope_type: str,
    scope_payload: Dict[str, Any],
    *,
    blind: bool = False,
) -> List[sqlite3.Row]:
    """按范围解析候选线索，统一按 A→B→C 等级优先、未查询优先、高分优先排序。"""
    scope_type = str(scope_type or "all").strip().lower()
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    only_province = bool(settings.get("only_target_province", True))
    prov_sql, prov_params = _province_scope_sql(settings, "l")
    clauses: List[str] = ["l.deleted_at = ''", "l.data_mode = 'real'", "l.platform = 'douyin'"]
    params: List[Any] = []

    if scope_type == "ids":
        raw_ids = scope_payload.get("ids") or []
        ids: List[int] = []
        for value in raw_ids if isinstance(raw_ids, (list, tuple)) else []:
            try:
                num = int(value)
            except (TypeError, ValueError):
                continue
            if num > 0 and num not in ids:
                ids.append(num)
        if not ids:
            return []
        clauses.append("l.id IN (" + ",".join("?" for _ in ids) + ")")
        params.extend(ids)
    elif scope_type == "grade":
        raw_grade = str(scope_payload.get("grade") or "A,B,C")
        grades = [g.strip().upper() for g in raw_grade.split(",") if g.strip().upper() in ("S", "A", "B", "C")]
        if not grades:
            grades = ["A", "B", "C"]
        clauses.append("l.grade IN (" + ",".join("?" for _ in grades) + ")")
        params.extend(grades)
        if only_province:
            clauses.append(prov_sql)
            params.extend(prov_params)
    elif scope_type == "filters":
        f = scope_payload.get("filters")
        if not isinstance(f, dict):
            f = scope_payload if isinstance(scope_payload, dict) else {}
        # 回收站或非抖音平台筛选结果中不包含可补全的在库抖音线索，严格返回空集与列表一致
        if _truthy(f.get("deleted")):
            return []
        raw_plat = str(f.get("platform") or "").strip().lower()
        if raw_plat and raw_plat != "douyin":
            return []
        raw_q = str(f.get("q") or f.get("query") or "").strip()
        raw_douyin_id = str(f.get("douyin_id") or "").strip()
        if _truthy(f.get("exact_douyin_id")) and raw_q and not raw_douyin_id:
            raw_douyin_id = raw_q
            raw_q = ""
        min_score = f.get("min_score")
        if min_score in ("", None):
            min_score = None
        else:
            try:
                min_score = int(min_score)
            except (TypeError, ValueError):
                min_score = None
        max_score = f.get("max_score")
        if max_score in ("", None):
            max_score = None
        else:
            try:
                max_score = int(max_score)
            except (TypeError, ValueError):
                max_score = None
        raw_tid = f.get("task_id") or None
        raw_tscope = f.get("task_scope") if raw_tid else None
        where_f, params_f = _lead_filters(
            query=raw_q or None,
            grade=f.get("grade") or None,
            status=f.get("status") or None,
            region=f.get("region") or None,
            keyword=f.get("keyword") or None,
            has_contact=f.get("has_contact") if f.get("has_contact") in ("1", "0", 1, 0, True, False) else None,
            data_mode=f.get("data_mode") if f.get("data_mode") in VALID_MODES else None,
            platform="douyin",
            min_score=min_score,
            max_score=max_score,
            persona=f.get("persona") or None,
            need_type=f.get("need_type") or None,
            year_tag=f.get("year_tag") or None,
            ip_province=province if only_province else None,
            xhs_text_fallback=bool(settings.get("xhs_allow_text_region_fallback", True)),
            hide_noise=f.get("hide_noise") if f.get("hide_noise") in ("1", "true", True, 1) else None,
            hide_creator=f.get("hide_creator") if f.get("hide_creator") in ("1", "true", True, 1) else None,
            due_follow=f.get("due_follow") if f.get("due_follow") in ("1", "true", True, 1) else None,
            deleted=None,
            annotation=f.get("annotation") if f.get("annotation") in ("annotated", "unannotated") else None,
            annotation_label=f.get("annotation_label") or None,
            douyin_id_status=f.get("douyin_id_status") or None,
            douyin_id=raw_douyin_id or None,
            task_id=raw_tid,
            task_scope=raw_tscope,
            export_status=f.get("export_status") or None,
            school_fit=f.get("school_fit") or None,
            matched_major=f.get("matched_major") or None,
            hide_mismatch=f.get("hide_mismatch") if f.get("hide_mismatch") in ("1", "true", True, 1) else None,
            dm_status=f.get("dm_status") or None,
            hide_dm_restricted=f.get("hide_dm_restricted") if f.get("hide_dm_restricted") in ("1", "true", True, 1) else None,
            active_days=f.get("active_days") or None,
            blind=blind,
        )
        clauses.append(where_f)
        params.extend(params_f)
    else:  # all / auto
        if only_province:
            clauses.append(prov_sql)
            params.extend(prov_params)

    order = (
        "CASE l.grade WHEN 'S' THEN 0 WHEN 'A' THEN 1 WHEN 'B' THEN 2 WHEN 'C' THEN 3 ELSE 4 END, "
        "CASE WHEN l.douyin_id_checked_at = '' THEN 0 ELSE 1 END, "
        "l.score DESC, l.id ASC"
    )
    rows = conn.execute(f"SELECT l.* FROM leads l WHERE {' AND '.join(clauses)} ORDER BY {order} LIMIT 5000", params).fetchall()
    return rows


def _identity_batch_scope_signature(scope_type: str, rows: List[sqlite3.Row]) -> str:
    """范围签名：绑定范围类型、候选线索及跳过原因；执行前不一致必须重新预览。"""
    parts = [f"scope={scope_type}"]
    for row in rows:
        parts.append(f"{int(row['id'])}:{_identity_skip_reason(row)}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


def preview_identity_batch(
    conn: sqlite3.Connection,
    payload: Dict[str, Any],
    *,
    blind: Optional[Any] = None,
) -> Dict[str, Any]:
    """预览批量补全范围的可补全/自动跳过数量，不创建任务、不访问网络。"""
    if not isinstance(payload, dict):
        raise ServiceError("请求参数格式错误")
    is_blind = _truthy(blind if blind is not None else payload.get("blind"))
    scope_type = str(payload.get("scope_type") or "filters").strip().lower()
    if scope_type not in ("filters", "grade", "ids", "all"):
        raise ServiceError("不支持的批量补全范围")
    if is_blind and scope_type == "grade":
        raise ServiceError("盲标模式下禁止按自动等级范围批量补全，请按当前筛选或勾选范围执行")
    if scope_type == "ids" and not (payload.get("ids") or []):
        empty = {
            "scope_type": scope_type, "scope_label": IDENTITY_BATCH_SCOPE_LABELS.get(scope_type, scope_type),
            "total_candidates": 0, "eligible": 0, "skipped": 0, "skip_reasons": {},
            "preview_signature": _identity_batch_scope_signature(scope_type, []),
        }
        if is_blind:
            empty["blind"] = True
        else:
            empty["grade_counts"] = {}
            empty["priority"] = "A → B → C"
        return empty
    rows = _identity_batch_scope_rows(conn, scope_type, payload, blind=is_blind)
    eligible = 0
    skip_reasons: Dict[str, int] = {}
    grade_counts = {"A": 0, "B": 0, "C": 0}
    s_count = 0
    for row in rows:
        reason = _identity_skip_reason(row)
        if reason:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
            continue
        eligible += 1
        grade = str(row["grade"] or "")
        if grade == "S":
            s_count += 1
        elif grade in grade_counts:
            grade_counts[grade] += 1
    if s_count > 0:
        grade_counts = {"S": s_count, **grade_counts}
    result = {
        "scope_type": scope_type,
        "scope_label": IDENTITY_BATCH_SCOPE_LABELS.get(scope_type, scope_type),
        "total_candidates": len(rows),
        "eligible": eligible,
        "skipped": len(rows) - eligible,
        "skip_reasons": skip_reasons,
        "preview_signature": _identity_batch_scope_signature(scope_type, rows),
    }
    if is_blind:
        result["blind"] = True
    else:
        result["grade_counts"] = grade_counts
        result["priority"] = "S → A → B → C"
    return result


def create_identity_batch_job(
    conn: sqlite3.Connection,
    payload: Dict[str, Any],
    *,
    mode: str = "manual",
    source_task_id: Optional[int] = None,
    blind: Optional[Any] = None,
) -> Dict[str, Any]:
    """创建批量补全任务并入队。自动跳过已获取、人工录入、确认私密及注销账号。"""
    if not isinstance(payload, dict):
        raise ServiceError("请求参数格式错误")
    is_blind = _truthy(blind if blind is not None else payload.get("blind"))
    scope_type = str(payload.get("scope_type") or "filters").strip().lower()
    if scope_type not in ("filters", "grade", "ids", "all", "auto"):
        raise ServiceError("不支持的批量补全范围")
    if is_blind and scope_type == "grade":
        raise ServiceError("盲标模式下禁止按自动等级范围批量补全，请按当前筛选或勾选范围执行")
    # 仅采集器内部调用可指定自动模式，HTTP 请求体无权切换创建方式。
    source_mode = mode
    if mode == "manual":
        if scope_type == "auto" or str(payload.get("mode", "manual")).strip().lower() != "manual":
            raise ServiceError("自动补全只能由采集任务触发")
        preview_sig = payload.get("preview_signature")
        if not isinstance(preview_sig, str) or not preview_sig.strip():
            raise ServiceError("请先预览范围，再创建批量补全任务")
    elif mode != "auto":
        raise ServiceError("不支持的批量任务创建方式")
    if source_mode == "auto":
        scope_type = "auto"
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")

    stored_payload: Dict[str, Any] = {}
    if scope_type == "filters":
        f = payload.get("filters") if isinstance(payload.get("filters"), dict) else {}
        if _truthy(f.get("deleted")):
            raise ServiceError("回收站中的线索不支持批量补全，请先恢复到线索池")
        raw_plat = str(f.get("platform") or "").strip().lower()
        if raw_plat and raw_plat != "douyin":
            raise ServiceError("当前筛选仅包含非抖音平台线索，无法发起抖音号批量补全")
        stored_payload["filters"] = {k: v for k, v in f.items() if v not in (None, "")}
    elif scope_type == "grade":
        stored_payload["grade"] = str(payload.get("grade") or "A,B,C")
    elif scope_type == "ids":
        raw_ids = payload.get("ids") if isinstance(payload.get("ids"), (list, tuple)) else []
        stored_payload["ids"] = [int(x) for x in raw_ids if str(x).isdigit()]
        if not stored_payload["ids"]:
            raise ServiceError("请先勾选需要补全的线索")
    rows = _identity_batch_scope_rows(
        conn, scope_type, payload if scope_type in ("filters", "grade", "ids") else {}, blind=is_blind,
    )
    if not rows:
        raise ServiceError("当前范围内没有符合条件的真实线索")
    if mode == "manual" and preview_sig != _identity_batch_scope_signature(scope_type, rows):
        raise ServiceError("预览范围与当前提交范围不一致（筛选或勾选可能已变化），请重新预览后再执行")
    prepared: List[tuple[sqlite3.Row, str]] = []
    for row in rows:
        prepared.append((row, _identity_skip_reason(row)))
    if not any(not reason for _, reason in prepared):
        raise ServiceError("没有可补全的线索：已获取、人工录入、已确认私密/注销账号会自动跳过")
    now_ts = _now()
    total = len(prepared)
    eligible = sum(1 for _, reason in prepared if not reason)
    message = f"已创建批量补全任务：可补全 {eligible} 条，自动跳过 {total - eligible} 条（A 类优先）"
    cursor = conn.execute(
        "INSERT INTO identity_batch_jobs(mode, scope_type, scope_json, status, pause_reason, message, "
        "source_task_id, created_at, updated_at) VALUES (?, ?, ?, 'queued', '', ?, ?, ?, ?)",
        (
            source_mode, scope_type, _dumps(stored_payload), message,
            int(source_task_id) if source_task_id else None, now_ts, now_ts,
        ),
    )
    job_id = int(cursor.lastrowid)
    item_rows = []
    for position, (row, reason) in enumerate(prepared, start=1):
        item_status = "skipped" if reason else "pending"
        item_rows.append((
            job_id, int(row["id"]), position, str(row["grade"] or ""), item_status,
            reason, now_ts, now_ts if reason else "",
        ))
    conn.executemany(
        "INSERT INTO identity_batch_items(job_id, lead_id, position, grade, status, error, updated_at, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        item_rows,
    )
    return get_identity_batch_job(conn, job_id, blind=is_blind)


def _require_identity_batch_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    try:
        normalized = int(job_id)
    except (TypeError, ValueError):
        raise ServiceError("批量任务 ID 必须是整数")
    row = conn.execute("SELECT * FROM identity_batch_jobs WHERE id = ?", (normalized,)).fetchone()
    if not row:
        raise ServiceError("批量补全任务不存在")
    return row


def _identity_batch_summary(conn: sqlite3.Connection, job_id: int) -> Dict[str, Any]:
    counts: Dict[str, int] = {}
    for row in conn.execute(
        "SELECT status, COUNT(*) AS c FROM identity_batch_items WHERE job_id = ? GROUP BY status",
        (int(job_id),),
    ):
        counts[str(row["status"])] = int(row["c"] or 0)
    total = sum(counts.values())
    skipped = counts.get("skipped", 0)
    eligible = max(0, total - skipped)
    processed = sum(
        count for status, count in counts.items() if status not in ("pending", "running", "skipped")
    )
    failed_total = sum(counts.get(code, 0) for code in IDENTITY_BATCH_ITEM_FAILURE_CODES)
    retryable = sum(counts.get(code, 0) for code in IDENTITY_BATCH_RETRYABLE_ITEM_CODES)
    grade_counts = {"A": 0, "B": 0, "C": 0}
    s_count = 0
    for row in conn.execute(
        "SELECT grade, COUNT(*) AS c FROM identity_batch_items WHERE job_id = ? AND status != 'skipped' GROUP BY grade",
        (int(job_id),),
    ):
        grade_key = str(row["grade"] or "")
        if grade_key == "S":
            s_count += int(row["c"] or 0)
        elif grade_key in grade_counts:
            grade_counts[grade_key] = int(row["c"] or 0)
    if s_count > 0:
        grade_counts = {"S": s_count, **grade_counts}
    result_breakdown = [
        {
            "code": code,
            "label": DOUYIN_LOOKUP_RESULT_LABELS.get(code, code),
            "count": counts.get(code, 0),
        }
        for code in DOUYIN_LOOKUP_RESULT_ORDER
        if counts.get(code, 0) > 0
    ]
    progress_pct = round((processed / eligible) * 100, 1) if eligible else 100.0
    return {
        "total": total,
        "eligible": eligible,
        "processed": processed,
        "pending": counts.get("pending", 0),
        "running": counts.get("running", 0),
        "skipped": skipped,
        "succeeded": counts.get("ok", 0),
        "not_public": counts.get("not_public", 0),
        "private": counts.get("private", 0),
        "deleted": counts.get("deleted", 0),
        "banned": counts.get("banned", 0),
        "unavailable": counts.get("unavailable", 0),
        "login_expired": counts.get("login_expired", 0),
        "captcha": counts.get("captcha", 0),
        "identity_conflict": counts.get("identity_conflict", 0),
        "parse_failed": counts.get("parse_failed", 0),
        "failed": counts.get("failed", 0),
        "interrupted": counts.get("interrupted", 0),
        "failed_total": failed_total,
        "retryable": retryable,
        "progress_pct": min(100.0, progress_pct),
        "grade_counts": grade_counts,
        "counts": counts,
        "result_breakdown": result_breakdown,
    }


def _serialize_identity_batch_job(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    include_items: bool = False,
    items_limit: int = 80,
    blind: bool = False,
) -> Dict[str, Any]:
    status = str(row["status"] or "queued")
    pause_reason = str(row["pause_reason"] or "")
    summary = _identity_batch_summary(conn, int(row["id"]))
    job_message = str(row["message"] or "")
    job_scope = _parse_json(row["scope_json"], {})
    scope_label = IDENTITY_BATCH_SCOPE_LABELS.get(str(row["scope_type"] or ""), str(row["scope_type"] or ""))
    item = {
        "id": int(row["id"]),
        "mode": str(row["mode"] or "manual"),
        "scope_type": str(row["scope_type"] or ""),
        "scope_label": scope_label,
        "scope": job_scope,
        "status": status,
        "status_label": IDENTITY_BATCH_STATUS_LABELS.get(status, status),
        "pause_reason": pause_reason,
        "pause_reason_label": IDENTITY_BATCH_PAUSE_LABELS.get(pause_reason, pause_reason),
        "message": job_message,
        "current_lead_id": int(row["current_lead_id"]) if row["current_lead_id"] else None,
        "current_nickname": str(row["current_nickname"] or ""),
        "pid": int(row["pid"]) if row["pid"] else None,
        "source_task_id": int(row["source_task_id"]) if row["source_task_id"] else None,
        "created_at": str(row["created_at"] or ""),
        "started_at": str(row["started_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
        "finished_at": str(row["finished_at"] or ""),
        "summary": summary,
        "can_pause": status in ("queued", "running"),
        "can_resume": status in ("paused", "stopped", "interrupted") and (
            summary["pending"] + summary["running"]
            + int(summary.get("captcha", 0)) + int(summary.get("login_expired", 0))
        ) > 0,
        "can_stop": status in ("queued", "running", "pausing", "paused"),
        "can_retry": status not in ("queued", "running", "pausing", "stopping") and summary["retryable"] > 0,
    }
    if include_items:
        limit = max(1, min(300, int(items_limit)))
        blind_order = "i.lead_id ASC" if blind else "i.position ASC"
        item_rows = conn.execute(
            "SELECT i.*, l.nickname, l.ip_location, l.grade AS lead_grade "
            "FROM identity_batch_items i LEFT JOIN leads l ON l.id = i.lead_id "
            "WHERE i.job_id = ? "
            "ORDER BY CASE WHEN i.status IN ('failed','not_public','private','deleted','banned','unavailable',"
            "'login_expired','captcha','identity_conflict','parse_failed','interrupted') THEN 0 ELSE 1 END, "
            f"{blind_order} LIMIT ?",
            (int(row["id"]), limit),
        ).fetchall()
        items = []
        for r in item_rows:
            d = dict(r)
            d["status_label"] = DOUYIN_LOOKUP_RESULT_LABELS.get(str(d.get("status") or ""), str(d.get("status") or ""))
            if d.get("status") == "pending":
                d["status_label"] = "待补全"
            elif d.get("status") == "running":
                d["status_label"] = "补全中"
            elif d.get("status") == "skipped":
                d["status_label"] = "已跳过"
            items.append(d)
        item["items"] = items
    return mask_identity_batch_payload(item) if blind else item


def mask_identity_batch_payload(job: Dict[str, Any]) -> Dict[str, Any]:
    """历史、进度和控制接口共用同一盲标视图。范围原文包含任意嵌套筛选，不对外回传。"""
    hidden = {
        "grade", "lead_grade", "grade_counts", "grades", "position", "priority",
        "score", "min_score", "max_score", "sort", "persona", "need_type",
        "year_tag", "hide_noise", "hide_creator", "signals", "scope_json",
    }

    def clean(value: Any) -> Any:
        if isinstance(value, list):
            return [clean(entry) for entry in value]
        if not isinstance(value, dict):
            return value
        out = {key: clean(val) for key, val in value.items() if key not in hidden and key != "scope"}
        if "scope" in value:
            out["scope"] = {}
        if out.get("scope_type") == "grade":
            out.update(scope_type="hidden", scope_label="批量补全范围")
        if "message" in out:
            out["message"] = str(out["message"] or "").replace("（优先 A 类）", "").replace(
                "（A 类优先）", "").replace("A 类优先", "按顺序优先")
        return out

    result = clean(job)
    result["blind"] = True
    if isinstance(result.get("items"), list):
        result["items"].sort(key=lambda row: int(row.get("lead_id") or 0))
    return result


def get_identity_batch_job(
    conn: sqlite3.Connection, job_id: int, include_items: bool = True, *, blind: bool = False,
) -> Dict[str, Any]:
    row = _require_identity_batch_job(conn, job_id)
    return _serialize_identity_batch_job(conn, row, include_items=include_items, blind=blind)


def list_identity_batch_jobs(conn: sqlite3.Connection, limit: int = 10, *, blind: bool = False) -> Dict[str, Any]:
    limit = max(1, min(50, int(limit or 10)))
    rows = conn.execute("SELECT * FROM identity_batch_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    jobs = [_serialize_identity_batch_job(conn, row, include_items=False, blind=blind) for row in rows]
    active_row = conn.execute(
        "SELECT * FROM identity_batch_jobs WHERE status IN ('queued','running','pausing','stopping') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    latest_row = conn.execute("SELECT * FROM identity_batch_jobs ORDER BY id DESC LIMIT 1").fetchone()
    paused_row = conn.execute(
        "SELECT * FROM identity_batch_jobs WHERE status IN ('paused','stopped','interrupted') AND id != COALESCE(?, 0) "
        "ORDER BY id DESC LIMIT 1",
        (active_row["id"] if active_row else None,),
    ).fetchone()
    return {
        "active_job": _serialize_identity_batch_job(conn, active_row, include_items=False, blind=blind) if active_row else None,
        "latest_job": _serialize_identity_batch_job(conn, latest_row, include_items=False, blind=blind) if latest_row else None,
        "resumable_job": _serialize_identity_batch_job(conn, paused_row, include_items=False, blind=blind) if paused_row else None,
        "jobs": jobs,
    }


def get_active_identity_batch_job(conn: sqlite3.Connection, *, blind: bool = False) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM identity_batch_jobs WHERE status IN ('queued','running','pausing','stopping') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return _serialize_identity_batch_job(conn, row, include_items=False, blind=blind) if row else None


def claim_next_identity_batch_item(conn: sqlite3.Connection, job_id: int, pid: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """领取下一条待补全线索：事务内跳过失效/已完成线索并标记 pending。无待办返回 None。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    job = _require_identity_batch_job(conn, job_id)
    if str(job["status"] or "") not in ("queued", "running"):
        return None
    while True:
        item = conn.execute(
            "SELECT * FROM identity_batch_items WHERE job_id = ? AND status = 'pending' ORDER BY position ASC, id ASC LIMIT 1",
            (int(job_id),),
        ).fetchone()
        if not item:
            return None
        now_ts = _now()
        try:
            lead = _require_lead_row(conn, int(item["lead_id"]))
            reason = _identity_skip_reason(lead)
        except ServiceError as exc:
            reason = str(exc)
            lead = None
        if reason:
            conn.execute(
                "UPDATE identity_batch_items SET status = 'skipped', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (reason, now_ts, now_ts, int(item["id"])),
            )
            continue
        try:
            target = mark_identity_lookup_pending(conn, int(lead["id"]))
        except ServiceError as exc:
            conn.execute(
                "UPDATE identity_batch_items SET status = 'skipped', error = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (str(exc), now_ts, now_ts, int(item["id"])),
            )
            continue
        expected_version = int(target.get("lookup_version") or 0)
        # 每次领取推进任务执行轮次：旧轮次的迟到响应因 run_version / claim_version 不一致被丢弃
        run_version = int(job["run_version"] or 0) + 1
        conn.execute(
            "UPDATE identity_batch_jobs SET status = 'running', run_version = ?, pid = COALESCE(?, pid), "
            "current_lead_id = ?, current_nickname = ?, message = ?, "
            "started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END, updated_at = ?, finished_at = '' "
            "WHERE id = ?",
            (
                run_version, int(pid) if pid else None, int(target["lead_id"]), target["nickname"],
                f"正在补全：#{int(target['lead_id'])} {target['nickname']}（优先 A 类）",
                now_ts, now_ts, int(job_id),
            ),
        )
        conn.execute(
            "UPDATE identity_batch_items SET status = 'running', attempts = attempts + 1, error = '', "
            "run_version = ?, claim_version = ?, updated_at = ?, finished_at = '' WHERE id = ?",
            (run_version, expected_version, now_ts, int(item["id"])),
        )
        return {
            "job_id": int(job_id),
            "item_id": int(item["id"]),
            "lead_id": int(target["lead_id"]),
            "position": int(item["position"]),
            "target": target,
            "expected_version": expected_version,
            "run_version": run_version,
        }


def _stale_identity_batch_result(lead_id: int, error: str) -> Dict[str, Any]:
    return {
        "ok": False, "skipped": True, "stale": True, "result": "stale",
        "lead_id": int(lead_id), "item_status": "stale", "error": error,
    }


def complete_identity_batch_item(
    conn: sqlite3.Connection,
    job_id: int,
    item_id: int,
    lead_id: int,
    *,
    expected_version: int,
    run_version: Optional[int] = None,
    douyin_id: str = "",
    douyin_uid: str = "",
    sec_uid: str = "",
    source: str = "profile_api",
    error: str = "",
    actual_profile_url: str = "",
    dom_only: bool = False,
    result_code: str = "failed",
    dm_status: str = "",
    dm_status_note: str = "",
) -> Dict[str, Any]:
    """写入单条补全结果并同步批量明细状态。失败绝不写入任何身份字段。
    执行轮次/领取版本校验：旧轮次迟到响应不得覆盖新一轮明细、当前线索与进度。
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    job_row = _require_identity_batch_job(conn, int(job_id))
    item_row = conn.execute(
        "SELECT * FROM identity_batch_items WHERE id = ? AND job_id = ?",
        (int(item_id), int(job_id)),
    ).fetchone()
    current_run = int(job_row["run_version"] or 0)
    if not item_row or str(item_row["status"] or "") != "running":
        return _stale_identity_batch_result(lead_id, "该线索已不在当前处理中，已丢弃迟到结果")
    item_run = int(item_row["run_version"] or 0)
    if run_version is not None and int(run_version) != item_run:
        return _stale_identity_batch_result(lead_id, "任务已进入新一轮执行，已丢弃旧轮次迟到结果")
    if current_run != item_run:
        return _stale_identity_batch_result(lead_id, "任务已进入新一轮执行，已丢弃旧轮次迟到结果")
    if int(item_row["lead_id"]) != int(lead_id):
        return _stale_identity_batch_result(lead_id, "批量明细与线索不匹配，已丢弃迟到结果")
    if expected_version is not None and int(expected_version) != int(item_row["claim_version"] or 0):
        return _stale_identity_batch_result(lead_id, "该线索已被新一轮任务重新领取，已丢弃旧轮次迟到结果")
    if str(job_row["status"] or "") not in ("running", "pausing", "stopping"):
        return _stale_identity_batch_result(lead_id, "任务当前不在执行中，已丢弃迟到结果")

    res = apply_identity_lookup_result(
        conn, int(lead_id),
        douyin_id=douyin_id, douyin_uid=douyin_uid, sec_uid=sec_uid,
        source=source, error=error, expected_version=int(expected_version),
        actual_profile_url=actual_profile_url, dom_only=dom_only,
        result_code=result_code,
        dm_status=dm_status, dm_status_note=dm_status_note,
    )
    now_ts = _now()
    if res.get("ok"):
        item_status = "ok"
    elif res.get("stale") or res.get("manual_protected") or res.get("skipped"):
        item_status = "skipped"
    else:
        code = str(res.get("result") or result_code or "failed")
        item_status = code if code in IDENTITY_BATCH_ITEM_FAILURE_CODES else "failed"
    err_text = str(res.get("error") or error or "")
    lead_row = conn.execute("SELECT douyin_id, douyin_id_lookup_result FROM leads WHERE id = ?", (int(lead_id),)).fetchone()
    final_did = str(res.get("douyin_id") or (lead_row["douyin_id"] if lead_row else "") or "")
    item_update = conn.execute(
        "UPDATE identity_batch_items SET status = ?, douyin_id = ?, error = ?, updated_at = ?, finished_at = ? "
        "WHERE id = ? AND job_id = ? AND status = 'running' AND run_version = ? AND claim_version = ?",
        (
            item_status, final_did, err_text[:500], now_ts, now_ts,
            int(item_id), int(job_id), item_run, int(item_row["claim_version"] or 0),
        ),
    )
    job_update = conn.execute(
        "UPDATE identity_batch_jobs SET current_lead_id = NULL, current_nickname = '', updated_at = ?, message = ? "
        "WHERE id = ? AND run_version = ?",
        (now_ts, f"最近结果：#{int(lead_id)} {DOUYIN_LOOKUP_RESULT_LABELS.get(item_status, item_status)}", int(job_id), item_run),
    )
    if item_update.rowcount == 0 or job_update.rowcount == 0:
        return _stale_identity_batch_result(lead_id, "任务已进入新一轮执行，已丢弃旧轮次迟到结果")
    res = dict(res)
    res["item_status"] = item_status
    res["douyin_id"] = final_did
    return res


def finalize_identity_batch_pause(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    reason: str = "user",
    message: str = "",
) -> Dict[str, Any]:
    """暂停任务并释放浏览器：复位在途项为待补全，恢复失效 pending 线索。"""
    job = _require_identity_batch_job(conn, job_id)
    recover_interrupted_identity_lookups(conn, job_id=job_id)
    now_ts = _now()
    conn.execute(
        "UPDATE identity_batch_items SET status = 'pending', error = '', updated_at = ?, finished_at = '' "
        "WHERE job_id = ? AND status = 'running'",
        (now_ts, int(job_id)),
    )
    reason_code = reason if reason in IDENTITY_BATCH_PAUSE_LABELS else "user"
    final_message = message or (
        "批量补全已暂停，可点击继续从断点恢复"
        if reason_code == "user" else
        f"{IDENTITY_BATCH_PAUSE_LABELS.get(reason_code, '已暂停')}：{job['message'] or '请在处理后继续'}"
    )
    conn.execute(
        "UPDATE identity_batch_jobs SET status = 'paused', pause_reason = ?, message = ?, "
        "current_lead_id = NULL, current_nickname = '', pid = NULL, updated_at = ?, finished_at = '' WHERE id = ?",
        (reason_code, final_message, now_ts, int(job_id)),
    )
    return get_identity_batch_job(conn, int(job_id))


def finalize_identity_batch_stop(conn: sqlite3.Connection, job_id: int) -> Dict[str, Any]:
    """停止任务并保留断点：复位在途项为待补全，可稍后继续。"""
    _require_identity_batch_job(conn, job_id)
    recover_interrupted_identity_lookups(conn, job_id=job_id)
    now_ts = _now()
    conn.execute(
        "UPDATE identity_batch_items SET status = 'pending', error = '', updated_at = ?, finished_at = '' "
        "WHERE job_id = ? AND status = 'running'",
        (now_ts, int(job_id)),
    )
    conn.execute(
        "UPDATE identity_batch_jobs SET status = 'stopped', pause_reason = 'stopped', "
        "message = '已停止并保留断点，可点击继续断点续跑', current_lead_id = NULL, current_nickname = '', "
        "pid = NULL, updated_at = ?, finished_at = ? WHERE id = ?",
        (now_ts, now_ts, int(job_id)),
    )
    return get_identity_batch_job(conn, int(job_id))


def finalize_identity_batch_completed(conn: sqlite3.Connection, job_id: int) -> Dict[str, Any]:
    job = _require_identity_batch_job(conn, job_id)
    summary = _identity_batch_summary(conn, int(job_id))
    if summary["pending"] or summary["running"]:
        return get_identity_batch_job(conn, int(job_id))
    now_ts = _now()
    message = (
        f"补全完成：成功 {summary['succeeded']}，未公开 {summary['not_public']}，"
        f"私密 {summary['private']}，注销 {summary['deleted']}，其余异常 {summary['failed_total'] - summary['not_public']}，"
        f"自动跳过 {summary['skipped']}"
    )
    conn.execute(
        "UPDATE identity_batch_jobs SET status = 'completed', pause_reason = 'completed', message = ?, "
        "current_lead_id = NULL, current_nickname = '', pid = NULL, updated_at = ?, finished_at = ? WHERE id = ?",
        (message, now_ts, now_ts, int(job_id)),
    )
    return get_identity_batch_job(conn, int(job_id))


def resume_identity_batch_job(conn: sqlite3.Connection, job_id: int) -> Dict[str, Any]:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    job = _require_identity_batch_job(conn, job_id)
    status = str(job["status"] or "")
    if status in ("running", "queued", "pausing", "stopping"):
        raise ServiceError("批量补全任务正在运行中")
    if status == "completed":
        summary = _identity_batch_summary(conn, int(job_id))
        if not summary["retryable"]:
            raise ServiceError("批量补全任务已完成，没有待继续的线索")
    now_ts = _now()
    # 验证码/登录失效导致暂停的当前线索必须重新入队，继续后从当前未成功线索恢复，禁止直接跳过
    conn.execute(
        "UPDATE identity_batch_items SET status = 'pending', error = '', updated_at = ?, finished_at = '' "
        "WHERE job_id = ? AND status IN ('running', 'captcha', 'login_expired')",
        (now_ts, int(job_id)),
    )
    conn.execute(
        "UPDATE identity_batch_jobs SET status = 'queued', run_version = run_version + 1, pause_reason = '', message = '已恢复，准备从断点继续…', "
        "current_lead_id = NULL, current_nickname = '', pid = NULL, updated_at = ?, finished_at = '' WHERE id = ?",
        (now_ts, int(job_id)),
    )
    return get_identity_batch_job(conn, int(job_id))


def retry_failed_identity_batch_job(conn: sqlite3.Connection, job_id: int) -> Dict[str, Any]:
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    job = _require_identity_batch_job(conn, job_id)
    if str(job["status"] or "") in ("queued", "running", "pausing", "stopping"):
        raise ServiceError("请先暂停或等待批量补全任务结束后再重试失败项")
    marks = ",".join("?" for _ in IDENTITY_BATCH_RETRYABLE_ITEM_CODES)
    cur = conn.execute(
        f"UPDATE identity_batch_items SET status = 'pending', error = '', updated_at = ?, finished_at = '' "
        f"WHERE job_id = ? AND status IN ({marks})",
        [_now(), int(job_id)] + list(IDENTITY_BATCH_RETRYABLE_ITEM_CODES),
    )
    if cur.rowcount <= 0:
        raise ServiceError("当前没有可重试的失败项（已确认私密/注销及已成功项不会重试）")
    now_ts = _now()
    conn.execute(
        "UPDATE identity_batch_jobs SET status = 'queued', run_version = run_version + 1, pause_reason = '', message = ?, "
        "current_lead_id = NULL, current_nickname = '', pid = NULL, updated_at = ?, finished_at = '' WHERE id = ?",
        (f"已重新排队 {cur.rowcount} 条失败项，准备重试…", now_ts, int(job_id)),
    )
    return get_identity_batch_job(conn, int(job_id))


def recover_interrupted_batches(conn: sqlite3.Connection) -> int:
    """服务异常退出后恢复批量补全任务：保留断点并置为已中断，防止孤儿进程写入。"""
    rows = conn.execute(
        "SELECT id FROM identity_batch_jobs WHERE status IN ('queued','running','pausing','stopping')"
    ).fetchall()
    if not rows:
        return 0
    now_ts = _now()
    for row in rows:
        job_id = int(row["id"])
        conn.execute(
            "UPDATE identity_batch_items SET status = 'pending', error = '', updated_at = ?, finished_at = '' "
            "WHERE job_id = ? AND status = 'running'",
            (now_ts, job_id),
        )
        conn.execute(
            "UPDATE identity_batch_jobs SET status = 'paused', pause_reason = 'interrupted', "
            "message = '服务重启导致批量补全中断，已保留断点，可点击继续断点续跑', "
            "current_lead_id = NULL, current_nickname = '', pid = NULL, updated_at = ?, finished_at = '' WHERE id = ?",
            (now_ts, job_id),
        )
    recover_interrupted_identity_lookups(conn)
    return len(rows)


def create_auto_identity_batch_job(
    conn: sqlite3.Connection,
    source_task_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """采集结束后的自动补全入口：仅在开关开启且无进行中/暂停任务时入队。"""
    settings = db.get_settings(conn)
    if not settings.get("auto_complete_douyin_id"):
        return None
    existing = conn.execute(
        "SELECT id FROM identity_batch_jobs WHERE status IN ('queued','running','pausing','paused','stopping') "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if existing:
        return None
    preview = preview_identity_batch(conn, {"scope_type": "all"})
    if int(preview.get("eligible") or 0) <= 0:
        return None
    return create_identity_batch_job(
        conn, {"scope_type": "auto"}, mode="auto", source_task_id=source_task_id,
    )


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
    if cursor.rowcount > 0:
        conn.execute(f"DELETE FROM identity_batch_items WHERE lead_id IN ({marks})", clean_ids)
    return {"affected": cursor.rowcount}


def force_delete_leads(conn: sqlite3.Connection, ids: List[int]) -> Dict[str, int]:
    """经用户显式二次确认后，直接彻底删除指定线索（含真实/演示/活跃/回收站线索，级联清理证据与日志）。"""
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    marks = ",".join("?" for _ in clean_ids)
    cursor = conn.execute(f"DELETE FROM leads WHERE id IN ({marks})", clean_ids)
    if cursor.rowcount > 0:
        conn.execute(f"DELETE FROM identity_batch_items WHERE lead_id IN ({marks})", clean_ids)
    return {"affected": cursor.rowcount}


def empty_trash(conn: sqlite3.Connection) -> Dict[str, int]:
    """一键彻底清空回收站中的全部线索。"""
    rows = conn.execute("SELECT id FROM leads WHERE deleted_at != ''").fetchall()
    if not rows:
        return {"affected": 0}
    ids = [int(r["id"]) for r in rows]
    marks = ",".join("?" for _ in ids)
    cursor = conn.execute("DELETE FROM leads WHERE deleted_at != ''")
    conn.execute(f"DELETE FROM identity_batch_items WHERE lead_id IN ({marks})", ids)
    return {"affected": cursor.rowcount}


def set_leads_export_status(
    conn: sqlite3.Connection,
    ids: List[int],
    exported: bool,
    batch_label: str = "",
) -> Dict[str, int]:
    """人工标记或重置线索导出状态（不影响评分、跟进状态、人工标注与更新时间）。"""
    clean_ids = [int(i) for i in ids if str(i).isdigit()]
    if not clean_ids:
        return {"affected": 0}
    marks = ",".join("?" for _ in clean_ids)
    if exported:
        now = _now()
        label = _clean_text(batch_label, 120) or "人工标记已导出"
        cursor = conn.execute(
            f"UPDATE leads SET exported_at = ?, export_count = CASE WHEN export_count < 1 THEN 1 ELSE export_count END, "
            f"last_export_batch = ? WHERE id IN ({marks}) AND deleted_at = ''",
            [now, label] + clean_ids,
        )
    else:
        cursor = conn.execute(
            f"UPDATE leads SET exported_at = '', export_count = 0, last_export_batch = '' "
            f"WHERE id IN ({marks}) AND deleted_at = ''",
            clean_ids,
        )
    return {"affected": cursor.rowcount}


def mark_leads_exported(
    conn: sqlite3.Connection,
    lead_ids: List[int],
    batch_label: str = "",
) -> int:
    """导出完成后自动记录导出时间、次数与批次名称（不改动评分、跟进状态与标注）。"""
    clean_ids = [int(i) for i in lead_ids if str(i).isdigit()]
    if not clean_ids:
        return 0
    now = _now()
    label = _clean_text(batch_label, 120) or "线索导出"
    marks = ",".join("?" for _ in clean_ids)
    cursor = conn.execute(
        f"UPDATE leads SET exported_at = ?, export_count = export_count + 1, last_export_batch = ? "
        f"WHERE id IN ({marks}) AND deleted_at = ''",
        [now, label] + clean_ids,
    )
    return int(cursor.rowcount)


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
    if action == "force_delete":
        return force_delete_leads(conn, clean_ids)
    if action == "mark_exported":
        return set_leads_export_status(conn, clean_ids, True, str(value or ""))
    if action == "reset_exported":
        return set_leads_export_status(conn, clean_ids, False)
    if action == "set_exported":
        return set_leads_export_status(conn, clean_ids, bool(value))
    if action == "dm_status" and str(value or "").strip().lower() in VALID_DM_STATUSES:
        new_dm = str(value).strip().lower()
        dm_src = "" if new_dm == "unknown" else "manual"
        dm_note = "批量标记关私信/需互关" if new_dm == "restricted" else ("批量确认可私信" if new_dm == "open" else "")
        marks = ",".join("?" for _ in clean_ids)
        now = _now()
        cursor = conn.execute(
            f"UPDATE leads SET dm_status = ?, dm_status_source = ?, dm_status_note = ?, updated_at = ? "
            f"WHERE id IN ({marks}) AND deleted_at = ''",
            [new_dm, dm_src, dm_note, now] + clean_ids,
        )
        return {"affected": cursor.rowcount}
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
    if _truthy(filters.get("deleted")):
        raise ServiceError("回收站中的线索不支持导出，请先恢复到线索池后再导出")
    filters.pop("sort", None)
    filters.pop("page", None)
    filters.pop("page_size", None)
    is_blind = _truthy(filters.get("blind"))
    settings = db.get_settings(conn)
    where, params = _lead_filters(
        query=filters.get("query"), grade=filters.get("grade"), status=filters.get("status"),
        region=filters.get("region"), keyword=filters.get("keyword"), has_contact=filters.get("has_contact"),
        data_mode=filters.get("data_mode"), platform=filters.get("platform"), min_score=filters.get("min_score"),
        persona=filters.get("persona"), need_type=filters.get("need_type"), year_tag=filters.get("year_tag"),
        hide_noise=filters.get("hide_noise"), hide_creator=filters.get("hide_creator"),
        due_follow=filters.get("due_follow"),
        deleted=None,
        annotation=filters.get("annotation"), annotation_label=filters.get("annotation_label"),
        blind=is_blind,
        douyin_id_status=filters.get("douyin_id_status"),
        douyin_id=filters.get("douyin_id"),
        task_id=filters.get("task_id"),
        task_scope=filters.get("task_scope"),
        export_status=filters.get("export_status"),
        school_fit=filters.get("school_fit"),
        matched_major=filters.get("matched_major"),
        hide_mismatch=filters.get("hide_mismatch"),
        dm_status=filters.get("dm_status"),
        hide_dm_restricted=filters.get("hide_dm_restricted"),
        active_days=filters.get("active_days"),
        ip_province=(
            str(settings.get("province") or "湖南")
            if settings.get("only_target_province", True) else None
        ),
        xhs_text_fallback=bool(settings.get("xhs_allow_text_region_fallback", True)),
    )
    order_sql = (
        "l.id DESC"
        if is_blind
        else "l.score DESC, CASE WHEN l.last_active_at = '' THEN 1 ELSE 0 END ASC, l.last_active_at DESC, l.last_collected_at DESC"
    )
    rows = conn.execute(
        "SELECT l.*, "
        "(SELECT e.text FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_text, "
        "(SELECT e.video_url FROM evidences e WHERE e.lead_id = l.id ORDER BY e.captured_at DESC, e.id DESC LIMIT 1) AS latest_video_url "
        f"FROM leads l WHERE {where} ORDER BY {order_sql}",
        params,
    ).fetchall()
    return rows, settings


def _should_mark_exported(filters: Dict[str, Any], is_blind: bool) -> bool:
    raw = filters.get("mark_exported")
    if raw is None or raw == "":
        return not is_blind
    return _truthy(raw)


def preview_leads_export(conn: sqlite3.Connection, **filters: Any) -> Dict[str, Any]:
    """下载前预览导出范围：总人数、各等级人数、私信状态分布（区分确认可私信/未检测/关私信）与导出状态影响。"""
    is_blind = _truthy(filters.get("blind"))
    will_mark = _should_mark_exported(filters, is_blind)
    rows, settings = _export_rows(conn, dict(filters))
    grade_counts = {"S": 0, "A": 0, "B": 0, "C": 0}
    dm_counts = {"open": 0, "unknown": 0, "restricted": 0}
    platform_counts = {"douyin": 0, "xiaohongshu": 0}
    exported_counts = {"unexported": 0, "exported": 0}
    for row in rows:
        g = str(row["grade"] or "C")
        if g in grade_counts:
            grade_counts[g] += 1
        dm = str(row["dm_status"] or "unknown").strip().lower()
        if dm not in dm_counts:
            dm = "unknown"
        dm_counts[dm] += 1
        plat = str(row["platform"] or "douyin").strip().lower()
        platform_counts[plat] = platform_counts.get(plat, 0) + 1
        if str(row["exported_at"] or ""):
            exported_counts["exported"] += 1
        else:
            exported_counts["unexported"] += 1

    export_status_labels = {"unexported": "仅未导出", "exported": "仅已导出"}
    filter_tags: List[str] = []
    if not is_blind and filters.get("grade"):
        filter_tags.append(f"意向等级：{filters.get('grade')}")
    if filters.get("status") in STATUS_LABELS:
        filter_tags.append(f"跟进状态：{STATUS_LABELS[str(filters.get('status'))]}")
    if filters.get("export_status") in export_status_labels:
        filter_tags.append(export_status_labels[str(filters.get("export_status"))])
    if filters.get("platform") in PLATFORM_LABELS:
        filter_tags.append(f"来源平台：{PLATFORM_LABELS[str(filters.get('platform'))]}")
    if not is_blind and filters.get("school_fit"):
        sf = str(filters.get("school_fit"))
        filter_tags.append(f"本校适配：{'推荐重点跟进' if sf == 'recommended' else SCHOOL_FIT_LABELS.get(sf, sf)}")
    if not is_blind and filters.get("matched_major"):
        filter_tags.append(f"专业群：{filters.get('matched_major')}")
    if filters.get("dm_status") in DM_STATUS_LABELS:
        filter_tags.append(f"私信状态：{DM_STATUS_LABELS[str(filters.get('dm_status'))]}")
    if _truthy(filters.get("hide_dm_restricted")):
        filter_tags.append("排除关私信/受限")
    if not is_blind and _truthy(filters.get("hide_noise")):
        filter_tags.append("排除水评")
    if not is_blind and _truthy(filters.get("hide_creator")):
        filter_tags.append("排除机构号/创作者")
    if not is_blind and _truthy(filters.get("hide_mismatch")):
        filter_tags.append("排除排斥民办/慎跟")
    if filters.get("task_id"):
        scope_lbl = "含老线索新评论" if str(filters.get("task_scope") or "").lower() == "all" else "仅本次新增"
        filter_tags.append(f"采集批次：#{filters.get('task_id')}（{scope_lbl}）")
    if filters.get("query"):
        filter_tags.append(f"搜索：{filters.get('query')}")
    if filters.get("douyin_id"):
        filter_tags.append(f"精确抖音号：{filters.get('douyin_id')}")
    if _truthy(filters.get("due_follow")):
        filter_tags.append("待回访")
    if filters.get("active_days"):
        filter_tags.append(f"近 {filters.get('active_days')} 天活跃")

    only_ip = bool(settings.get("only_target_province", True))
    province = str(settings.get("province") or "湖南")
    result: Dict[str, Any] = {
        "total": len(rows),
        "blind": is_blind,
        "will_mark_exported": will_mark,
        "dm_counts": dm_counts,
        "platform_counts": platform_counts,
        "exported_counts": exported_counts,
        "filter_summary": filter_tags,
        "ip_scope": {"only_target_province": only_ip, "province": province},
    }
    if not is_blind:
        result["grade_counts"] = grade_counts
    return result


def _export_batch_meta(conn: sqlite3.Connection, filters: Dict[str, Any], fmt: str) -> Tuple[str, Optional[Dict[str, Any]], str]:
    raw_tid = filters.get("task_id")
    task_info: Optional[Dict[str, Any]] = None
    scope = "all" if str(filters.get("task_scope") or "").strip().lower() == "all" else "new"
    scope_label = "含老线索新评论" if scope == "all" else "仅本次新增"
    parts: List[str] = []
    if raw_tid not in (None, ""):
        try:
            tid = int(raw_tid)
        except (TypeError, ValueError):
            tid = 0
        if tid > 0:
            row = conn.execute("SELECT id, name, mode, created_at FROM tasks WHERE id = ?", (tid,)).fetchone()
            task_info = dict(row) if row else {"id": tid, "name": f"任务 #{tid}"}
            parts.append(f"任务#{tid}({scope_label})")
    exp_status = str(filters.get("export_status") or "").strip().lower()
    if exp_status == "unexported":
        parts.append("未导出")
    elif exp_status == "exported":
        parts.append("已导出")
    if not parts:
        parts.append("线索池")
    ts = datetime.now().astimezone().strftime("%m-%d %H:%M")
    return f"{ts} · {' / '.join(parts)} · {fmt}", task_info, scope_label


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


def _adapt_xhs_url(url: str, edition: str = "cn") -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    target_host = "www.rednote.com" if str(edition or "").strip().lower() == "global" else "www.xiaohongshu.com"
    return re.sub(
        r"^https?://(?:www\.)?(?:xiaohongshu\.com|rednote\.com)(?=/|$|\?)",
        f"https://{target_host}",
        raw,
        flags=re.IGNORECASE,
    )


def export_leads_csv(conn: sqlite3.Connection, **filters: Any) -> str:
    is_blind = _truthy(filters.get("blind"))
    should_mark = _should_mark_exported(filters, is_blind)
    batch_label, _task_info, _scope_label = _export_batch_meta(conn, filters, "CSV")
    rows, settings = _export_rows(conn, dict(filters))
    xhs_edition = str(settings.get("xhs_site_edition") or "cn")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    if is_blind:
        # 盲标模式：隐藏自动分级、评分、依据与画像列，保留线索ID以便复核对照
        writer.writerow([
            "线索ID", "昵称", "抖音号", "主页链接", "跟进状态", "下次回访",
            "IP属地", "评论提及地域", "意向院校地域",
            "手机号", "微信号", "QQ",
            "抖音号状态", "抖音号来源",
            "来源关键词", "代表评论", "评论视频/笔记",
            "首次发现", "最近采集", "真实活跃时间", "私信状态", "备注", "来源平台", "数据模式",
        ])
        for row in rows:
            item = _serialize_lead(row)
            contacts = item["contact"]
            is_xhs = item["platform"] == "xiaohongshu"
            purl = _adapt_xhs_url(item["profile_url"], xhs_edition) if is_xhs else item["profile_url"]
            vurl = _adapt_xhs_url(item.get("latest_video_url", ""), xhs_edition) if is_xhs else item.get("latest_video_url", "")
            writer.writerow([
                item["id"], item["nickname"], "—" if is_xhs else (item["douyin_id"] or DOUYIN_ID_MISSING_TEXT),
                purl or "未获取",
                STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""),
                item.get("ip_location", ""), item.get("mentioned_region", ""), item.get("college_region", ""),
                " / ".join(contacts.get("phones", [])), " / ".join(contacts.get("wechat", [])),
                " / ".join(contacts.get("qq", [])),
                "—" if is_xhs else item["douyin_id_status_label"], "—" if is_xhs else item["douyin_id_source_label"],
                item["source_keyword"], item.get("latest_text", ""), vurl,
                item["first_seen"], item.get("last_collected_at", ""), item.get("last_active_at") or "未知",
                item.get("dm_status_label", "未检测"),
                item["note"], item["platform_label"],
                MODE_LABELS.get(item["data_mode"], item["data_mode"]),
            ])
        if should_mark and rows:
            mark_leads_exported(conn, [int(r["id"]) for r in rows], batch_label)
        return "\ufeff" + output.getvalue()

    writer.writerow([
        "意向等级", "昵称", "抖音号", "主页链接", "意向分", "本校适配度", "匹配专业群", "跟进状态", "下次回访",
        "IP属地", "评论提及地域", "意向院校地域",
        "手机号", "微信号", "QQ",
        "抖音号状态", "抖音号来源",
        "来源关键词", "代表评论", "评论视频/笔记", "评分依据",
        "人群分类", "核心需求", "目标年份", "详细标签", "建议跟进策略",
        "首次发现", "最近采集", "真实活跃时间", "私信状态", "备注", "来源平台", "数据模式", "线索ID",
    ])
    for row in rows:
        item = _serialize_lead(row)
        contacts = item["contact"]
        is_xhs = item["platform"] == "xiaohongshu"
        purl = _adapt_xhs_url(item["profile_url"], xhs_edition) if is_xhs else item["profile_url"]
        vurl = _adapt_xhs_url(item.get("latest_video_url", ""), xhs_edition) if is_xhs else item.get("latest_video_url", "")
        writer.writerow([
            item["grade"], item["nickname"], "—" if is_xhs else (item["douyin_id"] or DOUYIN_ID_MISSING_TEXT),
            purl or "未获取", item["score"],
            item.get("school_fit_label", ""), " / ".join(item.get("matched_majors", [])),
            STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""),
            item.get("ip_location", ""), item.get("mentioned_region", ""), item.get("college_region", ""),
            " / ".join(contacts.get("phones", [])), " / ".join(contacts.get("wechat", [])),
            " / ".join(contacts.get("qq", [])),
            "—" if is_xhs else item["douyin_id_status_label"], "—" if is_xhs else item["douyin_id_source_label"],
            item["source_keyword"], item.get("latest_text", ""), vurl,
            "；".join(f'{s["label"]}{s["points"]:+d}' for s in item["signals"]),
            item.get("persona", ""), item.get("need_type", ""), item.get("year_tag", ""),
            " / ".join(item.get("tags", [])), item.get("advice", ""),
            item["first_seen"], item.get("last_collected_at", ""), item.get("last_active_at") or "未知",
            item.get("dm_status_label", "未检测"),
            item["note"], item["platform_label"],
            MODE_LABELS.get(item["data_mode"], item["data_mode"]),
            item["id"],
        ])
    if should_mark and rows:
        mark_leads_exported(conn, [int(r["id"]) for r in rows], batch_label)
    return "\ufeff" + output.getvalue()


def _stats_from_serialized_items(items: List[Dict[str, Any]], is_blind: bool) -> List[List[Any]]:
    stats_rows: List[List[Any]] = [["统计维度", "分类", "数量"]]
    if not is_blind:
        grade_labels = {"S": "S 极高意向", "A": "A 高意向", "B": "B 可培育", "C": "C 低意向"}
        grade_counts = {"S": 0, "A": 0, "B": 0, "C": 0}
        for it in items:
            g = str(it.get("grade") or "")
            if g in grade_counts:
                grade_counts[g] += 1
        keys = ("S", "A", "B", "C") if grade_counts["S"] > 0 else ("A", "B", "C")
        for key in keys:
            stats_rows.append(["意向等级", grade_labels[key], grade_counts[key]])
    status_counts: Dict[str, int] = {k: 0 for k in VALID_STATUSES}
    for it in items:
        st = str(it.get("status") or "new")
        if st in status_counts:
            status_counts[st] += 1
    for key, count in status_counts.items():
        stats_rows.append(["跟进状态", STATUS_LABELS.get(key, key), count])
    if not is_blind:
        fit_counts: Dict[str, int] = {}
        for it in items:
            fk = str(it.get("school_fit") or "")
            if fk:
                fit_counts[fk] = fit_counts.get(fk, 0) + 1
        for fk in SCHOOL_FIT_ORDER:
            if fit_counts.get(fk, 0) > 0:
                stats_rows.append(["本校适配度", SCHOOL_FIT_LABELS.get(fk, fk), fit_counts[fk]])
        for dim_name, field, order in (
            ("人群身份", "persona", PERSONAS),
            ("核心需求", "need_type", NEED_ORDER),
        ):
            counts: Dict[str, int] = {}
            for it in items:
                val = str(it.get(field) or "")
                if val:
                    counts[val] = counts.get(val, 0) + 1
            for label in order:
                if counts.get(label, 0) > 0:
                    stats_rows.append([dim_name, label, counts[label]])
        year_counts: Dict[str, int] = {}
        for it in items:
            val = str(it.get("year_tag") or "")
            if val:
                year_counts[val] = year_counts.get(val, 0) + 1
        for label, cnt in sorted(year_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            stats_rows.append(["目标年份", label, cnt])
    for dim_name, field in (("地域分布", "ip_location"), ("来源关键词", "source_keyword")):
        counts = {}
        for it in items:
            val = str(it.get(field) or "")
            if val:
                counts[val] = counts.get(val, 0) + 1
        for label, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
            stats_rows.append([dim_name, label, cnt])
    id_counts = {"resolved": 0, "manual": 0, "missing": 0, "failed": 0}
    for it in items:
        if str(it.get("platform") or "douyin") != "douyin":
            continue
        st = str(it.get("douyin_id_status") or "missing")
        if st in id_counts:
            id_counts[st] += 1
        elif it.get("douyin_id"):
            id_counts["resolved"] += 1
        else:
            id_counts["missing"] += 1
    stats_rows.append(["抖音号获取", "已获取（自动）", id_counts["resolved"]])
    stats_rows.append(["抖音号获取", "人工录入", id_counts["manual"]])
    stats_rows.append(["抖音号获取", "未获取", id_counts["missing"]])
    stats_rows.append(["抖音号获取", "补全失败", id_counts["failed"]])
    return stats_rows


def export_leads_xlsx(conn: sqlite3.Connection, **filters: Any) -> bytes:
    """导出带格式的 Excel：线索明细 + 分类统计 + 导出说明。"""
    is_blind = _truthy(filters.get("blind"))
    should_mark = _should_mark_exported(filters, is_blind)
    batch_label, task_info, scope_label = _export_batch_meta(conn, filters, "Excel")
    rows, settings = _export_rows(conn, dict(filters))
    xhs_edition = str(settings.get("xhs_site_edition") or "cn")
    overview_data = overview(conn)
    builder = XlsxBuilder()
    serialized_items = [_serialize_lead(row) for row in rows]

    if is_blind:
        detail_headers = [
            "线索ID", "昵称", "抖音号", "主页链接", "跟进状态", "下次回访",
            "IP属地", "评论提及地域", "意向院校地域",
            "手机号", "微信号", "QQ", "抖音号状态", "抖音号来源", "来源关键词",
            "代表评论", "评论视频/笔记",
            "首次发现", "最近采集", "真实活跃时间",
            "私信状态", "跟进备注", "来源平台", "数据模式",
        ]
        detail_rows: List[List[Any]] = [detail_headers]
        for item in serialized_items:
            contacts = item["contact"]
            is_xhs = item["platform"] == "xiaohongshu"
            raw_purl = str(item.get("profile_url") or "").strip()
            purl = _adapt_xhs_url(raw_purl, xhs_edition) if is_xhs else raw_purl
            vurl = _adapt_xhs_url(str(item.get("latest_video_url") or ""), xhs_edition) if is_xhs else item.get("latest_video_url", "")
            profile_label = "打开小红书主页" if is_xhs else "打开抖音主页"
            profile_cell: Any = HyperlinkCell(purl, profile_label) if purl.lower().startswith(("http://", "https://")) else TextCell("未获取")
            detail_rows.append([
                int(item["id"]), item["nickname"],
                TextCell("—" if is_xhs else (item["douyin_id"] or DOUYIN_ID_MISSING_TEXT)),
                profile_cell,
                STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""),
                item.get("ip_location", ""), item.get("mentioned_region", ""), item.get("college_region", ""),
                " / ".join(contacts.get("phones", [])),
                " / ".join(contacts.get("wechat", [])), " / ".join(contacts.get("qq", [])),
                "—" if is_xhs else item["douyin_id_status_label"], "—" if is_xhs else item["douyin_id_source_label"],
                item["source_keyword"],
                item.get("latest_text", ""), vurl,
                _friendly_time(item["first_seen"]),
                _friendly_time(item.get("last_collected_at", "")),
                _friendly_time(item.get("last_active_at", "")) if item.get("last_active_at") else "未知",
                item.get("dm_status_label", "未检测"), item["note"],
                item["platform_label"],
                MODE_LABELS.get(item["data_mode"], item["data_mode"]),
            ])
        builder.add_sheet(
            "线索明细", detail_rows,
            widths=[10, 20, 24, 20, 10, 14, 12, 14, 14, 16, 16, 12, 16, 16, 16, 46, 32, 18, 18, 18, 12, 26, 10, 10],
            autofilter=True,
        )
    else:
        detail_headers = [
            "意向等级", "昵称", "抖音号", "主页链接", "意向分", "本校适配度", "匹配专业群", "跟进状态", "下次回访", "人群分类", "核心需求", "目标年份",
            "IP属地", "评论提及地域", "意向院校地域",
            "手机号", "微信号", "QQ", "抖音号状态", "抖音号来源", "来源关键词",
            "代表评论", "评论视频/笔记", "详细标签", "评分依据", "建议跟进策略",
            "首次发现", "最近采集", "真实活跃时间",
            "私信状态", "跟进备注", "来源平台", "数据模式", "线索ID",
        ]
        detail_rows = [detail_headers]
        for item in serialized_items:
            contacts = item["contact"]
            is_xhs = item["platform"] == "xiaohongshu"
            raw_purl = str(item.get("profile_url") or "").strip()
            purl = _adapt_xhs_url(raw_purl, xhs_edition) if is_xhs else raw_purl
            vurl = _adapt_xhs_url(str(item.get("latest_video_url") or ""), xhs_edition) if is_xhs else item.get("latest_video_url", "")
            profile_label = "打开小红书主页" if is_xhs else "打开抖音主页"
            profile_cell = HyperlinkCell(purl, profile_label) if purl.lower().startswith(("http://", "https://")) else TextCell("未获取")
            detail_rows.append([
                item["grade"], item["nickname"],
                TextCell("—" if is_xhs else (item["douyin_id"] or DOUYIN_ID_MISSING_TEXT)),
                profile_cell, int(item["score"]),
                item.get("school_fit_label", ""), " / ".join(item.get("matched_majors", [])),
                STATUS_LABELS.get(item["status"], item["status"]), item.get("next_follow_at", ""),
                item.get("persona", ""), item.get("need_type", ""), item.get("year_tag", ""),
                item.get("ip_location", ""), item.get("mentioned_region", ""), item.get("college_region", ""),
                " / ".join(contacts.get("phones", [])),
                " / ".join(contacts.get("wechat", [])), " / ".join(contacts.get("qq", [])),
                "—" if is_xhs else item["douyin_id_status_label"], "—" if is_xhs else item["douyin_id_source_label"],
                item["source_keyword"],
                item.get("latest_text", ""), vurl,
                " / ".join(item.get("tags", [])),
                "；".join(f'{s["label"]}{s["points"]:+d}' for s in item["signals"]),
                item.get("advice", ""), _friendly_time(item["first_seen"]),
                _friendly_time(item.get("last_collected_at", "")),
                _friendly_time(item.get("last_active_at", "")) if item.get("last_active_at") else "未知",
                item.get("dm_status_label", "未检测"), item["note"],
                item["platform_label"],
                MODE_LABELS.get(item["data_mode"], item["data_mode"]),
                int(item["id"]),
            ])
        builder.add_sheet(
            "线索明细", detail_rows,
            widths=[13, 20, 24, 20, 10, 14, 22, 10, 14, 16, 12, 10, 12, 14, 14, 16, 16, 12, 16, 16, 16, 46, 32, 28, 40, 46, 18, 18, 18, 12, 26, 10, 10, 10],
            autofilter=True,
        )

    # 分类统计始终严格按本次导出明细行计算，保证「线索明细」与「分类统计」口径一致
    stats_rows = _stats_from_serialized_items(serialized_items, is_blind)
    builder.add_sheet("分类统计", stats_rows, widths=[16, 28, 12], autofilter=False)

    export_status_labels = {"unexported": "仅未导出", "exported": "仅已导出"}
    filter_labels = [
        ("采集批次", f"#{task_info['id']} {task_info['name']}（{scope_label}）" if task_info else ""),
        ("导出状态", export_status_labels.get(str(filters.get("export_status") or "").lower(), "")),
        ("意向等级", None if is_blind else filters.get("grade")), ("跟进状态", filters.get("status")),
        ("本校匹配", None if is_blind else filters.get("school_fit")),
        ("对口专业群", None if is_blind else filters.get("matched_major")),
        ("人群分类", None if is_blind else filters.get("persona")), ("核心需求", None if is_blind else filters.get("need_type")),
        ("目标年份", None if is_blind else filters.get("year_tag")), ("数据模式", filters.get("data_mode")),
        ("来源平台", PLATFORM_LABELS.get(str(filters.get("platform") or "").lower(), "")),
        ("私信状态", DM_STATUS_LABELS.get(str(filters.get("dm_status") or "").lower(), "")),
        ("排除关私信", "是" if _truthy(filters.get("hide_dm_restricted")) else ""),
        ("地域筛选", filters.get("region")), ("来源关键词", filters.get("keyword")),
        ("抖音号状态", filters.get("douyin_id_status")),
        ("关键词搜索", filters.get("query")),
        ("隐藏水评", "" if is_blind else ("是" if _truthy(filters.get("hide_noise")) else "")),
        ("排除机构号", "" if is_blind else ("是" if _truthy(filters.get("hide_creator")) else "")),
        ("排除排斥民办/慎跟", "" if is_blind else ("是" if _truthy(filters.get("hide_mismatch")) else "")),
        ("待回访", "是" if _truthy(filters.get("due_follow")) else ""),
    ]
    active_filters = [f"{label}={value}" for label, value in filter_labels if value]
    only_ip = bool(settings.get("only_target_province", True))
    ip_rule = (
        f"仅保留 IP 属地为{settings.get('province', '湖南')}的真实线索"
        + (f"（另有 {overview_data['kpis'].get('excluded_region', 0)} 条外省线索已隐藏）" if only_ip else "（当前未开启）")
    )
    k = overview_data["kpis"]
    grade_summary_text = (
        f"S 极高意向 {k.get('grade_s', 0)} / A 高意向 {k['grade_a']} / B 可培育 {k['grade_b']} / C 低意向 {k['grade_c']}"
        if int(k.get("grade_s", 0)) > 0
        else f"A 高意向 {k['grade_a']} / B 可培育 {k['grade_b']} / C 低意向 {k['grade_c']}"
    )
    id_prog = identity_progress(conn, scope="current")["summary"]
    info_rows: List[List[Any]] = [["项目", "内容"]]
    info_rows.extend([
        ["导出时间", datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")],
        ["导出批次标识", batch_label],
        *(
            [["所属采集任务", f"#{task_info['id']} {task_info['name']}（口径：{scope_label}）"]]
            if task_info else []
        ),
        ["本次导出线索数", len(rows)],
        ["当前范围线索总数", int(k["total"])],
        *([] if is_blind else [["当前范围意向结构", grade_summary_text]]),
        *( [["盲标模式", "已开启（隐藏自动评分、分级、画像与跟进建议列）"]] if is_blind else [] ),
        ["当前范围真实 / 演示", f"{k['real']} / {k['demo']}"],
        ["真实线索抖音号进度", f"已获取 {id_prog['completed']} / {id_prog['total']}（自动 {id_prog['resolved']}，人工 {id_prog['manual']}，未获取 {id_prog['missing']}，失败 {id_prog['failed']}）"],
        ["本次导出筛选条件", "；".join(active_filters) if active_filters else "无（导出当前范围内全部线索）"],
        ["IP 属地规则", ip_rule],
        ["目标届别", f"{settings.get('target_year', 2027)} 届 · {settings.get('province', '湖南')}"],
        ["说明-1", "「线索明细」与「分类统计」均严格按本次导出筛选结果统计，与导出行数完全一致。"],
        ["说明-2", "抖音仅公开省级 IP 属地，系统不获取、不保存精确 IP 地址。"],
        ["说明-3", "联系方式包含公开评论提取及人工补录，请妥善保管本文件并在必要时及时删除。"],
        ["说明-4", "优先点击 D 列打开抖音主页。也可复制 C 列抖音号搜索用户，搜索后请核对主页。显示“未获取”时请勿按昵称猜测。"],
    ])
    builder.add_sheet("导出说明", info_rows, widths=[22, 88], autofilter=False)
    if should_mark and rows:
        mark_leads_exported(conn, [int(r["id"]) for r in rows], batch_label)
    return builder.to_bytes()


_EXTRA_HUNAN_COLLEGE_ALIASES = (
    "长沙卫生", "湖南机电", "湖南交通", "湖南商务", "湖南工业", "湖南化工",
    "湖南科技", "湖南电气", "湖南工程", "湖南信息", "湖南体育", "湖南理工",
    "湖南汽车", "湖南铁科", "长沙商贸", "湘潭职院", "株洲师专", "大众传媒", "三一职院",
    "株洲科技", "株科", "长株潭",
)

_SCHOOL_PACK_GROUP_ORDER = ("本校直搜", "本地与保底生源", "本校优势专业", "同城竞品溢出")
_MAJOR_GROUP_SUGGESTION_KEYWORDS: Dict[str, List[Tuple[str, str]]] = {
    "轨道交通": [
        ("{province}单招铁道专业", "本校轨道交通学院对口生源"),
        ("{province}单招高铁乘务", "高铁/城轨客运服务意向考生"),
    ],
    "人工智能与数字技术": [
        ("{province}单招人工智能", "本校人工智能学院对口生源"),
    ],
    "低空经济与无人机": [
        ("{province}单招无人机", "本校低空经济学院对口生源"),
    ],
    "汽车与新能源": [
        ("{province}单招新能源汽车", "本校汽车与新能源对口生源"),
    ],
    "卫生健康与中医康复": [
        ("{province}单招护理", "本校卫生健康学院护理对口生源"),
        ("{province}单招中医康复", "本校中医药学院康复对口生源"),
    ],
}


def school_keyword_pack(settings: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """根据当前目标院校档案生成 4 组 100% 省内/本校锚定的精准招生词库。"""
    cfg = settings or {}
    province = str(cfg.get("province") or "湖南").strip() or "湖南"
    profile = parse_school_profile(cfg)
    school_name = profile["name"]
    city = profile["city"]
    aliases = profile["aliases"]

    raw_items: List[Tuple[str, str, int, str]] = [
        (school_name, "本校直搜", 1, "本校全称直搜 · 招生/咨询总览"),
        (f"{school_name}单招", "本校直搜", 1, "本校单招直询高意向生源"),
        (f"{school_name}宿舍", "本校直搜", 1, "宿舍环境咨询，真实学生占比高"),
        (f"{school_name}学费", "本校直搜", 1, "学费与资助政策决策咨询"),
    ]
    short_alias = next(
        (a for a in aliases if a and a != school_name and len(a) >= 3 and "渌口" not in a),
        "",
    )
    if short_alias:
        raw_items.append((short_alias, "本校直搜", 1, "本校高频简称直搜"))

    if city:
        raw_items.extend([
            (f"{city}单招", "本地与保底生源", 1, f"{city}本地考生集中"),
            (f"{city}单招学校", "本地与保底生源", 1, f"{city}择校咨询"),
        ])
    if province == "湖南":
        raw_items.append(("长株潭单招", "本地与保底生源", 1, "长株潭核心区生源"))
    raw_items.extend([
        (f"{province}民办单招", "本地与保底生源", 1, "接受民办院校的省内考生"),
        (f"{province}单招民办推荐", "本地与保底生源", 1, "主动寻找民办推荐的高转化生源"),
        (f"{province}单招低分保底", "本地与保底生源", 1, "中低分段兜底承接生源"),
        (f"{province}单招200分", "本地与保底生源", 2, "典型中低分段查校评论"),
        (f"{province}单招滑档", "本地与保底生源", 2, "怕滑档/寻二志愿保底考生"),
    ])

    for major_name in profile["major_names"]:
        templates = _MAJOR_GROUP_SUGGESTION_KEYWORDS.get(major_name)
        if templates:
            for tpl, note in templates:
                raw_items.append((tpl.format(province=province), "本校优势专业", 2, note))
        else:
            kw_text = f"{province}单招{major_name}"[:40]
            raw_items.append((kw_text, "本校优势专业", 2, f"本校对口专业「{major_name}」意向考生"))

    for comp in profile["competitors"][:5]:
        if not comp or comp == school_name:
            continue
        kw_text = (comp if "单招" in comp else f"{comp}单招")[:40]
        raw_items.append((kw_text, "同城竞品溢出", 2, f"同城/同专业公办校「{comp}」保底溢出池"))

    seen: set[str] = set()
    pack: List[Dict[str, Any]] = []
    for kw, group, priority, notes in raw_items:
        clean_kw = _clean_text(kw, 40)
        if len(clean_kw) < 2 or clean_kw in seen:
            continue
        seen.add(clean_kw)
        pack.append({
            "keyword": clean_kw,
            "group": group,
            "category": group,
            "priority": priority,
            "notes": notes,
            "province_anchored": True,
            "is_school_pack": True,
        })
    return pack


def keyword_is_province_anchored(
    keyword: str,
    province: str = "湖南",
    settings: Optional[Dict[str, Any]] = None,
) -> bool:
    """判断关键词是否自带目标省份/本省城市/本省院校/目标院校锚点，用于识别泛全国词。"""
    kw = str(keyword or "").strip()
    prov = str(province or "湖南").strip()
    if not kw:
        return False
    if prov and prov in kw:
        return True
    for city, mapped_prov in CITY_TO_PROVINCE.items():
        if mapped_prov == prov and city in kw:
            return True
    if settings is not None:
        profile = parse_school_profile(settings)
        if profile["city"] and profile["city"] in kw:
            return True
        if any(alias and alias in kw for alias in profile["aliases"]):
            return True
    if prov == "湖南":
        if HUNAN_COLLEGES_RE.search(kw):
            return True
        if any(alias in kw for alias in _EXTRA_HUNAN_COLLEGE_ALIASES):
            return True
    return False


def list_keywords(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    prov_sql, prov_params = _province_scope_sql(settings, "l")
    scope_sql = f"l.deleted_at = '' AND {prov_sql}"
    pack_group_map = {item["keyword"]: item["group"] for item in school_keyword_pack(settings)}

    # 一次性聚合各关键词在当前省份范围内的真实产出（含去人机/去机构的有效真人线索）
    agg_map: Dict[str, Dict[str, Any]] = {}
    for row in conn.execute(
        f"SELECT e.keyword AS kw, "
        f"COUNT(*) AS evidence_count, "
        f"COUNT(DISTINCT e.lead_id) AS lead_count, "
        f"COUNT(DISTINCT CASE WHEN l.is_noise = 0 AND l.is_creator = 0 THEN e.lead_id END) AS clean_lead_count, "
        f"COUNT(DISTINCT CASE WHEN l.data_mode = 'real' THEN e.lead_id END) AS real_lead_count, "
        f"COUNT(DISTINCT CASE WHEN l.data_mode = 'real' AND l.is_noise = 0 AND l.is_creator = 0 THEN e.lead_id END) AS real_clean_lead_count, "
        f"COUNT(DISTINCT CASE WHEN l.grade IN ('A','B') THEN e.lead_id END) AS qualified_count, "
        f"MAX(e.captured_at) AS last_hit_at "
        f"FROM evidences e JOIN leads l ON l.id = e.lead_id "
        f"WHERE {scope_sql} AND e.keyword != '' "
        f"GROUP BY e.keyword",
        prov_params,
    ).fetchall():
        agg_map[str(row["kw"])] = dict(row)

    # 统计每个关键词参与采集任务的次数（区分真实采集次数）
    task_runs_map: Dict[str, int] = {}
    real_task_runs_map: Dict[str, int] = {}
    for trow in conn.execute("SELECT mode, keywords_json FROM tasks").fetchall():
        kws = _parse_json(trow["keywords_json"], [])
        if not isinstance(kws, list):
            continue
        is_real = str(trow["mode"] or "") == "real"
        for raw_kw in set(str(k or "").strip() for k in kws if str(k or "").strip()):
            task_runs_map[raw_kw] = task_runs_map.get(raw_kw, 0) + 1
            if is_real:
                real_task_runs_map[raw_kw] = real_task_runs_map.get(raw_kw, 0) + 1

    rows = conn.execute(
        "SELECT * FROM keywords ORDER BY enabled DESC, priority ASC, id DESC"
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        kw = str(item["keyword"] or "")
        item["enabled"] = bool(item["enabled"])
        anchored = keyword_is_province_anchored(kw, province, settings)
        pack_group = pack_group_map.get(kw, "")
        agg = agg_map.get(kw, {})
        evidence_count = int(agg.get("evidence_count") or 0)
        lead_count = int(agg.get("lead_count") or 0)
        clean_lead_count = int(agg.get("clean_lead_count") or 0)
        real_lead_count = int(agg.get("real_lead_count") or 0)
        real_clean_lead_count = int(agg.get("real_clean_lead_count") or 0)
        qualified_count = int(agg.get("qualified_count") or 0)
        task_runs = int(task_runs_map.get(kw, 0))
        real_task_runs = int(real_task_runs_map.get(kw, 0))
        if real_task_runs > 0 and real_lead_count == 0:
            efficiency_status = "zero_yield"
        elif not anchored:
            efficiency_status = "broad"
        elif clean_lead_count > 0:
            efficiency_status = "productive"
        else:
            efficiency_status = "ready"
        item.update({
            "province_anchored": anchored,
            "is_school_pack": bool(pack_group),
            "school_pack_group": pack_group,
            "evidence_count": evidence_count,
            "lead_count": lead_count,
            "clean_lead_count": clean_lead_count,
            "real_lead_count": real_lead_count,
            "real_clean_lead_count": real_clean_lead_count,
            "qualified_count": qualified_count,
            "task_runs": task_runs,
            "real_task_runs": real_task_runs,
            "last_hit_at": str(agg.get("last_hit_at") or ""),
            "efficiency_status": efficiency_status,
        })
        result.append(item)
    return result


def keyword_governance_summary(conn: sqlite3.Connection, items: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    profile = parse_school_profile(settings)
    pack = school_keyword_pack(settings)
    kw_items = list_keywords(conn) if items is None else items
    by_kw = {str(i.get("keyword") or ""): i for i in kw_items}
    enabled_items = [i for i in kw_items if i.get("enabled")]
    anchored_enabled = [i for i in enabled_items if i.get("province_anchored")]
    broad_enabled = [i for i in enabled_items if not i.get("province_anchored")]
    zero_yield = [i for i in enabled_items if i.get("efficiency_status") == "zero_yield"]
    pack_ready = sum(1 for p in pack if by_kw.get(p["keyword"], {}).get("enabled"))
    pack_disabled = sum(1 for p in pack if p["keyword"] in by_kw and not by_kw[p["keyword"]].get("enabled"))
    pack_missing = max(0, len(pack) - pack_ready - pack_disabled)
    return {
        "province": province,
        "school_name": profile["name"],
        "total": len(kw_items),
        "enabled": len(enabled_items),
        "anchored_enabled": len(anchored_enabled),
        "broad_enabled": len(broad_enabled),
        "zero_yield_enabled": len(zero_yield),
        "school_pack_total": len(pack),
        "school_pack_ready": pack_ready,
        "school_pack_disabled": pack_disabled,
        "school_pack_missing": pack_missing,
    }


def disable_broad_keywords(conn: sqlite3.Connection) -> Dict[str, Any]:
    """一键停用不含目标省份/本省城市/本省院校锚点的泛全国词（仅停用不删除）。"""
    settings = db.get_settings(conn)
    province = str(settings.get("province") or "湖南")
    rows = conn.execute("SELECT id, keyword FROM keywords WHERE enabled = 1").fetchall()
    disabled_kws: List[str] = []
    disabled_ids: List[int] = []
    for row in rows:
        kw = str(row["keyword"] or "")
        if not keyword_is_province_anchored(kw, province, settings):
            disabled_ids.append(int(row["id"]))
            disabled_kws.append(kw)
    if disabled_ids:
        marks = ",".join("?" for _ in disabled_ids)
        conn.execute(f"UPDATE keywords SET enabled = 0 WHERE id IN ({marks})", disabled_ids)
    return {"disabled": len(disabled_ids), "keywords": disabled_kws, "province": province}


def apply_school_keyword_pack(
    conn: sqlite3.Connection,
    *,
    disable_broad: bool = True,
    groups: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """一键配置目标院校专属精准词库包：批量新增缺失词、重新启用已停用的本校词，并可选停用泛全国词。"""
    settings = db.get_settings(conn)
    profile = parse_school_profile(settings)
    pack = school_keyword_pack(settings)
    selected_groups = {str(g).strip() for g in (groups or []) if str(g).strip()}
    if selected_groups:
        pack = [item for item in pack if item["group"] in selected_groups]

    disabled_broad_res = disable_broad_keywords(conn) if disable_broad else {"disabled": 0, "keywords": []}
    existing_map = {
        str(row["keyword"]): (int(row["id"]), bool(row["enabled"]))
        for row in conn.execute("SELECT id, keyword, enabled FROM keywords").fetchall()
    }
    now_ts = _now()
    added_keywords: List[str] = []
    re_enabled_keywords: List[str] = []
    already_enabled = 0
    for item in pack:
        kw = item["keyword"]
        if kw not in existing_map:
            conn.execute(
                "INSERT INTO keywords(keyword, enabled, priority, notes, created_at) VALUES (?, 1, ?, ?, ?)",
                (kw, int(item["priority"]), _clean_text(item["notes"], 120), now_ts),
            )
            added_keywords.append(kw)
        else:
            kw_id, is_enabled = existing_map[kw]
            if not is_enabled:
                conn.execute("UPDATE keywords SET enabled = 1 WHERE id = ?", (kw_id,))
                re_enabled_keywords.append(kw)
            else:
                already_enabled += 1
    return {
        "school_name": profile["name"],
        "total_pack": len(pack),
        "added": len(added_keywords),
        "re_enabled": len(re_enabled_keywords),
        "already_enabled": already_enabled,
        "disabled_broad": int(disabled_broad_res["disabled"]),
        "added_keywords": added_keywords,
        "re_enabled_keywords": re_enabled_keywords,
        "disabled_broad_keywords": list(disabled_broad_res["keywords"]),
    }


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
    province = str(settings.get("province") or "湖南")
    pack = school_keyword_pack(settings)
    extra_suggestions: List[Tuple[str, str, int, str]] = [
        (f"{year}{province}单招", "其他省内精准词", 1, "锁定目标届别与本省"),
        (f"{year}{province}高职单招", "其他省内精准词", 1, "锁定目标届别高职单招"),
        (f"{province}单招报名时间", "其他省内精准词", 2, "报名节点强提问意图"),
        (f"{province}单招怎么报名", "其他省内精准词", 2, "报名入口与流程咨询"),
        (f"{province}单招分数线", "其他省内精准词", 2, "查分择校高意向评论"),
        (f"{province}单招院校推荐", "其他省内精准词", 2, "择校提问评论多"),
        (f"{province}单招考试科目", "其他省内精准词", 2, "考试内容与科目询问"),
        (f"{province}单招学考多少分", "其他省内精准词", 2, "普高学考分数择校"),
        (f"{province}中专升大专", "其他省内精准词", 2, "本省中职应届/往届生"),
        (f"{province}职高单招", "其他省内精准词", 2, "本省职高生升学"),
        (f"往届生{province}单招", "其他省内精准词", 2, "本省往届生报考资格"),
        (f"{province}社会考生单招", "其他省内精准词", 2, "本省社会考生咨询"),
        (f"{province}单招面试", "其他省内精准词", 2, "面试与技能测试咨询"),
        (f"{province}对口升学", "其他省内精准词", 2, "本省对口升学意向"),
    ]
    if province == "湖南":
        extra_suggestions.extend([
            ("长沙单招", "其他省内精准词", 2, "长沙本地考生集中"),
            ("衡阳单招", "其他省内精准词", 2, "衡阳本地考生"),
            ("长沙民政单招", "其他省内精准词", 2, "头部公办院校咨询"),
            ("长沙卫生单招", "其他省内精准词", 2, "医卫护理考生集中"),
            ("湖南机电单招", "其他省内精准词", 2, "公办机电院校咨询"),
            ("湖南交通职院单招", "其他省内精准词", 2, "交通类公办院校咨询"),
            ("湖南石油化工单招", "其他省内精准词", 2, "石化化工热门单招校"),
            ("长沙航空单招", "其他省内精准词", 2, "航空军工热门院校"),
        ])
    existing = {row["keyword"] for row in conn.execute("SELECT keyword FROM keywords")}
    seen: set[str] = set()
    result: List[Dict[str, Any]] = []
    for item in pack:
        kw = item["keyword"]
        if kw not in existing and kw not in seen:
            seen.add(kw)
            result.append({
                "keyword": kw,
                "category": item["group"],
                "group": item["group"],
                "priority": item["priority"],
                "notes": item["notes"],
                "province_anchored": True,
                "is_school_pack": True,
                "exists": False,
            })
    for keyword, category, priority, notes in extra_suggestions:
        if keyword not in existing and keyword not in seen:
            seen.add(keyword)
            result.append({
                "keyword": keyword,
                "category": category,
                "group": category,
                "priority": priority,
                "notes": notes,
                "province_anchored": keyword_is_province_anchored(keyword, province, settings),
                "is_school_pack": False,
                "exists": False,
            })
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
    platform: str = "douyin",
) -> Tuple[str, str, str]:
    """根据采集统计与失败明细精确判定任务终态，杜绝虚假成功。返回 (status, failure_reason, message)。"""
    failures = list(failed_items or [])
    is_xhs = str(platform or "douyin").strip().lower() == "xiaohongshu"
    plat_label = "小红书" if is_xhs else "抖音"
    content_word = "笔记" if is_xhs else "视频"
    count_unit = "篇" if is_xhs else "个"
    unit_label = f"{count_unit}{content_word}"
    if login_expired:
        reason = str(stats.get("login_reason") or f"{plat_label}登录态已失效或页面要求重新登录")
        return "login_expired", reason, f"{plat_label}登录态已失效，请重新登录后重试"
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
    filtered_old = max(
        int(stats.get("filtered_old", 0)),
        int(stats.get("filtered_stale_comments", 0)),
        int(stats.get("skipped_old", 0)),
    )
    skipped_author = int(stats.get("skipped_author", 0))
    skipped_videos_region = int(stats.get("skipped_videos_region", 0))
    skipped_videos_irrelevant = int(stats.get("skipped_videos_irrelevant", 0))
    skipped_videos_dup = int(stats.get("skipped_videos_dup", 0))
    skipped_comments = int(stats.get("skipped", 0))
    error_count = max(len(failures), int(stats.get("errors", 0)), videos_failed)

    # 全部尝试视频/笔记失败且无任何成功处理，必须判定为 failed（不得误判为 partial_success）
    if videos_attempted > 0 and videos_succeeded == 0 and (videos_failed > 0 or error_count > 0):
        first_reason = (video_failures[0].get("reason", "") if video_failures else (failures[0].get("reason", "") if failures else ""))
        reason = first_reason or f"全部 {videos_attempted} {unit_label}采集失败，无成功处理内容"
        return "failed", reason, f"采集失败：{reason}"

    if error_count > 0 and videos_succeeded == 0 and ingested == 0 and skipped_videos_region == 0 and skipped_videos_irrelevant == 0 and skipped_videos_dup == 0:
        first_reason = failures[0].get("reason", "") if failures else ""
        reason = first_reason or f"全部关键词采集失败（异常 {error_count} 项）"
        return "failed", reason, f"采集失败：{reason}"

    if search_hits == 0 and videos_attempted == 0 and videos_succeeded == 0 and comments_seen == 0 and error_count == 0 and skipped_videos_dup == 0 and skipped_videos_irrelevant == 0:
        reason = f"所选关键词未搜索到任何可用{'笔记' if is_xhs else '视频'}结果"
        return "no_results", reason, "无搜索结果"

    if error_count > 0:
        reason = f"部分关键词或内容采集失败（成功 {videos_succeeded} {unit_label}，失败 {error_count} 项），其余已完成"
        return "partial_success", reason, f"部分成功：成功 {videos_succeeded} {unit_label}，{error_count} 项失败可重试"

    filtered_total = filtered_region + filtered_old + skipped_author + skipped_videos_region + skipped_videos_irrelevant + skipped_videos_dup + skipped_comments
    if ingested == 0 and filtered_total > 0:
        parts = []
        if skipped_videos_region:
            parts.append(f"外省{content_word} {skipped_videos_region} {count_unit}")
        if skipped_videos_irrelevant:
            parts.append(f"无关推荐{content_word} {skipped_videos_irrelevant} {count_unit}")
        if skipped_videos_dup:
            parts.append(f"重复/冷却{content_word} {skipped_videos_dup} {count_unit}")
        if skipped_author:
            parts.append(f"排除笔记作者评论 {skipped_author} 条")
        if filtered_region:
            parts.append(f"外省或无属地评论 {filtered_region} 条")
        if filtered_old:
            parts.append(f"超期老评论 {filtered_old} 条")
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


_DOUYIN_VIDEO_PATH_RE = re.compile(r"/(?:share/)?(?:video|note|slides)/(\d{15,25})(?:/|$|[?#])", re.IGNORECASE)
_DOUYIN_URL_SCAN_RE = re.compile(
    r"https?://(?:[A-Za-z0-9-]+\.)?(?:douyin|iesdouyin)\.com/[^\s\"'<>，。；、）)】】]+",
    re.IGNORECASE,
)
_PURE_VIDEO_ID_RE = re.compile(r"(?<!\d)(\d{15,25})(?!\d)")


def extract_douyin_video_id_from_url(raw: str) -> str:
    """从抖音视频网页链接、精选 modal_id、分享链接或纯数字 ID 中提取视频 ID。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{15,25}", text):
        return text
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if host and not (host == "douyin.com" or host.endswith(".douyin.com") or host == "iesdouyin.com" or host.endswith(".iesdouyin.com")):
        return ""
    match = _DOUYIN_VIDEO_PATH_RE.search(parsed.path or "")
    if match:
        return match.group(1)
    qs_match = re.search(r"(?:^|&)(?:modal_id|aweme_id|item_ids)=(\d{15,25})(?:&|$)", parsed.query or "")
    if qs_match:
        return qs_match.group(1)
    return ""


def parse_douyin_video_targets(
    raw: Any,
    *,
    default_label: str = "定向视频",
    limit: int = 30,
) -> List[Dict[str, str]]:
    """解析用户粘贴的抖音视频链接、v.douyin.com 短链、抖音 App 分享口令或纯数字视频 ID。"""
    label = _clean_text(default_label, 40) or "定向视频"
    results: List[Dict[str, str]] = []
    seen: set[str] = set()

    def _add(video_id: str, url: str, kw: str) -> None:
        if len(results) >= limit:
            return
        vid = str(video_id or "").strip()
        clean_url = str(url or "").strip().rstrip(".,;!?，。；！？)）]】\"'")
        item_kw = _clean_text(kw, 40) or label
        if vid:
            dedup_key = f"id:{vid}"
            if dedup_key in seen:
                return
            seen.add(dedup_key)
            results.append({
                "video_id": vid,
                "url": f"https://www.douyin.com/video/{vid}",
                "keyword": item_kw,
            })
            return
        if clean_url:
            parsed = urlparse(clean_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme.lower() in ("http", "https") and host == "v.douyin.com" and len(parsed.path.strip("/")) >= 4:
                norm_url = f"https://v.douyin.com/{parsed.path.strip('/')}/"
                dedup_key = f"url:{norm_url}"
                if dedup_key in seen:
                    return
                seen.add(dedup_key)
                results.append({"video_id": "", "url": norm_url, "keyword": item_kw})

    def _parse_text_block(text: str, kw: str) -> None:
        for line in re.split(r"[\r\n]+", str(text or "")):
            chunk = line.strip()
            if not chunk:
                continue
            urls = _DOUYIN_URL_SCAN_RE.findall(chunk)
            if urls:
                for u in urls:
                    cleaned_u = u.rstrip(".,;!?，。；！？)）]】\"'")
                    vid = extract_douyin_video_id_from_url(cleaned_u)
                    _add(vid, cleaned_u, kw)
                continue
            # 无 URL 时支持纯数字视频 ID（允许逗号/空格分隔）
            for token in re.split(r"[,，;\s]+", chunk):
                tok = token.strip()
                if re.fullmatch(r"\d{15,25}", tok):
                    _add(tok, "", kw)

    if isinstance(raw, str):
        _parse_text_block(raw, label)
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                entry_kw = _clean_text(entry.get("keyword"), 40) or label
                raw_vid = str(entry.get("video_id") or "").strip()
                raw_url = str(entry.get("url") or "").strip()
                if raw_vid and re.fullmatch(r"\d{15,25}", raw_vid):
                    _add(raw_vid, raw_url, entry_kw)
                elif raw_url:
                    vid = extract_douyin_video_id_from_url(raw_url)
                    _add(vid, raw_url, entry_kw)
            elif isinstance(entry, str):
                _parse_text_block(entry, label)
    return results


_XHS_URL_SCAN_RE = re.compile(r"https?://[^\s<>\"'，。；！？、)）\]】]+", re.IGNORECASE)
_XHS_NOTE_ID_RE = re.compile(r"/(?:explore|discovery/item|notes?)/([0-9a-fA-F]{24}|[0-9a-zA-Z]{16,32})")


def parse_xhs_note_targets(
    raw: Any,
    *,
    default_label: str = "定向笔记",
    limit: int = 30,
) -> List[Dict[str, str]]:
    """解析用户粘贴的小红书/Rednote 笔记链接（explore / discovery/item / xhslink.com 短链）或 24 位笔记 ID。"""
    label = _clean_text(default_label, 40) or "定向笔记"
    results: List[Dict[str, str]] = []
    seen: set[str] = set()

    def _add(note_id: str, url: str, kw: str) -> None:
        if len(results) >= limit:
            return
        nid = str(note_id or "").strip()
        clean_url = str(url or "").strip().rstrip(".,;!?，。；！？)）]】\"'")
        item_kw = _clean_text(kw, 40) or label
        if clean_url:
            parsed = urlparse(clean_url)
            host = (parsed.hostname or "").lower()
            is_xhs = any(host == d or host.endswith("." + d) for d in ("xiaohongshu.com", "rednote.com", "xhslink.com"))
            if not is_xhs:
                return
            if not nid:
                m = _XHS_NOTE_ID_RE.search(parsed.path or "")
                if m:
                    nid = m.group(1)
            dedup_key = f"id:{nid}" if nid else f"url:{clean_url}"
            if dedup_key in seen:
                return
            seen.add(dedup_key)
            results.append({"video_id": nid, "url": clean_url, "keyword": item_kw})
            return
        if nid and re.fullmatch(r"[0-9a-fA-F]{24}", nid):
            dedup_key = f"id:{nid}"
            if dedup_key in seen:
                return
            seen.add(dedup_key)
            results.append({"video_id": nid, "url": f"https://www.xiaohongshu.com/explore/{nid}", "keyword": item_kw})

    def _parse_block(text: str, kw: str) -> None:
        for line in re.split(r"[\r\n]+", str(text or "")):
            chunk = line.strip()
            if not chunk:
                continue
            urls = _XHS_URL_SCAN_RE.findall(chunk)
            if urls:
                for u in urls:
                    _add("", u, kw)
                continue
            for token in re.split(r"[,，;\s]+", chunk):
                tok = token.strip()
                if re.fullmatch(r"[0-9a-fA-F]{24}", tok):
                    _add(tok, "", kw)

    if isinstance(raw, str):
        _parse_block(raw, label)
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                entry_kw = _clean_text(entry.get("keyword"), 40) or label
                _add(str(entry.get("video_id") or entry.get("note_id") or ""), str(entry.get("url") or ""), entry_kw)
            elif isinstance(entry, str):
                _parse_block(entry, label)
    return results


def list_watched_videos(conn: sqlite3.Connection, platform: Optional[str] = None) -> List[Dict[str, Any]]:
    """列出常盯抖音视频 / 小红书笔记清单，并附带历史已产出线索与评论统计。"""
    settings = db.get_settings(conn)
    prov_sql, prov_params = _province_scope_sql(settings, "l")
    plat_filter = str(platform or "").strip().lower()
    if plat_filter in VALID_PLATFORMS:
        rows = conn.execute(
            "SELECT * FROM watched_videos WHERE platform = ? ORDER BY enabled DESC, id DESC",
            (plat_filter,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM watched_videos ORDER BY enabled DESC, id DESC"
        ).fetchall()
    vid_list = [str(r["video_id"] or "") for r in rows if str(r["video_id"] or "")]
    stats_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if vid_list:
        marks = ",".join("?" for _ in vid_list)
        for srow in conn.execute(
            f"SELECT e.platform AS plat, e.video_id AS vid, COUNT(*) AS ev_cnt, "
            f"COUNT(DISTINCT e.lead_id) AS lead_cnt, "
            f"COUNT(DISTINCT CASE WHEN l.is_noise = 0 AND l.is_creator = 0 THEN e.lead_id END) AS clean_cnt, "
            f"MAX(e.video_title) AS latest_title "
            f"FROM evidences e JOIN leads l ON l.id = e.lead_id "
            f"WHERE l.deleted_at = '' AND {prov_sql} AND e.video_id IN ({marks}) "
            f"GROUP BY e.platform, e.video_id",
            prov_params + vid_list,
        ).fetchall():
            stats_map[(str(srow["plat"] or "douyin"), str(srow["vid"]))] = {
                "evidence_count": int(srow["ev_cnt"] or 0),
                "lead_count": int(srow["lead_cnt"] or 0),
                "clean_lead_count": int(srow["clean_cnt"] or 0),
                "video_title": str(srow["latest_title"] or ""),
            }
    result: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["id"] = int(item["id"])
        item["platform"] = str(item.get("platform") or "douyin").strip().lower() or "douyin"
        item["enabled"] = bool(item.get("enabled"))
        item["scan_count"] = int(item.get("scan_count") or 0)
        st = stats_map.get((item["platform"], str(item.get("video_id") or "")), {})
        item["evidence_count"] = st.get("evidence_count", 0)
        item["lead_count"] = st.get("lead_count", 0)
        item["clean_lead_count"] = st.get("clean_lead_count", 0)
        item["video_title"] = st.get("video_title", "")
        result.append(item)
    return result


def add_watched_videos(
    conn: sqlite3.Connection,
    raw_input: Any,
    label: str = "",
    note: str = "",
    platform: str = "douyin",
) -> Dict[str, Any]:
    """解析并批量加入常盯清单（支持抖音视频/图文/短链与小红书/Rednote 笔记/短链）。"""
    plat = str(platform or "douyin").strip().lower()
    if plat not in VALID_PLATFORMS:
        raise ServiceError("无效的常盯平台（仅支持 douyin / xiaohongshu）")
    default_label = "常盯笔记" if plat == "xiaohongshu" else "常盯视频"
    clean_label = _clean_text(label, 40) or default_label
    clean_note = _clean_text(note, 120)
    if plat == "xiaohongshu":
        parsed = parse_xhs_note_targets(raw_input, default_label=clean_label)
        if not parsed:
            raise ServiceError("未识别到有效的小红书笔记链接、短链或笔记 ID，请检查输入")
    else:
        parsed = parse_douyin_video_targets(raw_input, default_label=clean_label)
        if not parsed:
            raise ServiceError("未识别到有效的抖音视频链接、短链或视频 ID，请检查输入")
    now_ts = _now()
    added: List[Dict[str, Any]] = []
    re_enabled = 0
    existed = 0
    for entry in parsed:
        vid = str(entry.get("video_id") or "").strip()
        if plat == "xiaohongshu":
            url = str(entry.get("url") or "").strip() or (f"https://www.xiaohongshu.com/explore/{vid}" if vid else "")
            uk = f"xhs:id:{vid}" if vid else f"xhs:url:{url}"
        else:
            url = str(entry.get("url") or "").strip() or (f"https://www.douyin.com/video/{vid}" if vid else "")
            uk = f"id:{vid}" if vid else f"url:{url}"
        existing = conn.execute(
            "SELECT * FROM watched_videos WHERE unique_key = ?", (uk,)
        ).fetchone()
        if existing is None and vid:
            existing = conn.execute(
                "SELECT * FROM watched_videos WHERE platform = ? AND video_id = ?", (plat, vid)
            ).fetchone()
        if existing is not None:
            updates: List[str] = ["updated_at = ?"]
            params: List[Any] = [now_ts]
            if not bool(existing["enabled"]):
                updates.append("enabled = 1")
                re_enabled += 1
            else:
                existed += 1
            if clean_label and clean_label != default_label:
                updates.append("label = ?")
                params.append(clean_label)
            if clean_note:
                updates.append("note = ?")
                params.append(clean_note)
            params.append(int(existing["id"]))
            conn.execute(f"UPDATE watched_videos SET {', '.join(updates)} WHERE id = ?", params)
            continue
        cur = conn.execute(
            "INSERT INTO watched_videos(platform, video_id, url, unique_key, label, note, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (plat, vid, url, uk, clean_label, clean_note, now_ts, now_ts),
        )
        added.append({
            "id": int(cur.lastrowid), "platform": plat, "video_id": vid, "url": url, "label": clean_label, "note": clean_note,
        })
    return {
        "added": len(added),
        "re_enabled": re_enabled,
        "existed": existed,
        "items": list_watched_videos(conn, platform=plat if plat == "xiaohongshu" else None),
    }


def update_watched_video(conn: sqlite3.Connection, item_id: int, changes: Dict[str, Any]) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM watched_videos WHERE id = ?", (int(item_id),)).fetchone()
    if not row:
        raise ServiceError("常盯条目不存在")
    plat = str(row["platform"] or "douyin")
    default_label = "常盯笔记" if plat == "xiaohongshu" else "常盯视频"
    updates: List[str] = ["updated_at = ?"]
    params: List[Any] = [_now()]
    if "enabled" in changes:
        updates.append("enabled = ?")
        params.append(1 if changes["enabled"] else 0)
    if "label" in changes:
        updates.append("label = ?")
        params.append(_clean_text(changes["label"], 40) or default_label)
    if "note" in changes:
        updates.append("note = ?")
        params.append(_clean_text(changes["note"], 120))
    params.append(int(item_id))
    conn.execute(f"UPDATE watched_videos SET {', '.join(updates)} WHERE id = ?", params)
    for item in list_watched_videos(conn):
        if item["id"] == int(item_id):
            return item
    raise ServiceError("常盯条目不存在")


def delete_watched_video(conn: sqlite3.Connection, item_id: int) -> None:
    conn.execute("DELETE FROM watched_videos WHERE id = ?", (int(item_id),))


def mark_watched_video_scanned(
    conn: sqlite3.Connection,
    *,
    video_id: str = "",
    url: str = "",
    platform: Optional[str] = None,
) -> int:
    """定向视频/笔记采集成功后同步回写常盯条目的最近回扫时间、回扫次数，并在短链解析后补齐 ID。"""
    vid = str(video_id or "").strip()
    raw_url = str(url or "").strip()
    if not vid and not raw_url:
        return 0
    plat = str(platform or "").strip().lower()
    now_ts = _now()
    row = None
    if vid:
        if plat in VALID_PLATFORMS:
            row = conn.execute(
                "SELECT * FROM watched_videos WHERE platform = ? AND video_id = ? LIMIT 1", (plat, vid)
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM watched_videos WHERE video_id = ? LIMIT 1", (vid,)).fetchone()
    if row is None and raw_url:
        if plat in VALID_PLATFORMS:
            row = conn.execute(
                "SELECT * FROM watched_videos WHERE platform = ? AND url = ? LIMIT 1", (plat, raw_url)
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM watched_videos WHERE url = ? LIMIT 1", (raw_url,)).fetchone()
    if row is None:
        return 0
    row_plat = str(row["platform"] or "douyin")
    # 若原记录是短链且尚未记录 video_id，在不与已有 id 冲突的前提下补齐 video_id
    new_vid = str(row["video_id"] or "")
    new_uk = str(row["unique_key"] or "")
    if not new_vid and vid:
        cand_uk = f"xhs:id:{vid}" if row_plat == "xiaohongshu" else f"id:{vid}"
        conflict = conn.execute(
            "SELECT id FROM watched_videos WHERE (unique_key = ? OR (platform = ? AND video_id = ?)) AND id != ?",
            (cand_uk, row_plat, vid, int(row["id"])),
        ).fetchone()
        if conflict is None:
            new_vid = vid
            new_uk = cand_uk
    conn.execute(
        "UPDATE watched_videos SET video_id = ?, unique_key = ?, last_scanned_at = ?, "
        "scan_count = scan_count + 1, updated_at = ? WHERE id = ?",
        (new_vid, new_uk, now_ts, now_ts, int(row["id"])),
    )
    return 1


def build_watchlist_task_payload(conn: sqlite3.Connection, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """将全部启用的常盯视频/笔记封装为可直接发起的纯定向挖评任务参数。"""
    opts = options or {}
    plat = str(opts.get("platform") or "douyin").strip().lower()
    if plat not in VALID_PLATFORMS:
        raise ServiceError("无效的常盯平台（仅支持 douyin / xiaohongshu）")
    is_xhs = plat == "xiaohongshu"
    rows = conn.execute(
        "SELECT * FROM watched_videos WHERE enabled = 1 AND platform = ? ORDER BY id DESC LIMIT 30",
        (plat,),
    ).fetchall()
    if not rows:
        item_word = "小红书笔记" if is_xhs else "抖音视频"
        raise ServiceError(f"常盯清单中没有启用中的{item_word}，请先添加并启用至少 1 条")
    default_label = "常盯笔记" if is_xhs else "常盯视频"
    targets = [
        {
            "video_id": str(r["video_id"] or ""),
            "url": str(r["url"] or ""),
            "keyword": str(r["label"] or default_label),
        }
        for r in rows
    ]
    ts_label = datetime.now().strftime("%m-%d %H:%M")
    max_comments = int(opts.get("max_comments") or opts.get("max_comments_per_video") or 80)
    raw_age = opts.get("comment_max_age_days")
    comment_max_age_days = 30 if raw_age is None or raw_age == "" else int(raw_age)
    include_replies = True if "include_replies" not in opts else bool(opts["include_replies"])
    settings = db.get_settings(conn)
    eff_province, eff_only_prov, _ = resolve_task_region_scope(
        settings,
        requested_only_target_province=opts.get("only_target_province") if "only_target_province" in opts else None,
    )
    cfg: Dict[str, Any] = {
        "platform": plat,
        "max_comments": max(1, min(500, max_comments)),
        "comment_max_age_days": max(0, min(3650, comment_max_age_days)),
        "include_replies": include_replies,
        "max_reply_expands": 5,
        "skip_recent_hours": 0,
        "wait_captcha": True,
        "target_province": eff_province,
        "only_target_province": eff_only_prov,
    }
    if is_xhs and opts.get("xhs_site_edition") in VALID_XHS_EDITIONS:
        cfg["xhs_site_edition"] = str(opts["xhs_site_edition"])
    default_name = (
        f"小红书常盯笔记回扫 ({len(targets)}篇) · {ts_label}"
        if is_xhs
        else f"常盯视频回扫 ({len(targets)}个) · {ts_label}"
    )
    return {
        "name": _clean_text(opts.get("name"), 80) or default_name,
        "mode": "real",
        "platform": plat,
        "keywords": [],
        "target_videos": targets,
        "config": cfg,
    }


def create_task(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, Any]:
    mode = payload.get("mode") or "real"
    if mode not in VALID_TASK_MODES:
        raise ServiceError("无效的采集模式")
    incoming_config = dict(payload.get("config") or {})
    flat_aliases = {
        "max_videos_per_keyword": "max_videos",
        "max_comments_per_video": "max_comments",
        "skip_scanned_hours": "skip_recent_hours",
        "publish_time": "publish_time",
        "comment_max_age_days": "comment_max_age_days",
        "sort_type": "sort_type",
        "include_replies": "include_replies",
        "max_reply_expands": "max_reply_expands",
        "wait_captcha": "wait_captcha",
        "only_target_province": "only_target_province",
        "platform": "platform",
        "xhs_site_edition": "xhs_site_edition",
    }
    for src_k, dst_k in flat_aliases.items():
        if src_k in payload and dst_k not in incoming_config:
            incoming_config[dst_k] = payload[src_k]

    task_platform = str(incoming_config.get("platform") or "douyin").strip().lower()
    if task_platform not in VALID_PLATFORMS:
        raise ServiceError("无效的采集平台（仅支持 douyin / xiaohongshu）")

    if mode == "real":
        active_rows = conn.execute(
            "SELECT id, config_json FROM tasks WHERE mode = 'real' AND ("
            "status IN ('queued', 'running', 'stopping') "
            "OR (status = 'waiting_verification' AND finished_at IS NULL)"
            ") ORDER BY id DESC"
        ).fetchall()
        for active_real in active_rows:
            active_cfg = _parse_json(active_real["config_json"], {})
            active_plat = str(active_cfg.get("platform") or "douyin").strip().lower()
            if active_plat == task_platform:
                plat_label = PLATFORM_LABELS.get(task_platform, task_platform)
                raise ServiceError(f"已有{plat_label}真实采集任务 #{active_real['id']} 正在运行，请等待它结束后再发起")
    raw_target_videos = (
        payload.get("target_videos")
        if "target_videos" in payload
        else incoming_config.get("target_videos")
    )
    target_video_label = (
        payload.get("target_video_label")
        or incoming_config.get("target_video_label")
        or ("定向笔记" if task_platform == "xiaohongshu" else "定向视频")
    )
    has_raw_target_input = (
        (isinstance(raw_target_videos, str) and bool(raw_target_videos.strip()))
        or (isinstance(raw_target_videos, list) and len(raw_target_videos) > 0)
    )
    if task_platform == "xiaohongshu":
        target_videos = parse_xhs_note_targets(raw_target_videos, default_label=str(target_video_label))
        if has_raw_target_input and not target_videos:
            raise ServiceError(
                "未识别到有效的小红书笔记链接或笔记 ID，请粘贴 xiaohongshu.com/explore/...、rednote.com/explore/... 或 xhslink.com 短链"
            )
    else:
        target_videos = parse_douyin_video_targets(raw_target_videos, default_label=str(target_video_label))
        if has_raw_target_input and not target_videos:
            raise ServiceError(
                "未识别到有效的抖音视频链接或视频 ID，请粘贴 douyin.com/video/...、v.douyin.com/... 短链或 19 位视频 ID"
            )
    if target_videos and mode != "real":
        raise ServiceError("指定链接定向挖评仅支持「真实采集」模式，请先切换为真实采集")

    has_retry_videos = bool(
        (isinstance(incoming_config.get("retry_videos"), list) and incoming_config.get("retry_videos"))
        or (isinstance(incoming_config.get("retry_video_ids"), list) and incoming_config.get("retry_video_ids"))
    )
    raw_keywords = payload.get("keywords") or []
    if isinstance(raw_keywords, str):
        raw_keywords = [part.strip() for part in re.split(r"[,\n，]+", raw_keywords)]
    keywords: List[str] = []
    for keyword in raw_keywords:
        clean = _clean_text(keyword, 40)
        if clean and clean not in keywords:
            keywords.append(clean)
    if not keywords and not target_videos and not has_retry_videos:
        keywords = [row["keyword"] for row in conn.execute(
            "SELECT keyword FROM keywords WHERE enabled = 1 ORDER BY priority, id"
        )]
    if not keywords and not target_videos and not has_retry_videos:
        raise ServiceError("请至少选择一个启用中的关键词，或粘贴一条目标链接")
    settings = db.get_settings(conn)
    eff_province, eff_only_prov, locked_by_global = resolve_task_region_scope(
        settings,
        requested_only_target_province=incoming_config.get("only_target_province") if "only_target_province" in incoming_config else None,
        requested_province=incoming_config.get("target_province"),
    )
    defaults: Dict[str, Any] = {
        "platform": task_platform,
        "max_videos": int(settings.get("max_videos_per_keyword", 12)),
        "max_comments": int(settings.get("max_comments_per_video", 80)),
        "include_replies": True,
        "max_reply_expands": 5,
        "wait_captcha": True,
        "sort_type": "2" if task_platform == "xiaohongshu" else "0",
        "publish_time": "180" if task_platform == "xiaohongshu" else "0",
        "skip_recent_hours": 24,
        "comment_max_age_days": 30,
        "target_province": eff_province,
        "only_target_province": eff_only_prov,
        "region_locked_by_global": locked_by_global,
    }
    if task_platform == "xiaohongshu":
        raw_ed = str(incoming_config.get("xhs_site_edition") or settings.get("xhs_site_edition") or "cn").strip().lower()
        defaults["xhs_site_edition"] = raw_ed if raw_ed in VALID_XHS_EDITIONS else "cn"
    config = dict(defaults)
    if target_videos:
        config["target_videos"] = target_videos
        config["target_video_label"] = _clean_text(target_video_label, 40) or ("定向笔记" if task_platform == "xiaohongshu" else "定向视频")
    limits = {
        "max_videos": (1, 200),
        "max_comments": (1, 500),
        "skip_recent_hours": (0, 720),
        "max_reply_expands": (0, 20),
        "comment_max_age_days": (0, 3650),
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
    # 属地快照统一由 resolve_task_region_scope 决定（全局开启时禁止任务级放开跨省）
    config["target_province"] = eff_province
    config["only_target_province"] = eff_only_prov
    config["region_locked_by_global"] = locked_by_global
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
        clean_retry_videos: List[Dict[str, Any]] = []
        seen_rvids: set[str] = set()
        for entry in incoming_config["retry_videos"]:
            if not isinstance(entry, dict):
                continue
            vid = _clean_text(entry.get("video_id"), 80)
            url = _clean_text(entry.get("url"), 300)
            kw = _clean_text(entry.get("keyword"), 40)
            key = vid or url
            if key and key not in seen_rvids:
                seen_rvids.add(key)
                item_rv: Dict[str, Any] = {"video_id": vid, "keyword": kw}
                if url:
                    item_rv["url"] = url
                if entry.get("is_target_video"):
                    item_rv["is_target_video"] = True
                clean_retry_videos.append(item_rv)
        if clean_retry_videos:
            config["retry_videos"] = clean_retry_videos
            config["retry_video_ids"] = [item["video_id"] for item in clean_retry_videos if item.get("video_id")]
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
    ts_label = datetime.now().strftime("%m-%d %H:%M")
    plat_label = PLATFORM_LABELS.get(task_platform, "抖音")
    if target_videos and not keywords:
        unit = "篇笔记" if task_platform == "xiaohongshu" else "个视频"
        default_name = f"{plat_label}定向挖评 ({len(target_videos)}{unit}) · {ts_label}"
    elif target_videos and keywords:
        default_name = f"{plat_label}采集 + 定向内容 · {ts_label}"
    else:
        default_name = f"{'演示采集' if mode == 'demo' else f'{plat_label}采集'} · {ts_label}"
    name = _clean_text(payload.get("name"), 80) or default_name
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
    source_targets = [
        t for t in ((source.get("config") or {}).get("target_videos") or [])
        if isinstance(t, dict)
    ]
    source_target_keys: set[str] = set()
    for t in source_targets:
        tvid = _clean_text(t.get("video_id"), 80)
        turl = _clean_text(t.get("url"), 300)
        if tvid:
            source_target_keys.add(tvid)
        if turl:
            source_target_keys.add(turl)
    retry_keywords: List[str] = []
    retry_videos: List[Dict[str, Any]] = []
    seen_video_ids: set[str] = set()
    display_keywords: List[str] = []
    for entry in failed_items:
        if not isinstance(entry, dict):
            continue
        entry_type = str(entry.get("type") or "")
        kw = _clean_text(entry.get("keyword"), 40)
        vid = _clean_text(entry.get("video_id"), 80)
        url = _clean_text(entry.get("url"), 300)
        is_target = bool(
            entry.get("is_target_video")
            or (vid and vid in source_target_keys)
            or (url and url in source_target_keys)
        )
        if entry_type == "video" and (vid or url):
            dedup_key = vid or url
            if dedup_key not in seen_video_ids:
                seen_video_ids.add(dedup_key)
                rv_entry: Dict[str, Any] = {"video_id": vid, "keyword": kw}
                if url:
                    rv_entry["url"] = url
                if is_target:
                    rv_entry["is_target_video"] = True
                retry_videos.append(rv_entry)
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
        if source_targets and not retry_keywords:
            retry_videos = [{**dict(t), "is_target_video": True} for t in source_targets]
    if not display_keywords:
        display_keywords = list(source.get("keywords") or [])
    if not display_keywords and not retry_videos:
        raise ServiceError("原任务没有可重试的关键词或视频")
    retry_config = dict(source.get("config") or {})
    retry_config.pop("target_videos", None)
    retry_config["skip_recent_hours"] = 0
    retry_config["retry_keywords"] = retry_keywords
    if retry_videos:
        retry_config["retry_videos"] = retry_videos
        retry_config["retry_video_ids"] = [item["video_id"] for item in retry_videos if item.get("video_id")]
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


def _attach_task_batch_counts(conn: sqlite3.Connection, tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not tasks:
        return tasks
    task_ids = [int(t["id"]) for t in tasks]
    settings = db.get_settings(conn)
    prov_sql, prov_params = _province_scope_sql(settings, "l")
    marks = ",".join("?" for _ in task_ids)

    # 1) 本次新增线索统计（first_task_id）
    new_map: Dict[int, Tuple[int, int, int, int]] = {}
    for row in conn.execute(
        f"SELECT l.first_task_id AS tid, COUNT(*) AS total_c, "
        f"SUM(CASE WHEN l.exported_at = '' THEN 1 ELSE 0 END) AS unexp_c, "
        f"SUM(CASE WHEN l.is_noise = 0 AND l.is_creator = 0 THEN 1 ELSE 0 END) AS clean_c, "
        f"SUM(CASE WHEN l.is_noise = 0 AND l.is_creator = 0 AND l.exported_at = '' THEN 1 ELSE 0 END) AS clean_unexp_c "
        f"FROM leads l WHERE l.deleted_at = '' AND {prov_sql} AND l.first_task_id IN ({marks}) "
        f"GROUP BY l.first_task_id",
        prov_params + task_ids,
    ).fetchall():
        new_map[int(row["tid"])] = (
            int(row["total_c"] or 0),
            int(row["unexp_c"] or 0),
            int(row["clean_c"] or 0),
            int(row["clean_unexp_c"] or 0),
        )

    # 2) 本次全部命中线索统计（first_task_id 或 evidences.task_id）
    all_map: Dict[int, Tuple[int, int, int, int]] = {}
    for row in conn.execute(
        f"SELECT u.tid AS tid, COUNT(DISTINCT u.lead_id) AS total_c, "
        f"COUNT(DISTINCT CASE WHEN l.exported_at = '' THEN u.lead_id END) AS unexp_c, "
        f"COUNT(DISTINCT CASE WHEN l.is_noise = 0 AND l.is_creator = 0 THEN u.lead_id END) AS clean_c, "
        f"COUNT(DISTINCT CASE WHEN l.is_noise = 0 AND l.is_creator = 0 AND l.exported_at = '' THEN u.lead_id END) AS clean_unexp_c "
        f"FROM ("
        f"  SELECT first_task_id AS tid, id AS lead_id FROM leads WHERE first_task_id IN ({marks}) "
        f"  UNION "
        f"  SELECT task_id AS tid, lead_id FROM evidences WHERE task_id IN ({marks})"
        f") u "
        f"JOIN leads l ON l.id = u.lead_id "
        f"WHERE l.deleted_at = '' AND {prov_sql} "
        f"GROUP BY u.tid",
        task_ids + task_ids + prov_params,
    ).fetchall():
        all_map[int(row["tid"])] = (
            int(row["total_c"] or 0),
            int(row["unexp_c"] or 0),
            int(row["clean_c"] or 0),
            int(row["clean_unexp_c"] or 0),
        )

    for t in tasks:
        tid = int(t["id"])
        new_total, new_unexp, new_clean, new_clean_unexp = new_map.get(tid, (0, 0, 0, 0))
        all_total, all_unexp, all_clean, all_clean_unexp = all_map.get(tid, (0, 0, 0, 0))
        t["batch_counts"] = {
            "new_leads": new_total,
            "all_leads": all_total,
            "unexported_new": new_unexp,
            "exported_new": max(0, new_total - new_unexp),
            "unexported_all": all_unexp,
            "exported_all": max(0, all_total - all_unexp),
            "clean_new_leads": new_clean,
            "clean_all_leads": all_clean,
            "clean_unexported_new": new_clean_unexp,
            "clean_unexported_all": all_clean_unexp,
            "filtered_noise_new": max(0, new_total - new_clean),
            "filtered_noise_all": max(0, all_total - all_clean),
        }
    return tasks


def get_task(conn: sqlite3.Connection, task_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row:
        raise ServiceError("任务不存在")
    return _attach_task_batch_counts(conn, [_serialize_task(row)])[0]


def list_tasks(conn: sqlite3.Connection, limit: int = 30) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return _attach_task_batch_counts(conn, [_serialize_task(row) for row in rows])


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


def overview(conn: sqlite3.Connection, blind: Optional[Any] = None) -> Dict[str, Any]:
    from . import ops_features

    is_blind = _truthy(blind)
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
    grades = {"S": 0, "A": 0, "B": 0, "C": 0}
    for row in grade_rows:
        gkey = str(row["grade"] or "")
        if gkey in grades:
            grades[gkey] = row["c"]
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
        "AND l.grade IN ('S', 'A', 'B') AND l.status = 'new' AND l.is_creator = 0",
        scope_params,
    ).fetchone()["c"]
    noise_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.is_noise = 1", scope_params
    ).fetchone()["c"]
    creator_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.is_creator = 1", scope_params
    ).fetchone()["c"]
    clean_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.is_noise = 0 AND l.is_creator = 0", scope_params
    ).fetchone()["c"]
    filtered_junk_count = max(0, int(total) - int(clean_count))
    evidences = conn.execute(
        f"SELECT COUNT(*) AS c FROM evidences e JOIN leads l ON l.id = e.lead_id WHERE {scope}",
        scope_params,
    ).fetchone()["c"]
    unexported_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.exported_at = ''",
        scope_params,
    ).fetchone()["c"]
    exported_count = max(0, int(total) - int(unexported_count))
    dm_restricted_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.dm_status = 'restricted'",
        scope_params,
    ).fetchone()["c"]
    dm_open_count = conn.execute(
        f"SELECT COUNT(*) AS c FROM leads l WHERE {scope} AND l.dm_status = 'open'",
        scope_params,
    ).fetchone()["c"]
    fit_rows = conn.execute(
        f"SELECT l.school_fit AS fit, COUNT(*) AS c FROM leads l WHERE {scope} AND l.is_noise = 0 AND l.is_creator = 0 GROUP BY l.school_fit",
        scope_params,
    ).fetchall()
    fit_counts: Dict[str, int] = {key: 0 for key in SCHOOL_FIT_ORDER}
    for row in fit_rows:
        fk = str(row["fit"] or "general")
        if fk in fit_counts:
            fit_counts[fk] = int(row["c"] or 0)
    school_direct_count = fit_counts["direct"]
    school_high_count = fit_counts["high"]
    school_overflow_count = fit_counts["overflow"]
    school_mismatch_count = fit_counts["mismatch"]
    school_recommended_count = school_direct_count + school_high_count + school_overflow_count
    school_profile = parse_school_profile(settings)
    major_counter: Dict[str, int] = {m: 0 for m in school_profile["major_names"]}
    for mrow in conn.execute(
        f"SELECT l.matched_majors_json FROM leads l WHERE {scope} AND l.is_noise = 0 AND l.is_creator = 0 AND l.matched_majors_json != '[]'",
        scope_params,
    ).fetchall():
        for mname in _parse_json(mrow["matched_majors_json"], []):
            if mname:
                major_counter[mname] = major_counter.get(mname, 0) + 1
    school_majors = [
        {"name": name, "count": cnt}
        for name, cnt in sorted(major_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        if cnt > 0
    ]
    school_fits = [
        {"key": key, "name": SCHOOL_FIT_LABELS[key], "count": fit_counts[key]}
        for key in SCHOOL_FIT_ORDER
        if fit_counts[key] > 0
    ]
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
    platform_rows = {
        str(row["platform"] or "douyin"): int(row["c"])
        for row in conn.execute(
            f"SELECT COALESCE(NULLIF(platform, ''), 'douyin') AS platform, COUNT(*) AS c "
            f"FROM leads l WHERE {scope} GROUP BY platform",
            scope_params,
        )
    }
    platforms = [
        {"platform": p, "label": PLATFORM_LABELS.get(p, p), "count": platform_rows.get(p, 0)}
        for p in VALID_PLATFORMS
    ]
    recent_tasks = list_tasks(conn, 5)
    task_batches = [
        {
            "id": t["id"],
            "name": t["name"],
            "mode": t["mode"],
            "platform": str((t.get("config") or {}).get("platform") or "douyin"),
            "status": t["status"],
            "created_at": t["created_at"],
            "batch_counts": t.get("batch_counts") or {},
        }
        for t in list_tasks(conn, 30)
    ]
    enabled_keywords = conn.execute("SELECT COUNT(*) AS c FROM keywords WHERE enabled = 1").fetchone()["c"]
    total_keywords = conn.execute("SELECT COUNT(*) AS c FROM keywords").fetchone()["c"]
    conversion = round((statuses["converted"] / total) * 100, 1) if total else 0.0
    conversion_rankings = ops_features.compute_conversion_rankings(
        conn, scope, scope_params, settings, blind=is_blind
    )
    return {
        "app": {"name": APP_NAME},
        "kpis": {
            "total": total,
            "real": real,
            "demo": demo,
            "grade_s": grades["S"],
            "grade_a": grades["A"],
            "grade_sa": grades["S"] + grades["A"],
            "grade_b": grades["B"],
            "grade_c": grades["C"],
            "contact_count": contact_count,
            "has_contact": contact_count,
            "due_follow": due_follow,
            "priority_new": priority_new,
            "noise_count": noise_count,
            "creator_count": creator_count,
            "clean_count": int(clean_count),
            "filtered_junk_count": int(filtered_junk_count),
            "excluded_region": excluded_region,
            "trash_count": trash_count,
            "unexported_count": int(unexported_count),
            "exported_count": int(exported_count),
            "school_direct_count": int(school_direct_count),
            "school_high_count": int(school_high_count),
            "school_overflow_count": int(school_overflow_count),
            "school_recommended_count": int(school_recommended_count),
            "school_mismatch_count": int(school_mismatch_count),
            "dm_restricted_count": int(dm_restricted_count),
            "dm_open_count": int(dm_open_count),
            "today_new": today_new,
            "evidences": evidences,
            "converted": statuses["converted"],
            "conversion_rate": conversion,
        },
        "grades": grades,
        "statuses": statuses,
        "platforms": platforms,
        "regions": regions,
        "keywords": keywords,
        "personas": personas,
        "needs": needs,
        "years": years,
        "school_fits": school_fits,
        "school_majors": school_majors,
        "conversion": conversion_rankings,
        "tasks": recent_tasks,
        "task_batches": task_batches,
        "keywords_stats": {"enabled": enabled_keywords, "total": total_keywords},
        "settings": settings,
        "ip_scope": {"only_target_province": only_ip, "province": province, "excluded_region": excluded_region},
        "meta": {
            "provinces": PROVINCES,
            "today": _local_today_str(),
            "lead_scoring_version": get_lead_scoring_version(conn),
            "school_profile": {
                "name": school_profile["name"],
                "city": school_profile["city"],
                "major_names": school_profile["major_names"],
                "fit_labels": SCHOOL_FIT_LABELS,
            },
        },
    }


def conversion_rankings(conn: sqlite3.Connection, blind: Optional[Any] = None) -> Dict[str, Any]:
    """返回当前属地范围的转化漏斗及多维度转化排行（关键词、渠道、等级、专业群、14日趋势）。"""
    from . import ops_features

    settings = db.get_settings(conn)
    prov_sql, scope_params = _province_scope_sql(settings, "l")
    scope = f"l.deleted_at = '' AND {prov_sql}"
    return ops_features.compute_conversion_rankings(
        conn, scope, scope_params, settings, blind=_truthy(blind)
    )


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
    has_s_leads = any(str(row["grade"] or "") == "S" for row in rows)
    eval_grade_keys: Tuple[str, ...] = ("S", "A", "B", "C") if has_s_leads else GRADES
    if has_s_leads:
        grades = {g: blank() for g in eval_grade_keys}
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
    for grade in eval_grade_keys:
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
    fp_high_grades = ("S", "A") if has_s_leads else ("A",)
    false_positive = {
        "A": sum(grades[g]["labels"][key] for g in fp_high_grades for key in explicit_false_positive_keys)
    }
    missed = grades["B"]["labels"]["high_intent"] + grades["C"]["labels"]["high_intent"]
    # 误判明细：自动高意向（A 或 S+A）且人工明确判为误判，按人工标签分布拆分（不含“无法判断”）。
    false_positive_labels = {
        key: sum(grades[g]["labels"][key] for g in fp_high_grades) for key in explicit_false_positive_keys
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
    """按当前设置与已应用的线索池评分引擎重新计算全部线索（评分、分级与详细分类）。"""
    settings = db.get_settings(conn)
    scoring_ver = get_lead_scoring_version(conn)
    ids = [row["id"] for row in conn.execute("SELECT id FROM leads")]
    for lead_id in ids:
        _rescore_lead(conn, lead_id, settings, scoring_version=scoring_ver)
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
    "auto_complete_douyin_id": ("bool", None, None),
    "xhs_site_edition": ("choice", VALID_XHS_EDITIONS, None),
    "xhs_allow_text_region_fallback": ("bool", None, None),
    "target_school_name": ("text", 1, 60),
    "target_school_aliases": ("text", 0, 300),
    "target_school_city": ("text", 0, 30),
    "target_school_core_cities": ("text", 0, 120),
    "target_school_majors": ("text", 0, 500),
    "target_school_competitors": ("text", 0, 500),
    "target_school_excluded_majors": ("text", 0, 300),
    "target_school_logo": ("logo", 0, 500000),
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
        elif kind == "choice":
            choice_val = str(value or "").strip().lower()
            if choice_val not in (low or ()):
                raise ServiceError(f"设置项 {key} 取值无效")
            clean[key] = choice_val
        elif kind == "text":
            text_val = _clean_text(value, int(high or 300))
            if low and len(text_val) < int(low):
                raise ServiceError(f"设置项 {key} 不能为空")
            clean[key] = text_val
        elif kind == "logo":
            raw_logo = str(value or "").strip()
            if not raw_logo:
                clean[key] = ""
            else:
                if len(raw_logo) > int(high or 500000):
                    raise ServiceError("校徽图片过大，请上传小于 350KB 的 PNG/JPG/WebP/SVG 图片")
                if not re.match(
                    r"^data:image/(?:png|jpeg|jpg|webp|svg\+xml);base64,[A-Za-z0-9+/=\s]+$",
                    raw_logo,
                    re.IGNORECASE,
                ):
                    raise ServiceError("校徽仅支持 PNG、JPG、WebP 或 SVG 图片格式")
                clean[key] = raw_logo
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
    scoring_keys = {
        "target_year", "province", "grade_a", "grade_b",
        "target_school_name", "target_school_aliases", "target_school_city",
        "target_school_core_cities", "target_school_majors",
        "target_school_competitors", "target_school_excluded_majors",
    }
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
    existing_codes = {
        str(r["version_code"])
        for r in conn.execute("SELECT version_code FROM scoring_rule_versions").fetchall()
    }
    if {LEGACY_V3_VERSION_CODE, DEFAULT_V4_VERSION_CODE, SCHOOL_V4_VERSION_CODE}.issubset(existing_codes):
        return
    now_ts = _now()
    has_active = conn.execute("SELECT 1 FROM scoring_rule_versions WHERE is_active = 1 LIMIT 1").fetchone()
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


def get_lead_scoring_version(conn: sqlite3.Connection) -> Dict[str, Any]:
    """返回当前正在主线索池生效的评分规则版本（未显式应用前默认旧版 v3 基线）。"""
    _ensure_builtin_scoring_versions(conn)
    saved_id = db.get_meta(conn, "lead_scoring_version_id")
    if saved_id not in (None, ""):
        try:
            row = conn.execute(
                "SELECT * FROM scoring_rule_versions WHERE id = ?", (int(saved_id),)
            ).fetchone()
            if row:
                return _serialize_scoring_version(row)
        except (TypeError, ValueError):
            pass
    legacy = conn.execute(
        "SELECT * FROM scoring_rule_versions WHERE version_code = ? LIMIT 1",
        (LEGACY_V3_VERSION_CODE,),
    ).fetchone()
    if legacy:
        return _serialize_scoring_version(legacy)
    first = conn.execute("SELECT * FROM scoring_rule_versions ORDER BY id ASC LIMIT 1").fetchone()
    return _serialize_scoring_version(first)


def apply_scoring_version(conn: sqlite3.Connection, target: Any) -> Dict[str, Any]:
    """将指定评分规则版本正式应用到主线索池并重算全部线索（不影响人工标注、跟进状态与导出记录）。"""
    _ensure_builtin_scoring_versions(conn)
    row = None
    if isinstance(target, int) or (isinstance(target, str) and target.strip().isdigit()):
        row = conn.execute("SELECT * FROM scoring_rule_versions WHERE id = ?", (int(target),)).fetchone()
    else:
        code = _clean_text(target, 40)
        if code:
            row = conn.execute("SELECT * FROM scoring_rule_versions WHERE version_code = ?", (code,)).fetchone()
    if not row:
        raise ServiceError("目标评分规则版本不存在")

    ver_id = int(row["id"])
    conn.execute("UPDATE scoring_rule_versions SET is_active = 0")
    conn.execute("UPDATE scoring_rule_versions SET is_active = 1 WHERE id = ?", (ver_id,))
    db.set_meta(conn, "lead_scoring_version_id", ver_id)
    if str(row["engine"]) == ENGINE_V4:
        db.set_meta(conn, "compare_v4_version_id", ver_id)

    rescored = rescore_all(conn)
    applied = _serialize_scoring_version(
        conn.execute("SELECT * FROM scoring_rule_versions WHERE id = ?", (ver_id,)).fetchone()
    )
    return {
        "version": applied,
        "rescored": rescored,
        **list_scoring_versions(conn),
    }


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
    lead_scoring_version = get_lead_scoring_version(conn)
    return {
        "versions": versions,
        "active_version": active_version,
        "active_v4_version": active_v4_version,
        "lead_scoring_version": lead_scoring_version,
        "default_v4_config": default_v4_config(),
        "school_v4_config": school_v4_config(),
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
        **({"school_mode": True} if _truthy(payload.get("school_mode")) else {}),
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

    lead_scoring_ver = get_lead_scoring_version(conn)
    lead_uses_v4 = lead_scoring_ver.get("engine") == ENGINE_V4

    all_compared: List[Dict[str, Any]] = []
    for row in rows:
        lid = int(row["id"])
        ev_list = ev_map.get(lid, [])
        for ev in ev_list:
            ev.setdefault("nickname", row["nickname"])
        manual_creator = row["manual_creator"]
        effective_creator = bool(manual_creator) if manual_creator is not None else bool(row["is_creator"])
        if lead_uses_v4 or str(row["grade"] or "").upper() not in legacy_grades:
            v3_base = score_lead(ev_list, settings, is_creator=effective_creator)
            old_score = int(v3_base["score"])
            old_grade = str(v3_base["grade"]).upper()
            old_signals = list(v3_base.get("signals") or [])
        else:
            old_score = int(row["score"] or 0)
            old_grade = str(row["grade"] or "C").upper()
            old_signals = _parse_json(row["signals_json"], [])
        if old_grade not in legacy_grades:
            old_grade = "C"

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
                "school_bonus": v4_res.get("school_bonus", 0),
                "school_adjustment": v4_res.get("school_adjustment"),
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
