from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

if "RADAR_DB_PATH" not in os.environ:
    _TMP_DIR = tempfile.mkdtemp(prefix="radar-browser-tests-")
    os.environ["RADAR_DATA_DIR"] = _TMP_DIR
    os.environ["RADAR_DB_PATH"] = str(Path(_TMP_DIR) / "radar-browser-test.db")

from tests.batch_helpers import create_previewed_batch
from app import db, service  # noqa: E402
from app.server import RadarServer  # noqa: E402
from collector.douyin_collector import (  # noqa: E402
    evaluate_profile_lookup_state,
    extract_profile_identity_from_payload,
    merge_profile_response_state,
    run_identity_batch,
)

try:
    from playwright.sync_api import sync_playwright  # type: ignore
    HAS_PLAYWRIGHT = True
except Exception:
    HAS_PLAYWRIGHT = False


@unittest.skipUnless(HAS_PLAYWRIGHT, "Playwright not installed")
class IdentityBrowserE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_db = db.DB_PATH
        self._tmpdir = tempfile.TemporaryDirectory(prefix="radar-id-e2e-")
        db.DB_PATH = Path(self._tmpdir.name) / "e2e.db"
        db.init_db()
        with db.session() as conn:
            service.ingest_records(conn, [
                {
                    "text": "2027湖南单招怎么报名？",
                    "nickname": "下划线同学",
                    "sec_uid": "MS4wLjABAAAA_ui1",
                    "uid": "1001001001",
                    "douyin_id": "hn_01",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_ui1",
                    "author_region": "湖南·长沙",
                    "video_id": "v_ui1",
                    "source": "douyin_collector",
                },
                {
                    "text": "2027湖南单招学校推荐",
                    "nickname": "干扰项同学",
                    "sec_uid": "MS4wLjABAAAA_ui2",
                    "uid": "1001001002",
                    "douyin_id": "hnX01",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_ui2",
                    "author_region": "湖南·株洲",
                    "video_id": "v_ui2",
                    "source": "douyin_collector",
                },
                {
                    "text": "想问单招学费",
                    "nickname": "缺失号同学",
                    "sec_uid": "MS4wLjABAAAA_ui3",
                    "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_ui3",
                    "author_region": "湖南·衡阳",
                    "video_id": "v_ui3",
                },
            ])
        self.server = RadarServer(("127.0.0.1", 0))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self._pw = sync_playwright().start()
        try:
            self.browser = self._pw.chromium.launch(headless=True)
        except Exception:
            self.browser = self._pw.chromium.launch(headless=True, channel="chrome")

    def tearDown(self) -> None:
        try:
            self.browser.close()
        except Exception:
            pass
        try:
            self._pw.stop()
        except Exception:
            pass
        self.server.task_manager.shutdown()
        self.server.shutdown()
        self.server.server_close()
        db.DB_PATH = self._orig_db
        self._tmpdir.cleanup()

    def test_frontend_identity_search_manual_lock_recover_and_failed_recheck_toast(self) -> None:
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        page_errors = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(f"http://127.0.0.1:{self.port}/", wait_until="networkidle")
            page.wait_for_selector("tbody tr.ant-table-row")

            # 1) 列表展示抖音号与“未获取”
            body_text = page.locator("tbody").inner_text()
            self.assertIn("hn_01", body_text)
            self.assertIn("未获取", body_text)

            # 2) 转义 LIKE 搜索：搜 hn_01 只命中“下划线同学”，不含“干扰项同学”(hnX01)
            search_input = page.locator("input[placeholder*='搜索昵称']")
            search_input.fill("hn_01")
            page.wait_for_timeout(500)
            rows_text = page.locator("tbody").inner_text()
            self.assertIn("下划线同学", rows_text)
            self.assertNotIn("干扰项同学", rows_text)

            # 3) 展开高级筛选并启用精确抖音号模式：搜 hn_0 返回空，搜 hn_01 命中 1 条
            page.locator("button", has_text=re.compile(r"高\s*级")).click()
            page.wait_for_timeout(200)
            page.get_by_label("精确抖音号").check()
            search_input.fill("hn_0")
            page.wait_for_timeout(500)
            self.assertIn("还没有符合条件的线索", page.locator("body").inner_text())
            search_input.fill("hn_01")
            page.wait_for_timeout(500)
            self.assertIn("下划线同学", page.locator("tbody").inner_text())
            page.locator("button", has_text=re.compile(r"重\s*置")).click()
            page.wait_for_timeout(450)

            # 4) 抽屉人工录入公开抖音号
            page.locator("tbody tr.ant-table-row", has_text="缺失号同学").locator("button", has_text="缺失号同学").click()
            page.wait_for_selector(".ant-drawer-content")
            page.locator(".ant-drawer-content button", has_text="人工录入").click()
            page.locator("input[placeholder*='输入公开抖音号']").fill("manual_ui_03")
            page.locator(".ant-drawer-content button", has_text=re.compile(r"^保\s*存$")).click()
            page.wait_for_timeout(500)
            self.assertIn("manual_ui_03", page.locator(".ant-drawer-content").inner_text())
            page.locator("button[aria-label='关闭抽屉']").click()
            page.wait_for_timeout(300)

            # 5) 进度弹窗恢复失效 pending（高级筛选面板已展开）
            with db.session() as conn:
                ui2_id = conn.execute("SELECT id FROM leads WHERE douyin_id = 'hnX01'").fetchone()["id"]
                service.mark_identity_lookup_pending(conn, ui2_id)
            page.locator("button", has_text="抖音号进度").click()
            page.wait_for_selector(".ant-modal-content")
            recover_btn = page.locator(".ant-modal-content button", has_text="恢复")
            self.assertGreaterEqual(recover_btn.count(), 1)
            recover_btn.first.click()
            page.wait_for_timeout(500)
            self.assertEqual(page.locator(".ant-modal-content button", has_text="卡住的补全记录").count(), 0)
            self.assertEqual(page_errors, [])
        finally:
            page.close()

    def test_mock_profile_html_blocks_private_recommendations_and_body_fallback(self) -> None:
        sec = "MS4wLjABAAAA_mock_u1"
        target_url = f"https://www.douyin.com/user/{sec}"
        cases = [
            # P1-09B：全页出现“私密账号”不能直接判私密；无目标区域、无接口确认 -> 解析失败（不再误判为私密）
            (
                "<html><body><div>该用户为私密账号</div><aside>推荐关注 抖音号：rec_999</aside></body></html>",
                "fail",
                "未唯一定位",
            ),
            # 目标用户区域唯一且明确标注私密 -> 才判定为私密账号
            (
                "<html><body><header data-e2e='user-info'><h1>小张</h1><span>该用户为私密账号</span></header><aside>推荐关注</aside></body></html>",
                "fail",
                "私密",
            ),
            # 缺少 [data-e2e="user-info"]，仅 main 内有抖音号 -> 必须失败，禁止全页兜底
            (
                "<html><body><main><div>抖音号：body_leak_888</div></main></body></html>",
                "fail",
                "未唯一定位",
            ),
            # 合法唯一 [data-e2e="user-info"] + 侧栏干扰推荐/页面其他位置含“私密账号”噪声 -> 只提取真实 header_ok_01
            (
                "<html><body><div class='rec'>推荐关注 某用户 私密账号</div><header data-e2e='user-info'><h1>小张</h1><span>抖音号：header_ok_01</span></header><aside>推荐关注 抖音号：rec_999</aside></body></html>",
                "resolved",
                "header_ok_01",
            ),
        ]
        page = self.browser.new_page()
        try:
            for html, expect_action, expect_substr in cases:
                page.set_content(html)
                loc = page.locator('[data-e2e="user-info"]')
                cnt = loc.count()
                info_text = loc.first.inner_text() if cnt == 1 else ""
                body_text = page.locator("body").inner_text()
                decision = evaluate_profile_lookup_state(
                    actual_url=target_url,
                    expected_sec_uid=sec,
                    expected_uid="",
                    expected_profile_url=target_url,
                    login_expired=False,
                    has_captcha=False,
                    captured={},
                    unavailable_text=body_text,
                    user_info_text=info_text,
                    user_info_count=cnt,
                )
                self.assertEqual(decision["action"], expect_action)
                if expect_action == "resolved":
                    self.assertEqual(decision["douyin_id"], expect_substr)
                else:
                    self.assertIn(expect_substr, decision["error"])
        finally:
            page.close()

    def test_mock_multi_response_sticky_anomaly_in_browser(self) -> None:
        sec = "MS4wLjABAAAA_mr_browser"
        uid = "900900900"
        target_url = f"https://www.douyin.com/user/{sec}"
        ok_body = {"status_code": 0, "user": {"sec_uid": sec, "uid": uid, "unique_id": "wrong_win_01"}}
        priv_body = {"status_code": 0, "user": {"sec_uid": sec, "uid": uid, "secret": 1, "unique_id": "priv_id"}}
        mismatch_body = {"status_code": 0, "user": {"sec_uid": "MS4wLjABAAAA_OTHER", "uid": "111", "unique_id": "other_id"}}
        login_body = {"status_code": 8, "status_msg": "请先登录"}
        captcha_body = {"status_code": 10000, "status_msg": "请完成安全验证"}

        scenarios = [
            ("priv_then_ok", [priv_body, ok_body], "私密"),
            ("ok_then_priv", [ok_body, priv_body], "私密"),
            ("mismatch_then_ok", [mismatch_body, ok_body], "不一致"),
            ("ok_then_login", [ok_body, login_body], "登录"),
            ("combo_captcha_beats_ok", [ok_body, mismatch_body, ok_body, captcha_body, ok_body], "验证"),
        ]
        import json as _json
        page = self.browser.new_page()
        try:
            active_map: dict[str, dict] = {}
            captured: dict = {}

            def handle_route(route) -> None:
                rurl = route.request.url
                if "/aweme/v1/web/user/profile/other/" in rurl:
                    for key, body in active_map.items():
                        if key in rurl:
                            route.fulfill(
                                status=200,
                                content_type="application/json; charset=utf-8",
                                body=_json.dumps(body, ensure_ascii=False),
                            )
                            return
                if "/user/" in rurl:
                    route.fulfill(
                        status=200,
                        content_type="text/html; charset=utf-8",
                        body="<html><body><div data-e2e='user-info'>未公开</div></body></html>",
                    )
                    return
                route.abort()

            def on_response(response) -> None:
                nonlocal captured
                rurl = str(response.url or "")
                if "/aweme/v1/web/user/profile/other/" not in rurl:
                    return
                parsed = extract_profile_identity_from_payload(
                    response.json(), expected_sec_uid=sec, expected_uid=uid,
                    expected_profile_url=target_url, request_url=rurl,
                )
                captured = merge_profile_response_state(captured, parsed)

            page.route("**/*", handle_route)
            page.on("response", on_response)
            page.goto(target_url, wait_until="domcontentloaded")
            for name, payloads, expect_word in scenarios:
                with self.subTest(scenario=name):
                    captured = {}
                    active_map.clear()
                    urls = []
                    for idx, pl in enumerate(payloads):
                        tag = f"case={name}&seq={idx}"
                        active_map[tag] = pl
                        urls.append(f"https://www.douyin.com/aweme/v1/web/user/profile/other/?sec_user_id={sec}&{tag}")
                    page.evaluate(
                        """async (uList) => {
                            for (const u of uList) { await fetch(u).then(r => r.text()); }
                        }""",
                        urls,
                    )
                    page.wait_for_timeout(120)
                    decision = evaluate_profile_lookup_state(
                        actual_url=page.url, expected_sec_uid=sec, expected_uid=uid,
                        expected_profile_url=target_url, login_expired=False, has_captcha=False,
                        captured=captured, unavailable_text="", user_info_text="未公开", user_info_count=1,
                    )
                    self.assertEqual(decision["action"], "fail")
                    self.assertIn(expect_word, decision["error"])
        finally:
            page.close()


    def test_batch_collector_private_fix_single_session_skip_and_captcha_pause(self) -> None:
        now = db.now_iso()
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "2027湖南单招怎么报名？", "nickname": "接口正常同学", "sec_uid": "MS4wLjABAAAA_ok1",
                 "uid": "910000000000001", "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_ok1",
                 "author_region": "湖南·长沙", "video_id": "v_b_ok1"},
                {"text": "湖南单招学校推荐", "nickname": "主页私密同学", "sec_uid": "MS4wLjABAAAA_priv2",
                 "uid": "910000000000002", "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_priv2",
                 "author_region": "湖南·株洲", "video_id": "v_b_priv2"},
                {"text": "2027湖南单招咨询", "nickname": "已获取同学", "sec_uid": "MS4wLjABAAAA_got3",
                 "uid": "910000000000003", "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_got3",
                 "author_region": "湖南·长沙", "video_id": "v_b_got3"},
                {"text": "湖南单招学费", "nickname": "人工同学", "sec_uid": "MS4wLjABAAAA_man4",
                 "uid": "910000000000004", "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_man4",
                 "author_region": "湖南·衡阳", "video_id": "v_b_man4"},
                {"text": "单招面试难吗", "nickname": "验证码同学", "sec_uid": "MS4wLjABAAAA_cap5",
                 "uid": "910000000000005", "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_cap5",
                 "author_region": "湖南·长沙", "video_id": "v_b_cap5"},
            ])
            wanted = {"接口正常同学", "主页私密同学", "已获取同学", "人工同学", "验证码同学"}
            rows = {r["nickname"]: int(r["id"]) for r in conn.execute("SELECT id, nickname FROM leads").fetchall() if r["nickname"] in wanted}
            conn.execute("UPDATE leads SET douyin_id = 'got_dy_03', douyin_id_status = 'resolved', douyin_id_source = 'profile_api', douyin_id_lookup_result = 'ok' WHERE id = ?", (rows["已获取同学"],))
            conn.execute("UPDATE leads SET douyin_id = 'manual_dy_04', douyin_id_status = 'manual', douyin_id_source = 'manual' WHERE id = ?", (rows["人工同学"],))
            job = create_previewed_batch(conn, {"scope_type": "ids", "ids": list(rows.values())})
            job_id = job["id"]
            self.assertEqual(job["summary"]["skipped"], 2)
            self.assertEqual(job["summary"]["eligible"], 3)
            got_before = dict(conn.execute("SELECT douyin_id, douyin_id_source, douyin_id_version, updated_at FROM leads WHERE id = ?", (rows["已获取同学"],)).fetchone())
            man_before = dict(conn.execute("SELECT douyin_id, douyin_id_source, douyin_id_version FROM leads WHERE id = ?", (rows["人工同学"],)).fetchone())

        visited: list[str] = []
        factory_calls: list[int] = []

        def make_context(mode: str):
            context = self.browser.new_context()

            def handle(route) -> None:
                url = route.request.url
                visited.append(url)
                if "/aweme/v1/web/user/profile/other/" in url:
                    body = None
                    if "MS4wLjABAAAA_ok1" in url and mode in ("ok", "retry"):
                        body = {"status_code": 0, "user": {"sec_uid": "MS4wLjABAAAA_ok1", "uid": "910000000000001", "unique_id": "api_ok_01"}}
                    elif "MS4wLjABAAAA_cap5" in url and mode == "retry":
                        body = {"status_code": 0, "user": {"sec_uid": "MS4wLjABAAAA_cap5", "uid": "910000000000005", "unique_id": "cap_ok_05"}}
                    if body is None:
                        route.abort()
                        return
                    route.fulfill(status=200, content_type="application/json; charset=utf-8", body=json.dumps(body, ensure_ascii=False))
                    return
                if "/user/MS4wLjABAAAA_ok1" in url:
                    html = (
                        "<html><body><div>推荐关注 某用户 私密账号</div>"
                        "<header data-e2e='user-info'><h1>接口正常同学</h1><span>抖音号：dom_wrong_99</span></header>"
                        "<script>fetch('/aweme/v1/web/user/profile/other/?sec_user_id=MS4wLjABAAAA_ok1&uid=910000000000001&a_bogus=x').then(r=>r.text());</script>"
                        "</body></html>"
                    )
                    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                    return
                if "/user/MS4wLjABAAAA_priv2" in url:
                    html = (
                        "<html><body><div>推荐关注 抖音号：rec_999</div>"
                        "<header data-e2e='user-info'>该用户为私密账号</header></body></html>"
                    )
                    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                    return
                if "/user/MS4wLjABAAAA_cap5" in url:
                    if mode == "retry":
                        html = (
                            "<html><body><header data-e2e='user-info'>已恢复正常主页</header>"
                            "<script>fetch('/aweme/v1/web/user/profile/other/?sec_user_id=MS4wLjABAAAA_cap5&uid=910000000000005&a_bogus=x').then(r=>r.text());</script>"
                            "</body></html>"
                        )
                        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                    else:
                        route.fulfill(status=200, content_type="text/html; charset=utf-8",
                                      body="<html><head><title>验证码</title></head><body>请完成安全验证</body></html>")
                    return
                route.abort()

            context.route("**/*", handle)
            return context

        def factory():
            factory_calls.append(1)
            return make_context("ok")

        rc = run_identity_batch(job_id, context_factory=factory, lead_delay=0)
        self.assertEqual(rc, 0)
        # 3 条可补全线索复用同一个浏览器会话，不为每条线索重复启动
        self.assertEqual(len(factory_calls), 1)
        self.assertFalse(any("MS4wLjABAAAA_got3" in u for u in visited))
        self.assertFalse(any("MS4wLjABAAAA_man4" in u for u in visited))

        with db.session() as conn:
            after = service.get_identity_batch_job(conn, job_id)
            self.assertEqual(after["status"], "paused")
            self.assertEqual(after["pause_reason"], "captcha")
            self.assertIn("验证", after["message"])
            s = after["summary"]
            self.assertEqual(s["succeeded"], 1)
            self.assertEqual(s["private"], 1)
            self.assertEqual(s["captcha"], 1)
            self.assertEqual(s["skipped"], 2)
            self.assertEqual(s["pending"], 0)
            self.assertTrue(after["can_retry"])
            # 接口确认的公开抖音号成功写入，全页“私密账号”推荐噪声不再误判
            ok_row = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["接口正常同学"],)).fetchone()
            self.assertEqual(ok_row["douyin_id"], "api_ok_01")
            self.assertEqual(ok_row["douyin_id_status"], "resolved")
            self.assertEqual(ok_row["douyin_id_lookup_result"], "ok")
            # 仅目标主页区域明确私密才判私密，且绝不写入身份字段
            priv_row = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["主页私密同学"],)).fetchone()
            self.assertEqual(priv_row["douyin_id"], "")
            self.assertEqual(priv_row["douyin_id_status"], "failed")
            self.assertEqual(priv_row["douyin_id_lookup_result"], "private")
            self.assertIn("私密", priv_row["douyin_id_error"])
            # 已获取、人工录入自动跳过且原值完全不变
            got_after = dict(conn.execute("SELECT douyin_id, douyin_id_source, douyin_id_version, updated_at FROM leads WHERE id = ?", (rows["已获取同学"],)).fetchone())
            self.assertEqual(got_after, got_before)
            man_after = dict(conn.execute("SELECT douyin_id, douyin_id_source, douyin_id_version FROM leads WHERE id = ?", (rows["人工同学"],)).fetchone())
            self.assertEqual(man_after, man_before)
            # 验证码线索记录结果后立即暂停，不继续访问后续线索
            cap_row = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["验证码同学"],)).fetchone()
            self.assertEqual(cap_row["douyin_id"], "")
            self.assertEqual(cap_row["douyin_id_lookup_result"], "captcha")
            # 重试失败项后继续（验证码项重新进入队列），处理后任务完成
            retried = service.retry_failed_identity_batch_job(conn, job_id)
            self.assertEqual(retried["status"], "queued")
            self.assertEqual(retried["summary"]["pending"], 1)

        calls2: list[int] = []

        def factory2():
            calls2.append(1)
            return make_context("retry")

        rc2 = run_identity_batch(job_id, context_factory=factory2, lead_delay=0)
        self.assertEqual(rc2, 0)
        self.assertEqual(len(calls2), 1)
        with db.session() as conn:
            done = service.get_identity_batch_job(conn, job_id)
            self.assertEqual(done["status"], "completed")
            self.assertEqual(done["summary"]["succeeded"], 2)
            self.assertEqual(done["summary"]["retryable"], 0)
            cap_done = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["验证码同学"],)).fetchone()
            self.assertEqual(cap_done["douyin_id"], "cap_ok_05")
            self.assertEqual(cap_done["douyin_id_status"], "resolved")
            # 重试阶段仅访问验证码那一条，不会重查已成功或已跳过的线索
            self.assertTrue(any("MS4wLjABAAAA_cap5" in u for u in visited))
            self.assertEqual(sum(1 for u in visited if "/user/MS4wLjABAAAA_ok1" in u), 1)

    def test_batch_ui_preview_confirm_controls_settings_and_mobile(self) -> None:
        from urllib.parse import urlparse

        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        state: dict = {"job": None, "action": None}

        def fake_job(status: str, **extra) -> dict:
            labels = {"queued": "排队中", "running": "补全中", "paused": "已暂停", "stopped": "已停止"}
            summary = {
                "total": 3, "done": 1, "eligible": 3, "processed": 1, "pending": 2,
                "running": 0, "skipped": 0, "succeeded": 1, "failed": 2 if extra.get("retryable") else 0,
            }
            return {
                "id": 7, "mode": "manual", "status": status, "status_label": labels.get(status, status),
                "message": extra.get("message", "批量补全进行中"), "summary": summary,
            }

        def handle_batch(route) -> None:
            req = route.request
            path = urlparse(req.url).path
            if path == "/api/identity/batch/preview":
                route.continue_()
                return
            if req.method == "POST" and path == "/api/identity/batch":
                state["job"] = fake_job("running")
                route.fulfill(status=202, content_type="application/json", body=json.dumps({"ok": True, "job": state["job"]}, ensure_ascii=False))
                return
            m = re.fullmatch(r"/api/identity/batch/(\d+)/(pause|resume|stop|retry)", path)
            if req.method == "POST" and m:
                action = m.group(2)
                state["action"] = action
                if action == "pause":
                    state["job"] = fake_job("paused", message="已暂停")
                elif action == "resume":
                    state["job"] = fake_job("running", message="已恢复")
                elif action == "stop":
                    state["job"] = fake_job("stopped", message="已停止", retryable=True)
                elif action == "retry":
                    state["job"] = fake_job("running", message="重试中")
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "job": state["job"]}, ensure_ascii=False))
                return
            if req.method == "GET" and path == "/api/identity/batch":
                job = state["job"]
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "jobs": [job] if job else [], "job": job,
                    "active_job": job if job and job["status"] in ("queued", "running") else None,
                    "latest_job": job, "resumable_job": None,
                    "process_active": bool(job and job["status"] in ("queued", "running")),
                }, ensure_ascii=False))
                return
            route.continue_()

        try:
            page.route(re.compile(r"/api/identity/batch"), handle_batch)
            page.goto(f"http://127.0.0.1:{self.port}/", wait_until="networkidle")
            page.wait_for_selector("tbody tr.ant-table-row")

            # 1) 打开批量补全弹窗：预览并启动 -> 暂停 -> 继续 -> 停止 -> 重试
            page.locator("button", has_text=re.compile(r"高\s*级")).click()
            page.wait_for_timeout(200)
            page.locator("button", has_text="批量补全抖音号").click()
            page.wait_for_selector(".ant-modal-content")
            page.locator(".ant-modal-content button", has_text="预览待补全数量").click()
            page.wait_for_timeout(500)
            modal_text = page.locator(".ant-modal-content").inner_text()
            self.assertIn("候选共 3 条", modal_text)
            self.assertIn("可补全 1 条", modal_text)
            self.assertIn("自动跳过 2 条", modal_text)

            page.locator(".ant-modal-content button", has_text="开始批量补全").click()
            page.wait_for_timeout(500)
            self.assertIn("当前批次 #7", page.locator(".ant-modal-content").inner_text())

            page.locator(".ant-modal-content button", has_text=re.compile(r"暂\s*停")).click()
            page.wait_for_timeout(400)
            self.assertEqual(state["action"], "pause")

            page.locator(".ant-modal-content button", has_text="继续断点").click()
            page.wait_for_timeout(400)
            self.assertEqual(state["action"], "resume")

            page.locator(".ant-modal-content button", has_text=re.compile(r"停\s*止")).click()
            page.wait_for_timeout(400)
            self.assertEqual(state["action"], "stop")

            page.locator(".ant-modal-content button", has_text="重试失败").click()
            page.wait_for_timeout(400)
            self.assertEqual(state["action"], "retry")

            # 2) 移动端 390px 弹窗不超出视口且零报错
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            box = page.locator(".ant-modal-content").bounding_box()
            self.assertIsNotNone(box)
            self.assertLessEqual(box["width"], 390)
            self.assertEqual(page_errors, [])
        finally:
            page.close()




    def test_batch_fallback_region_status_only_and_identity_confirmation(self) -> None:
        with db.session() as conn:
            service.ingest_records(conn, [
                {"text": "2027湖南单招怎么报名？备用区域", "nickname": "备用区抖音号",
                 "sec_uid": "MS4wLjABAAAA_fb_id",
                 "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_fb_id",
                 "author_region": "湖南·长沙", "video_id": "v_fb1"},
                {"text": "湖南单招学校推荐备用区域", "nickname": "备用区未确认私密",
                 "sec_uid": "MS4wLjABAAAA_fb_priv", "uid": "920000000000002",
                 "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_fb_priv",
                 "author_region": "湖南·株洲", "video_id": "v_fb2"},
                {"text": "2027湖南单招咨询备用区域", "nickname": "备用区已确认私密",
                 "sec_uid": "MS4wLjABAAAA_fb_priv_ok", "uid": "920000000000003",
                 "profile_url": "https://www.douyin.com/user/MS4wLjABAAAA_fb_priv_ok",
                 "author_region": "湖南·长沙", "video_id": "v_fb3"},
            ])
            rows = {r["nickname"]: int(r["id"]) for r in conn.execute("SELECT id, nickname FROM leads").fetchall()}
            job = create_previewed_batch(conn, {
                "scope_type": "ids",
                "ids": [rows["备用区抖音号"], rows["备用区未确认私密"], rows["备用区已确认私密"]],
            })
            job_id = int(job["id"])

        def make_context():
            context = self.browser.new_context()

            def handle(route) -> None:
                url = route.request.url
                if "/aweme/v1/web/user/profile/other/" in url:
                    if "MS4wLjABAAAA_fb_priv_ok" in url:
                        body = {"status_code": 0, "user": {
                            "sec_uid": "MS4wLjABAAAA_fb_priv_ok", "uid": "920000000000003",
                        }}
                        route.fulfill(status=200, content_type="application/json; charset=utf-8",
                                      body=json.dumps(body, ensure_ascii=False))
                    else:
                        route.abort()
                    return
                if "/user/MS4wLjABAAAA_fb_id" in url:
                    html = "<html><body><div data-e2e='profile-empty'>抖音号：wrong_fallback_88</div></body></html>"
                elif "/user/MS4wLjABAAAA_fb_priv_ok" in url:
                    html = (
                        "<html><body><div data-e2e='profile-empty'>该用户为私密账号</div>"
                        "<script>fetch('/aweme/v1/web/user/profile/other/?sec_user_id=MS4wLjABAAAA_fb_priv_ok&uid=920000000000003').then(r=>r.text());</script>"
                        "</body></html>"
                    )
                elif "/user/MS4wLjABAAAA_fb_priv" in url:
                    html = "<html><body><div data-e2e='profile-empty'>该用户为私密账号</div></body></html>"
                else:
                    route.abort()
                    return
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

            context.route("**/*", handle)
            return context

        rc = run_identity_batch(job_id, context_factory=make_context, lead_delay=0)
        self.assertEqual(rc, 0)
        with db.session() as conn:
            job_after = service.get_identity_batch_job(conn, job_id)
            items = {int(it["lead_id"]): it for it in job_after["items"]}
            id_row = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["备用区抖音号"],)).fetchone()
            self.assertEqual(id_row["douyin_id"], "")
            self.assertNotEqual(items[rows["备用区抖音号"]]["status"], "ok")
            self.assertNotEqual(id_row["douyin_id_lookup_result"], "ok")

            priv_row = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["备用区未确认私密"],)).fetchone()
            self.assertEqual(priv_row["douyin_id"], "")
            self.assertNotEqual(items[rows["备用区未确认私密"]]["status"], "private")
            self.assertNotEqual(priv_row["douyin_id_lookup_result"], "private")

            confirmed_item = items[rows["备用区已确认私密"]]
            self.assertEqual(confirmed_item["status"], "private")
            conf_row = conn.execute("SELECT * FROM leads WHERE id = ?", (rows["备用区已确认私密"],)).fetchone()
            self.assertEqual(conf_row["douyin_id"], "")
            self.assertEqual(conf_row["douyin_id_lookup_result"], "private")

    def test_batch_ui_preview_race_ignores_late_response_and_snapshot(self) -> None:
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        req_count = {"n": 0}
        delayed_route: list = []

        def handle_preview(route) -> None:
            if route.request.method != "POST":
                route.continue_()
                return
            req_count["n"] += 1
            if req_count["n"] == 1:
                # 第 1 次预览故意滞留，模拟慢响应乱序晚到
                delayed_route.append(route)
                return
            route.fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps({
                    "ok": True,
                    "scope_type": "all",
                    "total_candidates": 3,
                    "eligible": 1,
                    "skipped": 2,
                    "skip_reasons": {"已获取抖音号": 2},
                    "preview_signature": "sig_new_fast",
                }, ensure_ascii=False),
            )

        try:
            page.route("**/api/identity/batch/preview", handle_preview)
            page.goto(f"http://127.0.0.1:{self.port}/", wait_until="networkidle")
            page.wait_for_selector("tbody tr.ant-table-row")
            page.locator("tbody tr.ant-table-row .ant-checkbox-input").first.check()
            page.wait_for_timeout(200)
            page.get_by_role("button", name="补全所选抖音号").click()
            page.wait_for_selector(".ant-modal-content")
            self.assertIn("当前已勾选的线索（1 条）", page.locator(".ant-modal-content").inner_text())

            # 1) 发起第 1 次预览（被挂起模拟网络慢响应）
            page.get_by_role("button", name="预览待补全数量").click()
            page.wait_for_timeout(250)
            self.assertEqual(len(delayed_route), 1)

            # 2) 在慢响应到达前切换范围，应清空旧预览并发起第 2 次快预览
            page.locator(".ant-modal-content .ant-select-selector").click()
            page.locator(".ant-select-item-option", has_text="全部未获取的本省真实抖音线索").click()
            page.wait_for_timeout(200)
            page.get_by_role("button", name="预览待补全数量").click()
            page.wait_for_timeout(300)
            modal_text = page.locator(".ant-modal-content").inner_text()
            self.assertIn("候选共 3 条", modal_text)
            self.assertIn("可补全 1 条", modal_text)

            # 3) 此时第 1 次过期慢响应（故意返回 99 条）姗姗来迟，必须被前端忽略
            delayed_route.pop(0).fulfill(
                status=200,
                content_type="application/json; charset=utf-8",
                body=json.dumps({
                    "ok": True,
                    "scope_type": "ids",
                    "total_candidates": 99,
                    "eligible": 99,
                    "skipped": 0,
                    "skip_reasons": {},
                    "preview_signature": "sig_stale_slow",
                }, ensure_ascii=False),
            )
            page.wait_for_timeout(350)
            modal_after = page.locator(".ant-modal-content").inner_text()
            self.assertIn("候选共 3 条", modal_after)
            self.assertIn("可补全 1 条", modal_after)
            self.assertNotIn("99", modal_after)
            self.assertEqual(page_errors, [])
        finally:
            while delayed_route:
                try:
                    delayed_route.pop(0).abort()
                except Exception:
                    pass
            page.close()

    def test_batch_ui_blind_mode_hides_grade_controls_and_details(self) -> None:
        from urllib.parse import urlparse
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        blind_flags: list[bool] = []

        def handle_batch(route) -> None:
            req = route.request
            path = urlparse(req.url).path
            if path == "/api/identity/batch/preview":
                blind_flags.append("blind=1" in req.url or bool(json.loads(req.post_data or "{}").get("blind")))
                route.continue_()
                return
            if req.method == "GET" and path == "/api/identity/batch":
                blind_flags.append("blind=1" in req.url)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "jobs": [], "job": None, "active_job": None,
                    "latest_job": None, "resumable_job": None, "process_active": False,
                }, ensure_ascii=False))
                return
            route.continue_()

        try:
            page.add_init_script("window.localStorage.setItem('danzhao_blind_mode', '1');")
            page.route(re.compile(r"/api/identity/batch"), handle_batch)
            page.goto(f"http://127.0.0.1:{self.port}/", wait_until="networkidle")
            page.wait_for_selector("tbody tr.ant-table-row")
            self.assertIn("盲标模式已开启", page.locator("#blindBanner").inner_text())
            page.locator("button", has_text=re.compile(r"高\s*级")).click()
            page.wait_for_timeout(200)
            page.locator("button", has_text="批量补全抖音号").click()
            page.wait_for_selector(".ant-modal-content")
            page.locator(".ant-modal-content button", has_text="预览待补全数量").click()
            page.wait_for_timeout(400)
            self.assertNotIn("优先补全 S + A", page.locator(".ant-modal-content").inner_text())
            self.assertTrue(blind_flags and all(blind_flags), f"盲标模式请求应显式携带 blind=1: {blind_flags}")
            self.assertEqual(page_errors, [])
        finally:
            page.close()

    def test_ui_trash_hides_export_active_unknown_and_task_region_locked(self) -> None:
        """E2E：验证未知活跃时间显示“活跃未知”、回收站隐藏导出并禁用批量补全、任务页全局锁省不可取消。"""
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            page.goto(f"http://127.0.0.1:{self.port}/", wait_until="networkidle")
            page.wait_for_selector("tbody tr.ant-table-row")

            # 1) 缺少评论发布时间的线索不得显示为“刚刚”，必须明确显示“活跃未知”
            table_text = page.locator("tbody").inner_text()
            self.assertIn("活跃未知", table_text)

            # 2) 切换到回收站：导出按钮隐藏，高级筛选中的批量补全按钮禁用
            page.locator("button", has_text="回收站").first.click()
            page.wait_for_timeout(350)
            self.assertEqual(page.locator("button", has_text="优先跟进导出").count(), 0)
            self.assertEqual(page.locator("button", has_text="全部复核").count(), 0)
            self.assertEqual(page.locator("button", has_text="当前筛选").count(), 0)
            page.locator("button", has_text=re.compile(r"高\s*级")).click()
            page.wait_for_timeout(200)
            self.assertTrue(page.locator("button", has_text="批量补全抖音号").is_disabled())

            # 2.5) 切回全部线索：打开优先跟进导出预览弹窗 + 展开转化排行面板
            page.locator("button", has_text="全部").first.click()
            page.wait_for_timeout(350)
            page.locator("button", has_text="优先跟进导出").click()
            page.wait_for_selector(".ant-modal-content")
            export_modal_text = page.locator(".ant-modal-content").inner_text()
            self.assertIn("本次将导出总人数", export_modal_text)
            self.assertIn("确认可私信", export_modal_text)
            self.assertIn("未检测", export_modal_text)
            page.locator(".ant-modal-close").click()
            page.wait_for_timeout(250)

            page.locator("button", has_text="转化排行").click()
            page.wait_for_timeout(250)
            body_text = page.locator("body").inner_text()
            self.assertIn("关键词转化排行", body_text)
            self.assertIn("平台渠道转化对比", body_text)

            # 2.6) 系统设置页展示真正的 SQLite 全库备份与恢复入口
            page.locator(".ant-menu-item", has_text="系统设置").click()
            page.wait_for_timeout(350)
            settings_text = page.locator("body").inner_text()
            self.assertIn("下载全库完整备份 (.db)", settings_text)
            self.assertIn("从 .db 备份恢复全库", settings_text)

            # 3) 切换到采集任务页：全局开启“只保留目标省”时，任务属地勾选框保持选中且禁用
            page.locator(".ant-menu-item", has_text="采集任务").click()
            page.wait_for_timeout(400)
            region_label = page.locator("label.ant-checkbox-wrapper", has_text="只保留 IP 属地为")
            self.assertIn("不做跨省", region_label.inner_text())
            region_input = region_label.locator("input[type='checkbox']")
            self.assertTrue(region_input.is_checked())
            self.assertTrue(region_input.is_disabled())
            self.assertEqual(page_errors, [])
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
