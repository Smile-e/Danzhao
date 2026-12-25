from __future__ import annotations

import csv
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from app import db, service
from app.server import RadarServer


class ReviewFixesRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-review-fix-")
        db.DB_PATH = Path(self._tmpdir.name) / "review.db"
        db.init_db()
        self.server = RadarServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        self.thread.start()

    def tearDown(self) -> None:
        self.server.task_manager.shutdown()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def request(self, method: str, path: str, body=None, raw: bool = False):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = resp.read()
                if raw:
                    return resp.status, payload, dict(resp.headers)
                return resp.status, json.loads(payload.decode("utf-8"))
        except urllib.error.HTTPError as err:
            payload = err.read()
            if raw:
                return err.code, payload, dict(err.headers)
            return err.code, json.loads(payload.decode("utf-8"))

    def test_p0_trash_export_rejected_and_filtered_xlsx_stats_and_lead_id(self) -> None:
        """P0：回收站导出被明确拒绝且不污染在库记录导出次数；筛选导出带线索ID且 Excel 分类统计与明细一致。"""
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "2027湖南单招怎么报名？我想报株洲科技职业学院计算机专业，请问学费多少",
                    "nickname": "在库甲同学",
                    "sec_uid": "MS4wLjABAAAA_review_a",
                    "author_region": "湖南·长沙",
                    "video_id": "v_rev_1",
                },
                {
                    "text": "666",
                    "nickname": "在库丙同学",
                    "sec_uid": "MS4wLjABAAAA_review_c",
                    "author_region": "湖南·衡阳",
                    "video_id": "v_rev_2",
                },
                {
                    "text": "2027湖南单招推荐学校",
                    "nickname": "回收站乙同学",
                    "sec_uid": "MS4wLjABAAAA_review_b",
                    "author_region": "湖南·株洲",
                    "video_id": "v_rev_3",
                },
            ])
            rows = {r["nickname"]: int(r["id"]) for r in conn.execute("SELECT id, nickname FROM leads").fetchall()}
            service.trash_leads(conn, [rows["回收站乙同学"]], reason="test")

        # 1) 回收站列表只显示乙
        st, trash_list = self.request("GET", "/api/leads?deleted=1")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in trash_list["items"]], ["回收站乙同学"])

        # 2) 带 deleted=1 的 CSV 和 XLSX 导出必须拒绝（HTTP 400），且甲和乙的 export_count 保持为 0
        st_csv, err_csv = self.request("GET", "/api/leads/export?deleted=1")
        self.assertEqual(st_csv, 400)
        self.assertIn("回收站", err_csv.get("error", ""))

        st_xlsx, err_xlsx = self.request("GET", "/api/leads/export.xlsx?deleted=1")
        self.assertEqual(st_xlsx, 400)
        self.assertIn("回收站", err_xlsx.get("error", ""))

        with db.session() as conn:
            counts = {
                r["nickname"]: int(r["export_count"])
                for r in conn.execute("SELECT nickname, export_count FROM leads").fetchall()
            }
            self.assertEqual(counts["在库甲同学"], 0)
            self.assertEqual(counts["在库丙同学"], 0)
            self.assertEqual(counts["回收站乙同学"], 0)

        # 3) 按 grade=A 导出：CSV/XLSX 均包含「线索ID」且 ID 集合与筛选结果一致，非命中行 export_count 仍为 0
        st_list, grade_a_list = self.request("GET", "/api/leads?grade=A")
        self.assertEqual(st_list, 200)
        expected_ids = {int(i["id"]) for i in grade_a_list["items"]}
        self.assertEqual(expected_ids, {rows["在库甲同学"]})

        st_c, csv_bytes, _ = self.request("GET", "/api/leads/export?grade=A", raw=True)
        self.assertEqual(st_c, 200)
        csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
        id_idx = csv_rows[0].index("线索ID")
        exported_csv_ids = {int(r[id_idx]) for r in csv_rows[1:]}
        self.assertEqual(exported_csv_ids, expected_ids)

        st_x, xlsx_bytes, _ = self.request("GET", "/api/leads/export.xlsx?grade=A&mark_exported=0", raw=True)
        self.assertEqual(st_x, 200)
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as wb:
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            sheet1 = ET.fromstring(wb.read("xl/worksheets/sheet1.xml"))
            s1_rows = [["".join(c.itertext()) for c in r] for r in sheet1.findall(".//s:row", ns)]
            x_id_idx = s1_rows[0].index("线索ID")
            self.assertEqual({int(r[x_id_idx]) for r in s1_rows[1:]}, expected_ids)

            # Excel Sheet 2「分类统计」必须严格按本次导出的 1 条 A 级线索统计，不得混入未导出的 C 级线索
            sheet2 = ET.fromstring(wb.read("xl/worksheets/sheet2.xml"))
            s2_rows = [["".join(c.itertext()) for c in r] for r in sheet2.findall(".//s:row", ns)]
            grade_map = {r[1]: int(r[2]) for r in s2_rows[1:] if len(r) >= 3 and r[0] == "意向等级"}
            self.assertEqual(grade_map.get("A 高意向"), 1)
            self.assertEqual(grade_map.get("C 低意向"), 0)

        with db.session() as conn:
            counts_after = {
                r["nickname"]: int(r["export_count"])
                for r in conn.execute("SELECT nickname, export_count FROM leads").fetchall()
            }
            self.assertEqual(counts_after["在库甲同学"], 1)
            self.assertEqual(counts_after["在库丙同学"], 0)
            self.assertEqual(counts_after["回收站乙同学"], 0)

    def test_p1_task_region_four_combinations_and_xhs_fallback(self) -> None:
        """P1：验证全局×任务属地开关的四种组合（含省内、省外、属地未知与小红书文本推断）。"""
        def sample_records(tag: str):
            return [
                {
                    "platform": "douyin",
                    "text": f"2027湖南单招怎么报名 {tag}",
                    "nickname": f"湖南生_{tag}",
                    "sec_uid": f"MS4wLjABAAAA_hn_{tag}",
                    "author_region": "湖南·长沙",
                    "video_id": f"v_hn_{tag}",
                },
                {
                    "platform": "douyin",
                    "text": f"2027单招咨询 {tag}",
                    "nickname": f"湖北生_{tag}",
                    "sec_uid": f"MS4wLjABAAAA_hb_{tag}",
                    "author_region": "湖北·武汉",
                    "video_id": f"v_hb_{tag}",
                },
                {
                    "platform": "douyin",
                    "text": f"单招怎么考 {tag}",
                    "nickname": f"未知属地_{tag}",
                    "sec_uid": f"MS4wLjABAAAA_unk_{tag}",
                    "author_region": "",
                    "video_id": f"v_unk_{tag}",
                },
                {
                    "platform": "xiaohongshu",
                    "text": f"请问2027湖南单招学费多少 {tag}",
                    "nickname": f"小红书文本湖南_{tag}",
                    "author_id": f"xhs_fb_{tag}",
                    "author_region": "",
                    "note_region_hint": "湖南",
                    "video_id": f"note_fb_{tag}",
                },
            ]

        # 组合 1：全局开 + 任务开 -> 强制仅保留湖南 + 小红书文本推断
        with db.session() as conn:
            service.save_settings(conn, {"province": "湖南", "only_target_province": True, "xhs_allow_text_region_fallback": True})
            t1 = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招"], "only_target_province": True})
            self.assertTrue(t1["config"]["only_target_province"])
            self.assertEqual(t1["config"]["target_province"], "湖南")
            self.assertTrue(t1["config"]["region_locked_by_global"])
            st1 = service.ingest_records(conn, sample_records("c1"), task_id=t1["id"])
            self.assertEqual(st1["new_leads"], 2)
            self.assertEqual(st1["filtered_region"], 2)
            service.update_task(conn, t1["id"], status="completed", finished=True)

        # 组合 2：全局开 + 任务试图关 -> 全局强制不做跨省，任务快照锁定为 True，入库仍过滤湖北与未知
        with db.session() as conn:
            t2 = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招"], "only_target_province": False})
            self.assertTrue(t2["config"]["only_target_province"])
            self.assertTrue(t2["config"]["region_locked_by_global"])
            st2 = service.ingest_records(conn, sample_records("c2"), task_id=t2["id"])
            self.assertEqual(st2["new_leads"], 2)
            self.assertEqual(st2["filtered_region"], 2)
            service.update_task(conn, t2["id"], status="completed", finished=True)

        # 组合 3：全局关 + 任务开 -> 任务快照为 True，入库按任务快照过滤湖北与未知
        with db.session() as conn:
            service.save_settings(conn, {"only_target_province": False})
            t3 = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招"], "only_target_province": True})
            self.assertTrue(t3["config"]["only_target_province"])
            self.assertFalse(t3["config"]["region_locked_by_global"])
            st3 = service.ingest_records(conn, sample_records("c3"), task_id=t3["id"])
            self.assertEqual(st3["new_leads"], 2)
            self.assertEqual(st3["filtered_region"], 2)
            service.update_task(conn, t3["id"], status="completed", finished=True)

        # 组合 4：全局关 + 任务关 -> 任务快照为 False，省内/省外/未知全部放行入库
        with db.session() as conn:
            t4 = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招"], "only_target_province": False})
            self.assertFalse(t4["config"]["only_target_province"])
            st4 = service.ingest_records(conn, sample_records("c4"), task_id=t4["id"])
            self.assertEqual(st4["new_leads"], 4)
            self.assertEqual(st4["filtered_region"], 0)
            service.update_task(conn, t4["id"], status="completed", finished=True)

    def test_p1_identity_batch_scope_matches_list_filters(self) -> None:
        """P1：批量补全预览与创建严格遵守当前筛选的 platform / exact_douyin_id / deleted，与列表一致。"""
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "platform": "douyin",
                    "text": "2027湖南单招怎么报名",
                    "nickname": "昵称叫hn_only",
                    "sec_uid": "MS4wLjABAAAA_id_match_1",
                    "author_region": "湖南·长沙",
                    "video_id": "v_id_1",
                },
                {
                    "platform": "douyin",
                    "text": "湖南单招咨询",
                    "nickname": "已有号同学",
                    "douyin_id": "real_dy_888",
                    "sec_uid": "MS4wLjABAAAA_id_match_2",
                    "author_region": "湖南·株洲",
                    "video_id": "v_id_2",
                },
                {
                    "platform": "xiaohongshu",
                    "text": "2027湖南单招咨询",
                    "nickname": "小红书同学",
                    "author_id": "xhs_only_1",
                    "author_region": "湖南·湘潭",
                    "video_id": "note_id_1",
                },
                {
                    "platform": "douyin",
                    "text": "2027湖南单招回收站",
                    "nickname": "回收站抖音同学",
                    "sec_uid": "MS4wLjABAAAA_id_trash",
                    "author_region": "湖南·长沙",
                    "video_id": "v_id_3",
                },
            ])
            trash_id = conn.execute("SELECT id FROM leads WHERE nickname = '回收站抖音同学'").fetchone()["id"]
            service.trash_leads(conn, [int(trash_id)], reason="test")

            # 1) 筛选小红书：列表没有抖音线索，预览必须为 0
            pv_xhs = service.preview_identity_batch(conn, {
                "scope_type": "filters",
                "filters": {"platform": "xiaohongshu"},
            })
            self.assertEqual(pv_xhs["total_candidates"], 0)
            self.assertEqual(pv_xhs["eligible"], 0)
            with self.assertRaises(service.ServiceError):
                service.create_identity_batch_job(conn, {
                    "scope_type": "filters",
                    "filters": {"platform": "xiaohongshu"},
                    "preview_signature": pv_xhs["preview_signature"],
                })

            # 2) 筛选回收站：预览必须为 0，创建必须拒绝
            pv_trash = service.preview_identity_batch(conn, {
                "scope_type": "filters",
                "filters": {"deleted": "1"},
            })
            self.assertEqual(pv_trash["total_candidates"], 0)
            self.assertEqual(pv_trash["eligible"], 0)
            with self.assertRaises(service.ServiceError):
                service.create_identity_batch_job(conn, {
                    "scope_type": "filters",
                    "filters": {"deleted": "1"},
                    "preview_signature": pv_trash["preview_signature"],
                })

            # 3) 精确抖音号搜索仅匹配昵称时（原始 filters 或已规范化 douyin_id）：列表为 0，预览必须为 0
            list_exact = service.list_leads(conn, douyin_id="昵称叫hn_only")
            self.assertEqual(list_exact["total"], 0)
            pv_exact_raw = service.preview_identity_batch(conn, {
                "scope_type": "filters",
                "filters": {"q": "昵称叫hn_only", "exact_douyin_id": True},
            })
            self.assertEqual(pv_exact_raw["total_candidates"], 0)
            self.assertEqual(pv_exact_raw["eligible"], 0)

            pv_exact_norm = service.preview_identity_batch(conn, {
                "scope_type": "filters",
                "filters": {"douyin_id": "昵称叫hn_only"},
            })
            self.assertEqual(pv_exact_norm["total_candidates"], 0)
            self.assertEqual(pv_exact_norm["eligible"], 0)

            # 4) 筛选抖音平台：命中 2 条在库抖音线索，其中 1 条可补全、1 条已获取自动跳过
            pv_dy = service.preview_identity_batch(conn, {
                "scope_type": "filters",
                "filters": {"platform": "douyin"},
            })
            self.assertEqual(pv_dy["total_candidates"], 2)
            self.assertEqual(pv_dy["eligible"], 1)
            self.assertEqual(pv_dy["skipped"], 1)

    def test_overview_read_does_not_write_or_bump_scoring_sequence(self) -> None:
        """读请求 overview() 连续调用 10 次不得写入 scoring_rule_versions 或推高 sqlite_sequence。"""
        with db.session() as conn:
            row_before = conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'scoring_rule_versions'"
            ).fetchone()
            seq_before = int(row_before["seq"]) if row_before else 0
            count_before = int(conn.execute("SELECT COUNT(*) FROM scoring_rule_versions").fetchone()[0])
            self.assertGreaterEqual(count_before, 3)

        for _ in range(10):
            st, data = self.request("GET", "/api/overview")
            self.assertEqual(st, 200)
            self.assertTrue(data.get("ok"))

        with db.session() as conn:
            row_after = conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'scoring_rule_versions'"
            ).fetchone()
            seq_after = int(row_after["seq"]) if row_after else 0
            self.assertEqual(seq_after, seq_before)

    def test_sqlite_full_backup_and_restore_preserves_all_tables(self) -> None:
        """全库 SQLite 在线备份与恢复：完整保留线索、回收站、评论证据、跟进历史、人工标注、任务与配置。"""
        with db.session() as conn:
            service.save_settings(conn, {"target_year": 2028, "school_name": "测试单招院校"})
            t = service.create_task(conn, {"mode": "real", "keywords": ["湖南单招"]})
            service.update_task(conn, t["id"], status="completed", finished=True)
            service.ingest_records(conn, [
                {
                    "text": "2028湖南单招报名株洲科技职业学院计算机",
                    "nickname": "备份在库生",
                    "sec_uid": "MS4wLjABAAAA_bak_1",
                    "author_region": "湖南·长沙",
                    "video_id": "v_bak_1",
                },
                {
                    "text": "2028湖南单招回收站测试",
                    "nickname": "备份回收站生",
                    "sec_uid": "MS4wLjABAAAA_bak_2",
                    "author_region": "湖南·株洲",
                    "video_id": "v_bak_2",
                },
            ], task_id=t["id"])
            ids = {r["nickname"]: int(r["id"]) for r in conn.execute("SELECT id, nickname FROM leads").fetchall()}
            service.update_lead(conn, ids["备份在库生"], {"status": "following", "note": "已加微信"})
            service.set_annotation(conn, ids["备份在库生"], {"label": "high_intent", "note": "人工复核高意向"})
            service.trash_leads(conn, [ids["备份回收站生"]], reason="test")

        # 1) 下载 SQLite 全库备份
        st, backup_bytes, headers = self.request("GET", "/api/system/backup", raw=True)
        self.assertEqual(st, 200)
        self.assertTrue(backup_bytes.startswith(b"SQLite format 3\x00"))
        self.assertEqual(headers.get("X-Backup-Integrity"), "ok")

        # 2) 非法文件必须被拒绝
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/system/restore?preview=1",
            data=b"not a sqlite file",
            headers={"Content-Type": "application/octet-stream"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad_req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

        # 3) 模拟数据清空/篡改当前库
        with db.session() as conn:
            conn.executescript(
                "DELETE FROM lead_annotations; DELETE FROM follow_logs; DELETE FROM evidences; "
                "DELETE FROM leads; DELETE FROM tasks;"
            )
            service.save_settings(conn, {"target_year": 2035})

        # 4) 预览恢复：只读校验，返回表记录数对比且不改当前空库
        pv_req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/system/restore?preview=1",
            data=backup_bytes,
            headers={"Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(pv_req, timeout=15) as resp:
            pv = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(pv["ok"])
        self.assertEqual(pv["integrity"], "ok")
        self.assertEqual(pv["backup_counts"]["leads"], 2)
        self.assertEqual(pv["backup_counts"]["evidences"], 2)
        self.assertEqual(pv["backup_counts"]["follow_logs"], 2)
        self.assertEqual(pv["backup_counts"]["lead_annotations"], 1)
        self.assertEqual(pv["backup_counts"]["tasks"], 1)
        self.assertEqual(pv["current_counts"]["leads"], 0)

        # 5) 执行正式恢复并核对全部表与完整性
        apply_req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/system/restore",
            data=backup_bytes,
            headers={"Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(apply_req, timeout=15) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["integrity"], "ok")
        self.assertTrue((db.DB_PATH.parent / res["safety_backup_name"]).exists())

        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM leads WHERE deleted_at = ''").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM leads WHERE deleted_at != ''").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM evidences").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM follow_logs").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM lead_annotations").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            self.assertEqual(db.get_settings(conn)["target_year"], 2028)

    def test_admissions_export_preview_distinguishes_dm_open_vs_unknown(self) -> None:
        """招生专用导出预览：区分优先跟进与全部复核、展示各等级与确认可私信/未检测/关私信人数。"""
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "2027湖南单招怎么报名？想报株洲科技职业学院计算机专业，请问学费多少",
                    "nickname": "A级可私信",
                    "sec_uid": "MS4wLjABAAAA_exp_open",
                    "author_region": "湖南·长沙",
                    "video_id": "v_ex1",
                },
                {
                    "text": "2027湖南单招怎么报名？想报株洲科技职业学院无人机专业，分数线多少",
                    "nickname": "A级未检测",
                    "sec_uid": "MS4wLjABAAAA_exp_unk",
                    "author_region": "湖南·株洲",
                    "video_id": "v_ex2",
                },
                {
                    "text": "2027湖南单招怎么报名？想报株洲科技职业学院汽车专业，学费多少",
                    "nickname": "A级关私信",
                    "sec_uid": "MS4wLjABAAAA_exp_res",
                    "author_region": "湖南·湘潭",
                    "video_id": "v_ex3",
                },
                {
                    "text": "666",
                    "nickname": "C级水评",
                    "sec_uid": "MS4wLjABAAAA_exp_c",
                    "author_region": "湖南·衡阳",
                    "video_id": "v_ex4",
                },
            ])
            ids = {r["nickname"]: int(r["id"]) for r in conn.execute("SELECT id, nickname FROM leads").fetchall()}
            service.bulk_leads(conn, [ids["A级可私信"]], "dm_status", "open")
            service.bulk_leads(conn, [ids["A级关私信"]], "dm_status", "restricted")

        # 优先跟进（排除关私信）：命中 A级可私信(open) + A级未检测(unknown)，明确分开计数
        st, pv = self.request(
            "GET",
            "/api/leads/export/preview?grade=S,A&status=new&export_status=unexported&hide_noise=1&hide_creator=1&hide_dm_restricted=1&mark_exported=1",
        )
        self.assertEqual(st, 200)
        self.assertEqual(pv["total"], 2)
        self.assertEqual(pv["dm_counts"]["open"], 1)
        self.assertEqual(pv["dm_counts"]["unknown"], 1)
        self.assertEqual(pv["dm_counts"]["restricted"], 0)
        self.assertTrue(pv["will_mark_exported"])

        # 优先跟进（仅确认可私信）：仅 1 人
        st2, pv_open = self.request(
            "GET",
            "/api/leads/export/preview?grade=S,A&status=new&export_status=unexported&hide_noise=1&hide_creator=1&dm_status=open&mark_exported=1",
        )
        self.assertEqual(st2, 200)
        self.assertEqual(pv_open["total"], 1)
        self.assertEqual(pv_open["dm_counts"]["open"], 1)
        self.assertEqual(pv_open["dm_counts"]["unknown"], 0)

        # 全部复核（不改导出状态）：4 人，will_mark_exported=False
        st3, pv_all = self.request("GET", "/api/leads/export/preview?mark_exported=0")
        self.assertEqual(st3, 200)
        self.assertEqual(pv_all["total"], 4)
        self.assertFalse(pv_all["will_mark_exported"])

        # 回收站预览必须拒绝
        st4, err_trash = self.request("GET", "/api/leads/export/preview?deleted=1")
        self.assertEqual(st4, 400)
        self.assertIn("回收站", err_trash.get("error", ""))

    def test_backfill_by_lead_id_preserves_notes_and_history_and_updates_conversion_rankings(self) -> None:
        """按稳定线索 ID 回填跟进结果（含冲突预览、保留原备注与历史）并驱动转化排行。"""
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "platform": "douyin",
                    "text": "2027湖南单招怎么报名？想报株洲科技职业学院计算机专业",
                    "nickname": "回填同学甲",
                    "sec_uid": "MS4wLjABAAAA_bf_1",
                    "author_region": "湖南·长沙",
                    "keyword": "株洲科技职业学院",
                    "video_id": "v_bf1",
                },
                {
                    "platform": "xiaohongshu",
                    "text": "请问2027湖南单招无人机专业怎么样",
                    "nickname": "回填同学乙",
                    "author_id": "xhs_bf_2",
                    "author_region": "湖南·株洲",
                    "keyword": "湖南单招无人机",
                    "video_id": "n_bf2",
                },
                {
                    "platform": "douyin",
                    "text": "湖南单招咨询",
                    "nickname": "回收站同学丙",
                    "sec_uid": "MS4wLjABAAAA_bf_3",
                    "author_region": "湖南·湘潭",
                    "keyword": "湖南单招",
                    "video_id": "v_bf3",
                },
            ])
            ids = {r["nickname"]: int(r["id"]) for r in conn.execute("SELECT id, nickname FROM leads").fetchall()}
            service.update_lead(conn, ids["回填同学甲"], {"status": "contacted", "note": "首次电话已接通"})
            service.trash_leads(conn, [ids["回收站同学丙"]], reason="test")

        csv_backfill = (
            "线索ID,昵称,跟进状态,有效咨询,无效原因,下次回访,报名结果,私信状态,跟进备注,手机号\n"
            f"{ids['回填同学甲']},回填同学甲,已转化,是,,2026-12-30,已缴费报名,可私信,家长已确认来校,13900139000\n"
            f"{ids['回填同学乙']},写错的昵称,无效,否,只考虑公办,,,关私信,暂不跟进,\n"
            f"{ids['回收站同学丙']},回收站同学丙,跟进中,,,,,,,\n"
            "99999,不存在同学,已联系,,,,,,,\n"
        )

        # 1) 预览冲突：甲有备注差异提示但可更新；乙因昵称不一致被拦截跳过；丙在回收站跳过；99999 不存在跳过
        st, pv = self.request("POST", "/api/leads/backfill/preview", {
            "filename": "followup.csv",
            "csv_text": csv_backfill,
            "skip_nickname_mismatch": True,
        })
        self.assertEqual(st, 200)
        self.assertEqual(pv["summary"]["updatable"], 1)
        self.assertEqual(pv["summary"]["skipped_errors"], 3)
        by_id = {it["lead_id"]: it for it in pv["items"]}
        self.assertEqual(by_id[ids["回填同学甲"]]["action"], "update")
        self.assertTrue(any(c["type"] == "note_conflict" for c in by_id[ids["回填同学甲"]]["conflicts"]))
        self.assertEqual(by_id[ids["回填同学乙"]]["action"], "skip_conflict")
        self.assertEqual(by_id[ids["回收站同学丙"]]["action"], "error")

        # 2) 执行回填（允许乙在人工确认后关闭跳过昵称不一致 -> 更新甲与乙两条）
        st_apply, applied = self.request("POST", "/api/leads/backfill/apply", {
            "filename": "followup.csv",
            "csv_text": csv_backfill,
            "skip_nickname_mismatch": False,
        })
        self.assertEqual(st_apply, 200)
        self.assertEqual(applied["updated"], 2)
        self.assertEqual(applied["skipped"], 2)

        with db.session() as conn:
            lead_a = service.get_lead(conn, ids["回填同学甲"])
            self.assertEqual(lead_a["status"], "converted")
            # 原备注必须被保留，并追加了结构化回填信息与新备注
            self.assertIn("首次电话已接通", lead_a["note"])
            self.assertIn("有效咨询:是", lead_a["note"])
            self.assertIn("报名结果:已缴费报名", lead_a["note"])
            self.assertIn("家长已确认来校", lead_a["note"])
            self.assertIn("13900139000", lead_a["contact"]["phones"])
            self.assertEqual(lead_a["dm_status"], "open")
            # 原有跟进日志保留，且新增了 excel_backfill 日志
            logs = conn.execute("SELECT action_type FROM follow_logs WHERE lead_id = ? ORDER BY id", (ids["回填同学甲"],)).fetchall()
            action_types = [r["action_type"] for r in logs]
            self.assertGreaterEqual(len(action_types), 2)
            self.assertIn("excel_backfill", action_types)

            lead_b = service.get_lead(conn, ids["回填同学乙"])
            self.assertEqual(lead_b["status"], "invalid")
            self.assertIn("无效原因:只考虑公办", lead_b["note"])
            self.assertEqual(lead_b["dm_status"], "restricted")

        # 3) 验证转化排行接口（漏斗、渠道、关键词、等级、盲标隔离）
        st_conv, conv = self.request("GET", "/api/analytics/conversion")
        self.assertEqual(st_conv, 200)
        self.assertEqual(conv["funnel"]["total"], 2)
        self.assertEqual(conv["funnel"]["followed"], 2)
        self.assertEqual(conv["funnel"]["converted"], 1)
        self.assertEqual(conv["funnel"]["invalid"], 1)
        self.assertEqual(conv["by_keyword"][0]["keyword"], "株洲科技职业学院")
        self.assertEqual(conv["by_keyword"][0]["converted"], 1)
        self.assertEqual(conv["by_platform"][0]["platform"], "douyin")
        self.assertEqual(conv["by_platform"][0]["converted"], 1)
        self.assertTrue(len(conv["by_grade"]) >= 1)

        # 盲标模式下转化排行不得泄露自动等级与专业群
        st_blind, conv_blind = self.request("GET", "/api/analytics/conversion?blind=1")
        self.assertEqual(st_blind, 200)
        self.assertEqual(conv_blind["by_grade"], [])
        self.assertEqual(conv_blind["by_major"], [])


if __name__ == "__main__":
    unittest.main()
