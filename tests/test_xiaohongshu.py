from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-xhs-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-xhs-test.db")

from app import db, service  # noqa: E402
from collector import xhs_collector  # noqa: E402


class XiaohongshuIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmp.name) / "test_xhs.db"
        self._patch = mock.patch.object(db, "DB_PATH", self._db_path)
        self._patch.start()
        db.init_db()

    def tearDown(self) -> None:
        self._patch.stop()
        self._tmp.cleanup()

    def test_xhs_comments_only_excludes_author_old_and_other_provinces(self) -> None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        old_ms = int((datetime.now(timezone.utc) - timedelta(days=95)).timestamp() * 1000)
        raw_comments = [
            # 1. 笔记作者本人（必须排除）
            {
                "comment_id": "c_author",
                "author_id": "author_001",
                "author_name": "单招学姐",
                "content": "2027湖南单招怎么报名，私信发资料",
                "ip_location": "湖南",
                "created_at": now_ms,
            },
            # 2. 真实湖南学生（大陆版有 IP）
            {
                "comment_id": "c_hn_student",
                "author_id": "stu_hn_1",
                "author_name": "株洲高三生",
                "content": "老师我2027届高三成绩320分，想报株洲科技职业学院计算机专业单招能进吗",
                "ip_location": "湖南",
                "created_at": now_ms,
                "like_count": 6,
            },
            # 3. 外省 IP（必须过滤）
            {
                "comment_id": "c_gd",
                "author_id": "stu_gd_1",
                "author_name": "广州同学",
                "content": "2027单招难不难",
                "ip_location": "广东",
                "created_at": now_ms,
            },
            # 4. 超过 30 天的旧评论（必须过滤）
            {
                "comment_id": "c_old",
                "author_id": "stu_old_1",
                "author_name": "旧帖同学",
                "content": "湖南单招什么时候报名",
                "ip_location": "湖南",
                "created_at": old_ms,
            },
            # 5. 海外版 rednote 无 IP，但帖子与评论指向湖南（开启兜底时放行）
            {
                "comment_id": "c_global_hn",
                "author_id": "stu_hn_2",
                "author_name": "湘潭中专生",
                "content": "明年单招想报株洲的大专，300分稳吗",
                "ip_location": "",
                "created_at": now_ms,
            },
            # 6. 海外版 rednote 无 IP，但评论明确外省（必须过滤）
            {
                "comment_id": "c_global_gx",
                "author_id": "stu_gx_1",
                "author_name": "南宁同学",
                "content": "广西南宁单招怎么报",
                "ip_location": "",
                "created_at": now_ms,
            },
        ]

        records, counters = xhs_collector._filter_and_normalize_comments(
            raw_comments,
            note_id="6889e7b7000000000403c828",
            note_url="https://www.rednote.com/explore/6889e7b7000000000403c828",
            note_title="2027湖南单招怎么选学校",
            note_desc="湖南单招院校推荐",
            note_tags=["湖南单招"],
            note_author_id="author_001",
            note_author_name="单招学姐",
            keyword="2027湖南单招",
            origin="https://www.rednote.com",
            target_province="湖南",
            only_target_province=True,
            allow_text_fallback=True,
            comment_max_age_days=30,
            max_comments=50,
        )
        self.assertEqual(counters["skipped_author"], 1)
        self.assertEqual(counters["skipped_old"], 1)
        self.assertEqual(counters["filtered_region"], 2)
        self.assertEqual(len(records), 2)
        nicks = {r["nickname"] for r in records}
        self.assertEqual(nicks, {"株洲高三生", "湘潭中专生"})
        self.assertTrue(all(r["platform"] == "xiaohongshu" for r in records))
        self.assertTrue(all("/user/profile/" in r["profile_url"] for r in records))

    def test_ingest_school_scoring_filter_export_and_douyin_identity_isolation(self) -> None:
        with db.session() as conn:
            # 启用本校 v4 评分版
            vers = service.list_scoring_versions(conn).get("versions") or []
            school_ver = next((v for v in vers if v["version_code"] == "v4.0-school"), None)
            self.assertIsNotNone(school_ver)
            service.apply_scoring_version(conn, school_ver["id"])

            # 分别写入 1 条抖音线索 + 2 条小红书线索（含 1 条海外版无 IP 湖南文本兜底）
            dy_stats = service.ingest_records(
                conn,
                [
                    {
                        "platform": "douyin",
                        "nickname": "抖音湖南学生",
                        "sec_uid": "MS4wLjABAAAA_dy_test_1",
                        "ip_location": "湖南",
                        "keyword": "湖南单招",
                        "video_id": "7412345678901234567",
                        "text": "27届湖南单招300分能报株洲科技职业学院吗",
                        "platform_comment_id": "dy_cid_1",
                    }
                ],
            )
            self.assertEqual(dy_stats["new_leads"], 1)

            xhs_stats = service.ingest_records(
                conn,
                [
                    {
                        "platform": "xiaohongshu",
                        "source": "xhs_collector",
                        "nickname": "小红书株洲生",
                        "platform_user_id": "65d5b07a0000000005032d4e",
                        "profile_url": "https://www.xiaohongshu.com/user/profile/65d5b07a0000000005032d4e",
                        "ip_location": "湖南",
                        "keyword": "株洲单招",
                        "video_id": "6889e7b7000000000403c828",
                        "video_url": "https://www.xiaohongshu.com/explore/6889e7b7000000000403c828",
                        "video_title": "2027湖南单招",
                        "text": "2027届职高生320分想报株洲科技职业学院计算机专业单招怎么报",
                        "platform_comment_id": "xhs_cid_1",
                    },
                    {
                        "platform": "xiaohongshu",
                        "source": "xhs_collector",
                        "nickname": "海外版湖南生",
                        "platform_user_id": "65d5b07a0000000005032d99",
                        "profile_url": "https://www.rednote.com/user/profile/65d5b07a0000000005032d99",
                        "ip_location": "",
                        "note_region_hint": "湖南",
                        "keyword": "2027湖南单招",
                        "video_id": "6889e7b7000000000403c829",
                        "video_url": "https://www.rednote.com/explore/6889e7b7000000000403c829",
                        "video_title": "2027湖南单招报名",
                        "text": "明年单招300分想上大专怎么准备",
                        "platform_comment_id": "xhs_cid_2",
                    },
                ],
            )
            self.assertEqual(xhs_stats["new_leads"], 2)

            # 平台筛选互不干扰
            all_res = service.list_leads(conn)
            self.assertEqual(all_res["total"], 3)
            xhs_res = service.list_leads(conn, platform="xiaohongshu")
            self.assertEqual(xhs_res["total"], 2)
            dy_res = service.list_leads(conn, platform="douyin")
            self.assertEqual(dy_res["total"], 1)

            # 小红书线索自动获得本校直询适配度
            zz = next(i for i in xhs_res["items"] if i["nickname"] == "小红书株洲生")
            self.assertEqual(zz["platform_label"], "小红书")
            self.assertEqual(zz["school_fit"], "direct")

            # 总览包含双平台统计
            ov = service.overview(conn)
            plat_counts = {p["platform"]: p["count"] for p in ov["platforms"]}
            self.assertEqual(plat_counts, {"douyin": 1, "xiaohongshu": 2})

            # 抖音号批量补全严格排除小红书线索
            preview = service.preview_identity_batch(conn, {"scope_type": "all"})
            self.assertEqual(preview["eligible"], 1)

            # 导出 CSV & XLSX 均含来源平台列
            csv_rows = list(csv.reader(io.StringIO(service.export_leads_csv(conn).lstrip("\ufeff"))))
            self.assertIn("来源平台", csv_rows[0])
            plat_idx = csv_rows[0].index("来源平台")
            by_nick = {r[1]: r for r in csv_rows[1:]}
            self.assertEqual(by_nick["小红书株洲生"][plat_idx], "小红书")
            self.assertEqual(by_nick["抖音湖南学生"][plat_idx], "抖音")

            xlsx_bytes = service.export_leads_xlsx(conn)
            self.assertTrue(xlsx_bytes.startswith(b"PK"))

    def test_xhs_task_creation_note_targets_and_settings(self) -> None:
        with db.session() as conn:
            saved = service.save_settings(
                conn,
                {"xhs_site_edition": "global", "xhs_allow_text_region_fallback": True},
            )
            self.assertEqual(saved["xhs_site_edition"], "global")

            targets = service.parse_xhs_note_targets(
                "https://www.rednote.com/explore/6889e7b7000000000403c828?xsec_token=abc\n"
                "https://xhslink.com/a/test123\n"
                "6a3e6038000000001003c463"
            )
            self.assertEqual(len(targets), 3)

            task = service.create_task(
                conn,
                {
                    "mode": "real",
                    "platform": "xiaohongshu",
                    "xhs_site_edition": "global",
                    "keywords": ["2027湖南单招"],
                    "target_videos": ["https://www.rednote.com/explore/6889e7b7000000000403c828"],
                    "max_videos_per_keyword": 5,
                    "max_comments_per_video": 40,
                    "comment_max_age_days": 30,
                },
            )
            self.assertEqual(task["config"]["platform"], "xiaohongshu")
            self.assertEqual(task["config"]["xhs_site_edition"], "global")
            self.assertEqual(task["config"]["max_videos"], 5)
            self.assertEqual(task["config"]["max_comments"], 40)
            self.assertEqual(len(task["config"]["target_videos"]), 1)

            # 同平台二次发起被拦截，但抖音平台互不阻塞
            with self.assertRaises(service.ServiceError):
                service.create_task(conn, {"mode": "real", "platform": "xiaohongshu", "keywords": ["株洲单招"]})
            dy_task = service.create_task(conn, {"mode": "real", "platform": "douyin", "keywords": ["湖南单招"]})
            self.assertEqual(dy_task["config"]["platform"], "douyin")

    def test_wait_xhs_login_close_pumps_playwright_events(self):
        """回归测试：检测到登录成功后必须通过 Playwright wait_for_event('close') 感知关闭，避免窗口已关却挂死。"""
        events = []

        class FakePage:
            def __init__(self) -> None:
                self.closed = False
                self.url = "https://www.rednote.com/explore"

            def is_closed(self) -> bool:
                return self.closed

            def evaluate(self, _script: str) -> dict:
                events.append("probe")
                return {"logged_in": True, "user_id": "u_test_123", "url": self.url}

            def wait_for_event(self, name: str, timeout: int = 0) -> None:
                events.append(f"wait_for_event:{name}:{timeout}")
                self.closed = True

            def wait_for_timeout(self, ms: int) -> None:
                events.append(f"wait_for_timeout:{ms}")

        class FakeContext:
            def __init__(self, page: FakePage) -> None:
                self.pages = [page]
                self.handlers = {}

            def on(self, name: str, fn) -> None:
                self.handlers[name] = fn

        page = FakePage()
        ctx = FakeContext(page)
        info = xhs_collector.get_edition_info("global")
        xhs_collector._wait_xhs_login_close(ctx, info)
        self.assertIn("probe", events)
        self.assertIn("wait_for_event:close:0", events)
        self.assertTrue(page.closed)

    def test_evaluate_task_outcome_xhs_messages_and_author_filter(self):
        status, reason, msg = service.evaluate_task_outcome(
            {"videos_attempted": 1, "videos_succeeded": 1, "comments_seen": 3, "skipped_author": 2, "skipped_old": 1},
            platform="xiaohongshu",
        )
        self.assertEqual(status, "all_filtered")
        self.assertIn("排除笔记作者评论 2 条", reason)
        self.assertIn("超期老评论 1 条", reason)

        status2, reason2, msg2 = service.evaluate_task_outcome(
            {},
            login_expired=True,
            platform="xiaohongshu",
        )
        self.assertEqual(status2, "login_expired")
        self.assertIn("小红书", reason2)
        self.assertIn("小红书", msg2)

    def test_wait_manual_verification_returns_false_when_page_closed(self):
        with db.session() as conn:
            t = service.create_task(conn, {"mode": "real", "platform": "xiaohongshu", "keywords": ["湖南单招"]})
            tid = t["id"]

        class ClosedPage:
            def is_closed(self) -> bool:
                return True

            def wait_for_timeout(self, _ms: int) -> None:
                raise RuntimeError("Target page closed")

        ok = xhs_collector._wait_manual_verification(ClosedPage(), tid, {}, wait_seconds=5)
        self.assertFalse(ok)

    def test_task_manager_platform_isolation_and_xhs_restart(self):
        from app.server import TaskManager

        with db.session() as conn:
            dy = service.create_task(conn, {"mode": "real", "platform": "douyin", "keywords": ["湖南单招"]})
            service.update_task(conn, dy["id"], status="running")
            self.assertEqual(TaskManager._find_active_real_task(conn, "douyin"), dy["id"])
            self.assertIsNone(TaskManager._find_active_real_task(conn, "xiaohongshu"))
            # Cleanup active task so subsequent tests stay isolated
            service.update_task(conn, dy["id"], status="stopped", finished=True)

    def test_dm_status_manual_bulk_filter_export_and_douyin_profile_check(self):
        from collector import douyin_collector

        # 1. _detect_profile_dm_hint: private account & button presence
        st_priv, note_priv = douyin_collector._detect_profile_dm_hint(
            None, {"action": "fail", "result_code": "private"}
        )
        self.assertEqual(st_priv, "restricted")
        self.assertIn("私密账号", note_priv)

        class FakeProfilePage:
            def __init__(self, res: dict) -> None:
                self._res = res

            def evaluate(self, _script: str) -> dict:
                return self._res

        st_open, _ = douyin_collector._detect_profile_dm_hint(
            FakeProfilePage({"hasDm": True, "hasFollow": True}),
            {"action": "resolved", "result_code": "ok"},
        )
        self.assertEqual(st_open, "open")

        st_no_dm, _ = douyin_collector._detect_profile_dm_hint(
            FakeProfilePage({"hasDm": False, "hasFollow": True}),
            {"action": "resolved", "result_code": "ok"},
        )
        self.assertEqual(st_no_dm, "restricted")

        # 2. DB + service: auto profile_check updates unknown, manual marking overrides & is protected
        with db.session() as conn:
            service.ingest_records(
                conn,
                [
                    {
                        "platform": "douyin",
                        "data_mode": "real",
                        "sec_uid": "MS4wLjABAAAA_dm_test_001",
                        "nickname": "私信测试抖音",
                        "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_dm_test_001",
                        "ip_location": "湖南",
                        "keyword": "湖南单招",
                        "text": "2027湖南单招怎么报",
                        "comment_published_at": "2026-12-23T10:00:00+00:00",
                    },
                    {
                        "platform": "xiaohongshu",
                        "data_mode": "real",
                        "platform_user_id": "xhs_dm_test_002",
                        "nickname": "私信测试小红书",
                        "profile_url": "https://www.rednote.com/user/profile/xhs_dm_test_002",
                        "ip_location": "湖南",
                        "keyword": "湖南单招",
                        "text": "2027湖南单招保底学校",
                        "comment_published_at": "2026-12-23T10:00:00+00:00",
                    },
                ],
            )
            dy_row = conn.execute("SELECT id FROM leads WHERE nickname = '私信测试抖音'").fetchone()
            xhs_row = conn.execute("SELECT id FROM leads WHERE nickname = '私信测试小红书'").fetchone()
            dy_id, xhs_id = int(dy_row["id"]), int(xhs_row["id"])

            # 自动检测写入 restricted
            service.apply_identity_lookup_result(
                conn,
                dy_id,
                error="私密账号",
                result_code="private",
                dm_status="restricted",
                dm_status_note="私密账号，需互关后私信",
            )
            dy_detail = service.get_lead(conn, dy_id)
            self.assertEqual(dy_detail["dm_status"], "restricted")
            self.assertEqual(dy_detail["dm_status_source"], "profile_check")

            # 筛选排除关私信 & CSV/Excel 导出
            filtered = service.list_leads(conn, hide_dm_restricted="1")
            filtered_ids = {int(it["id"]) for it in filtered["items"]}
            self.assertNotIn(dy_id, filtered_ids)
            self.assertIn(xhs_id, filtered_ids)

            only_restricted = service.list_leads(conn, dm_status="restricted")
            self.assertIn(dy_id, {int(it["id"]) for it in only_restricted["items"]})

            csv_text = service.export_leads_csv(conn, hide_dm_restricted="1", mark_exported="0")
            self.assertIn("私信状态", csv_text)
            self.assertNotIn("私信测试抖音", csv_text)
            self.assertIn("私信测试小红书", csv_text)

            # 人工改回 open 后，再次自动检测不得覆盖人工标记
            service.update_lead(conn, dy_id, {"dm_status": "open"})
            service.apply_identity_lookup_result(
                conn,
                dy_id,
                error="私密账号",
                result_code="private",
                dm_status="restricted",
                dm_status_note="私密账号，需互关后私信",
            )
            dy_after = service.get_lead(conn, dy_id)
            self.assertEqual(dy_after["dm_status"], "open")
            self.assertEqual(dy_after["dm_status_source"], "manual")

            # 批量标记关私信
            res_bulk = service.bulk_leads(conn, [xhs_id], "dm_status", "restricted")
            self.assertEqual(res_bulk["affected"], 1)
            self.assertEqual(service.get_lead(conn, xhs_id)["dm_status"], "restricted")

            # identity_progress 仅统计抖音线索，不计入小红书
            prog = service.identity_progress(conn, scope="all")
            self.assertEqual(prog["summary"]["total"], 1)

            # 批量补全预览仅纳入抖音线索并透传 hide_dm_restricted（dy_id 因私密结果被自动跳过）
            pv_all = service.preview_identity_batch(conn, {"scope_type": "filters", "filters": {}})
            self.assertEqual(pv_all["total_candidates"], 1)
            self.assertEqual(pv_all["skipped"], 1)
            # 标为 restricted 后，hide_dm_restricted=1 应将其从批量补全候选中排除
            service.update_lead(conn, dy_id, {"dm_status": "restricted"})
            pv_filtered = service.preview_identity_batch(
                conn, {"scope_type": "filters", "filters": {"hide_dm_restricted": "1"}}
            )
            self.assertEqual(pv_filtered["total_candidates"], 0)

    def test_watchlist_payload_aliases_and_xhs_recent_and_province_prefilter(self):
        # 1. 外省笔记标题预过滤
        self.assertEqual(
            xhs_collector._other_province_in_note_title("2027江西单招院校推荐", "湖南", True),
            "江西",
        )
        self.assertIsNone(
            xhs_collector._other_province_in_note_title("湖南长沙单招vs广东对比", "湖南", True),
        )
        self.assertIsNone(
            xhs_collector._other_province_in_note_title("2027江西单招院校推荐", "湖南", False),
        )

        # 2. _recent_scanned_note_ids 包含近期 0 评论小红书任务的 succeeded_video_ids
        with db.session() as conn:
            t = service.create_task(conn, {"mode": "real", "platform": "xiaohongshu", "keywords": ["湖南单招"]})
            service.update_task(
                conn,
                t["id"],
                status="completed",
                finished=True,
                stats={"succeeded_video_ids": ["zero_comment_note_abc123"]},
            )
            recent = xhs_collector._recent_scanned_note_ids(conn, 24)
            self.assertIn("zero_comment_note_abc123", recent)

            # 3. 常盯视频回扫兼容 max_comments_per_video 与属地强约束（全局开启时不放开跨省，全局关闭时尊重任务设置）
            service.add_watched_videos(conn, ["https://www.douyin.com/video/7712345678901234567"], label="测试常盯")
            payload_locked = service.build_watchlist_task_payload(
                conn,
                {"max_comments_per_video": 35, "only_target_province": False},
            )
            self.assertEqual(payload_locked["config"]["max_comments"], 35)
            self.assertTrue(payload_locked["config"]["only_target_province"])
            self.assertEqual(payload_locked["config"]["target_province"], "湖南")

            service.save_settings(conn, {"only_target_province": False})
            payload_open = service.build_watchlist_task_payload(
                conn,
                {"max_comments_per_video": 35, "only_target_province": False},
            )
            self.assertEqual(payload_open["config"]["max_comments"], 35)
            self.assertFalse(payload_open["config"]["only_target_province"])
            service.save_settings(conn, {"only_target_province": True})

    def test_material_seller_detection_vs_real_student_questions(self):
        from app import scoring, scoring_v4

        seller_texts = [
            "有资料，电子档的可以打印",
            "我有单招历年真题资料，需要的私我发你",
            "免费发2027湖南单招考纲和题库，资料找我拿",
        ]
        student_texts = [
            "请问有2027湖南单招复习资料吗？我中专平时220分",
            "求单招真题电子版，准备明年报株洲科技职业学院",
            "哪里可以买单招复习资料，文化课底子弱怎么备考？",
        ]
        settings = {"target_year": 2027, "province": "湖南"}
        for txt in seller_texts:
            self.assertIsNotNone(scoring.MARKETING_RE.search(txt), f"seller not caught: {txt}")
            res_v3 = scoring.score_lead(
                [{"text": txt, "author_region": "湖南", "nickname": "普通昵称"}],
                settings=settings,
            )
            self.assertTrue(res_v3["is_creator"], f"seller should be marked creator in v3: {txt}")
            res_v4 = scoring_v4.score_lead_v4(
                [{"text": txt, "author_region": "湖南", "nickname": "普通昵称"}],
                settings=settings,
            )
            self.assertEqual(res_v4["grade"], "C", f"seller should be C in v4: {txt}")
            self.assertLessEqual(res_v4["score"], 20, f"seller score should be suppressed in v4: {txt}")
        for txt in student_texts:
            self.assertIsNone(scoring.MARKETING_RE.search(txt), f"student falsely flagged: {txt}")

    def test_xhs_watchlist_and_url_edition_adaptation(self):
        with db.session() as conn:
            res = service.add_watched_videos(
                conn,
                ["https://www.rednote.com/explore/6af6c8ef000000002501e386"],
                label="株科问答热帖",
                platform="xiaohongshu",
            )
            self.assertEqual(res["added"], 1)
            xhs_items = service.list_watched_videos(conn, platform="xiaohongshu")
            self.assertTrue(any(i["video_id"] == "6af6c8ef000000002501e386" for i in xhs_items))
            dy_items = service.list_watched_videos(conn, platform="douyin")
            self.assertFalse(any(i["video_id"] == "6af6c8ef000000002501e386" for i in dy_items))

            payload = service.build_watchlist_task_payload(
                conn,
                {"platform": "xiaohongshu", "xhs_site_edition": "global", "max_comments_per_video": 25},
            )
            self.assertEqual(payload["config"]["platform"], "xiaohongshu")
            self.assertEqual(payload["config"]["xhs_site_edition"], "global")
            self.assertEqual(payload["config"]["max_comments"], 25)
            self.assertEqual(payload["target_videos"][0]["video_id"], "6af6c8ef000000002501e386")

            updated = service.mark_watched_video_scanned(
                conn, video_id="6af6c8ef000000002501e386", platform="xiaohongshu"
            )
            self.assertEqual(updated, 1)

            # 导出按当前站点版本自动适配小红书域名
            self.assertEqual(
                service._adapt_xhs_url("https://www.xiaohongshu.com/user/profile/abc123", "global"),
                "https://www.rednote.com/user/profile/abc123",
            )
            self.assertEqual(
                service._adapt_xhs_url("https://www.rednote.com/explore/6af6c8ef000000002501e386", "cn"),
                "https://www.xiaohongshu.com/explore/6af6c8ef000000002501e386",
            )

    def test_douyin_mid_run_login_prompt_auto_recovers(self):
        from collector import douyin_collector

        with db.session() as conn:
            t = service.create_task(
                conn,
                {
                    "mode": "real",
                    "platform": "douyin",
                    "keywords": ["湖南单招"],
                    "config": {"wait_captcha": True, "login_wait_seconds": 10},
                },
            )
            settings = db.get_settings(conn)

        collector = douyin_collector.DouyinCollector(t, settings)
        collector.login_wait_seconds = 10

        class FakeLocator:
            def __init__(self, text: str) -> None:
                self._text = text

            def inner_text(self, timeout: int = 1200) -> str:
                return self._text

        class FakeRecoverPage:
            def __init__(self) -> None:
                self.url = "https://www.douyin.com/search/test"
                self.step = 0
                self.reloaded: list[str] = []

            def is_closed(self) -> bool:
                return False

            def bring_to_front(self) -> None:
                pass

            def wait_for_timeout(self, _ms: int) -> None:
                self.step += 1

            def goto(self, url: str, **_kw) -> None:
                self.reloaded.append(url)

            def locator(self, _sel: str) -> FakeLocator:
                # 首次检测有扫码登录提示，等待一次后恢复正常页面内容
                if self.step == 0:
                    return FakeLocator("扫码登录 登录后免费畅享")
                return FakeLocator("正常搜索结果 " * 50)

        page = FakeRecoverPage()
        recovered = collector._guard_login_prompt(page, "搜索页", reload_url="https://www.douyin.com/search/test")
        self.assertTrue(recovered)
        self.assertEqual(collector._login_expired_reason, "")
        self.assertEqual(page.reloaded, ["https://www.douyin.com/search/test"])

        # 超时仍未登录应抛出 LoginExpiredError
        class FakeStuckPage(FakeRecoverPage):
            def locator(self, _sel: str) -> FakeLocator:
                return FakeLocator("扫码登录 登录后免费畅享")

        collector.login_wait_seconds = 1
        with self.assertRaises(douyin_collector.LoginExpiredError):
            collector._guard_login_prompt(FakeStuckPage(), "搜索页")


if __name__ == "__main__":
    unittest.main(verbosity=2)
