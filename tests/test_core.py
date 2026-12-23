from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from pathlib import Path

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-test.db")

from app import db, service  # noqa: E402
from app.demo import seed_demo  # noqa: E402
from app.scoring import detect_region, extract_contacts, region_matches_province, score_lead  # noqa: E402


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        db.init_db()
        with db.session() as conn:
            conn.executescript(
                "DELETE FROM lead_annotations; DELETE FROM evidences; DELETE FROM leads; DELETE FROM tasks; "
                "DELETE FROM keywords; DELETE FROM settings;"
            )
        db.init_db()
        self.settings = db.default_settings()

    def test_high_intent_comment_is_grade_a(self) -> None:
        result = score_lead(
            [{"text": "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "author_region": "", "nickname": "小A"}],
            self.settings,
        )
        self.assertEqual(result["grade"], "A")
        self.assertGreaterEqual(result["score"], 50)
        labels = [item["label"] for item in result["signals"]]
        self.assertIn("明年/目标年份", labels)
        self.assertIn("明确报考意向", labels)
        self.assertIn("报名/择校提问", labels)

    def test_marketing_and_creator_comments_are_downranked(self) -> None:
        result = score_lead(
            [{"text": "湖南单招保过，内部名额有限，欢迎咨询，招代理", "author_region": "湖南", "nickname": "某招生老师"}],
            self.settings,
            is_creator=True,
        )
        self.assertLess(result["score"], 16)
        self.assertEqual(result["grade"], "C")
        negatives = [item["label"] for item in result["signals"] if item["kind"] == "negative"]
        self.assertTrue(any("营销" in label for label in negatives))
        self.assertTrue(any("创作者" in label for label in negatives))

    def test_real_world_shorthand_and_syllabus_request(self) -> None:
        shorthand = score_lead(
            [{"text": "27单招", "author_region": "湖南", "nickname": "同学A"}], self.settings
        )
        self.assertEqual(shorthand["grade"], "B")
        self.assertIn("明年/目标年份", [s["label"] for s in shorthand["signals"]])
        with_syllabus = score_lead(
            [{"text": "27单招 求考纲", "author_region": "湖南", "nickname": "同学B"}], self.settings
        )
        self.assertEqual(with_syllabus["grade"], "A")
        labels = [s["label"] for s in with_syllabus["signals"]]
        self.assertIn("报名/择校提问", labels)
        ask_time = score_lead(
            [{"text": "什么时候报考？", "author_region": "湖南", "nickname": "同学C"}], self.settings
        )
        self.assertEqual(ask_time["grade"], "B")

    def test_detailed_classification_persona_need_year_and_tags(self) -> None:
        cases = [
            (
                "家长：孩子中专明年毕业，想走明年的单招，湖南有哪些学校推荐？",
                "家长", "院校选择", "2027届",
            ),
            ("中专毕业两年了还可以走单招吗，想提升学历", "中职往届/社会考生", "报名政策", "未提及"),
            ("我是职高的，想参加2027单招，求复习资料", "中职在校/应届", "备考资料", "2027届"),
            ("高三成绩不理想，想准备明年的单招，长沙有什么好的大专", "普高生", "院校选择", "2027届"),
            ("27单招 求考纲", "未识别", "备考资料", "2027届"),
            ("27单招", "未识别", "意向表达", "2027届"),
            ("求推荐靠谱的单招培训机构，长沙的，想报班", "未识别", "培训报班", "未提及"),
            ("单招和高考哪个好，湖南的，成绩一般", "未识别", "意向表达", "未提及"),
            ("2028届，现在想了解单招会不会太早", "未识别", "意向表达", "其他年份"),
        ]
        for text, persona, need, year_tag in cases:
            with self.subTest(text=text):
                result = score_lead(
                    [{"text": text, "author_region": "湖南", "nickname": "测试用户"}], self.settings
                )
                self.assertEqual(result["persona"], persona)
                self.assertEqual(result["need_type"], need)
                self.assertEqual(result["year_tag"], year_tag)
                self.assertIn(need, result["tags"])
                self.assertTrue(result["advice"])

    def test_creator_tag_is_added_to_classification_tags(self) -> None:
        result = score_lead(
            [{"text": "我是单招培训老师，27届备考资料可以私信我", "author_region": "湖南", "nickname": "阿凯学长"}],
            self.settings, is_creator=True,
        )
        self.assertIn("创作者/机构号", result["tags"])
        self.assertEqual(result["persona"], "未识别")

    def test_contact_extraction(self) -> None:
        contacts = extract_contacts("想了解单招，电话 138-0000-0000，微信：demo_hn_01，QQ 12345678")
        self.assertEqual(contacts["phones"], ["13800000000"])
        self.assertEqual(contacts["wechat"], ["demo_hn_01"])
        self.assertEqual(contacts["qq"], ["12345678"])

    def test_region_detection_prefers_text_then_author_region(self) -> None:
        region, source, bonus = detect_region("想报长沙的大专", "", "湖南")
        self.assertEqual(region, "湖南·长沙")
        self.assertEqual(source, "text")
        self.assertEqual(bonus, 12)
        region, source, bonus = detect_region("单招怎么报名", "IP属地：湖南", "湖南")
        self.assertEqual(region, "湖南")
        self.assertEqual(source, "author_region")
        self.assertEqual(bonus, 6)
        region, source, bonus = detect_region("单招怎么报名", "湖北", "湖南")
        self.assertEqual(region, "湖北")
        self.assertEqual(bonus, 0)

    def test_ingest_deduplicates_and_merges_evidence(self) -> None:
        with db.session() as conn:
            first = service.ingest_records(conn, [{
                "text": "明年想走单招，想了解湖南有哪些学校", "nickname": "测试同学",
                "author_id": "u_test_001", "author_region": "湖南", "keyword": "湖南单招", "video_id": "v1",
            }])
            self.assertEqual(first["new_leads"], 1)
            self.assertEqual(first["new_evidence"], 1)
            second = service.ingest_records(conn, [{
                "text": "补充一下，微信 demo_test_01，求推荐公办大专", "nickname": "测试同学",
                "author_id": "u_test_001", "author_region": "湖南", "keyword": "湖南单招学校", "video_id": "v2",
            }])
            self.assertEqual(second["new_leads"], 0)
            self.assertEqual(second["updated_leads"], 1)
            third = service.ingest_records(conn, [{
                "text": "补充一下，微信 demo_test_01，求推荐公办大专", "nickname": "测试同学",
                "author_id": "u_test_001", "author_region": "湖南", "keyword": "湖南单招学校", "video_id": "v2",
            }])
            self.assertEqual(third["skipped"], 1)
            listing = service.list_leads(conn)
            self.assertEqual(listing["total"], 1)
            lead = listing["items"][0]
            self.assertEqual(lead["evidence_count"], 2)
            self.assertEqual(lead["contact"]["wechat"], ["demo_test_01"])
            self.assertTrue(lead["has_contact"])
            self.assertIn("留有联系方式", [item["label"] for item in lead["signals"]])

    def test_different_platform_ids_are_kept_separate(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "湖南单招怎么报名", "nickname": "同名同学", "author_id": "id_a", "author_region": "湖南"},
                {"text": "湖南单招怎么报名", "nickname": "同名同学", "author_id": "id_b", "author_region": "湖南"},
            ])
            self.assertEqual(service.list_leads(conn)["total"], 2)

    def test_settings_change_rescores_existing_leads(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [{
                "text": "27届想参加单招，湖南有哪些学校推荐", "nickname": "届别测试",
                "author_id": "u_year_001", "author_region": "湖南",
            }])
            before = service.list_leads(conn)["items"][0]
            self.assertIn("明年/目标年份", [s["label"] for s in before["signals"]])
            service.save_settings(conn, {"target_year": 2028})
            after = service.list_leads(conn)["items"][0]
            self.assertNotIn("明年/目标年份", [s["label"] for s in after["signals"]])
            self.assertLess(after["score"], before["score"])

    def test_settings_validation(self) -> None:
        with db.session() as conn:
            with self.assertRaises(service.ServiceError):
                service.save_settings(conn, {"grade_a": 10, "grade_b": 20})
            with self.assertRaises(service.ServiceError):
                service.save_settings(conn, {"delay_min": 5, "delay_max": 2})
            with self.assertRaises(service.ServiceError):
                service.save_settings(conn, {"province": "不存在省"})

    def test_keyword_crud_and_suggestions(self) -> None:
        with db.session() as conn:
            initial = len(service.list_keywords(conn))
            item = service.add_keyword(conn, "湖南单招面试", 1, "面试环节")
            self.assertEqual(item["keyword"], "湖南单招面试")
            self.assertEqual(len(service.list_keywords(conn)), initial + 1)
            service.update_keyword(conn, item["id"], {"enabled": False, "priority": 3})
            updated = [row for row in service.list_keywords(conn) if row["id"] == item["id"]][0]
            self.assertFalse(updated["enabled"])
            self.assertEqual(updated["priority"], 3)
            with self.assertRaises(service.ServiceError):
                service.add_keyword(conn, "湖南单招面试")
            service.delete_keyword(conn, item["id"])
            self.assertEqual(len(service.list_keywords(conn)), initial)
            suggestions = [row["keyword"] for row in service.keyword_suggestions(conn)]
            self.assertIn("湖南单招报名时间", suggestions)

    def test_demo_seed_and_csv_export(self) -> None:
        with db.session() as conn:
            seeded = seed_demo(conn)
            self.assertEqual(seeded["stats"]["new_leads"], 40)
            overview = service.overview(conn)
            self.assertEqual(overview["kpis"]["total"], 40)
            self.assertEqual(overview["kpis"]["demo"], 40)
            self.assertEqual(overview["kpis"]["real"], 0)
            self.assertGreater(overview["kpis"]["grade_a"], 10)
            self.assertTrue(overview["personas"])
            self.assertTrue(overview["needs"])
            self.assertTrue(overview["years"])
            self.assertTrue(any(item["name"] == "2027届" for item in overview["years"]))
            demo_rows = service.list_leads(conn, data_mode="demo", page_size=100)["items"]
            self.assertTrue(all(row["data_mode"] == "demo" for row in demo_rows))
            self.assertTrue(all(not item["video_url"] for row in demo_rows
                                for item in service.get_lead(conn, row["id"])["evidences"]))
            csv_text = service.export_leads_csv(conn)
            rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
            self.assertEqual(rows[0][:4], ["意向等级", "昵称", "抖音号", "主页链接"])
            self.assertEqual(len(rows), 41)
            self.assertIn("演示数据", rows[-1])
            deleted = service.delete_demo_data(conn)
            self.assertEqual(deleted["deleted_leads"], 40)
            self.assertEqual(service.list_leads(conn)["total"], 0)

    def test_stage1_dedup_prefers_stable_id_and_avoids_same_name_merge(self) -> None:
        with db.session() as conn:
            service.save_settings(conn, {"only_target_province": False})
            # 缺失 author_id 与 profile_url 时，同名用户不同评论不误合并；完全重复的评论仍去重
            res1 = service.ingest_records(conn, [
                {"text": "想了解湖南单招", "nickname": "没有ID", "author_region": "湖南", "video_id": "v1"},
                {"text": "什么时候报名", "nickname": "没有ID", "author_region": "湖南", "video_id": "v2"},
                {"text": "什么时候报名", "nickname": "没有ID", "author_region": "湖南", "video_id": "v2"},
            ])
            self.assertEqual(res1["new_leads"], 2)
            self.assertEqual(res1["skipped"], 1)
            self.assertEqual(service.list_leads(conn)["total"], 2)

            # 存在稳定 sec_uid 时，即便昵称变更也精准合并，并保存评论 ID 与发布时间，区分三个时间戳
            res2 = service.ingest_records(conn, [
                {
                    "text": "27单招求考纲", "nickname": "原昵称", "sec_uid": "MS4w_stable_1",
                    "author_region": "湖南", "video_id": "v10", "cid": "cid_9001",
                    "create_time": 1766000000, "captured_at": "2026-12-20T08:00:00+00:00",
                },
                {
                    "text": "请问长沙民政多少分", "nickname": "改名后昵称", "sec_uid": "MS4w_stable_1",
                    "author_region": "湖南", "video_id": "v11", "cid": "cid_9002",
                    "create_time": 1766100000, "captured_at": "2026-12-21T09:00:00+00:00",
                },
            ])
            self.assertEqual(res2["new_leads"], 1)
            self.assertEqual(res2["updated_leads"], 1)
            stable = [i for i in service.list_leads(conn)["items"] if i["platform_user_id"] == "MS4w_stable_1"][0]
            self.assertEqual(stable["first_seen"], "2026-12-20T08:00:00+00:00")
            self.assertEqual(stable["last_collected_at"], "2026-12-21T09:00:00+00:00")
            self.assertNotEqual(stable["last_active_at"], stable["last_collected_at"])
            detail = service.get_lead(conn, stable["id"])
            cids = {e["platform_comment_id"] for e in detail["evidences"]}
            self.assertEqual(cids, {"cid_9001", "cid_9002"})
            self.assertTrue(all(e["comment_published_at"] for e in detail["evidences"]))

    def test_region_matching_requires_target_province(self) -> None:
        self.assertTrue(region_matches_province("湖南", "湖南"))
        self.assertTrue(region_matches_province("湖南·长沙", "湖南"))
        self.assertTrue(region_matches_province("IP属地：湖南", "湖南"))
        self.assertTrue(region_matches_province("长沙", "湖南"))
        self.assertFalse(region_matches_province("湖北", "湖南"))
        self.assertFalse(region_matches_province("", "湖南"))

    def test_only_target_province_filters_real_records_and_overview(self) -> None:
        with db.session() as conn:
            result = service.ingest_records(conn, [
                {"text": "27单招求考纲", "nickname": "湖南同学", "author_id": "hn_1", "author_region": "湖南"},
                {"text": "27单招求考纲", "nickname": "广东同学", "author_id": "gd_1", "author_region": "广东"},
                {"text": "27单招求考纲", "nickname": "属地未知", "author_id": "unknown_1", "author_region": ""},
                {"text": "27单招求考纲", "nickname": "演示外省", "author_id": "demo_1", "author_region": "广东", "data_mode": "demo"},
            ])
            self.assertEqual(result["received"], 4)
            self.assertEqual(result["new_leads"], 2)
            self.assertEqual(result["filtered_region"], 2)
            listing = service.list_leads(conn)
            self.assertEqual(listing["total"], 2)
            self.assertEqual({item["nickname"] for item in listing["items"]}, {"湖南同学", "演示外省"})
            overview = service.overview(conn)
            self.assertEqual(overview["kpis"]["real"], 1)
            self.assertEqual(overview["kpis"]["demo"], 1)
            self.assertEqual(overview["kpis"]["excluded_region"], 0)
            csv_text = service.export_leads_csv(conn)
            self.assertIn("湖南同学", csv_text)
            self.assertNotIn("广东同学", csv_text)

            service.save_settings(conn, {"only_target_province": False})
            offline = service.ingest_records(conn, [
                {"text": "27单招求考纲", "nickname": "广东同学", "author_id": "gd_1", "author_region": "广东"},
            ])
            self.assertEqual(offline["new_leads"], 1)
            self.assertEqual(offline["filtered_region"], 0)
            overview = service.overview(conn)
            self.assertEqual(overview["kpis"]["real"], 2)
            self.assertEqual(overview["kpis"]["excluded_region"], 0)
            self.assertIn("广东同学", service.export_leads_csv(conn))

            # 重新开启限制：历史入库的外省线索不删除，但列表、统计和导出都隐藏。
            service.save_settings(conn, {"only_target_province": True})
            overview = service.overview(conn)
            self.assertEqual(overview["kpis"]["real"], 1)
            self.assertEqual(overview["kpis"]["excluded_region"], 1)
            listing = service.list_leads(conn)
            self.assertEqual(listing["total"], 2)
            self.assertNotIn("广东同学", {item["nickname"] for item in listing["items"]})
            self.assertNotIn("广东同学", service.export_leads_csv(conn))

    def test_only_target_province_default_is_enabled(self) -> None:
        self.assertTrue(self.settings["only_target_province"])

    def test_only_one_real_task_can_be_active(self) -> None:
        with db.session() as conn:
            first = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招"]})
            self.assertEqual(first["status"], "queued")
            with self.assertRaises(service.ServiceError):
                service.create_task(conn, {"mode": "real", "keywords": ["长沙单招"]})
            # 演示任务不受真实采集单任务限制。
            demo = service.create_task(conn, {"mode": "demo", "keywords": ["单招"]})
            self.assertEqual(demo["mode"], "demo")

    def test_p0_platform_user_id_saved_and_backfilled(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "27单招求考纲", "nickname": "同学甲", "author_id": "MS4wLjABAAAA_u1", "author_region": "湖南"},
                {"text": "27单招求考纲", "nickname": "无ID同学", "author_region": "湖南"},
            ])
            leads = {item["nickname"]: item for item in service.list_leads(conn)["items"]}
            self.assertEqual(leads["同学甲"]["platform_user_id"], "MS4wLjABAAAA_u1")
            self.assertEqual(leads["无ID同学"]["platform_user_id"], "")
            # 模拟历史旧库缺失 platform_user_id，验证 init_db 迁移可自动回填
            conn.execute("UPDATE leads SET platform_user_id = '' WHERE nickname = '同学甲'")
        db.init_db()
        with db.session() as conn:
            row = conn.execute("SELECT platform_user_id FROM leads WHERE nickname = '同学甲'").fetchone()
            self.assertEqual(row["platform_user_id"], "MS4wLjABAAAA_u1")
            row_no_id = conn.execute("SELECT platform_user_id FROM leads WHERE nickname = '无ID同学'").fetchone()
            self.assertEqual(row_no_id["platform_user_id"], "")

    def test_p0_refresh_unclassified_does_not_repeat_on_empty_tags(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "路过看看", "nickname": "普通路人", "author_id": "u_plain_1", "author_region": "湖南"},
            ])
            # 当前已是最新 scoring_version，不会反复重算空标签线索
            self.assertEqual(service.refresh_unclassified(conn), 0)
            # 模拟旧版 scoring_version 触发一次升级重算，第二次应返回 0
            db.set_meta(conn, "scoring_version", 1)
            self.assertEqual(service.refresh_unclassified(conn), 1)
            self.assertEqual(service.refresh_unclassified(conn), 0)

    def test_p0_create_task_allows_500_comments_and_new_options(self) -> None:
        with db.session() as conn:
            task = service.create_task(conn, {
                "mode": "demo",
                "keywords": ["湖南单招"],
                "config": {
                    "max_videos": 250,
                    "max_comments": 500,
                    "sort_type": "2",
                    "publish_time": "7",
                    "skip_recent_hours": 12,
                    "include_replies": False,
                },
            })
            self.assertEqual(task["config"]["max_videos"], 200)
            self.assertEqual(task["config"]["max_comments"], 500)
            self.assertEqual(task["config"]["sort_type"], "2")
            self.assertEqual(task["config"]["publish_time"], "7")
            self.assertEqual(task["config"]["skip_recent_hours"], 12)
            self.assertFalse(task["config"]["include_replies"])

    def test_p0_list_keywords_respects_province_scope(self) -> None:
        with db.session() as conn:
            service.save_settings(conn, {"only_target_province": False})
            service.ingest_records(conn, [
                {"text": "27单招求考纲", "nickname": "湖南同学", "author_id": "kw_hn", "author_region": "湖南", "keyword": "湖南单招"},
                {"text": "27单招求考纲", "nickname": "广东同学", "author_id": "kw_gd", "author_region": "广东", "keyword": "湖南单招"},
            ])
            all_kw = {k["keyword"]: k for k in service.list_keywords(conn)}["湖南单招"]
            self.assertEqual(all_kw["evidence_count"], 2)
            self.assertEqual(all_kw["qualified_count"], 2)
            service.save_settings(conn, {"only_target_province": True})
            scoped_kw = {k["keyword"]: k for k in service.list_keywords(conn)}["湖南单招"]
            self.assertEqual(scoped_kw["evidence_count"], 1)
            self.assertEqual(scoped_kw["qualified_count"], 1)

    def test_p0_cleanup_expired_leads(self) -> None:
        with db.session() as conn:
            old_ts = "2020-01-01T00:00:00+00:00"
            service.ingest_records(conn, [
                {"text": "666", "nickname": "过期水评", "author_id": "exp_c1", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "666", "nickname": "过期有备注", "author_id": "exp_c2", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "27单招求考纲，湖南有哪些公办学校", "nickname": "过期A类", "author_id": "exp_a1", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "666", "nickname": "近期水评", "author_id": "new_c1", "author_region": "湖南"},
            ])
            leads = {item["nickname"]: item for item in service.list_leads(conn)["items"]}
            service.update_lead(conn, leads["过期有备注"]["id"], {"note": "保留观察"})
            preview = service.cleanup_expired_leads(conn, dry_run=True)
            self.assertEqual(preview["count"], 1)
            result = service.cleanup_expired_leads(conn, dry_run=False)
            self.assertEqual(result["deleted"], 1)
            remaining = {item["nickname"] for item in service.list_leads(conn)["items"]}
            self.assertEqual(remaining, {"过期有备注", "过期A类", "近期水评"})

    def test_p1_hunan_real_world_samples_and_filters(self) -> None:
        samples = [
            ("A类，湖南石油化工职业技术学院，学考253", "普高生", "院校选择", ("A", "B")),
            ("张家界航空这个学校怎么样，B类考生", "中职在校/应届", "院校选择", ("A", "B")),
            ("老师我们女孩读的职高，航空专业，走单招，有公立学校推荐吗", "家长", "院校选择", ("A",)),
            ("湖南铁道呢", "未识别", "院校选择", ("A", "B")),
            ("长沙民政呢", "未识别", "院校选择", ("A", "B")),
            ("今年中专毕业生，前不久的单招没考上，怎么考全日制大专啊？", "中职往届/社会考生", "报名政策", ("A", "B")),
        ]
        for text, expected_persona, expected_need, allowed_grades in samples:
            with self.subTest(text=text):
                res = score_lead([{"text": text, "author_region": "湖南", "nickname": "真实考生"}], self.settings)
                self.assertEqual(res["persona"], expected_persona)
                self.assertEqual(res["need_type"], expected_need)
                self.assertIn(res["grade"], allowed_grades)
                self.assertFalse(res["is_noise"])

        # 资料/规划口令 vs 纯水评
        for token in ("规划表", "规则表"):
            res = score_lead([{"text": token, "author_region": "湖南", "nickname": "领资料同学"}], self.settings)
            self.assertEqual(res["need_type"], "备考资料")
            self.assertFalse(res["is_noise"])
        for noise in ("666", "[宕机]", "8888"):
            res = score_lead([{"text": noise, "author_region": "湖南", "nickname": "水评同学"}], self.settings)
            self.assertTrue(res["is_noise"])
            self.assertEqual(res["grade"], "C")
            self.assertIn("纯互动/水评", res["tags"])

        # 群聊广告与负向劝退降至 C 类
        spam = score_lead(
            [{"text": "[群聊] 石油化工酥酥27届单招资料分享👗", "author_region": "湖南", "nickname": "酥酥"}],
            self.settings,
        )
        self.assertEqual(spam["grade"], "C")
        self.assertIn("疑似营销", spam["tags"])

        neg = score_lead(
            [{"text": "后悔走单招了，别走单招，早大专毕业了", "author_region": "湖南", "nickname": "往届老生"}],
            self.settings,
        )
        self.assertEqual(neg["grade"], "C")
        self.assertTrue(any("劝退" in s["label"] for s in neg["signals"]))

    def test_p1_video_context_year_boost_ignores_noise(self) -> None:
        question = score_lead(
            [{"text": "怎么单招", "author_region": "湖南", "nickname": "提问同学", "video_title": "2027湖南单招全流程讲解"}],
            self.settings,
        )
        self.assertEqual(question["year_tag"], "2027届")
        self.assertIn("视频语境·2027届", question["tags"])
        self.assertIn(question["grade"], ("A", "B"))

        noise = score_lead(
            [{"text": "666", "author_region": "湖南", "nickname": "纯水评", "video_title": "2027湖南单招全流程讲解"}],
            self.settings,
        )
        self.assertTrue(noise["is_noise"])
        self.assertEqual(noise["year_tag"], "未提及")
        self.assertEqual(noise["grade"], "C")

    def test_p1_best_evidence_summary_and_scripts(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "A类，湖南石油化工职业技术学院，学考253",
                    "nickname": "多评论同学", "author_id": "multi_u1", "author_region": "湖南",
                    "video_id": "v1", "captured_at": "2026-12-20T10:00:00+00:00",
                },
                {
                    "text": "1111",
                    "nickname": "多评论同学", "author_id": "multi_u1", "author_region": "湖南",
                    "video_id": "v2", "captured_at": "2026-12-21T10:00:00+00:00",
                },
            ])
            listing = service.list_leads(conn)["items"]
            self.assertEqual(len(listing), 1)
            self.assertIn("湖南石油化工职业技术学院", listing[0]["latest_text"])
            detail = service.get_lead(conn, listing[0]["id"])
            self.assertEqual(len(detail["scripts"]), 2)
            self.assertIn("湖南石油化工职业技术学院", detail["scripts"][0]["text"])

    def test_stage1_region_separation_and_consistent_hunan_filtering(self) -> None:
        with db.session() as conn:
            service.save_settings(conn, {"only_target_province": False})
            service.ingest_records(conn, [
                {
                    "text": "我想报27届湖南单招，长沙民政职业技术学院怎么样？",
                    "nickname": "广东IP提湖南", "author_id": "reg_gd_1", "author_region": "广东", "keyword": "湖南单招",
                },
                {
                    "text": "湖北单招好考吗，三一职院怎么样？",
                    "nickname": "湖南IP提湖北", "author_id": "reg_hn_1", "author_region": "IP属地：湖南", "keyword": "湖南单招",
                },
            ])
            all_leads = {i["nickname"]: i for i in service.list_leads(conn)["items"]}
            self.assertEqual(all_leads["广东IP提湖南"]["ip_location"], "广东")
            self.assertEqual(all_leads["广东IP提湖南"]["mentioned_region"], "湖南·长沙")
            self.assertEqual(all_leads["广东IP提湖南"]["college_region"], "湖南")
            self.assertEqual(all_leads["湖南IP提湖北"]["ip_location"], "湖南")
            self.assertEqual(all_leads["湖南IP提湖北"]["mentioned_region"], "湖北")
            self.assertEqual(all_leads["湖南IP提湖北"]["college_region"], "湖南")

            # 开启仅保留湖南 IP：必须严格按真实 ip_location 过滤，列表、统计、关键词与导出完全一致
            service.save_settings(conn, {"only_target_province": True})
            listing = service.list_leads(conn)
            ov = service.overview(conn)
            csv_rows = list(csv.reader(io.StringIO(service.export_leads_csv(conn).lstrip("\ufeff"))))
            kw = {k["keyword"]: k for k in service.list_keywords(conn)}["湖南单招"]

            self.assertEqual(listing["total"], 1)
            self.assertEqual(listing["items"][0]["nickname"], "湖南IP提湖北")
            self.assertEqual(ov["kpis"]["total"], 1)
            self.assertEqual(ov["kpis"]["excluded_region"], 1)
            self.assertEqual(len(csv_rows) - 1, 1)
            self.assertIn("湖南IP提湖北", csv_rows[1])
            self.assertEqual(kw["evidence_count"], 1)

    def test_stage1_cleanup_protection_recycle_bin_and_restore(self) -> None:
        with db.session() as conn:
            old_ts = "2020-01-01T00:00:00+00:00"
            service.ingest_records(conn, [
                {"text": "666", "nickname": "可清理水评", "author_id": "cl_ok", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "666", "nickname": "有跟进历史", "author_id": "cl_log", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "666", "nickname": "有未来回访", "author_id": "cl_next", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "666", "nickname": "有人工备注", "author_id": "cl_note", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
                {"text": "666", "nickname": "有手补联系", "author_id": "cl_mc", "author_region": "湖南", "comment_published_at": old_ts, "captured_at": old_ts},
            ])
            leads = {i["nickname"]: i for i in service.list_leads(conn)["items"]}
            # 1) 有跟进历史（即便后来状态改回 new）
            service.update_lead(conn, leads["有跟进历史"]["id"], {"status": "contacted"})
            service.update_lead(conn, leads["有跟进历史"]["id"], {"status": "new"})
            # 2) 有未来回访计划
            service.update_lead(conn, leads["有未来回访"]["id"], {"next_follow_at": "2028-03-01"})
            # 3) 有备注
            service.update_lead(conn, leads["有人工备注"]["id"], {"note": "重要观察"})
            # 4) 有手补联系方式
            service.update_lead(conn, leads["有手补联系"]["id"], {"manual_contact": {"wechat": "wx_protect_1"}})

            preview = service.cleanup_expired_leads(conn, dry_run=True)
            self.assertEqual(preview["count"], 1)
            self.assertEqual(preview["protected_count"], 4)
            self.assertEqual(preview["sample"][0]["nickname"], "可清理水评")

            # 执行清理：移入回收站而非物理删除
            cleaned = service.cleanup_expired_leads(conn, dry_run=False)
            self.assertEqual(cleaned["moved_to_trash"], 1)
            self.assertEqual(service.list_leads(conn)["total"], 4)
            self.assertEqual(service.list_leads(conn, deleted=True)["total"], 1)
            self.assertEqual(service.overview(conn)["kpis"]["trash_count"], 1)

            # 恢复回收站线索
            trashed_id = leads["可清理水评"]["id"]
            restored = service.restore_leads(conn, [trashed_id])
            self.assertEqual(restored["affected"], 1)
            self.assertEqual(service.list_leads(conn)["total"], 5)
            self.assertEqual(service.list_leads(conn, deleted=True)["total"], 0)

            # 未移入回收站的活跃线索禁止 purge
            self.assertEqual(service.purge_leads(conn, [trashed_id])["affected"], 0)
            service.trash_leads(conn, [trashed_id])
            self.assertEqual(service.purge_leads(conn, [trashed_id])["affected"], 1)

    def test_stage1_complete_follow_logs_single_and_batch(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "27单招求考纲", "nickname": "日志甲", "author_id": "log_u1", "author_region": "湖南"},
                {"text": "27单招求考纲", "nickname": "日志乙", "author_id": "log_u2", "author_region": "湖南"},
            ])
            leads = {i["nickname"]: i for i in service.list_leads(conn)["items"]}
            id1, id2 = leads["日志甲"]["id"], leads["日志乙"]["id"]

            # 单条：状态变更、备注新增与清空、回访时间设置与清除全部记日志
            service.update_lead(conn, id1, {"status": "contacted"})
            service.update_lead(conn, id1, {"note": "已发院校表"})
            service.update_lead(conn, id1, {"note": ""})
            service.update_lead(conn, id1, {"next_follow_at": "2027-02-01"})
            service.update_lead(conn, id1, {"next_follow_at": ""})

            detail1 = service.get_lead(conn, id1)
            action_types = [entry["action_type"] for entry in detail1["follow_logs"]]
            self.assertEqual(len(action_types), 5)
            self.assertIn("status_change", action_types)
            self.assertEqual(action_types.count("note_change"), 2)
            self.assertEqual(action_types.count("next_follow_change"), 2)

            # 批量状态修改也写入完整跟进日志
            bulk_res = service.bulk_leads(conn, [id1, id2], "status", "following")
            self.assertEqual(bulk_res["affected"], 2)
            detail2 = service.get_lead(conn, id2)
            self.assertEqual(len(detail2["follow_logs"]), 1)
            self.assertEqual(detail2["follow_logs"][0]["action_type"], "batch_status")
            self.assertEqual(detail2["follow_logs"][0]["source"], "batch")
            self.assertEqual(detail2["follow_logs"][0]["status_from"], "new")
            self.assertEqual(detail2["follow_logs"][0]["status_to"], "following")

    def test_stage1_task_outcome_evaluation_and_retry_failed(self) -> None:
        self.assertEqual(
            service.evaluate_task_outcome({"search_hits": 0, "scanned_videos": 0, "comments_seen": 0, "errors": 0}, [])[0],
            "no_results",
        )
        self.assertEqual(
            service.evaluate_task_outcome({"search_hits": 4, "scanned_videos": 2, "comments_seen": 9, "filtered_region": 9, "new_leads": 0, "updated_leads": 0, "new_evidence": 0}, [])[0],
            "all_filtered",
        )
        self.assertEqual(
            service.evaluate_task_outcome({"search_hits": 5, "scanned_videos": 3, "new_leads": 2, "errors": 1}, [{"type": "keyword", "keyword": "长沙单招", "reason": "超时"}])[0],
            "partial_success",
        )
        self.assertEqual(
            service.evaluate_task_outcome({"search_hits": 0, "scanned_videos": 0, "errors": 1}, [{"type": "keyword", "keyword": "湖南单招", "reason": "解析失败"}])[0],
            "failed",
        )
        self.assertEqual(
            service.evaluate_task_outcome({}, [], login_expired=True)[0],
            "login_expired",
        )
        self.assertEqual(
            service.evaluate_task_outcome({}, [], verification_reason="验证码超时")[0],
            "waiting_verification",
        )
        self.assertEqual(
            service.evaluate_task_outcome({"search_hits": 3, "scanned_videos": 3, "comments_seen": 20, "new_leads": 5}, [])[0],
            "completed",
        )

        with db.session() as conn:
            t = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招", "长沙单招", "株洲单招"]})
            service.update_task(
                conn, t["id"], status="partial_success", finished=True,
                failure_reason="部分关键词失败",
                failed_items=[{"type": "keyword", "keyword": "长沙单招", "reason": "搜索页未解析到视频"}],
            )
            retry = service.create_retry_task(conn, t["id"])
            self.assertEqual(retry["parent_task_id"], t["id"])
            self.assertEqual(retry["keywords"], ["长沙单招"])
            self.assertEqual(retry["config"]["skip_recent_hours"], 0)

    def test_stage1_legacy_db_non_destructive_migration(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [{
                "text": "27湖南单招求考纲", "nickname": "历史数据用户",
                "author_id": "legacy_u1", "author_region": "湖南", "video_id": "legacy_v1",
            }])
            # 模拟历史记录尚未回填新字段
            conn.execute(
                "UPDATE leads SET ip_location = '', last_collected_at = '', last_active_at = '' "
                "WHERE unique_key = 'legacy_u1'"
            )
        db.init_db()
        with db.session() as conn:
            row = conn.execute("SELECT * FROM leads WHERE unique_key = 'legacy_u1'").fetchone()
            self.assertEqual(row["ip_location"], "湖南")
            self.assertEqual(row["last_collected_at"], row["last_seen"])
            self.assertEqual(row["last_active_at"], "")
            self.assertEqual(row["deleted_at"], "")

    def test_rework1_unknown_active_time_not_backfilled_and_safe_sort_cleanup(self) -> None:
        with db.session() as conn:
            # 1) 缺失真实发布时间时，last_active_at 必须为空，不得用采集时间冒充
            service.ingest_records(conn, [
                {
                    "text": "666", "nickname": "无发布时间新采", "author_id": "rw1_no_pub_new",
                    "author_region": "湖南", "video_id": "v1",
                    "captured_at": "2026-12-22T09:00:00+00:00",
                },
                {
                    "text": "666", "nickname": "无发布时间早采", "author_id": "rw1_no_pub_old",
                    "author_region": "湖南", "video_id": "v2",
                    "captured_at": "2026-12-20T09:00:00+00:00",
                },
                {
                    "text": "666", "nickname": "有真实发布时间", "author_id": "rw1_has_pub",
                    "author_region": "湖南", "video_id": "v3", "cid": "cid_rw1_3",
                    "comment_published_at": "2026-12-18T10:00:00+00:00",
                    "captured_at": "2026-12-19T09:00:00+00:00",
                },
            ])
            leads = {i["nickname"]: i for i in service.list_leads(conn)["items"]}
            self.assertEqual(leads["无发布时间新采"]["last_active_at"], "")
            self.assertEqual(leads["无发布时间早采"]["last_active_at"], "")
            self.assertEqual(leads["有真实发布时间"]["last_active_at"], "2026-12-18T10:00:00+00:00")

            # 2) 模拟旧迁移虚假回填后再次 init_db()，应自动清零虚假活跃时间
            conn.execute(
                "UPDATE leads SET last_active_at = last_collected_at WHERE unique_key = 'rw1_no_pub_new'"
            )
        db.init_db()
        with db.session() as conn:
            row = conn.execute("SELECT last_active_at FROM leads WHERE unique_key = 'rw1_no_pub_new'").fetchone()
            self.assertEqual(row["last_active_at"], "")
            service.rescore_all(conn)
            row2 = conn.execute("SELECT last_active_at FROM leads WHERE unique_key = 'rw1_no_pub_new'").fetchone()
            self.assertEqual(row2["last_active_at"], "")

            # 3) 排序逻辑：按最近活跃排序时，有真实活跃时间排前，未知活跃按最近采集时间降序
            ordered = [i["nickname"] for i in service.list_leads(conn, sort="last_active")["items"]]
            self.assertEqual(ordered, ["有真实发布时间", "无发布时间新采", "无发布时间早采"])

            # 4) 过期清理：未知活跃时间（近期采集，或甚至采集时间也为空）不得被误清理
            conn.execute(
                "UPDATE leads SET last_collected_at = '', last_seen = '' WHERE unique_key = 'rw1_no_pub_old'"
            )
            preview = service.cleanup_expired_leads(conn, dry_run=True)
            self.assertEqual(preview["count"], 0)

            # 5) 导出 CSV / XLSX 对未知活跃时间显示“未知”
            csv_rows = list(csv.reader(io.StringIO(service.export_leads_csv(conn).lstrip("\ufeff"))))
            header = csv_rows[0]
            active_idx = header.index("真实活跃时间")
            row_by_nick = {r[1]: r for r in csv_rows[1:]}
            self.assertEqual(row_by_nick["无发布时间新采"][active_idx], "未知")
            self.assertEqual(row_by_nick["有真实发布时间"][active_idx], "2026-12-18T10:00:00+00:00")

    def test_rework2_duplicate_collect_preserves_active_time_and_rescore_preserves_last_collected(self) -> None:
        with db.session() as conn:
            # 1) 有真实发布时间的评论重复采集：只更新最近采集时间，不得更新真实活跃时间
            service.ingest_records(conn, [{
                "text": "27单招求考纲", "nickname": "复采甲", "sec_uid": "rw2_u1",
                "author_region": "湖南", "video_id": "v_rw2_1", "cid": "cid_rw2_1",
                "comment_published_at": "2025-11-01T10:00:00+00:00",
                "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            service.ingest_records(conn, [{
                "text": "27单招求考纲", "nickname": "复采甲", "sec_uid": "rw2_u1",
                "author_region": "湖南", "video_id": "v_rw2_1", "cid": "cid_rw2_1",
                "captured_at": "2026-12-22T10:00:00+00:00",
            }])
            # 2) 无真实发布时间的评论重复采集：只更新最近采集时间，活跃时间仍为空
            service.ingest_records(conn, [{
                "text": "湖南单招怎么报名", "nickname": "复采乙", "sec_uid": "rw2_u2",
                "author_region": "湖南", "video_id": "v_rw2_2",
                "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            service.ingest_records(conn, [{
                "text": "湖南单招怎么报名", "nickname": "复采乙", "sec_uid": "rw2_u2",
                "author_region": "湖南", "video_id": "v_rw2_2",
                "captured_at": "2026-12-22T10:00:00+00:00",
            }])

            leads = {i["nickname"]: i for i in service.list_leads(conn)["items"]}
            self.assertEqual(leads["复采甲"]["last_collected_at"], "2026-12-22T10:00:00+00:00")
            self.assertEqual(leads["复采甲"]["last_active_at"], "2025-11-01T10:00:00+00:00")
            self.assertEqual(leads["复采乙"]["last_collected_at"], "2026-12-22T10:00:00+00:00")
            self.assertEqual(leads["复采乙"]["last_active_at"], "")

            # 3) 重新评分不得导致最近采集时间回退到旧证据的 captured_at
            service.rescore_all(conn)
            leads_after = {i["nickname"]: i for i in service.list_leads(conn)["items"]}
            self.assertEqual(leads_after["复采甲"]["last_collected_at"], "2026-12-22T10:00:00+00:00")
            self.assertEqual(leads_after["复采甲"]["last_active_at"], "2025-11-01T10:00:00+00:00")
            self.assertEqual(leads_after["复采乙"]["last_collected_at"], "2026-12-22T10:00:00+00:00")
            self.assertEqual(leads_after["复采乙"]["last_active_at"], "")

    def test_rework3_all_videos_failed_returns_failed_not_partial_success(self) -> None:
        # 搜索命中了视频，但全部尝试的视频均失败（成功数为 0）→ 必须返回 failed，不能返回 partial_success
        status, reason, _msg = service.evaluate_task_outcome(
            {
                "search_hits": 3, "videos_attempted": 3, "videos_succeeded": 0,
                "videos_failed": 3, "scanned_videos": 0, "comments_seen": 0, "errors": 3,
            },
            [
                {"type": "video", "keyword": "湖南单招", "video_id": "v1", "reason": "页面解析异常"},
                {"type": "video", "keyword": "湖南单招", "video_id": "v2", "reason": "页面解析异常"},
                {"type": "video", "keyword": "湖南单招", "video_id": "v3", "reason": "超时"},
            ],
        )
        self.assertEqual(status, "failed")
        self.assertTrue(reason)

        # 有成功视频也有失败视频 → partial_success
        status2, _, _ = service.evaluate_task_outcome(
            {
                "search_hits": 3, "videos_attempted": 3, "videos_succeeded": 2,
                "videos_failed": 1, "scanned_videos": 2, "comments_seen": 10, "new_leads": 3, "errors": 1,
            },
            [{"type": "video", "keyword": "湖南单招", "video_id": "v3", "reason": "超时"}],
        )
        self.assertEqual(status2, "partial_success")

        # 真实零评论视频（全部成功，无解析异常）→ completed
        status3, _, _ = service.evaluate_task_outcome(
            {
                "search_hits": 2, "videos_attempted": 2, "videos_succeeded": 2,
                "videos_failed": 0, "scanned_videos": 2, "comments_seen": 0, "errors": 0,
            },
            [],
        )
        self.assertEqual(status3, "completed")

    def test_rework4_mixed_failed_task_precise_retry_preserves_video_keywords(self) -> None:
        with db.session() as conn:
            t = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招", "长沙单招", "株洲单招"]})
            service.update_task(
                conn, t["id"], status="partial_success", finished=True,
                failure_reason="1 个关键词和 2 个视频失败",
                failed_items=[
                    {"type": "keyword", "keyword": "长沙单招", "reason": "搜索页解析异常"},
                    {"type": "video", "keyword": "湖南单招", "video_id": "v_hn_fail", "reason": "评论区加载失败"},
                    {"type": "video", "keyword": "株洲单招", "video_id": "v_zz_fail", "reason": "页面超时"},
                ],
            )
            retry = service.create_retry_task(conn, t["id"])
            self.assertEqual(retry["parent_task_id"], t["id"])
            # 仅重搜失败关键词，不得重搜已成功的湖南单招/株洲单招
            self.assertEqual(retry["config"]["retry_keywords"], ["长沙单招"])
            # 不得丢弃失败视频 ID，且保留各自原始关键词
            self.assertEqual(retry["config"]["retry_video_ids"], ["v_hn_fail", "v_zz_fail"])
            self.assertEqual(
                retry["config"]["retry_videos"],
                [
                    {"video_id": "v_hn_fail", "keyword": "湖南单招"},
                    {"video_id": "v_zz_fail", "keyword": "株洲单招"},
                ],
            )

    def test_rework5_legacy_comment_dedup_backfills_cid_and_rejects_ambiguity(self) -> None:
        with db.session() as conn:
            # 1) 历史评论无 cid 与发布时间，新采集到同一评论带 cid 与发布时间 → 补全原证据，不重复入库
            first = service.ingest_records(conn, [{
                "text": "27单招求考纲，长沙民政多少分", "nickname": "历史同学",
                "sec_uid": "MS4w_legacy_5", "author_region": "湖南", "video_id": "v_500",
                "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            self.assertEqual(first["new_evidence"], 1)

            second = service.ingest_records(conn, [{
                "text": "27单招求考纲，长沙民政多少分", "nickname": "历史同学",
                "sec_uid": "MS4w_legacy_5", "author_region": "湖南", "video_id": "v_500",
                "cid": "cid_backfill_500", "comment_published_at": "2026-12-19T12:00:00+00:00",
                "captured_at": "2026-12-22T09:00:00+00:00",
            }])
            self.assertEqual(second["new_evidence"], 0)
            self.assertEqual(second["skipped"], 1)
            lead = [i for i in service.list_leads(conn)["items"] if i["platform_user_id"] == "MS4w_legacy_5"][0]
            detail = service.get_lead(conn, lead["id"])
            self.assertEqual(len(detail["evidences"]), 1)
            self.assertEqual(detail["evidences"][0]["platform_comment_id"], "cid_backfill_500")
            self.assertEqual(detail["evidences"][0]["comment_published_at"], "2026-12-19T12:00:00+00:00")
            self.assertEqual(detail["last_collected_at"], "2026-12-22T09:00:00+00:00")
            self.assertEqual(detail["last_active_at"], "2026-12-19T12:00:00+00:00")

            # 2) 已补全 cid 后，同一用户在同一视频发的另一条不同 cid 的同文本评论不被误合并
            third = service.ingest_records(conn, [{
                "text": "27单招求考纲，长沙民政多少分", "nickname": "历史同学",
                "sec_uid": "MS4w_legacy_5", "author_region": "湖南", "video_id": "v_500",
                "cid": "cid_distinct_501", "comment_published_at": "2026-12-21T12:00:00+00:00",
                "captured_at": "2026-12-22T09:30:00+00:00",
            }])
            self.assertEqual(third["new_evidence"], 1)
            self.assertEqual(len(service.get_lead(conn, lead["id"])["evidences"]), 2)

            # 3) 存在多条历史无 ID 候选（歧义）时，不得错误合并/覆盖任意历史证据
            conn.execute(
                "INSERT INTO evidences(lead_id, platform, platform_comment_id, video_id, text, author_region, "
                "comment_published_at, captured_at, fingerprint) VALUES (?, 'douyin', '', 'v_ambig', '666', '湖南', '', '2026-12-20T01:00:00+00:00', 'fp_ambig_1')",
                (lead["id"],),
            )
            conn.execute(
                "INSERT INTO evidences(lead_id, platform, platform_comment_id, video_id, text, author_region, "
                "comment_published_at, captured_at, fingerprint) VALUES (?, 'douyin', '', 'v_ambig', '666', '湖南', '', '2026-12-20T02:00:00+00:00', 'fp_ambig_2')",
                (lead["id"],),
            )
            ambig = service.ingest_records(conn, [{
                "text": "666", "nickname": "历史同学", "sec_uid": "MS4w_legacy_5",
                "author_region": "湖南", "video_id": "v_ambig", "cid": "cid_ambig_new",
                "captured_at": "2026-12-22T10:00:00+00:00",
            }])
            self.assertEqual(ambig["new_evidence"], 1)
            old_empty_cids = conn.execute(
                "SELECT COUNT(*) AS c FROM evidences WHERE lead_id = ? AND video_id = 'v_ambig' AND platform_comment_id = ''",
                (lead["id"],),
            ).fetchone()["c"]
            self.assertEqual(old_empty_cids, 2)

            # 4) 无稳定用户 ID 的匿名历史评论，不得与同名新带 ID 用户错误合并
            service.ingest_records(conn, [{
                "text": "求单招资料", "nickname": "同名无ID", "author_region": "湖南",
                "video_id": "v_600", "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            anon_res = service.ingest_records(conn, [{
                "text": "求单招资料", "nickname": "同名无ID", "sec_uid": "MS4w_real_600",
                "author_region": "湖南", "video_id": "v_600", "cid": "cid_600",
                "captured_at": "2026-12-22T09:00:00+00:00",
            }])
            self.assertEqual(anon_res["new_leads"], 1)
            self.assertEqual(anon_res["new_evidence"], 1)

    def test_round2_issue2_legacy_merge_temporal_validation_and_conflict_guard(self) -> None:
        with db.session() as conn:
            # 1) 历史证据采集于 12-20，新评论发布于 12-21（明显晚于历史采集时间）→ 即便同用户/视频/正文也不得合并
            service.ingest_records(conn, [{
                "text": "27单招求考纲", "nickname": "时序测试甲", "sec_uid": "MS4w_r2_t1",
                "author_region": "湖南", "video_id": "v_r2_1",
                "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            later_pub = service.ingest_records(conn, [{
                "text": "27单招求考纲", "nickname": "时序测试甲", "sec_uid": "MS4w_r2_t1",
                "author_region": "湖南", "video_id": "v_r2_1", "cid": "cid_r2_later",
                "comment_published_at": "2026-12-21T08:00:00+00:00",
                "captured_at": "2026-12-22T08:00:00+00:00",
            }])
            self.assertEqual(later_pub["new_evidence"], 1)
            lead1 = [i for i in service.list_leads(conn)["items"] if i["platform_user_id"] == "MS4w_r2_t1"][0]
            evs1 = service.get_lead(conn, lead1["id"])["evidences"]
            self.assertEqual(len(evs1), 2)
            # 历史证据的空 cid 未被错误覆盖
            self.assertEqual(sum(1 for e in evs1 if e["platform_comment_id"] == ""), 1)
            self.assertEqual(sum(1 for e in evs1 if e["platform_comment_id"] == "cid_r2_later"), 1)

            # 2) 历史无 cid 证据已有真实发布时间 12-18，新评论发布时间 12-19（存在发布时间冲突）→ 禁止错误合并
            service.ingest_records(conn, [{
                "text": "长沙民政多少分", "nickname": "时序测试乙", "sec_uid": "MS4w_r2_t2",
                "author_region": "湖南", "video_id": "v_r2_2",
                "comment_published_at": "2026-12-18T10:00:00+00:00",
                "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            conflict_pub = service.ingest_records(conn, [{
                "text": "长沙民政多少分", "nickname": "时序测试乙", "sec_uid": "MS4w_r2_t2",
                "author_region": "湖南", "video_id": "v_r2_2", "cid": "cid_r2_conflict",
                "comment_published_at": "2026-12-19T10:00:00+00:00",
                "captured_at": "2026-12-22T08:00:00+00:00",
            }])
            self.assertEqual(conflict_pub["new_evidence"], 1)
            lead2 = [i for i in service.list_leads(conn)["items"] if i["platform_user_id"] == "MS4w_r2_t2"][0]
            self.assertEqual(len(service.get_lead(conn, lead2["id"])["evidences"]), 2)

            # 3) 合法补全：新评论发布时间 12-19 早于历史采集时间 12-20，且历史证据无发布时间 → 允许合并补全
            service.ingest_records(conn, [{
                "text": "湖南铁道怎么样", "nickname": "时序测试丙", "sec_uid": "MS4w_r2_t3",
                "author_region": "湖南", "video_id": "v_r2_3",
                "captured_at": "2026-12-20T08:00:00+00:00",
            }])
            valid_merge = service.ingest_records(conn, [{
                "text": "湖南铁道怎么样", "nickname": "时序测试丙", "sec_uid": "MS4w_r2_t3",
                "author_region": "湖南", "video_id": "v_r2_3", "cid": "cid_r2_valid",
                "comment_published_at": "2026-12-19T08:00:00+00:00",
                "captured_at": "2026-12-22T08:00:00+00:00",
            }])
            self.assertEqual(valid_merge["new_evidence"], 0)
            self.assertEqual(valid_merge["skipped"], 1)

    def test_round2_issue4_unknown_active_time_cleanup_protection_and_opt_in(self) -> None:
        with db.session() as conn:
            old_ts = "2020-01-01T00:00:00+00:00"
            service.ingest_records(conn, [
                # 真实活跃时间未知，但采集时间很久以前（2020）
                {
                    "text": "666", "nickname": "未知活跃旧采", "author_id": "r2_unk_old",
                    "author_region": "湖南", "video_id": "v_c1", "captured_at": old_ts,
                },
                # 真实活跃时间明确已过期（2020）
                {
                    "text": "666", "nickname": "已知活跃过期", "author_id": "r2_known_old",
                    "author_region": "湖南", "video_id": "v_c2", "cid": "cid_c2",
                    "comment_published_at": old_ts, "captured_at": "2026-12-20T00:00:00+00:00",
                },
            ])
            # 1) 默认模式（include_unknown_active=False）：禁止将未知活跃时间线索认定为长期未活跃
            preview_default = service.cleanup_expired_leads(conn, dry_run=True)
            self.assertFalse(preview_default["include_unknown_active"])
            self.assertEqual(preview_default["count"], 1)
            self.assertEqual(preview_default["by_active_time_count"], 1)
            self.assertEqual(preview_default["by_collected_time_count"], 0)
            self.assertEqual(preview_default["unknown_active_skipped_count"], 1)
            self.assertEqual(preview_default["sample"][0]["nickname"], "已知活跃过期")
            self.assertEqual(preview_default["sample"][0]["cleanup_basis"], "last_active_at")

            # 2) 显式开启按采集时间清理未知活跃时间线索（include_unknown_active=True）：预览明确区分两种依据
            preview_opt_in = service.cleanup_expired_leads(conn, dry_run=True, include_unknown_active=True)
            self.assertTrue(preview_opt_in["include_unknown_active"])
            self.assertEqual(preview_opt_in["count"], 2)
            self.assertEqual(preview_opt_in["by_active_time_count"], 1)
            self.assertEqual(preview_opt_in["by_collected_time_count"], 1)
            self.assertEqual(preview_opt_in["unknown_active_skipped_count"], 0)
            basis_map = {item["nickname"]: item["cleanup_basis"] for item in preview_opt_in["sample"]}
            self.assertEqual(basis_map["已知活跃过期"], "last_active_at")
            self.assertEqual(basis_map["未知活跃旧采"], "last_collected_at")

            # 3) 默认执行清理只清理已知活跃过期的 1 条，保留未知活跃线索
            cleaned_default = service.cleanup_expired_leads(conn, dry_run=False)
            self.assertEqual(cleaned_default["moved_to_trash"], 1)
            remaining = {i["nickname"] for i in service.list_leads(conn)["items"]}
            self.assertEqual(remaining, {"未知活跃旧采"})

            # 4) 显式开启后执行清理，才清理按采集时间超期的未知活跃线索
            cleaned_opt_in = service.cleanup_expired_leads(conn, dry_run=False, include_unknown_active=True)
            self.assertEqual(cleaned_opt_in["moved_to_trash"], 1)
            self.assertEqual(service.list_leads(conn)["total"], 0)

    def test_enhanced_bot_noise_and_agency_filtering(self) -> None:
        settings = db.default_settings()
        # 1) 纯艾特、数字+客套、纯夸赞、重复字符、Unicode表情 → 全部判为水评/人机
        noise_samples = [
            "@wyi",
            "@电热壶 [玫瑰]",
            "888谢谢老师",
            "888老师我想要",
            "老师讲的真的好",
            "杨老师，你好呀",
            "我是天才",
            "单招",
            "啊啊啊啊",
            "👍👍",
        ]
        for text in noise_samples:
            res = score_lead([{"text": text, "author_region": "湖南", "nickname": "路人同学"}], settings)
            self.assertTrue(res["is_noise"], f"应判为水评/人机: {text}")
            self.assertEqual(res["grade"], "C", text)

        # 2) 人机水军托 / 假学生软广话术 → 直接判为噪音并封顶 C
        shill_samples = [
            "现在这种机构挺多的。我还是报过的朋友给我推荐的机构。可以不需要去学校上课就能拿到全日制毕业证。本来还不相信的。没想到真可以。学信网自己能查到",
            "我就是初中学历，后来找的机构报考的全日制大专，不到校可以用",
            "感谢学长 去年听了学长的成功上岸湖汽[钱]",
            "挂读省事，还是全日制",
        ]
        for text in shill_samples:
            res = score_lead([{"text": text, "author_region": "湖南", "nickname": "看似学生"}], settings)
            self.assertTrue(res["is_noise"], f"应判为人机水军托: {text}")
            self.assertIn("疑似人机/水军托", res["tags"])
            self.assertEqual(res["grade"], "C")

        # 3) 机构/招生宣传/拉群账号（无论昵称还是评论内容）→ 自动标记 is_creator=True
        for nick in ("学历提升 证书报考", "湖南石化酥酥同学🅥", "某单招招办官号"):
            self.assertTrue(service.looks_like_creator(nick), nick)
        for student_nick in ("合成考生", "27备考中", "真实学生"):
            self.assertFalse(service.looks_like_creator(student_nick), student_nick)
        for text in (
            "[群聊] 石油化工酥酥27届单招资料分享👗",
            "学弟学妹们 欢迎报考某职业学院呀 四人间上床下桌 无校园跑",
            "点我头像免费领27单招真题",
        ):
            res = score_lead([{"text": text, "author_region": "湖南", "nickname": "小王"}], settings)
            self.assertTrue(res["is_creator"], f"营销/拉群评论应自动标为机构号: {text}")
            self.assertEqual(res["grade"], "C")

        # 4) 真实考生零误杀（不得误判为人机或机构号）
        student_samples = [
            "888老师求备考资料",
            "老师，我246长沙卫生可以吗",
            "239可以上湖南机电吗",
            "A类，湖南石油化工职业技术学院，学考253",
            "27单招求考纲",
            "请问27届中专生想找靠谱机构报班怎么选",
            "单招需要去学校现场考试吗",
        ]
        for text in student_samples:
            res = score_lead([{"text": text, "author_region": "湖南", "nickname": "真实学生"}], settings)
            self.assertFalse(res["is_noise"], f"不应误杀真实学生为水评: {text}")
            self.assertFalse(res["is_creator"], f"不应误杀真实学生为机构号: {text}")

        # 5) 入库与 hide_noise / hide_creator 联合过滤 + 人工取消机构号覆写仍优先
        with db.session() as conn:
            t = service.create_task(conn, {"name": "净化测试批次", "mode": "real", "keywords": ["湖南单招"]})
            service.update_task(conn, t["id"], status="completed", finished=True)
            service.ingest_records(conn, [
                {"text": "老师，我246长沙卫生可以吗", "nickname": "真人考生", "author_id": "clean_u1", "author_region": "湖南", "keyword": "湖南单招", "video_id": "cv1"},
                {"text": "888谢谢老师", "nickname": "客套水军", "author_id": "clean_u2", "author_region": "湖南", "keyword": "湖南单招", "video_id": "cv1"},
                {"text": "[群聊] 27届单招资料分享👗", "nickname": "隐蔽引流号", "author_id": "clean_u3", "author_region": "湖南", "keyword": "湖南单招", "video_id": "cv1"},
                {"text": "不用去学校上课就能拿全日制毕业证，学信网自己能查到", "nickname": "软广托", "author_id": "clean_u4", "author_region": "湖南", "keyword": "湖南单招", "video_id": "cv1"},
            ], task_id=t["id"])
            clean_list = service.list_leads(conn, task_id=t["id"], hide_noise="1", hide_creator="1")
            self.assertEqual([i["nickname"] for i in clean_list["items"]], ["真人考生"])
            task_info = service.get_task(conn, t["id"])
            self.assertEqual(task_info["batch_counts"]["new_leads"], 4)
            self.assertEqual(task_info["batch_counts"]["clean_new_leads"], 1)
            self.assertEqual(task_info["batch_counts"]["filtered_noise_new"], 3)

    def test_school_fit_matching_for_zhuzhou_tech(self) -> None:
        settings = db.default_settings()
        # 1) 本校直接咨询（评论提及本校 & 本校视频下咨询）
        direct_comment = score_lead(
            [{"text": "请问株洲科技职业学院2027单招学费和宿舍怎么样", "author_region": "湖南", "nickname": "小周"}],
            settings,
        )
        self.assertEqual(direct_comment["school_fit"], "direct")
        self.assertEqual(direct_comment["school_fit_label"], "本校直询")
        self.assertIn("株洲科技职业学院", direct_comment["mentioned_colleges"])

        direct_video = score_lead(
            [{
                "text": "请问宿舍是几人间有空调吗",
                "video_title": "株洲科技职业学院2027单招校园环境实拍",
                "author_region": "湖南",
                "nickname": "小李",
            }],
            settings,
        )
        self.assertEqual(direct_video["school_fit"], "direct")

        # 2) 本校高匹配（5大优势专业群 / 低分保底 / 株洲长株潭本地）
        major_hit = score_lead(
            [{"text": "27届想学轨道交通或者无人机专业，湖南单招怎么报", "author_region": "湖南", "nickname": "小张"}],
            settings,
        )
        self.assertEqual(major_hit["school_fit"], "high")
        self.assertIn("轨道交通", major_hit["matched_majors"])
        self.assertIn("低空经济与无人机", major_hit["matched_majors"])

        backup_hit = score_lead(
            [{"text": "学考180分怕滑档，湖南民办大专有什么推荐保底的", "author_region": "湖南", "nickname": "小刘"}],
            settings,
        )
        self.assertEqual(backup_hit["school_fit"], "high")
        self.assertFalse(backup_hit["rejects_private"])

        local_hit = score_lead(
            [{"text": "株洲有什么单招学校环境好一点", "author_region": "湖南", "nickname": "小王"}],
            settings,
        )
        self.assertEqual(local_hit["school_fit"], "high")

        non_edu_city = score_lead(
            [{"text": "为株洲二中争光，为株洲争光，恭喜别人家的孩子", "author_region": "湖南", "nickname": "围观群众"}],
            settings,
        )
        self.assertEqual(non_edu_city["school_fit"], "general")

        # 3) 同城/同专业竞品公办校溢出
        overflow_hit = score_lead(
            [{"text": "湖南铁道单招分数线大概多少，难考吗", "author_region": "湖南", "nickname": "小陈"}],
            settings,
        )
        self.assertEqual(overflow_hit["school_fit"], "overflow")

        # 4) 排斥民办 / 本校未设专业 → 标为慎跟 (mismatch)
        reject_private = score_lead(
            [{"text": "我只考公办，绝对不去民办学校", "author_region": "湖南", "nickname": "小赵"}],
            settings,
        )
        self.assertEqual(reject_private["school_fit"], "mismatch")
        self.assertTrue(reject_private["rejects_private"])

        excluded_major = score_lead(
            [{"text": "请问湖南单招口腔医学和临床医学有哪些学校", "author_region": "湖南", "nickname": "小孙"}],
            settings,
        )
        self.assertEqual(excluded_major["school_fit"], "mismatch")

        # 5) 人机水军托/同行机构即使提及本校也不得误归入本校直询或高匹配
        bot_direct = score_lead(
            [{
                "text": "不用去学校上课就能拿株洲科技职业学院全日制毕业证，学信网自己能查到",
                "author_region": "湖南",
                "nickname": "假学生",
            }],
            settings,
        )
        self.assertTrue(bot_direct["is_noise"])
        self.assertEqual(bot_direct["school_fit"], "general")

        agency_direct = score_lead(
            [{
                "text": "欢迎报考株洲科技职业学院，私信我领资料",
                "author_region": "湖南",
                "nickname": "单招招生老师",
            }],
            settings,
        )
        self.assertTrue(agency_direct["is_creator"])
        self.assertEqual(agency_direct["school_fit"], "general")


if __name__ == "__main__":
    unittest.main()
