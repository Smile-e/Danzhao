from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-scoring-v4-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-scoring-v4-test.db")

from app import db, scoring, scoring_v4, service  # noqa: E402
from app.server import RadarServer  # noqa: E402


def ev(text: str, **extra):
    item = {
        "text": text,
        "nickname": "合成考生",
        "author_region": "湖南",
        "video_title": "",
    }
    item.update(extra)
    return item


class ScoringV4EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = {"target_year": 2027, "province": "湖南", "grade_a": 32, "grade_b": 16}

    def test_default_weights_and_config_validation(self) -> None:
        cfg = scoring_v4.default_v4_config()
        self.assertEqual(
            cfg["weights"],
            {
                "personalized_need": 25,
                "clear_intent": 20,
                "target_year": 15,
                "college_major": 15,
                "identity": 10,
                "action_stage": 10,
                "multi_valid_inquiry": 5,
            },
        )
        self.assertEqual(sum(cfg["weights"].values()), 100)
        self.assertEqual(cfg["thresholds"], {"grade_s": 75, "grade_a": 50, "grade_b": 25})

        # 权重之和不为 100 报错
        bad_w = dict(cfg["weights"], personalized_need=30)
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": bad_w, "thresholds": cfg["thresholds"]})

        # 阈值不满足 S > A > B 报错
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": cfg["weights"], "thresholds": {"grade_s": 50, "grade_a": 50, "grade_b": 25}})
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": cfg["weights"], "thresholds": {"grade_s": 75, "grade_a": 20, "grade_b": 25}})

    def test_four_tier_grading_and_colloquial_nlp(self) -> None:
        # S 类：家长咨询 + 分数择校 + 录取机会 + 报考资格 + 目标届别 + 院校专业 + 行动阶段 + 多次有效咨询
        res_s = scoring_v4.score_lead_v4(
            [
                ev("我家闺女现在中专二年级，明年2027年想走单招，平时文化分220左右，报长沙民政护理稳不稳？"),
                ev("顺便问下中专生跨专业报口腔可以吗，什么时候开始报名需要准备什么材料？"),
            ],
            self.settings,
        )
        self.assertEqual(res_s["grade"], "S")
        self.assertGreaterEqual(res_s["score"], 75)
        dim_map = {d["key"]: d["points"] for d in res_s["dimensions"]}
        self.assertEqual(dim_map["personalized_need"], 25)
        self.assertEqual(dim_map["clear_intent"], 20)
        self.assertEqual(dim_map["target_year"], 15)
        self.assertEqual(dim_map["college_major"], 15)
        self.assertEqual(dim_map["identity"], 10)
        self.assertGreater(dim_map["action_stage"], 0)
        self.assertEqual(dim_map["multi_valid_inquiry"], 5)
        self.assertIn("家长咨询升学方案", res_s["matched_intents"])
        self.assertIn("分数择校", res_s["matched_intents"])
        self.assertIn("录取机会评估", res_s["matched_intents"])
        self.assertIn("报考资格核验", res_s["matched_intents"])

        # A 类：明确报考 + 口语化提问 + 身份 + 院校/专业，但未提年份和行动阶段
        res_a = scoring_v4.score_lead_v4(
            [ev("我是职高生，平时分210，打算走单招，湖南铁道机电专业好考不？")],
            self.settings,
        )
        self.assertEqual(res_a["grade"], "A")
        self.assertTrue(50 <= res_a["score"] < 75)

        # B 类：中等咨询（问专业推荐与学校，无明确个人届别/强行动）
        res_b = scoring_v4.score_lead_v4(
            [ev("单招女生适合什么专业好就业？公办学校怎么选")],
            self.settings,
        )
        self.assertEqual(res_b["grade"], "B")
        self.assertTrue(25 <= res_b["score"] < 50)

        # C 类：纯水评/泛泛评论
        res_c = scoring_v4.score_lead_v4([ev("真厉害哈哈")], self.settings)
        self.assertEqual(res_c["grade"], "C")
        self.assertLess(res_c["score"], 25)

    def test_colloquial_comparisons_and_public_only_not_falsely_rejected(self) -> None:
        # 中性对比“单招还是高考好”不是拒绝单招
        res1 = scoring_v4.score_lead_v4(
            [ev("我高二成绩一般，平时220分，纠结走单招还是高考好，能上什么公办大专？")],
            self.settings,
        )
        self.assertFalse(res1["penalties"])
        self.assertIn(res1["grade"], ("S", "A"))

        # “不想去民办大专，想走公办单招”不是拒绝单招（附真实发布时间以推算“明年”=2027届）
        res2 = scoring_v4.score_lead_v4(
            [ev("我中专二年级，不想去民办大专，明年想走公办单招，210分稳不稳？", comment_published_at="2026-06-15T10:00:00+08:00")],
            self.settings,
        )
        self.assertFalse(res2["penalties"])
        self.assertEqual(res2["grade"], "S")

        # “能上岸吗”不是“已上岸”
        res3 = scoring_v4.score_lead_v4(
            [ev("高二学考235分，想走明年单招，报湖南机电有机会能上岸吗？")],
            self.settings,
        )
        self.assertFalse(res3["penalties"])
        self.assertIn(res3["grade"], ("S", "A"))

    def test_noise_commands_and_pure_material_claims_cannot_enter_s_or_a(self) -> None:
        cases = [
            "111",
            "666",
            "2027",
            "蹲一个",
            "滴滴",
            "踢我",
            "私我",
            "求资料",
            "求一份2027湖南单招资料",
            "湖南单招规划表和真题怎么领",
            "老师发我一份27届单招考纲资料谢谢",
        ]
        for text in cases:
            res = scoring_v4.score_lead_v4([ev(text)], self.settings)
            self.assertNotIn(res["grade"], ("S", "A"), f"'{text}' must not enter S/A, got {res['grade']} ({res['score']})")
            self.assertTrue(res["caps"], f"'{text}' should trigger cap guard")

    def test_negative_rules_for_marketing_creator_enrolled_and_rejection(self) -> None:
        marketing = scoring_v4.score_lead_v4(
            [ev("2027湖南单招保过班，内部名额欢迎私信进群领资料，长沙民政定向辅导")],
            self.settings,
        )
        self.assertEqual(marketing["grade"], "C")
        self.assertTrue(any(p["code"] == "marketing_org" for p in marketing["penalties"]))

        creator = scoring_v4.score_lead_v4(
            [ev("2027湖南单招公办院校分数线怎么看？")],
            self.settings,
            is_creator=True,
        )
        self.assertEqual(creator["grade"], "C")
        self.assertTrue(any(p["code"] == "creator_account" for p in creator["penalties"]))

        enrolled = scoring_v4.score_lead_v4(
            [ev("我去年已经上岸长沙民政护理了，现在大一，过来人说一句单招挺好考")],
            self.settings,
        )
        self.assertEqual(enrolled["grade"], "C")
        self.assertTrue(any(p["code"] == "already_enrolled" for p in enrolled["penalties"]))

        rejected = scoring_v4.score_lead_v4(
            [ev("我高二，不走单招了，打算直接走统招高考")],
            self.settings,
        )
        self.assertEqual(rejected["grade"], "C")
        self.assertTrue(any(p["code"] == "explicit_rejection" for p in rejected["penalties"]))
        dim_map = {d["key"]: d["points"] for d in rejected["dimensions"]}
        self.assertEqual(dim_map["clear_intent"], 0)

    def test_no_duplicate_semantic_scoring(self) -> None:
        single = scoring_v4.score_lead_v4(
            [ev("我中专生，210分打算走单招，长沙民政稳不稳？")],
            self.settings,
        )
        repeated = scoring_v4.score_lead_v4(
            [
                ev("我中专生，210分打算走单招，长沙民政稳不稳？"),
                ev("我中专生，210分打算走单招，长沙民政稳不稳？"),
                ev("我中专生，210分打算走单招，长沙民政稳不稳？"),
            ],
            self.settings,
        )
        # 相同评论重复 3 次不得重复加分，也不计入“多次有效咨询”
        self.assertEqual(single["score"], repeated["score"])
        self.assertEqual(single["grade"], repeated["grade"])
        self.assertEqual(repeated["valid_inquiry_count"], 1)

        # 同一维度堆砌多个同义词不得突破该维度权重上限
        stuffed = scoring_v4.score_lead_v4(
            [ev("想走单招打算走单招准备走单招决定走单招，稳不稳好考吗能上岸吗机会大吗能录吗，210分多少分能上够不够分")],
            self.settings,
        )
        for dim in stuffed["dimensions"]:
            self.assertLessEqual(dim["points"], dim["weight"], f"{dim['key']} exceeded weight")

    def test_region_not_scored_and_video_title_year_not_counted(self) -> None:
        base_text = "我是职高生，平时分210，打算走单招，报机电专业好考吗？"
        r_hn = scoring_v4.score_lead_v4([ev(base_text, author_region="湖南·长沙")], self.settings)
        r_gd = scoring_v4.score_lead_v4([ev(base_text, author_region="广东")], self.settings)
        r_none = scoring_v4.score_lead_v4([ev(base_text, author_region="")], self.settings)
        r_text_hn = scoring_v4.score_lead_v4([ev("湖南" + base_text, author_region="广东")], self.settings)
        self.assertEqual(r_hn["score"], r_gd["score"])
        self.assertEqual(r_hn["score"], r_none["score"])
        self.assertEqual(r_hn["score"], r_text_hn["score"])
        # 地域仍被独立提取供筛选使用
        self.assertEqual(r_hn["ip_location"], "湖南·长沙")
        self.assertEqual(r_gd["ip_location"], "广东")
        self.assertEqual(r_text_hn["mentioned_region"], "湖南")

        # 视频标题包含 2027 年份，评论未提及年份：v4 不计目标届别分，但旧版 v3 保持原行为
        r_no_title = scoring_v4.score_lead_v4([ev(base_text, video_title="")], self.settings)
        r_with_title = scoring_v4.score_lead_v4([ev(base_text, video_title="2027湖南单招公办学校全面解析")], self.settings)
        self.assertEqual(r_no_title["score"], r_with_title["score"])
        dim_year = next(d for d in r_with_title["dimensions"] if d["key"] == "target_year")
        self.assertEqual(dim_year["points"], 0)
        self.assertEqual(r_with_title["year_tag"], "未提及")
        self.assertTrue(any("视频标题" in s for s in r_with_title["ignored_signals"]))

        # 对照：旧版 v3 引擎保持原逻辑未被破坏
        v3_with_title = scoring.score_lead([ev(base_text, video_title="2027湖南单招公办学校全面解析")], self.settings)
        self.assertEqual(v3_with_title["year_tag"], "2027届")

    def test_custom_weights_and_thresholds_apply(self) -> None:
        custom_cfg = {
            "weights": {
                "personalized_need": 40,
                "clear_intent": 20,
                "target_year": 10,
                "college_major": 10,
                "identity": 10,
                "action_stage": 5,
                "multi_valid_inquiry": 5,
            },
            "thresholds": {"grade_s": 65, "grade_a": 45, "grade_b": 20},
        }
        res_default = scoring_v4.score_lead_v4(
            [ev("我是职高生，平时210分，打算走单招，长沙民政稳不稳？")],
            self.settings,
        )
        res_custom = scoring_v4.score_lead_v4(
            [ev("我是职高生，平时210分，打算走单招，长沙民政稳不稳？")],
            self.settings,
            v4_config=custom_cfg,
        )
        self.assertGreater(res_custom["score"], res_default["score"])
        self.assertEqual(res_custom["grade"], "S")

    # ---- P1-08 第一轮专项返工 6 项回归测试 ----

    def test_rework1_admission_question_negation_conditional_not_already_enrolled(self) -> None:
        # “能被录取吗”“没被录取”“如果被录取”等不得触发已录取扣分
        q1 = scoring_v4.score_lead_v4([ev("我中专生，学考220分想走2027年单招，报长沙民政能录取吗")], self.settings)
        q2 = scoring_v4.score_lead_v4([ev("我中专生，学考220分想走2027年单招，报长沙民政能被录取吗")], self.settings)
        self.assertEqual(q1["penalties"], [])
        self.assertEqual(q2["penalties"], [])
        self.assertEqual(q1["score"], q2["score"], "“能录取吗”与“能被录取吗”评分必须一致")
        self.assertEqual(q1["grade"], q2["grade"])

        for text in (
            "我今年没被录取，明年2027年想再走单招，请问复读生可以报吗",
            "如果被录取了不想去可以不去吗？我是2027届职高生",
            "要是没被录取怎么办，还能参加高考吗",
            "230分会不会被录取",
        ):
            res = scoring_v4.score_lead_v4([ev(text)], self.settings)
            self.assertFalse(
                any(p["code"] == "already_enrolled" for p in res["penalties"]),
                f"'{text}' must NOT trigger already_enrolled penalty, got {res['penalties']}",
            )

        # 对照：真实已录取/已上岸仍正常扣分并封顶 C 类
        real_done = scoring_v4.score_lead_v4([ev("我去年已经被录取了，现在在大专读大一")], self.settings)
        self.assertTrue(any(p["code"] == "already_enrolled" for p in real_done["penalties"]))
        self.assertEqual(real_done["grade"], "C")

    def test_rework2_explicit_rejection_coverage_without_false_positive(self) -> None:
        for text in (
            "我是2027届高二生，不想参加单招，还是安心准备高考",
            "我中专生，不想报单招，家里让我考对口或高考",
            "2027届学生，不打算参加单招了",
            "不想报考单招，感觉大专没意思",
            "我高二，不考虑单招了",
        ):
            res = scoring_v4.score_lead_v4([ev(text)], self.settings)
            self.assertTrue(
                any(p["code"] == "explicit_rejection" for p in res["penalties"]),
                f"'{text}' should trigger explicit_rejection",
            )
            self.assertEqual(res["grade"], "C", f"'{text}' must be capped at C")

        # 正常需求不得被误伤
        for text in (
            "我2027届中专生，不想去民办，想走公办单招，220分报长沙民政稳不稳",
            "我是2027届高二，纠结走不走单招，平时210分能上公办吗",
        ):
            res = scoring_v4.score_lead_v4([ev(text)], self.settings)
            self.assertFalse(
                any(p["code"] == "explicit_rejection" for p in res["penalties"]),
                f"'{text}' must NOT be misclassified as rejection",
            )
            self.assertIn(res["grade"], ("S", "A"))

    def test_rework3_material_claim_with_polite_can_i_hard_capped(self) -> None:
        # 含“可以吗”礼貌用语及身份/届别的单纯领取资料，不得进入 S/A 类
        for text in (
            "老师，我是2027届中职生，求一份单招考纲可以吗",
            "我家孩子2027届，想要一份单招资料可以吗",
            "老师您好，2027届普高生，发一份单招真题行吗",
            "请问能发我一份湖南单招规划表可以吗",
        ):
            res = scoring_v4.score_lead_v4([ev(text)], self.settings)
            self.assertNotIn(res["grade"], ("S", "A"), f"'{text}' must NOT enter S/A, got {res['grade']} ({res['score']})")
            self.assertTrue(res["caps"], f"'{text}' should be capped as material claim")
            self.assertNotIn("录取机会评估", res["matched_intents"], f"polite '可以吗' must not match 录取机会评估 in '{text}'")

        # 同时存在实质性个性化升学问题时允许解除资料领取拦截
        substantive = scoring_v4.score_lead_v4(
            [ev("我家孩子2027届中专生，想要一份单招资料，平时文化分220分想走单招报长沙民政护理稳不稳？")],
            self.settings,
        )
        self.assertFalse(substantive["caps"])
        self.assertIn(substantive["grade"], ("S", "A"))

    def test_rework4_explicit_year_overrides_grade_and_relative_requires_publish_time(self) -> None:
        # 明确 2028 届优先于“目前高二”，禁止获得 2027 目标年份加分
        conflict = scoring_v4.score_lead_v4(
            [ev("我2028届，目前高二，想参加单招，如何报名", comment_published_at="2026-06-15T10:00:00+08:00")],
            self.settings,
        )
        self.assertEqual(conflict["year_tag"], "2028届")
        dim_year = next(d for d in conflict["dimensions"] if d["key"] == "target_year")
        self.assertEqual(dim_year["points"], 0, "2028届 must NOT receive 2027 target_year points")

        # 缺少真实发布时间时，不凭“明年/目前高二”强行确定为 2027 届
        no_pub = scoring_v4.score_lead_v4(
            [ev("我目前高二，明年想走单招，请问怎么报名", comment_published_at="")],
            self.settings,
        )
        dim_year_no_pub = next(d for d in no_pub["dimensions"] if d["key"] == "target_year")
        self.assertEqual(dim_year_no_pub["points"], 0, "relative year without comment_published_at must get 0 target_year points")
        self.assertNotEqual(no_pub["year_tag"], "2027届")
        self.assertTrue(any("发布时间" in s for s in no_pub["ignored_signals"]))

        # 有真实发布时间（2026 年）时，“明年”可可靠推算为 2027 届
        with_pub = scoring_v4.score_lead_v4(
            [ev("我目前高二，明年想走单招，请问怎么报名", comment_published_at="2026-06-15T10:00:00+08:00")],
            self.settings,
        )
        dim_year_with_pub = next(d for d in with_pub["dimensions"] if d["key"] == "target_year")
        self.assertEqual(with_pub["year_tag"], "2027届")
        self.assertEqual(dim_year_with_pub["points"], 15)

    def test_rework5_strict_integer_validation_rejects_floats(self) -> None:
        cfg = scoring_v4.default_v4_config()
        # 小数权重必须报错，禁止 int() 静默截断
        float_weights = dict(cfg["weights"], personalized_need=25.5, action_stage=9.5)
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": float_weights, "thresholds": cfg["thresholds"]})
        str_float_weights = dict(cfg["weights"], personalized_need="25.5", action_stage="9.5")
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": str_float_weights, "thresholds": cfg["thresholds"]})
        # 小数阈值必须报错
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": cfg["weights"], "thresholds": {"grade_s": 75.5, "grade_a": 50, "grade_b": 25}})
        with self.assertRaises(ValueError):
            scoring_v4.validate_v4_config({"weights": cfg["weights"], "thresholds": {"grade_s": "75.0", "grade_a": 50, "grade_b": 25}})

    def test_rework6_question_mark_invariance_and_no_cross_comment_concat_intent(self) -> None:
        # 问号有无不得导致相同语义产生分差
        pairs = [
            ("我学考220分", "我学考220分？"),
            ("我2027届中专生，学考220分想走单招报长沙民政护理稳不稳", "我2027届中专生，学考220分想走单招报长沙民政护理稳不稳？"),
            ("2027届职高生能跨专业报护理吗", "2027届职高生能跨专业报护理吗?"),
        ]
        for without_q, with_q in pairs:
            r1 = scoring_v4.score_lead_v4([ev(without_q)], self.settings)
            r2 = scoring_v4.score_lead_v4([ev(with_q)], self.settings)
            self.assertEqual(r1["score"], r2["score"], f"question mark changed score: '{without_q}' ({r1['score']}) vs '{with_q}' ({r2['score']})")
            self.assertEqual(r1["grade"], r2["grade"])

        # 两条独立评论“我想”和“走单招”不得拼接形成“我想走单招”
        split_res = scoring_v4.score_lead_v4([ev("我想"), ev("走单招")], self.settings)
        intent_dim = next(d for d in split_res["dimensions"] if d["key"] == "clear_intent")
        self.assertEqual(intent_dim["points"], 0, "separate '我想' + '走单招' must NOT concatenate into '我想走单招'")
        self.assertEqual(split_res["grade"], "C")

        # 两条独立评论“我家”和“孩子”不得拼接形成家长身份
        split_parent = scoring_v4.score_lead_v4([ev("我家"), ev("孩子")], self.settings)
        id_dim = next(d for d in split_parent["dimensions"] if d["key"] == "identity")
        self.assertEqual(id_dim["points"], 0)


