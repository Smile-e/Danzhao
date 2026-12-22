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
                "DELETE FROM evidences; DELETE FROM leads; DELETE FROM tasks; "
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
            self.assertEqual(rows[0][0], "线索ID")
            self.assertEqual(len(rows), 41)
            self.assertIn("演示数据", rows[-1])
            deleted = service.delete_demo_data(conn)
            self.assertEqual(deleted["deleted_leads"], 40)
            self.assertEqual(service.list_leads(conn)["total"], 0)

    def test_missing_author_id_merges_by_nickname_and_region(self) -> None:
        with db.session() as conn:
            service.save_settings(conn, {"only_target_province": False})
            service.ingest_records(conn, [
                {"text": "想了解湖南单招", "nickname": "没有ID", "author_region": "湖南"},
                {"text": "什么时候报名", "nickname": "没有ID", "author_region": "湖南"},
                {"text": "什么时候报名", "nickname": "没有ID", "author_region": "广东"},
            ])
            self.assertEqual(service.list_leads(conn)["total"], 2)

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


if __name__ == "__main__":
    unittest.main()
