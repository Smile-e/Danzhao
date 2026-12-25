from __future__ import annotations

import argparse
import json
import os
import random
import re
import signal
import sys
import time
import traceback
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import db, platform_utils, service, stopflag  # noqa: E402
from app.config import LOG_DIR, PROFILE_DIR  # noqa: E402
from app.scoring import CITY_TO_PROVINCE, HUNAN_COLLEGES_RE, PROVINCES, parse_school_profile  # noqa: E402

platform_utils.ensure_utf8_stdio()


SEARCH_URL = "https://www.douyin.com/search/{keyword}?type=video"
VIDEO_URL = "https://www.douyin.com/video/{video_id}"

# 用于拦截抖音在冷门词无结果时硬塞的“为你推荐/猜你喜欢”无关视频（如股票、微信、娱乐等）
_VIDEO_EDU_TOPIC_RE = re.compile(
    r"(?:单招|高职|大专|专科|职院|职业学院|职业技术学院|职业技术大学|职业大学|高专|"
    r"中专|中职|职高|技校|技师学院|三校生|对口升学|升学|招生|报考|志愿|录取|分数线|"
    r"学考|滑档|保底|兜底|补录|民办(?:高校|院校|学校|大专|高职|单招)|"
    r"公办(?:高校|院校|学校|大专|高职|单招)|学费|宿舍|校园|校考|面试|备考|考纲|"
    r"真题|信息港|职教城|专升本|高职扩招)"
)
_EMPTY_SEARCH_HARD_MARKERS = (
    "没有找到相关内容",
    "没有找到相关结果",
    "暂无相关内容",
    "未找到相关视频",
    "换个关键词试试",
)
_SEARCH_END_RECOMMEND_MARKERS = (
    "暂时没有更多了",
    "为您推荐以下",
    "为你推荐以下",
    "猜你喜欢",
)
_EXPAND_REPLY_TEXT_RE = re.compile(
    r"^[\s—\-·•]*(?:展开|查看)\s*(?:全部\s*)?(?:\d+\s*条\s*|更多\s*)?回复[\s▾▼⌄>]*$"
)
_COMMENT_LATEST_SORT_RE = re.compile(r"^[\s·]*(?:最新|按最新|按时间)[\s]*$")
_COMMENT_SORT_TRIGGER_RE = re.compile(r"^[\s·]*(?:默认排序|按热度|热门|综合排序)[\s▾▼⌄]*$")

COMMENT_CONTAINER_SELECTORS = [
    '[data-e2e="comment-list"]',
    '[class*="comment-mainContent"]',
    '[class*="commentList"]',
    '[class*="comment-list"]',
]

COMMENT_ITEM_SELECTORS = [
    '[data-e2e="comment-item"]',
    '[data-e2e="comment-list"] [data-e2e="comment-item"]',
    'div[class*="comment-item"]',
]
COMMENT_TEXT_SELECTORS = [
    '[data-e2e="comment-content"]',
    '[class*="comment-content"]',
]
COMMENT_USER_SELECTORS = [
    '[data-e2e="comment-user-name"]',
    '[class*="comment-user-name"]',
    '[class*="user-name"]',
]
VIDEO_DESC_SELECTORS = [
    '[data-e2e="video-desc"]',
    '[data-e2e="detail-video-title"]',
    '[data-e2e="video-info-desc"]',
    '[class*="video-desc"]',
    'h1',
]
TITLE_SELECTORS = [
    '[data-e2e="video-desc"]',
    '[data-e2e="detail-video-title"]',
    '[data-e2e="video-info-desc"]',
]
CAPTCHA_SELECTORS = [
    "#captcha_container",
    ".captcha_verify_container",
    '[class*="captcha_verify"]',
    '[class*="captcha-container"]',
]


class StopRequested(Exception):
    pass


class CaptchaTimeout(Exception):
    pass


class LoginExpiredError(Exception):
    pass


class PlaywrightUnavailable(RuntimeError):
    pass


def _profile_in_use(exc: Exception) -> bool:
    detail = str(exc).lower()
    return any(marker in detail for marker in (
        "正在现有的浏览器会话中打开", "opening in existing browser session",
        "processsingleton", "singletonlock", "user data directory is already in use",
    ))


PROFILE_BUSY_MESSAGE = (
    "雷达专用浏览器已被占用。请关闭雷达打开的登录或采集窗口，稍后再试。"
    "无需退出日常浏览器或删除登录数据。"
)


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_stop() -> None:
    if stopflag.is_stop_requested():
        raise StopRequested()


def _sleep(seconds: float) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        _check_stop()
        time.sleep(min(0.25, max(0.0, deadline - time.time())))


def _url_query(url: str) -> Dict[str, str]:
    parsed = parse_qs(urlparse(url).query, keep_blank_values=False)
    return {key: values[-1] for key, values in parsed.items() if values}


def _looks_like_number_id(value: Any) -> bool:
    return bool(re.fullmatch(r"\d{6,25}", str(value or "")))


