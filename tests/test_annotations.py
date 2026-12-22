from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-annotation-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-annotation-test.db")

from app import db, service  # noqa: E402
from app.demo import seed_demo  # noqa: E402
from app.server import RadarServer  # noqa: E402

LABELS = ["high_intent", "normal_consult", "invalid", "peer_org", "non_target", "unknown"]


def record(uid: str, text: str, region: str = "湖南", mode: str = "real", **extra):
    item = {
        "text": text, "nickname": f"用户{uid}", "author_id": uid, "author_region": region,
        "keyword": "湖南单招", "video_id": f"v_{uid}", "data_mode": mode,
    }
    item.update(extra)
    return item


class AnnotationBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        db.init_db()
        cls.server = RadarServer(("127.0.0.1", 0))
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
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
                "DELETE FROM lead_annotations; DELETE FROM follow_logs; DELETE FROM evidences; DELETE FROM leads; "
                "DELETE FROM tasks; DELETE FROM keywords; DELETE FROM settings;"
            )
        db.init_db()

    # ---- helpers ----
    def with_conn(self, fn):
        with db.session() as conn:
            return fn(conn)

    def add_leads(self, specs):
        """specs: list of (uid, text, region, mode). Returns mapping uid -> lead id."""
        records = [record(uid, text, region, mode) for uid, text, region, mode in specs]
        # 外省真实线索默认会被采集端按“仅目标省份”过滤：这里临时放开，构造好后恢复为湖南
        with db.session() as conn:
            conn.execute("UPDATE settings SET value = 'false' WHERE key = 'only_target_province'")
            service.ingest_records(conn, records)
            conn.execute("UPDATE settings SET value = 'true' WHERE key = 'only_target_province'")
            conn.execute("UPDATE settings SET value = '湖南' WHERE key = 'province'")
        ids = {}
        with db.session() as conn:
            for uid, *_ in specs:
                row = conn.execute(
                    "SELECT id FROM leads WHERE platform_user_id = ? OR unique_key LIKE ? ORDER BY id DESC LIMIT 1",
                    (uid, f"%{uid}%"),
                ).fetchone()
                self.assertIsNotNone(row, f"lead for {uid} not created")
                ids[uid] = int(row["id"])
        return ids

    def add_timed_leads(self, records):
        """按原始记录（可带 captured_at / comment_published_at / data_mode）入库，返回 author_id -> lead id。"""
        with db.session() as conn:
            conn.execute("UPDATE settings SET value = 'false' WHERE key = 'only_target_province'")
            service.ingest_records(conn, records)
            conn.execute("UPDATE settings SET value = 'true' WHERE key = 'only_target_province'")
            conn.execute("UPDATE settings SET value = '湖南' WHERE key = 'province'")
        ids = {}
        with db.session() as conn:
            for rec in records:
                uid = rec["author_id"]
                row = conn.execute(
                    "SELECT id FROM leads WHERE platform_user_id = ? ORDER BY id DESC LIMIT 1", (uid,)
                ).fetchone()
                self.assertIsNotNone(row, f"lead for {uid} not created")
                ids[uid] = int(row["id"])
        return ids

    def force_grade(self, lead_id: int, grade: str, score: int = None) -> None:
        scores = {"A": 80, "B": 40, "C": 5}
        with db.session() as conn:
            conn.execute("UPDATE leads SET grade = ?, score = ? WHERE id = ?", (grade, score if score is not None else scores[grade], lead_id))

    def request(self, method: str, path: str, payload=None, raw: bool = False):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urlopen(req, timeout=10) as response:
                body = response.read()
                if raw:
                    return response.status, body, dict(response.headers)
                return response.status, json.loads(body.decode("utf-8"))
        except HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))


class AnnotationCrudTests(AnnotationBase):
    def setUp(self) -> None:
        super().setUp()
        self.ids = self.add_leads([
            ("u_a", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("u_b", "湖南单招资料在哪领", "湖南", "real"),
        ])
        self.lead = self.ids["u_a"]

    def test_six_labels_valid_and_persisted(self) -> None:
        for label in LABELS:
            ann = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": label}))
            self.assertEqual(ann["label"], label)
            self.assertEqual(ann["label_key"], label)
            self.assertEqual(ann["label_text"], service.ANNOTATION_LABELS[label])
            fetched = self.with_conn(lambda c: service.get_annotation(c, self.lead))
            self.assertEqual(fetched["label"], label)
        self.assertEqual(set(service.ANNOTATION_LABELS), set(LABELS))

    def test_invalid_label_and_bad_payloads(self) -> None:
        with self.assertRaises(service.ServiceError) as ctx:
            self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "bogus"}))
        self.assertEqual(str(ctx.exception), "人工标签无效，必须是六类之一")
        for bad in ("", None, "高意向"):
            with self.assertRaises(service.ServiceError):
                self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": bad}))
        with self.assertRaises(service.ServiceError) as ctx:
            self.with_conn(lambda c: service.set_annotation(c, self.lead, ["high_intent"]))
        self.assertEqual(str(ctx.exception), "标注内容格式错误")
        # 失败写入不得留下任何标注
        self.assertIsNone(self.with_conn(lambda c: service.get_annotation(c, self.lead)))

    def test_missing_and_non_integer_lead(self) -> None:
        with self.assertRaises(service.ServiceError) as ctx:
            self.with_conn(lambda c: service.set_annotation(c, 999999, {"label": "high_intent"}))
        self.assertEqual(str(ctx.exception), "线索不存在")
        with self.assertRaises(service.ServiceError) as ctx:
            self.with_conn(lambda c: service.set_annotation(c, "abc", {"label": "high_intent"}))
        self.assertEqual(str(ctx.exception), "线索 ID 必须是整数")
        with self.assertRaises(service.ServiceError) as ctx:
            self.with_conn(lambda c: service.get_annotation(c, 999999))
        self.assertEqual(str(ctx.exception), "线索不存在")

    def test_update_keeps_created_at_and_bumps_revision(self) -> None:
        first = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "normal_consult", "note": "初次判断", "annotator": "张老师"}))
        self.assertEqual(first["revision"], 1)
        self.assertTrue(first["created_at"])
        self.assertEqual(first["note"], "初次判断")
        time.sleep(0.01)
        second = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "high_intent", "note": "复核改为高意向"}))
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertGreaterEqual(second["updated_at"], first["updated_at"])
        # 未传 annotator 时保留旧值
        self.assertEqual(second["annotator"], "张老师")
        self.assertEqual(second["label"], "high_intent")
        self.assertEqual(second["label_text"], "高意向")
        # 只改备注也递增 revision
        third = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"note": "只改备注"}))
        self.assertEqual(third["revision"], 3)
        self.assertEqual(third["label"], "high_intent")
        self.assertEqual(third["note"], "只改备注")
        rows = self.with_conn(lambda c: c.execute("SELECT COUNT(*) AS c FROM lead_annotations").fetchone()["c"])
        self.assertEqual(rows, 1)

    def test_note_and_annotator_length_limits(self) -> None:
        ann = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "invalid", "note": "长" * 1500, "annotator": "名" * 100}))
        self.assertEqual(len(ann["note"]), 1000)
        self.assertEqual(len(ann["annotator"]), 60)
        self.assertEqual(ann["label_text"], "无效线索")

    def test_delete_is_idempotent_and_recreate_starts_at_revision_one(self) -> None:
        self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "high_intent", "note": "x", "annotator": "y"}))
        self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "unknown"}))
        self.assertTrue(self.with_conn(lambda c: service.delete_annotation(c, self.lead)))
        self.assertFalse(self.with_conn(lambda c: service.delete_annotation(c, self.lead)))
        self.assertIsNone(self.with_conn(lambda c: service.get_annotation(c, self.lead)))
        again = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "peer_org"}))
        self.assertEqual(again["revision"], 1)
        self.assertEqual(again["note"], "")
        self.assertEqual(again["annotator"], "")
        with self.assertRaises(service.ServiceError):
            self.with_conn(lambda c: service.delete_annotation(c, "abc"))

    def test_annotation_is_independent_from_rescore_and_reingest(self) -> None:
        ann = self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "peer_org", "note": "其实是同行", "annotator": "李老师"}))
        # 重新评分
        self.with_conn(lambda c: service.rescore_all(c))
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.lead))["label"], "peer_org")
        # 重复采集同一评论
        with db.session() as conn:
            service.ingest_records(conn, [record("u_a", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real")])
        # 采集新评论触发重评
        with db.session() as conn:
            service.ingest_records(conn, [record("u_a", "有没有 2027 年湖南单招的报名时间？", "湖南", "real", video_id="v_u_a2")])
        after = self.with_conn(lambda c: service.get_annotation(c, self.lead))
        self.assertEqual(after["label"], "peer_org")
        self.assertEqual(after["note"], "其实是同行")
        self.assertEqual(after["annotator"], "李老师")
        self.assertEqual(after["revision"], ann["revision"])

    def test_annotation_survives_update_trash_restore_and_purge_cascades(self) -> None:
        self.with_conn(lambda c: service.set_annotation(c, self.lead, {"label": "high_intent", "note": "n", "annotator": "a"}))
        self.with_conn(lambda c: service.update_lead(c, self.lead, {"status": "contacted", "note": "已加微信", "next_follow_at": "2026-01-05"}))
        self.with_conn(lambda c: service.update_lead(c, self.lead, {"manual_contact": {"phones": ["13800000000"], "wechat": ["wx_test"], "qq": []}}))
        self.with_conn(lambda c: service.update_lead(c, self.lead, {"manual_creator": True}))
        self.with_conn(lambda c: service.update_lead(c, self.lead, {"manual_creator": False}))
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.lead))["label"], "high_intent")
        self.with_conn(lambda c: service.trash_leads(c, [self.lead]))
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.lead))["label"], "high_intent")
        self.with_conn(lambda c: service.restore_leads(c, [self.lead]))
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.lead))["note"], "n")
        # 未在回收站的线索不允许彻底删除，标注也仍在
        self.with_conn(lambda c: service.purge_leads(c, [self.lead]))
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.lead))["note"], "n")
        self.with_conn(lambda c: service.trash_leads(c, [self.lead]))
        self.with_conn(lambda c: service.purge_leads(c, [self.lead]))
        row = self.with_conn(lambda c: c.execute("SELECT COUNT(*) AS c FROM lead_annotations WHERE lead_id = ?", (self.lead,)).fetchone()["c"])
        self.assertEqual(row, 0)

    def test_delete_demo_data_cascades_annotations(self) -> None:
        self.with_conn(lambda c: seed_demo(c))
        demo_ids = self.with_conn(lambda c: [int(r["id"]) for r in c.execute("SELECT id FROM leads WHERE data_mode = 'demo'").fetchall()])
        self.assertTrue(demo_ids)
        self.with_conn(lambda c: service.set_annotation(c, demo_ids[0], {"label": "normal_consult"}))
        self.with_conn(lambda c: service.delete_demo_data(c))
        left = self.with_conn(lambda c: c.execute("SELECT COUNT(*) AS c FROM lead_annotations WHERE lead_id = ?", (demo_ids[0],)).fetchone()["c"])
        self.assertEqual(left, 0)

    def test_table_is_created_and_empty_on_fresh_db(self) -> None:
        with db.session() as conn:
            names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("lead_annotations", names)
            sql = " ".join(conn.execute("SELECT sql FROM sqlite_master WHERE name = 'lead_annotations'").fetchone()["sql"].split())
            self.assertIn("CHECK(label IN ('high_intent','normal_consult','invalid','peer_org','non_target','unknown'))", sql)
            # CHECK 约束兜底：直接写非法标签必须被数据库拒绝
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO lead_annotations(lead_id, label, note, annotator, created_at, updated_at, revision) VALUES (?,?,?,?,?,?,?)",
                    (self.lead, "bogus", "", "", "2026-01-01 00:00:00", "2026-01-01 00:00:00", 1),
                )
            conn.rollback()


