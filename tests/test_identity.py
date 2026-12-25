from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-identity-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-identity-test.db")

from tests.batch_helpers import create_previewed_batch
from app import db, service  # noqa: E402
from app.server import RadarServer  # noqa: E402
from collector.douyin_collector import (  # noqa: E402
    DouyinCollector,
    evaluate_profile_lookup_state,
    extract_douyin_id_from_text,
    extract_profile_identity_from_payload,
    is_target_profile_url,
    merge_profile_response_state,
)


class IdentityNormalizationAndCollectorTests(unittest.TestCase):
    def test_normalize_douyin_id_strict_anti_spoofing(self) -> None:
        sec = "MS4wLjABAAAA_real_sec_uid_123456"
        uid = "100200300400500"
        self.assertEqual(
            service.normalize_douyin_id(unique_id="hunan_stu", short_id="88881234", sec_uid=sec, uid=uid),
            "hunan_stu",
        )
        self.assertEqual(
            service.normalize_douyin_id(unique_id="", short_id="88881234", sec_uid=sec, uid=uid),
            "88881234",
        )
        for bad in ("", "0", "00000", "null", "None", "未获取", "未知", "-", sec, uid, "MS4wLjABfake", "a b", "中文号"):
            self.assertEqual(
                service.normalize_douyin_id(raw=bad, sec_uid=sec, uid=uid),
                "",
                msg=f"should reject {bad!r}",
            )
        self.assertEqual(service.normalize_douyin_id(short_id="0", sec_uid=sec, uid=uid), "")
        self.assertEqual(service.normalize_douyin_id(short_id="1234", sec_uid=sec, uid=uid), "")
        self.assertEqual(service.normalize_douyin_id(short_id=uid, sec_uid=sec, uid=uid), "")
        self.assertEqual(
            service.normalize_douyin_id(raw="@teacher_dy01", sec_uid=sec, uid=uid, allow_manual=True),
            "teacher_dy01",
        )
        self.assertEqual(
            service.normalize_douyin_id(raw=f"@{sec}", sec_uid=sec, uid=uid, allow_manual=True),
            "",
        )

    def test_collector_extracts_public_douyin_id_and_never_uses_internal_ids(self) -> None:
        task = {"id": 99, "name": "t", "mode": "real", "keywords": ["湖南单招"], "config": {}}
        collector = DouyinCollector(task, db.default_settings())
        collector._current_keyword = "湖南单招"
        collector._consume_comment_payload(
            {
                "comments": [
                    {
                        "cid": "c_with_id", "text": "27湖南单招怎么报名？", "ip_label": "湖南",
                        "user": {
                            "sec_uid": "MS4wLjABAAAA_u1", "uid": "900111222333",
                            "unique_id": "hn_student_01", "short_id": "12345678", "nickname": "带抖音号同学",
                        },
                    },
                    {
                        "cid": "c_short_only", "text": "中专明年走单招", "ip_label": "湖南",
                        "user": {
                            "sec_uid": "MS4wLjABAAAA_u2", "uid": "900111222444",
                            "unique_id": "", "short_id": "87654321", "nickname": "仅短号同学",
                        },
                    },
                    {
                        "cid": "c_missing", "text": "单招学校怎么选", "ip_label": "湖南",
                        "user": {
                            "sec_uid": "MS4wLjABAAAA_u3", "uid": "900111222555",
                            "unique_id": "", "short_id": "0", "nickname": "缺失抖音号同学",
                        },
                    },
                ],
            },
            "7300000000000000099",
            is_reply=False,
        )
        bucket = collector.comments["7300000000000000099"]
        self.assertEqual(bucket["c_with_id"]["douyin_id"], "hn_student_01")
        self.assertEqual(bucket["c_with_id"]["douyin_id_source"], "comment_api")
        self.assertEqual(bucket["c_with_id"]["douyin_uid"], "900111222333")
        self.assertEqual(bucket["c_with_id"]["sec_uid"], "MS4wLjABAAAA_u1")
        self.assertEqual(bucket["c_short_only"]["douyin_id"], "87654321")
        self.assertEqual(bucket["c_missing"]["douyin_id"], "")
        self.assertEqual(bucket["c_missing"]["douyin_id_source"], "")

    def test_profile_payload_strict_confirmation_and_unavailable_priority(self) -> None:
        target_sec = "MS4wLjABAAAA_target"
        target_uid = "1234567890123"
        target_url = f"https://www.douyin.com/user/{target_sec}"

        # 正常正向匹配
        ok_res = extract_profile_identity_from_payload(
            {
                "status_code": 0,
                "user": {"sec_uid": target_sec, "uid": target_uid, "unique_id": "cs_2027_dy", "short_id": "0"},
            },
            expected_sec_uid=target_sec, expected_uid=target_uid,
            expected_profile_url=target_url,
            request_url=f"https://www.douyin.com/aweme/v1/web/user/profile/other/?sec_user_id={target_sec}",
        )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["douyin_id"], "cs_2027_dy")

        # 返工 #1：缺失 sec_uid / 缺失 uid / 请求 sec_user_id 不一致 -> 全部拒绝
        no_ids = extract_profile_identity_from_payload(
            {"status_code": 0, "user": {"unique_id": "wrong_guy_no_ids"}},
            expected_sec_uid=target_sec, expected_uid=target_uid, expected_profile_url=target_url,
        )
        self.assertFalse(no_ids["ok"])
        self.assertTrue(no_ids.get("mismatch"))

        missing_uid = extract_profile_identity_from_payload(
            {"status_code": 0, "user": {"sec_uid": target_sec, "unique_id": "no_uid_returned"}},
            expected_sec_uid=target_sec, expected_uid=target_uid,
        )
        self.assertFalse(missing_uid["ok"])
        self.assertTrue(missing_uid.get("mismatch"))

        wrong_req_sec = extract_profile_identity_from_payload(
            {"status_code": 0, "user": {"sec_uid": target_sec, "unique_id": "cs_2027_dy"}},
            expected_sec_uid=target_sec,
            request_url="https://www.douyin.com/aweme/v1/web/user/profile/other/?sec_user_id=MS4wLjABAAAA_someone_else",
        )
        self.assertFalse(wrong_req_sec["ok"])
        self.assertTrue(wrong_req_sec.get("mismatch"))

        # 返工 #1：URL 校验
        self.assertTrue(is_target_profile_url(target_url, expected_sec_uid=target_sec))
        self.assertFalse(is_target_profile_url("https://www.douyin.com/user/MS4wLjABAAAA_other", expected_sec_uid=target_sec))
        self.assertFalse(is_target_profile_url("https://www.douyin.com/discover", expected_sec_uid=target_sec))
        self.assertFalse(is_target_profile_url(f"{target_url}/extra", expected_sec_uid=target_sec))

        # 返工 #2：私密 / 封禁 / 注销 优先拦截，即使返回了 unique_id
        for flag_payload, expect_word in (
            ({"secret": 1, "unique_id": "priv_id"}, "私密"),
            ({"is_block": 1, "unique_id": "blocked_id"}, "封禁"),
            ({"user_deleted": True, "unique_id": "del_id"}, "注销"),
        ):
            res = extract_profile_identity_from_payload(
                {"status_code": 0, "user": {"sec_uid": target_sec, "uid": target_uid, **flag_payload}},
                expected_sec_uid=target_sec, expected_uid=target_uid,
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("unavailable"))
            self.assertIn(expect_word, res["error"])

        expired = extract_profile_identity_from_payload({"status_code": 8, "status_msg": "请先登录"})
        self.assertFalse(expired["ok"])
        self.assertTrue(expired.get("login_expired"))

        # 返工 #1 & #2：严格优先级评估（杜绝推荐区/全页文本误识别）
        base_kwargs = dict(
            actual_url=target_url, expected_sec_uid=target_sec, expected_uid="",
            expected_profile_url=target_url, login_expired=False, has_captcha=False,
            captured={}, unavailable_text="", user_info_text="抖音号：valid_01", user_info_count=1,
        )
        # 登录失效 > 验证码 > URL 不一致 > 私密/注销 > API > 唯一 user-info
        self.assertEqual(
            evaluate_profile_lookup_state(**{**base_kwargs, "login_expired": True, "captured": {"ok": True, "douyin_id": "x"}})["action"],
            "fail",
        )
        self.assertEqual(
            evaluate_profile_lookup_state(**{**base_kwargs, "has_captcha": True, "captured": {"ok": True, "douyin_id": "x"}})["action"],
            "fail",
        )
        self.assertEqual(
            evaluate_profile_lookup_state(**{**base_kwargs, "actual_url": "https://www.douyin.com/user/MS4wLjABAAAA_other", "captured": {"ok": True, "douyin_id": "x"}})["action"],
            "fail",
        )
        # P1-09B：全页 unavailable_text 出现“私密账号/推荐关注”不得直接判私密（推荐区/整页噪声）；
        # 接口已确认本人主页时以接口结果为准
        full_page_noise = evaluate_profile_lookup_state(
            **{**base_kwargs, "unavailable_text": "该用户为私密账号\n推荐关注 抖音号：rec_999",
               "captured": {"ok": True, "douyin_id": "x"}},
        )
        self.assertEqual(full_page_noise["action"], "resolved")
        self.assertEqual(full_page_noise["douyin_id"], "x")
        full_page_only = evaluate_profile_lookup_state(
            **{**base_kwargs, "unavailable_text": "推荐关注\n某用户 私密账号",
               "captured": {"ok": False, "result_code": "parse_failed", "error": "主页接口未公开返回抖音号"}},
        )
        self.assertEqual(full_page_only["action"], "resolved")
        self.assertEqual(full_page_only["douyin_id"], "valid_01")
        # 目标用户主页区域唯一确认私密 -> 才判定为私密
        private_region = evaluate_profile_lookup_state(
            **{**base_kwargs, "profile_region_text": "该用户为私密账号", "profile_region_count": 1,
               "captured": {"ok": False, "result_code": "parse_failed", "error": "主页接口未公开返回抖音号"}},
        )
        self.assertEqual(private_region["action"], "fail")
        self.assertEqual(private_region["result_code"], "private")
        self.assertIn("私密", private_region["error"])
        # 多个候选区域或混入推荐区标记时不得判私密
        ambiguous_region = evaluate_profile_lookup_state(
            **{**base_kwargs, "profile_region_text": "该用户为私密账号", "profile_region_count": 2,
               "captured": {"ok": False, "result_code": "parse_failed", "error": "x"}},
        )
        self.assertNotEqual(ambiguous_region.get("result_code"), "private")
        noise_region = evaluate_profile_lookup_state(
            **{**base_kwargs, "profile_region_text": "该用户为私密账号\n推荐关注", "profile_region_count": 1,
               "captured": {"ok": False, "result_code": "parse_failed", "error": "x"}},
        )
        self.assertNotEqual(noise_region.get("result_code"), "private")
        # user_info_count != 1 -> 拒绝全页兜底
        self.assertEqual(evaluate_profile_lookup_state(**{**base_kwargs, "user_info_count": 0})["action"], "fail")
        self.assertEqual(evaluate_profile_lookup_state(**{**base_kwargs, "user_info_count": 2})["action"], "fail")
        # 混入推荐区文本 -> 拒绝提取
        self.assertEqual(
            evaluate_profile_lookup_state(**{**base_kwargs, "user_info_text": "推荐关注 抖音号：rec_999"})["action"],
            "fail",
        )
        # 已知 expected_uid 但 DOM 无法确认 uid -> 拒绝提取
        self.assertEqual(
            evaluate_profile_lookup_state(**{**base_kwargs, "expected_uid": target_uid})["action"],
            "fail",
        )
        # 唯一干净 user-info + 正常 URL -> 允许 DOM 提取
        resolved_dom = evaluate_profile_lookup_state(**base_kwargs)
        self.assertEqual(resolved_dom["action"], "resolved")
        self.assertEqual(resolved_dom["douyin_id"], "valid_01")
        self.assertTrue(resolved_dom["dom_only"])

        # 多候选歧义文本拒绝
        self.assertEqual(extract_douyin_id_from_text("抖音号：first_01\n抖音号：second_02"), "")
        self.assertEqual(extract_douyin_id_from_text("昵称：小张\n抖音号：zhang_2027\nIP属地：湖南"), "zhang_2027")
        self.assertEqual(extract_douyin_id_from_text("抖音号：MS4wLjABAAAA_target", sec_uid="MS4wLjABAAAA_target"), "")
        self.assertEqual(extract_douyin_id_from_text("抖音号：0"), "")
        self.assertEqual(
            service.normalize_profile_url("https://www.douyin.com//www.douyin.com/user/MS4wLjABAAAA_x"),
            "https://www.douyin.com/user/MS4wLjABAAAA_x",
        )
        self.assertEqual(
            service.normalize_profile_url("//www.douyin.com/user/MS4wLjABAAAA_y"),
            "https://www.douyin.com/user/MS4wLjABAAAA_y",
        )

    def test_multi_response_sticky_anomaly_precedence_all_orders(self) -> None:
        target_sec = "MS4wLjABAAAA_mr1"
        target_uid = "888000111"
        target_url = f"https://www.douyin.com/user/{target_sec}"

        ok_resp = {"ok": True, "douyin_id": "should_not_win", "sec_uid": target_sec, "douyin_uid": target_uid, "source": "profile_api"}
        mismatch_resp = {"ok": False, "mismatch": True, "error": "主页返回 sec_uid 不一致"}
        unavail_priv = {"ok": False, "unavailable": True, "error": "该用户已设为私密账号"}
        unavail_del = {"ok": False, "unavailable": True, "error": "该用户账号已注销"}
        captcha_resp = extract_profile_identity_from_payload({"status_code": 10000, "status_msg": "请完成安全验证"})
        self.assertTrue(captcha_resp.get("captcha"))
        login_resp = extract_profile_identity_from_payload({"status_code": 8, "status_msg": "请先登录"})
        self.assertTrue(login_resp.get("login_expired"))
        generic_err = {"ok": False, "error": "主页接口未公开返回抖音号"}

        # 正反顺序：任意异常 vs ok，异常都必须优先保留
        for label, anomaly in (
            ("mismatch", mismatch_resp),
            ("unavailable_private", unavail_priv),
            ("unavailable_deleted", unavail_del),
            ("captcha", captcha_resp),
            ("login_expired", login_resp),
        ):
            for order_name, seq in (("forward", [anomaly, ok_resp]), ("reverse", [ok_resp, anomaly])):
                with self.subTest(anomaly=label, order=order_name):
                    state: dict = {}
                    for item in seq:
                        state = merge_profile_response_state(state, item)
                    self.assertFalse(state.get("ok"), f"{label}/{order_name} must not become ok")
                    decision = evaluate_profile_lookup_state(
                        actual_url=target_url, expected_sec_uid=target_sec, expected_uid=target_uid,
                        expected_profile_url=target_url, login_expired=False, has_captcha=False,
                        captured=state, unavailable_text="", user_info_text="抖音号：dom_leak", user_info_count=1,
                    )
                    self.assertEqual(decision["action"], "fail")

        # 多响应组合：login_expired > captcha > unavailable > mismatch > ok > generic
        combos = [
            ([ok_resp, mismatch_resp, ok_resp, unavail_priv, ok_resp, captcha_resp, ok_resp, login_resp, ok_resp], "login_expired"),
            ([ok_resp, mismatch_resp, ok_resp, unavail_priv, ok_resp, captcha_resp, ok_resp], "captcha"),
            ([ok_resp, mismatch_resp, ok_resp, unavail_priv, ok_resp], "unavailable"),
            ([ok_resp, mismatch_resp, ok_resp], "mismatch"),
            ([generic_err, ok_resp], "ok"),
        ]
        for seq, expect_key in combos:
            state = {}
            for item in seq:
                state = merge_profile_response_state(state, item)
            self.assertTrue(state.get(expect_key), f"expected {expect_key} in {state}")

        # 同级异常保留首个原因（私密不被后续注销或 ok 覆盖）
        state_same = {}
        for item in (unavail_priv, unavail_del, ok_resp):
            state_same = merge_profile_response_state(state_same, item)
        self.assertEqual(state_same.get("error"), "该用户已设为私密账号")


class IdentityDbAndServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-core-")
        db.DB_PATH = Path(self._tmpdir.name) / "test.db"
        db.init_db()

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def test_legacy_migration_splits_internal_ids_without_spoofing_douyin_id(self) -> None:
        with db.session() as conn:
            now = db.now_iso()
            conn.execute(
                "INSERT INTO leads(platform, data_mode, unique_key, platform_user_id, nickname, profile_url, "
                "ip_location, region, score, grade, status, note, first_seen, last_seen, created_at, updated_at) "
                "VALUES ('douyin','real','MS4wLjABAAAA_legacy1','MS4wLjABAAAA_legacy1','老线索1',"
                "'https://www.douyin.com/user/MS4wLjABAAAA_legacy1','湖南','湖南',35,'A','following','跟进中备注',?,?,?,?)",
                (now, now, now, now),
            )
            conn.execute(
                "INSERT INTO leads(platform, data_mode, unique_key, platform_user_id, nickname, profile_url, "
                "ip_location, region, score, grade, status, first_seen, last_seen, created_at, updated_at) "
                "VALUES ('douyin','real','777888999000','777888999000','数字UID老线索','','湖南','湖南',18,'B','new',?,?,?,?)",
                (now, now, now, now),
            )
            conn.execute("UPDATE leads SET sec_uid='', douyin_uid='', douyin_id='', douyin_id_status=''")
        db.init_db()
        with db.session() as conn:
            rows = {r["nickname"]: dict(r) for r in conn.execute("SELECT * FROM leads").fetchall()}
            l1 = rows["老线索1"]
            self.assertEqual(l1["sec_uid"], "MS4wLjABAAAA_legacy1")
            self.assertEqual(l1["douyin_uid"], "")
            self.assertEqual(l1["douyin_id"], "")
            self.assertEqual(l1["douyin_id_status"], "missing")
            self.assertEqual(l1["score"], 35)
            self.assertEqual(l1["status"], "following")
            l2 = rows["数字UID老线索"]
            self.assertEqual(l2["douyin_uid"], "777888999000")
            self.assertEqual(l2["douyin_id"], "")

    def test_manual_priority_version_guard_and_url_conflict_validation(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [{
                "text": "2027湖南单招怎么报名？",
                "nickname": "并发同学",
                "sec_uid": "MS4wLjABAAAA_race1",
                "uid": "555000111",
                "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_race1",
                "author_region": "湖南",
                "video_id": "v_r1",
            }])
            lid = service.list_leads(conn)["items"][0]["id"]

            # 1) 发起补全 -> 人工修改 -> 迟到自动响应必须被丢弃（不得覆盖人工号码）
            pending = service.mark_identity_lookup_pending(conn, lid)
            lookup_ver = pending["lookup_version"]
            service.update_lead_identity(conn, lid, {"douyin_id": "manual_winner"})
            late = service.apply_identity_lookup_result(
                conn, lid, douyin_id="late_loser", sec_uid="MS4wLjABAAAA_race1",
                douyin_uid="555000111", source="profile_api", expected_version=lookup_ver,
            )
            self.assertFalse(late["ok"])
            self.assertTrue(late.get("skipped"))
            after = service.get_lead(conn, lid)
            self.assertEqual(after["douyin_id"], "manual_winner")
            self.assertEqual(after["douyin_id_source"], "manual")
            self.assertEqual(after["douyin_id_status"], "manual")

            # 2) 已人工录入号码禁止再发起自动补全，也不被直接调用或采集覆盖
            with self.assertRaises(service.ServiceError):
                service.prepare_identity_lookup(conn, lid)
            blocked = service.apply_identity_lookup_result(
                conn, lid, douyin_id="auto_overwrite", sec_uid="MS4wLjABAAAA_race1",
                douyin_uid="555000111", source="profile_api",
            )
            self.assertTrue(blocked.get("manual_protected"))
            self.assertEqual(service.get_lead(conn, lid)["douyin_id"], "manual_winner")

            # 3) 人工清空期间有在途补全 -> 迟到响应也必须被版本拦截
            service.update_lead_identity(conn, lid, {"douyin_id": ""})
            p2 = service.mark_identity_lookup_pending(conn, lid)
            service.update_lead_identity(conn, lid, {"douyin_id": ""})
            late2 = service.apply_identity_lookup_result(
                conn, lid, douyin_id="late_after_clear", sec_uid="MS4wLjABAAAA_race1",
                douyin_uid="555000111", source="profile_api", expected_version=p2["lookup_version"],
            )
            self.assertFalse(late2["ok"])
            self.assertTrue(late2.get("stale"))
            self.assertEqual(service.get_lead(conn, lid)["douyin_id"], "")

            # 4) 人工修改冲突的 profile_url / sec_uid / uid 必须被拒绝
            with self.assertRaises(service.ServiceError):
                service.update_lead_identity(conn, lid, {"profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_OTHER"})
            with self.assertRaises(service.ServiceError):
                service.update_lead_identity(conn, lid, {"sec_uid": "MS4wLjABAAAA_OTHER"})
            with self.assertRaises(service.ServiceError):
                service.update_lead_identity(conn, lid, {"profile_url": "https://www.douyin.com/user/999888777"})

    def test_manual_identity_blocks_simultaneous_bypass_and_cross_lead_binding(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "t1", "nickname": "线索A",
                    "sec_uid": "MS4wLjABAAAA_A_1", "uid": "111001",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_A_1",
                    "author_region": "湖南", "video_id": "v1",
                },
                {
                    "text": "t2", "nickname": "线索B匿名",
                    "author_region": "湖南", "video_id": "v2",
                },
                {
                    "text": "t3", "nickname": "回收站线索C",
                    "sec_uid": "MS4wLjABAAAA_C_TRASH", "uid": "333003",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_C_TRASH",
                    "author_region": "湖南", "video_id": "v3",
                },
            ])
            leads = {x["nickname"]: x for x in service.list_leads(conn)["items"]}
            la, lb, lc = leads["线索A"], leads["线索B匿名"], leads["回收站线索C"]
            # 模拟历史 url: 线索A（使用真实 profile_url 指纹），测试同时修改三字段绕过
            real_url_uk = "url:" + service._fingerprint([la["profile_url"]])[:20]
            conn.execute("UPDATE leads SET unique_key = ? WHERE id = ?", (real_url_uk, la["id"]))
            service.trash_leads(conn, [lc["id"]], reason="test")

            # 1) 同时修改 sec_uid + uid + profile_url 必须拒绝（url: unique_key 冲突 + anon: 只读拦截双保险）
            with self.assertRaisesRegex(service.ServiceError, "冲突|只读"):
                service.update_lead_identity(conn, la["id"], {
                    "sec_uid": "MS4wLjABAAAA_HIJACK",
                    "douyin_uid": "999999",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_HIJACK",
                })
            conn.execute("UPDATE leads SET unique_key = 'anon:legacyhash00001' WHERE id = ?", (la["id"],))
            with self.assertRaisesRegex(service.ServiceError, "只读"):
                service.update_lead_identity(conn, la["id"], {
                    "sec_uid": "MS4wLjABAAAA_HIJACK",
                    "douyin_uid": "999999",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_HIJACK",
                })
            conn.execute("UPDATE leads SET unique_key = ? WHERE id = ?", (real_url_uk, la["id"]))
            # 2) 清空已确认的内部 ID / 主页链接必须拒绝
            for field in ("sec_uid", "douyin_uid", "profile_url"):
                with self.assertRaisesRegex(service.ServiceError, "只读"):
                    service.update_lead_identity(conn, la["id"], {field: ""})
            # 3) 传入原值不变 + 修改公开抖音号允许成功
            ok_same = service.update_lead_identity(conn, la["id"], {
                "douyin_id": "teacher_ok_a",
                "sec_uid": "MS4wLjABAAAA_A_1",
                "douyin_uid": "111001",
                "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_A_1",
            })
            self.assertEqual(ok_same["lead"]["douyin_id"], "teacher_ok_a")
            self.assertEqual(ok_same["lead"]["sec_uid"], "MS4wLjABAAAA_A_1")

            # 4) 匿名线索 B 禁止关联线索 A 或回收站线索 C 已绑定的内部 ID / 主页链接
            for target_payload in (
                {"sec_uid": "MS4wLjABAAAA_A_1"},
                {"douyin_uid": "111001"},
                {"profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_A_1"},
                {"sec_uid": "MS4wLjABAAAA_C_TRASH"},
                {"douyin_uid": "333003"},
                {"profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_C_TRASH"},
            ):
                with self.assertRaisesRegex(service.ServiceError, "已被其他线索"):
                    service.update_lead_identity(conn, lb["id"], target_payload)
            # 5) 匿名线索 B 即使填全新未使用的 sec_uid，普通人工录入也只允许改公开抖音号
            with self.assertRaisesRegex(service.ServiceError, "仅允许修改公开抖音号"):
                service.update_lead_identity(conn, lb["id"], {"sec_uid": "MS4wLjABAAAA_BRAND_NEW"})
            # 但允许仅修改公开抖音号
            ok_b = service.update_lead_identity(conn, lb["id"], {"douyin_id": "anon_manual_b"})
            self.assertEqual(ok_b["lead"]["douyin_id"], "anon_manual_b")
            self.assertEqual(ok_b["lead"]["sec_uid"], "")
            # 6) apply_identity_lookup_result 也禁止把他人已绑定的 uid 填入空位
            conflict_res = service.apply_identity_lookup_result(
                conn, la["id"], douyin_id="x", sec_uid="MS4wLjABAAAA_A_1",
                douyin_uid="111001", source="profile_api",
            )
            self.assertTrue(conflict_res.get("manual_protected"))
            # 构造一条 sec_uid=MS4wLjABAAAA_FREE、uid 为空的线索，尝试填入线索 C 的 uid=333003
            service.ingest_records(conn, [{
                "text": "t4", "nickname": "线索D", "sec_uid": "MS4wLjABAAAA_FREE_D",
                "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_FREE_D",
                "author_region": "湖南", "video_id": "v4",
            }])
            ld_id = [x for x in service.list_leads(conn)["items"] if x["nickname"] == "线索D"][0]["id"]
            bad_fill = service.apply_identity_lookup_result(
                conn, ld_id, douyin_id="free_handle", sec_uid="MS4wLjABAAAA_FREE_D",
                douyin_uid="333003", source="profile_api",
            )
            self.assertFalse(bad_fill["ok"])
            self.assertIn("已被其他线索", bad_fill["error"])
            self.assertEqual(service.get_lead(conn, ld_id)["douyin_uid"], "")

    def test_like_escaping_exact_search_and_interrupted_recovery(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "t1", "nickname": "A", "sec_uid": "MS4wLjABAAAA_lk1", "douyin_id": "hn_01", "author_region": "湖南", "video_id": "v1"},
                {"text": "t2", "nickname": "B", "sec_uid": "MS4wLjABAAAA_lk2", "douyin_id": "hnX01", "author_region": "湖南", "video_id": "v2"},
                {"text": "t3 100%确认", "nickname": "C", "sec_uid": "MS4wLjABAAAA_lk3", "douyin_id": "pct_user", "author_region": "湖南", "video_id": "v3"},
            ])
            # 返工 #4：_ 和 % 与 \ 不作为通配符
            self.assertEqual([x["douyin_id"] for x in service.list_leads(conn, query="hn_01")["items"]], ["hn_01"])
            self.assertEqual([x["nickname"] for x in service.list_leads(conn, query="100%")["items"]], ["C"])
            self.assertEqual([x["nickname"] for x in service.list_leads(conn, query="%")["items"]], ["C"])
            self.assertEqual(service.list_leads(conn, query="\\")["total"], 0)
            # 精确抖音号搜索
            self.assertEqual(service.list_leads(conn, douyin_id="hn_0")["total"], 0)
            self.assertEqual([x["douyin_id"] for x in service.list_leads(conn, douyin_id="@hn_01")["items"]], ["hn_01"])

            # 返工 #5：中断 pending 恢复，保留原号码并拦截孤儿迟到写入
            l1 = [x for x in service.list_leads(conn)["items"] if x["douyin_id"] == "hn_01"][0]
            l2 = [x for x in service.list_leads(conn)["items"] if x["douyin_id"] == "hnX01"][0]
            service.update_lead_identity(conn, l2["id"], {"douyin_id": ""})
            p1 = service.mark_identity_lookup_pending(conn, l1["id"])
            p2 = service.mark_identity_lookup_pending(conn, l2["id"])
            recovered = service.recover_interrupted_identity_lookups(conn)
            self.assertEqual(recovered, 2)
            l1_after = service.get_lead(conn, l1["id"])
            l2_after = service.get_lead(conn, l2["id"])
            self.assertEqual(l1_after["douyin_id"], "hn_01")
            self.assertEqual(l1_after["douyin_id_status"], "resolved")
            self.assertEqual(l1_after["douyin_id_lookup_result"], "interrupted")
            self.assertEqual(l2_after["douyin_id"], "")
            self.assertEqual(l2_after["douyin_id_status"], "failed")
            self.assertEqual(l2_after["douyin_id_lookup_result"], "interrupted")
            # 恢复后孤儿进程迟到结果被版本拦截
            zombie = service.apply_identity_lookup_result(
                conn, l2["id"], douyin_id="zombie_id", sec_uid="MS4wLjABAAAA_lk2",
                source="profile_api", expected_version=p2["lookup_version"],
            )
            self.assertTrue(zombie.get("stale"))
            self.assertEqual(service.get_lead(conn, l2["id"])["douyin_id"], "")
            # 恢复后允许重新发起单条补全
            p2_retry = service.mark_identity_lookup_pending(conn, l2["id"])
            self.assertGreater(p2_retry["lookup_version"], p1["lookup_version"])

    def test_dedup_never_merges_by_douyin_id_and_preserves_follow_score_annotation(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "2027湖南单招怎么报名？", "nickname": "甲同学",
                    "sec_uid": "MS4wLjABAAAA_alpha", "uid": "111000222001", "unique_id": "shared_handle_01",
                    "author_region": "湖南", "video_id": "v1", "platform_comment_id": "cid_a1",
                    "comment_published_at": "2026-12-10T10:00:00+00:00", "source": "douyin_collector",
                },
                {
                    "text": "2027湖南单招学费多少？", "nickname": "乙同学",
                    "sec_uid": "MS4wLjABAAAA_beta", "uid": "111000222002", "unique_id": "shared_handle_01",
                    "author_region": "湖南", "video_id": "v1", "platform_comment_id": "cid_b1",
                    "comment_published_at": "2026-12-11T10:00:00+00:00", "source": "douyin_collector",
                },
            ])
            leads = service.list_leads(conn)["items"]
            self.assertEqual(len(leads), 2)
            alpha = [x for x in leads if x["sec_uid"] == "MS4wLjABAAAA_alpha"][0]
            service.update_lead(conn, alpha["id"], {"status": "contacted", "note": "已加微信"})
            service.set_annotation(conn, alpha["id"], {"label": "high_intent", "note": "明确备考"})
            orig_logs = conn.execute("SELECT COUNT(*) FROM follow_logs WHERE lead_id = ?", (alpha["id"],)).fetchone()[0]

            service.ingest_records(conn, [{
                "text": "补充问下长沙民政单招", "nickname": "甲同学",
                "sec_uid": "MS4wLjABAAAA_alpha", "uid": "111000222001", "unique_id": "alpha_new_handle",
                "author_region": "湖南", "video_id": "v2", "platform_comment_id": "cid_a2", "source": "douyin_collector",
            }])
            alpha_after = service.get_lead(conn, alpha["id"])
            self.assertEqual(alpha_after["unique_key"], "MS4wLjABAAAA_alpha")
            self.assertEqual(alpha_after["douyin_id"], "alpha_new_handle")
            self.assertEqual(alpha_after["status"], "contacted")
            self.assertEqual(alpha_after["annotation"]["label"], "high_intent")

            res = service.update_lead_identity(conn, alpha["id"], {"douyin_id": "@manual_alpha"})
            self.assertEqual(res["lead"]["douyin_id"], "manual_alpha")
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM follow_logs WHERE lead_id = ?", (alpha["id"],)).fetchone()[0],
                orig_logs,
            )
            service.ingest_records(conn, [{
                "text": "自动带不同抖音号", "nickname": "甲同学",
                "sec_uid": "MS4wLjABAAAA_alpha", "unique_id": "auto_overwrite_attempt",
                "author_region": "湖南", "video_id": "v4", "platform_comment_id": "cid_a4", "source": "douyin_collector",
            }])
            self.assertEqual(service.get_lead(conn, alpha["id"])["douyin_id"], "manual_alpha")
            dup_res = service.update_lead_identity(conn, alpha["id"], {"douyin_id": "shared_handle_01"})
            self.assertIn("不会按抖音号自动合并", dup_res["warning"])
            self.assertEqual(service.list_leads(conn)["total"], 2)

    def test_duplicate_comment_backfills_missing_douyin_id_without_updating_active_time(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [{
                "text": "湖南单招好考吗？", "nickname": "回填同学", "sec_uid": "MS4wLjABAAAA_bf1",
                "author_region": "湖南", "video_id": "v_bf", "platform_comment_id": "cid_bf1",
                "comment_published_at": "2026-12-01T08:00:00+00:00", "captured_at": "2026-12-02T08:00:00+00:00",
            }])
            lead = service.list_leads(conn)["items"][0]
            service.ingest_records(conn, [{
                "text": "湖南单招好考吗？", "nickname": "回填同学", "sec_uid": "MS4wLjABAAAA_bf1",
                "uid": "9988776655", "unique_id": "backfilled_dy_01",
                "author_region": "湖南", "video_id": "v_bf", "platform_comment_id": "cid_bf1",
                "captured_at": "2026-12-22T08:00:00+00:00", "source": "douyin_collector",
            }])
            after = service.get_lead(conn, lead["id"])
            self.assertEqual(after["douyin_id"], "backfilled_dy_01")
            self.assertEqual(after["last_active_at"], "2026-12-01T08:00:00+00:00")

    def _lookup_pair(self, conn):
        sec = "MS4wLjABAAAA_target"
        for i, (sid, uid) in enumerate(((sec, ""), (sec + "_other", "8000002"))):
            service.ingest_records(conn, [{
                "text": "单招咨询", "nickname": f"测试{i}", "video_id": f"pair{i}",
                "sec_uid": sid, "uid": uid, "author_region": "湖南",
                "profile_url": "https://www.douyin.com/user/" + sid,
            }])
        ids = {r["sec_uid"]: r["id"] for r in conn.execute("SELECT id, sec_uid FROM leads")}
        return ids[sec], ids[sec + "_other"], sec

    def test_failed_lookup_cannot_bind_another_uid_then_retry(self):
        with db.session() as conn:
            target, owner, sec = self._lookup_pair(conn)
            for handle in ("", "wrong_handle", "wrong_handle"):
                version = service.mark_identity_lookup_pending(conn, target)["lookup_version"]
                result = service.apply_identity_lookup_result(
                    conn, target, sec_uid=sec, douyin_uid="8000002", douyin_id=handle,
                    expected_version=version, error="" if handle else "未返回公开抖音号",
                )
                self.assertFalse(result["ok"])
                if handle:
                    self.assertIn("已被其他线索", result["error"])
                row = service.get_lead(conn, target)
                self.assertEqual((row["douyin_uid"], row["douyin_id"]), ("", ""))
                self.assertEqual(row["douyin_id_version"], version + 1)
                self.assertEqual(row["douyin_id_lookup_result"], "failed")
                self.assertEqual(service.get_lead(conn, owner)["douyin_uid"], "8000002")
            # 合法的独立 ID 可以补全，主页路径前缀相同不代表同一用户。
            version = service.mark_identity_lookup_pending(conn, target)["lookup_version"]
            result = service.apply_identity_lookup_result(
                conn, target, sec_uid=sec, douyin_uid="8000001", douyin_id="right_handle",
                expected_version=version,
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(service.get_lead(conn, target)["douyin_uid"], "8000001")

    def test_lookup_rechecks_already_populated_uid_including_trash(self):
        with db.session() as conn:
            target, owner, sec = self._lookup_pair(conn)
            conn.execute("UPDATE leads SET douyin_uid = '8000002' WHERE id = ?", (target,))
            for trashed in (False, True):
                if trashed:
                    service.trash_leads(conn, [owner], reason="test")
                version = service.mark_identity_lookup_pending(conn, target)["lookup_version"]
                result = service.apply_identity_lookup_result(
                    conn, target, sec_uid=sec, douyin_uid="8000002", douyin_id="wrong_handle",
                    expected_version=version,
                )
                self.assertFalse(result["ok"])
                self.assertIn("已被其他线索", result["error"])
                self.assertEqual(service.get_lead(conn, target)["douyin_id"], "")

    def test_failed_or_interrupted_lookup_never_changes_identity_fields(self):
        with db.session() as conn:
            target, _, sec = self._lookup_pair(conn)
            conn.execute("UPDATE leads SET sec_uid = '' WHERE id = ?", (target,))
            def identity():
                return tuple(conn.execute(
                    "SELECT unique_key, platform_user_id, profile_url, sec_uid, douyin_uid, "
                    "douyin_id, douyin_id_source, douyin_id_updated_at FROM leads WHERE id = ?",
                    (target,),
                ).fetchone())
            before = identity()
            for args in ({"error": "私密账号"}, {"error": "注销"}, {"error": "登录失效"},
                         {"error": "安全验证", "douyin_id": "bad_handle"},
                         {"result_code": "failed", "douyin_id": "bad_handle"},
                         {"result_code": "interrupted", "douyin_id": "bad_handle"}, {}):
                with self.subTest(args=args):
                    version = service.mark_identity_lookup_pending(conn, target)["lookup_version"]
                    result = service.apply_identity_lookup_result(
                        conn, target, sec_uid=sec, douyin_uid="8000001", expected_version=version, **args,
                    )
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["result"], args.get("result_code", "failed"))
                    self.assertEqual(identity(), before)

    def test_apply_lookup_result_strict_identity_and_preserves_existing_handle(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [{
                "text": "想问单招专业", "nickname": "校验同学", "sec_uid": "MS4wLjABAAAA_chk1",
                "uid": "555666777888", "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_chk1",
                "author_region": "湖南", "video_id": "v_c1",
            }])
            lead_id = service.list_leads(conn)["items"][0]["id"]
            # sec_uid 不一致或缺失 uid -> 拒绝
            bad = service.apply_identity_lookup_result(
                conn, lead_id, douyin_id="other_user", sec_uid="MS4wLjABAAAA_wrong",
                douyin_uid="555666777888", source="profile_api",
            )
            self.assertFalse(bad["ok"])
            self.assertEqual(service.get_lead(conn, lead_id)["douyin_id"], "")
            missing_uid = service.apply_identity_lookup_result(
                conn, lead_id, douyin_id="no_uid_user", sec_uid="MS4wLjABAAAA_chk1",
                source="profile_api",
            )
            self.assertFalse(missing_uid["ok"])
            self.assertEqual(service.get_lead(conn, lead_id)["douyin_id"], "")
            bad_url = service.apply_identity_lookup_result(
                conn, lead_id, douyin_id="ok_user", sec_uid="MS4wLjABAAAA_chk1",
                douyin_uid="555666777888", source="profile_api",
                actual_profile_url="https://www.douyin.com/user/MS4wLjABAAAA_OTHER",
            )
            self.assertFalse(bad_url["ok"])
            # 正常写入
            ok = service.apply_identity_lookup_result(
                conn, lead_id, douyin_id="00123456789012345678",
                douyin_uid="555666777888", sec_uid="MS4wLjABAAAA_chk1", source="profile_api",
                actual_profile_url="https://www.douyin.com/user/MS4wLjABAAAA_chk1",
            )
            self.assertTrue(ok["ok"])
            self.assertEqual(service.get_lead(conn, lead_id)["douyin_id_lookup_result"], "ok")
            # 重查失败：保留原号，但 lookup_result 为 failed 且计入 failed_items
            fail2 = service.apply_identity_lookup_result(conn, lead_id, error="触发平台安全验证，已停止")
            self.assertFalse(fail2["ok"])
            self.assertEqual(fail2["result"], "failed")
            item2 = service.get_lead(conn, lead_id)
            self.assertEqual(item2["douyin_id"], "00123456789012345678")
            self.assertEqual(item2["douyin_id_status"], "resolved")
            self.assertEqual(item2["douyin_id_lookup_result"], "failed")
            prog = service.identity_progress(conn)
            self.assertEqual(prog["summary"]["failed"], 1)
            self.assertTrue(prog["failed_items"][0]["has_existing_id"])


class IdentityApiAndExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-api-")
        db.DB_PATH = Path(self._tmpdir.name) / "test-api.db"
        db.init_db()
        self.server = RadarServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.task_manager.shutdown()
        self.server.shutdown()
        self.server.server_close()
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def request(self, method: str, path: str, body: dict | None = None, raw: bool = False):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers)
        try:
            with urlopen(req, timeout=10) as resp:
                content = resp.read()
                if raw:
                    return resp.status, content, dict(resp.headers)
                return resp.status, json.loads(content.decode("utf-8"))
        except HTTPError as exc:
            content = exc.read()
            if raw:
                return exc.code, content, dict(exc.headers)
            return exc.code, json.loads(content.decode("utf-8"))

    def test_identity_endpoints_search_filter_progress_recover_and_locks(self) -> None:
        status, _ = self.request("POST", "/api/import", {
            "records": [
                {
                    "text": "2027湖南单招怎么报？", "nickname": "数字号同学",
                    "sec_uid": "MS4wLjABAAAA_exp1", "uid": "123456789012345",
                    "douyin_id": "00123456789012345678",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_exp1",
                    "author_region": "湖南·长沙", "video_id": "v_e1", "source": "douyin_collector",
                },
                {
                    "text": "湖南高职单招学校推荐", "nickname": "缺失号同学",
                    "sec_uid": "MS4wLjABAAAA_exp2",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_exp2",
                    "author_region": "湖南·株洲", "video_id": "v_e2",
                },
                {
                    "text": "演示评论", "nickname": "演示同学",
                    "author_id": "demo_id_1", "author_region": "湖南", "data_mode": "demo",
                },
            ],
        })
        self.assertEqual(status, 200)
        leads = self.request("GET", "/api/leads")[1]["items"]
        by_nick = {x["nickname"]: x for x in leads}
        has_id = by_nick["数字号同学"]
        missing_id = by_nick["缺失号同学"]
        demo_lead = by_nick["演示同学"]

        # 精确搜索与通配符转义
        s_exact = self.request("GET", "/api/leads?douyin_id=00123456789012345678")[1]
        self.assertEqual(s_exact["total"], 1)
        self.assertEqual(self.request("GET", "/api/leads?douyin_id=00123456789")[1]["total"], 0)
        self.assertEqual(self.request("GET", "/api/leads?q=%25")[1]["total"], 0)

        # 人工录入校验（冲突/只读/同时改三字段/跨线索绑定 -> 400）+ 锁定禁止自动补全
        st_bad_url, _ = self.request(
            "PATCH", f"/api/leads/{missing_id['id']}/identity",
            {"profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_WRONG"},
        )
        self.assertEqual(st_bad_url, 400)
        st_bypass, _ = self.request(
            "PATCH", f"/api/leads/{missing_id['id']}/identity",
            {
                "sec_uid": "MS4wLjABAAAA_exp1",
                "douyin_uid": "123456789012345",
                "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_exp1",
            },
        )
        self.assertEqual(st_bypass, 400)
        ok_status, ok_data = self.request(
            "PATCH", f"/api/leads/{missing_id['id']}/identity?blind=1", {"douyin_id": "manual_zz_02"},
        )
        self.assertEqual(ok_status, 200)
        self.assertNotIn("score", ok_data["lead"])
        with patch("importlib.util.find_spec", return_value=object()):
            st_manual_lk, err_manual_lk = self.request("POST", f"/api/leads/{missing_id['id']}/identity/lookup", {})
            self.assertEqual(st_manual_lk, 400)
            self.assertIn("人工录入", err_manual_lk["error"])

        # 演示线索/登录窗口/补全锁互斥
        self.assertEqual(self.request("POST", f"/api/leads/{demo_lead['id']}/identity/lookup", {})[0], 400)
        manager = self.server.task_manager
        fake_login = Mock()
        fake_login.poll.return_value = None
        with patch("importlib.util.find_spec", return_value=object()), patch.object(manager, "_login_process", fake_login):
            self.assertEqual(self.request("POST", f"/api/leads/{has_id['id']}/identity/lookup", {})[0], 400)
        fake_lookup = Mock()
        fake_lookup.poll.return_value = None
        with patch.object(manager, "_lookup_process", fake_lookup), patch.object(manager, "_lookup_info", {"lead_id": has_id["id"]}):
            self.assertEqual(self.request("POST", "/api/tasks", {"mode": "real", "keywords": ["单招"]})[0], 400)
            self.assertEqual(self.request("POST", "/api/system/login", {})[0], 400)

        # 失效 pending 恢复 API
        self.request("PATCH", f"/api/leads/{missing_id['id']}/identity", {"douyin_id": ""})
        with db.session() as conn:
            service.mark_identity_lookup_pending(conn, missing_id["id"])
        prog_stale = self.request("GET", "/api/identity/progress")[1]
        self.assertEqual(prog_stale["stale_pending_count"], 1)
        rec_res = self.request("POST", "/api/identity/recover", {})[1]
        self.assertEqual(rec_res["recovered"], 1)
        self.assertEqual(self.request("GET", "/api/identity/progress")[1]["stale_pending_count"], 0)

        # 模拟发起单条补全返回 202 并传 --expected-version
        release_evt = threading.Event()
        fake_proc = Mock()
        fake_proc.pid = 42424
        fake_proc.poll.return_value = None
        fake_proc.wait.side_effect = lambda: (release_evt.wait(timeout=5), 0)[1]
        try:
            with patch("importlib.util.find_spec", return_value=object()), patch("app.server.subprocess.Popen", return_value=fake_proc) as popen_mock:
                st_lk, lk_data = self.request("POST", f"/api/leads/{missing_id['id']}/identity/lookup", {})
                self.assertEqual(st_lk, 202)
                self.assertEqual(lk_data["lead"]["douyin_id_status"], "pending")
                cmd = popen_mock.call_args.args[0]
                self.assertIn("--expected-version", cmd)
        finally:
            release_evt.set()

        # CSV 与 XLSX 导出校验
        st_csv, csv_bytes, _ = self.request("GET", "/api/leads/export", raw=True)
        self.assertEqual(st_csv, 200)
        csv_rows = list(csv.reader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
        hdr = csv_rows[0]
        self.assertEqual(hdr[:4], ["意向等级", "昵称", "抖音号", "主页链接"])
        self.assertEqual(hdr[-1], "线索ID")
        self.assertFalse(set(hdr) & {"uid", "sec_uid", "抖音用户ID"})
        self.assertTrue(all(len(row) == len(hdr) for row in csv_rows))
        csv_by_nick = {r[1]: r for r in csv_rows[1:]}
        self.assertEqual(csv_by_nick["数字号同学"][hdr.index("抖音号")], "00123456789012345678")
        self.assertEqual(csv_by_nick["缺失号同学"][hdr.index("抖音号")], "未获取")

        st_xlsx, xlsx_bytes, _ = self.request("GET", "/api/leads/export.xlsx", raw=True)
        self.assertEqual(st_xlsx, 200)
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as wb:
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            rns = {"r": "http://schemas.openxmlformats.org/package/2006/relationships"}
            styles = ET.fromstring(wb.read("xl/styles.xml"))
            self.assertEqual(styles.findall(".//s:cellXfs/s:xf", ns)[4].attrib.get("numFmtId"), "49")
            sheet1 = ET.fromstring(wb.read("xl/worksheets/sheet1.xml"))
            rels = ET.fromstring(wb.read("xl/worksheets/_rels/sheet1.xml.rels"))
            rel_targets = {el.attrib["Target"] for el in rels.findall("r:Relationship", rns)}
            self.assertIn("https://www.douyin.com/user/MS4wLjABAAAA_exp1", rel_targets)
            self.assertIn("https://www.douyin.com/user/MS4wLjABAAAA_exp2", rel_targets)
            self.assertEqual({h.get("ref") for h in sheet1.findall(".//s:hyperlinks/s:hyperlink", ns)}, {"D2", "D3"})
            rows = sheet1.findall(".//s:row", ns)
            headers = ["".join(c.itertext()) for c in rows[0]]
            self.assertEqual(headers[:4], hdr[:4])
            self.assertEqual(headers[-1], "线索ID")
            self.assertFalse(set(headers) & {"uid", "sec_uid", "抖音用户ID"})
            for row in rows[1:]:
                self.assertEqual(len(row), len(headers))
                self.assertEqual("".join(row[3].itertext()), "打开抖音主页" if row[3].get("r") in {"D2", "D3"} else "未获取")
                self.assertEqual("".join(row[2].itertext()), csv_by_nick["".join(row[1].itertext())][2])


class IdentityBatchQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-batch-")
        db.DB_PATH = Path(self._tmpdir.name) / "batch.db"
        db.init_db()
        self._seq = 0

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def _make_lead(self, nickname: str, grade: str = "A", author_region: str = "湖南·长沙", **fields):
        self._seq += 1
        n = self._seq
        sec = f"MS4wLjABAAAA_batch_{n:03d}"
        uid = f"7000000000{n:05d}"
        rec = {
            "text": f"2027湖南单招报名咨询 {nickname}",
            "nickname": nickname,
            "sec_uid": sec,
            "uid": uid,
            "profile_url": f"https://www.douyin.com/user/{sec}",
            "author_region": author_region,
            "video_id": f"v_batch_{n}",
            "source": "douyin_collector",
        }
        with db.session() as conn:
            service.ingest_records(conn, [rec])
            row = conn.execute("SELECT id FROM leads WHERE sec_uid = ?", (sec,)).fetchone()
            updates = {"grade": grade, **fields}
            sets = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE leads SET {sets} WHERE id = ?", [*updates.values(), int(row["id"])])
            return dict(conn.execute("SELECT * FROM leads WHERE id = ?", (int(row["id"]),)).fetchone())

    def test_batch_scope_skip_rules_and_a_first_priority(self) -> None:
        a1 = self._make_lead("A待补1", "A")
        b1 = self._make_lead("B待补1", "B")
        c1 = self._make_lead("C待补1", "C")
        resolved = self._make_lead("已获取1", "A", douyin_id="got_dy_01", douyin_id_status="resolved", douyin_id_source="profile_api")
        manual = self._make_lead("人工1", "A", douyin_id="manual_dy_01", douyin_id_status="manual", douyin_id_source="manual")
        private = self._make_lead("私密1", "A", douyin_id_lookup_result="private")
        deleted = self._make_lead("注销1", "A", douyin_id_lookup_result="deleted")
        self._make_lead("演示1", "A", data_mode="demo")
        self._make_lead("回收站1", "A", deleted_at=db.now_iso())
        self._make_lead("外省1", "A", ip_location="广东·广州")

        with db.session() as conn:
            preview = service.preview_identity_batch(conn, {"scope_type": "filters", "filters": {}})
            self.assertEqual(preview["scope_type"], "filters")
            self.assertEqual(preview["total_candidates"], 7)
            self.assertEqual(preview["eligible"], 3)
            self.assertEqual(preview["skipped"], 4)
            self.assertEqual(preview["grade_counts"], {"A": 1, "B": 1, "C": 1})
            self.assertEqual(preview["skip_reasons"].get("已获取抖音号"), 1)
            self.assertEqual(preview["skip_reasons"].get("人工录入（已锁定）"), 1)
            self.assertEqual(preview["skip_reasons"].get("已确认私密账号"), 1)
            self.assertEqual(preview["skip_reasons"].get("已确认注销账号"), 1)

            job = create_previewed_batch(conn, {"scope_type": "filters", "filters": {}})
            self.assertEqual(job["status"], "queued")
            self.assertEqual(job["summary"]["eligible"], 3)
            self.assertEqual(job["summary"]["skipped"], 4)
            self.assertEqual(job["summary"]["pending"], 3)
            self.assertEqual(job["summary"]["grade_counts"], {"A": 1, "B": 1, "C": 1})
            pending_order = [it["lead_id"] for it in job["items"] if it["status"] == "pending"]
            self.assertEqual(pending_order, [a1["id"], b1["id"], c1["id"]])  # A → B → C 优先

            # 按等级范围：仅 A 类可补全 1 条
            grade_preview = service.preview_identity_batch(conn, {"scope_type": "grade", "grade": "A"})
            self.assertEqual(grade_preview["eligible"], 1)
            self.assertGreaterEqual(grade_preview["skipped"], 4)
            # 按勾选范围：只统计勾选的线索
            ids_preview = service.preview_identity_batch(conn, {"scope_type": "ids", "ids": [c1["id"], resolved["id"]]})
            self.assertEqual(ids_preview["total_candidates"], 2)
            self.assertEqual(ids_preview["eligible"], 1)
            self.assertEqual(ids_preview["skipped"], 1)
            # 已获取 / 人工录入 / 确认私密 / 注销 全部自动跳过，不允许创建空任务
            with self.assertRaises(service.ServiceError):
                create_previewed_batch(conn, {"scope_type": "ids", "ids": [resolved["id"], manual["id"], private["id"], deleted["id"]]})
            # 单条补全入口同样拒绝已确认私密 / 注销账号
            with self.assertRaises(service.ServiceError):
                service.prepare_identity_lookup(conn, private["id"])
            with self.assertRaises(service.ServiceError):
                service.prepare_identity_lookup(conn, deleted["id"])

            # 领取顺序仍为 A → B → C，领取后线索进入 pending 并递增版本
            first = service.claim_next_identity_batch_item(conn, job["id"], pid=12345)
            self.assertEqual(first["lead_id"], a1["id"])
            self.assertEqual(first["expected_version"], int(a1["douyin_id_version"]) + 1)
            claimed_row = conn.execute("SELECT douyin_id_status, douyin_id_lookup_result FROM leads WHERE id = ?", (a1["id"],)).fetchone()
            self.assertEqual(claimed_row["douyin_id_status"], "pending")
            self.assertEqual(claimed_row["douyin_id_lookup_result"], "pending")
            second = service.claim_next_identity_batch_item(conn, job["id"], pid=12345)
            self.assertEqual(second["lead_id"], b1["id"])
            third = service.claim_next_identity_batch_item(conn, job["id"], pid=12345)
            self.assertEqual(third["lead_id"], c1["id"])
            self.assertIsNone(service.claim_next_identity_batch_item(conn, job["id"], pid=12345))

    def test_batch_pause_resume_stop_retry_and_identity_safety(self) -> None:
        l1 = self._make_lead("批量1", "A")
        l2 = self._make_lead("批量2", "A")
        l3 = self._make_lead("批量3", "B")
        with db.session() as conn:
            job = create_previewed_batch(conn, {"scope_type": "ids", "ids": [l1["id"], l2["id"], l3["id"]]})
            job_id = job["id"]
            first = service.claim_next_identity_batch_item(conn, job_id, pid=1001)
            res1 = service.complete_identity_batch_item(
                conn, job_id, first["item_id"], first["lead_id"],
                expected_version=first["expected_version"],
                douyin_id="batch_dy_01",
                douyin_uid=str(first["target"]["douyin_uid"]),
                sec_uid=str(first["target"]["sec_uid"]),
                source="profile_api",
                actual_profile_url=str(first["target"]["profile_url"]),
                result_code="ok",
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["item_status"], "ok")
            row1 = conn.execute("SELECT * FROM leads WHERE id = ?", (first["lead_id"],)).fetchone()
            self.assertEqual(row1["douyin_id"], "batch_dy_01")
            self.assertEqual(row1["douyin_id_status"], "resolved")
            self.assertEqual(row1["douyin_id_lookup_result"], "ok")

            second = service.claim_next_identity_batch_item(conn, job_id, pid=1001)
            res2 = service.complete_identity_batch_item(
                conn, job_id, second["item_id"], second["lead_id"],
                expected_version=second["expected_version"],
                error="该用户已设为私密账号", result_code="private",
            )
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["item_status"], "private")
            row2 = conn.execute("SELECT * FROM leads WHERE id = ?", (second["lead_id"],)).fetchone()
            self.assertEqual(row2["douyin_id"], "")
            self.assertEqual(row2["douyin_id_lookup_result"], "private")
            self.assertEqual(row2["douyin_id_error"], "该用户已设为私密账号")

            # 暂停：保留断点，待补全项仍可继续；确认私密不进入失败重试
            paused = service.finalize_identity_batch_pause(conn, job_id, reason="user")
            self.assertEqual(paused["status"], "paused")
            self.assertTrue(paused["can_resume"])
            self.assertFalse(paused["can_pause"])
            self.assertFalse(paused["can_retry"])
            self.assertEqual(paused["summary"]["succeeded"], 1)
            self.assertEqual(paused["summary"]["private"], 1)
            self.assertEqual(paused["summary"]["retryable"], 0)
            with self.assertRaises(service.ServiceError):
                service.retry_failed_identity_batch_job(conn, job_id)

            resumed = service.resume_identity_batch_job(conn, job_id)
            self.assertEqual(resumed["status"], "queued")
            third = service.claim_next_identity_batch_item(conn, job_id, pid=1001)
            self.assertEqual(third["lead_id"], l3["id"])

            # 身份不一致（sec_uid / URL 属于他人）绝不写入任何身份字段，也不串号
            conflict = service.complete_identity_batch_item(
                conn, job_id, third["item_id"], third["lead_id"],
                expected_version=third["expected_version"],
                douyin_id="stolen_dy_99",
                sec_uid="MS4wLjABAAAA_other_person",
                douyin_uid="999999999999",
                source="profile_api",
                actual_profile_url="https://www.douyin.com/user/MS4wLjABAAAA_other_person",
                result_code="ok",
            )
            self.assertFalse(conflict["ok"])
            self.assertEqual(conflict["result"], "identity_conflict")
            self.assertEqual(conflict["item_status"], "identity_conflict")
            row3 = conn.execute("SELECT * FROM leads WHERE id = ?", (third["lead_id"],)).fetchone()
            self.assertEqual(row3["douyin_id"], "")
            self.assertEqual(row3["sec_uid"], third["target"]["sec_uid"])
            self.assertEqual(row3["douyin_uid"], third["target"]["douyin_uid"])
            self.assertEqual(row3["douyin_id_lookup_result"], "identity_conflict")

            # 全部处理完 -> completed；存在可重试失败项时可重新排队重试
            completed = service.finalize_identity_batch_completed(conn, job_id)
            self.assertEqual(completed["status"], "completed")
            self.assertFalse(completed["can_resume"])
            self.assertTrue(completed["can_retry"])
            self.assertEqual(completed["summary"]["succeeded"], 1)
            self.assertEqual(completed["summary"]["retryable"], 1)
            retried = service.retry_failed_identity_batch_job(conn, job_id)
            self.assertEqual(retried["status"], "queued")
            self.assertEqual(retried["summary"]["pending"], 1)
            again = service.claim_next_identity_batch_item(conn, job_id, pid=1002)
            self.assertEqual(again["lead_id"], l3["id"])
            ok3 = service.complete_identity_batch_item(
                conn, job_id, again["item_id"], again["lead_id"],
                expected_version=again["expected_version"],
                douyin_id="batch_dy_03",
                douyin_uid=str(again["target"]["douyin_uid"]),
                sec_uid=str(again["target"]["sec_uid"]),
                source="profile_api",
                actual_profile_url=str(again["target"]["profile_url"]),
                result_code="ok",
            )
            self.assertTrue(ok3["ok"])
            final = service.finalize_identity_batch_completed(conn, job_id)
            self.assertEqual(final["status"], "completed")
            self.assertEqual(final["summary"]["succeeded"], 2)
            self.assertEqual(final["summary"]["private"], 1)
            self.assertEqual(final["summary"]["retryable"], 0)
            # 已完成的成功项、确认私密项不被重试
            with self.assertRaises(service.ServiceError):
                service.retry_failed_identity_batch_job(conn, job_id)

    def test_batch_stop_recover_and_stale_manual_protection(self) -> None:
        l1 = self._make_lead("中断1", "A")
        l2 = self._make_lead("中断2", "B")
        with db.session() as conn:
            job = create_previewed_batch(conn, {"scope_type": "ids", "ids": [l1["id"], l2["id"]]})
            job_id = job["id"]
            first = service.claim_next_identity_batch_item(conn, job_id, pid=2001)
            # 停止：在途项复位为待补全，线索 pending 状态恢复为中断，可断点续跑
            stopped = service.finalize_identity_batch_stop(conn, job_id)
            self.assertEqual(stopped["status"], "stopped")
            self.assertEqual(stopped["summary"]["pending"], 2)
            self.assertEqual(stopped["summary"]["running"], 0)
            self.assertTrue(stopped["can_resume"])
            lead_row = conn.execute("SELECT * FROM leads WHERE id = ?", (first["lead_id"],)).fetchone()
            self.assertNotEqual(lead_row["douyin_id_status"], "pending")
            self.assertEqual(lead_row["douyin_id_lookup_result"], "interrupted")
            resumed = service.resume_identity_batch_job(conn, job_id)
            self.assertEqual(resumed["status"], "queued")
            again = service.claim_next_identity_batch_item(conn, job_id, pid=2002)
            self.assertIsNotNone(again)

            # 服务异常重启恢复：运行中任务置为已中断、保留断点，在途项复位
            conn.execute("UPDATE identity_batch_jobs SET status = 'running' WHERE id = ?", (job_id,))
            conn.execute("UPDATE identity_batch_items SET status = 'running' WHERE id = ?", (again["item_id"],))
            recovered = service.recover_interrupted_batches(conn)
            self.assertEqual(recovered, 1)
            recovered_job = service.get_identity_batch_job(conn, job_id)
            self.assertEqual(recovered_job["status"], "paused")
            self.assertEqual(recovered_job["pause_reason"], "interrupted")
            self.assertTrue(recovered_job["can_resume"])
            self.assertEqual(recovered_job["summary"]["pending"], 2)

            # 并发保护：领取后若线索被人工修改（版本变化），迟到结果必须丢弃
            resumed2 = service.resume_identity_batch_job(conn, job_id)
            self.assertEqual(resumed2["status"], "queued")
            step = service.claim_next_identity_batch_item(conn, job_id, pid=2003)
            self.assertIsNotNone(step)
            lead_id = step["lead_id"]
            service.update_lead_identity(conn, lead_id, {"douyin_id": "manual_fixed_01"})
            stale = service.complete_identity_batch_item(
                conn, job_id, step["item_id"], lead_id,
                expected_version=step["expected_version"],
                douyin_id="late_auto_99",
                sec_uid=str(step["target"]["sec_uid"]),
                douyin_uid=str(step["target"]["douyin_uid"]),
                source="profile_api",
                actual_profile_url=str(step["target"]["profile_url"]),
                result_code="ok",
            )
            self.assertFalse(stale["ok"])
            self.assertTrue(stale.get("stale") or stale.get("manual_protected") or stale.get("skipped"))
            self.assertEqual(stale["result"], "stale")
            self.assertEqual(stale["item_status"], "skipped")
            row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            self.assertEqual(row["douyin_id"], "manual_fixed_01")
            self.assertEqual(row["douyin_id_source"], "manual")
            self.assertEqual(row["douyin_id_status"], "manual")

    def test_auto_complete_setting_and_queue_guards(self) -> None:
        self._make_lead("自动1", "A")
        with db.session() as conn:
            self.assertFalse(bool(db.get_settings(conn).get("auto_complete_douyin_id")))
            self.assertIsNone(service.create_auto_identity_batch_job(conn))
            saved = service.save_settings(conn, {"auto_complete_douyin_id": True})
            self.assertTrue(bool(saved["auto_complete_douyin_id"]))
            auto_job = service.create_auto_identity_batch_job(conn, source_task_id=77)
            self.assertIsNotNone(auto_job)
            self.assertEqual(auto_job["mode"], "auto")
            self.assertEqual(auto_job["scope_type"], "auto")
            self.assertEqual(auto_job["source_task_id"], 77)
            self.assertEqual(auto_job["summary"]["eligible"], 1)
            # 已存在进行中/暂停任务时，不重复自动入队
            self.assertIsNone(service.create_auto_identity_batch_job(conn, source_task_id=78))
            # 已有暂停且仍有待补全时也不自动叠加任务
            service.finalize_identity_batch_pause(conn, auto_job["id"], reason="user")
            self.assertIsNone(service.create_auto_identity_batch_job(conn, source_task_id=79))
            # 关闭开关后不再自动入队
            saved_off = service.save_settings(conn, {"auto_complete_douyin_id": False})
            self.assertFalse(bool(saved_off["auto_complete_douyin_id"]))
            self.assertIsNone(service.create_auto_identity_batch_job(conn, source_task_id=80))


class IdentityBatchApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-batch-api-")
        db.DB_PATH = Path(self._tmpdir.name) / "batch-api.db"
        db.init_db()
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "2027湖南单招怎么报名？", "nickname": "接口待补1",
                    "sec_uid": "MS4wLjABAAAA_api1", "uid": "810000000000001",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_api1",
                    "author_region": "湖南·长沙", "video_id": "v_api1",
                },
                {
                    "text": "湖南单招学校推荐", "nickname": "接口待补2",
                    "sec_uid": "MS4wLjABAAAA_api2", "uid": "810000000000002",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_api2",
                    "author_region": "湖南·株洲", "video_id": "v_api2",
                },
                {
                    "text": "2027湖南单招咨询", "nickname": "接口已获取",
                    "sec_uid": "MS4wLjABAAAA_api3", "uid": "810000000000003",
                    "douyin_id": "api_got_03",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_api3",
                    "author_region": "湖南·长沙", "video_id": "v_api3",
                },
            ])
            conn.execute("UPDATE leads SET douyin_id_status = 'resolved', douyin_id_source = 'profile_api' WHERE sec_uid = 'MS4wLjABAAAA_api3'")
        self.server = RadarServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.task_manager.shutdown()
        self.server.shutdown()
        self.server.server_close()
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers)
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_batch_routes_progress_auto_settings_and_enqueue(self) -> None:
        st, data = self.request("GET", "/api/identity/batch")
        self.assertEqual(st, 200)
        self.assertEqual(data["jobs"], [])
        self.assertIn("process_active", data)
        self.assertIn("job", data)

        st, pv = self.request("POST", "/api/identity/batch/preview", {"scope_type": "filters", "filters": {}})
        self.assertEqual(st, 200)
        self.assertEqual(pv["eligible"], 2)
        self.assertEqual(pv["skipped"], 1)

        st, err = self.request("POST", "/api/identity/batch/999/pause", {})
        self.assertEqual(st, 400)
        self.assertIn("不存在", err["error"])

        with patch("app.server.TaskManager.create_identity_batch", return_value={"ok": True, "job": {"id": 9, "status": "running", "status_label": "补全中"}}):
            st, created = self.request("POST", "/api/identity/batch", {"scope_type": "filters", "filters": {}, "preview_signature": pv["preview_signature"]})
        self.assertEqual(st, 202)
        self.assertEqual(created["job"]["id"], 9)

        st, prog = self.request("GET", "/api/identity/progress")
        self.assertEqual(st, 200)
        self.assertIn("batch", prog)
        self.assertIn("batch_process_active", prog)
        st, sysinfo = self.request("GET", "/api/system")
        self.assertEqual(st, 200)
        self.assertIn("identity_batch_active", sysinfo)

        st, saved = self.request("PATCH", "/api/settings", {"auto_complete_douyin_id": True})
        self.assertEqual(st, 200)
        self.assertTrue(saved["settings"]["auto_complete_douyin_id"])
        st, saved_off = self.request("PATCH", "/api/settings", {"auto_complete_douyin_id": False})
        self.assertEqual(st, 200)
        self.assertFalse(saved_off["settings"]["auto_complete_douyin_id"])
        st, saved = self.request("PATCH", "/api/settings", {"auto_complete_douyin_id": True})
        self.assertEqual(st, 200)
        self.assertTrue(saved["settings"]["auto_complete_douyin_id"])

        # 采集任务结束后的自动补全入口（mock 后台进程启动，不访问真实抖音）
        now = db.now_iso()
        with db.session() as conn:
            cur = conn.execute(
                "INSERT INTO tasks(name, mode, status, keywords_json, config_json, created_at, started_at, finished_at) "
                "VALUES ('自动补全测试', 'real', 'completed', '[\"湖南单招\"]', '{}', ?, ?, ?)",
                (now, now, now),
            )
            task_id = int(cur.lastrowid)
        with patch("app.server.TaskManager.launch_identity_batch", side_effect=lambda job_id: {"ok": True, "job": {"id": job_id, "status": "running"}}) as mock_launch:
            job = self.server.task_manager._maybe_enqueue_auto_identity_batch(task_id)
            self.assertIsNotNone(job)
            mock_launch.assert_called_once()
            with db.session() as conn:
                rows = conn.execute("SELECT * FROM identity_batch_jobs ORDER BY id").fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["mode"], "auto")
                self.assertEqual(rows[0]["source_task_id"], task_id)
                self.assertEqual(rows[0]["status"], "queued")
            # 已有任务时再次触发不叠加
            self.server.task_manager._maybe_enqueue_auto_identity_batch(task_id)
            self.assertEqual(mock_launch.call_count, 1)