def _first_text(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(str(item) for item in value if item)
    return str(value or "")


def build_search_url(keyword: str, sort_type: str = "0", publish_time: str = "0") -> str:
    url = SEARCH_URL.format(keyword=quote(keyword))
    if str(sort_type) in ("1", "2"):
        url += f"&sort_type={sort_type}"
    if str(publish_time) in ("1", "7", "180"):
        url += f"&publish_time={publish_time}"
    return url


class DouyinCollector:
    def __init__(self, task: Dict[str, Any], settings: Dict[str, Any]) -> None:
        self.task = task
        self.task_id = int(task["id"])
        self.settings = settings
        self.config = task.get("config") or {}
        self.keywords: List[str] = list(task.get("keywords") or [])
        self.max_videos = max(1, int(self.config.get("max_videos", 12)))
        self.max_comments = max(1, int(self.config.get("max_comments", 80)))
        self.include_replies = bool(self.config.get("include_replies", True))
        self.max_reply_expands = max(0, int(self.config.get("max_reply_expands", 5)))
        self.wait_captcha = bool(self.config.get("wait_captcha", True))
        raw_sort = str(self.config.get("sort_type") or "0")
        self.sort_type = raw_sort if raw_sort in ("0", "1", "2") else "0"
        raw_pub = str(self.config.get("publish_time") or "0")
        self.publish_time = raw_pub if raw_pub in ("0", "1", "7", "180") else "0"
        self.skip_recent_hours = max(0, int(self.config.get("skip_recent_hours", 24)))
        self.comment_max_age_days = max(0, int(self.config.get("comment_max_age_days", 0)))
        self.target_videos: List[Dict[str, str]] = []
        raw_target_videos = self.config.get("target_videos")
        if isinstance(raw_target_videos, list) and raw_target_videos:
            seen_tvids: Set[str] = set()
            for entry in raw_target_videos:
                if not isinstance(entry, dict):
                    continue
                vid = str(entry.get("video_id") or "").strip()
                url = str(entry.get("url") or "").strip()
                kw = str(entry.get("keyword") or self.config.get("target_video_label") or "定向视频").strip()
                dedup_key = vid or url
                if dedup_key and dedup_key not in seen_tvids:
                    seen_tvids.add(dedup_key)
                    self.target_videos.append({"video_id": vid, "url": url, "keyword": kw})
        self.retry_videos: List[Dict[str, str]] = []
        raw_retry_videos = self.config.get("retry_videos")
        if isinstance(raw_retry_videos, list) and raw_retry_videos:
            seen_rvids: Set[str] = set()
            for entry in raw_retry_videos:
                if not isinstance(entry, dict):
                    continue
                vid = str(entry.get("video_id") or "").strip()
                url = str(entry.get("url") or "").strip()
                kw = str(entry.get("keyword") or "").strip()
                dedup_key = vid or url
                if dedup_key and dedup_key not in seen_rvids:
                    seen_rvids.add(dedup_key)
                    rv_item: Dict[str, Any] = {"video_id": vid, "url": url, "keyword": kw}
                    if entry.get("is_target_video"):
                        rv_item["is_target_video"] = True
                    self.retry_videos.append(rv_item)
        else:
            fallback_kw = self.keywords[0] if self.keywords else ""
            for vid in (self.config.get("retry_video_ids") or []):
                clean_vid = str(vid).strip()
                if clean_vid and not any(v["video_id"] == clean_vid for v in self.retry_videos):
                    self.retry_videos.append({"video_id": clean_vid, "url": "", "keyword": fallback_kw})
        self.retry_video_ids: List[str] = [item["video_id"] for item in self.retry_videos if item.get("video_id")]
        self._retry_video_id_set: Set[str] = set(self.retry_video_ids)
        self.exclude_video_ids: Set[str] = {
            str(vid).strip()
            for vid in (self.config.get("exclude_video_ids") or [])
            if str(vid).strip() and str(vid).strip() not in self._retry_video_id_set
        }
        if "retry_keywords" in self.config and isinstance(self.config.get("retry_keywords"), list):
            self.retry_keywords: List[str] = [
                str(kw).strip() for kw in self.config["retry_keywords"] if str(kw).strip()
            ]
        elif self.retry_videos:
            self.retry_keywords = []
        else:
            self.retry_keywords = list(self.keywords)
        self.target_province, self.only_target_province, _ = service.resolve_task_region_scope(
            settings,
            requested_only_target_province=self.config.get("only_target_province"),
            requested_province=self.config.get("target_province"),
        )
        self._target_cities = [city for city, prov in CITY_TO_PROVINCE.items() if prov == self.target_province]
        self._other_provinces = [prov for prov in PROVINCES if prov != self.target_province]
        self._school_profile = parse_school_profile(settings)
        self._school_aliases: List[str] = [
            a for a in self._school_profile.get("aliases", []) if a and len(a) >= 2
        ]
        self._search_api_hits = 0
        self.delay_min = float(settings.get("delay_min", 1.8))
        self.delay_max = max(self.delay_min, float(settings.get("delay_max", 4.2)))
        self.captcha_wait_seconds = int(self.config.get("captcha_wait_seconds", 360))
        self.login_wait_seconds = max(0, int(self.config.get("login_wait_seconds", 120)))
        self.run_started = time.time()
        self._current_keyword = ""
        self._login_expired_reason = ""
        self._confirmed_zero_comment_videos: Set[str] = set()
        self._comment_api_errors: Dict[str, str] = {}
        self._last_video_outcome: str = ""
        self.succeeded_video_ids: List[str] = []
        self.failed_items: List[Dict[str, Any]] = []
        # 显式区分视频状态：已跳过（过滤淘汰）/ 待处理（候选通过）/ 已处理（进入实际采集）
        self.skipped_videos: Set[str] = set()
        self.queued_videos: Set[str] = set()
        self.processed_videos: Set[str] = set()
        self.video_meta: Dict[str, Dict[str, Any]] = {}
        self.search_videos: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self.comments: Dict[str, "OrderedDict[str, Dict[str, Any]]"] = {}
        self.total_stats = {
            "progress": 0, "search_hits": 0, "scanned_videos": 0,
            "videos_attempted": 0, "videos_succeeded": 0, "videos_failed": 0,
            "succeeded_video_ids": [],
            "comments_seen": 0,
            "new_leads": 0, "updated_leads": 0, "new_evidence": 0,
            "skipped": 0, "filtered_region": 0, "filtered_old": 0, "skipped_videos_region": 0,
            "skipped_videos_irrelevant": 0,
            "skipped_videos_dup": 0, "replies_expanded": 0,
            "errors": 0, "message": "准备打开浏览器",
            "current_keyword": "",
        }

    def _is_other_province_video(self, title: str) -> Optional[str]:
        """当开启仅保留目标省份时，若视频标题显式指向其他省份且未提目标省份/城市，返回外省名。"""
        if not title or not self.only_target_province:
            return None
        if self.target_province in title or any(city in title for city in self._target_cities):
            return None
        for prov in self._other_provinces:
            if prov in title:
                return prov
        return None

    def _is_relevant_video(self, title: str, author_name: str = "", keyword: str = "") -> bool:
        """校验搜索结果视频与单招/招生院校是否相关，拦掉抖音“为你推荐”塞入的无关热门视频。
        当标题与作者名均为空（尚未打开详情页）时放行，留待详情页读到完整标题后再二次校验。
        """
        t = str(title or "").strip()
        a = str(author_name or "").strip()
        if not t and not a:
            return True
        haystack = re.sub(r"\s+", "", f"{t} {a}")
        if _VIDEO_EDU_TOPIC_RE.search(haystack):
            return True
        if any(alias in haystack for alias in self._school_aliases):
            return True
        if self.target_province == "湖南" and HUNAN_COLLEGES_RE.search(haystack):
            return True
        kw = re.sub(r"\s+", "", str(keyword or self._current_keyword or ""))
        if kw and len(kw) >= 2 and kw in haystack:
            return True
        return False

    def _was_recently_crawled(self, video_id: str) -> bool:
        if self.skip_recent_hours <= 0 or not video_id:
            return False
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=self.skip_recent_hours)).isoformat(timespec="seconds")
        try:
            with db.session() as conn:
                row = conn.execute(
                    "SELECT 1 FROM evidences WHERE video_id = ? AND captured_at >= ? LIMIT 1",
                    (video_id, cutoff),
                ).fetchone()
                return row is not None
        except Exception:
            return False

    @property
    def visited_videos(self) -> Set[str]:
        return self.skipped_videos | self.queued_videos | self.processed_videos

    def _is_video_known_in_search(self, video_id: str) -> bool:
        return (
            video_id in self.processed_videos
            or video_id in self.queued_videos
            or video_id in self.skipped_videos
            or video_id in self.exclude_video_ids
            or video_id in self._retry_video_id_set
        )

    def filter_candidate_videos(self, video_ids: List[str], check_recent_db: bool = True) -> List[str]:
        """对搜索出的候选视频执行任务内去重、历史冷却去重与外省标题预过滤。
        筛选通过的视频仅进入 queued_videos（待处理），不提前标记为 processed_videos（已处理）。
        """
        selected: List[str] = []
        seen_in_batch: Set[str] = set()
        for video_id in video_ids:
            if len(selected) >= self.max_videos:
                break
            if video_id in self.exclude_video_ids:
                self.skipped_videos.add(video_id)
                self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                log(f"跳过原任务已成功视频：{video_id}")
                continue
            if video_id in self._retry_video_id_set:
                # 留给指定失败视频阶段按原关键词处理，避免被其他失败关键词抢占归属
                continue
            if (
                video_id in seen_in_batch
                or video_id in self.processed_videos
                or video_id in self.queued_videos
                or video_id in self.skipped_videos
            ):
                self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                log(f"跳过任务内重复视频：{video_id}")
                continue
            meta = self.video_meta.get(video_id) or {}
            title = str(meta.get("title") or "")
            author_name = str(meta.get("author_name") or "")
            if not self._is_relevant_video(title, author_name, self._current_keyword):
                self.skipped_videos.add(video_id)
                self.total_stats["skipped_videos_irrelevant"] = int(self.total_stats.get("skipped_videos_irrelevant", 0)) + 1
                log(f"跳过无关推荐视频：{video_id}（{title[:36]}）")
                continue
            other_prov = self._is_other_province_video(title)
            if other_prov:
                self.skipped_videos.add(video_id)
                self.total_stats["skipped_videos_region"] = int(self.total_stats.get("skipped_videos_region", 0)) + 1
                log(f"跳过外省视频（标题含「{other_prov}」）：{video_id}")
                continue
            if check_recent_db and self._was_recently_crawled(video_id):
                self.skipped_videos.add(video_id)
                self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                log(f"跳过近 {self.skip_recent_hours} 小时内已采集视频：{video_id}")
                continue
            seen_in_batch.add(video_id)
            self.queued_videos.add(video_id)
            selected.append(video_id)
        return selected

    # ---------- 浏览器与网络响应 ----------
    def _launch(self):
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ModuleNotFoundError as exc:
            raise PlaywrightUnavailable(
                f"未安装 Playwright。{platform_utils.install_hint_text()}"
            ) from exc
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        launch_target = platform_utils.browser_launch_kwargs()
        playwright = sync_playwright().start()
        try:
            context = playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR),
                headless=False,
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                no_viewport=True,
                accept_downloads=False,
                args=[
                    "--disable-notifications",
                    "--disable-popup-blocking",
                ],
                **launch_target,
            )
        except Exception as exc:
            playwright.stop()
            detail = str(exc)
            if _profile_in_use(exc):
                raise PlaywrightUnavailable(PROFILE_BUSY_MESSAGE) from exc
            if "Executable doesn't exist" in detail or "cannot find" in detail.lower() or "not found" in detail.lower():
                raise PlaywrightUnavailable(
                    f"未找到本机 Google Chrome 或 Microsoft Edge 浏览器，请先安装 Chrome（或通过环境变量 RADAR_CHROME_PATH 指定浏览器路径）。原始错误：{detail[:220]}"
                ) from exc
            raise
        context.set_default_timeout(12000)
        return playwright, context

    def _attach_network(self, page) -> None:
        def on_response(response) -> None:
            url = response.url
            try:
                if "/aweme/v1/web/comment/list/reply/" in url:
                    if not self.include_replies:
                        return
                    payload = response.json()
                    aweme_id = _url_query(url).get("aweme_id", "")
                    self._consume_comment_payload(payload, aweme_id, is_reply=True)
                elif "/aweme/v1/web/comment/list/" in url:
                    payload = response.json()
                    aweme_id = _url_query(url).get("aweme_id", "")
                    self._consume_comment_payload(payload, aweme_id, is_reply=False)
                elif "/aweme/v1/web/search/" in url:
                    payload = response.json()
                    self._consume_search_payload(payload)
                elif "/aweme/v1/web/aweme/detail/" in url:
                    payload = response.json()
                    self._consume_detail_payload(payload)
            except Exception:
                # 流式接口、空响应或结构变化时交给 DOM 兜底，不中断整个任务。
                return

        page.on("response", on_response)

    def _consume_search_payload(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        status_code = payload.get("status_code")
        status_msg = str(payload.get("status_msg") or "")
        if status_code in (8, 2154) or "请先登录" in status_msg or "未登录" in status_msg:
            self._login_expired_reason = f"抖音搜索接口返回未登录状态（code={status_code} {status_msg}）".strip()
            return
        entries = payload.get("data") or payload.get("aweme_list") or []
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            # 跳过抖音搜索流里夹杂的推荐/猜你喜欢卡片
            card_name = str(entry.get("card_unique_name") or entry.get("card_type") or "").lower()
            if entry.get("is_recommend") or any(tag in card_name for tag in ("recommend", "guess", "hot_search", "related")):
                continue
            aweme = entry.get("aweme_info") or entry.get("aweme") or entry
            if not isinstance(aweme, dict):
                continue
            aweme_id = str(aweme.get("aweme_id") or "")
            if not aweme_id:
                continue
            author = aweme.get("author") or {}
            is_note = (aweme.get("aweme_type") == 68) or bool(aweme.get("images"))
            url_kind = "note" if is_note else "video"
            meta = {
                "video_id": aweme_id,
                "title": _first_text(aweme.get("desc") or aweme.get("preview_title")),
                "author_name": str(author.get("nickname") or ""),
                "author_id": str(author.get("sec_uid") or author.get("uid") or ""),
                "like_count": int((aweme.get("statistics") or {}).get("digg_count") or 0),
                "source_url": f"https://www.douyin.com/{url_kind}/{aweme_id}",
                "content_kind": url_kind,
            }
            self.video_meta[aweme_id] = {**self.video_meta.get(aweme_id, {}), **meta}
            if aweme_id not in self.search_videos:
                self.search_videos[aweme_id] = meta
                self._search_api_hits += 1

    def _consume_detail_payload(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        detail = payload.get("aweme_detail") or payload.get("aweme") or {}
        if not isinstance(detail, dict):
            return
        aweme_id = str(detail.get("aweme_id") or "")
        if not aweme_id:
            return
        author = detail.get("author") or {}
        is_note = (detail.get("aweme_type") == 68) or bool(detail.get("images"))
        url_kind = "note" if is_note else "video"
        meta = {
            "video_id": aweme_id,
            "title": _first_text(detail.get("desc") or detail.get("preview_title")),
            "author_name": str(author.get("nickname") or ""),
            "author_id": str(author.get("sec_uid") or author.get("uid") or ""),
            "source_url": f"https://www.douyin.com/{url_kind}/{aweme_id}",
            "content_kind": url_kind,
        }
        self.video_meta[aweme_id] = {**self.video_meta.get(aweme_id, {}), **meta}

    def _consume_comment_payload(self, payload: Any, video_id: str, is_reply: bool) -> None:
        if not isinstance(payload, dict):
            if video_id and not is_reply:
                self._comment_api_errors[video_id] = "评论接口返回非对象结构（异常数据结构）"
            return
        status_code = payload.get("status_code")
        status_msg = str(payload.get("status_msg") or "")
        if status_code in (8, 2154) or "请先登录" in status_msg or "未登录" in status_msg:
            self._login_expired_reason = f"抖音评论接口返回未登录状态（code={status_code} {status_msg}）".strip()
            return
        if status_code not in (None, 0):
            if video_id:
                self._comment_api_errors[video_id] = f"评论接口异常（code={status_code} {status_msg}）".strip()
            return
        has_comments_key = "comments" in payload
        has_data_key = "data" in payload
        raw_items = payload.get("comments") if has_comments_key else (payload.get("data") if has_data_key else None)
        # 抖音在 0 评论、关闭评论或翻到末页时，接口常返回 {"status_code": 0, "comments": null, "total": 0, "has_more": 0}。
        # 仅当既缺少列表字段或字段类型异常（非 list 且非 None）时才视为异常数据结构；
        # 若为 None 则按空列表走严格的零评论 / total 冲突校验，避免把正常零评论视频误判失败。
        if not (has_comments_key or has_data_key) or (raw_items is not None and not isinstance(raw_items, list)):
            if video_id and not is_reply and not self.comments.get(video_id):
                self._comment_api_errors[video_id] = "评论接口返回异常数据结构（缺少有效评论列表）"
            return
        items = raw_items if isinstance(raw_items, list) else []
        if not items and video_id and not is_reply:
            raw_total = payload.get("total")
            has_more_present = "has_more" in payload
            raw_has_more = payload.get("has_more")
            if isinstance(raw_total, bool):
                total_num = None
            else:
                try:
                    total_num = int(raw_total) if raw_total is not None else None
                except (TypeError, ValueError):
                    total_num = None
            if total_num is not None and total_num > 0:
                if not self.comments.get(video_id):
                    self._comment_api_errors[video_id] = f"评论接口声称共 {total_num} 条评论但返回空列表（疑似解析或风控异常）"
                return
            has_more_explicit_false = has_more_present and (
                raw_has_more is False or (type(raw_has_more) is int and raw_has_more == 0)
            )
            # 仅当明确给出 status_code==0、total==0 且显式 has_more 为 0/False 时，才确认为可靠 API 零评论证据
            if status_code == 0 and total_num == 0 and has_more_explicit_false:
                self._confirmed_zero_comment_videos.add(video_id)
            return
        if not isinstance(items, list):
            return
        bucket = self.comments.setdefault(video_id, OrderedDict())
        for comment in items:
            if not isinstance(comment, dict):
                continue
            text = str(comment.get("text") or comment.get("content") or "").strip()
            if not text:
                continue
            raw_cid = str(comment.get("cid") or comment.get("comment_id") or "").strip()
            cid = raw_cid or f"text:{abs(hash((video_id, text, (comment.get('user') or {}).get('uid'))))}"
            if cid in bucket:
                continue
            user = comment.get("user") or {}
            sec_uid = str(user.get("sec_uid") or "").strip()
            uid = str(user.get("uid") or "").strip()
            unique_id = str(user.get("unique_id") or "").strip()
            short_id = str(user.get("short_id") or "").strip()
            douyin_id = service.normalize_douyin_id(
                unique_id=unique_id,
                short_id=short_id,
                sec_uid=sec_uid,
                uid=uid,
            )
            nickname = str(user.get("nickname") or "").strip() or "抖音用户"
            author_region = str(
                comment.get("ip_label") or user.get("ip_location") or user.get("ip_label") or ""
            ).strip()
            comment_published_at = service._parse_timestamp(comment.get("create_time"))
            reply_to = ""
            if is_reply:
                reply_to = str(comment.get("reply_to_username") or "")
            bucket[cid] = {
                "platform": "douyin",
                "data_mode": "real",
                "text": text,
                "nickname": nickname,
                "author_id": sec_uid or uid,
                "sec_uid": sec_uid,
                "uid": uid,
                "douyin_uid": uid,
                "unique_id": unique_id,
                "short_id": short_id,
                "douyin_id": douyin_id,
                "douyin_id_source": "comment_api" if douyin_id else "",
                "platform_comment_id": raw_cid,
                "comment_published_at": comment_published_at,
                "profile_url": f"https://www.douyin.com/user/{sec_uid}" if sec_uid else "",
                "author_region": author_region,
                "like_count": int(comment.get("digg_count") or 0),
                "video_id": video_id,
                "video_url": f"https://www.douyin.com/video/{video_id}" if video_id else "",
                "video_title": (self.video_meta.get(video_id) or {}).get("title", ""),
                "keyword": self._current_keyword,
                "is_reply": is_reply,
                "reply_to": reply_to,
                "captured_at": now_iso(),
                "source": "douyin_collector",
                "_comment_id": cid,
            }

    # ---------- 页面辅助 ----------
    def _visible(self, page, selector: str) -> bool:
        try:
            locator = page.locator(selector).first
            return locator.count() > 0 and locator.is_visible(timeout=600)
        except Exception:
            return False

    def _is_captcha(self, page) -> bool:
        # 抖音的验证码中间页把拼图放在 iframe/SDK 里，外层 body 往往几乎为空，
        # 但标题会固定显示“验证码中间页”。仅靠 body 文本和 CSS 选择器会漏检。
        try:
            title = (page.title() or "").strip()
            if any(marker in title for marker in ("验证码", "安全验证", "验证中心", "访问验证", "中间页")):
                return True
        except Exception:
            pass
        for selector in CAPTCHA_SELECTORS:
            if self._visible(page, selector):
                return True
        # 第一段“点选图形”通过后，抖音往往会在搜索页/视频页再弹一次拖拽拼图。
        # 此时标题已恢复正常，必须检查验证码 iframe 内的文字才不会提前误判为通过。
        try:
            frames = list(page.frames)
        except Exception:
            frames = []
        for frame in frames:
            try:
                if not (
                    frame == page.main_frame
                    or "verifycenter" in frame.url
                    or "captcha" in frame.url.lower()
                ):
                    continue
                body_locator = frame.locator("body")
                if not body_locator.is_visible(timeout=500):
                    continue
                frame_text = body_locator.inner_text(timeout=700)
                if any(
                    marker in frame_text
                    for marker in (
                        "请完成下列验证",
                        "点击两个形状相同",
                        "按住左边按钮拖动",
                        "完成上方拼图",
                        "请完成安全验证",
                    )
                ):
                    return True
            except Exception:
                continue
        try:
            body = page.locator("body").inner_text(timeout=1500)
            if ("请完成下列验证" in body or "请完成安全验证" in body or "拖动滑块" in body) and len(body) < 2000:
                return True
        except Exception:
            pass
        return False

    def _page_has_login_wall(self, page) -> bool:
        try:
            url = str(page.url or "")
            if "/login" in url or "passport.douyin.com" in url:
                self._login_expired_reason = f"页面跳转到登录页（{url[:100]}）"
                return True
        except Exception:
            pass
        try:
            body = page.locator("body").inner_text(timeout=1200)
            markers = ("扫码登录", "验证码登录", "登录后免费畅享", "请先登录", "登录抖音")
            if len(body) < 1600 and any(m in body for m in markers):
                self._login_expired_reason = "抖音页面要求扫码或验证码登录，当前登录态已失效"
                return True
        except Exception:
            pass
        return False

    def _is_login_expired(self, page) -> bool:
        if self._login_expired_reason:
            return True
        return self._page_has_login_wall(page)

    def _guard_login_prompt(self, page, where: str, reload_url: str = "") -> bool:
        """中途遇到抖音登录弹窗时，若允许交互等待，则暂停等待人工扫码恢复后再继续采集。
        返回 True 表示人工已恢复登录，False 表示当前未触发登录墙；超时或不可等待则抛出 LoginExpiredError。
        """
        if not self._is_login_expired(page):
            return False
        reason = self._login_expired_reason or "抖音登录态已失效，请重新登录后重试"
        if (
            not self.wait_captcha
            or self.login_wait_seconds <= 0
            or page is None
            or not callable(getattr(page, "wait_for_timeout", None))
        ):
            raise LoginExpiredError(reason)
        try:
            page.bring_to_front()
        except Exception:
            pass
        log(
            f"{where}弹出抖音登录/验证提示（{reason}），请在弹出的 Chrome 窗口完成扫码或验证登录；"
            f"任务将暂停并等待最多 {self.login_wait_seconds} 秒，登录完成后自动继续。"
        )
        self._set_task_status("waiting_verification", message=f"等待人工在 Chrome 中恢复抖音登录（{where}）")
        api_triggered = not self._page_has_login_wall(page)
        deadline = time.time() + self.login_wait_seconds
        last_notice = 0.0
        while time.time() < deadline:
            _check_stop()
            try:
                if page.is_closed():
                    raise LoginExpiredError("登录窗口被关闭，任务已停止。请重新登录后重试。")
            except LoginExpiredError:
                raise
            except Exception:
                pass
            try:
                page.wait_for_timeout(2000)
            except Exception:
                time.sleep(2.0)
            try:
                if page.is_closed():
                    raise LoginExpiredError("登录窗口被关闭，任务已停止。请重新登录后重试。")
            except LoginExpiredError:
                raise
            except Exception:
                pass
            # 若原先仅是接口返回未登录，等待用户操作后每隔 ~8 秒尝试检测是否仍有登录弹窗
            if api_triggered and time.time() - last_notice < 6:
                continue
            if not self._page_has_login_wall(page):
                time.sleep(1.0)
                if not self._page_has_login_wall(page):
                    self._login_expired_reason = ""
                    if reload_url:
                        try:
                            page.goto(reload_url, wait_until="domcontentloaded", timeout=45000)
                            self._wait_network(page, random.uniform(2.5, 4.0))
                        except Exception:
                            pass
                    if not self._is_login_expired(page):
                        log("抖音登录已恢复，继续采集。")
                        self._set_task_status("running", message="抖音登录已恢复，继续采集")
                        return True
                    api_triggered = not self._page_has_login_wall(page)
            if time.time() - last_notice > 25:
                left = max(0, int(deadline - time.time()))
                log(f"仍在等待恢复抖音登录，剩余 {left} 秒…")
                last_notice = time.time()
        raise LoginExpiredError(f"{reason}（等待 {self.login_wait_seconds} 秒后仍未恢复登录）")

    def _set_task_status(self, status: str, **stats: Any) -> None:
        merged = {**self.total_stats, **stats}
        self.total_stats = merged
        try:
            with db.session() as conn:
                service.update_task(conn, self.task_id, status=status, stats=merged)
        except Exception as exc:
            log(f"更新任务状态失败（不影响采集）：{exc}")

    def _guard_captcha(self, page, where: str) -> None:
        if not self._is_captcha(page):
            return
        try:
            page_title = page.title()
        except Exception:
            page_title = "验证码"
        try:
            page.bring_to_front()
        except Exception:
            pass
        log(
            f"{where}出现安全验证（{page_title}），请在弹出的 Chrome 窗口手动完成；"
            f"抖音可能连续要求两步验证（点选图形 + 拖动拼图），全部完成后才会继续。"
            f"任务将等待最多 {self.captcha_wait_seconds} 秒。"
        )
        self._set_task_status("waiting_verification", message=f"等待人工完成安全验证（{where}）")
        if not self.wait_captcha:
            raise CaptchaTimeout("遇到安全验证，且任务未开启“等待人工验证”")
        deadline = time.time() + self.captcha_wait_seconds
        last_notice = 0.0
        while time.time() < deadline:
            _check_stop()
            time.sleep(2.0)
            try:
                if page.is_closed():
                    raise CaptchaTimeout(
                        "验证窗口被关闭，任务已停止。请重新运行任务，并在弹出的 Chrome 窗口中完成验证。"
                    )
            except CaptchaTimeout:
                raise
            except Exception:
                pass
            if not self._is_captcha(page):
                # 给可能出现的第二步验证留出渲染时间，再确认一次。
                time.sleep(1.2)
                if not self._is_captcha(page):
                    log("安全验证已通过，继续采集。")
                    self._set_task_status("running", message="安全验证已通过，继续采集")
                    return
            if time.time() - last_notice > 30:
                left = int(deadline - time.time())
                log(f"仍在等待安全验证，剩余 {left} 秒…")
                last_notice = time.time()
        raise CaptchaTimeout(
            f"{where}安全验证等待超时。请先在浏览器完成验证后重新运行任务。"
        )

    def _page_text(self, page, selectors: List[str], limit: int = 500) -> str:
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                if locator.count() > 0:
                    text = (locator.inner_text(timeout=1000) or "").strip()
                    if text:
                        return text[:limit]
            except Exception:
                continue
        return ""

    def _wait_network(self, page, seconds: float) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            _check_stop()
            try:
                page.wait_for_timeout(300)
            except Exception:
                time.sleep(0.3)

    # ---------- 任务状态 ----------
    def _update(self, **stats: Any) -> None:
        merged = {**self.total_stats, **stats}
        self.total_stats = merged
        try:
            with db.session() as conn:
                service.update_task(conn, self.task_id, stats=merged)
        except Exception as exc:
            log(f"更新任务进度失败（不影响采集）：{exc}")

    def _progress(self, keyword_index: int, video_index: int, keyword_total: int) -> int:
        if keyword_total <= 0:
            return 0
        done = keyword_index + (video_index / max(1, self.max_videos))
        return min(96, max(1, int(done / keyword_total * 96)))

    # ---------- 搜索与视频 ----------
    def _extract_search_dom(self, page) -> None:
        try:
            anchors = page.eval_on_selector_all(
                'a[href*="/video/"], a[href*="/note/"], a[href*="/slides/"]',
                "els => els.map(a => ({href: a.href || '', text: (a.innerText || '').trim()}))",
            )
        except Exception:
            anchors = []
        for anchor in anchors:
            href = str(anchor.get("href") or "")
            match = re.search(r"/(video|note|slides)/(\d{15,25})", href)
            if not match:
                continue
            kind, video_id = match.group(1), match.group(2)
            url_kind = "note" if kind in ("note", "slides") else "video"
            if video_id not in self.video_meta:
                self.video_meta[video_id] = {
                    "video_id": video_id,
                    "title": str(anchor.get("text") or "")[:300],
                    "source_url": f"https://www.douyin.com/{url_kind}/{video_id}",
                    "content_kind": url_kind,
                }
            if video_id not in self.search_videos:
                self.search_videos[video_id] = self.video_meta[video_id]

    def _candidate_usable_count(self) -> int:
        usable = 0
        for video_id, meta in self.search_videos.items():
            if self._is_video_known_in_search(video_id):
                continue
            title = str(meta.get("title") or "")
            author_name = str(meta.get("author_name") or "")
            if not self._is_relevant_video(title, author_name, self._current_keyword):
                continue
            if self._is_other_province_video(title):
                continue
            usable += 1
        return usable

    def _search_page_empty_state(self, page) -> str:
        """检测搜索页是否出现抖音“无结果/为你推荐”提示：返回 'empty' / 'end_recommend' / ''。"""
        try:
            body_text = (page.locator("body").inner_text(timeout=1000) or "")[:2500]
        except Exception:
            return ""
        if any(marker in body_text for marker in _EMPTY_SEARCH_HARD_MARKERS):
            return "empty"
        if any(marker in body_text for marker in _SEARCH_END_RECOMMEND_MARKERS):
            return "end_recommend"
        return ""

    def search_keyword(self, page, keyword: str) -> List[str]:
        self._current_keyword = keyword
        self.search_videos = OrderedDict()
        self._search_api_hits = 0
        log(f"搜索关键词：{keyword}")
        self._update(current_keyword=keyword, message=f"正在搜索：{keyword}")
        url = build_search_url(keyword, self.sort_type, self.publish_time)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            log(f"搜索页加载异常（尝试继续）：{exc}")
        self._wait_network(page, random.uniform(3.2, 5.0))
        self._guard_captcha(page, "搜索页")
        if self._guard_login_prompt(page, "搜索页", reload_url=url):
            self._guard_captcha(page, "搜索页")
        empty_state = self._search_page_empty_state(page)
        if empty_state == "empty" and self._search_api_hits == 0:
            log(f"关键词「{keyword}」抖音无相关搜索结果，已忽略页面推荐视频。")
            return []
        # 搜索接口已返回结构化结果时，不再用全页 DOM 兜底去捞底部“为你推荐”链接
        if self._search_api_hits == 0 and empty_state != "empty":
            self._extract_search_dom(page)
        idle_rounds = 0
        last_count = len(self.search_videos)
        max_rounds = max(5, min(16, self.max_videos + 4))
        for round_index in range(max_rounds):
            _check_stop()
            if self._candidate_usable_count() >= self.max_videos:
                break
            if empty_state in ("empty", "end_recommend"):
                break
            try:
                page.mouse.move(720, 620)
                page.mouse.wheel(0, random.randint(1200, 1900))
            except Exception:
                pass
            self._wait_network(page, random.uniform(1.3, 2.1))
            empty_state = self._search_page_empty_state(page)
            if self._search_api_hits == 0 and empty_state != "empty":
                self._extract_search_dom(page)
            current = len(self.search_videos)
            if current == last_count:
                idle_rounds += 1
                if idle_rounds >= 3:
                    break
            else:
                idle_rounds = 0
            last_count = current
            if round_index == 2:
                self._guard_captcha(page, "搜索页")
        all_candidates = list(self.search_videos.keys())
        self.total_stats["search_hits"] = int(self.total_stats.get("search_hits", 0)) + len(all_candidates)
        video_ids = self.filter_candidate_videos(all_candidates)
        if not all_candidates:
            if self._is_login_expired(page):
                if self._guard_login_prompt(page, "搜索页", reload_url=url):
                    if self._search_api_hits == 0:
                        self._extract_search_dom(page)
                    all_candidates = list(self.search_videos.keys())
                    video_ids = self.filter_candidate_videos(all_candidates)
        if not all_candidates:
            if self._is_login_expired(page):
                raise LoginExpiredError(self._login_expired_reason or "抖音登录态已失效，请重新登录后重试")
            try:
                page_title = page.title()
                current_url = page.url
                body_text = page.locator("body").inner_text(timeout=1500)
                if "没有找到" in body_text or "暂无结果" in body_text:
                    log(f"关键词「{keyword}」没有搜索结果。")
                else:
                    reason = f"关键词「{keyword}」未解析到视频（页面标题：{page_title!r}）"
                    log(f"{reason}，URL：{current_url[:120]}")
                    self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
                    self.failed_items.append({"type": "keyword", "keyword": keyword, "reason": reason})
            except Exception as exc:
                reason = f"关键词「{keyword}」搜索页解析异常：{exc}"
                log(reason)
                self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
                self.failed_items.append({"type": "keyword", "keyword": keyword, "reason": reason[:200]})
        else:
            log(
                f"关键词「{keyword}」发现 {len(all_candidates)} 个视频，"
                f"预过滤后待采集 {len(video_ids)} 个"
            )
        return video_ids

    def _extract_comments_dom(self, page, video_id: str) -> List[Dict[str, Any]]:
        items = []
        for selector in COMMENT_ITEM_SELECTORS:
            try:
                locator = page.locator(selector)
                count = locator.count()
                if count:
                    items = [locator.nth(index) for index in range(min(count, self.max_comments * 2))]
                    break
            except Exception:
                continue
        results: List[Dict[str, Any]] = []
        for item in items:
            try:
                text = ""
                for selector in COMMENT_TEXT_SELECTORS:
                    target = item.locator(selector).first
                    if target.count():
                        text = (target.inner_text(timeout=700) or "").strip()
                        if text:
                            break
                if not text:
                    text = (item.inner_text(timeout=700) or "").strip()
                if not text:
                    continue
                nickname = ""
                for selector in COMMENT_USER_SELECTORS:
                    target = item.locator(selector).first
                    if target.count():
                        nickname = (target.inner_text(timeout=700) or "").strip()
                        if nickname:
                            break
                sec_uid = ""
                profile_url = ""
                try:
                    anchor = item.locator('a[href*="/user/"]').first
                    if anchor.count():
                        profile_url = (anchor.get_attribute("href", timeout=700) or "").strip()
                        if profile_url.startswith("//"):
                            profile_url = "https:" + profile_url
                        elif profile_url.startswith("/"):
                            profile_url = "https://www.douyin.com" + profile_url
                        match = re.search(r"/user/([^/?#]+)", profile_url)
                        if match:
                            sec_uid = match.group(1)
                except Exception:
                    pass
                results.append({
                    "platform": "douyin",
                    "data_mode": "real",
                    "text": text[:1500],
                    "nickname": nickname[:80] or "抖音用户",
                    "author_id": sec_uid,
                    "sec_uid": sec_uid,
                    "uid": "",
                    "douyin_uid": "",
                    "douyin_id": "",
                    "douyin_id_source": "",
                    "profile_url": profile_url,
                    "author_region": "",
                    "video_id": video_id,
                    "video_url": f"https://www.douyin.com/video/{video_id}",
                    "video_title": (self.video_meta.get(video_id) or {}).get("title", ""),
                    "keyword": self._current_keyword,
                    "is_reply": False,
                    "captured_at": now_iso(),
                    "source": "douyin_collector",
                    "_dom_fallback": True,
                })
            except Exception:
                continue
        return results

    def _comment_scroll_point(self, page) -> tuple[float, float]:
        for selector in COMMENT_CONTAINER_SELECTORS:
            try:
                locator = page.locator(selector).first
                if locator.count() > 0:
                    box = locator.bounding_box(timeout=600)
                    if box and box.get("width", 0) > 80 and box.get("height", 0) > 80:
                        return (box["x"] + box["width"] * 0.5, box["y"] + min(box["height"] * 0.5, 320.0))
            except Exception:
                continue
        return (1120.0, 640.0)

    def _expand_replies(self, page, video_id: str, max_clicks: Optional[int] = None) -> int:
        budget = self.max_reply_expands if max_clicks is None else max(0, int(max_clicks))
        if not self.include_replies or budget <= 0:
            return 0
        # 注意：不能因一级评论已达 max_comments 就提前退出，否则抖音首页默认返回 20 条一级评论时，
        # 当用户配置 max_comments<=20 或滚满上限后，二级回复将永远无法展开。
        expanded = 0
        raw_reply_cap = max(self.max_comments * 3, 200) + 60
        candidate_selectors = [
            '[data-e2e="comment-list"] button, [data-e2e="comment-list"] span, [data-e2e="comment-list"] div[role="button"]',
            '[class*="comment"] button, [class*="comment"] span, [class*="comment"] div[role="button"]',
            "button, span, div",
        ]
        locator = None
        total = 0
        for sel in candidate_selectors:
            try:
                loc = page.locator(sel).filter(has_text=_EXPAND_REPLY_TEXT_RE)
                cnt = loc.count()
                if cnt > 0:
                    locator = loc
                    total = min(cnt, budget * 4)
                    break
            except Exception:
                continue
        if locator is None or total <= 0:
            return 0
        for idx in range(total):
            _check_stop()
            if expanded >= budget:
                break
            if len(self.comments.get(video_id, {})) >= raw_reply_cap:
                break
            try:
                btn = locator.nth(idx)
                if not btn.is_visible(timeout=400):
                    continue
                btn_text = re.sub(r"\s+", " ", (btn.inner_text(timeout=500) or "")).strip()
                if not btn_text or len(btn_text) > 28 or "收起" in btn_text or not _EXPAND_REPLY_TEXT_RE.match(btn_text):
                    continue
                btn.scroll_into_view_if_needed(timeout=800)
                btn.click(timeout=1200)
                expanded += 1
                self._wait_network(page, random.uniform(0.7, 1.3))
            except Exception:
                continue
        if expanded:
            self.total_stats["replies_expanded"] = int(self.total_stats.get("replies_expanded", 0)) + expanded
            log(f"视频 {video_id} 展开二级回复 {expanded} 处")
        return expanded

    def _switch_comments_to_latest(self, page, video_id: str) -> bool:
        """开启评论新鲜度过滤时，尝试将抖音评论区切换为「按最新」排序，减少老视频热评空转。
        页面无排序切换控件或点击失败时静默回退默认排序，不影响正常采集。
        """
        if self.comment_max_age_days <= 0:
            return False
        comment_scopes = (
            '[data-e2e="comment-list"] button, [data-e2e="comment-list"] span, [data-e2e="comment-list"] div[role="button"], '
            '[class*="comment"] button, [class*="comment"] span, [class*="comment"] div[role="button"]',
            'div[role="menuitem"], li[role="menuitem"], [class*="popover"] span, [class*="dropdown"] span',
        )

        def _try_click_latest(selector: str) -> bool:
            try:
                loc = page.locator(selector).filter(has_text=_COMMENT_LATEST_SORT_RE)
                cnt = min(loc.count(), 8)
            except Exception:
                return False
            for idx in range(cnt):
                try:
                    el = loc.nth(idx)
                    if not el.is_visible(timeout=350):
                        continue
                    txt = re.sub(r"\s+", "", (el.inner_text(timeout=400) or ""))
                    if not txt or len(txt) > 8 or not _COMMENT_LATEST_SORT_RE.match(txt):
                        continue
                    el.click(timeout=1000)
                    return True
                except Exception:
                    continue
            return False

        # 1) 直接尝试点击评论区显式可见的“最新 / 按时间”标签
        if _try_click_latest(comment_scopes[0]):
            self._wait_network(page, random.uniform(1.0, 1.6))
            log(f"视频 {video_id} 已切换评论区为按最新排序")
            return True

        # 2) 若是下拉排序控件（如“热门 / 默认排序”），先展开再选“最新”
        try:
            trig_loc = page.locator(comment_scopes[0]).filter(has_text=_COMMENT_SORT_TRIGGER_RE)
            trig_cnt = min(trig_loc.count(), 4)
        except Exception:
            trig_cnt = 0
        for idx in range(trig_cnt):
            try:
                trig = trig_loc.nth(idx)
                if not trig.is_visible(timeout=350):
                    continue
                ttxt = re.sub(r"\s+", "", (trig.inner_text(timeout=400) or ""))
                if not ttxt or len(ttxt) > 10 or not _COMMENT_SORT_TRIGGER_RE.match(ttxt):
                    continue
                trig.click(timeout=1000)
                self._wait_network(page, 0.45)
                if _try_click_latest(comment_scopes[1]) or _try_click_latest(comment_scopes[0]):
                    self._wait_network(page, random.uniform(1.0, 1.6))
                    log(f"视频 {video_id} 已通过排序菜单切换评论区为按最新排序")
                    return True
            except Exception:
                continue
        return False

    def _select_video_records(self, records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int, int]:
        """按 max_comments 裁剪一级评论，同时保留已展开的二级回复不被一级分页挤掉。
        开启评论新鲜度过滤时优先保留最新发布的评论。
        返回 (selected_records, fresh_kept_count, old_count)。
        """
        reply_cap = max(self.max_comments, 40)
        if self.comment_max_age_days > 0:
            fresh_recs = [r for r in records if not self._is_comment_too_old(r.get("comment_published_at"))]
            old_recs = [r for r in records if self._is_comment_too_old(r.get("comment_published_at"))]
            fresh_top = [r for r in fresh_recs if not r.get("is_reply")]
            fresh_replies = [r for r in fresh_recs if r.get("is_reply")]
            # 按评论发布时间倒序优先保留最新评论（缺失发布时间的排在有明确时间的之后）
            fresh_top.sort(
                key=lambda r: (1 if r.get("comment_published_at") else 0, str(r.get("comment_published_at") or "")),
                reverse=True,
            )
            fresh_replies.sort(
                key=lambda r: (1 if r.get("comment_published_at") else 0, str(r.get("comment_published_at") or "")),
                reverse=True,
            )
            kept_fresh = fresh_top[: self.max_comments] + fresh_replies[:reply_cap]
            return kept_fresh + old_recs, len(kept_fresh), len(old_recs)
        top_recs = [r for r in records if not r.get("is_reply")]
        reply_recs = [r for r in records if r.get("is_reply")]
        kept = top_recs[: self.max_comments] + reply_recs[:reply_cap]
        return kept, len(kept), 0

    def _classify_empty_video_page(self, page, video_id: str, goto_error: str = "") -> tuple[bool, str]:
        """严格区分可靠零评论证据与页面解析异常/证据冲突。返回 (is_real_zero_comments, failure_reason)。"""
        if self._is_login_expired(page):
            raise LoginExpiredError(self._login_expired_reason or "抖音登录态已失效，请重新登录后重试")
        if video_id in self._comment_api_errors:
            return False, self._comment_api_errors[video_id]
        api_zero_confirmed = video_id in self._confirmed_zero_comment_videos
        zero_phrases = (
            "暂无评论", "还没有评论", "抢沙发", "成为第一个评论",
            "评论已关闭", "作者关闭了评论",
        )
        body_text = ""
        try:
            body_text = page.locator("body").inner_text(timeout=1200) or ""
        except Exception:
            body_text = ""
        # 先检查页面是否存在正向评论数（如“10条评论”）；若存在则即便 API 返回零评论也属证据冲突/解析异常
        pos_match = re.search(r"(?<![0-9])[1-9]\d*\s*条评论", body_text)
        if pos_match:
            if api_zero_confirmed:
                return False, f"评论证据冲突：接口返回零评论，但页面明确显示「{pos_match.group(0)}」（解析异常）"
            return False, f"页面显示存在评论（{pos_match.group(0)}）但未解析到评论内容（页面解析异常）"
        if api_zero_confirmed:
            return True, ""
        if any(marker in body_text for marker in zero_phrases):
            return True, ""
        # 严格数字边界匹配，避免“10条评论”“20 条评论”误匹配“0条评论”
        if re.search(r"(?<![0-9])0\s*条评论", body_text):
            return True, ""
        if goto_error:
            return False, f"视频页加载失败：{goto_error}"
        return False, "未解析到评论且缺少可靠零评论证据（页面解析异常或待确认）"

    def _resolve_target_video_url(self, page, short_url: str) -> str:
        """在已登录浏览器会话中跟随抖音分享短链跳转，提取真实视频 ID。"""
        url = str(short_url or "").strip()
        direct_vid = service.extract_douyin_video_id_from_url(url)
        if direct_vid:
            return direct_vid
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() not in ("http", "https") or not (
            host == "douyin.com" or host.endswith(".douyin.com") or host == "iesdouyin.com" or host.endswith(".iesdouyin.com")
        ):
            return ""
        log(f"正在解析定向视频短链：{url}")
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        self._wait_network(page, random.uniform(1.4, 2.2))
        self._guard_captcha(page, "定向视频页")
        self._guard_login_prompt(page, "定向视频页", reload_url=url)
        return service.extract_douyin_video_id_from_url(str(page.url or ""))

    def _is_comment_too_old(self, comment_published_at: Any) -> bool:
        if self.comment_max_age_days <= 0:
            return False
        pub_dt = service._parse_iso_dt(comment_published_at)
        if pub_dt is None:
            return False
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.comment_max_age_days)
        return pub_dt < cutoff

    def _fresh_comment_count(self, video_id: str) -> int:
        bucket = self.comments.get(video_id) or {}
        if self.comment_max_age_days <= 0:
            return len(bucket)
        return sum(1 for rec in bucket.values() if not self._is_comment_too_old(rec.get("comment_published_at")))

    def collect_video(
        self,
        context,
        video_id: str,
        page=None,
    ) -> List[Dict[str, Any]]:
        owns_page = page is None
        if owns_page:
            page = context.new_page()
            self._attach_network(page)
        dom_records: List[Dict[str, Any]] = []
        self._last_video_outcome = ""
        self._comment_api_errors.pop(video_id, None)
        goto_error = ""
        try:
            existing_src = str((self.video_meta.get(video_id) or {}).get("source_url") or "")
            target_url = (
                existing_src
                if re.match(r"^https?://(?:www\.)?douyin\.com/(?:video|note|slides)/\d+", existing_src)
                else VIDEO_URL.format(video_id=video_id)
            )
            log(f"打开视频 {video_id}")
            try:
                page.goto(
                    target_url,
                    wait_until="domcontentloaded", timeout=45000,
                )
            except Exception as exc:
                goto_error = str(exc)[:160]
                log(f"视频页加载异常（尝试继续）：{exc}")
            self._wait_network(page, random.uniform(3.0, 4.6))
            self._guard_captcha(page, "视频页")
            if self._guard_login_prompt(page, "视频页", reload_url=target_url):
                self._guard_captcha(page, "视频页")
            title = self._page_text(page, VIDEO_DESC_SELECTORS, limit=300)
            if title:
                self.video_meta[video_id] = {**self.video_meta.get(video_id, {}), "title": title}
            if video_id not in self.video_meta:
                meta_description = ""
                try:
                    meta_description = page.locator('meta[property="og:description"]').first.get_attribute("content") or ""
                except Exception:
                    pass
                self.video_meta[video_id] = {
                    "video_id": video_id, "title": meta_description[:300],
                    "source_url": f"https://www.douyin.com/video/{video_id}",
                }
            # 详情页读到完整标题后二次校验：若非用户显式定向视频，则拦截无关视频与外省视频
            vmeta = self.video_meta.get(video_id) or {}
            vtitle = str(vmeta.get("title") or "")
            vauthor = str(vmeta.get("author_name") or "")
            if not getattr(self, "_skip_region_video_check", False) and not self._is_relevant_video(
                vtitle, vauthor, self._current_keyword
            ):
                self.total_stats["skipped_videos_irrelevant"] = int(self.total_stats.get("skipped_videos_irrelevant", 0)) + 1
                log(f"详情页判定为无关推荐视频，跳过深滚：{video_id}（{vtitle[:36]}）")
                self.comments.pop(video_id, None)
                self._last_video_outcome = "skipped_irrelevant"
                return []
            other_prov = (
                None
                if getattr(self, "_skip_region_video_check", False)
                else self._is_other_province_video(vtitle)
            )
            if other_prov:
                self.total_stats["skipped_videos_region"] = int(self.total_stats.get("skipped_videos_region", 0)) + 1
                log(f"详情页标题含外省「{other_prov}」，跳过深滚：{video_id}")
                self.comments.pop(video_id, None)
                self._last_video_outcome = "skipped_region"
                return []

            # 开启近 N 天评论过滤时，优先尝试切到“按最新”排序，避免老视频热评区空转
            if self.comment_max_age_days > 0 and video_id not in self._confirmed_zero_comment_videos:
                self._switch_comments_to_latest(page, video_id)

            # 首屏加载完先尝试展开顶部热评里的二级回复（避免滚到底部后顶部评论被虚拟列表卸载）
            reply_budget_left = self.max_reply_expands if self.include_replies else 0
            initial_expand_ran = False
            if reply_budget_left > 0 and self.comments.get(video_id):
                initial_expand_ran = True
                reply_budget_left -= self._expand_replies(page, video_id, max_clicks=reply_budget_left)

            # 动态计算滚动轮次，优先定位实际评论滚动容器
            max_scroll_rounds = max(10, min(40, self.max_comments // 12 + 4))
            scroll_x, scroll_y = self._comment_scroll_point(page)
            idle_rounds = 0
            last_count = 0
            scrolled_rounds = 0
            raw_cap = max(self.max_comments * 3, 200) if self.comment_max_age_days > 0 else self.max_comments
            for round_index in range(max_scroll_rounds):
                _check_stop()
                if video_id in self._confirmed_zero_comment_videos and not self.comments.get(video_id):
                    break
                current_count = len(self.comments.get(video_id, {}))
                if self._fresh_comment_count(video_id) >= self.max_comments or current_count >= raw_cap:
                    break
                try:
                    page.mouse.move(scroll_x, scroll_y)
                    page.mouse.wheel(0, random.randint(900, 1500))
                except Exception:
                    try:
                        page.evaluate("window.scrollBy(0, 1200)")
                    except Exception:
                        pass
                scrolled_rounds += 1
                self._wait_network(page, random.uniform(1.2, 1.9))
                new_count = len(self.comments.get(video_id, {}))
                if round_index == 3:
                    self._guard_captcha(page, "视频页")
                if new_count == last_count and new_count == current_count:
                    idle_rounds += 1
                    if idle_rounds >= 3:
                        break
                else:
                    idle_rounds = 0
                last_count = new_count
            if self.comments.get(video_id):
                if reply_budget_left > 0 and (scrolled_rounds > 0 or not initial_expand_ran):
                    self._expand_replies(page, video_id, max_clicks=reply_budget_left)
            else:
                dom_records = self._extract_comments_dom(page, video_id)
            network_records = list((self.comments.pop(video_id, None) or {}).values())
            # 网络接口拿到评论时优先使用；否则使用同一详情页的 DOM 兜底结果。
            records = network_records or dom_records
            if not records:
                is_zero_ok, fail_reason = self._classify_empty_video_page(page, video_id, goto_error=goto_error)
                if not is_zero_ok:
                    log(f"视频 {video_id} 判定为解析异常：{fail_reason}")
                    self._last_video_outcome = "failed"
                    self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
                    fail_entry: Dict[str, Any] = {
                        "type": "video",
                        "keyword": self._current_keyword,
                        "video_id": video_id,
                        "reason": fail_reason[:200],
                    }
                    if getattr(self, "_skip_region_video_check", False):
                        fail_entry["is_target_video"] = True
                    self.failed_items.append(fail_entry)
                    return []
            self._last_video_outcome = "succeeded"
            # 补全视频标题；保留最多 max_comments 条一级评论 + 已展开的二级回复
            video_info = self.video_meta.get(video_id, {})
            for record in records:
                record["video_title"] = video_info.get("title") or record.get("video_title") or ""
                record["video_url"] = video_info.get("source_url") or record.get("video_url") or ""
            selected_records, kept_fresh_cnt, old_cnt = self._select_video_records(records)
            if self.comment_max_age_days > 0:
                log(
                    f"视频 {video_id} 收集评论 {len(selected_records)} 条"
                    f"（近 {self.comment_max_age_days} 天内 {kept_fresh_cnt} 条，超期 {old_cnt} 条）"
                )
                return selected_records
            log(f"视频 {video_id} 收集评论 {len(selected_records)} 条")
            return selected_records
        except CaptchaTimeout:
            raise
        except LoginExpiredError:
            raise
        except StopRequested:
            raise
        except Exception as exc:
            log(f"视频 {video_id} 解析异常：{exc}")
            self._last_video_outcome = "failed"
            self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
            fail_entry = {
                "type": "video",
                "keyword": self._current_keyword,
                "video_id": video_id,
                "reason": str(exc)[:200],
            }
            if getattr(self, "_skip_region_video_check", False):
                fail_entry["is_target_video"] = True
            self.failed_items.append(fail_entry)
            self.comments.pop(video_id, None)
            return []
        finally:
            if owns_page:
                try:
                    page.close()
                except Exception:
                    pass

    def _process_video(
        self,
        context,
        video_page,
        video_id: str,
        keyword: str,
        progress_after: int,
        label_prefix: str = "已完成",
        skip_region_video_check: bool = False,
    ) -> None:
        self._current_keyword = keyword
        prev_skip = getattr(self, "_skip_region_video_check", False)
        self._skip_region_video_check = bool(skip_region_video_check)
        try:
            records = self.collect_video(context, video_id, page=video_page)
        finally:
            self._skip_region_video_check = prev_skip
        outcome = self._last_video_outcome or "succeeded"
        if outcome in ("skipped_region", "skipped_irrelevant"):
            self._update(progress=progress_after)
            return
        self.total_stats["videos_attempted"] = int(self.total_stats.get("videos_attempted", 0)) + 1
        if outcome == "failed":
            self.total_stats["videos_failed"] = int(self.total_stats.get("videos_failed", 0)) + 1
            self._update(
                progress=progress_after,
                message=(
                    f"视频 {video_id} 解析失败（成功 {self.total_stats['videos_succeeded']} / "
                    f"失败 {self.total_stats['videos_failed']}）"
                ),
            )
            return
        if records:
            with db.session() as conn:
                stats = service.ingest_records(
                    conn,
                    records,
                    task_id=self.task_id,
                    commit_each=False,
                    comment_max_age_days=self.comment_max_age_days,
                    only_target_province=self.only_target_province,
                    target_province=self.target_province,
                )
            for key in ("new_leads", "updated_leads", "new_evidence", "skipped", "filtered_region", "filtered_old"):
                self.total_stats[key] = int(self.total_stats.get(key, 0)) + int(stats.get(key, 0))
        self.total_stats["videos_succeeded"] = int(self.total_stats.get("videos_succeeded", 0)) + 1
        self.total_stats["scanned_videos"] = int(self.total_stats.get("videos_succeeded", 0))
        if video_id and video_id not in self.succeeded_video_ids:
            self.succeeded_video_ids.append(video_id)
            self.total_stats["succeeded_video_ids"] = self.succeeded_video_ids[:1000]
        self.total_stats["comments_seen"] = int(self.total_stats.get("comments_seen", 0)) + len(records)
        self._update(
            progress=progress_after,
            message=(
                f"{label_prefix}视频 {self.total_stats['videos_succeeded']} 个，"
                f"累计评论 {self.total_stats['comments_seen']} 条"
            ),
        )

    def _execute_direct_video_entries(
        self,
        context,
        video_page,
        entries: List[Dict[str, str]],
        *,
        base_unit: int,
        total_units: int,
        label_prefix: str,
        action_verb: str,
        skip_region_video_check: bool = False,
    ) -> Any:
        count = len(entries)
        for video_index, entry in enumerate(entries):
            _check_stop()
            orig_keyword = entry.get("keyword") or (self.keywords[0] if self.keywords else "定向视频")
            raw_vid = str(entry.get("video_id") or "").strip()
            raw_url = str(entry.get("url") or "").strip()
            entry_skip_check = bool(skip_region_video_check or entry.get("is_target_video"))
            prog_before = min(96, max(1, int(((base_unit + (video_index / max(1, count))) / total_units) * 96)))
            prog_after = min(96, max(1, int(((base_unit + ((video_index + 1) / max(1, count))) / total_units) * 96)))
            if video_page.is_closed():
                video_page = context.new_page()
                self._attach_network(video_page)
            video_id = raw_vid
            if not video_id and raw_url:
                self._update(
                    progress=prog_before,
                    current_keyword=orig_keyword,
                    message=f"正在解析定向视频链接：{raw_url}",
                )
                try:
                    video_id = self._resolve_target_video_url(video_page, raw_url)
                except (CaptchaTimeout, LoginExpiredError, StopRequested):
                    raise
                except Exception as exc:
                    video_id = ""
                    fail_reason = f"短链解析异常：{str(exc)[:140]}"
                    log(fail_reason)
                    self.total_stats["search_hits"] = int(self.total_stats.get("search_hits", 0)) + 1
                    self.total_stats["videos_attempted"] = int(self.total_stats.get("videos_attempted", 0)) + 1
                    self.total_stats["videos_failed"] = int(self.total_stats.get("videos_failed", 0)) + 1
                    self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
                    fail_item: Dict[str, Any] = {
                        "type": "video",
                        "keyword": orig_keyword,
                        "video_id": "",
                        "url": raw_url,
                        "reason": fail_reason,
                    }
                    if entry_skip_check:
                        fail_item["is_target_video"] = True
                    self.failed_items.append(fail_item)
                    self._update(progress=prog_after, message=fail_reason)
                    continue
                if not video_id:
                    fail_reason = f"未能从短链解析出有效视频 ID：{raw_url}"
                    log(fail_reason)
                    self.total_stats["search_hits"] = int(self.total_stats.get("search_hits", 0)) + 1
                    self.total_stats["videos_attempted"] = int(self.total_stats.get("videos_attempted", 0)) + 1
                    self.total_stats["videos_failed"] = int(self.total_stats.get("videos_failed", 0)) + 1
                    self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
                    fail_item = {
                        "type": "video",
                        "keyword": orig_keyword,
                        "video_id": "",
                        "url": raw_url,
                        "reason": fail_reason[:200],
                    }
                    if entry_skip_check:
                        fail_item["is_target_video"] = True
                    self.failed_items.append(fail_item)
                    self._update(progress=prog_after, message=fail_reason[:160])
                    continue
            if not video_id or video_id in self.processed_videos:
                continue
            self.queued_videos.discard(video_id)
            self.processed_videos.add(video_id)
            self.total_stats["search_hits"] = int(self.total_stats.get("search_hits", 0)) + 1
            self._update(
                progress=prog_before,
                current_keyword=orig_keyword,
                message=f"正在{action_verb}：{video_id}",
            )
            self._process_video(
                context, video_page, video_id, orig_keyword,
                progress_after=prog_after,
                label_prefix=label_prefix,
                skip_region_video_check=entry_skip_check,
            )
            if entry_skip_check and self._last_video_outcome == "succeeded":
                try:
                    with db.session() as conn:
                        service.mark_watched_video_scanned(conn, video_id=video_id, url=raw_url)
                except Exception:
                    pass
            _sleep(random.uniform(self.delay_min, self.delay_max))
        return video_page

    def _execute_plan(self, context, page, video_page) -> None:
        """执行采集计划：分别处理关键词搜索、指定视频定向挖评与指定失败视频重试。"""
        keyword_total = len(self.retry_keywords)
        target_video_total = len(self.target_videos)
        retry_video_total = len(self.retry_videos)
        total_units = max(1, keyword_total + (1 if target_video_total else 0) + (1 if retry_video_total else 0))

        # 1) 执行关键词搜索与采集（交叉排除原任务已成功视频与已指定原关键词归属的失败视频）
        reserved_retry_ids = set(self._retry_video_id_set)
        excluded_ids = set(self.exclude_video_ids) - reserved_retry_ids
        for keyword_index, keyword in enumerate(self.retry_keywords):
            _check_stop()
            self._update(
                progress=self._progress(keyword_index, 0, total_units),
                current_keyword=keyword,
                message=f"正在搜索：{keyword}",
            )
            video_ids = self.search_keyword(page, keyword)
            if not video_ids:
                self._update()
                continue
            for video_index, video_id in enumerate(video_ids):
                _check_stop()
                if video_id in excluded_ids:
                    self.skipped_videos.add(video_id)
                    self.queued_videos.discard(video_id)
                    self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                    continue
                if video_id in reserved_retry_ids:
                    # 保留给指定失败视频阶段按原始关键词处理，避免被其他失败关键词抢占归属或重复处理
                    self.queued_videos.discard(video_id)
                    continue
                if video_id in self.processed_videos:
                    self.queued_videos.discard(video_id)
                    self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                    continue
                self.queued_videos.discard(video_id)
                self.processed_videos.add(video_id)
                self._update(
                    progress=self._progress(keyword_index, video_index, total_units),
                    current_keyword=keyword,
                    message=f"正在读取视频评论：{video_id}",
                )
                if video_page.is_closed():
                    video_page = context.new_page()
                    self._attach_network(video_page)
                self._process_video(
                    context, video_page, video_id, keyword,
                    progress_after=self._progress(keyword_index, video_index + 1, total_units),
                    label_prefix="已完成",
                )
                _sleep(random.uniform(self.delay_min, self.delay_max))
            _sleep(random.uniform(2.5, 5.0))

        next_unit = keyword_total
        # 2) 执行指定视频链接定向挖评（不因视频标题跳过，仍严格按评论 IP 属地过滤）
        if target_video_total:
            video_page = self._execute_direct_video_entries(
                context, video_page, self.target_videos,
                base_unit=next_unit, total_units=total_units,
                label_prefix="已定向采集", action_verb="定向采集视频",
                skip_region_video_check=True,
            )
            next_unit += 1

        # 3) 执行指定失败视频重试（保留每个视频各自的原始关键词与短链）
        if retry_video_total:
            self._execute_direct_video_entries(
                context, video_page, self.retry_videos,
                base_unit=next_unit, total_units=total_units,
                label_prefix="已重试", action_verb="重试失败视频",
                skip_region_video_check=False,
            )

    def run(self) -> Dict[str, Any]:
        playwright = None
        context = None
        try:
            playwright, context = self._launch()
            page = context.new_page()
            self._attach_network(page)
            video_page = context.new_page()
            self._attach_network(video_page)
            self.total_stats["message"] = "浏览器已就绪，准备搜索"
            self._update()
            self._execute_plan(context, page, video_page)
            self.total_stats["progress"] = 100
            self.total_stats["message"] = "采集完成"
            self.total_stats["current_keyword"] = ""
            self.total_stats["elapsed_seconds"] = int(time.time() - self.run_started)
            return self.total_stats
        finally:
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if playwright is not None:
                    playwright.stop()
            except Exception:
                pass


def _handle_signal(signum, frame):  # type: ignore[no-untyped-def]
    stopflag.request_stop()
    log("收到停止信号，正在收尾…")


def run_task(task_id: int, log_path: Optional[Path] = None) -> int:
    platform_utils.ensure_utf8_stdio()
    db.init_db()
    platform_utils.register_stop_signals(_handle_signal)
    stopflag.bind_stop_file(platform_utils.stop_flag_path(LOG_DIR, task_id))
    with db.session() as conn:
        task = service.get_task(conn, task_id)
        settings = db.get_settings(conn)
        if task["status"] in service.TERMINAL_TASK_STATUSES and task["status"] != "interrupted":
            log(f"任务 #{task_id} 当前状态为 {task['status']}，不再执行。")
            return 0
        log_path = log_path or Path(task.get("log_path") or (LOG_DIR / f"task-{task_id}.log"))
        service.update_task(
            conn, task_id, status="running", pid=os.getpid(), log_path=str(log_path), started=True,
            stats={
                "progress": 1, "search_hits": 0, "scanned_videos": 0,
                "videos_attempted": 0, "videos_succeeded": 0, "videos_failed": 0,
                "comments_seen": 0,
                "new_leads": 0, "updated_leads": 0, "new_evidence": 0,
                "skipped": 0, "filtered_region": 0, "filtered_old": 0, "skipped_videos_region": 0,
                "skipped_videos_irrelevant": 0,
                "skipped_videos_dup": 0, "replies_expanded": 0,
                "errors": 0, "message": "正在启动 Chrome…",
                "current_keyword": "",
            },
            error="",
        )
    target_videos_cnt = len((task.get("config") or {}).get("target_videos") or [])
    log(
        f"任务 #{task_id} 开始：{task['name']}，关键词 {len(task['keywords'])} 个"
        + (f"，定向视频 {target_videos_cnt} 个" if target_videos_cnt else "")
    )
    collector = DouyinCollector(task, settings)
    try:
        final_stats = collector.run()
    except StopRequested:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="stopped", finished=True,
                failure_reason="用户手动停止任务",
                failed_items=collector.failed_items,
                stats={**collector.total_stats, "message": "任务已停止"},
            )
        log("任务已停止。")
        return 0
    except LoginExpiredError as exc:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="login_expired", finished=True,
                error=str(exc), failure_reason=str(exc),
                failed_items=collector.failed_items,
                stats={**collector.total_stats, "message": "抖音登录态已失效，请重新登录后重试"},
            )
        log(f"登录失效：{exc}")
        return 1
    except PlaywrightUnavailable as exc:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="failed", finished=True,
                error=str(exc), failure_reason=str(exc),
                failed_items=collector.failed_items,
                stats={**collector.total_stats, "message": str(exc)},
            )
        log(str(exc))
        return 1
    except CaptchaTimeout as exc:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="waiting_verification", finished=True,
                error=str(exc), failure_reason=str(exc),
                failed_items=collector.failed_items,
                stats={**collector.total_stats, "message": str(exc)},
            )
        log(str(exc))
        return 1
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="failed", finished=True,
                error=detail[:500], failure_reason=detail[:500],
                failed_items=collector.failed_items,
                stats={**collector.total_stats, "message": f"采集失败：{detail[:200]}"},
            )
        log(f"任务失败：{detail}")
        return 1
    final_status, failure_reason, final_msg = service.evaluate_task_outcome(
        final_stats, collector.failed_items
    )
    final_stats["message"] = final_msg
    with db.session() as conn:
        service.update_task(
            conn, task_id, status=final_status, finished=True,
            stats=final_stats, error=failure_reason, failure_reason=failure_reason,
            failed_items=collector.failed_items,
        )
    log(
        f"任务结束（{service.TASK_STATUS_LABELS.get(final_status, final_status)}）："
        f"视频 {final_stats.get('scanned_videos', 0)} 个，评论 {final_stats.get('comments_seen', 0)} 条，"
        f"新增线索 {final_stats.get('new_leads', 0)}，更新 {final_stats.get('updated_leads', 0)}，"
        f"跳过外省视频 {final_stats.get('skipped_videos_region', 0)} 个，"
        f"跳过无关视频 {final_stats.get('skipped_videos_irrelevant', 0)} 个，"
        f"跳过重复视频 {final_stats.get('skipped_videos_dup', 0)} 个，"
        f"展开回复 {final_stats.get('replies_expanded', 0)} 处，IP 属地筛选跳过 {final_stats.get('filtered_region', 0)} 条"
        + (f"，跳过过期老评论 {final_stats.get('filtered_old', 0)} 条" if final_stats.get("filtered_old") else "")
        + "。"
        + (f" 原因：{failure_reason}" if failure_reason else "")
    )
    return 0


