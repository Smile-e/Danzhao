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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from urllib.parse import parse_qs, quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import db, service, stopflag  # noqa: E402
from app.config import LOG_DIR, PROFILE_DIR  # noqa: E402
from app.scoring import CITY_TO_PROVINCE, PROVINCES  # noqa: E402


SEARCH_URL = "https://www.douyin.com/search/{keyword}?type=video"
VIDEO_URL = "https://www.douyin.com/video/{video_id}"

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

# 抖音验证码会检测 navigator.webdriver 以及“浏览器外框 - 页面视口”的异常差值；
# 命中后验证码仍会显示，但会静默忽略所有点击/拖动。这里只把当前自动化浏览器
# 还原成普通可见 Chrome 的正常特征，不修改验证码逻辑，验证仍由真人完成。
STEALTH_INIT_SCRIPT = """
(() => {
  try {
    Object.defineProperty(window, 'outerWidth', {
      get: () => window.innerWidth + 2, configurable: true
    });
  } catch (e) {}
  try {
    Object.defineProperty(window, 'outerHeight', {
      get: () => window.innerHeight + 84, configurable: true
    });
  } catch (e) {}
  try {
    Object.defineProperty(navigator, 'webdriver', {
      get: () => undefined, configurable: true
    });
  } catch (e) {}
})();
"""


class StopRequested(Exception):
    pass


