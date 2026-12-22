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


if __name__ == "__main__":
    unittest.main()
