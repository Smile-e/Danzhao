from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import __version__, db, platform_utils  # noqa: E402
from app.config import (  # noqa: E402
    APP_NAME,
    DATA_DIR,
    DB_PATH,
    EXPORT_DIR,
    LOG_DIR,
    PID_FILE,
    PROFILE_DIR,
    SHUTDOWN_FLAG_FILE,
    WEB_DIR,
)

platform_utils.ensure_utf8_stdio()


def _http_get_json(url: str, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def fetch_health(host: str, port: int, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    data = _http_get_json(f"http://{host}:{port}/api/health", timeout=timeout)
    if isinstance(data, dict) and data.get("ok") is True and data.get("app") == APP_NAME:
        return data
    return None


def is_same_instance_health(
    health: Optional[Dict[str, Any]],
    expected_root: Path = ROOT,
    expected_data_dir: Path = DATA_DIR,
    expected_db_path: Path = DB_PATH,
) -> bool:
    """严格判断目标端口服务是否归属当前解压目录与当前数据库，禁止不同目录实例串库。"""
    if not isinstance(health, dict):
        return False
    if health.get("ok") is not True or health.get("app") != APP_NAME:
        return False
    h_root = str(health.get("root_dir") or "").strip()
    h_data = str(health.get("data_dir") or "").strip()
    h_db = str(health.get("db_path") or "").strip()
    if not h_root or not h_data or not h_db:
        return False
    return (
        platform_utils.normalize_path(h_root) == platform_utils.normalize_path(expected_root)
        and platform_utils.normalize_path(h_data) == platform_utils.normalize_path(expected_data_dir)
        and platform_utils.normalize_path(h_db) == platform_utils.normalize_path(expected_db_path)
    )


def is_same_instance_at(
    host: str,
    port: int,
    expected_root: Path = ROOT,
    expected_data_dir: Path = DATA_DIR,
    expected_db_path: Path = DB_PATH,
    timeout: float = 1.5,
) -> bool:
    return is_same_instance_health(
        fetch_health(host, port, timeout=timeout),
        expected_root=expected_root,
        expected_data_dir=expected_data_dir,
        expected_db_path=expected_db_path,
    )


def is_port_in_use(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                try:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                except OSError:
                    pass
            probe.bind((host, int(port)))
    except OSError:
        return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, int(port))) == 0


def find_available_port(host: str, preferred: int, span: int = 30) -> Optional[int]:
    for port in range(int(preferred), int(preferred) + span):
        if not is_port_in_use(host, port):
            return port
    return None


def _is_pid_running(pid: int) -> bool:
    return platform_utils.get_process_identity(pid) is not None


def _check_writable(path: Path) -> Tuple[bool, str]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True, str(path)
    except Exception as exc:
        return False, f"{path} ({exc})"


def check_playwright_runtime(
    driver_dir_override: Optional[Path] = None,
) -> Tuple[bool, str]:
    """严格校验 greenlet、Playwright、driver/node(.exe) 与 driver/package/cli.js 实际可执行性。"""
    # 1. greenlet 真实导入与协程切换验证
    try:
        greenlet_mod = importlib.import_module("greenlet")
        g_cls = getattr(greenlet_mod, "greenlet", None)
        if g_cls is None:
            return False, "greenlet 模块缺少 greenlet 类"
        if g_cls(lambda: 42).switch() != 42:
            return False, "greenlet 协程切换测试未通过"
    except Exception as exc:
        return False, f"greenlet 不可用：{exc}"

    # 2. pyee / typing_extensions / playwright.sync_api 真实导入
    for mod_name in ("pyee", "typing_extensions", "playwright", "playwright.sync_api"):
        try:
            importlib.import_module(mod_name)
        except Exception as exc:
            return False, f"缺少或无法导入 {mod_name}：{exc}"

    try:
        pw_mod = importlib.import_module("playwright")
        pw_file = getattr(pw_mod, "__file__", "")
        if not pw_file:
            return False, "无法定位 playwright 安装目录"
        driver_dir = driver_dir_override if driver_dir_override is not None else (Path(pw_file).resolve().parent / "driver")
    except Exception as exc:
        return False, f"定位 Playwright 驱动目录失败：{exc}"

    node_name = "node.exe" if platform_utils.is_windows() else "node"
    node_exe = driver_dir / node_name
    cli_js = driver_dir / "package" / "cli.js"
    if not node_exe.is_file() or node_exe.stat().st_size <= 0:
        return False, f"缺少 Playwright 驱动可执行文件：{node_exe}"
    if not cli_js.is_file() or cli_js.stat().st_size <= 0:
        return False, f"缺少 Playwright 驱动脚本：{cli_js}"

    # 3. 真实执行 node --version 与 node cli.js --version 验证二进制与驱动脚本可用
    try:
        p_node = subprocess.run(
            [str(node_exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            **platform_utils.popen_kwargs(new_group=False, hide_console=True),
        )
        if p_node.returncode != 0:
            return False, f"node 驱动执行失败（退出码 {p_node.returncode}）：{(p_node.stderr or p_node.stdout).strip()[:120]}"
        node_ver = (p_node.stdout or "").strip()

        p_cli = subprocess.run(
            [str(node_exe), str(cli_js), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            **platform_utils.popen_kwargs(new_group=False, hide_console=True),
        )
        if p_cli.returncode != 0:
            return False, f"cli.js 执行失败（退出码 {p_cli.returncode}）：{(p_cli.stderr or p_cli.stdout).strip()[:120]}"
        cli_ver = (p_cli.stdout or "").strip()
    except Exception as exc:
        return False, f"Playwright 驱动自检执行失败：{exc}"

    return True, f"greenlet/playwright/node({node_ver})/cli.js({cli_ver}) 全部可用"


def _open_browser_url(url: str) -> bool:
    try:
        if platform_utils.is_windows() and hasattr(os, "startfile"):
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        return bool(webbrowser.open(url))
    except Exception:
        return False


def _collect_diagnostics(host: str = "127.0.0.1", port: int = 8765) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    # 1. Python
    py_ver = platform.python_version()
    py_ok = sys.version_info >= (3, 9)
    runtime_mode = "内置离线环境" if "runtime" in Path(sys.executable).parts else "外部/虚拟环境"
    checks.append({
        "name": "Python 运行环境",
        "ok": py_ok,
        "level": "OK" if py_ok else "FAIL",
        "detail": f"Python {py_ver} ({platform.machine()}) · {runtime_mode} · 控制台 v{__version__}",
    })

    # 2. 项目路径与权限
    path_str = str(ROOT)
    path_note = []
    if any(ord(ch) > 127 for ch in path_str):
        path_note.append("含中文路径已兼容")
    if " " in path_str:
        path_note.append("含空格路径已兼容")
    writable, write_detail = _check_writable(DATA_DIR)
    note_suffix = f"（{'，'.join(path_note)}）" if path_note else ""
    checks.append({
        "name": "项目与数据目录权限",
        "ok": writable,
        "level": "OK" if writable else "FAIL",
        "detail": f"{write_detail}{note_suffix}",
    })

    # 3. 关键目录完整性
    missing_core = [name for name, p in (("app", ROOT / "app"), ("web", WEB_DIR), ("collector", ROOT / "collector")) if not p.is_dir()]
    checks.append({
        "name": "程序文件完整性",
        "ok": not missing_core,
        "level": "OK" if not missing_core else "FAIL",
        "detail": "app / web / collector 完整" if not missing_core else f"缺少目录：{', '.join(missing_core)}",
    })

    # 4. Playwright、greenlet、node.exe、cli.js 严格可用性校验（任何缺失均判 FAIL）
    pw_ok, pw_detail = check_playwright_runtime()
    checks.append({
        "name": "Playwright 与驱动可用性",
        "ok": pw_ok,
        "level": "OK" if pw_ok else "FAIL",
        "detail": pw_detail,
    })

    # 5. Chrome / Edge
    browser = platform_utils.detect_browser()
    checks.append({
        "name": "本机 Chrome / Edge",
        "ok": bool(browser.get("found")),
        "level": "OK" if browser.get("found") else "WARN",
        "detail": (
            f"{browser.get('browser_name')} · {browser.get('executable_path')}"
            if browser.get("found")
            else "未检测到 Google Chrome 或 Microsoft Edge（真实采集需要安装 Chrome 或 Edge）"
        ),
    })

    # 6. 数据库状态
    db_ok = True
    db_detail = ""
    active_rule = ""
    lead_count = 0
    try:
        db.init_db()
        with db.session() as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            lead_count = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
            kw_count = conn.execute("SELECT COUNT(*) AS c FROM keywords").fetchone()["c"]
            active_row = conn.execute(
                "SELECT version_code, engine FROM scoring_rule_versions WHERE is_active = 1 LIMIT 1"
            ).fetchone()
            active_rule = f"{active_row['version_code']} ({active_row['engine']})" if active_row else "未设置"
            db_ok = integrity == "ok"
            db_detail = f"{DB_PATH} · 完整性={integrity} · 线索={lead_count} · 关键词={kw_count} · 默认评分={active_rule}"
    except Exception as exc:
        db_ok = False
        db_detail = f"数据库检查失败：{exc}"
    checks.append({
        "name": "SQLite 本地数据库",
        "ok": db_ok,
        "level": "OK" if db_ok else "FAIL",
        "detail": db_detail,
    })

    # 7. 抖音登录态
    cookies = platform_utils.find_chrome_cookies(PROFILE_DIR)
    checks.append({
        "name": "抖音登录状态",
        "ok": True,
        "level": "OK" if cookies else "INFO",
        "detail": f"已保存登录态（{cookies}）" if cookies else "尚未登录（启动后可在「系统设置」点击一键登录抖音）",
    })

    # 8. 端口与当前目录实例状态（严格区分本目录实例 vs 其他目录实例）
    pid_info = platform_utils.read_pid_file(PID_FILE)
    health_at_port = fetch_health(host, port)
    same_at_port = is_same_instance_health(health_at_port)
    port_busy = is_port_in_use(host, port)
    if same_at_port:
        port_level = "OK"
        port_detail = f"当前目录实例正在运行：http://{host}:{port}"
    elif health_at_port is not None:
        port_level = "WARN"
        port_detail = f"端口 {port} 已被其他目录的单招线索雷达实例占用（本目录启动时将自动避让至空闲端口，避免串库）"
    elif port_busy:
        port_level = "WARN"
        port_detail = f"端口 {port} 已被其他程序占用（启动时将自动切换空闲端口）"
    else:
        port_level = "OK"
        port_detail = f"端口 {port} 空闲可用"
    if pid_info:
        pid_val = int(pid_info.get("pid", 0))
        ok_owner, owner_reason = platform_utils.verify_process_ownership(
            pid_info, ROOT, DATA_DIR, DB_PATH
        )
        if ok_owner:
            pid_state = "本实例运行中"
        elif owner_reason == "not_running":
            pid_state = "已退出（过期 PID 文件）"
        else:
            pid_state = f"归属不匹配（{owner_reason}）"
        port_detail += f" · PID={pid_val}（{pid_state}）"
    checks.append({
        "name": f"端口 {port} 与实例状态",
        "ok": port_level != "FAIL",
        "level": port_level,
        "detail": port_detail,
    })

    return {
        "ok": all(item["level"] != "FAIL" for item in checks),
        "version": __version__,
        "checks": checks,
        "lead_count": lead_count,
        "active_rule": active_rule,
        "browser": browser,
        "playwright_ok": pw_ok,
    }


def _print_report(title: str, report: Dict[str, Any]) -> None:
    print("")
    print("=" * 68)
    print(f"  单招线索雷达 v{__version__} · {title}")
    print("=" * 68)
    for item in report["checks"]:
        tag = f"[{item['level']:4s}]"
        print(f"  {tag} {item['name']}：{item['detail']}")
    print("=" * 68)
    if report["ok"]:
        print("  结果：全部必检运行环境通过。")
    else:
        print("  结果：发现必须修复的异常项，请先处理上方 [FAIL] 项。")
    print("")


def cmd_setup(args: argparse.Namespace) -> int:
    for directory in (DATA_DIR, LOG_DIR, EXPORT_DIR):
        directory.mkdir(parents=True, exist_ok=True)
    db.init_db()
    report = _collect_diagnostics(host=args.host, port=args.port)
    _print_report("首次安装与环境初始化", report)
    if not report["playwright_ok"]:
        print("  提示：Playwright 或底层驱动自检失败，请确认压缩包完整解压，或查看「常见错误排查.md」。")
    if not report["browser"].get("found"):
        print("  提示：未检测到 Chrome / Edge，建议安装 Google Chrome 以便进行真实采集。")
    if report["ok"]:
        print("  已完成首次初始化（当前为独立空库，默认基线 v3-legacy，未加载演示数据）。")
        print("  下一步：双击「2_启动系统.bat」启动单招线索雷达。")
        print("")
        return 0
    return 1


def cmd_doctor(args: argparse.Namespace) -> int:
    report = _collect_diagnostics(host=args.host, port=args.port)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report("运行环境体检", report)
    return 0 if report["ok"] else 1


def cmd_start(args: argparse.Namespace) -> int:
    host = args.host
    preferred_port = int(args.port)

    # 1. 仅当 PID 归属本目录且健康检查确认为本目录实例时，直接打开浏览器复用，绝不串库
    pid_info = platform_utils.read_pid_file(PID_FILE)
    if pid_info:
        existing_port = int(pid_info.get("port", preferred_port))
        existing_host = str(pid_info.get("host") or host)
        existing_health = fetch_health(existing_host, existing_port)
        owned, _ = platform_utils.verify_process_ownership(
            pid_info, ROOT, DATA_DIR, DB_PATH, health_info=existing_health
        )
        if owned and is_same_instance_health(existing_health):
            url = f"http://{existing_host}:{existing_port}"
            print(f"[INFO] 当前目录实例已在运行：{url}（PID {pid_info['pid']}）")
            if not args.no_browser:
                _open_browser_url(url)
                print(f"[OK] 已为您打开浏览器：{url}")
            return 0

    # 2. 检查目标端口是否已由「同一解压目录、同一数据库」的本实例监听
    health_preferred = fetch_health(host, preferred_port)
    if is_same_instance_health(health_preferred):
        url = f"http://{host}:{preferred_port}"
        print(f"[INFO] 当前目录实例已在端口 {preferred_port} 运行：{url}")
        if not args.no_browser:
            _open_browser_url(url)
            print(f"[OK] 已为您打开浏览器：{url}")
        return 0

    # 3. 检查数据目录与初始化空库（不自动加载演示数据）
    writable, write_detail = _check_writable(DATA_DIR)
    if not writable:
        print(f"[FAIL] 数据目录不可写：{write_detail}")
        print("       请勿将程序解压到 C:\\Program Files 或只读目录，建议放到 D:\\单招线索雷达 或桌面。")
        return 1
    db.init_db()

    # 4. 端口冲突检测与自动避让（其他目录的同款程序也按端口占用处理，严格防串库）
    target_port = preferred_port
    if health_preferred is not None or is_port_in_use(host, target_port):
        alt_port = find_available_port(host, preferred_port + 1, span=30)
        if alt_port is None:
            print(f"[FAIL] 端口 {preferred_port} 及后续 30 个端口均被占用，请释放端口后重试。")
            return 1
        if health_preferred is not None:
            print(f"[WARN] 端口 {preferred_port} 已被其他目录的单招线索雷达实例占用，为避免串库，自动改用独立端口 {alt_port}。")
        else:
            print(f"[WARN] 端口 {preferred_port} 已被其他程序占用，自动改用空闲端口 {alt_port}。")
        target_port = alt_port

    # 5. 后台拉起本地服务
    server_log = LOG_DIR / "server.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    env = platform_utils.subprocess_env(ROOT)
    env.setdefault("RADAR_AUTO_SEED_DEMO", "0")
    cmd = [sys.executable, "-X", "utf8", "-u", "-m", "app.server", "--host", host, "--port", str(target_port)]

    with open(server_log, "ab", buffering=0) as log_fh:
        log_fh.write(
            f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 启动本地服务：{' '.join(cmd)}\n".encode("utf-8")
        )
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            env=env,
            **platform_utils.popen_kwargs(new_group=True, hide_console=True),
        )

    # 6. 等待本目录实例的健康检查就绪
    url = f"http://{host}:{target_port}"
    print(f"[INFO] 正在启动单招线索雷达 v{__version__}（PID {proc.pid}，端口 {target_port}）…")
    deadline = time.time() + float(args.timeout)
    ready = False
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        if is_same_instance_at(host, target_port, timeout=1.0):
            ready = True
            break
        time.sleep(0.3)

    if not ready:
        print(f"[FAIL] 服务启动超时或异常退出（退出码：{proc.poll()}）。")
        print(f"       日志路径：{server_log}")
        try:
            tail = server_log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            print("------- 最近日志 -------")
            for line in tail:
                print("  " + line)
            print("------------------------")
        except Exception:
            pass
        return 1

    print("")
    print("=" * 68)
    print(f"  单招线索雷达 v{__version__} · 启动成功")
    print(f"  访问地址：{url}")
    print(f"  数据文件：{DB_PATH}")
    print(f"  服务进程：PID {proc.pid}")
    print("  停止方式：双击「4_停止系统.bat」")
    print("=" * 68)
    if not args.no_browser:
        if _open_browser_url(url):
            print(f"[OK] 已自动打开浏览器：{url}")
        else:
            print(f"[WARN] 未能自动拉起浏览器，请手动在 Chrome / Edge 中打开：{url}")
    print("")
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    pid_info = platform_utils.read_pid_file(PID_FILE)

    # 情况 A：不存在 PID 文件
    if pid_info is None:
        health = fetch_health(args.host, args.port)
        if is_same_instance_health(health):
            print(
                f"[FAIL] 检测到当前目录实例仍在 http://{args.host}:{args.port} 运行，但缺少 server.pid 无法自动校验归属。"
            )
            print("       为避免误杀其他程序，未执行强杀；请确认并手动关闭对应进程。")
            return 1
        if health is not None:
            print(f"[INFO] 端口 {args.port} 运行的是其他目录实例，当前目录服务未运行，未做任何操作。")
            return 0
        print("[INFO] 当前目录未检测到正在运行的单招线索雷达服务。")
        return 0

    pid = int(pid_info.get("pid") or 0)
    port = int(pid_info.get("port") or args.port)
    host = str(pid_info.get("host") or args.host)
    instance_id = str(pid_info.get("instance_id") or "")

    # 1. 多因子校验 PID、进程路径、命令行、项目目录、数据目录与实例归属
    proc_info = platform_utils.get_process_identity(pid)
    health = fetch_health(host, port)
    owned, reason = platform_utils.verify_process_ownership(
        pid_info, ROOT, DATA_DIR, DB_PATH, proc_info=proc_info, health_info=health
    )

    # 情况 B：PID 对应进程已不在运行
    if reason == "not_running":
        if is_same_instance_health(health):
            print(
                f"[FAIL] PID {pid} 已退出，但当前目录实例仍在 http://{host}:{port} 响应，保留 PID 文件以便排查。"
            )
            return 1
        wal_res = db.checkpoint_wal(DB_PATH, retries=3, retry_delay=0.25)
        platform_utils.remove_pid_file(PID_FILE, expected_pid=pid)
        platform_utils.clear_stop_flag(SHUTDOWN_FLAG_FILE)
        if not wal_res.get("ok") or int(wal_res.get("busy", 0)) != 0:
            print(
                f"[FAIL] 记录的进程 PID {pid} 已退出，但 SQLite WAL 安全落盘失败（{wal_res.get('error', 'busy')}）。"
            )
            print("       当前数据库可能仍被其他连接占用，请勿直接复制备份 radar.db，确认无占用后重试。")
            return 1
        print(f"[INFO] 记录的进程 PID {pid} 已退出，已清理过期 PID 文件且 SQLite WAL 已安全落盘。")
        return 0

    # 情况 C：进程存在但归属校验失败 -> 严格禁止误杀，保留 PID 文件并返回非零退出码
    if not owned:
        print(f"[FAIL] 拒绝停止 PID {pid}：归属校验未通过（{reason}）。")
        print("       为防止误杀其他 Python 程序或不同目录实例，已保留 server.pid，未终止任何进程。")
        return 1

    # 情况 D：归属校验通过 -> 优先通知活跃采集任务与服务优雅关闭，确保 SQLite WAL 安全落盘
    if DB_PATH.exists():
        try:
            with db.session() as conn:
                rows = conn.execute(
                    "SELECT id FROM tasks WHERE status IN ('queued', 'running', 'stopping', 'waiting_verification') "
                    "AND finished_at IS NULL"
                ).fetchall()
                for row in rows:
                    platform_utils.write_stop_flag(platform_utils.stop_flag_path(LOG_DIR, int(row["id"])))
            if rows:
                print(f"[INFO] 已向 {len(rows)} 个运行中的采集任务发送优雅停止信号…")
        except sqlite3.Error:
            pass

    print(f"[INFO] 已验证实例归属（PID {pid}，端口 {port}），正在优雅停止服务并刷盘 SQLite WAL…")
    platform_utils.write_server_shutdown_flag(SHUTDOWN_FLAG_FILE, pid=pid, instance_id=instance_id)
    if not platform_utils.is_windows():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

    graceful_deadline = time.time() + float(args.graceful_timeout)
    while time.time() < graceful_deadline and _is_pid_running(pid):
        time.sleep(0.2)

    # 若优雅退出超时，强制停止前必须重新获取健康检查并严格复核五项归属字段，无法确认时禁止强杀
    if _is_pid_running(pid):
        fresh_proc = platform_utils.get_process_identity(pid)
        fresh_health = fetch_health(host, port, timeout=1.5)
        still_owned, recheck_reason = platform_utils.verify_process_ownership(
            pid_info,
            ROOT,
            DATA_DIR,
            DB_PATH,
            proc_info=fresh_proc,
            health_info=fresh_health,
            require_health=True,
        )
        if recheck_reason != "not_running":
            if not still_owned:
                platform_utils.clear_stop_flag(SHUTDOWN_FLAG_FILE)
                print(
                    f"[FAIL] 强制停止前重新校验健康检查与实例归属未通过（{recheck_reason}），禁止强杀，已保留 server.pid。"
                )
                return 1
            print(f"[WARN] 优雅停止超时，已通过实时健康检查与归属复核，正在终止服务进程树（PID {pid}）…")
            platform_utils.terminate_process_tree(pid=pid, timeout=3.0)
            kill_deadline = time.time() + 3.0
            while time.time() < kill_deadline and _is_pid_running(pid):
                time.sleep(0.2)

    # 最终核验：进程仍存活则视为停止失败，必须保留 PID 文件并返回非零退出码
    if _is_pid_running(pid):
        platform_utils.clear_stop_flag(SHUTDOWN_FLAG_FILE)
        print(f"[FAIL] 服务进程 PID {pid} 停止失败（进程仍在运行），已保留 server.pid。")
        return 1

    # 进程确认已退出后，执行带有限重试的 WAL 检查点；若 busy!=0 或异常不得报告落盘成功并返回非零
    wal_res = db.checkpoint_wal(DB_PATH, retries=3, retry_delay=0.25)
    platform_utils.clear_stop_flag(SHUTDOWN_FLAG_FILE)
    platform_utils.remove_pid_file(PID_FILE, expected_pid=pid, expected_instance_id=instance_id)
    for flag in LOG_DIR.glob("stop-task-*.flag"):
        platform_utils.clear_stop_flag(flag)

    if not wal_res.get("ok") or int(wal_res.get("busy", 0)) != 0:
        print(
            f"[FAIL] 服务进程 PID {pid}（端口 {port}）已退出，但 SQLite WAL 安全落盘失败："
            f"{wal_res.get('error', 'WAL 处于占用状态')}。"
        )
        print("       请勿直接复制备份 radar.db，确认无其他连接占用数据库后再次运行停止或检查脚本。")
        return 1

    print(f"[OK] 服务进程 PID {pid}（端口 {port}）已安全停止，SQLite WAL 已安全落盘。")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    from collector.douyin_collector import login_helper
    return int(login_helper(wait_close=bool(args.wait_close)))


def main() -> int:
    parser = argparse.ArgumentParser(description="单招线索雷达 · 跨平台/Windows 运维助手")
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="首次安装与空库初始化检查")
    p_setup.add_argument("--host", default="127.0.0.1")
    p_setup.add_argument("--port", type=int, default=int(os.environ.get("RADAR_PORT", "8765")))

    p_doctor = sub.add_parser("doctor", help="环境体检")
    p_doctor.add_argument("--host", default="127.0.0.1")
    p_doctor.add_argument("--port", type=int, default=int(os.environ.get("RADAR_PORT", "8765")))
    p_doctor.add_argument("--json", action="store_true")

    p_start = sub.add_parser("start", help="检测端口、后台启动服务并打开浏览器")
    p_start.add_argument("--host", default="127.0.0.1")
    p_start.add_argument("--port", type=int, default=int(os.environ.get("RADAR_PORT", "8765")))
    p_start.add_argument("--timeout", type=float, default=15.0)
    p_start.add_argument("--no-browser", action="store_true")

    p_stop = sub.add_parser("stop", help="校验归属后优雅停止本地服务")
    p_stop.add_argument("--host", default="127.0.0.1")
    p_stop.add_argument("--port", type=int, default=int(os.environ.get("RADAR_PORT", "8765")))
    p_stop.add_argument("--graceful-timeout", type=float, default=6.0)

    p_login = sub.add_parser("login", help="打开 Chrome/Edge 扫码登录抖音")
    p_login.add_argument("--wait-close", action="store_true")

    args = parser.parse_args()
    if args.command == "setup":
        return cmd_setup(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    if args.command == "start":
        return cmd_start(args)
    if args.command == "stop":
        return cmd_stop(args)
    if args.command == "login":
        return cmd_login(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
