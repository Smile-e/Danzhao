from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union


def is_windows() -> bool:
    return sys.platform == "win32"


def is_macos() -> bool:
    return sys.platform == "darwin"


def normalize_path(path: Union[str, Path]) -> str:
    """规范化绝对路径，兼容 macOS/Linux 与 Windows 大小写和路径分隔符差异。"""
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(os.path.normpath(resolved))


def ensure_utf8_stdio() -> None:
    """在 Windows 中文控制台/重定向日志下强制使用 UTF-8，避免 GBK 编码崩溃与日志乱码。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def popen_kwargs(new_group: bool = True, hide_console: bool = False) -> Dict[str, Any]:
    """返回跨平台子进程启动参数（macOS/Linux 保持 start_new_session，Windows 使用独立进程组）。"""
    if is_windows():
        flags = 0
        if new_group:
            flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        if hide_console:
            flags |= int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True} if new_group else {}


def subprocess_env(root: Path, base_env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """构造带 UTF-8 与项目根路径的子进程环境变量，兼容中文路径、空格与嵌入式 Python。"""
    env = dict(base_env if base_env is not None else os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    existing_pythonpath = env.get("PYTHONPATH", "")
    root_str = str(root)
    if existing_pythonpath:
        parts = existing_pythonpath.split(os.pathsep)
        if root_str not in parts:
            env["PYTHONPATH"] = root_str + os.pathsep + existing_pythonpath
    else:
        env["PYTHONPATH"] = root_str
    return env


def register_stop_signals(handler: Callable[..., Any]) -> None:
    """跨平台安全注册停止信号（Windows 下兼容 SIGBREAK，非主线程不抛异常）。"""
    sig_names = ["SIGTERM", "SIGINT"]
    if is_windows():
        sig_names.append("SIGBREAK")
    for name in sig_names:
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError, RuntimeError):
            pass


def stop_flag_path(log_dir: Path, task_id: int) -> Path:
    return Path(log_dir) / f"stop-task-{int(task_id)}.flag"


def write_stop_flag(path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    except OSError:
        pass


def clear_stop_flag(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def write_server_shutdown_flag(flag_path: Path, pid: int, instance_id: str) -> None:
    payload = {
        "pid": int(pid),
        "instance_id": str(instance_id or ""),
        "requested_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    flag_path.parent.mkdir(parents=True, exist_ok=True)
    flag_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def matches_server_shutdown_flag(flag_path: Path, pid: int, instance_id: str) -> bool:
    if not flag_path.exists():
        return False
    try:
        data = json.loads(flag_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return False
        return int(data.get("pid", 0)) == int(pid) and str(data.get("instance_id") or "") == str(instance_id)
    except Exception:
        return False


def get_process_identity(pid: int) -> Optional[Dict[str, Any]]:
    """查询指定 PID 的真实进程可执行文件路径与命令行；进程不存在时返回 None。"""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_int <= 0:
        return None

    if is_windows():
        # 优先使用 PowerShell CIM 查询精确 ExecutablePath 与 CommandLine
        ps_cmd = (
            f"$p = Get-CimInstance Win32_Process -Filter \"ProcessId={pid_int}\" "
            "| Select-Object ProcessId,ExecutablePath,CommandLine; "
            "if ($null -ne $p) { $p | ConvertTo-Json -Compress }"
        )
        for shell in ("powershell", "pwsh"):
            if not shutil.which(shell):
                continue
            try:
                proc = subprocess.run(
                    [shell, "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=6,
                    **popen_kwargs(new_group=False, hide_console=True),
                )
                out = (proc.stdout or "").strip()
                if proc.returncode == 0:
                    if not out:
                        return None
                    data = json.loads(out)
                    if isinstance(data, list) and data:
                        data = data[0]
                    if isinstance(data, dict) and int(data.get("ProcessId", 0)) == pid_int:
                        return {
                            "pid": pid_int,
                            "executable": str(data.get("ExecutablePath") or "").strip(),
                            "cmdline": str(data.get("CommandLine") or "").strip(),
                        }
            except Exception:
                continue
        # 兜底：wmic（部分精简 Windows 10 环境）
        if shutil.which("wmic"):
            try:
                proc = subprocess.run(
                    ["wmic", "process", "where", f"ProcessId={pid_int}", "get", "ExecutablePath,CommandLine", "/format:list"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=6,
                    **popen_kwargs(new_group=False, hide_console=True),
                )
                exe = ""
                cmdline = ""
                for line in (proc.stdout or "").splitlines():
                    if line.startswith("ExecutablePath="):
                        exe = line.split("=", 1)[1].strip()
                    elif line.startswith("CommandLine="):
                        cmdline = line.split("=", 1)[1].strip()
                if exe or cmdline:
                    return {"pid": pid_int, "executable": exe, "cmdline": cmdline}
                return None
            except Exception:
                return None
        return None

    # macOS / Linux：使用 ps 获取完整命令与可执行路径
    try:
        p_args = subprocess.run(
            ["ps", "-p", str(pid_int), "-o", "args="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        cmdline = (p_args.stdout or "").strip()
        if p_args.returncode != 0 or not cmdline:
            return None
        p_comm = subprocess.run(
            ["ps", "-p", str(pid_int), "-o", "comm="],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        executable = (p_comm.stdout or "").strip()
        # 优先使用 /proc/<pid>/exe（Linux）或 shlex 解析出的 argv[0]（含符号链接原路径）
        proc_exe = Path(f"/proc/{pid_int}/exe")
        if proc_exe.exists():
            try:
                executable = str(proc_exe.resolve())
            except OSError:
                pass
        elif not executable:
            try:
                tokens = shlex.split(cmdline)
                if tokens:
                    executable = tokens[0]
            except ValueError:
                executable = cmdline.split(" ", 1)[0]
        return {"pid": pid_int, "executable": executable, "cmdline": cmdline}
    except Exception:
        return None


def _exe_matches(actual_exe: str, expected_exe: str, cmdline: str = "", extra_expected: Optional[List[str]] = None) -> bool:
    """校验进程可执行文件路径是否归属预期 Python（兼容 venv 符号链接、macOS Python.app 与带空格路径）。"""
    expected_list = [expected_exe] + list(extra_expected or [])
    expected_variants = set()
    for item in expected_list:
        val = str(item or "").strip()
        if not val:
            continue
        expected_variants.add(os.path.normcase(os.path.normpath(os.path.abspath(val))))
        expected_variants.add(normalize_path(val))
    if not expected_variants:
        return False
    candidates: List[str] = []
    if actual_exe:
        candidates.append(actual_exe)
    if cmdline:
        try:
            tokens = shlex.split(cmdline, posix=not is_windows())
            if tokens:
                candidates.append(tokens[0].strip('"').strip("'"))
        except ValueError:
            pass
    for cand in candidates:
        if not cand:
            continue
        raw_norm = os.path.normcase(os.path.normpath(os.path.abspath(cand))) if os.path.isabs(cand) else ""
        res_norm = normalize_path(cand) if os.path.isabs(cand) else ""
        if raw_norm in expected_variants or res_norm in expected_variants:
            return True
    return False


def verify_process_ownership(
    pid_info: Optional[Mapping[str, Any]],
    expected_root: Union[str, Path],
    expected_data_dir: Union[str, Path],
    expected_db_path: Union[str, Path],
    proc_info: Optional[Mapping[str, Any]] = None,
    health_info: Optional[Mapping[str, Any]] = None,
    require_health: bool = False,
) -> Tuple[bool, str]:
    """多因子校验 PID 归属：PID、进程路径、命令行、项目目录/数据目录/数据库与实例 ID 必须一致。
    当 require_health=True（例如强制终止前复核）时，必须拿到可达的健康检查响应且五项归属字段全部匹配。
    """
    if not isinstance(pid_info, Mapping):
        return False, "PID 文件内容无效"
    try:
        pid = int(pid_info.get("pid") or 0)
    except (TypeError, ValueError):
        return False, "PID 格式非法"
    if pid <= 0:
        return False, "PID 数值非法"

    recorded_root = str(pid_info.get("root_dir") or "").strip()
    recorded_data = str(pid_info.get("data_dir") or "").strip()
    recorded_db = str(pid_info.get("db_path") or "").strip()
    recorded_exe = str(pid_info.get("python_exe") or "").strip()
    recorded_instance = str(pid_info.get("instance_id") or "").strip()

    if not recorded_root or not recorded_data or not recorded_db or not recorded_exe or not recorded_instance:
        return False, "PID 文件缺少进程路径、项目/数据/数据库目录或实例归属字段，拒绝盲目终止"

    if normalize_path(recorded_root) != normalize_path(expected_root):
        return False, f"项目目录不匹配（PID记录={recorded_root}，当前={expected_root}）"
    if normalize_path(recorded_data) != normalize_path(expected_data_dir):
        return False, f"数据目录不匹配（PID记录={recorded_data}，当前={expected_data_dir}）"
    if normalize_path(recorded_db) != normalize_path(expected_db_path):
        return False, f"数据库路径不匹配（PID记录={recorded_db}，当前={expected_db_path}）"

    actual = dict(proc_info) if proc_info is not None else get_process_identity(pid)
    if not actual:
        return False, "not_running"

    actual_exe = str(actual.get("executable") or "").strip()
    actual_cmd = str(actual.get("cmdline") or "").strip()
    extra_exes = [
        str(pid_info.get("process_exe") or "").strip(),
        str(pid_info.get("python_exe_resolved") or "").strip(),
    ]
    if not _exe_matches(actual_exe, recorded_exe, actual_cmd, extra_expected=extra_exes):
        return False, f"进程可执行路径不匹配（实际={actual_exe or '未知'}，预期={recorded_exe}）"
    if "app.server" not in actual_cmd:
        return False, f"进程命令行不是单招线索雷达服务（实际={actual_cmd[:120]}）"

    has_valid_health = isinstance(health_info, Mapping) and health_info.get("ok") is True
    if require_health and not has_valid_health:
        return False, "健康检查不可达或响应异常，无法确认实时实例归属，禁止强制终止"

    if has_valid_health:
        h_instance = str(health_info.get("instance_id") or "").strip()
        h_root = str(health_info.get("root_dir") or "").strip()
        h_data = str(health_info.get("data_dir") or "").strip()
        h_db = str(health_info.get("db_path") or "").strip()
        h_pid_raw = health_info.get("pid")
        try:
            h_pid = int(h_pid_raw) if h_pid_raw is not None else 0
        except (TypeError, ValueError):
            h_pid = 0

        if require_health and not (h_pid > 0 and h_instance and h_root and h_data and h_db):
            return False, "健康检查缺少 PID/instance_id/root_dir/data_dir/db_path 归属字段，禁止强制终止"

        if h_instance and h_instance != recorded_instance:
            return False, "目标端口响应的实例 ID 与当前目录不一致"
        if h_pid > 0 and h_pid != pid:
            return False, f"目标端口响应的 PID({h_pid}) 与记录 PID({pid}) 不一致"
        if h_root and normalize_path(h_root) != normalize_path(expected_root):
            return False, "目标端口响应的项目目录与当前目录不一致"
        if h_data and normalize_path(h_data) != normalize_path(expected_data_dir):
            return False, "目标端口响应的数据目录与当前目录不一致"
        if h_db and normalize_path(h_db) != normalize_path(expected_db_path):
            return False, "目标端口响应的数据库路径与当前目录不一致"

    return True, "verified"


def terminate_process_tree(
    proc: Optional[subprocess.Popen] = None,
    pid: Optional[int] = None,
    timeout: float = 4.0,
) -> None:
    """跨平台结束已校验归属的子进程（Windows 优先等待协作退出，超时后 taskkill /T /F 清理整棵进程树）。"""
    target_pid = proc.pid if proc is not None else (int(pid) if pid else None)
    if is_windows():
        if proc is not None and proc.poll() is None:
            deadline = time.time() + max(0.2, timeout)
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.15)
        still_running = (proc is not None and proc.poll() is None) or (proc is None and target_pid)
        if still_running and target_pid:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(target_pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    **popen_kwargs(new_group=False, hide_console=True),
                )
            except Exception:
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        return

    # macOS / Linux 保持原有 SIGTERM -> 等待 -> SIGKILL 语义
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
        deadline = time.time() + max(0.2, timeout)
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.15)
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
    elif target_pid:
        try:
            os.kill(int(target_pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, ValueError, OSError):
            pass


def _windows_browser_candidates(env: Mapping[str, str]) -> List[Dict[str, str]]:
    roots: List[str] = []
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        val = (env.get(key) or "").strip()
        if val and val not in roots:
            roots.append(val)
    candidates: List[Dict[str, str]] = []
    for root in roots:
        candidates.append({
            "browser_name": "Google Chrome",
            "channel": "chrome",
            "path": os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"),
        })
    which_chrome = shutil.which("chrome")
    if which_chrome:
        candidates.append({
            "browser_name": "Google Chrome",
            "channel": "chrome",
            "path": which_chrome,
        })
    for root in roots:
        candidates.append({
            "browser_name": "Microsoft Edge",
            "channel": "msedge",
            "path": os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"),
        })
    which_edge = shutil.which("msedge")
    if which_edge:
        candidates.append({
            "browser_name": "Microsoft Edge",
            "channel": "msedge",
            "path": which_edge,
        })
    return candidates


def detect_browser(
    override_path: Optional[str] = None,
    platform_name: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """检测本机可用的 Chrome / Edge，用于 Playwright 持久化浏览器启动与环境检查。"""
    plat = platform_name or sys.platform
    env_map = env if env is not None else os.environ
    custom = (override_path if override_path is not None else env_map.get("RADAR_CHROME_PATH") or "").strip()
    if custom:
        p = Path(custom).expanduser()
        if p.is_file():
            return {
                "found": True,
                "browser_name": "自定义浏览器",
                "executable_path": str(p),
                "channel": "",
            }

    if plat == "win32":
        for item in _windows_browser_candidates(env_map):
            if Path(item["path"]).is_file():
                return {
                    "found": True,
                    "browser_name": item["browser_name"],
                    "executable_path": item["path"],
                    "channel": item["channel"],
                }
        return {
            "found": False,
            "browser_name": "",
            "executable_path": "",
            "channel": "chrome",
        }

    if plat == "darwin":
        mac_candidates = [
            ("Google Chrome", "chrome", Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")),
            ("Google Chrome", "chrome", Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            ("Microsoft Edge", "msedge", Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")),
        ]
        for name, channel, path in mac_candidates:
            if path.is_file():
                return {
                    "found": True,
                    "browser_name": name,
                    "executable_path": str(path),
                    "channel": channel,
                }
        return {
            "found": False,
            "browser_name": "",
            "executable_path": "",
            "channel": "chrome",
        }

    for cmd, name, channel in (
        ("google-chrome", "Google Chrome", "chrome"),
        ("google-chrome-stable", "Google Chrome", "chrome"),
        ("chromium", "Chromium", ""),
        ("microsoft-edge", "Microsoft Edge", "msedge"),
    ):
        found = shutil.which(cmd)
        if found:
            return {
                "found": True,
                "browser_name": name,
                "executable_path": found,
                "channel": channel,
            }
    return {
        "found": False,
        "browser_name": "",
        "executable_path": "",
        "channel": "chrome",
    }


def browser_launch_kwargs(override_path: Optional[str] = None) -> Dict[str, Any]:
    """构造传给 playwright.chromium.launch_persistent_context 的浏览器定位参数。"""
    info = detect_browser(override_path=override_path)
    if is_macos() and info.get("channel") == "chrome" and not (override_path or os.environ.get("RADAR_CHROME_PATH")):
        return {"channel": "chrome"}
    if info.get("found") and info.get("executable_path"):
        return {"executable_path": info["executable_path"]}
    if info.get("channel"):
        return {"channel": info["channel"]}
    return {"channel": "chrome"}


def find_chrome_cookies(profile_dir: Path) -> Optional[Path]:
    """跨平台定位 Chrome/Edge Cookies 文件（兼容 macOS Default/Cookies 与 Windows Default/Network/Cookies）。"""
    candidates = [
        profile_dir / "Default" / "Network" / "Cookies",
        profile_dir / "Default" / "Cookies",
        profile_dir / "Network" / "Cookies",
        profile_dir / "Cookies",
    ]
    return next((p for p in candidates if p.exists()), None)


def install_hint_text() -> str:
    if is_windows():
        return "请先双击项目目录下的「1_首次安装.bat」完成环境初始化"
    return "请先在终端运行 ./start.sh install-collector"


def write_pid_file(
    pid_path: Path,
    host: str,
    port: int,
    *,
    app_name: str = "单招线索雷达",
    instance_id: str = "",
    root_dir: Optional[Union[str, Path]] = None,
    data_dir: Optional[Union[str, Path]] = None,
    db_path: Optional[Union[str, Path]] = None,
    python_exe: Optional[Union[str, Path]] = None,
) -> None:
    raw_py = os.path.abspath(str(python_exe)) if python_exe is not None else os.path.abspath(sys.executable)
    try:
        resolved_py = str(Path(raw_py).resolve())
    except OSError:
        resolved_py = raw_py
    self_proc = get_process_identity(os.getpid()) or {}
    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": int(port),
        "app": app_name,
        "instance_id": instance_id,
        "root_dir": str(Path(root_dir).resolve()) if root_dir is not None else "",
        "data_dir": str(Path(data_dir).resolve()) if data_dir is not None else "",
        "db_path": str(Path(db_path).resolve()) if db_path is not None else "",
        "python_exe": raw_py,
        "python_exe_resolved": resolved_py,
        "process_exe": str(self_proc.get("executable") or "").strip(),
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    try:
        pid_path.parent.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def read_pid_file(pid_path: Path) -> Optional[Dict[str, Any]]:
    if not pid_path.exists():
        return None
    try:
        raw = pid_path.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        if raw.isdigit():
            return {"pid": int(raw), "host": "127.0.0.1", "port": 8765}
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("pid"):
            return data
    except Exception:
        return None
    return None


def remove_pid_file(
    pid_path: Path,
    expected_pid: Optional[int] = None,
    expected_instance_id: Optional[str] = None,
) -> None:
    try:
        if expected_pid is not None or expected_instance_id is not None:
            current = read_pid_file(pid_path)
            if current:
                if expected_pid is not None and int(current.get("pid", 0)) != int(expected_pid):
                    return
                if expected_instance_id is not None and str(current.get("instance_id") or "") != str(expected_instance_id):
                    return
        pid_path.unlink(missing_ok=True)
    except OSError:
        pass
