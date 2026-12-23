from __future__ import annotations

import json
import os
import io
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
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
        js = body.decode("utf-8")
        self.assertIn("/api/leads", js)
        self.assertIn("株洲科技职业学院", js)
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

    def test_login_blocks_real_task_creation_restart_and_retry_without_changes(self) -> None:
        manager = self.server.task_manager
        with db.session() as conn:
            task = service.create_task(conn, {"mode": "real", "keywords": ["单招"]})
            service.update_task(conn, task["id"], status="failed", finished=True,
                                error="原始错误", stats={"progress": 7})
            before = service.get_task(conn, task["id"])
        login = Mock()
        login.poll.return_value = None
        with patch.object(manager, "_login_process", login), patch.object(manager, "launch", return_value={}) as launch:
            for path in ("/api/tasks", f"/api/tasks/{task['id']}/restart",
                         f"/api/tasks/{task['id']}/retry-failed"):
                with self.subTest(path=path):
                    status, data = self.request("POST", path, {})
                    self.assertEqual(status, 400)
                    self.assertIn("登录窗口", data["error"])
            launch.assert_not_called()
            with db.session() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
                self.assertEqual(service.get_task(conn, task["id"]), before)
            login.poll.return_value = 0
            status, _ = self.request("POST", f"/api/tasks/{task['id']}/retry-failed", {})
            self.assertEqual(status, 201)
            launch.assert_called_once()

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

        # 导出 CSV 与 Excel 包含昵称、合并后手补微信及下次回访
        status, csv_body, _ = self.request("GET", "/api/leads/export?due_follow=1", raw=True)
        self.assertEqual(status, 200)
        csv_text = csv_body.decode("utf-8-sig")
        self.assertIn("真考生", csv_text)
        self.assertIn("wx_manual_01", csv_text)
        self.assertIn("下次回访", csv_text)
        self.assertIn(today, csv_text)

        status, xlsx_body, _ = self.request("GET", "/api/leads/export.xlsx?due_follow=1", raw=True)
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(xlsx_body)) as wb:
            sheet1 = wb.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn("真考生", sheet1)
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

    def test_task_batch_export_and_export_status_tracking(self) -> None:
        # 1) 创建两个采集任务：任务1 发现 A、B；任务2 发现新人 C，并给老线索 A 补充一条新评论
        with db.session() as conn:
            t1 = service.create_task(conn, {"name": "批次一", "mode": "real", "keywords": ["湖南单招"]})
            service.update_task(conn, t1["id"], status="completed", finished=True)
            t2 = service.create_task(conn, {"name": "批次二", "mode": "real", "keywords": ["长沙单招"]})
            service.update_task(conn, t2["id"], status="completed", finished=True)
            t3 = service.create_task(conn, {"name": "空批次", "mode": "real", "keywords": ["单招"]})
            service.update_task(conn, t3["id"], status="all_filtered", finished=True)
            service.ingest_records(conn, [
                {
                    "text": "2027年湖南单招怎么报名？中专生", "nickname": "批次一同学A",
                    "author_id": "batch_u_a", "author_region": "湖南·长沙",
                    "keyword": "湖南单招", "video_id": "bv_1", "douyin_id": "dy_batch_a",
                },
                {
                    "text": "明年想走单招，求湖南公办学校推荐", "nickname": "批次一同学B",
                    "author_id": "batch_u_b", "author_region": "湖南·株洲",
                    "keyword": "湖南单招", "video_id": "bv_1", "douyin_id": "dy_batch_b",
                },
            ], task_id=t1["id"])
            service.ingest_records(conn, [
                {
                    "text": "再问下长沙有哪些公办高职？", "nickname": "批次一同学A",
                    "author_id": "batch_u_a", "author_region": "湖南·长沙",
                    "keyword": "长沙单招", "video_id": "bv_2", "douyin_id": "dy_batch_a",
                },
                {
                    "text": "27届职高生想报湖南单招培训班", "nickname": "批次二新人C",
                    "author_id": "batch_u_c", "author_region": "湖南·湘潭",
                    "keyword": "长沙单招", "video_id": "bv_2", "douyin_id": "dy_batch_c",
                },
            ], task_id=t2["id"])
            t1_id, t2_id, t3_id = t1["id"], t2["id"], t3["id"]

        # 2) 验证 task_scope=new 严格跨批次去重，task_scope=all 包含老线索新评论
        st, r1_new = self.request("GET", f"/api/leads?task_id={t1_id}&task_scope=new")
        self.assertEqual(st, 200)
        self.assertEqual({i["nickname"] for i in r1_new["items"]}, {"批次一同学A", "批次一同学B"})
        self.assertTrue(all(i["first_task_id"] == t1_id and not i["is_exported"] for i in r1_new["items"]))

        st, r2_new = self.request("GET", f"/api/leads?task_id={t2_id}&task_scope=new")
        self.assertEqual(st, 200)
        self.assertEqual({i["nickname"] for i in r2_new["items"]}, {"批次二新人C"})

        st, r2_all = self.request("GET", f"/api/leads?task_id={t2_id}&task_scope=all")
        self.assertEqual(st, 200)
        self.assertEqual({i["nickname"] for i in r2_all["items"]}, {"批次一同学A", "批次二新人C"})

        # 3) 验证任务列表返回实时 batch_counts
        st, task_list = self.request("GET", "/api/tasks")
        self.assertEqual(st, 200)
        by_tid = {t["id"]: t["batch_counts"] for t in task_list["items"]}
        self.assertEqual(by_tid[t1_id]["new_leads"], 2)
        self.assertEqual(by_tid[t1_id]["unexported_new"], 2)
        self.assertEqual(by_tid[t2_id]["new_leads"], 1)
        self.assertEqual(by_tid[t2_id]["all_leads"], 2)
        self.assertEqual(by_tid[t3_id]["all_leads"], 0)

        # 4) 仅导出批次二新增 Excel：只含 C，文件名含任务号，统计按本批，且自动标记 C 为已导出
        st, xlsx_body, headers = self.request("GET", f"/api/leads/export.xlsx?task_id={t2_id}&task_scope=new", raw=True)
        self.assertEqual(st, 200)
        self.assertIn(f"task{t2_id}_new_", headers.get("Content-Disposition", ""))
        with zipfile.ZipFile(io.BytesIO(xlsx_body)) as wb:
            sheet1 = wb.read("xl/worksheets/sheet1.xml").decode("utf-8")
            sheet3 = wb.read("xl/worksheets/sheet3.xml").decode("utf-8")
            self.assertIn("批次二新人C", sheet1)
            self.assertNotIn("批次一同学A", sheet1)
            self.assertNotIn("批次一同学B", sheet1)
            self.assertIn(f"#{t2_id}", sheet3)
            self.assertIn("仅本次新增", sheet3)

        # 5) 导出状态筛选：未导出仅剩 A、B；已导出仅 C；overview 统计一致
        st, unexp = self.request("GET", "/api/leads?export_status=unexported")
        self.assertEqual(st, 200)
        self.assertEqual({i["nickname"] for i in unexp["items"]}, {"批次一同学A", "批次一同学B"})
        st, exp = self.request("GET", "/api/leads?export_status=exported")
        self.assertEqual(st, 200)
        self.assertEqual({i["nickname"] for i in exp["items"]}, {"批次二新人C"})
        c_item = exp["items"][0]
        self.assertEqual(c_item["export_count"], 1)
        self.assertTrue(c_item["is_exported"])
        self.assertIn(f"任务#{t2_id}", c_item["last_export_batch"])

        st, ov = self.request("GET", "/api/overview")
        self.assertEqual(st, 200)
        self.assertEqual(ov["kpis"]["unexported_count"], 2)
        self.assertEqual(ov["kpis"]["exported_count"], 1)

        # 6) mark_exported=0 不打标记；盲标导出默认不打标记
        st, csv_dry, _ = self.request("GET", f"/api/leads/export?task_id={t1_id}&mark_exported=0", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("批次一同学A", csv_dry.decode("utf-8-sig"))
        self.assertEqual(self.request("GET", "/api/leads?export_status=unexported")[1]["total"], 2)

        st, csv_blind, _ = self.request("GET", f"/api/leads/export?task_id={t1_id}&blind=1", raw=True)
        self.assertEqual(st, 200)
        self.assertNotIn("意向等级", csv_blind.decode("utf-8-sig").splitlines()[0])
        self.assertEqual(self.request("GET", "/api/leads?export_status=unexported")[1]["total"], 2)

        # 7) 按「仅未导出」导出 CSV：导出 A、B 并自动标记已导出，之后未导出归零
        st, csv_unexp, headers = self.request("GET", "/api/leads/export?export_status=unexported", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("unexported_", headers.get("Content-Disposition", ""))
        csv_text = csv_unexp.decode("utf-8-sig")
        self.assertIn("批次一同学A", csv_text)
        self.assertIn("批次一同学B", csv_text)
        self.assertNotIn("批次二新人C", csv_text)
        self.assertEqual(self.request("GET", "/api/leads?export_status=unexported")[1]["total"], 0)

        # 8) 批量重置为未导出 & 人工标为已导出（不影响评分和跟进状态）
        c_id = c_item["id"]
        st, res_reset = self.request("POST", "/api/leads/bulk", {"ids": [c_id], "action": "reset_exported"})
        self.assertEqual(st, 200)
        self.assertEqual(res_reset["affected"], 1)
        c_after = self.request("GET", f"/api/leads/{c_id}")[1]["lead"]
        self.assertFalse(c_after["is_exported"])
        self.assertEqual(c_after["export_count"], 0)
        self.assertEqual(c_after["status"], "new")

        st, res_mark = self.request("POST", "/api/leads/bulk", {"ids": [c_id], "action": "mark_exported"})
        self.assertEqual(st, 200)
        self.assertEqual(res_mark["affected"], 1)
        self.assertTrue(self.request("GET", f"/api/leads/{c_id}")[1]["lead"]["is_exported"])

        # 9) 历史线索 first_task_id 幂等回填校验
        with db.session() as conn:
            conn.execute("UPDATE leads SET first_task_id = NULL WHERE id = ?", (c_id,))
        db.init_db()
        with db.session() as conn:
            row = conn.execute("SELECT first_task_id FROM leads WHERE id = ?", (c_id,)).fetchone()
            self.assertEqual(row["first_task_id"], t2_id)

    def test_keyword_governance_and_yield_stats(self) -> None:
        # 1) 省内锚点判定（省份、地市、湖南高职简称 vs 泛全国词）
        for kw in ("湖南单招", "长沙单招", "株洲单招", "长沙民政单招", "湖南机电单招", "长沙卫生单招"):
            self.assertTrue(service.keyword_is_province_anchored(kw, "湖南"), kw)
        for kw in ("单招", "中专升大专", "职高升大专", "单招怎么报名", "单招备考"):
            self.assertFalse(service.keyword_is_province_anchored(kw, "湖南"), kw)

        # 2) 模拟真实采集产出：湖南单招命中 1 真人 + 1 水评 + 1 机构号；单招跑过 1 次但 0 产出
        with db.session() as conn:
            t_prod = service.create_task(conn, {"name": "精准词任务", "mode": "real", "keywords": ["湖南单招"]})
            service.update_task(conn, t_prod["id"], status="completed", finished=True)
            service.ingest_records(conn, [
                {
                    "text": "2027湖南单招怎么报名？中专生想报公办", "nickname": "真实考生小陈",
                    "author_id": "kw_real_1", "author_region": "湖南·长沙",
                    "keyword": "湖南单招", "video_id": "kv_1",
                },
                {
                    "text": "666", "nickname": "水评路人",
                    "author_id": "kw_noise_1", "author_region": "湖南·株洲",
                    "keyword": "湖南单招", "video_id": "kv_1",
                },
                {
                    "text": "欢迎咨询湖南单招保过班", "nickname": "XX单招培训老师",
                    "author_id": "kw_org_1", "author_region": "湖南·长沙",
                    "keyword": "湖南单招", "video_id": "kv_1", "is_creator": True,
                },
            ], task_id=t_prod["id"])
            t_zero = service.create_task(conn, {"name": "泛词空跑任务", "mode": "real", "keywords": ["单招"]})
            service.update_task(conn, t_zero["id"], status="all_filtered", finished=True)

        # 3) GET /api/keywords 返回产出统计、去人机真人计数、0 产出与治理汇总
        st, data = self.request("GET", "/api/keywords")
        self.assertEqual(st, 200)
        by_kw = {item["keyword"]: item for item in data["items"]}
        hn = by_kw["湖南单招"]
        self.assertTrue(hn["province_anchored"])
        self.assertEqual(hn["lead_count"], 3)
        self.assertEqual(hn["clean_lead_count"], 1)  # 自动排除水评与机构号
        self.assertEqual(hn["real_task_runs"], 1)
        self.assertEqual(hn["efficiency_status"], "productive")

        broad = by_kw["单招"]
        self.assertFalse(broad["province_anchored"])
        self.assertEqual(broad["real_task_runs"], 1)
        self.assertEqual(broad["real_lead_count"], 0)
        self.assertEqual(broad["efficiency_status"], "zero_yield")
        self.assertGreater(data["summary"]["broad_enabled"], 0)
        self.assertGreater(data["summary"]["anchored_enabled"], 0)

        # 4) 建议词全部自带本省锚点
        st, sug = self.request("GET", "/api/keywords/suggestions")
        self.assertEqual(st, 200)
        self.assertGreater(len(sug["items"]), 5)
        self.assertTrue(all(item["province_anchored"] for item in sug["items"]))
        self.assertTrue(any("长沙民政" in item["keyword"] or "湖南铁道" in item["keyword"] for item in sug["items"]))

        # 5) 一键停用泛全国词（仅停用不删除，本省精准词保持启用）
        st, res = self.request("POST", "/api/keywords/disable-broad", {})
        self.assertEqual(st, 200)
        self.assertGreater(res["disabled"], 0)
        self.assertIn("单招", res["keywords"])
        self.assertNotIn("湖南单招", res["keywords"])

        st, after = self.request("GET", "/api/keywords")
        self.assertEqual(st, 200)
        self.assertEqual(after["summary"]["broad_enabled"], 0)
        after_by_kw = {item["keyword"]: item for item in after["items"]}
        self.assertFalse(after_by_kw["单招"]["enabled"])
        self.assertTrue(after_by_kw["湖南单招"]["enabled"])

    def test_school_profile_settings_and_fit_filtering(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "株洲科技职业学院单招学费多少？想报无人机",
                    "nickname": "本校直询生", "author_id": "sf_1", "author_region": "湖南",
                    "keyword": "株洲科技职业学院", "video_id": "sfv1",
                },
                {
                    "text": "湖南单招轨道交通专业有哪些学校好考",
                    "nickname": "专业高匹配生", "author_id": "sf_2", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "sfv1",
                },
                {
                    "text": "湖南汽车工程单招大概多少分稳一点",
                    "nickname": "同城溢出生", "author_id": "sf_3", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "sfv1",
                },
                {
                    "text": "我只考公办，不想读民办大专",
                    "nickname": "排斥民办生", "author_id": "sf_4", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "sfv1",
                },
                {
                    "text": "27年湖南单招什么时候开始报名",
                    "nickname": "普通单招生", "author_id": "sf_5", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "sfv1",
                },
            ])

        # 1) 总览统计与默认院校档案
        st, ov = self.request("GET", "/api/overview")
        self.assertEqual(st, 200)
        self.assertEqual(ov["settings"]["target_school_name"], "株洲科技职业学院")
        self.assertEqual(ov["meta"]["school_profile"]["name"], "株洲科技职业学院")
        self.assertEqual(ov["kpis"]["school_direct_count"], 1)
        self.assertEqual(ov["kpis"]["school_high_count"], 1)
        self.assertEqual(ov["kpis"]["school_overflow_count"], 1)
        self.assertEqual(ov["kpis"]["school_recommended_count"], 3)
        self.assertEqual(ov["kpis"]["school_mismatch_count"], 1)

        # 2) 按 school_fit / matched_major / hide_mismatch 精确筛选
        st, res_direct = self.request("GET", "/api/leads?school_fit=direct")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in res_direct["items"]], ["本校直询生"])

        st, res_rec = self.request("GET", "/api/leads?school_fit=recommended")
        self.assertEqual(st, 200)
        self.assertEqual(
            {i["nickname"] for i in res_rec["items"]},
            {"本校直询生", "专业高匹配生", "同城溢出生"},
        )

        st, res_major = self.request("GET", f"/api/leads?matched_major={quote('轨道交通')}")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in res_major["items"]], ["专业高匹配生"])

        st, res_no_mis = self.request("GET", "/api/leads?hide_mismatch=1")
        self.assertEqual(st, 200)
        self.assertNotIn("排斥民办生", {i["nickname"] for i in res_no_mis["items"]})

        # 3) 盲标模式严格隐藏 school_fit / matched_majors 且忽略相关筛选
        st, blind_res = self.request("GET", f"/api/leads?blind=1&school_fit=direct&matched_major={quote('轨道交通')}")
        self.assertEqual(st, 200)
        self.assertEqual(blind_res["total"], 5)
        for item in blind_res["items"]:
            for hidden_key in ("school_fit", "school_fit_label", "school_fit_reasons", "matched_majors", "rejects_private"):
                self.assertNotIn(hidden_key, item)

        # 4) 修改目标院校档案后自动重算现有线索
        st, saved = self.request("PATCH", "/api/settings", {
            "target_school_name": "测试目标学院",
            "target_school_aliases": "测试目标学院, 湖南汽车工程",
        })
        self.assertEqual(st, 200)
        self.assertEqual(saved["settings"]["target_school_name"], "测试目标学院")
        st, after_direct = self.request("GET", "/api/leads?school_fit=direct")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in after_direct["items"]], ["同城溢出生"])

    def test_school_keyword_pack_and_apply_api(self) -> None:
        # 1) 本校直搜词与长株潭词均识别为省内/本校锚定词
        for kw in ("株洲科技职业学院", "株洲科技职业学院宿舍", "株洲科技职院", "长株潭单招"):
            self.assertTrue(service.keyword_is_province_anchored(kw, "湖南"), kw)

        # 2) GET /api/keywords/suggestions 返回 4 组本校专属精准词，且 100% 省内锚定
        st, sug = self.request("GET", "/api/keywords/suggestions")
        self.assertEqual(st, 200)
        groups = {item["group"] for item in sug["items"] if item.get("is_school_pack")}
        self.assertEqual(groups, {"本校直搜", "本地与保底生源", "本校优势专业", "同城竞品溢出"})
        self.assertTrue(all(item["province_anchored"] for item in sug["items"]))
        self.assertEqual(sug["summary"]["school_name"], "株洲科技职业学院")
        self.assertGreater(sug["summary"]["school_pack_total"], 15)

        # 3) 先仅应用「本校直搜」单组（不停用泛词）
        st, res_partial = self.request("POST", "/api/keywords/apply-school-pack", {
            "groups": ["本校直搜"],
            "disable_broad": False,
        })
        self.assertEqual(st, 200)
        self.assertEqual(res_partial["disabled_broad"], 0)
        self.assertIn("株洲科技职业学院", res_partial["added_keywords"])
        self.assertIn("株洲科技职业学院宿舍", res_partial["added_keywords"])

        # 把其中一个本校词先停用，验证后续一键全量配置会自动重新启用
        st, kw_data = self.request("GET", "/api/keywords")
        target_kw = next(i for i in kw_data["items"] if i["keyword"] == "株洲科技职业学院")
        self.assertTrue(target_kw["is_school_pack"])
        self.assertEqual(target_kw["school_pack_group"], "本校直搜")
        self.request("PATCH", f"/api/keywords/{target_kw['id']}", {"enabled": False})

        # 4) 一键配置全部 4 组本校专属词库并同步停用泛全国词
        st, res_all = self.request("POST", "/api/keywords/apply-school-pack", {"disable_broad": True})
        self.assertEqual(st, 200)
        self.assertGreater(res_all["added"], 10)
        self.assertIn("株洲科技职业学院", res_all["re_enabled_keywords"])
        self.assertGreater(res_all["disabled_broad"], 0)
        self.assertIn("单招", res_all["disabled_broad_keywords"])

        # 5) 校验最终词库治理汇总：泛词归零、本校词包 100% 就绪，且重复调用幂等
        st, kw_after = self.request("GET", "/api/keywords")
        self.assertEqual(st, 200)
        self.assertEqual(kw_after["summary"]["broad_enabled"], 0)
        self.assertEqual(
            kw_after["summary"]["school_pack_ready"],
            kw_after["summary"]["school_pack_total"],
        )
        st, res_idem = self.request("POST", "/api/keywords/apply-school-pack", {"disable_broad": True})
        self.assertEqual(st, 200)
        self.assertEqual(res_idem["added"], 0)
        self.assertEqual(res_idem["re_enabled"], 0)
        self.assertEqual(res_idem["disabled_broad"], 0)

    def test_target_video_parsing_and_task_creation(self) -> None:
        # 1) 多格式抖音视频链接/分享口令/纯 ID 解析与去重（自动忽略非抖音域名）
        raw_text = "\n".join([
            "https://www.douyin.com/video/7456789012345678901?is_from_webapp=1",
            "https://www.douyin.com/note/7456789012345678902",
            "https://www.douyin.com/jingxuan?modal_id=7456789012345678903",
            "7456789012345678904",
            "3.89 复制打开抖音，看看【株洲科技职业学院作品】 https://v.douyin.com/iRNabc12/ 07/14",
            "https://www.douyin.com/video/7456789012345678901",  # 重复应去重
            "https://example.com/video/7456789012345678999",     # 非抖音域名应忽略
        ])
        parsed = service.parse_douyin_video_targets(raw_text, default_label="株科官号视频")
        self.assertEqual(len(parsed), 5)
        self.assertEqual(
            [item["video_id"] for item in parsed[:4]],
            ["7456789012345678901", "7456789012345678902", "7456789012345678903", "7456789012345678904"],
        )
        self.assertEqual(parsed[4]["video_id"], "")
        self.assertEqual(parsed[4]["url"], "https://v.douyin.com/iRNabc12/")
        self.assertTrue(all(item["keyword"] == "株科官号视频" for item in parsed))

        # 2) demo 模式传 target_videos 应报错；无效链接应报错
        with db.session() as conn:
            with self.assertRaises(service.ServiceError):
                service.create_task(conn, {
                    "mode": "demo",
                    "keywords": [],
                    "target_videos": "https://www.douyin.com/video/7456789012345678901",
                })
            with self.assertRaises(service.ServiceError):
                service.create_task(conn, {
                    "mode": "real",
                    "keywords": [],
                    "target_videos": "https://example.com/not-douyin",
                })

            # 3) 纯指定视频定向任务（允许不选关键词）
            t = service.create_task(conn, {
                "mode": "real",
                "keywords": [],
                "target_videos": raw_text,
                "target_video_label": "株科官号视频",
            })
            self.assertEqual(t["keywords"], [])
            self.assertIn("定向挖评 (5个视频)", t["name"])
            self.assertEqual(len(t["config"]["target_videos"]), 5)

            # 4) 模拟短链定向视频失败后，重试任务应完整保留短链 URL 且不强塞关键词
            service.update_task(
                conn, t["id"], status="partial_success", finished=True,
                failed_items=[
                    {
                        "type": "video",
                        "keyword": "株科官号视频",
                        "video_id": "",
                        "url": "https://v.douyin.com/iRNabc12/",
                        "reason": "短链解析超时",
                    }
                ],
            )
            retry = service.create_retry_task(conn, t["id"])
            self.assertEqual(retry["config"]["retry_keywords"], [])
            self.assertEqual(len(retry["config"]["retry_videos"]), 1)
            self.assertEqual(retry["config"]["retry_videos"][0]["url"], "https://v.douyin.com/iRNabc12/")
            service.update_task(conn, retry["id"], status="stopped", finished=True)

    def test_comment_freshness_filter_and_active_days_query(self) -> None:
        from datetime import datetime, timedelta, timezone
        now_utc = datetime.now(timezone.utc)
        fresh_ts = (now_utc - timedelta(days=3)).isoformat(timespec="seconds")
        stale_ts = (now_utc - timedelta(days=95)).isoformat(timespec="seconds")

        with db.session() as conn:
            # 1) 创建任务默认 comment_max_age_days=30，也支持自定义 14 / 0
            t_default = service.create_task(conn, {"mode": "real", "keywords": ["株洲科技职业学院"]})
            self.assertEqual(t_default["config"]["comment_max_age_days"], 30)
            service.update_task(conn, t_default["id"], status="completed", finished=True)

            # 2) ingest_records 开启 30 天评论新鲜度过滤：仅保留 3 天前评论，拦掉 95 天前老评论
            stats = service.ingest_records(conn, [
                {
                    "text": "2027株洲科技职业学院学费多少", "nickname": "新鲜考生",
                    "author_id": "fresh_u1", "author_region": "湖南",
                    "keyword": "株洲科技职业学院", "video_id": "fv1",
                    "comment_published_at": fresh_ts,
                },
                {
                    "text": "去年问的株洲科技职业学院宿舍怎么样", "nickname": "三个月前老评论",
                    "author_id": "stale_u1", "author_region": "湖南",
                    "keyword": "株洲科技职业学院", "video_id": "fv1",
                    "comment_published_at": stale_ts,
                },
            ], task_id=t_default["id"], comment_max_age_days=30)
            self.assertEqual(stats["new_leads"], 1)
            self.assertEqual(stats["filtered_old"], 1)

            # 3) 不限时间导入一条 95 天前老线索，验证线索池 active_days=30 筛选仅返回新鲜考生
            service.ingest_records(conn, [{
                "text": "半年前问的湖南单招学校", "nickname": "历史老线索",
                "author_id": "old_lead_u2", "author_region": "湖南",
                "keyword": "湖南单招", "video_id": "fv2",
                "comment_published_at": stale_ts,
            }], comment_max_age_days=0)

        st, recent = self.request("GET", "/api/leads?active_days=30")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in recent["items"]], ["新鲜考生"])

        # 4) 全部为超期老评论时，任务终态判定为 all_filtered
        status, reason, _msg = service.evaluate_task_outcome({
            "search_hits": 2, "videos_attempted": 2, "videos_succeeded": 2,
            "videos_failed": 0, "comments_seen": 10, "new_leads": 0,
            "filtered_old": 10,
        })
        self.assertEqual(status, "all_filtered")
        self.assertIn("超期老评论 10 条", reason)

    def test_watched_videos_crud_and_one_click_scan(self) -> None:
        # 1) 批量加入常盯视频（支持图文 /note/ + 短链 + 分享口令，自动去重）
        st, added = self.request("POST", "/api/watched-videos", {
            "urls": (
                "https://www.douyin.com/note/7456789012345678910\n"
                "复制打开抖音 https://v.douyin.com/watchShort1/ 看看株洲科技职业学院\n"
                "https://www.douyin.com/video/7456789012345678910"
            ),
            "label": "本校官号爆款",
            "note": "每日回扫新生提问",
        })
        self.assertEqual(st, 201)
        self.assertEqual(added["added"], 2)
        self.assertEqual(len(added["items"]), 2)

        st, listed = self.request("GET", "/api/watched-videos")
        self.assertEqual(st, 200)
        self.assertEqual(len(listed["items"]), 2)
        short_item = next(i for i in listed["items"] if not i["video_id"])
        note_item = next(i for i in listed["items"] if i["video_id"] == "7456789012345678910")

        # 2) 停用其中一条后，一键回扫仅包含启用项，且默认 mode=real、keywords=[]、skip_recent_hours=0、comment_max_age_days=14
        st, toggled = self.request("PATCH", f"/api/watched-videos/{short_item['id']}", {"enabled": False})
        self.assertEqual(st, 200)
        self.assertFalse(toggled["item"]["enabled"])

        st, scan_res = self.request("POST", "/api/watched-videos/scan", {
            "auto_start": False,
            "comment_max_age_days": 14,
            "max_comments": 60,
        })
        self.assertEqual(st, 201)
        task = scan_res["task"]
        self.assertEqual(task["mode"], "real")
        self.assertEqual(task["keywords"], [])
        self.assertEqual(task["config"]["comment_max_age_days"], 14)
        self.assertEqual(task["config"]["skip_recent_hours"], 0)
        self.assertEqual(len(task["config"]["target_videos"]), 1)
        self.assertEqual(task["config"]["target_videos"][0]["video_id"], "7456789012345678910")

        # 清理刚预留的 queued 任务避免影响后续测试
        with db.session() as conn:
            service.update_task(conn, task["id"], status="stopped", finished=True)
            # 3) 验证采集完成后自动更新 scan_count、last_scanned_at 并为短链回填 video_id
            service.mark_watched_video_scanned(
                conn, video_id="7456789012345678999", url=short_item["url"],
            )

        st, after_scan = self.request("GET", "/api/watched-videos")
        self.assertEqual(st, 200)
        updated_short = next(i for i in after_scan["items"] if i["id"] == short_item["id"])
        self.assertEqual(updated_short["video_id"], "7456789012345678999")
        self.assertEqual(updated_short["scan_count"], 1)
        self.assertTrue(updated_short["last_scanned_at"])

        # 4) 删除常盯视频
        st, _ = self.request("DELETE", f"/api/watched-videos/{note_item['id']}")
        self.assertEqual(st, 200)
        st, final_list = self.request("GET", "/api/watched-videos")
        self.assertEqual(len(final_list["items"]), 1)

    def test_bulk_force_delete_real_leads_and_empty_trash_api(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "株洲单招怎么报名1", "nickname": "真实保留", "author_id": "fd_keep", "author_region": "湖南", "keyword": "株洲单招", "video_id": "v_fd1"},
                {"text": "株洲单招怎么报名2", "nickname": "真实直删", "author_id": "fd_del", "author_region": "湖南", "keyword": "株洲单招", "video_id": "v_fd1"},
                {"text": "株洲单招怎么报名3", "nickname": "回收站待清空", "author_id": "fd_trash", "author_region": "湖南", "keyword": "株洲单招", "video_id": "v_fd1"},
            ], comment_max_age_days=0)
            rows = {
                r["nickname"]: int(r["id"])
                for r in conn.execute("SELECT id, nickname FROM leads WHERE nickname IN ('真实保留','真实直删','回收站待清空')").fetchall()
            }

        # 1) 直接批量彻底删除活跃真实线索（一步删除，不经过回收站）
        st, res = self.request("POST", "/api/leads/bulk", {
            "ids": [rows["真实直删"]],
            "action": "force_delete",
        })
        self.assertEqual(st, 200)
        self.assertEqual(res["affected"], 1)

        # 2) 移入回收站后，一键清空回收站只清回收站，不伤活跃真实线索
        st, _ = self.request("POST", "/api/leads/bulk", {
            "ids": [rows["回收站待清空"]],
            "action": "delete",
        })
        self.assertEqual(st, 200)
        st, empty_res = self.request("POST", "/api/leads/trash/empty", {})
        self.assertEqual(st, 200)
        self.assertGreaterEqual(empty_res["affected"], 1)

        with db.session() as conn:
            self.assertIsNotNone(conn.execute("SELECT id FROM leads WHERE id = ?", (rows["真实保留"],)).fetchone())
            self.assertIsNone(conn.execute("SELECT id FROM leads WHERE id = ?", (rows["真实直删"],)).fetchone())
            self.assertIsNone(conn.execute("SELECT id FROM leads WHERE id = ?", (rows["回收站待清空"],)).fetchone())

    def test_export_school_fit_columns_hide_mismatch_and_backup_no_mark(self) -> None:
        with db.session() as conn:
            t = service.create_task(conn, {"name": "导出细节验证批次", "mode": "real", "keywords": ["湖南单招"]})
            service.update_task(conn, t["id"], status="completed", finished=True)
            service.ingest_records(conn, [
                {
                    "text": "246可以去大众传媒学数字媒体技术吗？",
                    "nickname": "数媒高匹配生", "author_id": "exp_fit_1", "author_region": "湖南",
                    "keyword": "湖南单招民办推荐", "video_id": "v_ef1",
                },
                {
                    "text": "我只考公办，绝对不去民办学校",
                    "nickname": "排斥民办慎跟生", "author_id": "exp_fit_2", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "v_ef1",
                },
            ], task_id=t["id"], comment_max_age_days=0)

        # 1) 全库备份导出（mark_exported=0）不得污染导出状态，且包含「本校适配度」「匹配专业群」列
        st, csv_bytes, _ = self.request("GET", "/api/leads/export?mark_exported=0", raw=True)
        self.assertEqual(st, 200)
        csv_text = csv_bytes.decode("utf-8-sig")
        self.assertIn("本校适配度", csv_text)
        self.assertIn("匹配专业群", csv_text)
        self.assertIn("人工智能与数字技术", csv_text)
        st, xlsx_backup, _ = self.request("GET", "/api/leads/export.xlsx?mark_exported=0", raw=True)
        self.assertEqual(st, 200)
        with db.session() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM leads WHERE export_count > 0").fetchone()[0]
            self.assertEqual(cnt, 0)

        # 2) 任务批次导出勾选 hide_mismatch=1：排除排斥民办线索，且仅将本次导出线索标为已导出
        st, xlsx_batch, _ = self.request(
            "GET", f"/api/leads/export.xlsx?task_id={t['id']}&task_scope=new&hide_mismatch=1", raw=True
        )
        self.assertEqual(st, 200)
        with zipfile.ZipFile(io.BytesIO(xlsx_batch)) as zf:
            sheet1 = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            sheet3 = zf.read("xl/worksheets/sheet3.xml").decode("utf-8")
            self.assertIn("本校适配度", sheet1)
            self.assertIn("匹配专业群", sheet1)
            self.assertIn("数媒高匹配生", sheet1)
            self.assertNotIn("排斥民办慎跟生", sheet1)
            self.assertIn("排除排斥民办/慎跟=是", sheet3)
        with db.session() as conn:
            exp_nicks = {
                r["nickname"]
                for r in conn.execute("SELECT nickname FROM leads WHERE export_count > 0").fetchall()
            }
            self.assertEqual(exp_nicks, {"数媒高匹配生"})

        # 3) 盲标导出严格隐藏「本校适配度」「匹配专业群」
        st, blind_csv, _ = self.request("GET", "/api/leads/export?blind=1", raw=True)
        self.assertEqual(st, 200)
        blind_text = blind_csv.decode("utf-8-sig")
        self.assertNotIn("本校适配度", blind_text)
        self.assertNotIn("匹配专业群", blind_text)


if __name__ == "__main__":
    unittest.main()
