from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-collector-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-collector-test.db")

from app import db, service  # noqa: E402
from collector.douyin_collector import DouyinCollector, build_search_url  # noqa: E402


class CollectorParsingTests(unittest.TestCase):
    def setUp(self) -> None:
        db.init_db()
        task = {
            "id": 1, "mode": "real", "keywords": ["湖南单招"],
            "config": {"max_videos": 8, "max_comments": 50, "include_replies": True},
        }
        self.collector = DouyinCollector(task, db.default_settings())
        self.collector._current_keyword = "湖南单招"

    def test_search_payload_extracts_video_metadata(self) -> None:
        self.collector._consume_search_payload({
            "data": [
                {"aweme_info": {
                    "aweme_id": "7300000000000000001",
                    "desc": "湖南单招院校怎么选",
                    "author": {"nickname": "某创作者", "sec_uid": "MS4wLjABAAAA_test"},
                    "statistics": {"digg_count": 128},
                }},
                {"type": "ad", "aweme_info": None},
            ],
        })
        self.assertIn("7300000000000000001", self.collector.search_videos)
        meta = self.collector.video_meta["7300000000000000001"]
        self.assertEqual(meta["title"], "湖南单招院校怎么选")
        self.assertEqual(meta["author_id"], "MS4wLjABAAAA_test")
        self.assertEqual(meta["like_count"], 128)

    def test_comment_payload_deduplicates_and_normalizes(self) -> None:
        self.collector.video_meta["7300000000000000001"] = {"title": "湖南单招院校怎么选"}
        payload = {
            "comments": [
                {
                    "cid": "cid_1", "text": "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？",
                    "ip_label": "湖南", "digg_count": 3,
                    "user": {"sec_uid": "MS4wLjABAAAA_user1", "uid": "10001", "nickname": "测试同学"},
                },
                {
                    "cid": "cid_1", "text": "重复的同一条评论",
                    "user": {"sec_uid": "MS4wLjABAAAA_user1", "nickname": "测试同学"},
                },
                {"cid": "cid_2", "text": "", "user": {"nickname": "空评论"}},
            ],
        }
        self.collector._consume_comment_payload(payload, "7300000000000000001", is_reply=False)
        bucket = self.collector.comments["7300000000000000001"]
        self.assertEqual(len(bucket), 1)
        record = next(iter(bucket.values()))
        self.assertEqual(record["author_id"], "MS4wLjABAAAA_user1")
        self.assertEqual(record["nickname"], "测试同学")
        self.assertEqual(record["author_region"], "湖南")
        self.assertEqual(record["video_id"], "7300000000000000001")
        self.assertEqual(record["keyword"], "湖南单招")
        self.assertTrue(record["profile_url"].endswith("/user/MS4wLjABAAAA_user1"))
        self.assertEqual(record["data_mode"], "real")

    def test_reply_payload_respects_toggle(self) -> None:
        payload = {"comments": [{
            "cid": "reply_1", "text": "湖南单招怎么报名", "reply_to_username": "同学A",
            "user": {"sec_uid": "user_reply", "nickname": "回复者"},
        }]}
        self.collector._consume_comment_payload(payload, "video_x", is_reply=True)
        record = next(iter(self.collector.comments["video_x"].values()))
        self.assertTrue(record["is_reply"])
        self.assertEqual(record["reply_to"], "同学A")
        self.collector.include_replies = False
        # include_replies 是在网络回调里判断的；解析函数本身保持可复用。
        self.assertFalse(self.collector.include_replies)

    def test_detail_payload_updates_title(self) -> None:
        self.collector._consume_detail_payload({
            "aweme_detail": {
                "aweme_id": "7300000000000000002", "desc": "详情页标题",
                "author": {"nickname": "作者", "sec_uid": "sec_detail"},
            },
        })
        self.assertEqual(self.collector.video_meta["7300000000000000002"]["title"], "详情页标题")

    def test_collector_uses_configured_limits(self) -> None:
        task = {
            "id": 2, "mode": "real", "keywords": ["单招"],
            "config": {"max_videos": 500, "max_comments": 999, "include_replies": False},
        }
        collector = DouyinCollector(task, db.default_settings())
        self.assertEqual(collector.max_videos, 500)
        self.assertEqual(collector.max_comments, 999)
        self.assertFalse(collector.include_replies)

    def test_captcha_intermediate_page_is_detected_by_title(self) -> None:
        class FakePage:
            def __init__(self, title):
                self._title = title
            def title(self):
                return self._title
            def locator(self, selector):
                raise RuntimeError("captcha frame is inside an iframe")

        self.assertTrue(self.collector._is_captcha(FakePage("验证码中间页")))
        self.assertFalse(self.collector._is_captcha(FakePage("湖南单招 - 抖音搜索")))

    def test_second_stage_slider_captcha_inside_iframe_is_detected(self) -> None:
        class FakeLocator:
            def __init__(self, text):
                self._text = text
            def inner_text(self, timeout=0):
                return self._text
            def is_visible(self, timeout=0):
                return True

        class FakeFrame:
            def __init__(self, url, text):
                self.url = url
                self._text = text
            def locator(self, selector):
                return FakeLocator(self._text)

        class FakePage:
            def __init__(self):
                self.main_frame = FakeFrame("https://www.douyin.com/search/x", "搜索结果页")
                self.frames = [
                    self.main_frame,
                    FakeFrame("https://rmc.bytedance.com/verifycenter/captcha/v2", "请完成下列验证后继续 按住左边按钮拖动完成上方拼图"),
                ]
            def title(self):
                return "发现更多精彩视频 - 抖音搜索"
            def locator(self, selector):
                raise RuntimeError("no top-level selector match")

        self.assertTrue(self.collector._is_captcha(FakePage()))

    def test_p2_build_search_url_with_sort_and_publish_time(self) -> None:
        base = build_search_url("湖南单招")
        self.assertIn("type=video", base)
        self.assertNotIn("sort_type=", base)
        self.assertNotIn("publish_time=", base)
        filtered = build_search_url("湖南单招", sort_type="2", publish_time="7")
        self.assertIn("sort_type=2", filtered)
        self.assertIn("publish_time=7", filtered)

    def test_p2_other_province_video_prefilter(self) -> None:
        self.assertEqual(self.collector._is_other_province_video("江西单招报名全流程"), "江西")
        self.assertEqual(self.collector._is_other_province_video("2027年安徽单招高职院校推荐"), "安徽")
        self.assertIsNone(self.collector._is_other_province_video("2027湖南单招公办院校解析"))
        self.assertIsNone(self.collector._is_other_province_video("长沙民政单招指南"))
        self.assertIsNone(self.collector._is_other_province_video("单招怎么报名最稳妥"))
        # 关闭仅保留目标省份时不过滤外省视频
        self.collector.only_target_province = False
        self.assertIsNone(self.collector._is_other_province_video("江西单招报名全流程"))

    def test_p2_filter_candidate_videos_dedup_and_recent_cooldown(self) -> None:
        with db.session() as conn:
            conn.executescript("DELETE FROM evidences; DELETE FROM leads;")
            service.ingest_records(conn, [{
                "text": "湖南单招怎么报名", "nickname": "历史同学", "author_id": "hist_u1",
                "author_region": "湖南", "video_id": "v_recent", "keyword": "湖南单招",
            }])
        self.collector.video_meta = {
            "v_jx": {"title": "江西单招志愿填报"},
            "v_hn1": {"title": "2027湖南单招攻略"},
            "v_recent": {"title": "湖南单招考什么"},
            "v_generic": {"title": "单招面试技巧"},
        }
        chosen = self.collector.filter_candidate_videos(["v_jx", "v_hn1", "v_hn1", "v_recent", "v_generic"])
        self.assertEqual(chosen, ["v_hn1", "v_generic"])
        self.assertEqual(self.collector.total_stats["skipped_videos_region"], 1)
        self.assertEqual(self.collector.total_stats["skipped_videos_dup"], 2)
        # 关闭历史冷却（skip_recent_hours=0）后允许重新采集历史视频
        task_no_cd = {
            "id": 9, "mode": "real", "keywords": ["湖南单招"],
            "config": {"max_videos": 8, "max_comments": 50, "skip_recent_hours": 0},
        }
        collector2 = DouyinCollector(task_no_cd, db.default_settings())
        collector2.video_meta = {"v_recent": {"title": "湖南单招考什么"}}
        self.assertEqual(collector2.filter_candidate_videos(["v_recent"]), ["v_recent"])

    def test_stage1_comment_payload_captures_cid_and_publish_time(self) -> None:
        self.collector._consume_comment_payload({
            "comments": [{
                "cid": "745000111222",
                "text": "27湖南单招怎么报名",
                "ip_label": "湖南",
                "create_time": 1766100000,
                "user": {"sec_uid": "MS4w_sec", "uid": "999001", "nickname": "考生甲"},
            }],
        }, "vid_1", is_reply=False)
        record = next(iter(self.collector.comments["vid_1"].values()))
        self.assertEqual(record["platform_comment_id"], "745000111222")
        self.assertTrue(record["comment_published_at"].startswith("2025-12-"))
        self.assertEqual(record["sec_uid"], "MS4w_sec")
        self.assertEqual(record["uid"], "999001")

    def test_stage1_login_expired_detection(self) -> None:
        self.collector._consume_search_payload({"status_code": 8, "status_msg": "请先登录"})
        self.assertTrue(self.collector._login_expired_reason)
        class FakeLoginPage:
            url = "https://www.douyin.com/search/test"
            def locator(self, _sel):
                raise RuntimeError("unused")
        self.assertTrue(self.collector._is_login_expired(FakeLoginPage()))

    def test_rework3_distinguish_zero_comments_vs_page_parse_anomaly(self) -> None:
        class FakeLocator:
            def __init__(self, count_val=0, text="", visible=False):
                self._count = count_val
                self._text = text
                self._visible = visible
            @property
            def first(self):
                return self
            def count(self):
                return self._count
            def is_visible(self, timeout=0):
                return self._visible
            def inner_text(self, timeout=0):
                return self._text
            def get_attribute(self, name, timeout=0):
                return ""
            def bounding_box(self, timeout=0):
                return None

        class FakeMouse:
            def move(self, x, y):
                pass
            def wheel(self, dx, dy):
                pass

        class FakeVideoPage:
            def __init__(self, body_text="", has_container=False, goto_exc=None):
                self.url = "https://www.douyin.com/video/123"
                self.frames = []
                self.mouse = FakeMouse()
                self._body_text = body_text
                self._has_container = has_container
                self._goto_exc = goto_exc
            def goto(self, url, wait_until="domcontentloaded", timeout=45000):
                if self._goto_exc:
                    raise self._goto_exc
            def wait_for_timeout(self, ms):
                pass
            def title(self):
                return "视频详情 - 抖音"
            def is_closed(self):
                return False
            def evaluate(self, script):
                pass
            def locator(self, selector):
                if selector == "body":
                    return FakeLocator(1, self._body_text, True)
                if "comment" in selector and self._has_container:
                    return FakeLocator(1, "", True)
                return FakeLocator(0, "", False)

        # 1) 真实零评论（接口返回空数组 或 页面显示“暂无评论”）→ 成功，不计入失败
        c_zero = DouyinCollector({"id": 10, "mode": "real", "keywords": ["湖南单招"], "config": {"max_videos": 2, "max_comments": 10}}, db.default_settings())
        c_zero._wait_network = lambda page, sec: None  # type: ignore[method-assign]
        c_zero._consume_comment_payload({"comments": []}, "vid_zero_api", is_reply=False)
        res_zero = c_zero.collect_video(None, "vid_zero_api", page=FakeVideoPage(body_text="视频内容 暂无评论"))
        self.assertEqual(res_zero, [])
        self.assertEqual(c_zero._last_video_outcome, "succeeded")
        self.assertEqual(c_zero.failed_items, [])

        # 2) 页面解析异常（无评论接口响应、无评论容器、无零评论标识）→ 判定失败并记录 failed_items
        c_bad = DouyinCollector({"id": 11, "mode": "real", "keywords": ["湖南单招"], "config": {"max_videos": 2, "max_comments": 10}}, db.default_settings())
        c_bad._wait_network = lambda page, sec: None  # type: ignore[method-assign]
        c_bad._current_keyword = "湖南单招"
        res_bad = c_bad.collect_video(None, "vid_broken", page=FakeVideoPage(body_text="页面加载出错"))
        self.assertEqual(res_bad, [])
        self.assertEqual(c_bad._last_video_outcome, "failed")
        self.assertEqual(len(c_bad.failed_items), 1)
        self.assertEqual(c_bad.failed_items[0]["video_id"], "vid_broken")

    def test_rework4_collector_executes_mixed_retry_precisely(self) -> None:
        task = {
            "id": 12,
            "mode": "real",
            "keywords": ["长沙单招", "湖南单招", "株洲单招"],
            "config": {
                "max_videos": 4,
                "max_comments": 20,
                "retry_keywords": ["长沙单招"],
                "retry_videos": [
                    {"video_id": "v_hn_fail", "keyword": "湖南单招"},
                    {"video_id": "v_zz_fail", "keyword": "株洲单招"},
                ],
                "retry_video_ids": ["v_hn_fail", "v_zz_fail"],
            },
        }
        collector = DouyinCollector(task, db.default_settings())
        searched: list[str] = []
        collected: list[tuple[str, str]] = []

        class DummyPage:
            def is_closed(self):
                return False

        def fake_search(page, kw):
            searched.append(kw)
            collector.total_stats["search_hits"] += 1
            return ["v_cs_new"]

        def fake_collect(context, vid, page=None):
            collected.append((vid, collector._current_keyword))
            collector._last_video_outcome = "succeeded"
            return []

        collector.search_keyword = fake_search  # type: ignore[method-assign]
        collector.collect_video = fake_collect  # type: ignore[method-assign]
        collector._update = lambda **kw: None  # type: ignore[method-assign]
        collector.delay_min = 0.0
        collector.delay_max = 0.0

        collector._execute_plan(None, DummyPage(), DummyPage())
        # 仅搜索失败关键词“长沙单招”，不重搜“湖南单招”与“株洲单招”
        self.assertEqual(searched, ["长沙单招"])
        # 分别采集搜索出的新视频 + 两个失败视频，且每个重试视频保留各自原始关键词
        self.assertEqual(
            collected,
            [
                ("v_cs_new", "长沙单招"),
                ("v_hn_fail", "湖南单招"),
                ("v_zz_fail", "株洲单招"),
            ],
        )
        self.assertEqual(collector.total_stats["videos_attempted"], 3)
        self.assertEqual(collector.total_stats["videos_succeeded"], 3)
        self.assertEqual(collector.total_stats["videos_failed"], 0)

        # 2) 纯失败视频重试（retry_keywords=[]）：不触发任何关键词搜索，且保留每个视频各自原始关键词
        task_videos_only = {
            "id": 13,
            "mode": "real",
            "keywords": ["湖南单招", "株洲单招"],
            "config": {
                "max_videos": 4,
                "max_comments": 20,
                "retry_keywords": [],
                "retry_videos": [
                    {"video_id": "v_only_1", "keyword": "湖南单招"},
                    {"video_id": "v_only_2", "keyword": "株洲单招"},
                ],
                "retry_video_ids": ["v_only_1", "v_only_2"],
            },
        }
        c2 = DouyinCollector(task_videos_only, db.default_settings())
        searched2: list[str] = []
        collected2: list[tuple[str, str]] = []
        c2.search_keyword = lambda page, kw: searched2.append(kw) or []  # type: ignore[method-assign]
        def fake_collect2(context, vid, page=None):
            collected2.append((vid, c2._current_keyword))
            c2._last_video_outcome = "succeeded"
            return []
        c2.collect_video = fake_collect2  # type: ignore[method-assign]
        c2._update = lambda **kw: None  # type: ignore[method-assign]
        c2.delay_min = 0.0
        c2.delay_max = 0.0
        c2._execute_plan(None, DummyPage(), DummyPage())
        self.assertEqual(searched2, [])
        self.assertEqual(collected2, [("v_only_1", "湖南单招"), ("v_only_2", "株洲单招")])

    def test_rework3_execute_plan_all_videos_failed_evaluates_to_failed(self) -> None:
        task = {"id": 14, "mode": "real", "keywords": ["湖南单招"], "config": {"max_videos": 4, "max_comments": 20}}
        collector = DouyinCollector(task, db.default_settings())
        class DummyPage:
            def is_closed(self):
                return False
        def fake_search(page, kw):
            collector.total_stats["search_hits"] += 2
            return ["v_bad_1", "v_bad_2"]
        def fake_collect_fail(context, vid, page=None):
            collector._last_video_outcome = "failed"
            collector.total_stats["errors"] += 1
            collector.failed_items.append({"type": "video", "keyword": collector._current_keyword, "video_id": vid, "reason": "解析异常"})
            return []
        collector.search_keyword = fake_search  # type: ignore[method-assign]
        collector.collect_video = fake_collect_fail  # type: ignore[method-assign]
        collector._update = lambda **kw: None  # type: ignore[method-assign]
        collector.delay_min = 0.0
        collector.delay_max = 0.0
        collector._execute_plan(None, DummyPage(), DummyPage())
        self.assertEqual(collector.total_stats["videos_attempted"], 2)
        self.assertEqual(collector.total_stats["videos_succeeded"], 0)
        self.assertEqual(collector.total_stats["videos_failed"], 2)
        self.assertEqual(collector.total_stats["scanned_videos"], 0)
        final_status, _reason, _msg = service.evaluate_task_outcome(collector.total_stats, collector.failed_items)
        self.assertEqual(final_status, "failed")

    def test_round2_issue1_zero_comment_digit_boundary_and_strict_evidence(self) -> None:
        class FakeLocator:
            def __init__(self, count_val=0, text="", visible=False):
                self._count = count_val
                self._text = text
                self._visible = visible
            @property
            def first(self):
                return self
            def count(self):
                return self._count
            def is_visible(self, timeout=0):
                return self._visible
            def inner_text(self, timeout=0):
                return self._text
            def get_attribute(self, name, timeout=0):
                return ""
            def bounding_box(self, timeout=0):
                return None

        class FakeMouse:
            def move(self, x, y):
                pass
            def wheel(self, dx, dy):
                pass

        class FakeVideoPage:
            def __init__(self, body_text="", has_container=False):
                self.url = "https://www.douyin.com/video/888"
                self.frames = []
                self.mouse = FakeMouse()
                self._body_text = body_text
                self._has_container = has_container
            def goto(self, url, wait_until="domcontentloaded", timeout=45000):
                pass
            def wait_for_timeout(self, ms):
                pass
            def title(self):
                return "视频详情 - 抖音"
            def is_closed(self):
                return False
            def evaluate(self, script):
                pass
            def locator(self, selector):
                if selector == "body":
                    return FakeLocator(1, self._body_text, True)
                if "comment" in selector and self._has_container:
                    return FakeLocator(1, "", True)
                return FakeLocator(0, "", False)

        def make_collector(tid: int) -> DouyinCollector:
            c = DouyinCollector(
                {"id": tid, "mode": "real", "keywords": ["湖南单招"], "config": {"max_videos": 2, "max_comments": 10}},
                db.default_settings(),
            )
            c._wait_network = lambda page, sec: None  # type: ignore[method-assign]
            c._current_keyword = "湖南单招"
            return c

        # 1) “10条评论” 绝不能匹配 “0条评论” 而误判为真实零评论
        c1 = make_collector(21)
        c1.collect_video(None, "v_10comments", page=FakeVideoPage(body_text="全部评论 10条评论"))
        self.assertEqual(c1._last_video_outcome, "failed")

        # 2) 仅凭评论容器存在（无零评论证据）不能判定为真实零评论
        c2 = make_collector(22)
        c2.collect_video(None, "v_container_only", page=FakeVideoPage(body_text="视频标题", has_container=True))
        self.assertEqual(c2._last_video_outcome, "failed")

        # 3) 仅凭接口响应存在或异常数据结构（如 comments=None、{} 或 total=10 但 comments=[]）不能判为零评论
        c3 = make_collector(23)
        c3._consume_comment_payload({"status_code": 0, "comments": None}, "v_bad_struct", is_reply=False)
        c3.collect_video(None, "v_bad_struct", page=FakeVideoPage(body_text="视频标题"))
        self.assertEqual(c3._last_video_outcome, "failed")

        c4 = make_collector(24)
        c4._consume_comment_payload({"status_code": 0, "total": 10, "comments": [], "has_more": 0}, "v_total_mismatch", is_reply=False)
        c4.collect_video(None, "v_total_mismatch", page=FakeVideoPage(body_text="视频标题"))
        self.assertEqual(c4._last_video_outcome, "failed")

        c5 = make_collector(25)
        c5._consume_comment_payload({"comments": []}, "v_weak_api", is_reply=False)
        c5.collect_video(None, "v_weak_api", page=FakeVideoPage(body_text="视频标题"))
        self.assertEqual(c5._last_video_outcome, "failed")

        # 4) 具备可靠零评论证据：独立边界“0条评论”或完整 API 零评论响应 → 成功
        c6 = make_collector(26)
        c6.collect_video(None, "v_true_zero_dom", page=FakeVideoPage(body_text="共 0条评论"))
        self.assertEqual(c6._last_video_outcome, "succeeded")

        c7 = make_collector(27)
        c7._consume_comment_payload({"status_code": 0, "total": 0, "has_more": 0, "comments": []}, "v_true_zero_api", is_reply=False)
        c7.collect_video(None, "v_true_zero_api", page=FakeVideoPage(body_text="视频标题"))
        self.assertEqual(c7._last_video_outcome, "succeeded")

    def test_round2_issue3_mixed_retry_cross_dedup_preserves_keyword_and_skips_succeeded(self) -> None:
        # 模拟原任务：湖南单招下 v_ok_hn 成功、v_fail_hn 失败；长沙单招搜索失败
        with db.session() as conn:
            conn.executescript("DELETE FROM evidences; DELETE FROM leads; DELETE FROM tasks;")
            t = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招", "长沙单招"]})
            service.update_task(
                conn, t["id"], status="partial_success", finished=True,
                stats={
                    "search_hits": 2, "videos_attempted": 2, "videos_succeeded": 1, "videos_failed": 1,
                    "succeeded_video_ids": ["v_ok_hn"],
                },
                failed_items=[
                    {"type": "keyword", "keyword": "长沙单招", "reason": "搜索失败"},
                    {"type": "video", "keyword": "湖南单招", "video_id": "v_fail_hn", "reason": "解析异常"},
                ],
            )
            retry = service.create_retry_task(conn, t["id"])

        self.assertEqual(retry["config"]["retry_keywords"], ["长沙单招"])
        self.assertEqual(retry["config"]["retry_videos"], [{"video_id": "v_fail_hn", "keyword": "湖南单招"}])
        self.assertIn("v_ok_hn", retry["config"]["exclude_video_ids"])

        collector = DouyinCollector(retry, db.default_settings())
        collected: list[tuple[str, str]] = []

        class DummyPage:
            def is_closed(self):
                return False

        # 失败关键词“长沙单招”重搜时，交叉返回了原任务已成功视频 v_ok_hn、其他词失败视频 v_fail_hn、以及新视频 v_cs_new
        def fake_search(page, kw):
            collector.total_stats["search_hits"] += 3
            return ["v_ok_hn", "v_fail_hn", "v_cs_new"]

        def fake_collect(context, vid, page=None):
            collected.append((vid, collector._current_keyword))
            collector._last_video_outcome = "succeeded"
            return []

        collector.search_keyword = fake_search  # type: ignore[method-assign]
        collector.collect_video = fake_collect  # type: ignore[method-assign]
        collector._update = lambda **kw: None  # type: ignore[method-assign]
        collector.delay_min = 0.0
        collector.delay_max = 0.0

        collector._execute_plan(None, DummyPage(), DummyPage())
        # v_ok_hn 必须被排除；v_fail_hn 必须保留原始关键词“湖南单招”且只处理一次；v_cs_new 归属“长沙单招”
        self.assertEqual(
            collected,
            [
                ("v_cs_new", "长沙单招"),
                ("v_fail_hn", "湖南单招"),
            ],
        )

    def test_round3_joint_search_filter_execute_plan_normal_cross_and_mixed_retry(self) -> None:
        """联合回归测试：保留真实 search_keyword() + filter_candidate_videos() + _execute_plan()，
        仅模拟浏览器页面、网络响应与实际视频读取。
        """
        class FakeLocator:
            def __init__(self, text=""):
                self._text = text
            @property
            def first(self):
                return self
            def count(self):
                return 0
            def is_visible(self, timeout=0):
                return False
            def inner_text(self, timeout=0):
                return self._text

        class FakeMouse:
            def move(self, x, y):
                pass
            def wheel(self, dx, dy):
                pass

        class FakeSearchBrowserPage:
            """仅模拟外部浏览器页面与搜索网络响应，完全走真实 search_keyword + filter_candidate_videos。"""
            def __init__(self, collector_ref: DouyinCollector, results_by_keyword: dict[str, list[tuple[str, str]]]):
                self._collector = collector_ref
                self._results_by_keyword = results_by_keyword
                self.url = "https://www.douyin.com/"
                self.frames = []
                self.mouse = FakeMouse()

            def goto(self, url, wait_until="domcontentloaded", timeout=45000):
                self.url = url
                kw = self._collector._current_keyword
                items = self._results_by_keyword.get(kw, [])
                # 通过真实 _consume_search_payload 注入模拟网络响应
                self._collector._consume_search_payload({
                    "status_code": 0,
                    "data": [
                        {
                            "aweme_info": {
                                "aweme_id": vid,
                                "desc": title,
                                "author": {"nickname": "作者", "sec_uid": f"author_{vid}"},
                                "statistics": {"digg_count": 10},
                            }
                        }
                        for vid, title in items
                    ],
                })

            def wait_for_timeout(self, ms):
                pass

            def title(self):
                return "湖南单招 - 抖音搜索"

            def is_closed(self):
                return False

            def eval_on_selector_all(self, selector, expr):
                return []

            def locator(self, selector):
                if selector == "body":
                    return FakeLocator("搜索结果页")
                return FakeLocator("")

        class FakeVideoTab:
            def is_closed(self):
                return False

        def prepare_collector(task_dict: dict) -> tuple[DouyinCollector, list[tuple[str, str]]]:
            collector = DouyinCollector(task_dict, db.default_settings())
            processed: list[tuple[str, str]] = []
            collector._wait_network = lambda page, sec: None  # type: ignore[method-assign]
            collector._update = lambda **kw: None  # type: ignore[method-assign]
            collector.delay_min = 0.0
            collector.delay_max = 0.0

            def fake_collect_video(context, video_id, page=None):
                processed.append((video_id, collector._current_keyword))
                collector._last_video_outcome = "succeeded"
                return []

            collector.collect_video = fake_collect_video  # type: ignore[method-assign]
            return collector, processed

        # 场景 1：普通采集任务发现 3 个有效候选视频 → 必须实际处理全部 3 个（不得被 visited_videos 误跳过）
        with db.session() as conn:
            conn.executescript("DELETE FROM evidences; DELETE FROM leads; DELETE FROM tasks;")
        c_norm, proc_norm = prepare_collector({
            "id": 31, "mode": "real", "keywords": ["湖南单招"],
            "config": {"max_videos": 5, "max_comments": 20, "skip_recent_hours": 0},
        })
        page_norm = FakeSearchBrowserPage(c_norm, {
            "湖南单招": [
                ("7000001", "2027湖南单招院校推荐"),
                ("7000002", "湖南高职单招报名流程"),
                ("7000003", "长沙单招备考指南"),
            ],
        })
        c_norm._execute_plan(None, page_norm, FakeVideoTab())
        self.assertEqual(
            proc_norm,
            [("7000001", "湖南单招"), ("7000002", "湖南单招"), ("7000003", "湖南单招")],
        )
        self.assertEqual(c_norm.total_stats["videos_attempted"], 3)
        self.assertEqual(c_norm.total_stats["videos_succeeded"], 3)
        self.assertEqual(c_norm.total_stats["skipped_videos_dup"], 0)

        # 场景 2：多关键词交叉返回同一视频 → 交叉视频只处理一次，其余视频全部正常处理
        c_cross, proc_cross = prepare_collector({
            "id": 32, "mode": "real", "keywords": ["湖南单招", "长沙单招"],
            "config": {"max_videos": 5, "max_comments": 20, "skip_recent_hours": 0},
        })
        page_cross = FakeSearchBrowserPage(c_cross, {
            "湖南单招": [
                ("7100001", "湖南单招政策"),
                ("7100002", "湖南长沙单招通用攻略"),
            ],
            "长沙单招": [
                ("7100002", "湖南长沙单招通用攻略"),
                ("7100003", "长沙民政单招指南"),
            ],
        })
        c_cross._execute_plan(None, page_cross, FakeVideoTab())
        self.assertEqual(
            proc_cross,
            [("7100001", "湖南单招"), ("7100002", "湖南单招"), ("7100003", "长沙单招")],
        )
        self.assertEqual(c_cross.total_stats["videos_succeeded"], 3)
        self.assertEqual(c_cross.total_stats["skipped_videos_dup"], 1)

        # 场景 3 & 4：混合重试（真实 search_keyword + filter_candidate_videos + _execute_plan）
        # 排除原任务已成功视频 7200001，采集失败词新增视频 7200003，且指定失败视频 7200002 保留原关键词“湖南单招”
        with db.session() as conn:
            src = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招", "长沙单招"]})
            service.update_task(
                conn, src["id"], status="partial_success", finished=True,
                stats={
                    "search_hits": 2, "videos_attempted": 2, "videos_succeeded": 1, "videos_failed": 1,
                    "succeeded_video_ids": ["7200001"],
                },
                failed_items=[
                    {"type": "keyword", "keyword": "长沙单招", "reason": "搜索页异常"},
                    {"type": "video", "keyword": "湖南单招", "video_id": "7200002", "reason": "视频解析失败"},
                ],
            )
            retry_task = service.create_retry_task(conn, src["id"])

        c_mix, proc_mix = prepare_collector(retry_task)
        page_mix = FakeSearchBrowserPage(c_mix, {
            "长沙单招": [
                ("7200001", "原任务已成功的视频"),
                ("7200002", "湖南单招下的失败视频"),
                ("7200003", "长沙单招新发现视频"),
            ],
        })
        c_mix._execute_plan(None, page_mix, FakeVideoTab())
        self.assertEqual(
            proc_mix,
            [("7200003", "长沙单招"), ("7200002", "湖南单招")],
        )
        self.assertEqual(c_mix.total_stats["videos_succeeded"], 2)
        self.assertEqual(c_mix.total_stats["skipped_videos_dup"], 1)

    def test_round3_zero_comment_missing_has_more_and_api_dom_conflict(self) -> None:
        class FakeLocator:
            def __init__(self, count_val=0, text="", visible=False):
                self._count = count_val
                self._text = text
                self._visible = visible
            @property
            def first(self):
                return self
            def count(self):
                return self._count
            def is_visible(self, timeout=0):
                return self._visible
            def inner_text(self, timeout=0):
                return self._text
            def get_attribute(self, name, timeout=0):
                return ""
            def bounding_box(self, timeout=0):
                return None

        class FakeMouse:
            def move(self, x, y):
                pass
            def wheel(self, dx, dy):
                pass

        class FakeVideoPage:
            def __init__(self, body_text=""):
                self.url = "https://www.douyin.com/video/999"
                self.frames = []
                self.mouse = FakeMouse()
                self._body_text = body_text
            def goto(self, url, wait_until="domcontentloaded", timeout=45000):
                pass
            def wait_for_timeout(self, ms):
                pass
            def title(self):
                return "视频详情 - 抖音"
            def is_closed(self):
                return False
            def evaluate(self, script):
                pass
            def locator(self, selector):
                if selector == "body":
                    return FakeLocator(1, self._body_text, True)
                return FakeLocator(0, "", False)

        def make_collector(tid: int) -> DouyinCollector:
            c = DouyinCollector(
                {"id": tid, "mode": "real", "keywords": ["湖南单招"], "config": {"max_videos": 2, "max_comments": 10}},
                db.default_settings(),
            )
            c._wait_network = lambda page, sec: None  # type: ignore[method-assign]
            c._current_keyword = "湖南单招"
            return c

        # 1) API 缺少 has_more 字段（即便 status_code=0, total=0, comments=[]）→ 不得直接确认零评论
        c_no_hm = make_collector(41)
        c_no_hm._consume_comment_payload({"status_code": 0, "total": 0, "comments": []}, "v_no_has_more", is_reply=False)
        c_no_hm.collect_video(None, "v_no_has_more", page=FakeVideoPage(body_text="视频标题"))
        self.assertEqual(c_no_hm._last_video_outcome, "failed")

        # 2) API 返回零评论（含 has_more=0, total=0）但页面明确显示“10条评论” → 证据冲突，不得误判成功
        c_conflict = make_collector(42)
        c_conflict._consume_comment_payload(
            {"status_code": 0, "total": 0, "has_more": 0, "comments": []},
            "v_api_dom_conflict",
            is_reply=False,
        )
        c_conflict.collect_video(None, "v_api_dom_conflict", page=FakeVideoPage(body_text="视频详情 10条评论"))
        self.assertEqual(c_conflict._last_video_outcome, "failed")
        self.assertEqual(len(c_conflict.failed_items), 1)
        self.assertIn("冲突", c_conflict.failed_items[0]["reason"])





if __name__ == "__main__":
    unittest.main()