class IdentityBatchReworkServiceTests(unittest.TestCase):
    """P1-09B 专项返工回归：备用区域、验证码恢复、陈旧轮次保护。"""

    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-rework-")
        db.DB_PATH = Path(self._tmpdir.name) / "rework.db"
        db.init_db()
        self._seq = 0

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def _make_lead(self, nickname: str, grade: str = "A") -> dict:
        self._seq += 1
        n = self._seq
        sec = f"MS4wLjABAAAA_rw_{n:03d}"
        uid = f"9300000000{n:05d}"
        with db.session() as conn:
            service.ingest_records(conn, [{
                "text": f"2027湖南单招报名咨询 {nickname}",
                "nickname": nickname, "sec_uid": sec, "uid": uid,
                "profile_url": f"https://www.douyin.com/user/{sec}",
                "author_region": "湖南·长沙", "video_id": f"v_rw_{n}",
                "source": "douyin_collector",
            }])
            row = conn.execute("SELECT id FROM leads WHERE sec_uid = ?", (sec,)).fetchone()
            conn.execute("UPDATE leads SET grade = ? WHERE id = ?", (grade, int(row["id"])))
            return dict(conn.execute("SELECT * FROM leads WHERE id = ?", (int(row["id"]),)).fetchone())

    def test_status_message_requires_matching_user(self):
        sec = "MS4wLjABAAAA_target"
        for message, code in (("私密账号", "private"), ("已注销", "deleted"), ("已封禁", "banned")):
            for user in ({}, {"sec_uid": "MS4wLjABAAAA_other", "uid": "11"},
                         {"sec_uid": sec, "uid": "12"}, {"sec_uid": sec, "uid": "11"}):
                with self.subTest(message=message, user=user):
                    result = extract_profile_identity_from_payload(
                        {"status_code": 0, "status_msg": message, "user": user},
                        expected_sec_uid=sec, expected_uid="11",
                        request_url="https://www.douyin.com/aweme/v1/web/user/profile/other/?sec_user_id=" + sec,
                    )
                    expected = code if user == {"sec_uid": sec, "uid": "11"} else (
                        "identity_conflict" if user else "parse_failed")
                    self.assertEqual(result["result_code"], expected)

    def test_old_worker_cannot_pause_finish_or_claim_after_resume(self):
        from collector import douyin_collector as dc
        for outcome in ("captcha", "login_expired", "abort", "exception", "parse_failed"):
            with self.subTest(outcome=outcome):
                lead = self._make_lead(outcome)
                other = self._make_lead("next-" + outcome)
                with db.session() as conn:
                    job_id = create_previewed_batch(conn, {
                        "scope_type": "ids", "ids": [lead["id"], other["id"]],
                    })["id"]
                expected = []

                def late_reply(context, target, stop_check):
                    if expected:
                        raise RuntimeError("旧进程不应再领取下一条")
                    with db.session() as conn:
                        service.finalize_identity_batch_pause(conn, job_id)
                        service.resume_identity_batch_job(conn, job_id)
                        service.claim_next_identity_batch_item(conn, job_id, pid=7777)
                        expected.append(service.get_identity_batch_job(conn, job_id))
                    if outcome == "exception":
                        raise RuntimeError("迟到异常")
                    if outcome == "abort":
                        return {"aborted": "stop"}
                    return {"decision": {"action": "fail", "result_code": outcome, "error": "迟到"}}

                with patch.object(dc, "resolve_profile_with_context", side_effect=late_reply) as resolve:
                    dc.run_identity_batch(job_id, context_factory=Mock, lead_delay=0)
                self.assertEqual(resolve.call_count, 1)
                with db.session() as conn:
                    self.assertEqual(service.get_identity_batch_job(conn, job_id), expected[0])
                    service.finalize_identity_batch_stop(conn, job_id)

    def test_fallback_region_status_only_and_requires_confirmed_identity(self) -> None:
        sec = "MS4wLjABAAAA_fb_rule"
        uid = "930000000000099"
        target_url = f"https://www.douyin.com/user/{sec}"
        base = dict(
            actual_url=target_url, expected_sec_uid=sec, expected_uid=uid,
            expected_profile_url=target_url, login_expired=False, has_captcha=False,
            unavailable_text="", user_info_text="", user_info_count=0,
        )
        # 备用区域中的“抖音号”不得作为公开抖音号提取
        not_id = evaluate_profile_lookup_state(
            **base,
            captured={},
            profile_region_text="抖音号：wrong_fallback_88",
            profile_region_count=1,
            profile_region_source="fallback",
        )
        self.assertEqual(not_id["action"], "fail")
        self.assertNotEqual(not_id.get("douyin_id"), "wrong_fallback_88")
        # 备用区域文本未获接口身份确认前，不得据此判私密/注销
        unconfirmed = evaluate_profile_lookup_state(
            **base,
            captured={"ok": False, "result_code": "parse_failed", "error": "主页接口未公开返回抖音号"},
            profile_region_text="该用户为私密账号",
            profile_region_count=1,
            profile_region_source="fallback",
        )
        self.assertEqual(unconfirmed["action"], "fail")
        self.assertNotEqual(unconfirmed["result_code"], "private")
        unconfirmed_deleted = evaluate_profile_lookup_state(
            **base,
            captured={},
            profile_region_text="该用户账号已注销",
            profile_region_count=1,
            profile_region_source="fallback",
        )
        self.assertNotEqual(unconfirmed_deleted["result_code"], "deleted")
        # 接口已正向确认目标身份后，允许按备用区域确认状态
        confirmed = evaluate_profile_lookup_state(
            **base,
            captured={"ok": False, "not_public": True, "result_code": "not_public",
                      "sec_uid": sec, "douyin_uid": uid, "error": "未公开"},
            profile_region_text="该用户为私密账号",
            profile_region_count=1,
            profile_region_source="fallback",
        )
        self.assertEqual(confirmed["action"], "fail")
        self.assertEqual(confirmed["result_code"], "private")

    def test_resume_after_captcha_or_login_resumes_current_lead(self) -> None:
        l1 = self._make_lead("验证码恢复1", "A")
        l2 = self._make_lead("验证码恢复2", "B")
        with db.session() as conn:
            job = create_previewed_batch(conn, {"scope_type": "ids", "ids": [l1["id"], l2["id"]]})
            job_id = int(job["id"])
            step1 = service.claim_next_identity_batch_item(conn, job_id, pid=3001)
            self.assertEqual(step1["lead_id"], l1["id"])
            service.complete_identity_batch_item(
                conn, job_id, step1["item_id"], step1["lead_id"],
                expected_version=step1["expected_version"],
                error="触发平台验证码", result_code="captcha",
            )
            paused = service.finalize_identity_batch_pause(conn, job_id, reason="captcha")
            self.assertTrue(paused["can_resume"])
            service.resume_identity_batch_job(conn, job_id)
            # 继续后必须先从刚触发验证码的当前线索恢复，不得直接跳到下一条
            again = service.claim_next_identity_batch_item(conn, job_id, pid=3002)
            self.assertIsNotNone(again)
            self.assertEqual(again["lead_id"], l1["id"])
            # 登录失效同样从当前线索恢复
            service.complete_identity_batch_item(
                conn, job_id, again["item_id"], again["lead_id"],
                expected_version=again["expected_version"],
                error="登录态已失效", result_code="login_expired",
            )
            paused2 = service.finalize_identity_batch_pause(conn, job_id, reason="login_expired")
            self.assertTrue(paused2["can_resume"])
            service.resume_identity_batch_job(conn, job_id)
            again2 = service.claim_next_identity_batch_item(conn, job_id, pid=3003)
            self.assertIsNotNone(again2)
            self.assertEqual(again2["lead_id"], l1["id"])

    def test_stale_round_completion_cannot_overwrite_new_round(self) -> None:
        l1 = self._make_lead("旧轮次1", "A")
        l2 = self._make_lead("旧轮次2", "B")
        with db.session() as conn:
            job = create_previewed_batch(conn, {"scope_type": "ids", "ids": [l1["id"], l2["id"]]})
            job_id = int(job["id"])
            step1 = service.claim_next_identity_batch_item(conn, job_id, pid=4001)
            self.assertEqual(step1["lead_id"], l1["id"])
            service.finalize_identity_batch_pause(conn, job_id, reason="user")
            resumed = service.resume_identity_batch_job(conn, job_id)
            self.assertEqual(resumed["status"], "queued")
            step2 = service.claim_next_identity_batch_item(conn, job_id, pid=4002)
            self.assertEqual(step2["lead_id"], l1["id"])
            before_job = service.get_identity_batch_job(conn, job_id)
            before_item = dict(conn.execute("SELECT * FROM identity_batch_items WHERE id = ?", (step2["item_id"],)).fetchone())
            self.assertEqual(before_item["status"], "running")

            stale = service.complete_identity_batch_item(
                conn, job_id, step1["item_id"], step1["lead_id"],
                expected_version=step1["expected_version"],
                run_version=step1.get("run_version"),
                douyin_id="stale_old_round_id",
                douyin_uid=str(l1["douyin_uid"]),
                sec_uid=str(l1["sec_uid"]),
                source="profile_api",
                actual_profile_url=str(l1["profile_url"]),
                result_code="ok",
            )
            self.assertFalse(stale["ok"])
            self.assertTrue(stale.get("stale"))
            # 不带 run_version 的旧调用同样不得覆盖新一轮
            stale2 = service.complete_identity_batch_item(
                conn, job_id, step1["item_id"], step1["lead_id"],
                expected_version=step1["expected_version"],
                douyin_id="stale_old_round_id_2",
                douyin_uid=str(l1["douyin_uid"]),
                sec_uid=str(l1["sec_uid"]),
                source="profile_api",
                actual_profile_url=str(l1["profile_url"]),
                result_code="ok",
            )
            self.assertFalse(stale2["ok"])
            self.assertTrue(stale2.get("stale"))
            after_item = dict(conn.execute("SELECT * FROM identity_batch_items WHERE id = ?", (step2["item_id"],)).fetchone())
            self.assertEqual(after_item["status"], "running")
            self.assertEqual(after_item["douyin_id"], "")
            self.assertEqual(after_item["attempts"], before_item["attempts"])
            after_job = service.get_identity_batch_job(conn, job_id)
            self.assertEqual(after_job["status"], "running")
            self.assertEqual(after_job["current_lead_id"], step2["lead_id"])
            self.assertEqual(after_job["current_nickname"], l1["nickname"])
            self.assertEqual(after_job["message"], before_job["message"])
            self.assertEqual(after_job["summary"]["processed"], before_job["summary"]["processed"])
            self.assertEqual(after_job["summary"]["skipped"], before_job["summary"]["skipped"])
            lead_row = conn.execute("SELECT * FROM leads WHERE id = ?", (l1["id"],)).fetchone()
            self.assertEqual(lead_row["douyin_id"], "")
            self.assertEqual(lead_row["douyin_id_lookup_result"], "pending")
            self.assertEqual(int(lead_row["douyin_id_version"]), int(step2["expected_version"]))