def _wait_for_login_pages(context) -> None:
    # 同步 Playwright 在等待事件时才会派发窗口关闭消息。单纯 sleep 会让 pages 一直保留旧值。
    while context.pages:
        context.pages[0].wait_for_event("close", timeout=0)


def login_helper(wait_close: bool = False) -> int:
    """打开持久化 Chrome/Edge 窗口，供用户手动登录抖音并完成验证。"""
    platform_utils.ensure_utf8_stdio()
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ModuleNotFoundError:
        print(f"未安装 Playwright。{platform_utils.install_hint_text()}", flush=True)
        return 1
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    launch_target = platform_utils.browser_launch_kwargs()
    print("正在打开抖音登录窗口…", flush=True)
    with sync_playwright() as playwright:
        try:
            context = playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR), headless=False, locale="zh-CN",
                timezone_id="Asia/Shanghai", no_viewport=True,
                args=["--disable-notifications"],
                **launch_target,
            )
        except Exception as exc:
            if _profile_in_use(exc):
                print(PROFILE_BUSY_MESSAGE, flush=True)
                return 1
            print(
                f"无法启动浏览器（请确认已安装 Google Chrome 或 Microsoft Edge，且没有其他登录/采集窗口占用配置目录）：{exc}",
                flush=True,
            )
            return 1
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:
            print(f"页面加载提示：{exc}", flush=True)
        if wait_close:
            print("请在弹出的 Chrome 窗口完成抖音登录，登录成功后直接关闭该 Chrome 窗口即可自动保存。", flush=True)
            try:
                _wait_for_login_pages(context)
            except (KeyboardInterrupt, Exception):
                pass
        else:
            print("")
            print("1. 请在弹出的 Chrome 窗口中扫码登录抖音。")
            print("2. 如有安全验证，请按页面提示手动完成。")
            print("3. 确认能看到正常推荐页后，回到本终端按回车保存登录状态。")
            try:
                input("完成登录后按回车关闭窗口…")
            except (EOFError, KeyboardInterrupt):
                pass
        try:
            context.close()
        except Exception:
            pass
    print("登录状态已保存到本地浏览器配置目录。", flush=True)
    return 0


