from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import db, platform_utils, service, stopflag  # noqa: E402
from app.config import LOG_DIR, XHS_PROFILE_DIR, XHS_SITE_EDITIONS  # noqa: E402
from app.scoring import (  # noqa: E402
    CITY_TO_PROVINCE,
    HUNAN_COLLEGES_RE,
    PROVINCES,
    detect_mentioned_region,
    normalize_ip_location,
    parse_school_profile,
)

platform_utils.ensure_utf8_stdio()

_NOTE_EDU_TOPIC_RE = re.compile(
    r"(?:单招|高职|大专|专科|职院|职业学院|职业技术学院|职业技术大学|职业大学|高专|"
    r"中专|中职|职高|技校|技师学院|三校生|对口升学|升学|招生|报考|志愿|录取|分数线|"
    r"学考|滑档|保底|兜底|补录|民办(?:高校|院校|学校|大专|高职|单招)|"
    r"公办(?:高校|院校|学校|大专|高职|单招)|学费|宿舍|校园|校考|面试|备考|考纲|"
    r"真题|信息港|职教城|专升本|高职扩招|高考|复读)"
)

RISK_WORDS = (
    "安全限制",
    "当前网络存在风险",
    "请完成验证",
    "滑块验证",
    "拖动滑块",
    "访问频繁",
    "操作频繁",
    "账号异常",
    "休息一下",
    "网络环境异常",
    "请切换可靠网络",
)
LOGIN_WALL_WORDS = (
    "登录后查看",
    "登录后看到",
    "登录后推荐",
    "请先登录",
    "Sign in to view",
    "Log in to view",
)
GONE_WORDS = (
    "你访问的页面不见了",
    "笔记不存在",
    "当前笔记暂时无法浏览",
    "页面不存在",
    "笔记已被作者删除",
    "该笔记不可见",
)

PROFILE_BUSY_MESSAGE = (
    "小红书专用浏览器已被占用。请关闭雷达打开的小红书登录或采集窗口，稍后再试。"
    "无需退出日常浏览器或抖音窗口。"
)


class StopRequested(Exception):
    pass


class CaptchaTimeout(Exception):
    pass


class LoginExpiredError(Exception):
    pass


class PlaywrightUnavailable(RuntimeError):
    pass


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_stop() -> None:
    if stopflag.is_stop_requested():
        raise StopRequested()


def _sleep(seconds: float) -> None:
    deadline = time.time() + max(0.0, float(seconds))
    while time.time() < deadline:
        _check_stop()
        time.sleep(min(0.25, max(0.0, deadline - time.time())))


def _profile_in_use(exc: Exception) -> bool:
    detail = str(exc).lower()
    return any(
        marker in detail
        for marker in (
            "正在现有的浏览器会话中打开",
            "opening in existing browser session",
            "processsingleton",
            "singletonlock",
            "user data directory is already in use",
        )
    )


def get_edition_info(edition: Optional[str] = None) -> Dict[str, str]:
    ed = str(edition or "cn").strip().lower()
    if ed not in XHS_SITE_EDITIONS:
        ed = "cn"
    info = dict(XHS_SITE_EDITIONS[ed])
    info["edition"] = ed
    return info