class EvaluationTests(AnnotationBase):
    """构造：湖南真实 A/B/C 各若干 + 外省真实 + 演示数据，验证范围、比率与误判/漏判口径。"""

    def setUp(self) -> None:
        super().setUp()
        self.ids = self.add_leads([
            ("a1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("a2", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("a3", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("a4", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("b1", "湖南单招资料在哪领", "湖南", "real"),
            ("b2", "湖南单招资料在哪领", "湖南", "real"),
            ("b3", "湖南单招资料在哪领", "湖南", "real"),
            ("c1", "湖南单招保过，内部名额有限，欢迎咨询，招代理", "湖南", "real"),
            ("c2", "湖南单招保过，内部名额有限，欢迎咨询，招代理", "湖南", "real"),
            ("out1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "广东", "real"),
            ("demo1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "广东", "demo"),
        ])
        self.force_grade(self.ids["a1"], "A"); self.force_grade(self.ids["a2"], "A")
        self.force_grade(self.ids["a3"], "A"); self.force_grade(self.ids["a4"], "A")
        self.force_grade(self.ids["b1"], "B"); self.force_grade(self.ids["b2"], "B"); self.force_grade(self.ids["b3"], "B")
        self.force_grade(self.ids["c1"], "C"); self.force_grade(self.ids["c2"], "C")
        self.force_grade(self.ids["out1"], "A"); self.force_grade(self.ids["demo1"], "A")

    def mark(self, uid: str, label: str) -> None:
        self.with_conn(lambda c: service.set_annotation(c, self.ids[uid], {"label": label}))

    def test_empty_scope_rates_are_none_not_zero_division(self) -> None:
        ev = self.with_conn(lambda c: service.annotation_evaluation(c))
        self.assertEqual(ev["total"], 9)  # 9 湖南真实；演示数据隔离
        self.assertEqual(ev["annotated"], 0)
        self.assertEqual(ev["unannotated"], 9)
        self.assertEqual(ev["valid_annotated"], 0)
        self.assertEqual(ev["overall"]["valid_annotated"], 0)
        self.assertIsNone(ev["high_intent_rate"])
        self.assertEqual(ev["coverage"], 0.0)
        for g in ("A", "B", "C"):
            self.assertIsNone(ev["grades"][g]["high_intent_rate"])
            self.assertEqual(ev["grades"][g]["valid_annotated"], 0)
            self.assertEqual(ev["grades"][g]["coverage"], 0.0)
        self.assertEqual(ev["misjudged"]["false_positive_total"], 0)
        self.assertEqual(ev["misjudged"]["missed_total"], 0)
        self.assertFalse(ev["blind"])

    def test_rates_misjudged_and_missed(self) -> None:
        # A：1 高意向、1 普通咨询、1 无法判断、1 无效线索
        self.mark("a1", "high_intent"); self.mark("a2", "normal_consult"); self.mark("a3", "unknown"); self.mark("a4", "invalid")
        # B：1 高意向（漏判）、1 同行机构、1 未标注
        self.mark("b1", "high_intent"); self.mark("b2", "peer_org")
        # C：1 高意向（漏判）、1 未标注
        self.mark("c1", "high_intent")
        ev = self.with_conn(lambda c: service.annotation_evaluation(c))
        self.assertEqual(ev["total"], 9)
        self.assertEqual(ev["annotated"], 7)
        self.assertEqual(ev["unannotated"], 2)
        self.assertEqual(ev["coverage"], round(7 / 9, 4))
        self.assertEqual(ev["high_intent"], 3)
        # 有效标注 = 已标注 - 无法判断 = 7 - 1 = 6；高意向精确率 = 3 / 6
        self.assertEqual(ev["valid_annotated"], 6)
        self.assertEqual(ev["high_intent_rate"], round(3 / 6, 4))

        a = ev["grades"]["A"]
        self.assertEqual((a["total"], a["annotated"], a["unannotated"]), (4, 4, 0))
        self.assertEqual(a["labels"], {"high_intent": 1, "normal_consult": 1, "invalid": 1, "peer_org": 0, "non_target": 0, "unknown": 1})
        self.assertEqual(a["high_intent"], 1)
        self.assertEqual(a["valid_annotated"], 3)
        self.assertEqual(a["high_intent_rate"], round(1 / 3, 4))  # 分母 = 有效标注 3，不含 unknown
        self.assertEqual(a["coverage"], 1.0)
        b = ev["grades"]["B"]
        self.assertEqual((b["total"], b["annotated"], b["unannotated"]), (3, 2, 1))
        self.assertEqual(b["valid_annotated"], 2)
        self.assertEqual(b["high_intent_rate"], 0.5)
        self.assertEqual(b["coverage"], round(2 / 3, 4))
        c = ev["grades"]["C"]
        self.assertEqual((c["total"], c["annotated"], c["unannotated"]), (2, 1, 1))
        self.assertEqual(c["valid_annotated"], 1)
        self.assertEqual(c["high_intent_rate"], 1.0)
        self.assertEqual(c["coverage"], 0.5)
        # overall 与顶层一致
        self.assertEqual(ev["overall"]["annotated"], 7)
        self.assertEqual(ev["overall"]["valid_annotated"], 6)
        self.assertEqual(ev["overall"]["high_intent_rate"], round(3 / 6, 4))
        # 误判：自动 A 且人工明确判为误判 = 普通咨询 + 无效线索 = 2；无法判断单列，不计入误判
        m = ev["misjudged"]
        self.assertEqual(m["false_positive_total"], 2)
        self.assertEqual(m["unknown_total"], 1)
        self.assertEqual(m["false_positive_labels"], {"normal_consult": 1, "invalid": 1, "peer_org": 0, "non_target": 0})
        self.assertNotIn("unknown", m["false_positive_labels"])
        self.assertNotIn("high_intent", m["false_positive_labels"])
        self.assertEqual(m["false_positive_total"], sum(m["false_positive_labels"].values()))
        self.assertEqual(m["false_positive_total"], a["annotated"] - a["labels"]["high_intent"] - a["labels"]["unknown"])
        # 漏判：自动 B/C 但人工高意向
        self.assertEqual(m["missed_total"], 2)
        self.assertEqual(m["missed_labels"], {"B": 1, "C": 1})
        self.assertIn("无法判断", m["definition"]["false_positive"])
        self.assertIn("不计入", m["definition"]["false_positive"])
        self.assertIn("有效标注", m["definition"]["high_intent_rate"])
        self.assertIn("无法判断", m["definition"]["high_intent_rate"])
        self.assertIn("无法判断", m["definition"]["missed"])
        self.assertIn("不计入", m["definition"]["missed"])
        self.assertEqual(ev["scope"]["province"], "湖南")
        self.assertTrue(ev["scope"]["deleted_excluded"])
        self.assertEqual(ev["scope"]["data_mode"], "real")
        self.assertTrue(ev["scope"]["excluded_demo"])
        self.assertIn("真实", ev["scope"]["description"])
        self.assertNotIn("始终纳入", ev["scope"]["description"])

    def test_scope_excludes_other_province_deleted_and_demo(self) -> None:
        self.mark("out1", "high_intent")  # 外省真实：不应计入
        self.mark("demo1", "normal_consult")  # 演示数据：不纳入评估
        self.mark("c2", "high_intent")
        self.with_conn(lambda c: service.trash_leads(c, [self.ids["c2"]]))  # 软删：不计入
        ev = self.with_conn(lambda c: service.annotation_evaluation(c))
        self.assertEqual(ev["total"], 8)  # 9 条湖南真实 - c2 已软删；演示不纳入
        self.assertEqual(ev["annotated"], 0)  # 外省真实、演示、已软删都不计入
        self.assertEqual(ev["unannotated"], 8)
        self.assertEqual(ev["grades"]["A"]["labels"]["normal_consult"], 0)
        self.assertEqual(ev["grades"]["A"]["labels"]["high_intent"], 0)
        self.assertEqual(ev["grades"]["C"]["annotated"], 0)
        self.assertEqual(ev["misjudged"]["false_positive_total"], 0)
        self.assertEqual(ev["misjudged"]["missed_total"], 0)
        self.assertEqual(ev["labels"]["normal_consult"], 0)
        self.assertEqual(ev["labels"]["high_intent"], 0)
        # 关闭仅目标省份后范围扩大到全部省份真实线索
        self.with_conn(lambda c: c.execute("UPDATE settings SET value = 'false' WHERE key = 'only_target_province'"))
        ev2 = self.with_conn(lambda c: service.annotation_evaluation(c))
        self.assertEqual(ev2["total"], 9)  # 10 条真实 - c2 已软删；演示仍不纳入
        self.assertEqual(ev2["annotated"], 1)  # 仅 out1（外省真实）
        self.assertEqual(ev2["grades"]["A"]["labels"]["high_intent"], 1)
        self.assertEqual(ev2["grades"]["C"]["annotated"], 0)  # 已软删的 c2 仍不计入
        self.assertEqual(ev2["labels"]["normal_consult"], 0)  # 演示标注仍不计入
        self.assertEqual(ev2["misjudged"]["false_positive_total"], 0)
        self.assertEqual(ev2["scope"]["only_target_province"], False)

    def test_blind_evaluation_hides_totals_grades_and_misjudgement(self) -> None:
        self.mark("a1", "high_intent"); self.mark("b2", "peer_org")
        ev = self.with_conn(lambda c: service.annotation_evaluation(c, blind="1"))
        self.assertTrue(ev["blind"])
        self.assertEqual(set(ev.keys()), {"scope", "blind", "label_options", "annotated", "unannotated", "labels"})
        for hidden in ("total", "grades", "overall", "misjudged", "high_intent", "high_intent_rate", "coverage"):
            self.assertNotIn(hidden, ev)
        self.assertEqual(ev["annotated"], 2)
        self.assertEqual(ev["unannotated"], 7)
        self.assertEqual(ev["labels"]["high_intent"], 1)
        self.assertEqual(ev["labels"]["peer_org"], 1)
        self.assertEqual([o["key"] for o in ev["label_options"]], LABELS)
        # 盲标返回键集合固定，不因口径扩展泄露 valid_annotated / 精确率等派生统计
        self.assertNotIn("valid_annotated", ev)

    def test_unknown_only_and_mixed_unknown_excluded_from_denominator_and_misjudgement(self) -> None:
        # A：2 条无法判断、1 条高意向；B：1 条无法判断、1 条高意向；C：1 条无法判断、1 条普通咨询
        self.mark("a1", "high_intent"); self.mark("a2", "unknown"); self.mark("a3", "unknown")
        self.mark("b1", "high_intent"); self.mark("b2", "unknown")
        self.mark("c1", "unknown"); self.mark("c2", "normal_consult")
        ev = self.with_conn(lambda c: service.annotation_evaluation(c))
        self.assertEqual(ev["annotated"], 7)
        self.assertEqual(ev["labels"]["unknown"], 4)
        self.assertEqual(ev["valid_annotated"], 3)  # 7 - 4
        self.assertEqual(ev["high_intent"], 2)
        self.assertEqual(ev["high_intent_rate"], round(2 / 3, 4))
        self.assertEqual(ev["coverage"], round(7 / 9, 4))  # 覆盖率分母仍是评估范围总数
        a = ev["grades"]["A"]
        self.assertEqual((a["annotated"], a["valid_annotated"], a["high_intent_rate"]), (3, 1, 1.0))
        b = ev["grades"]["B"]
        self.assertEqual((b["annotated"], b["valid_annotated"], b["high_intent_rate"]), (2, 1, 1.0))
        c = ev["grades"]["C"]
        # C：无法判断 + 普通咨询 → 有效标注 1、高意向 0 → 精确率 0.0；覆盖率仍按已标注 2/2
        self.assertEqual((c["annotated"], c["valid_annotated"], c["labels"]["unknown"]), (2, 1, 1))
        self.assertEqual(c["high_intent_rate"], 0.0)
        self.assertEqual(c["coverage"], 1.0)
        m = ev["misjudged"]
        # unknown_total 只统计自动 A 类的“无法判断”，B/C 的无法判断不混入
        self.assertEqual(m["unknown_total"], 2)
        self.assertEqual(m["false_positive_total"], 0)  # A 类没有明确误判
        self.assertEqual(sum(m["false_positive_labels"].values()), 0)
        self.assertEqual(m["missed_total"], 1)  # 仅 b1（B 类高意向）；C 类普通咨询/无法判断不算漏判
        self.assertEqual(m["missed_labels"], {"B": 1, "C": 0})

    def test_all_unknown_annotations_yield_zero_valid_and_none_rate(self) -> None:
        for uid in ("a1", "a2", "b1", "c1"):
            self.mark(uid, "unknown")
        ev = self.with_conn(lambda c: service.annotation_evaluation(c))
        self.assertEqual(ev["annotated"], 4)
        self.assertEqual(ev["valid_annotated"], 0)
        self.assertIsNone(ev["high_intent_rate"])
        self.assertEqual(ev["coverage"], round(4 / 9, 4))  # 无法判断计入标注进度
        for g in ("A", "B", "C"):
            self.assertEqual(ev["grades"][g]["valid_annotated"], 0)
            self.assertIsNone(ev["grades"][g]["high_intent_rate"])
        self.assertEqual(ev["misjudged"]["false_positive_total"], 0)
        self.assertEqual(ev["misjudged"]["unknown_total"], 2)  # 仅 A 类的两条
        self.assertEqual(ev["misjudged"]["missed_total"], 0)

    def test_http_evaluation_matches_service_and_excludes_demo(self) -> None:
        self.mark("a1", "high_intent"); self.mark("a2", "unknown"); self.mark("a3", "normal_consult")
        self.mark("b1", "high_intent"); self.mark("demo1", "normal_consult"); self.mark("out1", "invalid")
        status, data = self.request("GET", "/api/annotations/evaluation")
        self.assertEqual(status, 200); self.assertTrue(data["ok"])
        ev = self.with_conn(lambda c: service.annotation_evaluation(c))
        for key in ("total", "annotated", "unannotated", "valid_annotated", "high_intent", "high_intent_rate", "coverage", "labels", "grades", "misjudged", "scope", "overall", "label_options", "blind"):
            self.assertEqual(data[key], ev[key], f"http field {key} differs from service")
        self.assertEqual(data["misjudged"]["definition"], ev["misjudged"]["definition"])
        self.assertEqual(data["total"], 9)
        self.assertEqual(data["valid_annotated"], 3)  # high(a1) + normal(a3) + high(b1)
        self.assertEqual(data["high_intent_rate"], round(2 / 3, 4))
        self.assertEqual(data["misjudged"]["false_positive_total"], 1)
        self.assertEqual(data["misjudged"]["unknown_total"], 1)
        self.assertNotIn("unknown", data["misjudged"]["false_positive_labels"])
        self.assertEqual(data["grades"]["A"]["high_intent_rate"], 0.5)  # 1 / (3 - 1)
        # 演示/外省标注不影响任何字段
        status, blind = self.request("GET", "/api/annotations/evaluation?blind=1")
        self.assertEqual(status, 200); self.assertTrue(blind["blind"])
        self.assertEqual(set(blind.keys()), {"ok", "scope", "blind", "label_options", "annotated", "unannotated", "labels"})
        self.assertEqual(blind["annotated"], 4)  # 仅真实湖南：a1 a2 a3 b1
        self.assertEqual(blind["unannotated"], 5)
        self.assertEqual(blind["labels"]["normal_consult"], 1)  # demo 的 normal_consult 不计入
        self.assertEqual(blind["labels"]["invalid"], 0)  # out1 不计入


class BlindAndFilterTests(AnnotationBase):
    def setUp(self) -> None:
        super().setUp()
        self.ids = self.add_leads([
            ("a1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("b1", "湖南单招资料在哪领", "湖南", "real"),
            ("c1", "湖南单招保过，内部名额有限，欢迎咨询，招代理", "湖南", "real"),
        ])
        self.force_grade(self.ids["a1"], "A", 99); self.force_grade(self.ids["b1"], "B", 44); self.force_grade(self.ids["c1"], "C", 3)
        # 控制采集时间，验证盲标排序只看采集时间
        with db.session() as conn:
            conn.execute("UPDATE leads SET last_collected_at = '2026-01-03 10:00:00' WHERE id = ?", (self.ids["c1"],))
            conn.execute("UPDATE leads SET last_collected_at = '2026-01-02 10:00:00' WHERE id = ?", (self.ids["a1"],))
            conn.execute("UPDATE leads SET last_collected_at = '2026-01-01 10:00:00' WHERE id = ?", (self.ids["b1"],))

    def test_blind_list_and_detail_strip_auto_fields(self) -> None:
        with db.session() as conn:
            data = service.list_leads(conn, blind="1", sort="score")
            self.assertTrue(data["blind"])
            self.assertEqual([int(i["id"]) for i in data["items"]], [self.ids["c1"], self.ids["a1"], self.ids["b1"]])
            for item in data["items"]:
                self.assertTrue(item["blind"])
                for field in service.BLIND_HIDDEN_FIELDS:
                    self.assertNotIn(field, item, f"blind list leaks {field}")
                for kept in ("id", "nickname", "ip_location", "contact", "manual_contact", "annotation", "latest_text", "evidence_count", "status", "last_collected_at"):
                    self.assertIn(kept, item)
            detail = service.get_lead(conn, self.ids["a1"], blind="1")
            self.assertTrue(detail["blind"])
            for field in service.BLIND_HIDDEN_FIELDS:
                self.assertNotIn(field, detail, f"blind detail leaks {field}")
            self.assertTrue(detail["evidences"])
            # 非盲标仍返回完整字段
            full = service.get_lead(conn, self.ids["a1"])
            self.assertEqual(full["grade"], "A")
            self.assertEqual(full["score"], 99)
            self.assertNotIn("blind", full)
            # 盲标列表仍支持人工标注筛选
            service.set_annotation(conn, self.ids["b1"], {"label": "peer_org"})
            filtered = service.list_leads(conn, blind="1", annotation="annotated")
            self.assertEqual([int(i["id"]) for i in filtered["items"]], [self.ids["b1"]])
            self.assertEqual(filtered["items"][0]["annotation"]["label"], "peer_org")

    def test_annotation_filters_and_validation(self) -> None:
        with db.session() as conn:
            service.set_annotation(conn, self.ids["a1"], {"label": "high_intent"})
            service.set_annotation(conn, self.ids["b1"], {"label": "unknown"})
            self.assertEqual(service.list_leads(conn, annotation="annotated")["total"], 2)
            self.assertEqual([int(i["id"]) for i in service.list_leads(conn, annotation="unannotated")["items"]], [self.ids["c1"]])
            self.assertEqual(service.list_leads(conn, annotation_label="high_intent")["total"], 1)
            self.assertEqual(service.list_leads(conn, annotation_label="high_intent,unknown")["total"], 2)
            self.assertEqual(service.list_leads(conn, annotation="annotated", annotation_label="unknown")["total"], 1)
            # 非法标签键按“未指定标签过滤”处理（忽略），不会误把线索全部排除
            self.assertEqual(service.list_leads(conn, annotation_label="bogus")["total"], 3)
            self.assertEqual(service.list_leads(conn, annotation_label="high_intent,bogus")["total"], 1)
            # 标注删除后回到未标注
            service.delete_annotation(conn, self.ids["a1"])
            self.assertEqual(service.list_leads(conn, annotation="unannotated")["total"], 2)
            self.assertEqual(service.list_leads(conn, annotation_label="high_intent")["total"], 0)
            # 软删线索保留标注
            service.trash_leads(conn, [self.ids["b1"]])
            self.assertEqual(service.list_leads(conn, deleted="1", annotation="annotated")["total"], 1)
            self.assertEqual(service.get_annotation(conn, self.ids["b1"])["label"], "unknown")

    def test_http_annotation_routes(self) -> None:
        lead = self.ids["a1"]
        status, data = self.request("GET", f"/api/leads/{lead}/annotation")
        self.assertEqual(status, 200); self.assertTrue(data["ok"]); self.assertIsNone(data["annotation"])
        status, data = self.request("PUT", f"/api/leads/{lead}/annotation", {"label": "high_intent", "note": "电话确认", "annotator": "王老师"})
        self.assertEqual(status, 200)
        self.assertEqual(data["annotation"]["label"], "high_intent")
        self.assertEqual(data["annotation"]["label_text"], "高意向")
        self.assertEqual(data["annotation"]["revision"], 1)
        status, data = self.request("PATCH", f"/api/leads/{lead}/annotation", {"label": "peer_org", "note": "实为机构"})
        self.assertEqual(status, 200)
        self.assertEqual(data["annotation"]["revision"], 2)
        self.assertEqual(data["annotation"]["annotator"], "王老师")
        status, data = self.request("GET", f"/api/leads/{lead}")
        self.assertEqual(status, 200)
        self.assertEqual(data["lead"]["annotation"]["label"], "peer_org")
        status, data = self.request("PUT", f"/api/leads/{lead}/annotation", {"label": "not_a_label"})
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])
        self.assertIn("人工标签无效", data["error"])
        status, data = self.request("PUT", "/api/leads/999999/annotation", {"label": "high_intent"})
        self.assertEqual(status, 400); self.assertIn("线索不存在", data["error"])
        status, data = self.request("DELETE", f"/api/leads/{lead}/annotation")
        self.assertEqual(status, 200); self.assertTrue(data["deleted"])
        status, data = self.request("DELETE", f"/api/leads/{lead}/annotation")
        self.assertEqual(status, 200); self.assertFalse(data["deleted"])
        status, data = self.request("GET", f"/api/leads/{lead}/annotation")
        self.assertIsNone(data["annotation"])

    def test_http_blind_mode(self) -> None:
        lead = self.ids["a1"]
        status, data = self.request("GET", "/api/leads?blind=1&sort=score")
        self.assertEqual(status, 200)
        self.assertTrue(data["blind"])
        self.assertEqual([int(i["id"]) for i in data["items"]], [self.ids["c1"], self.ids["a1"], self.ids["b1"]])
        item = [i for i in data["items"] if int(i["id"]) == lead][0]
        for field in service.BLIND_HIDDEN_FIELDS:
            self.assertNotIn(field, item)
        status, data = self.request("GET", f"/api/leads/{lead}?blind=1")
        self.assertEqual(status, 200)
        for field in service.BLIND_HIDDEN_FIELDS:
            self.assertNotIn(field, data["lead"])
        self.assertTrue(data["lead"]["blind"])
        # PATCH 在盲标下返回脱敏对象，但写入生效
        status, data = self.request("PATCH", f"/api/leads/{lead}?blind=1", {"status": "contacted", "note": "盲标中先标记跟进"})
        self.assertEqual(status, 200)
        self.assertEqual(data["lead"]["status"], "contacted")
        for field in service.BLIND_HIDDEN_FIELDS:
            self.assertNotIn(field, data["lead"])
        status, data = self.request("GET", f"/api/leads/{lead}")
        self.assertEqual(data["lead"]["note"], "盲标中先标记跟进")
        # 标注写入在盲标下仍返回人工标注本身
        status, data = self.request("PUT", f"/api/leads/{lead}/annotation", {"label": "normal_consult"})
        self.assertEqual(data["annotation"]["label"], "normal_consult")
        status, data = self.request("GET", f"/api/leads/{lead}?blind=1")
        self.assertEqual(data["lead"]["annotation"]["label"], "normal_consult")
        # 评估盲标
        status, data = self.request("GET", "/api/annotations/evaluation?blind=1")
        self.assertEqual(status, 200)
        self.assertTrue(data["blind"])
        self.assertEqual(data["annotated"], 1)
        self.assertNotIn("grades", data); self.assertNotIn("misjudged", data); self.assertNotIn("total", data)

    def test_http_filters_and_exports_do_not_break(self) -> None:
        status, _ = self.request("PUT", f"/api/leads/{self.ids['a1']}/annotation", {"label": "high_intent"})
        self.assertEqual(status, 200)
        status, data = self.request("GET", "/api/leads?annotation=annotated")
        self.assertEqual(status, 200); self.assertEqual(data["total"], 1)
        status, data = self.request("GET", "/api/leads?annotation=unannotated")
        self.assertEqual(status, 200); self.assertEqual(data["total"], 2)
        status, data = self.request("GET", "/api/leads?annotation_label=high_intent")
        self.assertEqual(status, 200); self.assertEqual(data["total"], 1)
        status, data = self.request("GET", "/api/leads?annotation_label=unknown,invalid")
        self.assertEqual(status, 200); self.assertEqual(data["total"], 0)
        status, data = self.request("GET", "/api/leads?annotation=whatever")
        self.assertEqual(status, 200); self.assertEqual(data["total"], 3)
        status, data, _headers = self.request("GET", "/api/leads/export?annotation=annotated", raw=True)
        self.assertEqual(status, 200)
        text = data.decode("utf-8-sig")
        self.assertIn("用户a1", text); self.assertNotIn("用户b1", text)
        status, data = self.request("GET", "/api/leads/trash?annotation=annotated")
        self.assertEqual(status, 200)
        # 非法 blind 值视为非盲标
        status, data = self.request("GET", "/api/leads?blind=yes")
        self.assertEqual(status, 200); self.assertFalse(data["blind"]); self.assertIn("score", data["items"][0])


class SamplingTests(AnnotationBase):
    def setUp(self) -> None:
        super().setUp()
        specs = []
        for i in range(6):
            specs.append((f"a{i}", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"))
        for i in range(5):
            specs.append((f"b{i}", "湖南单招资料在哪领", "湖南", "real"))
        for i in range(4):
            specs.append((f"c{i}", "湖南单招保过，内部名额有限，欢迎咨询，招代理", "湖南", "real"))
        specs.append(("out", "湖南单招资料在哪领", "广东", "real"))
        specs.append(("demo", "湖南单招资料在哪领", "湖南", "demo"))
        self.ids = self.add_leads(specs)
        for i in range(6):
            self.force_grade(self.ids[f"a{i}"], "A")
        for i in range(5):
            self.force_grade(self.ids[f"b{i}"], "B")
        for i in range(4):
            self.force_grade(self.ids[f"c{i}"], "C")
        self.force_grade(self.ids["out"], "B")
        self.force_grade(self.ids["demo"], "B")

    def sample(self, **kwargs):
        return self.with_conn(lambda c: service.sample_annotations(c, **kwargs))

    def test_layers_default_bc_and_reproducible(self) -> None:
        first = self.sample(limit=2, seed="seed-x")
        second = self.sample(limit=2, seed="seed-x")
        self.assertEqual([i["id"] for i in first["items"]], [i["id"] for i in second["items"]])
        self.assertEqual(first["seed"], "seed-x")
        self.assertEqual(first["limit"], 2)
        self.assertFalse(first["blind"])
        grades = {l["grade"]: l for l in first["layers"]}
        self.assertEqual(set(grades), {"B", "C"})
        self.assertEqual(grades["B"]["population"], 5)  # 5 湖南真实；演示与外省真实均不纳入抽样
        self.assertEqual(grades["C"]["population"], 4)
        self.assertEqual(grades["B"]["sampled"], 2)
        self.assertEqual(grades["C"]["sampled"], 2)
        self.assertEqual(len(first["items"]), 4)
        self.assertEqual(len({i["id"] for i in first["items"]}), 4)
        self.assertEqual(set(grades["B"]["ids"]) | set(grades["C"]["ids"]), {i["id"] for i in first["items"]})
        for item in first["items"]:
            self.assertIn(item["grade"], ("B", "C"))
            self.assertNotEqual(item["id"], self.ids["out"])
            self.assertNotEqual(item["id"], self.ids["demo"])
            self.assertIn("annotation", item)
        # 不同种子（通常）给出不同顺序；至少样本集合随种子变化
        other = self.sample(limit=2, seed="seed-y")
        self.assertNotEqual([i["id"] for i in first["items"]], [i["id"] for i in other["items"]])

    def test_grade_selection_and_a_ignored(self) -> None:
        only_b = self.sample(grade="B", limit=3, seed="s")
        self.assertEqual([l["grade"] for l in only_b["layers"]], ["B"])
        self.assertTrue(all(i["grade"] == "B" for i in only_b["items"]))
        self.assertEqual(len(only_b["items"]), 3)
        with_a = self.sample(grade="A,B", limit=1, seed="s")
        self.assertEqual({l["grade"] for l in with_a["layers"]}, {"B"})
        fallback = self.sample(grade="A", limit=1, seed="s")
        self.assertEqual({l["grade"] for l in fallback["layers"]}, {"B", "C"})

    def test_only_unannotated_and_layers_cap_by_population(self) -> None:
        self.with_conn(lambda c: service.set_annotation(c, self.ids["c0"], {"label": "high_intent"}))
        self.with_conn(lambda c: service.set_annotation(c, self.ids["c1"], {"label": "normal_consult"}))
        data = self.sample(grade="C", limit=10, seed="s", only_unannotated="1")
        self.assertTrue(data["only_unannotated"])
        self.assertEqual(data["layers"][0]["population"], 2)
        self.assertEqual(data["layers"][0]["sampled"], 2)
        sampled = {i["id"] for i in data["items"]}
        self.assertNotIn(self.ids["c0"], sampled); self.assertNotIn(self.ids["c1"], sampled)
        all_items = self.sample(grade="C", limit=10, seed="s", only_unannotated="0")
        self.assertEqual(len(all_items["items"]), 4)
        self.assertEqual(all_items["layers"][0]["population"], 4)
        self.assertFalse(all_items["only_unannotated"])
        # 已标注的仍带出 annotation
        annotated = [i for i in all_items["items"] if i["id"] == self.ids["c0"]][0]
        self.assertEqual(annotated["annotation"]["label"], "high_intent")

    def test_limit_clamped_and_seed_generated(self) -> None:
        self.assertEqual(len(self.sample(grade="C", limit=0, seed="s")["items"]), 1)
        self.assertEqual(self.sample(grade="C", limit=999, seed="s")["limit"], 100)
        self.assertEqual(self.sample(grade="C", limit="bad", seed="s")["limit"], 10)
        auto = self.sample(limit=1)
        self.assertTrue(auto["seed"])
        self.assertEqual(auto["seed"], self.sample(limit=1, seed=auto["seed"])["seed"])

    def test_blind_sample_hides_grades_and_shuffles_all_layers(self) -> None:
        data = self.sample(grade="B,C", limit=3, seed="blind-seed", blind="1")
        self.assertTrue(data["blind"])
        self.assertEqual(data["layers"], [{"grade": "", "population": None, "requested": 3, "sampled": 6}])
        self.assertEqual(len(data["items"]), 6)
        for item in data["items"]:
            self.assertTrue(item["blind"])
            for field in service.BLIND_HIDDEN_FIELDS:
                self.assertNotIn(field, item)
        # 同种子可复现，且合并后顺序不等于先 B 层再 C 层的拼接顺序
        again = self.sample(grade="B,C", limit=3, seed="blind-seed", blind="1")
        self.assertEqual([i["id"] for i in data["items"]], [i["id"] for i in again["items"]])
        plain = self.sample(grade="B,C", limit=3, seed="blind-seed")
        plain_order = [i["id"] for i in plain["items"]]
        blind_order = [i["id"] for i in data["items"]]
        self.assertEqual(set(plain_order), set(blind_order))
        self.assertNotEqual(plain_order, blind_order)
        self.assertEqual(set(l["grade"] for l in plain["layers"]), {"B", "C"})

    def test_http_sampling_routes(self) -> None:
        status, data = self.request("GET", "/api/annotations/sample?grade=B&limit=2&seed=http-seed")
        self.assertEqual(status, 200); self.assertTrue(data["ok"])
        self.assertEqual([l["grade"] for l in data["layers"]], ["B"])
        self.assertEqual(len(data["items"]), 2)
        status, data = self.request("POST", "/api/annotations/sample", {"grade": "C", "limit": 1, "seed": "http-seed", "only_unannotated": True})
        self.assertEqual(status, 200)
        self.assertEqual([l["grade"] for l in data["layers"]], ["C"])
        self.assertTrue(data["only_unannotated"])
        self.assertEqual(len(data["items"]), 1)
        status, data = self.request("GET", "/api/annotations/sample?limit=abc")
        self.assertEqual(status, 400)
        self.assertIn("参数 limit 必须是整数", data["error"])
        status, data = self.request("POST", "/api/annotations/sample", {"limit": "abc"})
        self.assertEqual(status, 400); self.assertIn("参数 limit 必须是整数", data["error"])
        status, data = self.request("POST", "/api/annotations/sample", {"grade": "C", "limit": 2, "blind": True})
        self.assertEqual(status, 200); self.assertTrue(data["blind"])
        self.assertEqual(len(data["layers"]), 1)
        self.assertNotIn("grade", data["items"][0]); self.assertNotIn("score", data["items"][0])

    def test_sampling_excludes_demo_and_demo_annotation_does_not_change_sample(self) -> None:
        # 给演示数据打标：不影响真实样本池，也不影响 only_unannotated 的真实统计
        self.with_conn(lambda c: service.set_annotation(c, self.ids["demo"], {"label": "high_intent"}))
        data = self.sample(limit=100, seed="s", only_unannotated="1")
        ids = {i["id"] for i in data["items"]}
        self.assertNotIn(self.ids["demo"], ids)
        self.assertNotIn(self.ids["out"], ids)
        grades = {l["grade"]: l for l in data["layers"]}
        self.assertEqual(grades["B"]["population"], 5)  # demo 已标注也不减少真实 B 类候选
        self.assertEqual(grades["B"]["sampled"], 5)
        self.assertEqual(grades["C"]["population"], 4)
        all_data = self.sample(limit=100, seed="s")
        self.assertEqual(len(all_data["items"]), 9)  # 5 B + 4 C，全部为湖南真实
        self.assertTrue(all(i["data_mode"] == "real" for i in all_data["items"]))
        self.assertEqual(all_data["layers"][0]["population"], 5)

    def test_blind_sampling_ignores_grade_and_merges_both_layers(self) -> None:
        expected = self.sample(limit=3, seed="mix", blind="1")
        for requested in ("B", "C", "B,C", "A"):
            data = self.sample(grade=requested, limit=3, seed="mix", blind="1")
            self.assertTrue(data["blind"])
            self.assertEqual([i["id"] for i in data["items"]], [i["id"] for i in expected["items"]], f"grade={requested} leaked into blind sample")
            self.assertEqual(len(data["items"]), 6)
            # 单层 B 或 C 的请求在盲标下仍混合两层（items 已脱敏不含 grade，按已知 B/C 线索 id 判断）
            b_ids = {self.ids[f"b{i}"] for i in range(5)}
            c_ids = {self.ids[f"c{i}"] for i in range(4)}
            sampled = {i["id"] for i in data["items"]}
            self.assertTrue(sampled & b_ids, f"grade={requested} produced no B sample")
            self.assertTrue(sampled & c_ids, f"grade={requested} produced no C sample")
            self.assertTrue(sampled <= (b_ids | c_ids))
            self.assertEqual(len(data["layers"]), 1)
            layer = data["layers"][0]
            self.assertEqual(set(layer.keys()), {"grade", "population", "requested", "sampled"})
            self.assertEqual(layer["grade"], "")
            self.assertIsNone(layer["population"])
            self.assertEqual(layer["sampled"], 6)
            self.assertNotIn("ids", layer)
            for item in data["items"]:
                for field in service.BLIND_HIDDEN_FIELDS:
                    self.assertNotIn(field, item, f"blind sample leaks {field}")

    def test_blind_sampling_empty_result_hides_layer_information(self) -> None:
        # 全部 B/C 都标注后，盲标 + 仅未标注 → 空样本
        for uid in [f"b{i}" for i in range(5)] + [f"c{i}" for i in range(4)]:
            self.with_conn(lambda c, uid=uid: service.set_annotation(c, self.ids[uid], {"label": "normal_consult"}))
        data = self.sample(limit=5, seed="empty", only_unannotated="1", blind="1")
        self.assertTrue(data["blind"])
        self.assertEqual(data["items"], [])
        self.assertEqual(len(data["layers"]), 1)
        layer = data["layers"][0]
        self.assertEqual(layer, {"grade": "", "population": None, "requested": 5, "sampled": 0})
        self.assertNotIn("ids", layer)
        # 盲标即使传入 grade=B 也不能通过空样本推断该层是否存在/数量
        for requested in ("B", "C", "B,C", "A"):
            empty = self.sample(grade=requested, limit=5, seed="empty", only_unannotated="1", blind="1")
            self.assertEqual(empty["layers"], data["layers"], f"grade={requested} leaks layer info on empty blind sample")
            self.assertEqual(empty["items"], [])
        # 空样本 JSON 中不含任何分层键名/等级值
        dumped = json.dumps(data, ensure_ascii=False)
        self.assertNotIn('"B"', dumped); self.assertNotIn('"C"', dumped)
        # 非盲标对照：确实空（证明不是数据本身不存在）
        plain = self.sample(limit=5, seed="empty", only_unannotated="1")
        self.assertEqual([l["sampled"] for l in plain["layers"]], [0, 0])
        self.assertEqual(plain["items"], [])
        # 全部已标注时取消“仅未标注”仍有 9 条
        full = self.sample(limit=100, seed="empty", blind="1")
        self.assertEqual(len(full["items"]), 9)
        self.assertEqual(full["layers"][0]["sampled"], 9)

    def test_http_blind_sampling_restricts_grade_and_empty_layers(self) -> None:
        b_ids = {self.ids[f"b{i}"] for i in range(5)}
        c_ids = {self.ids[f"c{i}"] for i in range(4)}
        status, data = self.request("GET", "/api/annotations/sample?grade=B&limit=3&seed=http-blind&blind=1")
        self.assertEqual(status, 200); self.assertTrue(data["blind"])
        sampled = {i["id"] for i in data["items"]}
        self.assertEqual(len(sampled), 6)
        self.assertTrue(sampled & b_ids); self.assertTrue(sampled & c_ids)
        self.assertTrue(sampled <= (b_ids | c_ids))
        status, data = self.request("POST", "/api/annotations/sample", {"grade": "C", "limit": 2, "seed": "http-blind", "blind": "1"})
        self.assertEqual(status, 200); self.assertTrue(data["blind"])
        sampled = {i["id"] for i in data["items"]}
        self.assertEqual(len(sampled), 4)
        self.assertTrue(sampled & b_ids); self.assertTrue(sampled & c_ids)
        self.assertTrue(sampled <= (b_ids | c_ids))
        for item in data["items"]:
            for field in service.BLIND_HIDDEN_FIELDS:
                self.assertNotIn(field, item)
        # 空样本（仅演示/无候选）：只有演示数据被标为已标注也不影响真实盲标抽样
        self.with_conn(lambda c: service.set_annotation(c, self.ids["demo"], {"label": "high_intent"}))
        status, data = self.request("POST", "/api/annotations/sample", {"grade": "C", "limit": 2, "seed": "http-blind", "blind": "1", "only_unannotated": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 4)  # 2 B + 2 C（每层上限 2）
        self.assertEqual(data["layers"][0]["grade"], ""); self.assertIsNone(data["layers"][0]["population"])
        self.assertEqual(data["layers"][0]["sampled"], 4)

    def test_http_blind_empty_sample_hides_layers(self) -> None:
        for uid in [f"b{i}" for i in range(5)] + [f"c{i}" for i in range(4)]:
            status, _ = self.request("PUT", f"/api/leads/{self.ids[uid]}/annotation", {"label": "invalid"})
            self.assertEqual(status, 200)
        status, data = self.request("POST", "/api/annotations/sample", {"grade": "B", "limit": 3, "seed": "s", "blind": "1", "only_unannotated": "1"})
        self.assertEqual(status, 200)
        self.assertEqual(data["items"], [])
        self.assertEqual(data["layers"], [{"grade": "", "population": None, "requested": 3, "sampled": 0}])
        self.assertEqual(set(data["layers"][0].keys()), {"grade", "population", "requested", "sampled"})


class BlindFilterRestrictionTests(AnnotationBase):
    """盲标下自动分级/评分/画像筛选必须在后端被忽略（即使直接请求 API）。"""

    def setUp(self) -> None:
        super().setUp()
        self.ids = self.add_leads([
            ("a1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("b1", "湖南单招资料在哪领", "湖南", "real"),
            ("c1", "湖南单招保过，内部名额有限，欢迎咨询，招代理", "湖南", "real"),
            ("d1", "湖南单招资料在哪领", "湖南", "demo"),
        ])
        self.force_grade(self.ids["a1"], "A", 99); self.force_grade(self.ids["b1"], "B", 44)
        self.force_grade(self.ids["c1"], "C", 3); self.force_grade(self.ids["d1"], "C", 2)
        # 让 a1 成为噪音/疑似创作者，验证 hide_noise / hide_creator 在盲标下也被忽略
        with db.session() as conn:
            conn.execute("UPDATE leads SET is_noise = 1, is_creator = 1, persona = '同行机构', need_type = '资料', year_tag = '2027' WHERE id = ?", (self.ids["a1"],))

    def test_service_list_ignores_auto_filters_in_blind_mode(self) -> None:
        with db.session() as conn:
            baseline = service.list_leads(conn, blind="1")
            self.assertEqual(baseline["total"], 4)
            for kwargs in (
                {"grade": "A"}, {"grade": "A,B"}, {"min_score": 90},
                {"persona": "同行机构"}, {"need_type": "资料"}, {"year_tag": "2027"},
                {"hide_noise": "1"}, {"hide_creator": "1"}, {"hide_noise": "1", "hide_creator": "1", "grade": "A", "min_score": 50, "persona": "同行机构", "need_type": "资料", "year_tag": "2027"},
                {"sort": "score"},
            ):
                data = service.list_leads(conn, blind="1", **kwargs)
                self.assertEqual(data["total"], 4, f"blind + {kwargs} should not narrow scope")
                self.assertEqual([int(i["id"]) for i in data["items"]], [int(i["id"]) for i in baseline["items"]], f"blind + {kwargs} changed order/items")
                for item in data["items"]:
                    for field in service.BLIND_HIDDEN_FIELDS:
                        self.assertNotIn(field, item, f"blind + {kwargs} leaks {field}")
            # 分页数量也不受这些参数影响
            paged = service.list_leads(conn, blind="1", grade="A", page=2, page_size=3)
            self.assertEqual((paged["total"], paged["pages"], len(paged["items"])), (4, 2, 1))

    def test_service_blind_keeps_manual_annotation_and_other_filters(self) -> None:
        with db.session() as conn:
            service.set_annotation(conn, self.ids["b1"], {"label": "peer_org"})
            annotated = service.list_leads(conn, blind="1", annotation="annotated")
            self.assertEqual([int(i["id"]) for i in annotated["items"]], [self.ids["b1"]])
            self.assertEqual(annotated["items"][0]["annotation"]["label"], "peer_org")
            labelled = service.list_leads(conn, blind="1", annotation_label="peer_org")
            self.assertEqual(labelled["total"], 1)
            # 关键词/数据模式等非自动分级筛选在盲标下仍有效
            self.assertEqual(service.list_leads(conn, blind="1", query="保过")["total"], 1)
            self.assertEqual(service.list_leads(conn, blind="1", data_mode="demo")["total"], 1)
            # 非盲标对照：同样参数确实会收窄
            self.assertEqual(service.list_leads(conn, grade="A")["total"], 1)
            self.assertEqual(service.list_leads(conn, min_score=90)["total"], 1)
            self.assertEqual(service.list_leads(conn, hide_noise="1")["total"], 3)
            self.assertEqual(service.list_leads(conn, persona="同行机构")["total"], 1)

    def test_http_blind_ignores_auto_filters_and_export(self) -> None:
        status, baseline = self.request("GET", "/api/leads?blind=1")
        self.assertEqual(status, 200); self.assertEqual(baseline["total"], 4)
        base_ids = [int(i["id"]) for i in baseline["items"]]
        queries = [
            "grade=A", "grade=A%2CB", "min_score=90", "max_score=10", "min_score=90&max_score=10",
            "persona=%E5%90%8C%E8%A1%8C%E6%9C%BA%E6%9E%84", "need_type=%E8%B5%84%E6%96%99", "year_tag=2027",
            "hide_noise=1", "hide_creator=1", "sort=score",
            "grade=A&min_score=50&max_score=200&persona=%E5%90%8C%E8%A1%8C%E6%9C%BA%E6%9E%84&need_type=%E8%B5%84%E6%96%99&year_tag=2027&hide_noise=1&hide_creator=1&sort=score&page=1&page_size=20",
        ]
        for q in queries:
            status, data = self.request("GET", f"/api/leads?blind=1&{q}")
            self.assertEqual(status, 200, f"blind + {q} failed")
            self.assertTrue(data["blind"])
            self.assertEqual(data["total"], 4, f"blind + {q} narrowed scope")
            self.assertEqual([int(i["id"]) for i in data["items"]], base_ids, f"blind + {q} changed order/items")
            for item in data["items"]:
                for field in service.BLIND_HIDDEN_FIELDS:
                    self.assertNotIn(field, item, f"blind + {q} leaks {field}")
        # 带非法 min_score 但处于盲标：不因被忽略的自动评分筛选报错
        status, data = self.request("GET", "/api/leads?blind=1&min_score=abc")
        self.assertEqual(status, 200); self.assertEqual(data["total"], 4)
        # 导出同样忽略自动分级/评分筛选，不泄露列
        status, raw, _ = self.request("GET", "/api/leads/export?blind=1&grade=A&min_score=90&sort=score", raw=True)
        self.assertEqual(status, 200)
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(len(rows) - 1, 4)
        exported = {r[0] for r in rows[1:]}
        self.assertEqual(exported, {str(i) for i in base_ids})
        status, raw, _ = self.request("GET", "/api/leads/export?blind=1", raw=True)
        rows_base = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(sorted(rows), sorted(rows_base))
        # 非盲标对照：同样的自动筛选正常生效
        status, data = self.request("GET", "/api/leads?grade=A")
        self.assertEqual(data["total"], 1); self.assertEqual(int(data["items"][0]["id"]), self.ids["a1"])
        status, data = self.request("GET", "/api/leads?min_score=90")
        self.assertEqual(data["total"], 1)
        status, raw, _ = self.request("GET", "/api/leads/export?grade=A", raw=True)
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        self.assertEqual(len(rows) - 1, 1)


class CleanupAnnotationProtectionTests(AnnotationBase):
    """存在人工标注的线索默认禁止被过期清理；预览与执行一致；手动删除/恢复/彻底删除不受影响。"""

    OLD_TEXT = "湖南单招保过，内部名额有限，欢迎咨询，招代理"

    def setUp(self) -> None:
        super().setUp()
        old_active = {"comment_published_at": "2020-01-01T00:00:00+00:00", "captured_at": "2020-01-02T00:00:00+00:00"}
        old_unknown = {"captured_at": "2020-01-02T00:00:00+00:00"}
        self.ids = self.add_timed_leads([
            record("c_ann", self.OLD_TEXT, **old_active),          # 过期 C，有标注 → 受保护
            record("c_plain", self.OLD_TEXT, **old_active),        # 过期 C，无标注 → 可清理
            record("c_unk_ann", self.OLD_TEXT, **old_unknown),     # 活跃未知 + 旧采集 + 标注 → 始终受保护
            record("c_unk_plain", self.OLD_TEXT, **old_unknown),   # 活跃未知 + 旧采集，无标注 → 仅勾选“活跃时间未知”时清理
        ])
        for uid in self.ids:
            self.force_grade(self.ids[uid], "C", 5)
        self.mark("c_ann", "normal_consult")
        self.mark("c_unk_ann", "unknown")
        # 确认构造出的线索本身符合“可清理”的全部其他条件（无跟进历史/回访/备注/联系方式）
        with db.session() as conn:
            for uid, lead_id in self.ids.items():
                row = conn.execute("SELECT status, note, has_contact, next_follow_at, last_active_at, last_collected_at, deleted_at FROM leads WHERE id = ?", (lead_id,)).fetchone()
                self.assertEqual(row["status"], "new"); self.assertEqual(row["note"], ""); self.assertEqual(row["has_contact"], 0)
                self.assertEqual(row["next_follow_at"], ""); self.assertEqual(row["deleted_at"], "")
                self.assertEqual(conn.execute("SELECT COUNT(*) c FROM follow_logs WHERE lead_id = ?", (lead_id,)).fetchone()["c"], 0)
            self.assertEqual(conn.execute("SELECT last_active_at FROM leads WHERE id = ?", (self.ids["c_unk_plain"],)).fetchone()["last_active_at"], "")

    def mark(self, uid: str, label: str) -> None:
        self.with_conn(lambda c: service.set_annotation(c, self.ids[uid], {"label": label}))

    def preview(self, include_unknown=False):
        return self.with_conn(lambda c: service.cleanup_expired_leads(c, dry_run=True, include_unknown_active=include_unknown))

    def execute(self, include_unknown=False):
        return self.with_conn(lambda c: service.cleanup_expired_leads(c, dry_run=False, include_unknown_active=include_unknown))

    def lead_row(self, uid: str):
        with db.session() as conn:
            return conn.execute("SELECT deleted_at, deleted_reason FROM leads WHERE id = ?", (self.ids[uid],)).fetchone()

    def test_annotated_leads_are_protected_in_preview_and_execute(self) -> None:
        preview = self.preview()
        self.assertEqual(preview["count"], 1)  # 仅 c_plain
        self.assertEqual([s["id"] for s in preview["sample"]], [self.ids["c_plain"]])
        # protected_count 只在“按活跃时间已过期”的集合内统计（c_ann 因人工标注受保护）；活跃未知线索另见 unknown_active_skipped_count
        self.assertEqual(preview["protected_count"], 1)
        self.assertEqual(preview["annotated_protected_count"], 1)  # c_ann：过期集合内带标注
        self.assertEqual(preview["unknown_active_skipped_count"], 1)  # c_unk_plain（无标注的活跃未知）
        self.assertEqual(preview["by_active_time_count"], 1)
        self.assertFalse(preview["include_unknown_active"])
        result = self.execute()
        self.assertEqual(result["moved_to_trash"], preview["count"])
        self.assertEqual(result["deleted"], preview["count"])
        for key in ("protected_count", "annotated_protected_count", "unknown_active_skipped_count", "by_active_time_count", "by_collected_time_count", "include_unknown_active", "keep_days", "cutoff"):
            self.assertEqual(result[key], preview[key], f"preview/execute mismatch on {key}")
        # c_ann 仍在池中且标注完好
        self.assertEqual(self.lead_row("c_ann")["deleted_at"], "")
        ann = self.with_conn(lambda c: service.get_annotation(c, self.ids["c_ann"]))
        self.assertEqual(ann["label"], "normal_consult"); self.assertEqual(ann["revision"], 1)
        self.assertIsNotNone(self.with_conn(lambda c: service.get_lead(c, self.ids["c_ann"])))
        # c_plain 已进回收站，原因/日志正确
        row = self.lead_row("c_plain")
        self.assertNotEqual(row["deleted_at"], ""); self.assertEqual(row["deleted_reason"], "expired_cleanup")
        with db.session() as conn:
            log = conn.execute("SELECT action_type, content FROM follow_logs WHERE lead_id = ? ORDER BY id DESC LIMIT 1", (self.ids["c_plain"],)).fetchone()
            self.assertEqual(log["action_type"], "trash"); self.assertIn("过期低意向清理移入回收站", log["content"])
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM follow_logs WHERE lead_id = ?", (self.ids["c_ann"],)).fetchone()["c"], 0)
        # 两条活跃未知线索都未动
        for uid in ("c_unk_ann", "c_unk_plain"):
            self.assertEqual(self.lead_row(uid)["deleted_at"], "")
        # 再次预览/执行：无可清理项，标注线索仍受保护
        again = self.preview()
        self.assertEqual(again["count"], 0)
        self.assertEqual(again["annotated_protected_count"], 1)
        self.assertEqual(self.execute()["moved_to_trash"], 0)
        self.assertEqual(self.lead_row("c_ann")["deleted_at"], "")

    def test_include_unknown_opt_in_still_protects_annotated(self) -> None:
        preview = self.preview(include_unknown=True)
        self.assertTrue(preview["include_unknown_active"])
        self.assertEqual(preview["count"], 2)  # c_plain + c_unk_plain
        self.assertEqual({s["id"] for s in preview["sample"]}, {self.ids["c_plain"], self.ids["c_unk_plain"]})
        self.assertEqual(preview["protected_count"], 2)  # 含未知活跃时间后：c_ann + c_unk_ann 均因标注受保护
        self.assertEqual(preview["annotated_protected_count"], 2)  # 两条带标注的都计入
        self.assertEqual(preview["unknown_active_skipped_count"], 0)
        self.assertEqual(preview["by_active_time_count"], 1)
        self.assertEqual(preview["by_collected_time_count"], 1)
        result = self.execute(include_unknown=True)
        self.assertEqual(result["moved_to_trash"], preview["count"])
        for key in ("protected_count", "annotated_protected_count", "unknown_active_skipped_count", "by_active_time_count", "by_collected_time_count", "include_unknown_active"):
            self.assertEqual(result[key], preview[key], f"preview/execute mismatch on {key}")
        self.assertEqual(self.lead_row("c_ann")["deleted_at"], "")
        self.assertNotEqual(self.lead_row("c_plain")["deleted_at"], "")
        self.assertNotEqual(self.lead_row("c_unk_plain")["deleted_at"], "")
        for uid in ("c_ann", "c_unk_ann"):
            self.assertEqual(self.lead_row(uid)["deleted_at"], "")
            self.assertIsNotNone(self.with_conn(lambda c, uid=uid: service.get_annotation(c, self.ids[uid])))
            self.assertEqual(self.with_conn(lambda c, uid=uid: service.get_lead(c, self.ids[uid]))["deleted_at"], "")
        # 已入回收站的不再计入 protected（total_expired_c 排除已删除）
        after = self.preview(include_unknown=True)
        self.assertEqual((after["count"], after["protected_count"], after["annotated_protected_count"]), (0, 2, 2))

    def test_clearing_annotation_makes_lead_eligible_again(self) -> None:
        self.with_conn(lambda c: service.delete_annotation(c, self.ids["c_ann"]))
        preview = self.preview()
        self.assertEqual(preview["count"], 2)
        self.assertIn(self.ids["c_ann"], [s["id"] for s in preview["sample"]])
        self.assertEqual(preview["annotated_protected_count"], 0)
        self.assertEqual(preview["protected_count"], 0)  # 过期集合内已无受保护线索
        self.assertEqual(preview["unknown_active_skipped_count"], 1)  # 无标注的活跃未知仍默认受保护
        self.assertEqual(self.execute()["moved_to_trash"], 2)
        self.assertEqual(self.lead_row("c_ann")["deleted_reason"], "expired_cleanup")

    def test_revision_or_label_kind_does_not_matter_but_manual_ops_still_work(self) -> None:
        # 更新标注（revision 变化、标签为高意向）仍受保护
        self.with_conn(lambda c: service.set_annotation(c, self.ids["c_ann"], {"label": "high_intent"}))
        self.assertEqual(self.preview()["annotated_protected_count"], 1)
        self.assertEqual(self.preview()["count"], 1)
        # 手动软删带标注线索仍然可用，标注保留
        result = self.with_conn(lambda c: service.trash_leads(c, [self.ids["c_ann"]]))
        self.assertEqual(result["affected"], 1)
        self.assertNotEqual(self.lead_row("c_ann")["deleted_at"], "")
        self.assertEqual(self.lead_row("c_ann")["deleted_reason"], "manual_delete")
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.ids["c_ann"]))["label"], "high_intent")
        # 恢复后仍在且标注保留；过期清理仍不能动它
        self.assertEqual(self.with_conn(lambda c: service.restore_leads(c, [self.ids["c_ann"]]))["affected"], 1)
        self.assertEqual(self.lead_row("c_ann")["deleted_at"], "")
        self.assertEqual(self.with_conn(lambda c: service.get_annotation(c, self.ids["c_ann"]))["label"], "high_intent")
        self.assertEqual(self.execute()["moved_to_trash"], 1)
        self.assertEqual(self.lead_row("c_ann")["deleted_at"], "")
        # 手动软删 → 彻底删除：标注级联删除
        self.with_conn(lambda c: service.trash_leads(c, [self.ids["c_ann"]]))
        purged = self.with_conn(lambda c: service.purge_leads(c, [self.ids["c_ann"]]))
        self.assertEqual(purged["affected"], 1)
        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) c FROM lead_annotations WHERE lead_id = ?", (self.ids["c_ann"],)).fetchone()["c"], 0)
            self.assertIsNone(conn.execute("SELECT id FROM leads WHERE id = ?", (self.ids["c_ann"],)).fetchone())
        # 手动批量删除同样不受标注保护限制
        self.assertEqual(self.with_conn(lambda c: service.bulk_leads(c, [self.ids["c_unk_ann"]], "delete"))["affected"], 1)
        self.assertNotEqual(self.lead_row("c_unk_ann")["deleted_at"], "")
        self.assertEqual(self.lead_row("c_unk_ann")["deleted_reason"], "bulk_delete")
        self.assertIsNotNone(self.with_conn(lambda c: service.get_annotation(c, self.ids["c_unk_ann"])))

    def test_cleanup_http_preview_and_execute(self) -> None:
        status, preview = self.request("POST", "/api/leads/cleanup-preview", {"include_unknown_active": False})
        self.assertEqual(status, 200); self.assertTrue(preview["ok"])
        self.assertEqual(preview["count"], 1)
        self.assertEqual(preview["protected_count"], 1)  # 过期集合内仅 c_ann 因标注受保护
        self.assertEqual(preview["annotated_protected_count"], 1)
        self.assertEqual(preview["unknown_active_skipped_count"], 1)  # c_unk_plain
        self.assertEqual([s["id"] for s in preview["sample"]], [self.ids["c_plain"]])
        status, result = self.request("POST", "/api/leads/cleanup", {"include_unknown_active": False})
        self.assertEqual(status, 200); self.assertTrue(result["ok"])
        self.assertEqual(result["moved_to_trash"], 1)
        self.assertEqual(result["annotated_protected_count"], 1)
        self.assertEqual(result["protected_count"], preview["protected_count"])
        self.assertEqual(result["unknown_active_skipped_count"], preview["unknown_active_skipped_count"])
        self.assertEqual(self.lead_row("c_ann")["deleted_at"], "")
        # 勾选“活跃时间未知”后的 HTTP 预览与执行
        status, preview2 = self.request("POST", "/api/leads/cleanup-preview", {"include_unknown_active": True})
        self.assertEqual(status, 200)
        self.assertEqual((preview2["count"], preview2["protected_count"], preview2["annotated_protected_count"], preview2["unknown_active_skipped_count"]), (1, 2, 2, 0))
        self.assertEqual([s["id"] for s in preview2["sample"]], [self.ids["c_unk_plain"]])
        status, result2 = self.request("POST", "/api/leads/cleanup", {"include_unknown_active": True})
        self.assertEqual(status, 200)
        self.assertEqual((result2["moved_to_trash"], result2["protected_count"], result2["annotated_protected_count"]), (1, 2, 2))
        for uid in ("c_ann", "c_unk_ann"):
            self.assertEqual(self.lead_row(uid)["deleted_at"], "")
            self.assertIsNotNone(self.with_conn(lambda c, uid=uid: service.get_annotation(c, self.ids[uid])))
        # HTTP 手动删除/恢复/彻底删除带标注线索仍可用
        status, data = self.request("POST", "/api/leads/bulk", {"ids": [self.ids["c_ann"]], "action": "delete"})
        self.assertEqual(status, 200); self.assertEqual(data.get("affected"), 1)
        status, data = self.request("POST", "/api/leads/restore", {"ids": [self.ids["c_ann"]]})
        self.assertEqual(status, 200); self.assertEqual(data["affected"], 1)
        self.assertIsNotNone(self.with_conn(lambda c: service.get_annotation(c, self.ids["c_ann"])))
        self.request("POST", "/api/leads/bulk", {"ids": [self.ids["c_ann"]], "action": "delete"})
        status, data = self.request("POST", "/api/leads/trash/purge", {"ids": [self.ids["c_ann"]]})
        self.assertEqual(status, 200); self.assertEqual(data["affected"], 1)
        # 彻底删除后线索与人工标注一并级联删除
        def _gone(conn):
            lead_left = conn.execute("SELECT COUNT(*) AS c FROM leads WHERE id = ?", (self.ids["c_ann"],)).fetchone()["c"]
            ann_left = conn.execute("SELECT COUNT(*) AS c FROM lead_annotations WHERE lead_id = ?", (self.ids["c_ann"],)).fetchone()["c"]
            return lead_left, ann_left
        self.assertEqual(self.with_conn(_gone), (0, 0))


class FrontendSyncContractTests(AnnotationBase):
    """前端静态契约：保存/清除标注后同步刷新列表、抽样、评估；防陈旧响应。"""

    def test_app_js_annotation_sync_and_new_wording(self) -> None:
        status, body, _ = self.request("GET", "/app.js", raw=True)
        self.assertEqual(status, 200)
        js = body.decode("utf-8")
        # 同步函数带 leadId 参数，不再隐式使用 state.currentLead
        self.assertRegex(js, r"function syncAnnotationToState\(leadId, annotation\)")
        self.assertNotIn("function syncAnnotationToState(annotation)", js)
        # 保存/清除后总是重新加载列表（不再以 items.length 作为刷新条件）
        self.assertIn("async function saveAnnotation()", js)
        self.assertIn("async function clearAnnotation()", js)
        save_src = js[js.index("async function saveAnnotation()"):js.index("async function clearAnnotation()")]
        clear_src = js[js.index("async function clearAnnotation()"):js.index("async function openLead(leadId)")]
        for name, src in (("saveAnnotation", save_src), ("clearAnnotation", clear_src)):
            self.assertIn("await loadLeads(", src, f"{name} should refresh lead list")
            self.assertIn("refreshSample(", src, f"{name} should refresh sample list")
            self.assertIn("loadEvaluation(", src, f"{name} should refresh evaluation")
            self.assertIn("syncAnnotationToState(leadId", src, f"{name} should sync by captured leadId")
            self.assertNotIn("syncAnnotationToState(null)", src, f"{name} must not clear annotation of current lead blindly")
        # 防止陈旧响应：列表/评估/抽样/打开详情带请求序号
        for marker in ("state.leadsSeq", "state.evalSeq", "state.sampleSeq", "state.openLeadSeq"):
            self.assertIn(marker, js, f"missing stale-response guard {marker}")
        # 新口径文案
        for marker in ("高意向精确率", "有效标注", "无法判断", "不计入误判", "单列"):
            self.assertIn(marker, js, f"missing wording {marker}")
        self.assertIn("annotated_protected_count", js)
        self.assertIn("人工标注", js)
        # 盲标抽样禁用单层选择
        self.assertIn("sampleGrade", js)
        self.assertIn("sampleBlindHint", js)
        # 旧的错误口径文案不应残留
        self.assertNotIn("计入误判总数", js)
        self.assertNotIn("未标注线索不计入任何比率分母", js)

    def test_review_jump_forces_real_data_mode_and_matches_evaluation_scope(self) -> None:
        # 构造真实与演示混合数据，确保强制 data_mode=real 后跳转结果与评估范围完全一致
        ids = self.add_leads([
            ("ra1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("ra2", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("rb1", "湖南单招资料在哪领", "湖南", "real"),
            ("da1", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "demo"),
            ("db1", "湖南单招资料在哪领", "湖南", "demo"),
        ])
        self.force_grade(ids["ra1"], "A"); self.force_grade(ids["ra2"], "A")
        self.force_grade(ids["rb1"], "B")
        self.force_grade(ids["da1"], "A"); self.force_grade(ids["db1"], "B")
        # 标注其中一条真实 A 类，留下 1 条真实 A 未标注、2 条真实未标注，以及 2 条演示未标注
        self.with_conn(lambda c: service.set_annotation(c, ids["ra1"], {"label": "high_intent"}))

        status, body, _ = self.request("GET", "/app.js", raw=True)
        self.assertEqual(status, 200)
        js = body.decode("utf-8")
        go_src = js[js.index("function goReviewLeads("):js.index("function setBlindMode(")]
        self.assertRegex(go_src, r'data_mode:\s*"real"')
        self.assertIn('$("#btnReviewA").addEventListener("click", () => goReviewLeads("A", "unannotated"))', js)
        self.assertIn('$("#btnReviewUnannotated").addEventListener("click", () => goReviewLeads("", "unannotated"))', js)

        # 评估接口口径：仅真实数据
        status, ev = self.request("GET", "/api/annotations/evaluation")
        self.assertEqual(status, 200)
        self.assertEqual(ev["grades"]["A"]["unannotated"], 1)
        self.assertEqual(ev["unannotated"], 2)

        # 优先复核 A 类（强制 data_mode=real）：只返回 ra2，不含演示 da1
        status, review_a = self.request("GET", "/api/leads?grade=A&data_mode=real&annotation=unannotated")
        self.assertEqual(status, 200)
        self.assertEqual(review_a["total"], ev["grades"]["A"]["unannotated"])
        self.assertEqual([int(item["id"]) for item in review_a["items"]], [ids["ra2"]])

        # 查看全部未标注（强制 data_mode=real）：只返回 ra2 + rb1，不含演示 da1/db1
        status, review_all = self.request("GET", "/api/leads?data_mode=real&annotation=unannotated")
        self.assertEqual(status, 200)
        self.assertEqual(review_all["total"], ev["unannotated"])
        self.assertEqual({int(item["id"]) for item in review_all["items"]}, {ids["ra2"], ids["rb1"]})

        # 盲标模式下查看全部未标注同样保留 data_mode=real，与评估范围一致
        status, review_blind = self.request("GET", "/api/leads?data_mode=real&annotation=unannotated&blind=1")
        self.assertEqual(status, 200)
        self.assertTrue(review_blind["blind"])
        self.assertEqual(review_blind["total"], ev["unannotated"])
        self.assertEqual({int(item["id"]) for item in review_blind["items"]}, {ids["ra2"], ids["rb1"]})

        # 对照：若不传 data_mode=real，会混入演示数据导致与评估范围不一致
        status, unguarded = self.request("GET", "/api/leads?grade=A&annotation=unannotated")
        self.assertEqual(status, 200)
        self.assertEqual(unguarded["total"], 2)

    def test_same_lead_annotation_seq_and_draft_protection_contract(self) -> None:
        status, body, _ = self.request("GET", "/app.js", raw=True)
        self.assertEqual(status, 200)
        js = body.decode("utf-8")
        for marker in (
            "annotationSeqByLead",
            "annotationCommittedSeqByLead",
            "annotationLatestByLead",
            "annotationDraftSeqByLead",
            "function nextAnnotationSeq(leadId)",
            "function isLatestAnnotationSeq(leadId, seq)",
            "function bumpAnnotationDraftSeq(leadId)",
            "function syncAnnotationDrawerStatus(leadId, annotation, draftChanged)",
        ):
            self.assertIn(marker, js, f"missing per-lead annotation race guard {marker}")

        save_src = js[js.index("async function saveAnnotation()"):js.index("async function clearAnnotation()")]
        clear_src = js[js.index("async function clearAnnotation()"):js.index("async function openLead(leadId)")]
        open_src = js[js.index("async function openLead(leadId)"):js.index("async function saveFollow()")]
        drawer_src = js[js.index("function renderLeadDrawer(lead)"):js.index("function annotationSectionHtml(annotation)")]

        for name, src in (("saveAnnotation", save_src), ("clearAnnotation", clear_src)):
            self.assertIn("nextAnnotationSeq(leadId)", src, f"{name} must allocate per-lead seq")
            self.assertIn("getAnnotationDraftSeq(leadId)", src, f"{name} must capture draft seq before request")
            self.assertIn("isLatestAnnotationSeq(leadId, seq)", src, f"{name} must drop stale responses")
            self.assertIn("syncAnnotationDrawerStatus(leadId,", src, f"{name} must preserve dirty draft on response")
            self.assertNotIn("renderLeadDrawer(state.currentLead)", src, f"{name} must not unconditionally overwrite draft via renderLeadDrawer")

        # saveAnnotation 的 finally 也受请求序号和当前线索匹配保护，避免旧请求提前恢复按钮
        self.assertIn("if (isLatestAnnotationSeq(leadId, seq) && state.currentLead", save_src)
        # openLead 防止迟到的详情响应覆盖期间已提交的最新标注
        self.assertIn("getAnnotationCommittedSeq(leadId)", open_src)
        self.assertIn("state.annotationLatestByLead", open_src)
        # 抽屉表单编辑监听：修改标签、备注、标注人时递增该线索草稿序号
        self.assertIn("bumpAnnotationDraftSeq(lead.id)", drawer_src)
        self.assertIn('input[name="annotationLabel"]', drawer_src)
        self.assertIn("#annotationNote", drawer_src)
        self.assertIn("#annotationAnnotator", drawer_src)

    def test_same_lead_consecutive_save_clear_save_revision_lifecycle_api(self) -> None:
        ids = self.add_leads([
            ("seq_a", "我中专明年毕业，想走明年的单招，湖南有哪些学校推荐？", "湖南", "real"),
            ("seq_b", "湖南单招资料在哪领", "湖南", "real"),
        ])
        lead_a, lead_b = ids["seq_a"], ids["seq_b"]
        status, r1 = self.request("PUT", f"/api/leads/{lead_a}/annotation", {"label": "high_intent", "note": "初判", "annotator": "张老师"})
        self.assertEqual(status, 200); self.assertEqual(r1["annotation"]["revision"], 1)
        status, r2 = self.request("PUT", f"/api/leads/{lead_a}/annotation", {"label": "peer_org", "note": "复核为同行", "annotator": "李老师"})
        self.assertEqual(status, 200); self.assertEqual(r2["annotation"]["revision"], 2)
        self.assertEqual(r2["annotation"]["label"], "peer_org")
        # 另一条线索互不影响
        status, rb = self.request("PUT", f"/api/leads/{lead_b}/annotation", {"label": "normal_consult", "note": "B线索"})
        self.assertEqual(status, 200); self.assertEqual(rb["annotation"]["revision"], 1)
        # 清除后再重建，revision 归 1 且不残留旧备注
        status, deleted = self.request("DELETE", f"/api/leads/{lead_a}/annotation")
        self.assertEqual(status, 200); self.assertTrue(deleted["deleted"])
        status, detail = self.request("GET", f"/api/leads/{lead_a}")
        self.assertEqual(status, 200); self.assertIsNone(detail["lead"]["annotation"])
        status, r3 = self.request("PUT", f"/api/leads/{lead_a}/annotation", {"label": "invalid", "note": "重新标注"})
        self.assertEqual(status, 200); self.assertEqual(r3["annotation"]["revision"], 1)
        self.assertEqual(r3["annotation"]["label"], "invalid")
        self.assertEqual(r3["annotation"]["note"], "重新标注")
        # B 线索仍保持独立
        status, detail_b = self.request("GET", f"/api/leads/{lead_b}")
        self.assertEqual(status, 200); self.assertEqual(detail_b["lead"]["annotation"]["label"], "normal_consult")


class StaticUiTests(AnnotationBase):
    def test_pages_expose_annotation_and_evaluation_ui(self) -> None:
        status, body, _ = self.request("GET", "/", raw=True)
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        for marker in ('data-view="evaluation"', 'id="view-evaluation"', 'id="filterAnnotation"', 'id="filterAnnotationLabel"',
                       'id="toggleBlindMode"', 'id="toggleBlindModeEval"', 'id="blindBanner"', 'id="evalMisjudgedCard"',
                       'id="evalGradeCards"', 'id="sampleGrade"', 'id="sampleLimit"', 'id="sampleSeed"', 'id="btnReviewA"',
                       'id="btnReviewUnannotated"', 'id="btnRunSample"', '<th>人工标注</th>'):
            self.assertIn(marker, html, f"missing {marker}")
        status, body, _ = self.request("GET", "/app.js", raw=True)
        self.assertEqual(status, 200)
        js = body.decode("utf-8")
        for marker in ("LEAD OPERATIONS", "/annotation", "/api/annotations/evaluation", "/api/annotations/sample", "setBlindMode", "saveAnnotation", "clearAnnotation"):
            self.assertIn(marker, js, f"missing {marker}")
        status, body, _ = self.request("GET", "/styles.css", raw=True)
        self.assertEqual(status, 200)
        css = body.decode("utf-8")
        for marker in (".blind-banner", ".annotation-tag", ".annotation-option", ".eval-grid", ".eval-progress-grid"):
            self.assertIn(marker, css, f"missing {marker}")
        self.assertEqual(css.count("{"), css.count("}"))


if __name__ == "__main__":
    unittest.main()