class ScoringV4ApiAndVersionTests(unittest.TestCase):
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
                "DELETE FROM lead_annotations; DELETE FROM follow_logs; DELETE FROM evidences; "
                "DELETE FROM leads; DELETE FROM tasks; DELETE FROM keywords; "
                "DELETE FROM scoring_rule_versions; DELETE FROM settings;"
            )
        db.init_db()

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

    def seed_synthetic_demo_leads(self):
        records = [
            {
                "text": "我家孩子现在中专二年级，明年2027年想走单招，平时文化分220左右，报长沙民政护理稳不稳？",
                "nickname": "合成家长S",
                "author_id": "syn_s",
                "author_region": "湖南·长沙",
                "keyword": "湖南单招",
                "video_id": "v_syn_1",
                "video_title": "2027湖南单招公办攻略",
                "data_mode": "demo",
            },
            {
                "text": "顺便问下中专生跨专业报口腔可以吗，什么时候开始报名需要准备什么材料？",
                "nickname": "合成家长S",
                "author_id": "syn_s",
                "author_region": "湖南·长沙",
                "keyword": "湖南单招",
                "video_id": "v_syn_2",
                "video_title": "2027湖南单招报名流程",
                "data_mode": "demo",
            },
            {
                "text": "求一份2027湖南单招资料和规划表",
                "nickname": "合成领资料",
                "author_id": "syn_mat",
                "author_region": "湖南·株洲",
                "keyword": "湖南单招",
                "video_id": "v_syn_3",
                "video_title": "2027湖南单招资料",
                "data_mode": "demo",
            },
            {
                "text": "我去年已经上岸长沙民政大专了，现在大一，过来人说说",
                "nickname": "合成已上岸",
                "author_id": "syn_done",
                "author_region": "湖南·湘潭",
                "keyword": "湖南单招",
                "video_id": "v_syn_4",
                "video_title": "2027湖南单招",
                "data_mode": "demo",
            },
            {
                "text": "666",
                "nickname": "合成纯数字",
                "author_id": "syn_num",
                "author_region": "湖南",
                "keyword": "湖南单招",
                "video_id": "v_syn_5",
                "video_title": "2027湖南单招",
                "data_mode": "demo",
            },
        ]
        with db.session() as conn:
            service.ingest_records(conn, records)
            ids = {}
            for uid in ("syn_s", "syn_mat", "syn_done", "syn_num"):
                row = conn.execute("SELECT id FROM leads WHERE platform_user_id = ?", (uid,)).fetchone()
                ids[uid] = int(row["id"])
        return ids

    def test_versions_create_rollback_and_preserve_legacy_scores_and_annotations(self) -> None:
        ids = self.seed_synthetic_demo_leads()
        # 给其中一条线索打上人工标注，记录旧评分快照
        with db.session() as conn:
            service.set_annotation(conn, ids["syn_s"], {"label": "high_intent", "note": "人工已确认", "annotator": "验收员"})
            before = {
                int(r["id"]): (int(r["score"]), str(r["grade"]))
                for r in conn.execute("SELECT id, score, grade FROM leads").fetchall()
            }

        # 初始默认激活版本为 v3-legacy，同时内置 v4.0-default
        status, data = self.request("GET", "/api/scoring/versions")
        self.assertEqual(status, 200)
        self.assertEqual(data["active_version"]["version_code"], "v3-legacy")
        self.assertEqual(data["active_v4_version"]["version_code"], "v4.0-default")
        self.assertEqual(len(data["dimension_meta"]), 7)

        # 非法权重（和不等于 100）返回 400
        status, err = self.request(
            "POST",
            "/api/scoring/versions",
            {"name": "错误权重", "weights": {"personalized_need": 50}, "thresholds": {"grade_s": 75, "grade_a": 50, "grade_b": 25}},
        )
        self.assertEqual(status, 400)
        self.assertIn("100", err["error"])

        # 创建合法自定义版本 v4.1 并激活
        custom_weights = {
            "personalized_need": 30,
            "clear_intent": 20,
            "target_year": 15,
            "college_major": 15,
            "identity": 10,
            "action_stage": 5,
            "multi_valid_inquiry": 5,
        }
        custom_thresholds = {"grade_s": 70, "grade_a": 48, "grade_b": 22}
        status, created = self.request(
            "POST",
            "/api/scoring/versions",
            {"name": "个性化加权版", "note": "提升个性化需求至30分", "weights": custom_weights, "thresholds": custom_thresholds, "activate": True},
        )
        self.assertEqual(status, 200)
        v41 = created["version"]
        self.assertEqual(v41["version_code"], "v4.1")
        self.assertTrue(v41["is_active"])
        self.assertEqual(created["active_version"]["id"], v41["id"])

        # 一键回退到旧版 v3-legacy
        status, rolled = self.request("POST", "/api/scoring/rollback-legacy", {})
        self.assertEqual(status, 200)
        self.assertEqual(rolled["version"]["version_code"], "v3-legacy")
        self.assertEqual(rolled["previous_version"]["version_code"], "v4.1")

        # 再一键切换回 v4.1
        status, back = self.request("POST", f"/api/scoring/versions/{v41['id']}/rollback", {})
        self.assertEqual(status, 200)
        self.assertEqual(back["version"]["version_code"], "v4.1")

        # 验证全程未覆盖任何旧评分，也未影响人工标注
        with db.session() as conn:
            after = {
                int(r["id"]): (int(r["score"]), str(r["grade"]))
                for r in conn.execute("SELECT id, score, grade FROM leads").fetchall()
            }
            self.assertEqual(before, after)
            ann = service.get_annotation(conn, ids["syn_s"])
            self.assertEqual(ann["label"], "high_intent")
            self.assertEqual(ann["note"], "人工已确认")

    def test_parallel_compare_sandbox_and_blind_isolation(self) -> None:
        ids = self.seed_synthetic_demo_leads()
        with db.session() as conn:
            service.set_annotation(conn, ids["syn_s"], {"label": "high_intent"})
            service.set_annotation(conn, ids["syn_mat"], {"label": "normal_consult"})

        # 并行对比（仅演示合成数据）
        status, cmp_data = self.request("GET", "/api/scoring/compare?data_mode=demo")
        self.assertEqual(status, 200)
        self.assertFalse(cmp_data["blind"])
        summary = cmp_data["summary"]
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["new_grades"]["S"], 1)  # syn_s 升为 S
        self.assertGreaterEqual(summary["upgraded"], 1)
        self.assertGreaterEqual(summary["capped_count"], 2)  # 纯数字、领资料、已上岸
        self.assertGreaterEqual(summary["penalized_count"], 1)  # 已上岸
        # 转移矩阵总和 == 总对比数
        matrix_sum = sum(sum(row.values()) for row in summary["transition_matrix"].values())
        self.assertEqual(matrix_sum, summary["total"])
        # 人工标注对照只读指标正确
        align = summary["annotation_alignment"]
        self.assertEqual(align["v4_sa_valid"], 1)
        self.assertEqual(align["v4_sa_high_intent"], 1)
        self.assertEqual(align["v4_sa_precision"], 1.0)

        # 按新等级 S 筛选
        status, only_s = self.request("GET", "/api/scoring/compare?data_mode=demo&new_grade=S")
        self.assertEqual(status, 200)
        self.assertEqual(only_s["total"], 1)
        self.assertEqual(only_s["items"][0]["id"], ids["syn_s"])
        self.assertEqual(only_s["items"][0]["v4"]["grade"], "S")

        # 文本沙盒试算（无写入）
        status, sb = self.request(
            "POST",
            "/api/scoring/evaluate-text",
            {
                "comments": [
                    "我家孩子中专二年级，明年2027想走单招，文化分220报长沙民政护理稳不稳？",
                    "顺便问下什么时候报名需要什么材料？",
                ],
                "video_title": "2027湖南单招攻略",
                "author_region": "广东",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(sb["v4"]["grade"], "S")
        self.assertIn("legacy", sb)
        # 确认沙盒没有新增线索
        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0], 4)

        # 盲标模式隔离：compare?blind=1 隐藏对比结果；lead detail?blind=1 不泄露 v4_preview
        status, blind_cmp = self.request("GET", "/api/scoring/compare?data_mode=demo&blind=1")
        self.assertEqual(status, 200)
        self.assertTrue(blind_cmp["blind"])
        self.assertEqual(blind_cmp["items"], [])
        self.assertNotIn("summary", blind_cmp)

        status, blind_detail = self.request("GET", f"/api/leads/{ids['syn_s']}?blind=1")
        self.assertEqual(status, 200)
        self.assertNotIn("v4_preview", blind_detail["lead"])
        status, full_detail = self.request("GET", f"/api/leads/{ids['syn_s']}")
        self.assertEqual(status, 200)
        self.assertEqual(full_detail["lead"]["v4_preview"]["grade"], "S")

    def test_rework5_api_version_consistency_and_strict_int_rejection(self) -> None:
        ids = self.seed_synthetic_demo_leads()
        # 小数权重 / 小数阈值在 HTTP API 必须返回 400
        status, err = self.request(
            "POST",
            "/api/scoring/versions",
            {
                "name": "小数权重",
                "weights": {
                    "personalized_need": 25.5,
                    "clear_intent": 19.5,
                    "target_year": 15,
                    "college_major": 15,
                    "identity": 10,
                    "action_stage": 10,
                    "multi_valid_inquiry": 5,
                },
                "thresholds": {"grade_s": 75, "grade_a": 50, "grade_b": 25},
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("整数", err["error"])

        status, err = self.request(
            "POST",
            "/api/scoring/versions",
            {
                "name": "小数阈值",
                "weights": scoring_v4.DEFAULT_V4_WEIGHTS,
                "thresholds": {"grade_s": 75.5, "grade_a": 50, "grade_b": 25},
            },
        )
        self.assertEqual(status, 400)
        self.assertIn("整数", err["error"])

        # 创建两个差异明显的 v4 版本（v4.0 默认 vs v4.1 高阈值），验证 compare / lead detail / evaluate-text 指定 version_id 时结果完全一致
        status, v41_resp = self.request(
            "POST",
            "/api/scoring/versions",
            {
                "name": "严格S线99分",
                "weights": scoring_v4.DEFAULT_V4_WEIGHTS,
                "thresholds": {"grade_s": 99, "grade_a": 80, "grade_b": 40},
                "activate": False,
            },
        )
        self.assertEqual(status, 200)
        v41_id = v41_resp["version"]["id"]
        v40_id = next(v["id"] for v in v41_resp["versions"] if v["version_code"] == "v4.0-default")

        # 用 v4.0 对比 & 查详情：syn_s 为 S 类
        status, cmp_40 = self.request("GET", f"/api/scoring/compare?data_mode=demo&version_id={v40_id}")
        self.assertEqual(status, 200)
        item_40 = next(i for i in cmp_40["items"] if i["id"] == ids["syn_s"])
        status, det_40 = self.request("GET", f"/api/leads/{ids['syn_s']}?version_id={v40_id}")
        self.assertEqual(status, 200)
        self.assertEqual(det_40["lead"]["v4_preview"]["version_code"], "v4.0-default")
        self.assertEqual(det_40["lead"]["v4_preview"]["score"], item_40["v4"]["score"])
        self.assertEqual(det_40["lead"]["v4_preview"]["grade"], item_40["v4"]["grade"])
        self.assertEqual(item_40["v4"]["grade"], "S")

        # 用 v4.1 对比 & 查详情：syn_s 分数 < 99，降为 A 类，且 compare 与 detail 严格一致
        status, cmp_41 = self.request("GET", f"/api/scoring/compare?data_mode=demo&version_id={v41_id}")
        self.assertEqual(status, 200)
        item_41 = next(i for i in cmp_41["items"] if i["id"] == ids["syn_s"])
        status, det_41 = self.request("GET", f"/api/leads/{ids['syn_s']}?version_id={v41_id}")
        self.assertEqual(status, 200)
        self.assertEqual(det_41["lead"]["v4_preview"]["version_code"], "v4.1")
        self.assertEqual(det_41["lead"]["v4_preview"]["score"], item_41["v4"]["score"])
        self.assertEqual(det_41["lead"]["v4_preview"]["grade"], item_41["v4"]["grade"])
        self.assertEqual(item_41["v4"]["grade"], "A")

        # 盲标模式下即便传 version_id 也不得泄露 v4_preview
        status, det_blind = self.request("GET", f"/api/leads/{ids['syn_s']}?blind=1&version_id={v41_id}")
        self.assertEqual(status, 200)
        self.assertNotIn("v4_preview", det_blind["lead"])

    def test_scoring_ui_markers_and_css_balance(self) -> None:
        status, body, _ = self.request("GET", "/", raw=True)
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn("/app.js", html)
        self.assertIn("/styles.css", html)

        status, body, _ = self.request("GET", "/app.js", raw=True)
        self.assertEqual(status, 200)
        js = body.decode("utf-8")
        for marker in (
            "view-scoring",
            "scoringConfigForm",
            "scoringVersionList",
            "btnRollbackLegacy",
            "btnRunSandbox",
            "scoringSummary",
            "scoringCompareList",
            "scoringBlindBanner",
        ):
            self.assertIn(marker, js, f"missing {marker}")

        status, body, _ = self.request("GET", "/styles.css", raw=True)
        self.assertEqual(status, 200)
        css = body.decode("utf-8")
        self.assertEqual(css.count("{"), css.count("}"))
        for marker in (".grade-S", ".scoring-top-grid", ".matrix-table", ".dim-bars"):
            self.assertIn(marker, css)

    def test_school_mode_scoring_and_apply_to_lead_pool(self) -> None:
        settings = db.default_settings()
        school_cfg = scoring_v4.school_v4_config()

        # 1) 本校直询 + 专业/分数 → S 级且命中本校直询 +25
        direct_res = scoring_v4.score_lead_v4(
            [ev("2027株洲科技职业学院无人机专业分数线多少，我中专平时210分能上吗？")],
            settings,
            v4_config=school_cfg,
            version_code=scoring_v4.SCHOOL_V4_VERSION_CODE,
        )
        self.assertEqual(direct_res["grade"], "S")
        self.assertEqual(direct_res["school_bonus"], 25)
        self.assertEqual(direct_res["school_adjustment"]["school_fit"], "direct")

        # 2) 本校优势专业 + 低分民办保底 → 高分且命中本校高匹配加成
        high_res = scoring_v4.score_lead_v4(
            [ev("我学考180分想报无人机或新能源汽车，湖南有民办大专保底推荐吗？")],
            settings,
            v4_config=school_cfg,
            version_code=scoring_v4.SCHOOL_V4_VERSION_CODE,
        )
        self.assertIn(high_res["grade"], ("S", "A"))
        self.assertGreaterEqual(high_res["school_bonus"], 15)

        # 3) 明确排斥民办：在 v4.0-school 下封顶 C 类，避免混入 S/A；在通用 v4.0-default 下仍不受民办限制
        reject_ev = [ev("我中专二年级，不想去民办大专，明年想走公办单招，210分稳不稳？", comment_published_at="2026-06-15T10:00:00+08:00")]
        reject_school = scoring_v4.score_lead_v4(reject_ev, settings, v4_config=school_cfg, version_code="v4.0-school")
        self.assertEqual(reject_school["grade"], "C")
        self.assertTrue(any(c["code"] == "school_reject_private" for c in reject_school["caps"]))

        reject_generic = scoring_v4.score_lead_v4(reject_ev, settings, v4_config=scoring_v4.default_v4_config())
        self.assertEqual(reject_generic["grade"], "S")

        # 4) 仅问本校未设专业（口腔医学）→ 封顶 B 类
        excl_res = scoring_v4.score_lead_v4(
            [ev("我2027届学考240分，想走单招报口腔医学，湖南有什么大专推荐？")],
            settings,
            v4_config=school_cfg,
            version_code="v4.0-school",
        )
        self.assertIn(excl_res["grade"], ("B", "C"))
        self.assertTrue(any(c["code"] == "school_excluded_major" for c in excl_res["caps"]))

        # 5) 纯领资料即便含校名，也绝不触发本校直询加成进入 S/A
        mat_res = scoring_v4.score_lead_v4(
            [ev("求一份株洲科技职业学院单招资料谢谢")],
            settings,
            v4_config=school_cfg,
            version_code="v4.0-school",
        )
        self.assertNotIn(mat_res["grade"], ("S", "A"))
        self.assertEqual(mat_res["school_bonus"], 0)

        # 6) API 正式应用 v4.0-school 到主线索池并重算，支持按 S 级筛选、保留标注，且可一键切回 v3
        with db.session() as conn:
            conn.executescript("DELETE FROM lead_annotations; DELETE FROM follow_logs; DELETE FROM evidences; DELETE FROM leads;")
            service.ingest_records(conn, [
                {
                    "text": "2027株洲科技职业学院无人机专业多少分，我中专210分稳不稳？",
                    "nickname": "株科直询生", "author_id": "ap_direct", "author_region": "湖南",
                    "keyword": "株洲科技职业学院", "video_id": "v_ap1", "data_mode": "real",
                },
                {
                    "text": "我中专二年级，不想去民办大专，明年想走公办单招，210分稳不稳？",
                    "nickname": "只考公办生", "author_id": "ap_reject", "author_region": "湖南",
                    "keyword": "湖南单招", "video_id": "v_ap2", "data_mode": "real",
                    "comment_published_at": "2026-06-15T10:00:00+08:00",
                },
            ], comment_max_age_days=0)
            direct_id = int(conn.execute("SELECT id FROM leads WHERE nickname = '株科直询生'").fetchone()["id"])
            reject_id = int(conn.execute("SELECT id FROM leads WHERE nickname = '只考公办生'").fetchone()["id"])
            service.set_annotation(conn, direct_id, {"label": "high_intent", "note": "人工重点标记"})

        st, applied = self.request("POST", "/api/scoring/apply", {"version_code": "v4.0-school"})
        self.assertEqual(st, 200)
        self.assertEqual(applied["lead_scoring_version"]["version_code"], "v4.0-school")
        self.assertEqual(applied["rescored"], 2)

        st, s_leads = self.request("GET", "/api/leads?grade=S")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in s_leads["items"]], ["株科直询生"])

        st, c_leads = self.request("GET", "/api/leads?grade=C")
        self.assertEqual(st, 200)
        self.assertEqual([i["nickname"] for i in c_leads["items"]], ["只考公办生"])

        st, ov = self.request("GET", "/api/overview")
        self.assertEqual(st, 200)
        self.assertEqual(ov["kpis"]["grade_s"], 1)
        self.assertEqual(ov["meta"]["lead_scoring_version"]["version_code"], "v4.0-school")

        # 验证标注未受影响且新入库线索自动走 v4.0-school
        with db.session() as conn:
            ann = service.get_annotation(conn, direct_id)
            self.assertEqual(ann["label"], "high_intent")
            service.ingest_records(conn, [{
                "text": "2027株洲科技职业学院轨道交通学费多少，中专200分能上吗？",
                "nickname": "新入库直询生", "author_id": "ap_new_s", "author_region": "湖南",
                "keyword": "株洲科技职业学院", "video_id": "v_ap3", "data_mode": "real",
            }], comment_max_age_days=0)
            new_row = conn.execute("SELECT grade, score FROM leads WHERE nickname = '新入库直询生'").fetchone()
            self.assertEqual(new_row["grade"], "S")

        # 切回旧版 v3 基线并重算，恢复 A/B/C
        st, back_v3 = self.request("POST", "/api/scoring/apply", {"version_code": "v3-legacy"})
        self.assertEqual(st, 200)
        self.assertEqual(back_v3["lead_scoring_version"]["version_code"], "v3-legacy")
        with db.session() as conn:
            row_after = conn.execute("SELECT grade FROM leads WHERE id = ?", (reject_id,)).fetchone()
            self.assertIn(row_after["grade"], ("A", "B", "C"))

    def test_real_batch_calibration_bare_scores_and_chatter_suppression(self) -> None:
        settings = db.default_settings()
        school_cfg = scoring_v4.school_v4_config()

        # 1) 裸三位数分数 + 口语择校短评，稳定进入 S/A 档
        for text, min_grades in (
            ("246可以去大众传媒学数字媒体技术吗？", ("S",)),
            ("学考241，可不可以报科职动漫专业[憨笑]", ("S", "A")),
            ("学考245 报劳动人事职业学院有风险吗", ("S", "A")),
            ("239可以上湖南机电吗", ("S", "A")),
            ("231可以报张家界航校的动漫制作技术吗", ("S", "A")),
            ("199专业院校稳一点[尬笑]", ("S", "A")),
            ("学考224能报什么专业，可以上吗", ("S", "A")),
            ("学考227适合报什么学校", ("S", "A")),
        ):
            res = scoring_v4.score_lead_v4([ev(text)], settings, v4_config=school_cfg, version_code="v4.0-school")
            self.assertIn(res["grade"], min_grades, f"'{text}' got {res['grade']}({res['score']})")

        # 2) 院校名清洗：不吃进动词“报”，且识别“湖南机电”“科职”
        self.assertEqual(scoring.extract_mentioned_colleges("学考245 报劳动人事职业学院有风险吗"), ["劳动人事职业学院"])
        self.assertIn("湖南机电", scoring.extract_mentioned_colleges("239可以上湖南机电吗"))
        self.assertIn("科职", scoring.extract_mentioned_colleges("学考241，可不可以报科职动漫专业"))

        # 3) 反驳/晒校/吃瓜/已毕业：全部压回 C 类且不给本校高匹配
        for chatter in (
            "湖南工程职业技术学院绝对不是保底",
            "长沙商贸旅游环境我觉得是长沙学校里面最好的，不接受反驳[呲牙]",
            "这么说吧，铁路是大专生的最佳归属[柴犬]",
            "没看到我老婆的湖南外贸旅游职业技术学院[捂脸]",
            "机电职院毕业，现在能混个40来万一年，相当满足了。[捂脸]",
            "我也是顶流大专毕业的人呐[捂脸]",
        ):
            res = scoring_v4.score_lead_v4([ev(chatter)], settings, v4_config=school_cfg, version_code="v4.0-school")
            self.assertEqual(res["grade"], "C", f"chatter '{chatter}' should be C, got {res['grade']}({res['score']})")
            self.assertEqual(res["school_bonus"], 0, f"chatter '{chatter}' should have 0 school_bonus")
            base = scoring.score_lead([ev(chatter)], settings)
            self.assertEqual(base["school_fit"], "general", f"chatter '{chatter}' school_fit should be general")

        # 4) 问号不变性仍然成立
        r_no_q = scoring_v4.score_lead_v4([ev("246可以去大众传媒学数字媒体技术吗")], settings, v4_config=school_cfg)
        r_with_q = scoring_v4.score_lead_v4([ev("246可以去大众传媒学数字媒体技术吗？")], settings, v4_config=school_cfg)
        self.assertEqual(r_no_q["score"], r_with_q["score"])


if __name__ == "__main__":
    unittest.main()