def _extract_douyin_user_url_segment(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme.lower() != "https":
        return ""
    host = (parsed.hostname or "").lower()
    if host not in ("douyin.com", "www.douyin.com"):
        return ""
    match = re.fullmatch(r"/user/([^/?#\s]+)/?", parsed.path or "")
    return match.group(1) if match else ""


def is_target_profile_url(
    actual_url: str,
    *,
    expected_sec_uid: str = "",
    expected_uid: str = "",
    expected_profile_url: str = "",
) -> bool:
    """严格确认当前主页 URL 与目标用户一致，防止重定向到推荐页、登录页或其他用户主页。"""
    actual_seg = _extract_douyin_user_url_segment(actual_url)
    if not actual_seg:
        return False
    target_sec = str(expected_sec_uid or "").strip() or service.extract_sec_uid_from_url(expected_profile_url)
    target_uid = str(expected_uid or "").strip()
    if target_sec:
        return actual_seg == target_sec
    if target_uid:
        return actual_seg == target_uid
    expected_seg = _extract_douyin_user_url_segment(expected_profile_url)
    if expected_seg:
        return actual_seg == expected_seg
    return False


def detect_profile_payload_unavailable(payload: Any, user: Optional[Dict[str, Any]] = None) -> str:
    """优先从目标用户主页接口响应识别私密、注销、封禁、不存在等不可用状态。"""
    if isinstance(payload, dict):
        status_msg = str(payload.get("status_msg") or "").strip()
        for marker, reason in (
            ("注销", "该用户账号已注销"),
            ("封禁", "该用户账号已被封禁"),
            ("不存在", "该用户主页不存在或已注销"),
            ("私密", "该用户已设为私密账号，未公开抖音号"),
            ("隐私", "该用户设置了隐私限制，当前不可见"),
        ):
            if marker in status_msg:
                return reason
    if isinstance(user, dict):
        if user.get("secret") in (1, True, "1"):
            return "该用户已设为私密账号，未公开抖音号"
        if user.get("is_block") in (1, True, "1") or user.get("is_ban") in (1, True, "1") or user.get("is_blocked") in (1, True, "1"):
            return "该用户账号状态异常（已封禁或受限）"
        if user.get("user_deleted") in (1, True, "1") or user.get("is_deleted") in (1, True, "1"):
            return "该用户账号已注销"
        if str(user.get("account_status") or "") in ("3", "4"):
            return "该用户账号已封禁或已注销"
        desc_status = str(user.get("status_msg") or user.get("ban_reason") or "")
        for marker, reason in (
            ("注销", "该用户账号已注销"),
            ("封禁", "该用户账号已被封禁"),
            ("不存在", "该用户主页不存在或已注销"),
        ):
            if marker in desc_status:
                return reason
    return ""


def profile_unavailable_result_code(reason: str) -> str:
    """将不可用原因归类为细分状态码：私密 / 注销 / 封禁 / 其他不可用。"""
    text = str(reason or "")
    if "私密" in text:
        return "private"
    if "注销" in text or "不存在" in text:
        return "deleted"
    if "封禁" in text:
        return "banned"
    return "unavailable"


def extract_profile_identity_from_payload(
    payload: Any,
    *,
    expected_sec_uid: str = "",
    expected_uid: str = "",
    expected_profile_url: str = "",
    request_url: str = "",
) -> Dict[str, Any]:
    """从正常授权的目标用户主页接口（/aweme/v1/web/user/profile/other/）响应提取独立身份字段。
    严格校验登录态、不可用状态（私密/注销/封禁/不存在）以及目标 sec_uid / uid / URL；
    身份冲突或无法正向确认时禁止返回成功，严禁猜测或用内部 ID 冒充公开抖音号。
    """
    if not isinstance(payload, dict):
        return {"ok": False, "result_code": "parse_failed", "error": "主页接口返回非对象结构"}
    status_code = payload.get("status_code")
    status_msg = str(payload.get("status_msg") or "").strip()
    if status_code in (8, 2154) or "请先登录" in status_msg or "未登录" in status_msg:
        return {
            "ok": False,
            "login_expired": True,
            "result_code": "login_expired",
            "error": f"抖音登录态已失效，请重新登录后再补全（code={status_code} {status_msg}）".strip(),
        }
    if any(marker in status_msg.lower() for marker in ("验证码", "安全验证", "验证中心", "captcha", "verify")):
        return {
            "ok": False,
            "captcha": True,
            "result_code": "captcha",
            "error": f"触发平台安全验证，已立即停止（code={status_code} {status_msg}）".strip(),
        }
    req_sec = _url_query(request_url).get("sec_user_id", "").strip() if request_url else ""
    target_sec = str(expected_sec_uid or "").strip() or service.extract_sec_uid_from_url(expected_profile_url)
    target_uid = str(expected_uid or "").strip()
    if req_sec and target_sec and req_sec != target_sec:
        return {"ok": False, "mismatch": True, "result_code": "identity_conflict", "error": "主页接口请求的 sec_user_id 与目标线索不一致"}
    user = payload.get("user") or payload.get("user_info") or {}
    if not isinstance(user, dict) or not user:
        return {"ok": False, "result_code": "parse_failed", "error": "主页接口未返回用户信息"}
    sec_uid = str(user.get("sec_uid") or "").strip()
    uid = str(user.get("uid") or "").strip()
    # 必须正向确认身份，缺失关键标识也禁止视为可信目标
    if target_sec:
        if not sec_uid:
            return {"ok": False, "mismatch": True, "result_code": "identity_conflict", "error": "主页接口未返回 sec_uid，无法确认目标身份，已拒绝写入"}
        if sec_uid != target_sec:
            return {"ok": False, "mismatch": True, "result_code": "identity_conflict", "error": "主页返回的用户 sec_uid 与目标线索不一致"}
    if target_uid:
        if not uid:
            return {"ok": False, "mismatch": True, "result_code": "identity_conflict", "error": "主页接口未返回 uid，无法确认目标身份，已拒绝写入"}
        if uid != target_uid:
            return {"ok": False, "mismatch": True, "result_code": "identity_conflict", "error": "主页返回的用户 uid 与目标线索不一致"}
    if not target_sec and not target_uid:
        expected_seg = _extract_douyin_user_url_segment(expected_profile_url)
        if not expected_seg or (sec_uid != expected_seg and uid != expected_seg):
            return {"ok": False, "mismatch": True, "result_code": "identity_conflict", "error": "无法确认主页接口返回用户与目标主页 URL 一致，已拒绝写入"}
    # 身份确认后、提取抖音号之前，优先拦截私密/注销/封禁状态
    user_unavailable = detect_profile_payload_unavailable(payload, user)
    if user_unavailable:
        return {
            "ok": False,
            "unavailable": True,
            "result_code": profile_unavailable_result_code(user_unavailable),
            "douyin_uid": uid if uid.isdigit() else "",
            "sec_uid": sec_uid,
            "error": user_unavailable,
        }
    if status_code not in (None, 0):
        return {
            "ok": False, "result_code": "parse_failed",
            "error": f"主页接口返回异常（code={status_code} {status_msg}）".strip(),
        }
    unique_id = str(user.get("unique_id") or "").strip()
    short_id = str(user.get("short_id") or "").strip()
    douyin_id = service.normalize_douyin_id(
        unique_id=unique_id,
        short_id=short_id,
        sec_uid=sec_uid or target_sec,
        uid=uid or target_uid,
    )
    if not douyin_id:
        return {
            "ok": False,
            "not_public": True,
            "result_code": "not_public",
            "douyin_uid": uid if uid.isdigit() else "",
            "sec_uid": sec_uid,
            "error": "主页接口正常返回，但未公开可搜索的抖音号",
        }
    return {
        "ok": True,
        "result_code": "ok",
        "douyin_id": douyin_id,
        "douyin_uid": uid if uid.isdigit() else "",
        "sec_uid": sec_uid,
        "source": "profile_api",
        "error": "",
    }


_PROFILE_DOUYIN_ID_RE = re.compile(r"抖音号[：:\s]+([A-Za-z0-9._-]{2,40})")
_RECOMMEND_REGION_MARKERS = ("推荐关注", "你可能感兴趣", "猜你喜欢", "相关用户", "热门用户")
# 目标主页区域选择器：仅从对应主页容器确认账号状态与提取资料，禁止全页文本兜底。
# 唯一目标资料区（user-info）用于提取公开抖音号与判断状态；
# 备用区域（user-detail/user-profile/profile-status/profile-empty）仅允许在目标身份已确认时判断状态，
# 禁止当作 user-info 提取公开抖音号。
_PRIMARY_PROFILE_INFO_SELECTOR = '[data-e2e="user-info"]'
_FALLBACK_PROFILE_REGION_SELECTORS = (
    '[data-e2e="user-detail"]',
    '[data-e2e="user-profile"]',
    '[data-e2e="profile-status"]',
    '[data-e2e="profile-empty"]',
)
_PROFILE_REGION_SELECTORS = (_PRIMARY_PROFILE_INFO_SELECTOR, *_FALLBACK_PROFILE_REGION_SELECTORS)


def _captured_identity_confirmed(captured: Dict[str, Any], expected_sec_uid: str, expected_uid: str) -> bool:
    """接口响应是否已正向确认目标线索身份（用于备用区域状态判断前的身份确认）。"""
    if not isinstance(captured, dict) or not captured:
        return False
    if captured.get("mismatch") or captured.get("parse_failed"):
        return False
    if str(captured.get("result_code") or "") == "parse_failed":
        return False
    sec = str(captured.get("sec_uid") or "").strip()
    uid = str(captured.get("douyin_uid") or "").strip()
    expected_sec = str(expected_sec_uid or "").strip()
    expected_uid_value = str(expected_uid or "").strip()
    if expected_sec and sec != expected_sec:
        return False
    if expected_uid_value and uid != expected_uid_value:
        return False
    return bool((expected_sec and sec == expected_sec) or (expected_uid_value and uid == expected_uid_value))


def _profile_state_rank(parsed: Dict[str, Any]) -> int:
    """主页响应优先级（数值越大越优先且具粘性，异常状态严禁被后续成功响应覆盖）。"""
    if not parsed:
        return -1
    if parsed.get("login_expired"):
        return 5
    if parsed.get("captcha"):
        return 4
    if parsed.get("unavailable"):
        return 3
    if parsed.get("mismatch"):
        return 2
    if parsed.get("ok"):
        return 1
    return 0


def merge_profile_response_state(current: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """合并同一次主页补全收到的多条接口响应：高优先级异常状态严格粘性保留，禁止被后续 ok 覆盖。"""
    if not isinstance(incoming, dict) or not incoming:
        return dict(current) if isinstance(current, dict) else {}
    if not isinstance(current, dict) or not current:
        return dict(incoming)
    cur_rank = _profile_state_rank(current)
    inc_rank = _profile_state_rank(incoming)
    if inc_rank > cur_rank:
        return dict(incoming)
    # 同级异常优先保留先捕获的记录；ok 与低优先级 error 保持当前值
    return dict(current)


def extract_douyin_id_from_text(text: str, *, sec_uid: str = "", uid: str = "") -> str:
    """仅从严格限定的目标用户资料头部文本提取唯一的显式“抖音号：xxx”；存在多候选或歧义时拒绝。"""
    source = str(text or "")
    matches = _PROFILE_DOUYIN_ID_RE.findall(source)
    if not matches:
        return ""
    cleaned_set = []
    for raw in matches:
        val = service.normalize_douyin_id(raw=raw, sec_uid=sec_uid, uid=uid)
        if val and val not in cleaned_set:
            cleaned_set.append(val)
    if len(cleaned_set) != 1:
        return ""
    return cleaned_set[0]


def _detect_profile_unavailable_reason(text: str) -> str:
    """仅在已确认是目标主页区域文本时调用，禁止用于全页/推荐区文本判定。"""
    body = str(text or "")
    for marker, reason in (
        ("账号已注销", "该用户账号已注销"),
        ("用户已注销", "该用户账号已注销"),
        ("该用户不存在", "该用户主页不存在或已注销"),
        ("用户不存在", "该用户主页不存在或已注销"),
        ("账号已被封禁", "该用户账号已被封禁"),
        ("已被封禁", "该用户账号已被封禁"),
        ("已封禁", "该用户账号已被封禁"),
        ("该用户为私密账号", "该用户已设为私密账号，未公开抖音号"),
        ("该账号为私密账号", "该用户已设为私密账号，未公开抖音号"),
        ("私密账号", "该用户已设为私密账号，未公开抖音号"),
        ("由于对方隐私设置", "该用户设置了隐私限制，当前不可见"),
        ("对方已开启隐私保护", "该用户设置了隐私限制，当前不可见"),
        ("暂无法查看该用户", "该用户主页当前不可查看"),
        ("作品暂不可见", "该用户主页内容不可见，未提取抖音号"),
    ):
        if marker in body:
            return reason
    return ""


def evaluate_profile_lookup_state(
    *,
    actual_url: str,
    expected_sec_uid: str,
    expected_uid: str,
    expected_profile_url: str,
    login_expired: bool,
    has_captcha: bool,
    captured: Dict[str, Any],
    unavailable_text: str = "",
    user_info_text: str = "",
    user_info_count: int = 0,
    profile_region_text: str = "",
    profile_region_count: int = -1,
    profile_region_source: str = "primary",
) -> Dict[str, Any]:
    """按严格优先级判定主页补全结果。

    P1-09B 修复私密账号误判：禁止仅凭整个页面出现“私密账号”等关键词下结论。
    私密/注销/封禁等不可用结论只能来自：
      1) 已通过目标身份校验的主页接口响应（captured.unavailable）；
      2) 与目标对应的唯一主页区域（profile_region_text，如 [data-e2e="user-info"] 等）。
    页面其他区域（推荐关注、侧栏、评论、页脚）中的关键词一律忽略。
    """
    if login_expired or captured.get("login_expired"):
        return {
            "action": "fail",
            "result_code": "login_expired",
            "error": str(captured.get("error") or "抖音登录态已失效，请在系统设置重新登录后再试"),
        }
    if has_captcha or captured.get("captcha"):
        return {
            "action": "fail",
            "result_code": "captcha",
            "error": str(captured.get("error") or "触发平台安全验证，已立即停止（不绕过验证）；请手动查看主页后人工录入"),
        }
    if not is_target_profile_url(
        actual_url,
        expected_sec_uid=expected_sec_uid,
        expected_uid=expected_uid,
        expected_profile_url=expected_profile_url,
    ):
        return {
            "action": "fail",
            "result_code": "identity_conflict",
            "error": "主页跳转地址与目标用户不一致，无法确认身份，已拒绝提取",
        }
    if captured.get("unavailable"):
        return {
            "action": "fail",
            "result_code": str(captured.get("result_code") or profile_unavailable_result_code(str(captured.get("error") or ""))),
            "error": str(captured.get("error") or "该用户主页不可用"),
            "douyin_uid": str(captured.get("douyin_uid") or ""),
            "sec_uid": str(captured.get("sec_uid") or ""),
        }
    if captured.get("mismatch"):
        return {
            "action": "fail",
            "result_code": "identity_conflict",
            "error": str(captured.get("error") or "主页返回的用户身份与目标线索不一致，已拒绝写入"),
        }
    if captured.get("ok"):
        # 目标接口已返回并校验通过：以接口为准，不因推荐区等全页文本中的关键词误判私密
        return {
            "action": "resolved",
            "result_code": "ok",
            "douyin_id": str(captured.get("douyin_id") or ""),
            "douyin_uid": str(captured.get("douyin_uid") or ""),
            "sec_uid": str(captured.get("sec_uid") or ""),
            "source": "profile_api",
            "dom_only": False,
        }

    # 目标主页区域确认（仅唯一匹配的对应容器，且不得混入推荐区内容）
    if profile_region_count >= 0:
        region_count = int(profile_region_count)
        region_text = str(profile_region_text or "")
    else:
        # 兼容旧调用：仅当唯一 [data-e2e="user-info"] 存在时视为已确认的目标区域
        region_count = 1 if str(user_info_text or "") else 0
        region_text = str(user_info_text or "")
    if region_count == 1 and region_text and not any(marker in region_text for marker in _RECOMMEND_REGION_MARKERS):
        # 备用区域仅允许判断状态；私密/注销/封禁等结论前必须先确认目标身份（接口正向确认）
        region_status_allowed = True
        if str(profile_region_source or "primary") == "fallback":
            region_status_allowed = _captured_identity_confirmed(captured, expected_sec_uid, expected_uid)
        if region_status_allowed:
            region_unavail = _detect_profile_unavailable_reason(region_text)
            if region_unavail:
                return {
                    "action": "fail",
                    "result_code": profile_unavailable_result_code(region_unavail),
                    "error": region_unavail,
                    "douyin_uid": str(captured.get("douyin_uid") or ""),
                    "sec_uid": str(captured.get("sec_uid") or ""),
                }

    # 严禁从 main / body / 推荐区兜底；仅允许唯一的 [data-e2e="user-info"] 提取公开抖音号
    if user_info_count != 1:
        return {
            "action": "fail",
            "result_code": "parse_failed",
            "error": str(captured.get("error") or "未唯一定位到目标用户资料头部，已拒绝从全页文本兜底提取"),
        }
    if any(marker in str(user_info_text or "") for marker in _RECOMMEND_REGION_MARKERS):
        return {
            "action": "fail",
            "result_code": "parse_failed",
            "error": "资料区混入推荐内容，无法排除误识别风险，已拒绝提取",
        }
    if expected_uid and not captured.get("douyin_uid"):
        return {
            "action": "fail",
            "result_code": "identity_conflict",
            "error": "主页接口未确认目标内部 uid，为防止误识别，已拒绝仅凭页面文本写入",
        }
    dom_did = extract_douyin_id_from_text(
        user_info_text,
        sec_uid=expected_sec_uid or str(captured.get("sec_uid") or ""),
        uid=expected_uid or str(captured.get("douyin_uid") or ""),
    )
    if dom_did:
        return {
            "action": "resolved",
            "result_code": "ok",
            "douyin_id": dom_did,
            "douyin_uid": str(captured.get("douyin_uid") or ""),
            "sec_uid": str(captured.get("sec_uid") or expected_sec_uid),
            "source": "profile_page",
            "dom_only": True,
        }
    return {
        "action": "fail",
        "result_code": str(captured.get("result_code") or "not_public") if str(captured.get("result_code") or "") in service.DOUYIN_LOOKUP_RESULT_LABELS else "not_public",
        "douyin_uid": str(captured.get("douyin_uid") or ""),
        "sec_uid": str(captured.get("sec_uid") or ""),
        "error": str(captured.get("error") or "主页正常加载，但未公开可搜索的抖音号"),
    }


def _page_has_captcha(page) -> bool:
    try:
        title = (page.title() or "").strip()
        if any(marker in title for marker in ("验证码", "安全验证", "验证中心", "访问验证", "中间页")):
            return True
    except Exception:
        pass
    for selector in CAPTCHA_SELECTORS:
        try:
            loc = page.locator(selector).first
            if loc.count() > 0 and loc.is_visible(timeout=400):
                return True
        except Exception:
            continue
    try:
        body = page.locator("body").inner_text(timeout=1200)
        if ("请完成下列验证" in body or "请完成安全验证" in body or "拖动滑块" in body) and len(body) < 2000:
            return True
    except Exception:
        pass
    return False


def _page_needs_login(page) -> bool:
    try:
        url = str(page.url or "")
        if "/login" in url or "passport.douyin.com" in url:
            return True
    except Exception:
        pass
    try:
        body = page.locator("body").inner_text(timeout=1200)
        markers = ("扫码登录", "验证码登录", "登录后免费畅享", "请先登录", "登录抖音")
        if len(body) < 1600 and any(m in body for m in markers):
            return True
    except Exception:
        pass
    return False


def _extract_primary_profile_info(page) -> tuple[int, str]:
    """提取唯一目标资料区 [data-e2e="user-info"]，返回 (count, text)。"""
    try:
        loc = page.locator(_PRIMARY_PROFILE_INFO_SELECTOR)
        primary_count = loc.count()
        if primary_count == 1:
            return 1, (loc.first.inner_text(timeout=1200) or "")[:1500]
        return primary_count, ""
    except Exception:
        return 0, ""


def _extract_fallback_status_region(page) -> tuple[int, str]:
    """提取备用状态区域文本（仅用于状态判断，禁止用于提取公开抖音号）。"""
    texts = []
    for selector in _FALLBACK_PROFILE_REGION_SELECTORS:
        try:
            loc = page.locator(selector)
            count = loc.count()
            for idx in range(count):
                try:
                    txt = loc.nth(idx).inner_text(timeout=600) or ""
                except Exception:
                    txt = ""
                if txt.strip():
                    texts.append(txt[:1500])
        except Exception:
            continue
    unique_texts = list(dict.fromkeys(texts))
    if len(unique_texts) == 1:
        return 1, unique_texts[0]
    if len(unique_texts) > 1:
        return len(unique_texts), ""
    return 0, ""


def _extract_target_profile_region(page) -> tuple[int, str]:
    """定位唯一的目标主页区域（优先目标资料区，其次备用状态区；不读取全页正文）。"""
    primary_count, primary_text = _extract_primary_profile_info(page)
    if primary_count != 0:
        return primary_count, primary_text
    return _extract_fallback_status_region(page)


def _open_persistent_profile_context(playwright):
    """打开本地持久化 Chrome 会话（供单条补全与批量补全复用）。"""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    launch_target = platform_utils.browser_launch_kwargs()
    context = playwright.chromium.launch_persistent_context(
        str(PROFILE_DIR),
        headless=False,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        no_viewport=True,
        accept_downloads=False,
        args=["--disable-notifications", "--disable-popup-blocking"],
        **launch_target,
    )
    context.set_default_timeout(12000)
    return context


def _detect_profile_dm_hint(page, decision: Dict[str, Any]) -> Tuple[str, str]:
    """在已打开并校验通过的抖音主页上顺路检测私信入口状态（零额外请求、不触发发消息）。"""
    result_code = str(decision.get("result_code") or "")
    if result_code == "private":
        return "restricted", "私密账号，需互关后私信"
    if result_code in ("deleted", "banned", "unavailable"):
        return "restricted", "账号不可用/已注销/已封禁"
    if decision.get("action") != "resolved" and result_code != "not_public":
        return "", ""
    try:
        probe = page.evaluate(
            r"""() => {
                const root = document.querySelector('[data-e2e="user-info"]') || document.querySelector('main') || document.body;
                if (!root) return {hasDm: false, hasFollow: false};
                const btns = Array.from(root.querySelectorAll('button, a[role="button"]'));
                let hasDm = false;
                let hasFollow = false;
                for (const b of btns) {
                    const st = getComputedStyle(b);
                    if (st.display === 'none' || st.visibility === 'hidden') continue;
                    const r = b.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const t = (b.innerText || b.textContent || '').replace(/\s+/g, '');
                    if (t === '私信' || t === '发私信') {
                        if (!b.disabled && b.getAttribute('aria-disabled') !== 'true') {
                            hasDm = true;
                        }
                    } else if (t === '关注' || t === '已关注' || t === '回关' || t === '互相关注') {
                        hasFollow = true;
                    }
                }
                return {hasDm, hasFollow};
            }"""
        )
        if isinstance(probe, dict):
            if probe.get("hasDm"):
                return "open", "主页显示私信入口"
            if probe.get("hasFollow"):
                return "restricted", "主页无私信入口"
    except Exception:
        pass
    return "", ""


def resolve_profile_with_context(
    context,
    target: Dict[str, Any],
    *,
    stop_check=None,
) -> Dict[str, Any]:
    """在已打开的浏览器上下文中访问单个目标主页，返回判定结果（复用会话，不重复启动 Chrome）。"""
    lead_id = int(target.get("lead_id") or 0)
    expected_sec_uid = str(target.get("sec_uid") or "")
    expected_uid = str(target.get("douyin_uid") or "")
    profile_url = str(target.get("profile_url") or "")
    if not service.is_valid_douyin_profile_url(profile_url):
        return {
            "decision": {
                "action": "fail", "result_code": "parse_failed",
                "error": "主页链接格式非法，已拒绝访问",
            },
            "actual_url": "",
            "aborted": "",
        }
    page = None
    captured: Dict[str, Any] = {}
    seen_login_expired = False
    seen_captcha = False
    seen_url_mismatch = False
    aborted = ""
    try:
        page = context.new_page()
        page.set_default_timeout(12000)

        def on_response(response) -> None:
            nonlocal captured
            url = str(response.url or "")
            if "/aweme/v1/web/user/profile/other/" not in url:
                return
            try:
                payload = response.json()
            except Exception:
                return
            parsed = extract_profile_identity_from_payload(
                payload,
                expected_sec_uid=expected_sec_uid,
                expected_uid=expected_uid,
                expected_profile_url=profile_url,
                request_url=url,
            )
            captured = merge_profile_response_state(captured, parsed)

        page.on("response", on_response)
        try:
            page.goto(profile_url, wait_until="domcontentloaded", timeout=35000)
        except Exception as exc:
            return {
                "decision": {
                    "action": "fail", "result_code": "parse_failed",
                    "error": f"主页加载失败：{str(exc)[:160]}",
                },
                "actual_url": str(page.url or ""),
                "aborted": "",
            }

        deadline = time.time() + 10.0
        ok_grace_deadline: Optional[float] = None
        tick = 0
        while time.time() < deadline:
            if stop_check is not None:
                try:
                    control = str(stop_check() or "")
                except Exception:
                    control = ""
                if control in ("pause", "stop"):
                    aborted = control
                    break
            if _page_needs_login(page):
                seen_login_expired = True
                break
            if _page_has_captcha(page):
                seen_captcha = True
                break
            if not is_target_profile_url(
                str(page.url or ""),
                expected_sec_uid=expected_sec_uid,
                expected_uid=expected_uid,
                expected_profile_url=profile_url,
            ):
                seen_url_mismatch = True
                break
            if _profile_state_rank(captured) >= 2:
                break
            if captured.get("ok"):
                # 短暂等待同批尾随响应到达，确保异常状态有机会拦截覆盖 ok
                if ok_grace_deadline is None:
                    ok_grace_deadline = min(deadline, time.time() + 0.8)
                elif time.time() >= ok_grace_deadline:
                    break
            if not captured and tick % 3 == 0:
                # 仅检查目标主页区域（禁止读取整页推荐区/侧栏文本判定私密）
                try:
                    p_count, p_text = _extract_primary_profile_info(page)
                    if p_count == 1 and p_text:
                        if _detect_profile_unavailable_reason(p_text):
                            break
                    elif p_count == 0:
                        f_count, f_text = _extract_fallback_status_region(page)
                        if (f_count == 1 and f_text
                                and _captured_identity_confirmed(captured, expected_sec_uid, expected_uid)
                                and _detect_profile_unavailable_reason(f_text)):
                            break
                except Exception:
                    pass
            tick += 1
            try:
                page.wait_for_timeout(300)
            except Exception:
                break

        if aborted:
            return {
                "decision": {"action": "fail", "result_code": "interrupted", "error": "补全已暂停" if aborted == "pause" else "补全已停止"},
                "actual_url": str(page.url or "") if page else "",
                "aborted": aborted,
            }
        actual_url = str(page.url or "")
        if seen_url_mismatch:
            actual_url = ""
        # 公开抖音号仅允许从唯一目标资料区 [data-e2e="user-info"] 提取；
        # 备用区域只作为状态判断来源，绝不当成 user-info 提取。
        user_info_count, user_info_text = _extract_primary_profile_info(page)
        if user_info_count == 1 and user_info_text:
            region_count, region_text, region_source = 1, user_info_text, "primary"
        elif user_info_count == 0:
            fb_count, fb_text = _extract_fallback_status_region(page)
            if fb_count == 1 and fb_text:
                region_count, region_text, region_source = 1, fb_text, "fallback"
            else:
                region_count, region_text, region_source = fb_count, "", "fallback"
        else:
            region_count, region_text, region_source = user_info_count, "", "primary"
        decision = evaluate_profile_lookup_state(
            actual_url=actual_url,
            expected_sec_uid=expected_sec_uid,
            expected_uid=expected_uid,
            expected_profile_url=profile_url,
            login_expired=seen_login_expired or _page_needs_login(page),
            has_captcha=seen_captcha or _page_has_captcha(page),
            captured=captured,
            unavailable_text="",
            user_info_text=user_info_text,
            user_info_count=user_info_count,
            profile_region_text=region_text,
            profile_region_count=region_count,
            profile_region_source=region_source,
        )
        dm_status, dm_status_note = _detect_profile_dm_hint(page, decision)
        if dm_status:
            decision = {**decision, "dm_status": dm_status, "dm_status_note": dm_status_note}
        return {"decision": decision, "actual_url": actual_url, "aborted": ""}
    finally:
        try:
            if page is not None:
                page.close()
        except Exception:
            pass


def _apply_profile_decision(
    lead_id: int,
    decision: Dict[str, Any],
    *,
    expected_version: Optional[int],
    actual_url: str = "",
):
    if decision.get("action") == "resolved":
        with db.session() as conn:
            res = service.apply_identity_lookup_result(
                conn, lead_id,
                douyin_id=decision["douyin_id"],
                douyin_uid=decision.get("douyin_uid", ""),
                sec_uid=decision.get("sec_uid", ""),
                source=decision["source"],
                expected_version=expected_version,
                actual_profile_url=actual_url,
                dom_only=bool(decision.get("dom_only")),
                result_code="ok",
                dm_status=str(decision.get("dm_status") or ""),
                dm_status_note=str(decision.get("dm_status_note") or ""),
            )
        return res
    with db.session() as conn:
        return service.apply_identity_lookup_result(
            conn, lead_id,
            error=decision.get("error") or "未获取到公开抖音号",
            expected_version=expected_version,
            result_code=str(decision.get("result_code") or "failed"),
            dm_status=str(decision.get("dm_status") or ""),
            dm_status_note=str(decision.get("dm_status_note") or ""),
        )


def lookup_lead_identity(lead_id: int, expected_version: Optional[int] = None) -> int:
    """按需查询单条历史真实线索的公开抖音号。
    仅使用已授权浏览器会话访问该单条主页一次，不批量访问、不绕过验证码或平台限制。
    """
    platform_utils.ensure_utf8_stdio()
    db.init_db()
    with db.session() as conn:
        try:
            target = service.prepare_identity_lookup(conn, lead_id)
        except service.ServiceError as exc:
            log(f"线索 #{lead_id} 补全校验未通过：{exc}")
            return 1
    expected_sec_uid = target["sec_uid"]
    expected_uid = target["douyin_uid"]
    profile_url = target["profile_url"]
    if not service.is_valid_douyin_profile_url(profile_url):
        with db.session() as conn:
            service.apply_identity_lookup_result(
                conn, lead_id, error="主页链接格式非法，已拒绝访问",
                expected_version=expected_version, result_code="parse_failed",
            )
        return 1

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ModuleNotFoundError:
        msg = f"未安装 Playwright。{platform_utils.install_hint_text()}"
        with db.session() as conn:
            service.apply_identity_lookup_result(
                conn, lead_id, error=msg, expected_version=expected_version,
                result_code="failed",
            )
        log(msg)
        return 1

    playwright = None
    context = None
    log(f"开始按需查询线索 #{lead_id} 公开抖音号：{profile_url}")
    try:
        playwright = sync_playwright().start()
        try:
            context = _open_persistent_profile_context(playwright)
        except Exception as exc:
            msg = PROFILE_BUSY_MESSAGE if _profile_in_use(exc) else f"无法启动浏览器：{str(exc)[:180]}"
            with db.session() as conn:
                service.apply_identity_lookup_result(
                    conn, lead_id, error=msg, expected_version=expected_version,
                    result_code="failed",
                )
            log(msg)
            return 1
        resolved = resolve_profile_with_context(
            context,
            {
                "lead_id": lead_id, "sec_uid": expected_sec_uid,
                "douyin_uid": expected_uid, "profile_url": profile_url,
            },
        )
        decision = resolved["decision"]
        res = _apply_profile_decision(
            lead_id, decision, expected_version=expected_version,
            actual_url=str(resolved.get("actual_url") or ""),
        )
        if res.get("ok"):
            log(f"线索 #{lead_id} 补全成功（来源：{decision['source']}）：{res.get('douyin_id')}")
            return 0
        log(f"线索 #{lead_id} 补全未获取到抖音号（{res.get('result') or decision.get('result_code')}）：{res.get('error') or decision.get('error')}")
        return 1
    except Exception as exc:
        msg = f"单条补全异常：{type(exc).__name__}: {str(exc)[:160]}"
        with db.session() as conn:
            service.apply_identity_lookup_result(
                conn, lead_id, error=msg, expected_version=expected_version,
                result_code="failed",
            )
        log(msg)
        return 1
    finally:
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
        try:
            if playwright is not None:
                playwright.stop()
        except Exception:
            pass


def _batch_control_path(job_id: int):
    return LOG_DIR / f"identity-batch-{int(job_id)}.control"


def _read_batch_control(job_id: int) -> str:
    """读取批量补全控制信号：pause / stop；同时兼容数据库状态变化。"""
    try:
        path = _batch_control_path(job_id)
        if path.exists():
            signal_text = path.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if signal_text in ("pause", "stop"):
                return signal_text
    except Exception:
        pass
    try:
        with db.session() as conn:
            row = conn.execute("SELECT status FROM identity_batch_jobs WHERE id = ?", (int(job_id),)).fetchone()
            if row:
                status = str(row["status"] or "")
                if status in ("pausing", "paused"):
                    return "pause"
                if status in ("stopping", "stopped"):
                    return "stop"
    except Exception:
        pass
    return ""


class _BatchSuperseded(Exception):
    """原执行轮次已经失效，旧进程只负责释放自身资源。"""


def run_identity_batch(
    job_id: int,
    *,
    context_factory=None,
    lead_delay: float = 1.0,
) -> int:
    """执行批量公开抖音号补全：复用单个浏览器会话，支持暂停/停止/断点续跑/失败记录。
    登录失效或触发验证码时立即暂停，严禁绕过平台限制。
    """
    platform_utils.ensure_utf8_stdio()
    db.init_db()
    job_id = int(job_id)
    pid = os.getpid()
    with db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status, pid, run_version FROM identity_batch_jobs WHERE id = ?", (job_id,),
        ).fetchone()
        if row is None:
            log(f"批量补全任务 #{job_id} 不存在")
            return 1
        if row["status"] not in ("queued", "running") or row["pid"] not in (None, pid):
            log(f"批量补全任务 #{job_id} 已停止或由其他进程接管")
            return 0
        run_version = int(row["run_version"])
        conn.execute(
            "UPDATE identity_batch_jobs SET status = 'running', pid = COALESCE(?, pid), "
            "started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END, updated_at = ? WHERE id = ?",
            (os.getpid(), db.now_iso(), db.now_iso(), job_id),
        )

    @contextmanager
    def worker_session():
        # 每次领取、回写或收尾都先取得写锁再核验归属，网络等待期间不持锁。
        with db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            owned = conn.execute(
                "SELECT 1 FROM identity_batch_jobs WHERE id = ? AND pid = ? AND run_version = ? "
                "AND status IN ('running','pausing','stopping')", (job_id, pid, run_version),
            ).fetchone()
            if not owned:
                raise _BatchSuperseded
            yield conn

    log(f"批量补全任务 #{job_id} 开始执行（复用单一浏览器会话）")
    playwright = None
    context = None
    context_owned = False
    try:
        while True:
            control = _read_batch_control(job_id)
            if control in ("pause", "stop"):
                with worker_session() as conn:
                    if control == "pause":
                        service.finalize_identity_batch_pause(conn, job_id, reason="user")
                    else:
                        service.finalize_identity_batch_stop(conn, job_id)
                log(f"批量补全任务 #{job_id} 已{'暂停' if control == 'pause' else '停止'}（释放浏览器）")
                return 0
            with worker_session() as conn:
                claimed = service.claim_next_identity_batch_item(conn, job_id, pid=os.getpid())
            if claimed:
                run_version = claimed["run_version"]
            if not claimed:
                with worker_session() as conn:
                    final_job = service.finalize_identity_batch_completed(conn, job_id)
                log(f"批量补全任务 #{job_id} 结束：{final_job['message']}")
                return 0
            if context is None:
                try:
                    if context_factory is not None:
                        context = context_factory()
                        context_owned = True
                    else:
                        try:
                            from playwright.sync_api import sync_playwright  # type: ignore
                        except ModuleNotFoundError:
                            raise RuntimeError(f"未安装 Playwright。{platform_utils.install_hint_text()}")
                        playwright = sync_playwright().start()
                        context = _open_persistent_profile_context(playwright)
                        context_owned = True
                except Exception as exc:
                    msg = PROFILE_BUSY_MESSAGE if _profile_in_use(exc) else f"无法启动浏览器：{str(exc)[:180]}"
                    with worker_session() as conn:
                        service.finalize_identity_batch_pause(conn, job_id, reason="browser_error", message=msg)
                    log(msg)
                    return 1
            step = claimed
            resolved = resolve_profile_with_context(
                context, step["target"], stop_check=lambda: _read_batch_control(job_id),
            )
            if resolved.get("aborted"):
                control = resolved.get("aborted")
                with worker_session() as conn:
                    if control == "pause":
                        service.finalize_identity_batch_pause(conn, job_id, reason="user")
                    else:
                        service.finalize_identity_batch_stop(conn, job_id)
                return 0
            decision = resolved["decision"]
            with worker_session() as conn:
                res = service.complete_identity_batch_item(
                    conn, job_id, step["item_id"], step["lead_id"],
                    expected_version=step["expected_version"],
                    run_version=step.get("run_version"),
                    douyin_id=str(decision.get("douyin_id") or ""),
                    douyin_uid=str(decision.get("douyin_uid") or ""),
                    sec_uid=str(decision.get("sec_uid") or ""),
                    source=str(decision.get("source") or "profile_api"),
                    error=str(decision.get("error") or ""),
                    actual_profile_url=str(resolved.get("actual_url") or ""),
                    dom_only=bool(decision.get("dom_only")),
                    result_code=str(decision.get("result_code") or "failed"),
                    dm_status=str(decision.get("dm_status") or ""),
                    dm_status_note=str(decision.get("dm_status_note") or ""),
                )
            if res.get("item_status") == "stale":
                return 0
            result_code = str(res.get("result") or decision.get("result_code") or "")
            log(
                f"线索 #{step['lead_id']} 结果：{service.DOUYIN_LOOKUP_RESULT_LABELS.get(result_code, result_code)}"
                + (f"（{res.get('douyin_id')}）" if res.get("ok") else f"（{res.get('error') or decision.get('error') or ''}）")
            )
            if result_code in ("login_expired", "captcha") or decision.get("result_code") in ("login_expired", "captcha"):
                reason_code = result_code if result_code in ("login_expired", "captcha") else str(decision.get("result_code"))
                reason_text = "抖音登录态已失效" if reason_code == "login_expired" else "触发平台验证码/安全验证"
                with worker_session() as conn:
                    service.finalize_identity_batch_pause(
                        conn, job_id, reason=reason_code,
                        message=f"{reason_text}，已立即暂停，未绕过平台限制；处理后点击继续从断点恢复",
                    )
                log(f"批量补全任务 #{job_id} 因 {reason_code} 立即暂停")
                return 0
            if lead_delay > 0:
                wait_until = time.time() + float(lead_delay)
                while time.time() < wait_until:
                    if _read_batch_control(job_id) in ("pause", "stop"):
                        break
                    time.sleep(min(0.1, max(0.0, wait_until - time.time())))
    except _BatchSuperseded:
        return 0
    except Exception as exc:
        detail = f"批量补全异常：{type(exc).__name__}: {str(exc)[:180]}"
        log(detail)
        try:
            with worker_session() as conn:
                service.finalize_identity_batch_pause(conn, job_id, reason="interrupted", message=detail)
        except _BatchSuperseded:
            return 0
        return 1
    finally:
        try:
            if context is not None and context_owned:
                context.close()
        except Exception:
            pass
        try:
            if playwright is not None:
                playwright.stop()
        except Exception:
            pass


def main() -> int:
    platform_utils.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="抖音公开搜索/评论采集器（单招线索雷达）")
    parser.add_argument("--task-id", type=int, help="执行后台任务 ID")
    parser.add_argument("--lookup-lead-id", type=int, help="按需查询单条线索的公开抖音号")
    parser.add_argument("--identity-batch", action="store_true", help="执行批量公开抖音号补全任务")
    parser.add_argument("--job-id", type=int, help="批量补全任务 ID")
    parser.add_argument("--expected-version", type=int, default=None, help="并发保护：期望的 douyin_id_version")
    parser.add_argument("--login", action="store_true", help="打开浏览器完成抖音登录")
    parser.add_argument("--wait-close", action="store_true", help="等待登录窗口被手动关闭后再退出（供控制台调用）")
    parser.add_argument("--debug-selectors", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.login:
        return login_helper(wait_close=args.wait_close)
    if args.lookup_lead_id:
        return lookup_lead_identity(args.lookup_lead_id, expected_version=args.expected_version)
    if args.identity_batch:
        if not args.job_id:
            parser.error("--identity-batch 需要同时提供 --job-id")
        return run_identity_batch(args.job_id)
    if args.task_id:
        return run_task(args.task_id)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
