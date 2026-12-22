from __future__ import annotations

import json
import os
import io
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-api-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-api-test.db")

from app import db, service  # noqa: E402
from app.server import RadarServer  # noqa: E402


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        db.init_db()
        cls.server = RadarServer(("127.0.0.1", 0))
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.task_manager.shutdown()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def setUp(self) -> None:
        with db.session() as conn:
            conn.executescript(
                "DELETE FROM lead_annotations; DELETE FROM evidences; DELETE FROM leads; DELETE FROM tasks; "
                "DELETE FROM keywords; DELETE FROM settings;"
            )
        db.init_db()

    def request(self, method: str, path: str, payload=None, raw: bool = False):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(self.base + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urlopen(request, timeout=10) as response:
                body = response.read()
                if raw:
                    return response.status, body, dict(response.headers)
                return response.status, json.loads(body.decode("utf-8"))
        except HTTPError as error:
            body = json.loads(error.read().decode("utf-8"))
            return error.code, body

    def test_static_and_health(self) -> None:
        status, body, headers = self.request("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("单招线索雷达", body.decode("utf-8"))
        status, body, headers = self.request("GET", "/app.js", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("LEAD OPERATIONS", body.decode("utf-8"))
        status, data = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        status, data = self.request("GET", "/api/system")
        self.assertEqual(status, 200)
        self.assertIn("python", data)

    def test_import_list_patch_and_export(self) -> None:
        payload = {
            "records": [
                {
                    "text": "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？",
                    "nickname": "接口测试同学", "author_id": "api_u_001", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "api_v_001",
                },
                {
                    "text": "求湖南单招资料，微信 demo_api_01", "nickname": "接口测试同学",
                    "author_id": "api_u_001", "author_region": "湖南", "keyword": "湖南单招",
                    "video_id": "api_v_002",
                },
            ],
        }
        status, data = self.request("POST", "/api/import", payload)
        self.assertEqual(status, 200)
        self.assertEqual(data["new_leads"], 1)
        self.assertEqual(data["updated_leads"], 1)

        status, data = self.request("GET", "/api/leads?grade=A")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 1)
        lead = data["items"][0]
        self.assertEqual(lead["contact"]["wechat"], ["demo_api_01"])
        self.assertEqual(lead["evidence_count"], 2)
        self.assertEqual(lead["persona"], "中职在校/应届")
        self.assertIn(lead["need_type"], ("备考资料", "院校选择"))
        self.assertEqual(lead["year_tag"], "2027届")
        self.assertIn("2027届", lead["tags"])
        self.assertIn("备考资料", lead["tags"])
        self.assertIn("院校选择", lead["tags"])
        self.assertTrue(lead["advice"])

        status, data = self.request("GET", "/api/leads?need_type=%E5%A4%87%E8%80%83%E8%B5%84%E6%96%99")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["id"], lead["id"])
        status, data = self.request("GET", "/api/leads?persona=%E4%B8%AD%E8%81%8C%E5%9C%A8%E6%A0%A1%2F%E5%BA%94%E5%B1%8A")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 1)
        status, data = self.request("GET", "/api/leads?year_tag=2027%E5%B1%8A")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 1)

        status, data = self.request("PATCH", f"/api/leads/{lead['id']}", {"status": "following", "note": "已私信"})
        self.assertEqual(status, 200)
        self.assertEqual(data["lead"]["status"], "following")
        self.assertEqual(data["lead"]["note"], "已私信")

        status, body, headers = self.request("GET", "/api/leads/export?grade=A", raw=True)
        self.assertEqual(status, 200)
        text = body.decode("utf-8-sig")
        self.assertIn("接口测试同学", text)
        self.assertIn("demo_api_01", text)
        self.assertIn("人群分类", text)
        self.assertIn("核心需求", text)
        self.assertIn("建议跟进策略", text)
        self.assertIn("中职在校/应届", text)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))

        status, body, headers = self.request("GET", "/api/leads/export.xlsx?grade=A", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml.sheet", headers.get("Content-Type", ""))
        self.assertEqual(body[:2], b"PK")
        with zipfile.ZipFile(io.BytesIO(body)) as workbook:
            names = workbook.namelist()
            self.assertIn("xl/workbook.xml", names)
            self.assertIn("xl/worksheets/sheet1.xml", names)
            self.assertIn("xl/worksheets/sheet2.xml", names)
            self.assertIn("xl/worksheets/sheet3.xml", names)
            workbook_xml = workbook.read("xl/workbook.xml").decode("utf-8")
            self.assertIn("线索明细", workbook_xml)
            self.assertIn("分类统计", workbook_xml)
            self.assertIn("导出说明", workbook_xml)
            sheet1 = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("接口测试同学", sheet1)
            self.assertIn("人群分类", sheet1)
            self.assertIn("建议跟进策略", sheet1)
            sheet2 = workbook.read("xl/worksheets/sheet2.xml").decode("utf-8")
            self.assertIn("人群身份", sheet2)
            self.assertIn("中职在校/应届", sheet2)
            sheet3 = workbook.read("xl/worksheets/sheet3.xml").decode("utf-8")
            self.assertIn("IP 属地规则", sheet3)
            self.assertIn("仅保留 IP 属地", sheet3)

        status, data = self.request("POST", "/api/leads/bulk", {"ids": [lead["id"]], "action": "delete"})
        self.assertEqual(status, 200)
        self.assertEqual(data["affected"], 1)
        self.assertEqual(self.request("GET", "/api/leads")[1]["total"], 0)

    def test_keywords_and_settings_api(self) -> None:
        status, data = self.request("POST", "/api/keywords", {"keyword": "湖南单招面试", "priority": 1, "notes": "API 添加"})
        self.assertEqual(status, 201)
        keyword_id = data["item"]["id"]
        status, data = self.request("PATCH", f"/api/keywords/{keyword_id}", {"enabled": False})
        self.assertEqual(status, 200)
        status, data = self.request("GET", "/api/keywords")
        self.assertTrue(any(item["id"] == keyword_id and not item["enabled"] for item in data["items"]))
        status, data = self.request("GET", "/api/keywords/suggestions")
        self.assertGreater(len(data["items"]), 0)
        status, data = self.request("DELETE", f"/api/keywords/{keyword_id}")
        self.assertEqual(status, 200)
        status, data = self.request("PATCH", "/api/settings", {"target_year": 2028, "grade_a": 10, "grade_b": 20})
        self.assertEqual(status, 400)
        self.assertIn("阈值", data["error"])
        status, data = self.request("PATCH", "/api/settings", {"target_year": 2028})
        self.assertEqual(status, 200)
        self.assertEqual(data["settings"]["target_year"], 2028)

    def test_demo_task_runs_to_completion(self) -> None:
        status, data = self.request("POST", "/api/tasks", {
            "mode": "demo", "name": "接口测试演示任务",
            "keywords": ["湖南单招", "2027湖南单招"],
            "config": {"max_videos": 4, "max_comments": 30},
        })
        self.assertEqual(status, 201)
        task_id = data["task"]["id"]
        deadline = time.time() + 12
        task = None
        while time.time() < deadline:
            status, data = self.request("GET", f"/api/tasks/{task_id}")
            task = data["task"]
            if task["status"] in ("completed", "failed", "stopped"):
                break
            time.sleep(0.25)
        self.assertIsNotNone(task)
        self.assertEqual(task["status"], "completed", task.get("error"))
        self.assertEqual(task["stats"]["new_leads"], 40)
        self.assertEqual(task["stats"]["progress"], 100)
        status, log_data = self.request("GET", f"/api/tasks/{task_id}/log")
        self.assertEqual(status, 200)
        status, overview = self.request("GET", "/api/overview")
        self.assertEqual(overview["kpis"]["demo"], 40)
        self.assertEqual(overview["kpis"]["total"], 40)
        status, data = self.request("DELETE", f"/api/tasks/{task_id}")
        self.assertEqual(status, 200)

    def test_invalid_inputs(self) -> None:
        status, data = self.request("POST", "/api/import", {"records": "not-a-list"})
        self.assertEqual(status, 400)
        status, data = self.request("POST", "/api/keywords", {"keyword": "x"})
        self.assertEqual(status, 400)
        status, data = self.request("GET", "/api/leads/999999")
        self.assertEqual(status, 400)
        status, data = self.request("POST", "/api/tasks", {"mode": "unknown", "keywords": ["单招"]})
        self.assertEqual(status, 400)

    def test_ip_province_filter_api(self) -> None:
        payload = {"records": [
            {"text": "27单招求考纲", "nickname": "湖南考生", "author_id": "api_hn_1", "author_region": "湖南"},
            {"text": "27单招求考纲", "nickname": "广东考生", "author_id": "api_gd_1", "author_region": "广东"},
            {"text": "27单招求考纲", "nickname": "无属地", "author_id": "api_no_1", "author_region": ""},
        ]}
        status, data = self.request("POST", "/api/import", payload)
        self.assertEqual(status, 200)
        self.assertEqual(data["new_leads"], 1)
        self.assertEqual(data["filtered_region"], 2)
        status, listing = self.request("GET", "/api/leads")
        self.assertEqual(listing["total"], 1)
        self.assertEqual(listing["items"][0]["nickname"], "湖南考生")
        status, overview = self.request("GET", "/api/overview")
        self.assertTrue(overview["settings"]["only_target_province"])
        self.assertEqual(overview["ip_scope"]["only_target_province"], True)

        status, data = self.request("PATCH", "/api/settings", {"only_target_province": False})
        self.assertEqual(status, 200)
        self.assertFalse(data["settings"]["only_target_province"])
        status, data = self.request("POST", "/api/import", {"records": [
            {"text": "27单招求考纲", "nickname": "广东考生", "author_id": "api_gd_1", "author_region": "广东"},
            {"text": "27单招求考纲", "nickname": "无属地", "author_id": "api_no_1", "author_region": ""},
        ]})
        self.assertEqual(data["new_leads"], 2)
        self.assertEqual(data["filtered_region"], 0)
        status, listing = self.request("GET", "/api/leads")
        self.assertEqual(listing["total"], 3)
        # 重新开启后，外省线索保留在库但被隐藏
        self.request("PATCH", "/api/settings", {"only_target_province": True})
        status, listing = self.request("GET", "/api/leads")
        self.assertEqual(listing["total"], 1)
        status, overview = self.request("GET", "/api/overview")
        self.assertEqual(overview["kpis"]["excluded_region"], 2)

    def test_p3_crm_manual_contact_follow_logs_filters_and_rescore(self) -> None:
        today = time.strftime("%Y-%m-%d")
        status, data = self.request("POST", "/api/import", {"records": [
            {
                "text": "A类，湖南石油化工职业技术学院，学考253，机会大吗？",
                "nickname": "真考生", "author_id": "crm_u_1", "author_region": "湖南",
                "keyword": "湖南单招学校", "video_id": "crm_v1",
            },
            {
                "text": "666", "nickname": "纯水评号", "author_id": "crm_u_2", "author_region": "湖南",
                "keyword": "湖南单招", "video_id": "crm_v1",
            },
            {
                "text": "27单招求考纲", "nickname": "某某单招老师", "author_id": "crm_u_3", "author_region": "湖南",
                "keyword": "湖南单招", "video_id": "crm_v1",
            },
        ]})
        self.assertEqual(status, 200)
        self.assertEqual(data["new_leads"], 3)

        # 过滤隐藏水评与机构号
        status, filtered = self.request("GET", "/api/leads?hide_noise=1&hide_creator=1&grade=A,B&sort=last_seen")
        self.assertEqual(status, 200)
        self.assertEqual(filtered["total"], 1)
        lead_id = filtered["items"][0]["id"]
        self.assertEqual(filtered["items"][0]["platform_user_id"], "crm_u_1")

        # 人工补录联系方式 + 回访提醒 + 跟进记录
        status, patched = self.request("PATCH", f"/api/leads/{lead_id}", {
            "status": "contacted",
            "note": "已私信发送院校分数表",
            "next_follow_at": today,
            "manual_contact": {"wechat": "wx_manual_01", "phones": "13912345678"},
        })
        self.assertEqual(status, 200)
        lead = patched["lead"]
        self.assertTrue(lead["has_contact"])
        self.assertTrue(lead["has_manual_contact"])
        self.assertEqual(lead["contact"]["wechat"], ["wx_manual_01"])
        self.assertEqual(lead["contact"]["phones"], ["13912345678"])
        self.assertEqual(lead["next_follow_at"], today)
        self.assertGreaterEqual(len(lead["follow_logs"]), 1)
        self.assertEqual(len(lead["scripts"]), 2)

        # 全量重算后人工补录联系方式不丢失
        status, rescore_res = self.request("POST", "/api/leads/rescore", {})
        self.assertEqual(status, 200)
        self.assertEqual(rescore_res["rescored"], 3)
        status, after = self.request("GET", f"/api/leads/{lead_id}")
        self.assertEqual(after["lead"]["contact"]["wechat"], ["wx_manual_01"])
        self.assertTrue(after["lead"]["has_contact"])

        # 待回访筛选命中
        status, due = self.request("GET", "/api/leads?due_follow=1")
        self.assertEqual(status, 200)
        self.assertEqual(due["total"], 1)
        self.assertEqual(due["items"][0]["id"], lead_id)

        # 人工机构纠偏即时重算分数
        score_before = after["lead"]["score"]
        status, marked = self.request("PATCH", f"/api/leads/{lead_id}", {"manual_creator": True})
        self.assertEqual(status, 200)
        self.assertTrue(marked["lead"]["is_creator"])
        self.assertLess(marked["lead"]["score"], score_before)
        status, unmarked = self.request("PATCH", f"/api/leads/{lead_id}", {"manual_creator": False})
        self.assertEqual(status, 200)
        self.assertFalse(unmarked["lead"]["is_creator"])
        self.assertEqual(unmarked["lead"]["score"], score_before)

        # 导出 CSV 与 Excel 包含修复后的用户 ID、合并后手补微信及下次回访
        status, csv_body, _ = self.request("GET", "/api/leads/export?due_follow=1", raw=True)
        self.assertEqual(status, 200)
        csv_text = csv_body.decode("utf-8-sig")
        self.assertIn("crm_u_1", csv_text)
        self.assertIn("wx_manual_01", csv_text)
        self.assertIn("下次回访", csv_text)
        self.assertIn(today, csv_text)

        status, xlsx_body, _ = self.request("GET", "/api/leads/export.xlsx?due_follow=1", raw=True)
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(xlsx_body)) as wb:
            sheet1 = wb.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("crm_u_1", sheet1)
            self.assertIn("wx_manual_01", sheet1)
            self.assertIn("下次回访", sheet1)

    def test_p3_cleanup_and_system_cookie_fields_api(self) -> None:
        status, sys_info = self.request("GET", "/api/system")
        self.assertEqual(status, 200)
        self.assertIn("chrome_cookies_exists", sys_info)
        self.assertIn("chrome_profile_updated_at", sys_info)

        self.request("POST", "/api/import", {"records": [
            {"text": "666", "nickname": "旧水评", "author_id": "old_1", "author_region": "湖南", "comment_published_at": "2020-01-01T00:00:00+00:00", "captured_at": "2020-01-01T00:00:00+00:00"},
        ]})
        status, preview = self.request("POST", "/api/leads/cleanup-preview", {})
        self.assertEqual(status, 200)
        self.assertEqual(preview["count"], 1)
        status, cleaned = self.request("POST", "/api/leads/cleanup", {})
        self.assertEqual(status, 200)
        self.assertEqual(cleaned["deleted"], 1)
        status, listing = self.request("GET", "/api/leads")
        self.assertEqual(listing["total"], 0)

    def test_stage1_trash_restore_purge_batch_logs_and_retry_api(self) -> None:
        self.request("POST", "/api/import", {"records": [
            {
                "text": "27单招求考纲，湖南铁道怎么样", "nickname": "回收站测试",
                "sec_uid": "trash_u1", "author_region": "湖南", "cid": "cid_api_1",
                "create_time": 1766100000,
            },
        ]})
        lead_id = self.request("GET", "/api/leads")[1]["items"][0]["id"]

        # 批量改状态产生 batch_status 日志
        status, bulk = self.request("POST", "/api/leads/bulk", {"ids": [lead_id], "action": "status", "value": "contacted"})
        self.assertEqual(status, 200)
        self.assertEqual(bulk["affected"], 1)
        detail = self.request("GET", f"/api/leads/{lead_id}")[1]["lead"]
        self.assertEqual(detail["follow_logs"][0]["action_type"], "batch_status")
        self.assertEqual(detail["follow_logs"][0]["source"], "batch")

        # 单条删除进入回收站，再恢复
        status, del_res = self.request("DELETE", f"/api/leads/{lead_id}")
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", "/api/leads")[1]["total"], 0)
        self.assertEqual(self.request("GET", "/api/leads/trash")[1]["total"], 1)

        status, res_restore = self.request("POST", f"/api/leads/{lead_id}/restore", {})
        self.assertEqual(status, 200)
        self.assertEqual(res_restore["affected"], 1)
        self.assertEqual(self.request("GET", "/api/leads")[1]["total"], 1)

        # 导出包含独立地域列与活跃时间列
        status, csv_body, _ = self.request("GET", "/api/leads/export", raw=True)
        self.assertEqual(status, 200)
        csv_text = csv_body.decode("utf-8-sig")
        self.assertIn("IP属地", csv_text)
        self.assertIn("评论提及地域", csv_text)
        self.assertIn("意向院校地域", csv_text)
        self.assertIn("真实活跃时间", csv_text)

        # 移入回收站后彻底删除
        self.request("DELETE", f"/api/leads/{lead_id}")
        status, purge_res = self.request("POST", "/api/leads/trash/purge", {"ids": [lead_id]})
        self.assertEqual(status, 200)
        self.assertEqual(purge_res["affected"], 1)
        self.assertEqual(self.request("GET", "/api/leads/trash")[1]["total"], 0)

        # 失败部分重试接口（auto_start=False 避免在测试中启动真实 Chrome）
        with db.session() as conn:
            t = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招", "长沙单招"]})
            service.update_task(
                conn, t["id"], status="partial_success", finished=True,
                failure_reason="1 个视频采集超时",
                failed_items=[{"type": "video", "keyword": "长沙单招", "video_id": "v_fail_1", "reason": "timeout"}],
            )
            src_id = t["id"]
        status, retry_res = self.request("POST", f"/api/tasks/{src_id}/retry-failed", {"auto_start": False})
        self.assertEqual(status, 201)
        self.assertEqual(retry_res["task"]["parent_task_id"], src_id)
        self.assertEqual(retry_res["task"]["keywords"], ["长沙单招"])
        self.assertEqual(retry_res["task"]["config"]["retry_video_ids"], ["v_fail_1"])

    def test_rework_unknown_active_time_and_mixed_retry_api(self) -> None:
        self.request("POST", "/api/import", {"records": [
            {
                "text": "27单招求考纲，湖南铁道怎么样", "nickname": "API未知活跃",
                "sec_uid": "api_rw1_u1", "author_region": "湖南", "video_id": "v_api_1",
            },
        ]})
        listing = self.request("GET", "/api/leads")[1]
        self.assertEqual(listing["items"][0]["last_active_at"], "")

        status, csv_body, _ = self.request("GET", "/api/leads/export", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("未知", csv_body.decode("utf-8-sig"))

        status, xlsx_body, _ = self.request("GET", "/api/leads/export.xlsx", raw=True)
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(xlsx_body)) as wb:
            sheet1 = wb.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("未知", sheet1)

        with db.session() as conn:
            t = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招", "长沙单招"]})
            service.update_task(
                conn, t["id"], status="partial_success", finished=True,
                failure_reason="混合失败",
                failed_items=[
                    {"type": "keyword", "keyword": "长沙单招", "reason": "搜索异常"},
                    {"type": "video", "keyword": "湖南单招", "video_id": "v_mix_1", "reason": "解析异常"},
                ],
            )
            src_id = t["id"]
        status, retry_res = self.request("POST", f"/api/tasks/{src_id}/retry-failed", {"auto_start": False})
        self.assertEqual(status, 201)
        cfg = retry_res["task"]["config"]
        self.assertEqual(cfg["retry_keywords"], ["长沙单招"])
        self.assertEqual(cfg["retry_video_ids"], ["v_mix_1"])
        self.assertEqual(cfg["retry_videos"], [{"video_id": "v_mix_1", "keyword": "湖南单招"}])

    def test_round2_cleanup_unknown_active_opt_in_api(self) -> None:
        self.request("POST", "/api/import", {"records": [
            {
                "text": "666", "nickname": "API未知活跃旧采", "author_id": "api_unk_old",
                "author_region": "湖南", "video_id": "v_api_c1", "captured_at": "2020-01-01T00:00:00+00:00",
            },
        ]})
        # 默认不清理真实活跃时间未知的线索
        status, p_default = self.request("POST", "/api/leads/cleanup-preview", {})
        self.assertEqual(status, 200)
        self.assertEqual(p_default["count"], 0)
        self.assertEqual(p_default["unknown_active_skipped_count"], 1)
        self.assertFalse(p_default["include_unknown_active"])

        # 显式开启 include_unknown_active 后才计入预览与清理
        status, p_opt = self.request("POST", "/api/leads/cleanup-preview", {"include_unknown_active": True})
        self.assertEqual(status, 200)
        self.assertEqual(p_opt["count"], 1)
        self.assertEqual(p_opt["by_collected_time_count"], 1)
        self.assertEqual(p_opt["sample"][0]["cleanup_basis"], "last_collected_at")

        status, cleaned = self.request("POST", "/api/leads/cleanup", {"include_unknown_active": True})
        self.assertEqual(status, 200)
        self.assertEqual(cleaned["moved_to_trash"], 1)




if __name__ == "__main__":
    unittest.main()