class CaptchaTimeout(Exception):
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
        self.target_province = str(settings.get("province") or "湖南")
        self.only_target_province = bool(settings.get("only_target_province", True))
        self._target_cities = [city for city, prov in CITY_TO_PROVINCE.items() if prov == self.target_province]
        self._other_provinces = [prov for prov in PROVINCES if prov != self.target_province]
        self.delay_min = float(settings.get("delay_min", 1.8))
        self.delay_max = max(self.delay_min, float(settings.get("delay_max", 4.2)))
        self.captcha_wait_seconds = int(self.config.get("captcha_wait_seconds", 360))
        self.run_started = time.time()
        self._current_keyword = ""
        self.visited_videos: Set[str] = set()
        self.video_meta: Dict[str, Dict[str, Any]] = {}
        self.search_videos: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self.comments: Dict[str, "OrderedDict[str, Dict[str, Any]]"] = {}
        self.total_stats = {
            "progress": 0, "scanned_videos": 0, "comments_seen": 0,
            "new_leads": 0, "updated_leads": 0, "new_evidence": 0,
            "skipped": 0, "filtered_region": 0, "skipped_videos_region": 0,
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

    def filter_candidate_videos(self, video_ids: List[str], check_recent_db: bool = True) -> List[str]:
        """对搜索出的候选视频执行任务内去重、历史冷却去重与外省标题预过滤。"""
        selected: List[str] = []
        for video_id in video_ids:
            if len(selected) >= self.max_videos:
                break
            if video_id in self.visited_videos:
                self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                log(f"跳过任务内重复视频：{video_id}")
                continue
            title = str((self.video_meta.get(video_id) or {}).get("title") or "")
            other_prov = self._is_other_province_video(title)
            if other_prov:
                self.visited_videos.add(video_id)
                self.total_stats["skipped_videos_region"] = int(self.total_stats.get("skipped_videos_region", 0)) + 1
                log(f"跳过外省视频（标题含「{other_prov}」）：{video_id}")
                continue
            if check_recent_db and self._was_recently_crawled(video_id):
                self.visited_videos.add(video_id)
                self.total_stats["skipped_videos_dup"] = int(self.total_stats.get("skipped_videos_dup", 0)) + 1
                log(f"跳过近 {self.skip_recent_hours} 小时内已采集视频：{video_id}")
                continue
            self.visited_videos.add(video_id)
            selected.append(video_id)
        return selected

    # ---------- 浏览器与网络响应 ----------
    def _launch(self):
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ModuleNotFoundError as exc:
            raise PlaywrightUnavailable(
                "未安装 Playwright。请在项目目录执行 ./start.sh install-collector"
            ) from exc
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        playwright = sync_playwright().start()
        try:
            context = playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR),
                channel="chrome",
                headless=False,
                ignore_default_args=["--enable-automation"],
                locale="zh-CN",
                timezone_id="Asia/Shanghai",
                viewport={"width": 1440, "height": 940},
                accept_downloads=False,
                args=[
                    "--disable-notifications",
                    "--disable-popup-blocking",
                ],
            )
        except Exception:
            playwright.stop()
            raise
        context.set_default_timeout(12000)
        context.add_init_script(STEALTH_INIT_SCRIPT)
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
        entries = payload.get("data") or payload.get("aweme_list") or []
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            aweme = entry.get("aweme_info") or entry.get("aweme") or entry
            if not isinstance(aweme, dict):
                continue
            aweme_id = str(aweme.get("aweme_id") or "")
            if not aweme_id:
                continue
            author = aweme.get("author") or {}
            meta = {
                "video_id": aweme_id,
                "title": _first_text(aweme.get("desc") or aweme.get("preview_title")),
                "author_name": str(author.get("nickname") or ""),
                "author_id": str(author.get("sec_uid") or author.get("uid") or ""),
                "like_count": int((aweme.get("statistics") or {}).get("digg_count") or 0),
                "source_url": f"https://www.douyin.com/video/{aweme_id}",
            }
            self.video_meta[aweme_id] = {**self.video_meta.get(aweme_id, {}), **meta}
            if aweme_id not in self.search_videos:
                self.search_videos[aweme_id] = meta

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
        meta = {
            "video_id": aweme_id,
            "title": _first_text(detail.get("desc") or detail.get("preview_title")),
            "author_name": str(author.get("nickname") or ""),
            "author_id": str(author.get("sec_uid") or author.get("uid") or ""),
            "source_url": f"https://www.douyin.com/video/{aweme_id}",
        }
        self.video_meta[aweme_id] = {**self.video_meta.get(aweme_id, {}), **meta}

    def _consume_comment_payload(self, payload: Any, video_id: str, is_reply: bool) -> None:
        if not isinstance(payload, dict):
            return
        items = payload.get("comments") or payload.get("data") or []
        if not isinstance(items, list):
            return
        bucket = self.comments.setdefault(video_id, OrderedDict())
        for comment in items:
            if not isinstance(comment, dict):
                continue
            text = str(comment.get("text") or comment.get("content") or "").strip()
            if not text:
                continue
            cid = str(comment.get("cid") or comment.get("comment_id") or "")
            if not cid:
                cid = f"text:{abs(hash((video_id, text, (comment.get('user') or {}).get('uid'))))}"
            if cid in bucket:
                continue
            user = comment.get("user") or {}
            sec_uid = str(user.get("sec_uid") or "")
            uid = str(user.get("uid") or "")
            nickname = str(user.get("nickname") or "").strip() or "抖音用户"
            author_region = str(
                comment.get("ip_label") or user.get("ip_location") or user.get("ip_label") or ""
            ).strip()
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
        self._update(message=f"等待人工完成安全验证（{where}）")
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
                'a[href*="/video/"]',
                "els => els.map(a => ({href: a.href || '', text: (a.innerText || '').trim()}))",
            )
        except Exception:
            anchors = []
        for anchor in anchors:
            href = str(anchor.get("href") or "")
            match = re.search(r"/video/(\d+)", href)
            if not match:
                continue
            video_id = match.group(1)
            if video_id not in self.video_meta:
                self.video_meta[video_id] = {
                    "video_id": video_id,
                    "title": str(anchor.get("text") or "")[:300],
                    "source_url": f"https://www.douyin.com/video/{video_id}",
                }
            if video_id not in self.search_videos:
                self.search_videos[video_id] = self.video_meta[video_id]

    def _candidate_usable_count(self) -> int:
        usable = 0
        for video_id, meta in self.search_videos.items():
            if video_id in self.visited_videos:
                continue
            if self._is_other_province_video(str(meta.get("title") or "")):
                continue
            usable += 1
        return usable

    def search_keyword(self, page, keyword: str) -> List[str]:
        self._current_keyword = keyword
        self.search_videos = OrderedDict()
        log(f"搜索关键词：{keyword}")
        self._update(current_keyword=keyword, message=f"正在搜索：{keyword}")
        url = build_search_url(keyword, self.sort_type, self.publish_time)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            log(f"搜索页加载异常（尝试继续）：{exc}")
        self._wait_network(page, random.uniform(3.2, 5.0))
        self._guard_captcha(page, "搜索页")
        self._extract_search_dom(page)
        idle_rounds = 0
        last_count = len(self.search_videos)
        max_rounds = max(5, min(16, self.max_videos + 4))
        for round_index in range(max_rounds):
            _check_stop()
            if self._candidate_usable_count() >= self.max_videos:
                break
            try:
                page.mouse.move(720, 620)
                page.mouse.wheel(0, random.randint(1200, 1900))
            except Exception:
                pass
            self._wait_network(page, random.uniform(1.3, 2.1))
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
        video_ids = self.filter_candidate_videos(all_candidates)
        if not all_candidates:
            try:
                page_title = page.title()
                current_url = page.url
                body_text = page.locator("body").inner_text(timeout=1500)
                if "没有找到" in body_text or "暂无结果" in body_text:
                    log(f"关键词「{keyword}」没有搜索结果。")
                else:
                    log(
                        f"关键词「{keyword}」未解析到视频（页面标题：{page_title!r}，"
                        f"URL：{current_url[:120]}），可能页面结构变化、需要登录或仍在加载。"
                    )
            except Exception:
                log(f"关键词「{keyword}」未解析到视频。")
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
                        profile_url = anchor.get_attribute("href", timeout=700) or ""
                        if profile_url.startswith("/"):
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

    def _expand_replies(self, page, video_id: str) -> int:
        if not self.include_replies or self.max_reply_expands <= 0:
            return 0
        if len(self.comments.get(video_id, {})) >= self.max_comments:
            return 0
        expanded = 0
        try:
            locator = page.locator("button, span, div").filter(
                has_text=re.compile(r"^(?:展开\s*\d*\s*条?更多?回复|查看\s*\d+\s*条回复)$")
            )
            total = min(locator.count(), self.max_reply_expands * 3)
        except Exception:
            return 0
        for idx in range(total):
            _check_stop()
            if expanded >= self.max_reply_expands:
                break
            if len(self.comments.get(video_id, {})) >= self.max_comments:
                break
            try:
                btn = locator.nth(idx)
                if not btn.is_visible(timeout=400):
                    continue
                btn.scroll_into_view_if_needed(timeout=800)
                btn.click(timeout=1200)
                expanded += 1
                self._wait_network(page, random.uniform(0.8, 1.5))
            except Exception:
                continue
        if expanded:
            self.total_stats["replies_expanded"] = int(self.total_stats.get("replies_expanded", 0)) + expanded
            log(f"视频 {video_id} 展开二级回复 {expanded} 处")
        return expanded

    def collect_video(self, context, video_id: str, page=None) -> List[Dict[str, Any]]:
        owns_page = page is None
        if owns_page:
            page = context.new_page()
            self._attach_network(page)
        dom_records: List[Dict[str, Any]] = []
        try:
            log(f"打开视频 {video_id}")
            try:
                page.goto(
                    VIDEO_URL.format(video_id=video_id),
                    wait_until="domcontentloaded", timeout=45000,
                )
            except Exception as exc:
                log(f"视频页加载异常（尝试继续）：{exc}")
            self._wait_network(page, random.uniform(3.0, 4.6))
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
            # 如果详情页才读到完整标题且明确属于外省视频，可提前跳过深滚
            other_prov = self._is_other_province_video(str((self.video_meta.get(video_id) or {}).get("title") or ""))
            if other_prov:
                self.total_stats["skipped_videos_region"] = int(self.total_stats.get("skipped_videos_region", 0)) + 1
                log(f"详情页标题含外省「{other_prov}」，跳过深滚：{video_id}")
                self.comments.pop(video_id, None)
                return []

            # 动态计算滚动轮次，优先定位实际评论滚动容器
            max_scroll_rounds = max(10, min(40, self.max_comments // 12 + 4))
            scroll_x, scroll_y = self._comment_scroll_point(page)
            idle_rounds = 0
            last_count = 0
            for round_index in range(max_scroll_rounds):
                _check_stop()
                current_count = len(self.comments.get(video_id, {}))
                if current_count >= self.max_comments:
                    break
                try:
                    page.mouse.move(scroll_x, scroll_y)
                    page.mouse.wheel(0, random.randint(900, 1500))
                except Exception:
                    try:
                        page.evaluate("window.scrollBy(0, 1200)")
                    except Exception:
                        pass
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
                self._expand_replies(page, video_id)
            else:
                dom_records = self._extract_comments_dom(page, video_id)
        except CaptchaTimeout:
            raise
        except StopRequested:
            raise
        except Exception as exc:
            log(f"视频 {video_id} 解析异常：{exc}")
            self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
        finally:
            if owns_page:
                try:
                    page.close()
                except Exception:
                    pass

        network_records = list((self.comments.pop(video_id, None) or {}).values())
        # 网络接口拿到评论时优先使用；否则使用同一详情页的 DOM 兜底结果。
        records = network_records or dom_records
        # 补全视频标题，按采集上限截断。
        video_info = self.video_meta.get(video_id, {})
        for record in records:
            record["video_title"] = video_info.get("title") or record.get("video_title") or ""
            record["video_url"] = video_info.get("source_url") or record.get("video_url") or ""
        log(f"视频 {video_id} 收集评论 {len(records[: self.max_comments])} 条")
        return records[: self.max_comments]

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
            keyword_total = len(self.keywords)
            for keyword_index, keyword in enumerate(self.keywords):
                _check_stop()
                self._update(
                    progress=self._progress(keyword_index, 0, keyword_total),
                    current_keyword=keyword,
                    message=f"正在搜索：{keyword}",
                )
                video_ids = self.search_keyword(page, keyword)
                if not video_ids:
                    if not self.search_videos:
                        self.total_stats["errors"] = int(self.total_stats.get("errors", 0)) + 1
                    self._update()
                    continue
                for video_index, video_id in enumerate(video_ids):
                    _check_stop()
                    self._update(
                        progress=self._progress(keyword_index, video_index, keyword_total),
                        current_keyword=keyword,
                        message=f"正在读取视频评论：{video_id}",
                    )
                    if video_page.is_closed():
                        video_page = context.new_page()
                        self._attach_network(video_page)
                    records = self.collect_video(context, video_id, page=video_page)
                    if records:
                        with db.session() as conn:
                            stats = service.ingest_records(
                                conn, records, task_id=self.task_id, commit_each=False
                            )
                        for key in ("new_leads", "updated_leads", "new_evidence", "skipped", "filtered_region"):
                            self.total_stats[key] = int(self.total_stats.get(key, 0)) + int(stats.get(key, 0))
                    self.total_stats["scanned_videos"] = int(self.total_stats.get("scanned_videos", 0)) + 1
                    self.total_stats["comments_seen"] = int(self.total_stats.get("comments_seen", 0)) + len(records)
                    self._update(
                        progress=self._progress(keyword_index, video_index + 1, keyword_total),
                        message=(
                            f"已完成视频 {self.total_stats['scanned_videos']} 个，"
                            f"累计评论 {self.total_stats['comments_seen']} 条"
                        ),
                    )
                    _sleep(random.uniform(self.delay_min, self.delay_max))
                _sleep(random.uniform(2.5, 5.0))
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
    db.init_db()
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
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
                "progress": 1, "scanned_videos": 0, "comments_seen": 0,
                "new_leads": 0, "updated_leads": 0, "new_evidence": 0,
                "skipped": 0, "filtered_region": 0, "skipped_videos_region": 0,
                "skipped_videos_dup": 0, "replies_expanded": 0,
                "errors": 0, "message": "正在启动 Chrome…",
                "current_keyword": "",
            },
            error="",
        )
    log(f"任务 #{task_id} 开始：{task['name']}，关键词 {len(task['keywords'])} 个")
    collector = DouyinCollector(task, settings)
    try:
        final_stats = collector.run()
    except StopRequested:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="stopped", finished=True,
                stats={**collector.total_stats, "message": "任务已停止"},
            )
        log("任务已停止。")
        return 0
    except PlaywrightUnavailable as exc:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="failed", finished=True, error=str(exc),
                stats={**collector.total_stats, "message": str(exc)},
            )
        log(str(exc))
        return 1
    except CaptchaTimeout as exc:
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="failed", finished=True, error=str(exc),
                stats={**collector.total_stats, "message": str(exc)},
            )
        log(str(exc))
        return 1
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        traceback.print_exc()
        with db.session() as conn:
            service.update_task(
                conn, task_id, status="failed", finished=True, error=detail[:500],
                stats={**collector.total_stats, "message": f"采集失败：{detail[:200]}"},
            )
        log(f"任务失败：{detail}")
        return 1
    with db.session() as conn:
        service.update_task(
            conn, task_id, status="completed", finished=True, stats=final_stats, error="",
        )
    log(
        f"任务完成：视频 {final_stats.get('scanned_videos', 0)} 个，评论 {final_stats.get('comments_seen', 0)} 条，"
        f"新增线索 {final_stats.get('new_leads', 0)}，更新 {final_stats.get('updated_leads', 0)}，"
        f"跳过外省视频 {final_stats.get('skipped_videos_region', 0)} 个，跳过重复视频 {final_stats.get('skipped_videos_dup', 0)} 个，"
        f"展开回复 {final_stats.get('replies_expanded', 0)} 处，IP 属地筛选跳过 {final_stats.get('filtered_region', 0)} 条。"
    )
    return 0