class IdentityBatchReworkApiTests(unittest.TestCase):
    """P1-09B 专项返工回归：预览签名、任务互斥归属、盲标脱敏。"""

    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-rework-api-")
        db.DB_PATH = Path(self._tmpdir.name) / "rework-api.db"
        db.init_db()
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "2027湖南单招怎么报名？", "nickname": "返工接口1",
                 "sec_uid": "MS4wLjABAAAA_rwapi1", "uid": "840000000000001",
                 "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_rwapi1",
                 "author_region": "湖南·长沙", "video_id": "v_rwapi1"},
                {"text": "湖南单招学校推荐", "nickname": "返工接口2",
                 "sec_uid": "MS4wLjABAAAA_rwapi2", "uid": "840000000000002",
                 "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_rwapi2",
                 "author_region": "湖南·株洲", "video_id": "v_rwapi2"},
                {"text": "2027湖南单招咨询", "nickname": "返工接口3",
                 "sec_uid": "MS4wLjABAAAA_rwapi3", "uid": "840000000000003",
                 "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_rwapi3",
                 "author_region": "湖南·长沙", "video_id": "v_rwapi3"},
            ])
            rows = conn.execute("SELECT id, sec_uid FROM leads ORDER BY id").fetchall()
            self.ids = [int(r["id"]) for r in rows]
            conn.execute("UPDATE leads SET grade = 'A' WHERE id = ?", (self.ids[0],))
            conn.execute("UPDATE leads SET grade = 'B' WHERE id = ?", (self.ids[1],))
            conn.execute("UPDATE leads SET grade = 'C' WHERE id = ?", (self.ids[2],))
            conn.execute(
                "UPDATE leads SET douyin_id_status = 'failed', douyin_id_lookup_result = 'not_public', "
                "douyin_id_error = '未公开' WHERE id = ?",
                (self.ids[2],),
            )
        self.server = RadarServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.task_manager.shutdown()
        self.server.shutdown()
        self.server.server_close()
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def request(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=headers)
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_manual_creation_requires_preview_and_forbids_auto(self):
        path = "/api/identity/batch"
        _, preview = self.request("POST", path + "/preview", {"scope_type": "all"})
        sig = preview["preview_signature"]
        with patch.object(self.server.task_manager, "launch_identity_batch", return_value={"ok": True}) as launch:
            for body in ({}, {"scope_type": "all", "preview_signature": "  "},
                         {"scope_type": "auto"}, {"scope_type": "auto", "preview_signature": sig},
                         {"scope_type": "all", "mode": "auto", "preview_signature": sig}):
                with self.subTest(body=body):
                    with db.session() as conn:
                        with self.assertRaises(service.ServiceError):
                            service.create_identity_batch_job(conn, body)
                    self.assertEqual(self.request("POST", path, body)[0], 400)
            launch.assert_not_called()
        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM identity_batch_jobs").fetchone()[0], 0)

    def test_blind_masks_nested_scope_in_history_and_all_actions(self):
        path = "/api/identity/batch"
        with db.session() as conn:
            nested = create_previewed_batch(conn, {
                "scope_type": "filters", "filters": {"grade": "A", "min_score": 0, "sort": "score"},
            })
            direct = create_previewed_batch(conn, {"scope_type": "grade", "grade": "A"})
        def check(data):
            if isinstance(data, list):
                for value in data:
                    check(value)
            elif isinstance(data, dict):
                self.assertFalse(set(data) & {"grade", "lead_grade", "grade_counts", "min_score", "sort", "position"})
                self.assertNotEqual(data.get("scope_type"), "grade")
                for value in data.values():
                    check(value)
        for endpoint in (path + "?blind=1", "/api/identity/progress?blind=1"):
            with self.subTest(endpoint=endpoint):
                status, data = self.request("GET", endpoint)
                self.assertEqual(status, 200)
                check(data)
        for action, method in (("", "create_identity_batch"), ("pause", "pause_identity_batch"),
                               ("stop", "stop_identity_batch"), ("resume", "resume_identity_batch"),
                               ("retry", "retry_failed_identity_batch")):
            endpoint = path + (f"/{direct['id']}/{action}" if action else "")
            for job in (nested, direct):
                with self.subTest(action=action, scope=job["scope_type"]), patch.object(
                        self.server.task_manager, method, return_value={"ok": True, "job": job}):
                    _, preview = self.request("POST", path + "/preview", {"scope_type": "all", "blind": True})
                    status, data = self.request("POST", endpoint, {
                        "blind": True, "scope_type": "all", "preview_signature": preview["preview_signature"],
                    })
                    self.assertIn(status, (200, 202))
                    check(data)
        self.assertEqual(self.request("GET", path + "?job_id=" + str(nested["id"]))[1]["job"]["scope"]["filters"]["grade"], "A")

    def test_preview_signature_prevents_scope_race(self) -> None:
        st, pv = self.request("POST", "/api/identity/batch/preview", {
            "scope_type": "ids", "ids": [self.ids[0]],
        })
        self.assertEqual(st, 200)
        sig = pv.get("preview_signature")
        self.assertTrue(sig, "预览接口必须返回范围签名用于执行前一致性校验")
        # 预览 1 条，却提交全部筛选范围：必须拒绝
        st_bad, err = self.request("POST", "/api/identity/batch", {
            "scope_type": "filters", "filters": {}, "preview_signature": sig,
        })
        self.assertEqual(st_bad, 400)
        self.assertIn("预览", err.get("error", ""))
        # 范围类型相同但勾选集合已变：同样拒绝
        st_bad2, err2 = self.request("POST", "/api/identity/batch", {
            "scope_type": "ids", "ids": [self.ids[0], self.ids[1]], "preview_signature": sig,
        })
        self.assertEqual(st_bad2, 400)
        self.assertIn("预览", err2.get("error", ""))
        with db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS c FROM identity_batch_jobs").fetchone()["c"], 0)
        # 使用相同范围与签名则允许创建（mock 启动，不访问真实网络）
        with patch("importlib.util.find_spec", return_value=object()), \
             patch.object(self.server.task_manager, "launch_identity_batch",
                          return_value={"ok": True, "job": {"id": 1, "status": "running"}}):
            st_ok, created = self.request("POST", "/api/identity/batch", {
                "scope_type": "ids", "ids": [self.ids[0]], "preview_signature": sig,
            })
        self.assertEqual(st_ok, 202)
        self.assertTrue(created["ok"])

    def test_old_process_watcher_cannot_pause_resumed_job_or_remove_control(self):
        manager = self.server.task_manager
        with db.session() as conn:
            job_id = create_previewed_batch(conn, {"scope_type": "ids", "ids": self.ids})["id"]
            service.claim_next_identity_batch_item(conn, job_id, pid=111)
            service.finalize_identity_batch_pause(conn, job_id)
            service.resume_identity_batch_job(conn, job_id)
            service.claim_next_identity_batch_item(conn, job_id, pid=222)
            before = service.get_identity_batch_job(conn, job_id)
        old = Mock(pid=111)
        old.wait.return_value = 0
        manager._batch_process = Mock(pid=222)
        try:
            with patch.object(manager, "_clear_batch_control") as clear:
                manager._watch_batch(old, Mock(), job_id, "test")
                clear.assert_not_called()
            with db.session() as conn:
                self.assertEqual(service.get_identity_batch_job(conn, job_id), before)
        finally:
            manager._batch_process = None

    def test_pause_and_stop_reject_foreign_job_id(self) -> None:
        with db.session() as conn:
            job1 = create_previewed_batch(conn, {"scope_type": "ids", "ids": [self.ids[0]]})
            job2 = create_previewed_batch(conn, {"scope_type": "ids", "ids": [self.ids[1]]})
        manager = self.server.task_manager
        fake_proc = Mock()
        fake_proc.pid = 55555
        fake_proc.poll.return_value = None
        manager._batch_process = fake_proc
        manager._batch_info = {"job_id": int(job1["id"]), "pid": 55555, "started_at": db.now_iso()}
        st_p, err_p = self.request("POST", f"/api/identity/batch/{job2['id']}/pause", {})
        self.assertEqual(st_p, 400)
        self.assertIn("任务", err_p.get("error", ""))
        st_s, err_s = self.request("POST", f"/api/identity/batch/{job2['id']}/stop", {})
        self.assertEqual(st_s, 400)
        self.assertIn("任务", err_s.get("error", ""))
        with db.session() as conn:
            row1 = conn.execute("SELECT status FROM identity_batch_jobs WHERE id = ?", (int(job1["id"]),)).fetchone()
            row2 = conn.execute("SELECT status FROM identity_batch_jobs WHERE id = ?", (int(job2["id"]),)).fetchone()
        self.assertEqual(row1["status"], "queued")
        self.assertEqual(row2["status"], "queued")
        control_dir = Path("logs")
        self.assertFalse((control_dir / f"identity-batch-{int(job2['id'])}.control").exists())
        self.assertFalse((control_dir / f"identity-batch-{int(job1['id'])}.control").exists())
        manager._batch_process = None
        manager._batch_info = None

    def test_blind_mode_hides_grades_in_preview_batch_detail_and_progress(self) -> None:
        st, pv_blind = self.request("POST", "/api/identity/batch/preview?blind=1", {
            "scope_type": "filters", "filters": {},
        })
        self.assertEqual(st, 200)
        self.assertTrue(pv_blind.get("blind"))
        self.assertNotIn("grade_counts", pv_blind)
        self.assertNotIn("priority", pv_blind)
        # 非盲标保留等级分布，确保原功能不变
        st_n, pv_norm = self.request("POST", "/api/identity/batch/preview", {
            "scope_type": "filters", "filters": {},
        })
        self.assertEqual(st_n, 200)
        self.assertIn("grade_counts", pv_norm)

        with db.session() as conn:
            job = create_previewed_batch(conn, {
                "scope_type": "ids", "ids": [self.ids[0], self.ids[1], self.ids[2]],
            })
            job_id = int(job["id"])
        st_j, data_blind = self.request("GET", f"/api/identity/batch?blind=1&job_id={job_id}")
        self.assertEqual(st_j, 200)
        job_blind = data_blind["job"]
        self.assertTrue(job_blind.get("blind"))
        self.assertNotIn("grade_counts", job_blind["summary"])
        self.assertTrue(job_blind.get("items"))
        for item in job_blind["items"]:
            self.assertNotIn("grade", item)
            self.assertNotIn("lead_grade", item)
        for job_key in ("jobs", "latest_job"):
            value = data_blind.get(job_key)
            entries = value if isinstance(value, list) else ([value] if value else [])
            for entry in entries:
                self.assertNotIn("grade_counts", entry["summary"])
        # 身份进度接口内嵌批量任务与失败记录同样不能泄露自动等级
        st_pg, prog = self.request("GET", "/api/identity/progress?blind=1")
        self.assertEqual(st_pg, 200)
        for item in prog.get("failed_items", []):
            self.assertNotIn("grade", item)
        for item in prog.get("pending_items", []):
            self.assertNotIn("grade", item)
        if prog.get("batch"):
            self.assertNotIn("grade_counts", prog["batch"]["summary"])


if __name__ == "__main__":
    unittest.main()
