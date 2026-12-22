from __future__ import annotations

import argparse
import importlib
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.request
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import __version__, db, platform_utils, stopflag  # noqa: E402
from scripts import build_windows_release, win_helper  # noqa: E402


class WindowsCompatTests(unittest.TestCase):
    def tearDown(self) -> None:
        stopflag.reset()

    def test_detect_browser_windows_prefers_chrome_then_edge(self) -> None:
        with tempfile.TemporaryDirectory(prefix="win_browser_测试 空格_") as td:
            base = Path(td)
            pf = base / "Program Files"
            pf86 = base / "Program Files (x86)"
            chrome = pf / "Google" / "Chrome" / "Application" / "chrome.exe"
            edge = pf86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            edge.parent.mkdir(parents=True, exist_ok=True)
            edge.write_bytes(b"MZ")

            env = {"PROGRAMFILES": str(pf), "PROGRAMFILES(X86)": str(pf86), "LOCALAPPDATA": str(base / "Local")}
            with mock.patch("shutil.which", return_value=None):
                res_edge = platform_utils.detect_browser(platform_name="win32", env=env)
                self.assertTrue(res_edge["found"])
                self.assertEqual(res_edge["browser_name"], "Microsoft Edge")
                self.assertEqual(res_edge["executable_path"], str(edge))

                chrome.parent.mkdir(parents=True, exist_ok=True)
                chrome.write_bytes(b"MZ")
                res_chrome = platform_utils.detect_browser(platform_name="win32", env=env)
                self.assertTrue(res_chrome["found"])
                self.assertEqual(res_chrome["browser_name"], "Google Chrome")
                self.assertEqual(res_chrome["executable_path"], str(chrome))

    def test_find_chrome_cookies_supports_windows_network_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="win_profile_测试 空格_") as td:
            profile = Path(td) / "chrome-profile"
            self.assertIsNone(platform_utils.find_chrome_cookies(profile))
            win_cookie = profile / "Default" / "Network" / "Cookies"
            win_cookie.parent.mkdir(parents=True, exist_ok=True)
            win_cookie.write_bytes(b"SQLite format 3")
            found = platform_utils.find_chrome_cookies(profile)
            self.assertEqual(found, win_cookie)

    def test_cooperative_stop_flag_file_triggers_stopflag(self) -> None:
        with tempfile.TemporaryDirectory(prefix="stop_flag_测试 空格_") as td:
            flag = platform_utils.stop_flag_path(Path(td), 99)
            stopflag.reset()
            stopflag.bind_stop_file(flag)
            self.assertFalse(stopflag.is_stop_requested())
            platform_utils.write_stop_flag(flag)
            self.assertTrue(stopflag.is_stop_requested())
            platform_utils.clear_stop_flag(flag)
            self.assertFalse(flag.exists())

    def test_subprocess_env_sets_utf8_and_root_pythonpath(self) -> None:
        sample_root = Path("/tmp/单招线索雷达 测试目录")
        env = platform_utils.subprocess_env(sample_root, base_env={"PATH": "/usr/bin"})
        self.assertEqual(env["PYTHONUNBUFFERED"], "1")
        self.assertEqual(env["PYTHONUTF8"], "1")
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
        self.assertTrue(env["PYTHONPATH"].startswith(str(sample_root)))

    def test_popen_kwargs_windows_vs_posix(self) -> None:
        with mock.patch.object(platform_utils, "is_windows", return_value=False):
            kw = platform_utils.popen_kwargs(new_group=True, hide_console=True)
            self.assertEqual(kw, {"start_new_session": True})
        with mock.patch.object(platform_utils, "is_windows", return_value=True):
            with mock.patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True), \
                 mock.patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
                kw = platform_utils.popen_kwargs(new_group=True, hide_console=True)
                self.assertEqual(kw["creationflags"], 0x200 | 0x08000000)

    def test_pid_file_roundtrip_and_safe_remove(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pid_测试 空格_") as td:
            pid_path = Path(td) / "server.pid"
            platform_utils.write_pid_file(
                pid_path,
                "127.0.0.1",
                8766,
                instance_id="inst_abc",
                root_dir=ROOT,
                data_dir=Path(td),
                db_path=Path(td) / "radar.db",
            )
            data = platform_utils.read_pid_file(pid_path)
            self.assertIsNotNone(data)
            self.assertEqual(data["pid"], os.getpid())
            self.assertEqual(data["port"], 8766)
            self.assertEqual(data["instance_id"], "inst_abc")
            # PID 或 instance_id 不匹配时不应误删
            platform_utils.remove_pid_file(pid_path, expected_pid=os.getpid() + 99999)
            self.assertTrue(pid_path.exists())
            platform_utils.remove_pid_file(pid_path, expected_pid=os.getpid(), expected_instance_id="wrong")
            self.assertTrue(pid_path.exists())
            platform_utils.remove_pid_file(pid_path, expected_pid=os.getpid(), expected_instance_id="inst_abc")
            self.assertFalse(pid_path.exists())

    def test_verify_process_ownership_strict_checks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="owner_测试_") as td:
            root_a = Path(td) / "dir_a"
            root_b = Path(td) / "dir_b"
            data_a = root_a / "data"
            db_a = data_a / "radar.db"
            base_pid = {
                "pid": 12345,
                "root_dir": str(root_a),
                "data_dir": str(data_a),
                "db_path": str(db_a),
                "python_exe": sys.executable,
                "instance_id": "inst_1",
            }
            good_proc = {
                "pid": 12345,
                "executable": sys.executable,
                "cmdline": f"{sys.executable} -X utf8 -u -m app.server --port 8765",
            }
            good_health = {
                "ok": True,
                "pid": 12345,
                "instance_id": "inst_1",
                "root_dir": str(root_a),
                "data_dir": str(data_a),
            }
            ok, reason = platform_utils.verify_process_ownership(
                base_pid, root_a, data_a, db_a, proc_info=good_proc, health_info=good_health
            )
            self.assertTrue(ok, reason)

            # 1. 项目目录不一致
            ok, _ = platform_utils.verify_process_ownership(
                base_pid, root_b, data_a, db_a, proc_info=good_proc
            )
            self.assertFalse(ok)
            # 2. 其他 Python 脚本（非 app.server）
            other_py = {"pid": 12345, "executable": sys.executable, "cmdline": f"{sys.executable} other_job.py"}
            ok, _ = platform_utils.verify_process_ownership(
                base_pid, root_a, data_a, db_a, proc_info=other_py
            )
            self.assertFalse(ok)
            # 3. 不同可执行文件路径
            other_exe = {"pid": 12345, "executable": "/usr/bin/sleep", "cmdline": "/usr/bin/sleep -m app.server"}
            ok, _ = platform_utils.verify_process_ownership(
                base_pid, root_a, data_a, db_a, proc_info=other_exe
            )
            self.assertFalse(ok)
            # 4. 健康检查实例 ID 冲突
            bad_health = {**good_health, "instance_id": "inst_other"}
            ok, _ = platform_utils.verify_process_ownership(
                base_pid, root_a, data_a, db_a, proc_info=good_proc, health_info=bad_health
            )
            self.assertFalse(ok)

    def test_stop_refuses_unrelated_python_process_and_keeps_pid_file(self) -> None:
        """返工1&2：停止服务遇到无关 Python 进程时禁止误杀、保留 PID 文件并返回非零退出码。"""
        with tempfile.TemporaryDirectory(prefix="stop_guard_测试 空格_") as td:
            data_dir = Path(td) / "data"
            db_path = data_dir / "radar.db"
            data_dir.mkdir(parents=True, exist_ok=True)
            unrelated = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                pid_file = data_dir / "server.pid"
                pid_file.write_text(json.dumps({
                    "pid": unrelated.pid,
                    "host": "127.0.0.1",
                    "port": 59991,
                    "app": "单招线索雷达",
                    "instance_id": "fake_inst",
                    "root_dir": str(ROOT.resolve()),
                    "data_dir": str(data_dir.resolve()),
                    "db_path": str(db_path.resolve()),
                    "python_exe": os.path.abspath(sys.executable),
                }), encoding="utf-8")

                env = os.environ.copy()
                env["RADAR_DATA_DIR"] = str(data_dir)
                env["RADAR_DB_PATH"] = str(db_path)
                helper = str(ROOT / "scripts" / "win_helper.py")
                res = subprocess.run(
                    [sys.executable, "-X", "utf8", helper, "stop", "--port", "59991"],
                    cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=15,
                )
                self.assertNotEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertIn("拒绝停止", res.stdout)
                self.assertIsNone(unrelated.poll(), "绝不可误杀无关 Python 进程")
                self.assertTrue(pid_file.exists(), "拒绝停止时必须保留 PID 文件")
            finally:
                unrelated.terminate()
                unrelated.wait(timeout=5)

    def test_stop_failure_returns_nonzero_and_keeps_pid_file(self) -> None:
        """返工2：若服务进程停止失败仍存活，必须返回非零退出码并保留 PID 文件。"""
        with tempfile.TemporaryDirectory(prefix="stop_fail_测试_") as td:
            data_dir = Path(td) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            pid_file = data_dir / "server.pid"
            stop_file = data_dir / "server.stop"
            db_path = data_dir / "radar.db"
            pid_file.write_text(json.dumps({
                "pid": 999999,
                "host": "127.0.0.1",
                "port": 59992,
                "app": "单招线索雷达",
                "instance_id": "inst_stuck",
                "root_dir": str(ROOT.resolve()),
                "data_dir": str(data_dir.resolve()),
                "db_path": str(db_path.resolve()),
                "python_exe": os.path.abspath(sys.executable),
            }), encoding="utf-8")

            fake_proc = {"pid": 999999, "executable": sys.executable, "cmdline": f"{sys.executable} -m app.server"}
            good_health = {
                "ok": True,
                "app": "单招线索雷达",
                "pid": 999999,
                "instance_id": "inst_stuck",
                "root_dir": str(ROOT.resolve()),
                "data_dir": str(data_dir.resolve()),
                "db_path": str(db_path.resolve()),
            }
            args = argparse.Namespace(host="127.0.0.1", port=59992, graceful_timeout=0.3)
            with mock.patch.object(win_helper, "PID_FILE", pid_file), \
                 mock.patch.object(win_helper, "SHUTDOWN_FLAG_FILE", stop_file), \
                 mock.patch.object(win_helper, "DATA_DIR", data_dir), \
                 mock.patch.object(win_helper, "DB_PATH", db_path), \
                 mock.patch.object(win_helper, "fetch_health", return_value=good_health), \
                 mock.patch.object(platform_utils, "get_process_identity", return_value=fake_proc), \
                 mock.patch.object(platform_utils, "terminate_process_tree", return_value=None) as kill_mock, \
                 mock.patch("os.kill", return_value=None):
                rc = win_helper.cmd_stop(args)
            self.assertNotEqual(rc, 0)
            self.assertEqual(kill_mock.call_count, 1)
            self.assertTrue(pid_file.exists(), "停止失败时必须保留 PID 文件")

    def test_v132_wal_checkpoint_busy_and_exception_retry_and_nonzero_exit(self) -> None:
        """v1.3.2边界1：WAL checkpoint busy=1 或异常时重试且不得误报安全落盘，停止返回非零退出码。"""
        with tempfile.TemporaryDirectory(prefix="wal_busy_测试_") as td:
            data_dir = Path(td) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = data_dir / "radar.db"
            pid_file = data_dir / "server.pid"
            stop_file = data_dir / "server.stop"
            sqlite3.connect(str(db_path)).close()

            # 1) 瞬时 busy=1 在第 2 次重试恢复为 busy=0 -> 成功
            class _FakeConn:
                def __init__(self, rows):
                    self._rows = rows
                def execute(self, sql):
                    if "wal_checkpoint" in sql:
                        val = self._rows.pop(0)
                        if isinstance(val, Exception):
                            raise val
                        m = mock.Mock()
                        m.fetchone.return_value = val
                        return m
                    return mock.Mock()
                def close(self):
                    pass

            transient_rows = [(1, 5, 2), (0, 0, 0)]
            with mock.patch("sqlite3.connect", side_effect=lambda *a, **kw: _FakeConn(transient_rows)):
                res_ok = db.checkpoint_wal(db_path, retries=3, retry_delay=0.01)
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["busy"], 0)
            self.assertEqual(res_ok["attempts"], 2)

            # 2) 持续 busy=1 重试耗尽 -> 必须 ok=False
            always_busy = [(1, 8, 3), (1, 8, 3), (1, 8, 3)]
            with mock.patch("sqlite3.connect", side_effect=lambda *a, **kw: _FakeConn(always_busy)):
                res_busy = db.checkpoint_wal(db_path, retries=3, retry_delay=0.01)
            self.assertFalse(res_busy["ok"])
            self.assertEqual(res_busy["busy"], 1)
            self.assertEqual(res_busy["attempts"], 3)

            # 3) 执行异常重试耗尽 -> 必须 ok=False
            always_err = [sqlite3.OperationalError("database is locked")] * 3
            with mock.patch("sqlite3.connect", side_effect=lambda *a, **kw: _FakeConn(always_err)):
                res_err = db.checkpoint_wal(db_path, retries=3, retry_delay=0.01)
            self.assertFalse(res_err["ok"])
            self.assertIn("执行异常", res_err["error"])

            # 4) cmd_stop 遇到 WAL busy=1 时不得输出安全落盘成功，必须返回非零退出码
            pid_file.write_text(json.dumps({
                "pid": 888888,
                "host": "127.0.0.1",
                "port": 59993,
                "app": "单招线索雷达",
                "instance_id": "inst_wal_busy",
                "root_dir": str(ROOT.resolve()),
                "data_dir": str(data_dir.resolve()),
                "db_path": str(db_path.resolve()),
                "python_exe": os.path.abspath(sys.executable),
            }), encoding="utf-8")
            args = argparse.Namespace(host="127.0.0.1", port=59993, graceful_timeout=0.2)
            buf = io.StringIO()
            with redirect_stdout(buf), \
                 mock.patch.object(win_helper, "PID_FILE", pid_file), \
                 mock.patch.object(win_helper, "SHUTDOWN_FLAG_FILE", stop_file), \
                 mock.patch.object(win_helper, "DATA_DIR", data_dir), \
                 mock.patch.object(win_helper, "DB_PATH", db_path), \
                 mock.patch.object(win_helper, "fetch_health", return_value=None), \
                 mock.patch.object(platform_utils, "get_process_identity", return_value=None), \
                 mock.patch.object(db, "checkpoint_wal", return_value={"ok": False, "busy": 1, "error": "busy=1"}):
                rc = win_helper.cmd_stop(args)
            out = buf.getvalue()
            self.assertNotEqual(rc, 0)
            self.assertNotIn("SQLite WAL 已安全落盘", out)
            self.assertIn("SQLite WAL 安全落盘失败", out)

    def test_v132_force_kill_requires_fresh_health_and_all_five_fields(self) -> None:
        """v1.3.2边界2：强杀前必须重新拉取健康检查并严格匹配五项归属字段，不满足禁止强杀。"""
        with tempfile.TemporaryDirectory(prefix="force_kill_guard_测试_") as td:
            data_dir = Path(td) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = data_dir / "radar.db"
            pid_file = data_dir / "server.pid"
            stop_file = data_dir / "server.stop"
            pid_payload = {
                "pid": 777777,
                "host": "127.0.0.1",
                "port": 59994,
                "app": "单招线索雷达",
                "instance_id": "inst_fk",
                "root_dir": str(ROOT.resolve()),
                "data_dir": str(data_dir.resolve()),
                "db_path": str(db_path.resolve()),
                "python_exe": os.path.abspath(sys.executable),
            }
            fake_proc = {"pid": 777777, "executable": sys.executable, "cmdline": f"{sys.executable} -m app.server"}
            base_health = {
                "ok": True,
                "app": "单招线索雷达",
                "pid": 777777,
                "instance_id": "inst_fk",
                "root_dir": str(ROOT.resolve()),
                "data_dir": str(data_dir.resolve()),
                "db_path": str(db_path.resolve()),
            }
            bad_cases = [
                ("健康检查不可达", None),
                ("PID不匹配", {**base_health, "pid": 111111}),
                ("instance_id不匹配", {**base_health, "instance_id": "other_inst"}),
                ("root_dir不匹配", {**base_health, "root_dir": str(Path(td) / "other_root")}),
                ("data_dir不匹配", {**base_health, "data_dir": str(Path(td) / "other_data")}),
                ("db_path不匹配", {**base_health, "db_path": str(Path(td) / "other.db")}),
                ("缺少db_path字段", {k: v for k, v in base_health.items() if k != "db_path"}),
            ]
            for label, fresh_health in bad_cases:
                with self.subTest(case=label):
                    pid_file.write_text(json.dumps(pid_payload), encoding="utf-8")
                    args = argparse.Namespace(host="127.0.0.1", port=59994, graceful_timeout=0.05)
                    # 首次健康检查正常，优雅停服超时后重新拉取健康检查返回异常/不匹配
                    health_seq = [base_health, fresh_health]
                    with mock.patch.object(win_helper, "PID_FILE", pid_file), \
                         mock.patch.object(win_helper, "SHUTDOWN_FLAG_FILE", stop_file), \
                         mock.patch.object(win_helper, "DATA_DIR", data_dir), \
                         mock.patch.object(win_helper, "DB_PATH", db_path), \
                         mock.patch.object(win_helper, "fetch_health", side_effect=health_seq) as fh_mock, \
                         mock.patch.object(platform_utils, "get_process_identity", return_value=fake_proc), \
                         mock.patch.object(platform_utils, "terminate_process_tree") as kill_mock, \
                         mock.patch("os.kill", return_value=None):
                        rc = win_helper.cmd_stop(args)
                    self.assertNotEqual(rc, 0, f"{label} 必须返回非零")
                    self.assertEqual(fh_mock.call_count, 2, f"{label} 强杀前必须重新拉取健康检查")
                    kill_mock.assert_not_called()
                    self.assertTrue(pid_file.exists(), f"{label} 禁止强杀时必须保留 PID 文件")

        # 验证 4_停止系统.bat 不含笼统结束 python.exe 的提示
        stop_bat = (ROOT / "windows" / "4_停止系统.bat").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"结束.{0,8}python\.exe", stop_bat, flags=re.IGNORECASE))

    def test_strict_playwright_runtime_check_fails_when_missing_components(self) -> None:
        """返工3：严格校验 Playwright、greenlet、node(.exe)、cli.js，任一缺失不得判为正常。"""
        # 正常环境必须通过
        ok_real, detail_real = win_helper.check_playwright_runtime()
        self.assertTrue(ok_real, detail_real)
        self.assertIn("cli.js", detail_real)

        with tempfile.TemporaryDirectory(prefix="pw_check_测试_") as td:
            empty_driver = Path(td) / "driver"
            empty_driver.mkdir(parents=True, exist_ok=True)
            # 缺少 node(.exe)
            ok_no_node, msg_no_node = win_helper.check_playwright_runtime(driver_dir_override=empty_driver)
            self.assertFalse(ok_no_node)
            self.assertIn("驱动可执行文件", msg_no_node)

            # 有 node 但缺 cli.js
            node_name = "node.exe" if platform_utils.is_windows() else "node"
            fake_node = empty_driver / node_name
            fake_node.write_bytes(b"#!/bin/sh\necho v20.0.0\n")
            ok_no_cli, msg_no_cli = win_helper.check_playwright_runtime(driver_dir_override=empty_driver)
            self.assertFalse(ok_no_cli)
            self.assertIn("cli.js", msg_no_cli)

            # 有 node 与 cli.js 但不可执行（返回非零）
            cli_js = empty_driver / "package" / "cli.js"
            cli_js.parent.mkdir(parents=True, exist_ok=True)
            cli_js.write_text("console.log('1.55.0');", encoding="utf-8")
            with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess(["node"], 1, "", "broken")):
                ok_bad_exec, msg_bad_exec = win_helper.check_playwright_runtime(driver_dir_override=empty_driver)
                self.assertFalse(ok_bad_exec)
                self.assertIn("执行失败", msg_bad_exec)

        # greenlet 导入失败必须判为不可用
        real_import = importlib.import_module
        def _fail_greenlet(name: str, *a, **kw):
            if name == "greenlet":
                raise ImportError("missing greenlet")
            return real_import(name, *a, **kw)

        with mock.patch("importlib.import_module", side_effect=_fail_greenlet):
            ok_no_gl, msg_no_gl = win_helper.check_playwright_runtime()
            self.assertFalse(ok_no_gl)
            self.assertIn("greenlet", msg_no_gl)

    def test_windows_bat_scripts_format_and_docs_exist(self) -> None:
        win_dir = ROOT / "windows"
        for name in build_windows_release.EXPECTED_BATS:
            path = win_dir / name
            self.assertTrue(path.is_file(), f"缺少批处理脚本：{name}")
            raw = path.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{name} 不应含 UTF-8 BOM")
            text = raw.decode("utf-8")
            self.assertIn("chcp 65001", text)
            self.assertIn("-X utf8", text)
            self.assertIn("%~dp0", text)
        for doc in build_windows_release.EXPECTED_DOCS + build_windows_release.EXTRA_RELEASE_DOCS:
            p = win_dir / doc
            self.assertTrue(p.is_file(), f"缺少文档：{doc}")
            text = p.read_text(encoding="utf-8")
            self.assertEqual(build_windows_release.find_doc_forbidden_matches(text), [], f"{doc} 包含禁止内容")
            self.assertIn(f"v{__version__}", text, f"{doc} 缺少统一版本号 v{__version__}")

    def test_first_run_empty_db_graceful_stop_and_wal_checkpoint(self) -> None:
        """验证新用户空库、统一版本号、优雅停服与 SQLite WAL 安全落盘。"""
        with tempfile.TemporaryDirectory(prefix="单招 首次启动测试_") as td:
            data_dir = Path(td) / "数据 目录"
            db_path = data_dir / "radar.db"
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                free_port = s.getsockname()[1]

            env = os.environ.copy()
            env["RADAR_DATA_DIR"] = str(data_dir)
            env["RADAR_DB_PATH"] = str(db_path)
            env.pop("RADAR_AUTO_SEED_DEMO", None)

            helper = str(ROOT / "scripts" / "win_helper.py")
            r_setup = subprocess.run(
                [sys.executable, "-X", "utf8", helper, "setup", "--port", str(free_port)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
            )
            self.assertEqual(r_setup.returncode, 0, r_setup.stdout + r_setup.stderr)
            self.assertIn("线索=0", r_setup.stdout)
            self.assertIn("v3-legacy", r_setup.stdout)
            self.assertIn(f"v{__version__}", r_setup.stdout)

            r_start = subprocess.run(
                [sys.executable, "-X", "utf8", helper, "start", "--port", str(free_port), "--no-browser"],
                cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=25,
            )
            try:
                self.assertEqual(r_start.returncode, 0, r_start.stdout + r_start.stderr)
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                ov = json.loads(opener.open(f"http://127.0.0.1:{free_port}/api/overview", timeout=5).read().decode("utf-8"))
                self.assertEqual(ov["kpis"]["total"], 0)
                self.assertEqual(ov["kpis"]["demo"], 0)
                sv = json.loads(opener.open(f"http://127.0.0.1:{free_port}/api/scoring/versions", timeout=5).read().decode("utf-8"))
                self.assertEqual(sv["active_version"]["version_code"], "v3-legacy")
                si = json.loads(opener.open(f"http://127.0.0.1:{free_port}/api/system", timeout=5).read().decode("utf-8"))
                self.assertEqual(si["version"], __version__)
                # 写入一条合成数据，触发 WAL 写盘
                req = urllib.request.Request(
                    f"http://127.0.0.1:{free_port}/api/ingest",
                    data=json.dumps({
                        "data_mode": "real",
                        "records": [{
                            "text": "2027届湖南中职生想走单招，求公办院校推荐",
                            "nickname": "WAL落盘测试",
                            "author_id": "wal_test_01",
                            "author_region": "湖南",
                            "keyword": "湖南单招",
                        }],
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                ing = json.loads(opener.open(req, timeout=5).read().decode("utf-8"))
                self.assertTrue(ing["ok"])
            finally:
                r_stop = subprocess.run(
                    [sys.executable, "-X", "utf8", helper, "stop", "--port", str(free_port)],
                    cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                self.assertEqual(r_stop.returncode, 0, r_stop.stdout + r_stop.stderr)
                self.assertIn("SQLite WAL 已安全落盘", r_stop.stdout)
                self.assertFalse((data_dir / "server.pid").exists())
                self.assertFalse((data_dir / "server.stop").exists())

            # 停服后直接检查主库文件（WAL 已截断落盘）
            wal_file = Path(str(db_path) + "-wal")
            if wal_file.exists():
                self.assertEqual(wal_file.stat().st_size, 0, "停服后 WAL 应完成 TRUNCATE 落盘")
            conn = sqlite3.connect(str(db_path))
            try:
                cnt = conn.execute("SELECT COUNT(*) FROM leads WHERE nickname = 'WAL落盘测试'").fetchone()[0]
                self.assertEqual(cnt, 1)
            finally:
                conn.close()

    def test_two_instances_in_different_dirs_isolate_ports_and_dbs(self) -> None:
        """返工4：不同解压目录的实例必须独立运行、自动避让端口且严禁串库。"""
        zip_path = build_windows_release.RELEASE_ZIP
        if not zip_path.is_file():
            self.skipTest("交付 ZIP 尚未构建")

        with tempfile.TemporaryDirectory(prefix="多实例隔离 测试_") as td:
            dir_a_parent = Path(td) / "副本甲 目录"
            dir_b_parent = Path(td) / "副本乙 目录"
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(dir_a_parent)
                zf.extractall(dir_b_parent)
            app_a = dir_a_parent / build_windows_release.RELEASE_NAME
            app_b = dir_b_parent / build_windows_release.RELEASE_NAME

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                shared_preferred_port = s.getsockname()[1]

            env = os.environ.copy()
            env.pop("RADAR_DATA_DIR", None)
            env.pop("RADAR_DB_PATH", None)
            env["RADAR_AUTO_SEED_DEMO"] = "0"

            helper_a = str(app_a / "scripts" / "win_helper.py")
            helper_b = str(app_b / "scripts" / "win_helper.py")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                ra = subprocess.run(
                    [sys.executable, "-X", "utf8", helper_a, "start", "--port", str(shared_preferred_port), "--no-browser"],
                    cwd=str(app_a), env=env, capture_output=True, text=True, encoding="utf-8", timeout=25,
                )
                self.assertEqual(ra.returncode, 0, ra.stdout + ra.stderr)
                pid_a = platform_utils.read_pid_file(app_a / "data" / "server.pid")
                self.assertIsNotNone(pid_a)
                port_a = int(pid_a["port"])

                # 向副本甲写入 1 条线索
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port_a}/api/ingest",
                    data=json.dumps({
                        "data_mode": "real",
                        "records": [{
                            "text": "2027届湖南单招怎么报名，想了解公办院校",
                            "nickname": "仅属于副本甲",
                            "author_id": "inst_a_only",
                            "author_region": "湖南",
                            "keyword": "湖南单招",
                        }],
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                opener.open(req, timeout=5).read()

                # 用相同首选端口启动副本乙 -> 必须自动避让，不得复用副本甲，不得串库
                rb = subprocess.run(
                    [sys.executable, "-X", "utf8", helper_b, "start", "--port", str(port_a), "--no-browser"],
                    cwd=str(app_b), env=env, capture_output=True, text=True, encoding="utf-8", timeout=25,
                )
                self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
                self.assertIn("为避免串库", rb.stdout)
                pid_b = platform_utils.read_pid_file(app_b / "data" / "server.pid")
                self.assertIsNotNone(pid_b)
                port_b = int(pid_b["port"])
                self.assertNotEqual(port_b, port_a, "不同目录实例不得共用同一端口")

                ov_a = json.loads(opener.open(f"http://127.0.0.1:{port_a}/api/overview", timeout=5).read().decode("utf-8"))
                ov_b = json.loads(opener.open(f"http://127.0.0.1:{port_b}/api/overview", timeout=5).read().decode("utf-8"))
                self.assertEqual(ov_a["kpis"]["total"], 1)
                self.assertEqual(ov_b["kpis"]["total"], 0, "副本乙必须保持独立空库，严禁串库")

                # 停止副本乙不得影响副本甲
                stop_b = subprocess.run(
                    [sys.executable, "-X", "utf8", helper_b, "stop", "--port", str(port_a)],
                    cwd=str(app_b), env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                self.assertEqual(stop_b.returncode, 0, stop_b.stdout + stop_b.stderr)
                still_a = json.loads(opener.open(f"http://127.0.0.1:{port_a}/api/health", timeout=5).read().decode("utf-8"))
                self.assertTrue(still_a["ok"])
            finally:
                subprocess.run(
                    [sys.executable, "-X", "utf8", helper_b, "stop", "--port", str(shared_preferred_port)],
                    cwd=str(app_b), env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                subprocess.run(
                    [sys.executable, "-X", "utf8", helper_a, "stop", "--port", str(shared_preferred_port)],
                    cwd=str(app_a), env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
                )

    def test_port_conflict_with_other_program_switches_to_free_port(self) -> None:
        """验证默认端口被非本系统程序占用时自动避让至空闲端口。"""
        with tempfile.TemporaryDirectory(prefix="单招 端口冲突测试_") as td:
            data_dir = Path(td) / "数据"
            db_path = data_dir / "radar.db"
            blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            blocked_port = blocker.getsockname()[1]

            env = os.environ.copy()
            env["RADAR_DATA_DIR"] = str(data_dir)
            env["RADAR_DB_PATH"] = str(db_path)
            helper = str(ROOT / "scripts" / "win_helper.py")
            try:
                r_start = subprocess.run(
                    [sys.executable, "-X", "utf8", helper, "start", "--port", str(blocked_port), "--no-browser"],
                    cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=25,
                )
                self.assertEqual(r_start.returncode, 0, r_start.stdout + r_start.stderr)
                self.assertIn("已被其他程序占用", r_start.stdout)
                pid_info = platform_utils.read_pid_file(data_dir / "server.pid")
                self.assertIsNotNone(pid_info)
                self.assertNotEqual(int(pid_info["port"]), blocked_port)
            finally:
                subprocess.run(
                    [sys.executable, "-X", "utf8", helper, "stop", "--port", str(blocked_port)],
                    cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=20,
                )
                blocker.close()

    def test_delivery_zip_audit_clean_and_version_unified(self) -> None:
        """返工5&6：审计交付 ZIP 零敏感泄露、零白名单建议、零旧库统计且版本号全链路统一。"""
        zip_path = build_windows_release.RELEASE_ZIP
        if not zip_path.is_file():
            self.skipTest("交付 ZIP 尚未构建")
        audit = build_windows_release.audit_zip(zip_path)
        self.assertTrue(audit["ok"], f"ZIP 审计失败: {audit}")
        self.assertEqual(audit["version"], __version__)
        self.assertEqual(audit["doc_issues"], [])
        self.assertEqual(audit["violations"], [])
        self.assertEqual(audit["bat_issues"], [])
        self.assertEqual(audit["missing"], [])


if __name__ == "__main__":
    unittest.main()