def login_helper(wait_close: bool = False) -> int:
    """打开持久化 Chrome 窗口，供用户手动登录抖音并完成验证。"""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ModuleNotFoundError:
        print("未安装 Playwright。请先执行：./start.sh install-collector")
        return 1
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    print("正在打开抖音登录窗口…", flush=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(PROFILE_DIR), channel="chrome", headless=False, locale="zh-CN",
            timezone_id="Asia/Shanghai", viewport={"width": 1440, "height": 940},
            ignore_default_args=["--enable-automation"],
            args=["--disable-notifications"],
        )
        context.add_init_script(STEALTH_INIT_SCRIPT)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=60000)
        except Exception as exc:
            print(f"页面加载提示：{exc}", flush=True)
        if wait_close:
            print("请在弹出的 Chrome 窗口完成抖音登录，登录成功后直接关闭该 Chrome 窗口即可自动保存。", flush=True)
            try:
                while context.pages:
                    time.sleep(0.6)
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


def main() -> int:
    parser = argparse.ArgumentParser(description="抖音公开搜索/评论采集器（单招线索雷达）")
    parser.add_argument("--task-id", type=int, help="执行后台任务 ID")
    parser.add_argument("--login", action="store_true", help="打开浏览器完成抖音登录")
    parser.add_argument("--wait-close", action="store_true", help="等待登录窗口被手动关闭后再退出（供控制台调用）")
    parser.add_argument("--debug-selectors", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.login:
        return login_helper(wait_close=args.wait_close)
    if args.task_id:
        return run_task(args.task_id)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