def parse_xhs_timestamp(val: Any, now: Optional[datetime] = None) -> Optional[datetime]:
    """解析小红书笔记/评论的各种时间格式为带 UTC 时区的 datetime。"""
    if val is None or val == "":
        return None
    ref = now or datetime.now().astimezone()
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=ref.tzinfo).astimezone(timezone.utc)
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts <= 0:
            return None
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    s = str(val).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10,13}", s):
        ts = float(s)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except Exception:
            return None
    s = re.sub(r"^(?:编辑于|发布于)\s*", "", s).strip()
    m = re.search(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:[日\sT]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if m:
        try:
            dt = datetime(
                int(m.group(1)),
                int(m.group(2)),
                int(m.group(3)),
                int(m.group(4) or 0),
                int(m.group(5) or 0),
                int(m.group(6) or 0),
                tzinfo=ref.tzinfo,
            )
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    if "刚刚" in s or "分钟前" in s or "小时前" in s or "今天" in s:
        m_hr = re.search(r"(\d+)\s*小时前", s)
        if m_hr:
            return (ref - timedelta(hours=int(m_hr.group(1)))).astimezone(timezone.utc)
        m_min = re.search(r"(\d+)\s*分钟前", s)
        if m_min:
            return (ref - timedelta(minutes=int(m_min.group(1)))).astimezone(timezone.utc)
        return ref.astimezone(timezone.utc)
    if "昨天" in s:
        return (ref - timedelta(days=1)).astimezone(timezone.utc)
    if "前天" in s:
        return (ref - timedelta(days=2)).astimezone(timezone.utc)
    m_day = re.search(r"(\d+)\s*天前", s)
    if m_day:
        return (ref - timedelta(days=int(m_day.group(1)))).astimezone(timezone.utc)
    m_md = re.search(r"(?<!\d)(\d{1,2})[-/月](\d{1,2})日?(?!\d)", s)
    if m_md:
        try:
            dt = datetime(ref.year, int(m_md.group(1)), int(m_md.group(2)), tzinfo=ref.tzinfo)
            if dt > ref + timedelta(days=2):
                dt = datetime(ref.year - 1, int(m_md.group(1)), int(m_md.group(2)), tzinfo=ref.tzinfo)
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def _iso_or_empty(val: Any) -> str:
    dt = parse_xhs_timestamp(val)
    return dt.isoformat(timespec="seconds") if dt else ""


def _int_like(v: Any) -> int:
    if v is None or v == "":
        return 0
    if isinstance(v, int):
        return max(0, v)
    s = str(v).strip().lower()
    if s.endswith("万") or s.endswith("w"):
        try:
            return max(0, int(float(s[:-1]) * 10000))
        except ValueError:
            return 0
    try:
        return max(0, int(float(s)))
    except ValueError:
        return 0


def _note_is_relevant(title: str, desc: str, tags: List[str], school_profile: Dict[str, Any]) -> bool:
    blob = " ".join([title or "", desc or "", " ".join(tags or [])])
    if not blob.strip():
        return True
    if _NOTE_EDU_TOPIC_RE.search(blob):
        return True
    if HUNAN_COLLEGES_RE.search(blob):
        return True
    for term in (school_profile.get("all_school_terms") or ()):
        if term and term in blob:
            return True
    return False


def _detect_provinces_in_text(text: str) -> Set[str]:
    found: Set[str] = set()
    s = str(text or "")
    if not s:
        return found
    for prov in PROVINCES:
        if prov and prov in s:
            found.add(prov)
    for city, prov in CITY_TO_PROVINCE.items():
        if city and city in s:
            found.add(prov)
    if HUNAN_COLLEGES_RE.search(s):
        found.add("湖南")
    return found


def _comment_passes_region_filter(
    *,
    ip_location: str,
    comment_text: str,
    note_context_text: str,
    target_province: str,
    only_target_province: bool,
    allow_text_fallback: bool,
) -> Tuple[bool, str]:
    """判断小红书评论是否符合目标省份口径。返回 (是否保留, 补充说明)。

    - 有真实 ip_location（大陆版 xiaohongshu.com）：严格与抖音一致，仅保留目标省份。
    - 缺失 ip_location（海外版 rednote.com 隐藏 IP）：
      1) 若评论或帖子明确指向其他省份且未提及目标省，直接过滤；
      2) 若开启 allow_text_fallback 且评论或帖子上下文明确提及目标省（湖南/地市/省内院校），放行。
    """
    if not only_target_province or not target_province:
        return True, ""
    norm_ip = normalize_ip_location(ip_location)
    if norm_ip:
        if norm_ip.startswith(target_province):
            return True, "ip_match"
        return False, f"ip_other:{norm_ip}"
    # 缺失 IP（主要为海外版 rednote.com）
    if not allow_text_fallback:
        return False, "ip_missing"
    comment_provs = _detect_provinces_in_text(comment_text)
    if comment_provs and target_province not in comment_provs:
        return False, f"comment_other:{','.join(sorted(comment_provs))}"
    note_provs = _detect_provinces_in_text(note_context_text)
    all_provs = comment_provs | note_provs
    if target_province in all_provs:
        return True, "text_fallback"
    if note_provs and target_province not in note_provs:
        return False, f"note_other:{','.join(sorted(note_provs))}"
    return False, "no_province_signal"


def _filter_and_normalize_comments(
    raw_comments: List[Dict[str, Any]],
    *,
    note_id: str,
    note_url: str,
    note_title: str,
    note_desc: str,
    note_tags: List[str],
    note_author_id: str,
    note_author_name: str,
    keyword: str,
    origin: str,
    target_province: str,
    only_target_province: bool,
    allow_text_fallback: bool,
    comment_max_age_days: int,
    max_comments: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """只保留评论区潜在学生（严格排除笔记作者本人）、过滤超期评论与非目标省份评论。"""
    records: List[Dict[str, Any]] = []
    counters = {
        "seen": 0,
        "skipped_author": 0,
        "skipped_old": 0,
        "filtered_region": 0,
    }
    seen_keys: Set[str] = set()
    now_utc = datetime.now(timezone.utc)
    note_context = " ".join([note_title or "", note_desc or "", " ".join(note_tags or []), keyword or ""])
    note_author_id_clean = str(note_author_id or "").strip()
    note_author_name_clean = str(note_author_name or "").strip()

    for c in raw_comments:
        content = re.sub(r"\s+", " ", str(c.get("content") or "")).strip()
        if not content:
            continue
        cid = str(c.get("comment_id") or "").strip()
        aid = str(c.get("author_id") or "").strip()
        aname = str(c.get("author_name") or "").strip()
        dedup = cid or f"{aid}|{aname}|{content[:60]}"
        if dedup in seen_keys:
            continue
        seen_keys.add(dedup)
        counters["seen"] += 1

        # 1. 作者不算：严格排除笔记作者本人的评论/回复
        if (note_author_id_clean and aid and aid == note_author_id_clean) or (
            note_author_name_clean and aname and aname == note_author_name_clean
        ):
            counters["skipped_author"] += 1
            continue

        # 2. 评论新鲜度过滤
        pub_dt = parse_xhs_timestamp(c.get("created_at"))
        pub_iso = pub_dt.isoformat(timespec="seconds") if pub_dt else ""
        if comment_max_age_days > 0 and pub_dt is not None:
            age_days = (now_utc - pub_dt).days
            if age_days > comment_max_age_days:
                counters["skipped_old"] += 1
                continue

        # 3. 省份/地域过滤
        ip_loc = normalize_ip_location(str(c.get("ip_location") or ""))
        ok_region, _reason = _comment_passes_region_filter(
            ip_location=ip_loc,
            comment_text=content,
            note_context_text=note_context,
            target_province=target_province,
            only_target_province=only_target_province,
            allow_text_fallback=allow_text_fallback,
        )
        if not ok_region:
            counters["filtered_region"] += 1
            continue

        profile_url = f"{origin}/user/profile/{aid}" if aid else ""
        records.append(
            {
                "platform": "xiaohongshu",
                "source": "xhs_collector",
                "data_mode": "real",
                "platform_user_id": aid,
                "author_id": aid,
                "nickname": aname or "小红书用户",
                "avatar_url": str(c.get("author_avatar") or "").strip(),
                "profile_url": profile_url,
                "ip_location": ip_loc,
                "author_region": ip_loc,
                "keyword": keyword,
                "video_id": note_id,
                "video_url": note_url,
                "video_title": note_title,
                "text": content,
                "like_count": _int_like(c.get("like_count")),
                "platform_comment_id": cid,
                "comment_published_at": pub_iso,
                "captured_at": now_iso(),
                "is_creator": False,
                "note_region_hint": target_province if (not ip_loc and _reason == "text_fallback") else "",
            }
        )
        if max_comments > 0 and len(records) >= max_comments:
            break

    return records, counters


# ============================================================
# Playwright 页面脚本与辅助函数
# ============================================================
PROBE_LOGIN_JS = r"""
async () => {
  const out = {logged_in: false, guest: null, user_id: '', via: '', url: location.href};
  const urls = ['/api/sns/web/v2/user/me'];
  const host = location.hostname || '';
  if (host.includes('rednote.com')) {
    urls.push('https://webapi.rednote.com/api/sns/web/v2/user/me');
    urls.push('https://edith.rednote.com/api/sns/web/v2/user/me');
  }
  if (host.includes('xiaohongshu.com') || host.includes('rednote.com')) {
    urls.push('https://edith.xiaohongshu.com/api/sns/web/v2/user/me');
  }
  for (const u of urls) {
    try {
      const r = await fetch(u, {credentials: 'include'});
      if (r.ok) {
        const j = await r.json();
        const d = (j && j.data) || {};
        if (d.guest === false || (d.user_id && d.guest !== true)) {
          return {logged_in: true, guest: false, user_id: d.user_id || '', via: 'api:' + u, url: location.href};
        }
        if (d.guest === true) out.guest = true;
      }
    } catch (e) {}
  }
  try {
    const st = window.__INITIAL_STATE__;
    const u = st && st.user;
    const info = u && (u.userInfo || u.userPageData || u.info);
    const uid = (info && (info.userId || info.user_id || info.id)) || '';
    const logged = (u && (u.loggedIn === true || u.isLogin === true)) || (uid && !(info && info.guest));
    if (logged && uid) {
      return {logged_in: true, guest: false, user_id: String(uid), via: 'state', url: location.href};
    }
  } catch (e) {}
  try {
    const links = Array.from(document.querySelectorAll('a[href*="/user/profile/"]'));
    for (const a of links) {
      const href = a.getAttribute('href') || '';
      const m = href.match(/\/user\/profile\/([0-9a-zA-Z]+)/);
      const text = (a.innerText || a.textContent || '').trim();
      if (m && (text === '我' || text === 'Me' || a.closest('nav, .side-bar, .sidebar, ul.channel-list'))) {
        const hasLoginModal = !!document.querySelector('.login-container, .login-modal, [class*="login-modal"]');
        if (!hasLoginModal) {
          return {logged_in: true, guest: false, user_id: m[1], via: 'dom', url: location.href};
        }
      }
    }
  } catch (e) {}
  return out;
}
"""

SEARCH_CARDS_JS = r"""
() => {
  const txt = (el) => el ? (el.innerText || el.textContent || '').trim() : '';
  const cards = Array.from(document.querySelectorAll('section.note-item, div.note-item'));
  const seen = new Set();
  const out = [];
  for (const card of cards) {
    const anchors = Array.from(card.querySelectorAll('a[href]'));
    let href = '';
    for (const a of anchors) {
      const h = a.getAttribute('href') || '';
      if (/\/(explore|search_result|discovery\/item|notes?)\//.test(h) && !/\/user\/profile/.test(h)) {
        if (h.includes('xsec_token=')) {
          href = h;
          break;
        }
        if (!href) href = h;
      }
    }
    if (!href) continue;
    let note_id = '', xsec_token = '';
    try {
      const u = new URL(href, location.origin);
      const parts = u.pathname.split('/').filter(Boolean);
      note_id = parts[parts.length - 1] || '';
      xsec_token = u.searchParams.get('xsec_token') || '';
      href = u.toString();
    } catch (e) { continue; }
    if (!note_id || seen.has(note_id)) continue;
    seen.add(note_id);
    const titleEl = card.querySelector('a.title, .footer .title, .title');
    const title = txt(titleEl).replace(/\s+/g, ' ');
    const authorEl = card.querySelector('.author .name, .author-wrapper .name, .author-wrapper .info .name, .author');
    let author = txt(authorEl).replace(/\s+/g, ' ');
    if (authorEl && authorEl.classList && authorEl.classList.contains('author')) {
      const inner = authorEl.querySelector('.name, .username');
      if (inner) author = txt(inner).replace(/\s+/g, ' ');
    }
    out.push({note_id, xsec_token, title, author_name: author, note_url: href});
  }
  return out;
}
"""

DETAIL_DOM_JS = r"""
() => {
  const txt = (el) => el ? (el.innerText || el.textContent || '').trim() : '';
  const q = (sel) => document.querySelector(sel);
  const all = (sel) => Array.from(document.querySelectorAll(sel));
  let state = null;
  try {
    const st = window.__INITIAL_STATE__;
    if (st && st.note && st.note.noteDetailMap) {
      const map = st.note.noteDetailMap;
      const keys = Object.keys(map).filter(k => k && k !== 'null' && k !== 'undefined');
      const urlMatch = (location.pathname || '').match(/\/(?:explore|discovery\/item)\/([0-9a-zA-Z]{16,32})/);
      const urlNid = urlMatch ? urlMatch[1] : '';
      let chosenKey = (urlNid && map[urlNid]) ? urlNid : '';
      if (!chosenKey) {
        for (const k of keys) {
          const entry = map[k];
          const cand = entry && (entry.note || entry);
          if (cand && (cand.noteId || cand.id || cand.title || cand.desc)) {
            chosenKey = k;
            break;
          }
        }
      }
      if (chosenKey) {
        const first = map[chosenKey];
        const n = first && (first.note || first);
        if (n) {
          const commentsObj = first.comments || {};
          state = {
            note_id: n.noteId || n.id || chosenKey,
            title: n.title || '',
            desc: n.desc || '',
            author_id: (n.user && (n.user.userId || n.user.id)) || '',
            author_name: (n.user && (n.user.nickname || n.user.nickName || n.user.name)) || '',
            time: n.time || null,
            ip_location: n.ipLocation || '',
            tags: (n.tagList || []).map(t => t.name).filter(Boolean),
            comments: (commentsObj.list || []).map(c => ({
              comment_id: c.id || '',
              content: c.content || '',
              author_name: (c.userInfo && (c.userInfo.nickname || c.userInfo.name)) || '',
              author_id: (c.userInfo && (c.userInfo.userId || c.userInfo.id)) || '',
              author_avatar: (c.userInfo && (c.userInfo.image || c.userInfo.avatar)) || '',
              ip_location: c.ipLocation || (c.userInfo && c.userInfo.ipLocation) || '',
              like_count: c.likeCount !== undefined ? c.likeCount : (c.like_count !== undefined ? c.like_count : 0),
              created_at: c.createTime || c.time || '',
              sub: (c.subComments || []).map(r => ({
                comment_id: r.id || '',
                content: r.content || '',
                author_name: (r.userInfo && (r.userInfo.nickname || r.userInfo.name)) || '',
                author_id: (r.userInfo && (r.userInfo.userId || r.userInfo.id)) || '',
                author_avatar: (r.userInfo && (r.userInfo.image || r.userInfo.avatar)) || '',
                ip_location: r.ipLocation || (r.userInfo && r.userInfo.ipLocation) || '',
                like_count: r.likeCount !== undefined ? r.likeCount : 0,
                created_at: r.createTime || r.time || '',
              }))
            })),
          };
        }
      }
    }
  } catch (e) {}
  const authorLink = q('.author-container a[href*="/user/profile/"], .note-user a[href*="/user/profile/"]');
  const authorHref = authorLink ? (authorLink.getAttribute('href') || '') : '';
  const authorIdMatch = authorHref.match(/\/user\/profile\/([0-9a-zA-Z]+)/);
  const dom = {
    title: txt(q('#detail-title')) || txt(q('.note-content .title')) || txt(q('.note-scroller .title')),
    desc: txt(q('#detail-desc')) || txt(q('#detail-content .note-text')) || txt(q('#detail-content .desc')),
    author_id: authorIdMatch ? authorIdMatch[1] : '',
    author_name: txt(q('.author-container .username')) || txt(q('.note-user .name')) || txt(q('#detailNickname')),
    time: txt(q('.bottom-container .date')) || txt(q('.note-scroller .date')),
    tags: all('#detail-content a.tag, #detail-desc a, a#hash-tag, .note-scroller a.tag').map(a => txt(a).replace(/^#/, '')).filter(Boolean),
    comments: all('.comments-container .comment-item, .comment-item').map(c => {
      const a = c.querySelector('a[href*="/user/profile/"]');
      const href = a ? (a.getAttribute('href') || '') : '';
      const m = href.match(/\/user\/profile\/([0-9a-zA-Z]+)/);
      return {
        comment_id: c.getAttribute('data-id') || c.id || '',
        content: txt(c.querySelector('.content .note-text, .note-text, .content')),
        author_name: txt(c.querySelector('.author .name, .author-wrapper .name, .name')),
        author_id: m ? m[1] : '',
        ip_location: txt(c.querySelector('.date .location, .ip-location')),
        like_count: txt(c.querySelector('.like .count, .like-wrapper .count')),
        created_at: txt(c.querySelector('.date span:first-child, .date')),
      };
    }),
  };
  return {state, dom, url: location.href};
}
"""


def _parse_comment_api(comments_json: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    def add(c: Any) -> None:
        if not isinstance(c, dict):
            return
        ui = c.get("user_info") or c.get("userInfo") or {}
        out.append(
            {
                "comment_id": str(c.get("id") or ""),
                "content": c.get("content") or "",
                "author_name": ui.get("nickname") or ui.get("name") or "",
                "author_id": str(ui.get("user_id") or ui.get("userId") or ui.get("id") or ""),
                "author_avatar": ui.get("image") or ui.get("avatar") or "",
                "ip_location": c.get("ip_location") or c.get("ipLocation") or ui.get("ipLocation") or "",
                "like_count": _int_like(c.get("like_count") if c.get("like_count") is not None else c.get("likeCount")),
                "created_at": c.get("create_time") or c.get("createTime") or c.get("time") or "",
            }
        )

    for c in comments_json or []:
        add(c)
        for r in (c.get("sub_comments") or c.get("subComments") or []):
            add(r)
    return out


def _probe_page(page: Any) -> Dict[str, Any]:
    try:
        res = page.evaluate(PROBE_LOGIN_JS)
        if isinstance(res, dict):
            return res
    except Exception as exc:
        return {"logged_in": False, "error": str(exc)}
    return {"logged_in": False}


def _page_body_text(page: Any) -> str:
    try:
        return str(page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''") or "")
    except Exception:
        return ""


def _detect_wall(page: Any) -> Optional[str]:
    if page.is_closed():
        return None
    txt = _page_body_text(page)
    for w in RISK_WORDS:
        if w in txt:
            return "risk"
    try:
        has_modal = bool(
            page.evaluate(
                "() => !!document.querySelector('.login-container, .login-modal, [class*=\"login-modal\"]')"
            )
        )
    except Exception:
        has_modal = False
    if has_modal:
        return "login"
    for w in LOGIN_WALL_WORDS:
        if w in txt and ("扫码" in txt or "手机号登录" in txt or "Sign in" in txt):
            st = _probe_page(page)
            if not st.get("logged_in"):
                return "login"
    return None


@contextmanager
def open_xhs_context(*, headless: bool = False):
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:
        raise PlaywrightUnavailable(f"未安装 Playwright，{platform_utils.install_hint_text()}") from exc

    XHS_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    launch_target = {} if headless else platform_utils.browser_launch_kwargs()
    pw = sync_playwright().start()
    ctx = None
    try:
        kwargs: Dict[str, Any] = {
            "user_data_dir": str(XHS_PROFILE_DIR),
            "headless": headless,
            "viewport": {"width": 1366, "height": 900},
            "locale": "zh-CN",
            "timezone_id": "Asia/Shanghai",
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            **launch_target,
        }
        try:
            ctx = pw.chromium.launch_persistent_context(**kwargs)
        except Exception as exc:
            if _profile_in_use(exc):
                raise RuntimeError(PROFILE_BUSY_MESSAGE) from exc
            kwargs.pop("channel", None)
            kwargs.pop("executable_path", None)
            ctx = pw.chromium.launch_persistent_context(**kwargs)
        ctx.set_default_timeout(15000)
        try:
            ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
        except Exception:
            pass
        yield ctx
    finally:
        try:
            if ctx is not None:
                ctx.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


def _wait_xhs_login_close(ctx: Any, info: Dict[str, str]) -> None:
    """等待用户完成小红书登录并关闭弹出的 Chrome 窗口。

    注意：Playwright 同步 API 只有在调用 Playwright 方法（如 wait_for_timeout / wait_for_event）
    时才会驱动底层事件循环更新 ctx.pages 与 is_closed()；若仅使用 time.sleep()，
    在检测到登录成功后停止轮询页面，会导致用户关闭窗口后脚本永远无法感知而挂起。
    """
    ctx_closed = False

    def _on_ctx_close(*_args: Any) -> None:
        nonlocal ctx_closed
        ctx_closed = True

    try:
        ctx.on("close", _on_ctx_close)
    except Exception:
        pass

    detected_once = False
    while not ctx_closed:
        try:
            pages = [p for p in ctx.pages if not p.is_closed()]
        except Exception:
            break
        if not pages:
            break

        if not detected_once:
            for cand in reversed(pages):
                if ctx_closed or cand.is_closed():
                    continue
                st = _probe_page(cand)
                if st.get("logged_in"):
                    detected_once = True
                    final_url = str(st.get("url") or getattr(cand, "url", "") or "")
                    actual_ed = (
                        "global"
                        if "rednote.com" in final_url
                        else ("cn" if "xiaohongshu.com" in final_url else info["edition"])
                    )
                    if actual_ed != info["edition"]:
                        with db.session() as conn:
                            db.update_settings(conn, {"xhs_site_edition": actual_ed})
                        info = get_edition_info(actual_ed)
                        log(f"检测到账号跳转至{info['label']}（{info['host']}），已同步切换设置。")
                    log(
                        f"已检测到小红书登录成功 [{info['label']}]（user_id={st.get('user_id') or '-'}），"
                        "关闭窗口后即可开始采集。"
                    )
                    break

        try:
            pages = [p for p in ctx.pages if not p.is_closed()]
        except Exception:
            break
        if not pages or ctx_closed:
            break

        if detected_once:
            # 登录已检测到：直接用 Playwright 事件阻塞等待窗口/标签关闭，实时感知关闭并退出
            try:
                pages[0].wait_for_event("close", timeout=0)
            except Exception:
                # 浏览器直接退出或目标已关闭
                if ctx_closed:
                    break
        else:
            # 未登录前：使用 Playwright wait_for_timeout 泵动事件循环，避免关闭窗口后假死
            try:
                pages[0].wait_for_timeout(1200)
            except Exception:
                if ctx_closed:
                    break


def interactive_login(*, wait_close: bool = False, edition: Optional[str] = None) -> int:
    """打开独立 Chrome 窗口扫码登录小红书（大陆版 xiaohongshu.com 或海外版 rednote.com）。"""
    db.init_db()
    with db.session() as conn:
        settings = db.get_settings(conn)
    ed = edition or str(settings.get("xhs_site_edition") or "cn")
    info = get_edition_info(ed)
    log(f"正在打开小红书登录窗口 [{info['label']} · {info['host']}] …")
    with open_xhs_context(headless=False) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(f"{info['origin']}/explore", wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            log(f"打开页面提示：{exc}")
        if wait_close:
            log("请在弹出的 Chrome 窗口完成扫码登录；登录成功后直接关闭该窗口即可自动保存。")
            try:
                _wait_xhs_login_close(ctx, info)
            except (KeyboardInterrupt, Exception):
                pass
            log("小红书登录窗口已关闭，登录状态已保存。")
        else:
            log("请在弹出的 Chrome 窗口扫码登录，完成后回到终端按回车退出并保存登录状态。")
            try:
                input()
            except EOFError:
                pass
    return 0


def _apply_search_filters(page: Any, *, sort_type: str, publish_time: str, on_before_click: Any = None) -> bool:
    sort_labels = ["最新", "Latest"] if str(sort_type) == "2" else (["最多点赞", "Most liked"] if str(sort_type) == "1" else [])
    time_map = {
        "1": ["一天内", "Within a day", "1天内"],
        "7": ["一周内", "Within a week", "7天内"],
        "180": ["半年内", "Within half a year", "6个月内"],
    }
    time_labels = time_map.get(str(publish_time), [])
    if not sort_labels and not time_labels:
        return False
    try:
        if callable(on_before_click):
            on_before_click()
        applied = page.evaluate(
            r"""async ({sortLabels, timeLabels}) => {
                const sleep = (ms) => new Promise(r => setTimeout(r, ms));
                const txt = (el) => (el && (el.innerText || el.textContent) || '').trim();
                const visible = (el) => {
                    if (!el) return false;
                    const st = getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                };
                const clickByText = (labels) => {
                    if (!labels || !labels.length) return '';
                    for (const el of document.querySelectorAll('button, span, div, li, a')) {
                        if (el.children.length > 2) continue;
                        const t = txt(el);
                        if (labels.includes(t) && visible(el)) { el.click(); return t; }
                    }
                    return '';
                };
                const filterBtn = Array.from(document.querySelectorAll('button, span, div')).find(el => {
                    if (el.children.length > 2) return false;
                    const t = txt(el);
                    return (t === '筛选' || t === 'Filter' || t === 'Filters') && visible(el);
                });
                if (filterBtn) {
                    filterBtn.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
                    filterBtn.click();
                    await sleep(450);
                }
                const out = [];
                const s = clickByText(sortLabels);
                if (s) { out.push(s); await sleep(350); }
                const tm = clickByText(timeLabels);
                if (tm) { out.push(tm); await sleep(350); }
                return out;
            }""",
            {"sortLabels": sort_labels, "timeLabels": time_labels},
        )
        if isinstance(applied, list) and applied:
            log(f"  已应用搜索页筛选：{' / '.join(applied)}")
            _sleep(2.2)
            return True
    except Exception:
        pass
    return False


def _wait_manual_verification(page: Any, task_id: int, stats: Dict[str, Any], wait_seconds: int = 90) -> bool:
    with db.session() as conn:
        service.update_task(
            conn,
            task_id,
            status="waiting_verification",
            stats={**stats, "message": "检测到小红书安全验证，请在弹出的 Chrome 窗口手动完成验证…"},
        )
    log(f"检测到小红书安全验证，暂停等待人工完成（最长 {wait_seconds}s）…")
    deadline = time.time() + max(0, wait_seconds)
    while time.time() < deadline:
        _check_stop()
        if page.is_closed():
            return False
        try:
            page.wait_for_timeout(2000)
        except Exception:
            return False
        if page.is_closed():
            return False
        if _detect_wall(page) is None:
            with db.session() as conn:
                service.update_task(conn, task_id, status="running", stats={**stats, "message": "验证已通过，恢复采集"})
            log("安全验证已通过，恢复采集。")
            return True
    return False


def _recent_scanned_note_ids(conn: Any, skip_hours: int) -> Set[str]:
    if skip_hours <= 0:
        return set()
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=skip_hours)).isoformat(timespec="seconds")
    ids: Set[str] = set()
    rows = conn.execute(
        "SELECT DISTINCT video_id FROM evidences WHERE platform = 'xiaohongshu' AND video_id != '' AND captured_at >= ?",
        (cutoff,),
    ).fetchall()
    for r in rows:
        if r["video_id"]:
            ids.add(str(r["video_id"]))
    # 同时读取近期已完成小红书任务的 succeeded_video_ids，避免 0 评论/全过滤笔记在冷却期内反复重复打开
    task_rows = conn.execute(
        "SELECT config_json, stats_json FROM tasks WHERE mode = 'real' AND finished_at IS NOT NULL AND finished_at >= ?",
        (cutoff,),
    ).fetchall()
    for tr in task_rows:
        try:
            cfg = json.loads(tr["config_json"] or "{}")
            if str(cfg.get("platform") or "").strip().lower() != "xiaohongshu":
                continue
            st = json.loads(tr["stats_json"] or "{}")
            for nid in (st.get("succeeded_video_ids") or []):
                if nid:
                    ids.add(str(nid))
        except Exception:
            continue
    return ids


def _other_province_in_note_title(title: str, target_province: str, only_target_province: bool) -> Optional[str]:
    """当开启仅保留目标省份时，若笔记标题显式指向外省且未提目标省/地市，返回外省名以便跳过打开。"""
    if not title or not only_target_province or not target_province:
        return None
    provs = _detect_provinces_in_text(title)
    if not provs or target_province in provs:
        return None
    return sorted(provs)[0]


def run_task(task_id: int) -> int:
    db.init_db()
    with db.session() as conn:
        task = service.get_task(conn, task_id)
        settings = db.get_settings(conn)

    if task["status"] not in ("queued", "running"):
        log(f"任务 #{task_id} 当前状态为 {task['status']}，跳过执行。")
        return 0

    cfg = task.get("config") or {}
    edition_info = get_edition_info(cfg.get("xhs_site_edition") or settings.get("xhs_site_edition") or "cn")
    target_province, only_target_province, _ = service.resolve_task_region_scope(
        settings,
        requested_only_target_province=cfg.get("only_target_province"),
        requested_province=cfg.get("target_province"),
    )
    allow_text_fallback = bool(settings.get("xhs_allow_text_region_fallback", True))
    school_profile = parse_school_profile(settings)

    max_notes_per_kw = max(1, min(100, int(cfg.get("max_videos") or settings.get("max_videos_per_keyword", 12))))
    max_comments_per_note = max(1, min(500, int(cfg.get("max_comments") or settings.get("max_comments_per_video", 80))))
    include_replies = bool(cfg.get("include_replies", True))
    max_reply_expands = max(0, min(20, int(cfg.get("max_reply_expands", 5))))
    wait_captcha = bool(cfg.get("wait_captcha", True))
    sort_type = str(cfg.get("sort_type") or "2")
    publish_time = str(cfg.get("publish_time") or "180")
    skip_recent_hours = max(0, int(cfg.get("skip_recent_hours", 24)))
    comment_max_age_days = max(0, int(cfg.get("comment_max_age_days", 30)))
    delay_min = max(1.0, float(settings.get("delay_min", 2.0)))
    delay_max = max(delay_min, float(settings.get("delay_max", 4.5)))

    target_notes = [t for t in (cfg.get("target_videos") or []) if isinstance(t, dict)]
    retry_videos = [t for t in (cfg.get("retry_videos") or []) if isinstance(t, dict)]
    exclude_ids = {str(x) for x in (cfg.get("exclude_video_ids") or []) if x}
    keywords = list(cfg.get("retry_keywords") if "retry_keywords" in cfg else (task.get("keywords") or []))

    stats: Dict[str, Any] = {
        "progress": 1,
        "message": f"正在启动小红书浏览器 [{edition_info['label']}]…",
        "current_keyword": "",
        "search_hits": 0,
        "scanned_videos": 0,
        "videos_attempted": 0,
        "videos_succeeded": 0,
        "videos_failed": 0,
        "comments_seen": 0,
        "new_leads": 0,
        "updated_leads": 0,
        "new_evidence": 0,
        "skipped": 0,
        "filtered_region": 0,
        "filtered_old": 0,
        "filtered_stale_comments": 0,
        "skipped_author": 0,
        "skipped_old": 0,
        "skipped_videos_region": 0,
        "skipped_videos_dup": 0,
        "skipped_videos_irrelevant": 0,
        "replies_expanded": 0,
        "succeeded_video_ids": [],
    }
    failed_items: List[Dict[str, Any]] = []
    login_expired = False
    verification_reason = ""

    with db.session() as conn:
        service.update_task(conn, task_id, status="running", pid=os.getpid(), started=True, stats=stats)
        recently_scanned = _recent_scanned_note_ids(conn, skip_recent_hours)

    log(
        f"任务 #{task_id} 启动 [小红书 · {edition_info['label']} {edition_info['host']}]："
        f"关键词 {len(keywords)} 个，定向笔记 {len(target_notes)} 篇，每词最多 {max_notes_per_kw} 篇，"
        f"每篇最多 {max_comments_per_note} 条评论（作者不算），评论时效≤{comment_max_age_days or '不限'}天"
    )

    try:
        with open_xhs_context(headless=False) as ctx:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            active_origin = edition_info["origin"]

            # 1. 检测小红书登录态
            try:
                page.goto(f"{active_origin}/explore", wait_until="domcontentloaded", timeout=45000)
            except Exception as exc:
                log(f"打开首页异常：{exc}")
            _sleep(2.5)
            st = _probe_page(page)
            if not st.get("logged_in"):
                _sleep(2.5)
                st = _probe_page(page)
            if not st.get("logged_in"):
                login_expired = True
                raise LoginExpiredError(
                    f"未检测到小红书[{edition_info['label']}]登录态：请先在「系统设置」中确认大陆版/海外版并点击「登录小红书」扫码。"
                )

            # 自动对齐重定向后的实际域名（如 rednote.com）
            cur_url = str(getattr(page, "url", "") or "")
            m_org = re.match(r"^(https?://[^/]+)", cur_url)
            if m_org and ("rednote.com" in m_org.group(1) or "xiaohongshu.com" in m_org.group(1)):
                active_origin = m_org.group(1)
            log(f"小红书登录态有效（{active_origin}，user_id={st.get('user_id') or '-'}）")

            # 2. 构建待挖评笔记队列
            work_queue: List[Dict[str, Any]] = []
            seen_note_ids: Set[str] = set(exclude_ids)

            # 2a. 优先加入定向笔记与重试笔记
            for item in target_notes + retry_videos:
                nid = str(item.get("video_id") or "").strip()
                url = str(item.get("url") or "").strip()
                if not url and nid:
                    url = f"{active_origin}/explore/{nid}"
                if not url:
                    continue
                dedup_k = nid or url
                if dedup_k in seen_note_ids:
                    continue
                seen_note_ids.add(dedup_k)
                work_queue.append(
                    {
                        "note_id": nid,
                        "note_url": url,
                        "title": str(item.get("label") or ""),
                        "keyword": str(item.get("keyword") or item.get("label") or "定向笔记"),
                        "is_target": True,
                    }
                )

            # 2b. 关键词搜索（独立绑定搜索与详情响应监听器，避免跨标签串数据）
            api_notes_buf: List[Dict[str, Any]] = []
            api_comments_buf: List[Dict[str, Any]] = []

            def _on_search_response(resp: Any) -> None:
                try:
                    u = resp.url
                    if "/api/sns/web/" not in u or "/search/notes" not in u:
                        return
                    ct = (resp.headers or {}).get("content-type", "")
                    if "json" not in ct:
                        return
                    data = resp.json()
                    api_notes_buf.extend(((data or {}).get("data") or {}).get("items") or [])
                except Exception:
                    pass

            def _on_detail_response(resp: Any) -> None:
                try:
                    u = resp.url
                    if "/api/sns/web/" not in u or ("/comment/page" not in u and "/comment/sub/page" not in u):
                        return
                    ct = (resp.headers or {}).get("content-type", "")
                    if "json" not in ct:
                        return
                    data = resp.json()
                    cs = ((data or {}).get("data") or {}).get("comments") or []
                    api_comments_buf.extend(_parse_comment_api(cs))
                except Exception:
                    pass

            page.on("response", _on_search_response)

            for kw_idx, kw in enumerate(keywords, 1):
                _check_stop()
                if page.is_closed():
                    raise RuntimeError("小红书浏览器窗口已关闭，采集已中止")
                stats["current_keyword"] = kw
                stats["message"] = f"正在小红书搜索关键词 [{kw_idx}/{len(keywords)}]：{kw}"
                stats["progress"] = min(40, int(kw_idx / max(1, len(keywords)) * 35))
                with db.session() as conn:
                    service.update_task(conn, task_id, status="running", stats=stats)

                log(f"【{kw_idx}/{len(keywords)}】搜索小红书关键词：{kw}")
                api_notes_buf.clear()
                search_url = f"{active_origin}/search_result?keyword={quote(kw)}&source=web_explore_feed"
                try:
                    page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
                except Exception as exc:
                    log(f"  打开搜索页超时/异常：{exc}")
                _sleep(random.uniform(2.8, 4.2))

                wall = _detect_wall(page)
                if wall == "login":
                    login_expired = True
                    raise LoginExpiredError("小红书搜索页要求重新登录，请重新扫码登录。")
                if wall == "risk":
                    if not (wait_captcha and _wait_manual_verification(page, task_id, stats, 90)):
                        verification_reason = f"搜索关键词「{kw}」触发小红书安全验证"
                        raise CaptchaTimeout(verification_reason)

                prev_api_notes = list(api_notes_buf)
                filter_applied = _apply_search_filters(
                    page,
                    sort_type=sort_type,
                    publish_time=publish_time,
                    on_before_click=api_notes_buf.clear,
                )
                if not filter_applied and not api_notes_buf and prev_api_notes:
                    api_notes_buf.extend(prev_api_notes)

                kw_collected: Dict[str, Dict[str, Any]] = {}
                max_scroll_rounds = max(2, min(8, (max_notes_per_kw // 10) + 2))
                for scroll_no in range(1, max_scroll_rounds + 1):
                    _check_stop()
                    if scroll_no > 1:
                        try:
                            page.mouse.move(660, 520)
                            page.mouse.wheel(0, 2400)
                        except Exception:
                            pass
                        _sleep(random.uniform(1.6, 2.6))
                    # 合并 DOM + API 卡片
                    try:
                        dom_cards = page.evaluate(SEARCH_CARDS_JS) or []
                    except Exception:
                        dom_cards = []
                    for c in dom_cards:
                        nid = str(c.get("note_id") or "").strip()
                        if not nid:
                            continue
                        dom_tok = str(c.get("xsec_token") or "")
                        cur = kw_collected.get(nid)
                        if not cur:
                            kw_collected[nid] = {
                                "note_id": nid,
                                "xsec_token": dom_tok,
                                "title": str(c.get("title") or ""),
                                "note_url": str(c.get("note_url") or ""),
                                "published_at": "",
                            }
                        else:
                            if not cur.get("xsec_token") and dom_tok:
                                cur["xsec_token"] = dom_tok
                            if not cur.get("title") and c.get("title"):
                                cur["title"] = str(c.get("title") or "")
                    for it in list(api_notes_buf):
                        nc = it.get("note_card") or it.get("noteCard") or {}
                        nid = str(it.get("id") or nc.get("note_id") or nc.get("noteId") or "").strip()
                        if not nid:
                            continue
                        tok = str(it.get("xsec_token") or it.get("xsecToken") or "")
                        title = str(nc.get("display_title") or nc.get("displayTitle") or nc.get("title") or "")
                        pub_text = ""
                        for tag in (nc.get("corner_tag_info") or nc.get("cornerTagInfo") or []):
                            if isinstance(tag, dict) and tag.get("type") == "publish_time" and tag.get("text"):
                                pub_text = str(tag.get("text"))
                                break
                        cur = kw_collected.get(nid)
                        if not cur:
                            kw_collected[nid] = {
                                "note_id": nid,
                                "xsec_token": tok,
                                "title": title,
                                "note_url": f"{active_origin}/explore/{nid}?xsec_token={quote(tok)}&xsec_source=pc_search"
                                if tok
                                else f"{active_origin}/explore/{nid}",
                                "published_at": pub_text,
                            }
                        else:
                            if not cur.get("title") and title:
                                cur["title"] = title
                            if not cur.get("xsec_token") and tok:
                                cur["xsec_token"] = tok
                            if not cur.get("published_at") and pub_text:
                                cur["published_at"] = pub_text
                    api_notes_buf.clear()
                    if len(kw_collected) >= max_notes_per_kw * 2:
                        break

                stats["search_hits"] += len(kw_collected)
                # 过滤：发布时间 + 冷却期（相关性在详情页结合正文与标签判断，避免搜索卡片无标签误杀）
                added_for_kw = 0
                pub_days_limit = int(publish_time) if str(publish_time).isdigit() else 0
                now_utc = datetime.now(timezone.utc)
                for nid, card in kw_collected.items():
                    if added_for_kw >= max_notes_per_kw:
                        break
                    if nid in seen_note_ids:
                        continue
                    if nid in recently_scanned:
                        stats["skipped_videos_dup"] += 1
                        continue
                    other_prov = _other_province_in_note_title(
                        str(card.get("title") or ""), target_province, only_target_province
                    )
                    if other_prov:
                        stats["skipped_videos_region"] += 1
                        seen_note_ids.add(nid)
                        log(f"  跳过外省笔记（标题含「{other_prov}」）：{card.get('title', '')[:24] or nid}")
                        continue
                    if pub_days_limit > 0 and card.get("published_at"):
                        pdt = parse_xhs_timestamp(card["published_at"])
                        if pdt and (now_utc - pdt).days > pub_days_limit:
                            continue
                    seen_note_ids.add(nid)
                    tok = card.get("xsec_token") or ""
                    url = (
                        f"{active_origin}/explore/{nid}?xsec_token={quote(tok)}&xsec_source=pc_search"
                        if tok
                        else (card.get("note_url") or f"{active_origin}/explore/{nid}")
                    )
                    work_queue.append(
                        {
                            "note_id": nid,
                            "note_url": url,
                            "title": card.get("title") or "",
                            "keyword": kw,
                            "is_target": False,
                        }
                    )
                    added_for_kw += 1
                log(f"  关键词「{kw}」候选 {len(kw_collected)} 篇，筛选入队 {added_for_kw} 篇")
                if kw_idx < len(keywords):
                    _sleep(random.uniform(delay_min, delay_max))

            # 3. 逐篇打开笔记挖取评论区（作者不算）
            total_notes = len(work_queue)
            log(f"共待挖评小红书笔记 {total_notes} 篇，开始逐篇提取评论区…")
            if total_notes == 0 and keywords:
                log("未找到符合条件的新笔记，请检查关键词或时间筛选。")

            dpage = ctx.new_page()
            dpage.on("response", _on_detail_response)
            try:
                for idx, item in enumerate(work_queue, 1):
                    _check_stop()
                    if dpage.is_closed():
                        raise RuntimeError("小红书详情窗口已关闭，采集已中止")
                    nid = item["note_id"]
                    kw = item["keyword"]
                    stats["videos_attempted"] += 1
                    stats["scanned_videos"] = idx
                    stats["current_keyword"] = kw
                    stats["progress"] = min(98, 35 + int(idx / max(1, total_notes) * 63))
                    stats["message"] = f"正在挖评小红书笔记 [{idx}/{total_notes}]：{item['title'][:20] or nid}"
                    with db.session() as conn:
                        service.update_task(conn, task_id, status="running", stats=stats)

                    api_comments_buf.clear()
                    try:
                        dpage.goto(item["note_url"], wait_until="domcontentloaded", timeout=45000)
                        try:
                            dpage.wait_for_selector("#detail-title, #detail-desc, .note-scroller, .note-content", timeout=10000)
                        except Exception:
                            pass
                        _sleep(random.uniform(1.6, 2.5))

                        body_txt = _page_body_text(dpage)
                        if any(w in body_txt for w in GONE_WORDS):
                            log(f"  [{idx}/{total_notes}] 笔记 {nid} 已删除/不可见，跳过")
                            stats["videos_failed"] += 1
                            failed_items.append({"type": "video", "video_id": nid, "url": item["note_url"], "keyword": kw, "reason": "笔记已删除或不可见", "is_target_video": item["is_target"]})
                            continue
                        wall = _detect_wall(dpage)
                        if wall == "login":
                            login_expired = True
                            raise LoginExpiredError("详情页要求重新登录小红书。")
                        if wall == "risk":
                            if not (wait_captcha and _wait_manual_verification(dpage, task_id, stats, 90)):
                                verification_reason = f"打开笔记 {nid} 触发小红书安全验证"
                                raise CaptchaTimeout(verification_reason)

                        # 滚动右侧评论区容器：检测零评论/已触底/已满足上限时提前结束，避免盲等
                        no_growth_rounds = 0
                        prev_api_count = len(api_comments_buf)
                        max_scrolls = 4 if max_comments_per_note > 12 else 2
                        for scroll_i in range(max_scrolls):
                            _check_stop()
                            if max_comments_per_note > 0 and len(api_comments_buf) >= max_comments_per_note * 2:
                                break
                            try:
                                scroll_state = dpage.evaluate(
                                    r"""() => {
                                        const box = document.querySelector('.comments-container')
                                            || document.querySelector('.note-scroller')
                                            || document.querySelector('.interaction-container');
                                        const text = box ? (box.innerText || '') : '';
                                        const zero = /还没有评论|暂无评论|No comments yet|共\s*0\s*条评论/.test(text);
                                        const ended = /没有更多了|THE END|到底了|No more comments/i.test(text);
                                        const domCount = document.querySelectorAll('.comments-container .comment-item, .comment-item').length;
                                        if (zero) return {stop: true, domCount};
                                        const scroller = document.querySelector('.note-scroller')
                                            || document.querySelector('.comments-container')
                                            || document.querySelector('.interaction-container');
                                        if (scroller) {
                                            const before = scroller.scrollTop;
                                            scroller.scrollTop = scroller.scrollHeight;
                                            const r = scroller.getBoundingClientRect();
                                            return {stop: ended, moved: scroller.scrollTop > before + 4, domCount, x: r.left + r.width * 0.5, y: r.top + r.height * 0.5};
                                        }
                                        window.scrollBy(0, 1800);
                                        return {stop: ended, moved: true, domCount, x: window.innerWidth * 0.72, y: window.innerHeight * 0.65};
                                    }"""
                                )
                                if isinstance(scroll_state, dict):
                                    if scroll_state.get("stop"):
                                        break
                                    dpage.mouse.move(float(scroll_state.get("x", 960)), float(scroll_state.get("y", 560)))
                                    dpage.mouse.wheel(0, 2200)
                                    if not scroll_state.get("moved") and scroll_i >= 1 and len(api_comments_buf) == prev_api_count:
                                        break
                            except Exception:
                                pass
                            _sleep(random.uniform(0.75, 1.25))
                            if len(api_comments_buf) == prev_api_count:
                                no_growth_rounds += 1
                                if no_growth_rounds >= 2:
                                    break
                            else:
                                prev_api_count = len(api_comments_buf)
                                no_growth_rounds = 0

                        if include_replies and max_reply_expands > 0:
                            try:
                                expanded_n = dpage.evaluate(
                                    r"""async (limit) => {
                                        const btns = Array.from(document.querySelectorAll('div, span, button')).filter(el => {
                                            if (el.children.length > 1) return false;
                                            const t = (el.innerText || '').trim();
                                            return /^展开\s*\d+\s*条回复|^展开更多回复|^Show more replies/i.test(t);
                                        });
                                        let n = 0;
                                        for (const b of btns) {
                                            if (n >= limit) break;
                                            try { b.click(); n++; } catch (e) {}
                                            await new Promise(r => setTimeout(r, 450));
                                        }
                                        return n;
                                    }""",
                                    max_reply_expands,
                                )
                                if isinstance(expanded_n, int) and expanded_n > 0:
                                    stats["replies_expanded"] += expanded_n
                                    _sleep(0.9)
                            except Exception:
                                pass

                        raw_detail = dpage.evaluate(DETAIL_DOM_JS) or {}
                        state_obj = raw_detail.get("state") or {}
                        dom_obj = raw_detail.get("dom") or {}

                        # 提取真实 note_id（兼容短链/定向链接）
                        resolved_nid = str(state_obj.get("note_id") or nid or "").strip()
                        if not resolved_nid:
                            m_url = re.search(r"/(?:explore|discovery/item)/([0-9a-zA-Z]{16,32})", str(raw_detail.get("url") or ""))
                            if m_url:
                                resolved_nid = m_url.group(1)

                        # 防轮播串数据校验
                        if nid and state_obj.get("note_id") and str(state_obj.get("note_id")) != nid:
                            log(f"  [{idx}/{total_notes}] 笔记 {nid} 页面轮播跳至 {state_obj.get('note_id')}，跳过防串数据")
                            stats["videos_failed"] += 1
                            failed_items.append({"type": "video", "video_id": nid, "url": item["note_url"], "keyword": kw, "reason": "页面内容不匹配防串数据", "is_target_video": item["is_target"]})
                            continue

                        note_title = str(state_obj.get("title") or dom_obj.get("title") or item.get("title") or "").strip()
                        note_desc = str(state_obj.get("desc") or dom_obj.get("desc") or "").strip()
                        note_tags = list(state_obj.get("tags") or dom_obj.get("tags") or [])
                        note_author_id = str(state_obj.get("author_id") or dom_obj.get("author_id") or "").strip()
                        note_author_name = str(state_obj.get("author_name") or dom_obj.get("author_name") or "").strip()

                        if not item["is_target"] and not _note_is_relevant(note_title, note_desc, note_tags, school_profile):
                            stats["skipped_videos_irrelevant"] += 1
                            stats["videos_succeeded"] += 1
                            log(f"  [{idx}/{total_notes}] 笔记「{note_title[:20] or resolved_nid}」与升学/单招无关，跳过")
                            continue

                        # 合并评论（API 拦截优先，其次 state，再次 DOM）
                        merged_raw_comments: List[Dict[str, Any]] = []
                        merged_raw_comments.extend(api_comments_buf)
                        for c in (state_obj.get("comments") or []):
                            merged_raw_comments.append(c)
                            for r in (c.get("sub") or []):
                                merged_raw_comments.append(r)
                        merged_raw_comments.extend(dom_obj.get("comments") or [])

                        clean_note_url = f"{active_origin}/explore/{resolved_nid}" if resolved_nid else item["note_url"]
                        records, cstats = _filter_and_normalize_comments(
                            merged_raw_comments,
                            note_id=resolved_nid or nid,
                            note_url=clean_note_url,
                            note_title=note_title,
                            note_desc=note_desc,
                            note_tags=note_tags,
                            note_author_id=note_author_id,
                            note_author_name=note_author_name,
                            keyword=kw,
                            origin=active_origin,
                            target_province=target_province,
                            only_target_province=only_target_province,
                            allow_text_fallback=allow_text_fallback,
                            comment_max_age_days=comment_max_age_days,
                            max_comments=max_comments_per_note,
                        )
                        stats["comments_seen"] += cstats["seen"]
                        stats["filtered_region"] += cstats["filtered_region"]
                        stats["skipped_author"] += cstats["skipped_author"]
                        stats["skipped_old"] += cstats["skipped_old"]
                        stats["filtered_old"] += cstats["skipped_old"]
                        stats["filtered_stale_comments"] += cstats["skipped_old"]

                        with db.session() as conn:
                            if records:
                                ing = service.ingest_records(
                                    conn,
                                    records,
                                    task_id=task_id,
                                    only_target_province=only_target_province,
                                    target_province=target_province,
                                )
                                stats["new_leads"] += ing["new_leads"]
                                stats["updated_leads"] += ing["updated_leads"]
                                stats["new_evidence"] += ing["new_evidence"]
                                stats["skipped"] += ing["skipped"]
                                stats["filtered_region"] += ing.get("filtered_region", 0)
                            if item["is_target"]:
                                service.mark_watched_video_scanned(
                                    conn, video_id=resolved_nid or nid, url=item["note_url"], platform="xiaohongshu"
                                )
                            stats["videos_succeeded"] += 1
                            if resolved_nid or nid:
                                stats["succeeded_video_ids"].append(resolved_nid or nid)
                            service.update_task(conn, task_id, status="running", stats=stats)

                        log(
                            f"  [{idx}/{total_notes}] 笔记「{note_title[:20] or resolved_nid}」"
                            f"评论 {cstats['seen']} 条 → 入库 {len(records)} 条"
                            f"（排除作者 {cstats['skipped_author']} / 过旧 {cstats['skipped_old']} / 异省 {cstats['filtered_region']}）"
                        )
                    except (StopRequested, LoginExpiredError, CaptchaTimeout):
                        raise
                    except Exception as exc:
                        stats["videos_failed"] += 1
                        failed_items.append({"type": "video", "video_id": nid, "url": item["note_url"], "keyword": kw, "reason": str(exc)[:180], "is_target_video": item["is_target"]})
                        log(f"  [{idx}/{total_notes}] 笔记 {nid} 采集异常：{exc}")

                    if idx < total_notes:
                        _sleep(random.uniform(delay_min, delay_max))
            finally:
                try:
                    if not dpage.is_closed():
                        dpage.close()
                except Exception:
                    pass

        status, failure_reason, msg = service.evaluate_task_outcome(
            stats,
            failed_items=failed_items,
            login_expired=login_expired,
            verification_reason=verification_reason,
            platform="xiaohongshu",
        )
        stats["progress"] = 100
        stats["message"] = msg
        stats["current_keyword"] = ""
        with db.session() as conn:
            service.update_task(
                conn,
                task_id,
                status=status,
                finished=True,
                stats=stats,
                error=failure_reason,
                failure_reason=failure_reason,
                failed_items=failed_items,
            )
        log(f"任务 #{task_id} 结束：{status} · {msg}")
        return 0
    except StopRequested:
        stats["message"] = "任务已手动停止"
        with db.session() as conn:
            service.update_task(conn, task_id, status="stopped", finished=True, stats=stats, failed_items=failed_items)
        log(f"任务 #{task_id} 已手动停止。")
        return 0
    except LoginExpiredError as exc:
        stats["message"] = str(exc)
        with db.session() as conn:
            service.update_task(
                conn,
                task_id,
                status="login_expired",
                finished=True,
                stats=stats,
                error=str(exc),
                failure_reason=str(exc),
                failed_items=failed_items,
            )
        log(f"任务 #{task_id} 登录失效：{exc}")
        return 1
    except CaptchaTimeout as exc:
        stats["message"] = str(exc)
        with db.session() as conn:
            service.update_task(
                conn,
                task_id,
                status="waiting_verification",
                finished=True,
                stats=stats,
                error=str(exc),
                failure_reason=str(exc),
                failed_items=failed_items,
            )
        log(f"任务 #{task_id} 触发安全验证停止：{exc}")
        return 1
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        stats["message"] = err
        log(f"任务 #{task_id} 异常：{err}\n{traceback.format_exc()[-1000:]}")
        with db.session() as conn:
            service.update_task(
                conn,
                task_id,
                status="failed",
                finished=True,
                stats=stats,
                error=err[:500],
                failure_reason=err[:500],
                failed_items=failed_items,
            )
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="单招线索雷达 · 小红书评论采集器")
    parser.add_argument("--login", action="store_true", help="打开 Chrome 扫码登录小红书")
    parser.add_argument("--wait-close", action="store_true", help="等待登录窗口关闭后再退出")
    parser.add_argument("--edition", choices=["cn", "global"], default=None, help="站点版本：cn=大陆版 / global=海外版")
    parser.add_argument("--task-id", type=int, default=None, help="运行指定任务 ID")
    args = parser.parse_args()
    if args.login:
        return interactive_login(wait_close=args.wait_close, edition=args.edition)
    if args.task_id is not None:
        return run_task(args.task_id)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
