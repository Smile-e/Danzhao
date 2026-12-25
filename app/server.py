from __future__ import annotations

import argparse
import json
import mimetypes
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import __version__, db, platform_utils, service  # noqa: E402
from app.config import APP_NAME, DATA_DIR, LOG_DIR, PID_FILE, PROFILE_DIR, SHUTDOWN_FLAG_FILE, WEB_DIR, XHS_PROFILE_DIR  # noqa: E402
from app.demo import seed_demo  # noqa: E402

STATIC_MIME_TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}


class TaskManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: Dict[int, Tuple[subprocess.Popen, Any]] = {}
        self._login_process: Optional[subprocess.Popen] = None
        self._xhs_login_process: Optional[subprocess.Popen] = None
        self._lookup_process: Optional[subprocess.Popen] = None
        self._lookup_info: Optional[Dict[str, Any]] = None
        self._last_lookup: Optional[Dict[str, Any]] = None
        self._batch_process: Optional[subprocess.Popen] = None
        self._batch_info: Optional[Dict[str, Any]] = None

    def is_login_open(self) -> bool:
        with self._lock:
            return self._login_process is not None and self._login_process.poll() is None

    def is_xhs_login_open(self) -> bool:
        with self._lock:
            return self._xhs_login_process is not None and self._xhs_login_process.poll() is None

    def is_lookup_open(self) -> bool:
        with self._lock:
            return self._lookup_process is not None and self._lookup_process.poll() is None

    def active_lookup(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._lookup_process is None or self._lookup_process.poll() is not None:
                return None
            return dict(self._lookup_info) if self._lookup_info else None

    def last_lookup(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return dict(self._last_lookup) if self._last_lookup else None

    def is_batch_active(self) -> bool:
        with self._lock:
            return self._batch_process is not None and self._batch_process.poll() is None

    def active_batch(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._batch_process is None or self._batch_process.poll() is not None:
                return None
            return dict(self._batch_info) if self._batch_info else None

    @staticmethod
    def _batch_control_file(job_id: int) -> Path:
        return LOG_DIR / f"identity-batch-{int(job_id)}.control"

    def _write_batch_control(self, job_id: int, signal_text: str) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._batch_control_file(job_id).write_text(signal_text, encoding="utf-8")

    @staticmethod
    def _clear_batch_control(job_id: int) -> None:
        try:
            TaskManager._batch_control_file(job_id).unlink()
        except OSError:
            pass

    def _check_login_closed(self, mode: str, task_platform: str = "douyin") -> None:
        # 与 launch_login 共用锁。在提交 queued 状态之前完成检查，禁止登录、单条补全和采集抢占同一配置目录。
        if mode != "real":
            return
        if task_platform == "xiaohongshu":
            if self._xhs_login_process is not None and self._xhs_login_process.poll() is None:
                raise service.ServiceError(
                    "小红书登录窗口仍在使用中。请完成登录并关闭雷达弹出的小红书登录窗口，稍后再试。"
                )
            return
        if self._login_process is not None and self._login_process.poll() is None:
            raise service.ServiceError(
                "抖音登录窗口仍在使用中。请完成登录并关闭雷达弹出的所有登录窗口，稍后再试。无需退出日常浏览器。"
            )
        if self._lookup_process is not None and self._lookup_process.poll() is None:
            lid = (self._lookup_info or {}).get("lead_id", "")
            raise service.ServiceError(
                f"正在按需补全线索 #{lid} 的公开抖音号，请等待该单条查询完成后再试。"
            )
        if self._batch_process is not None and self._batch_process.poll() is None:
            jid = (self._batch_info or {}).get("job_id", "")
            raise service.ServiceError(
                f"正在批量补全公开抖音号（任务 #{jid}），请先暂停或等待结束后再试。"
            )

    def reserve_task(self, payload: Dict[str, Any], retry_from: Optional[int] = None) -> Dict[str, Any]:
        with self._lock, db.session() as conn:
            if retry_from is not None:
                task = service.create_retry_task(conn, retry_from)
            else:
                task = service.create_task(conn, payload)
            task_platform = str((task.get("config") or {}).get("platform") or "douyin").strip().lower()
            self._check_login_closed(task["mode"], task_platform)
            return task

    @staticmethod
    def _find_active_real_task(
        conn: Any,
        target_platform: str,
        exclude_task_id: Optional[int] = None,
    ) -> Optional[int]:
        sql = (
            "SELECT id, config_json FROM tasks WHERE mode = 'real' AND ("
            "status IN ('queued', 'running', 'stopping') "
            "OR (status = 'waiting_verification' AND finished_at IS NULL)"
            ")"
        )
        params: List[Any] = []
        if exclude_task_id is not None:
            sql += " AND id != ?"
            params.append(int(exclude_task_id))
        sql += " ORDER BY id DESC"
        for row in conn.execute(sql, params).fetchall():
            cfg = json.loads(row["config_json"] or "{}")
            if str(cfg.get("platform") or "douyin").strip().lower() == target_platform:
                return int(row["id"])
        return None

    def launch_login(self, target_platform: str = "douyin", edition: Optional[str] = None) -> Dict[str, Any]:
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        plat = str(target_platform or "douyin").strip().lower()
        if plat not in service.VALID_PLATFORMS:
            raise service.ServiceError("无效的登录平台")
        with self._lock:
            if plat == "xiaohongshu":
                if self._xhs_login_process is not None and self._xhs_login_process.poll() is None:
                    raise service.ServiceError("小红书登录窗口已打开，请在弹出的 Chrome 中完成登录")
                with db.session() as conn:
                    active_xhs_id = self._find_active_real_task(conn, "xiaohongshu")
                    if active_xhs_id is not None:
                        raise service.ServiceError(f"小红书采集任务 #{active_xhs_id} 正在使用浏览器，请等待结束后再登录")
                    if edition in service.VALID_XHS_EDITIONS:
                        db.update_settings(conn, {"xhs_site_edition": edition})
                    eff_edition = edition if edition in service.VALID_XHS_EDITIONS else str(db.get_settings(conn).get("xhs_site_edition") or "cn")
                env = platform_utils.subprocess_env(ROOT)
                log_path = LOG_DIR / "login-xhs.log"
                log_file = open(log_path, "ab", buffering=0)
                cmd = [sys.executable, "-X", "utf8", "-u", "-m", "collector.xhs_collector", "--login", "--wait-close", "--edition", eff_edition]
                try:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT, env=env,
                        **platform_utils.popen_kwargs(new_group=True, hide_console=True),
                    )
                except Exception:
                    log_file.close()
                    raise service.ServiceError("无法启动小红书 Chrome 登录窗口")
                self._xhs_login_process = proc

                def _watch_xhs_login(p: subprocess.Popen, fh: Any) -> None:
                    p.wait()
                    with self._lock:
                        if self._xhs_login_process is p:
                            self._xhs_login_process = None
                    try:
                        fh.close()
                    except Exception:
                        pass

                threading.Thread(target=_watch_xhs_login, args=(proc, log_file), daemon=True).start()
                ed_label = "海外版 rednote.com" if eff_edition == "global" else "大陆版 xiaohongshu.com"
                return {"ok": True, "pid": proc.pid, "platform": "xiaohongshu", "edition": eff_edition, "message": f"已打开小红书 Chrome 登录窗口（{ed_label}），扫码登录后直接关闭该窗口即可保存"}

            if self._login_process is not None and self._login_process.poll() is None:
                raise service.ServiceError("抖音登录窗口已打开，请在弹出的 Chrome 中完成登录")
            if self._lookup_process is not None and self._lookup_process.poll() is None:
                lid = (self._lookup_info or {}).get("lead_id", "")
                raise service.ServiceError(f"正在按需补全线索 #{lid} 的公开抖音号，请等待完成后再打开登录窗口")
            if self._batch_process is not None and self._batch_process.poll() is None:
                jid = (self._batch_info or {}).get("job_id", "")
                raise service.ServiceError(f"正在批量补全公开抖音号（任务 #{jid}），请先暂停或等待结束后再打开登录窗口")
            with db.session() as conn:
                active_dy_id = self._find_active_real_task(conn, "douyin")
                if active_dy_id is not None:
                    raise service.ServiceError(f"抖音真实采集任务 #{active_dy_id} 正在使用浏览器，请等待结束后再登录")
            env = platform_utils.subprocess_env(ROOT)
            log_path = LOG_DIR / "login.log"
            log_file = open(log_path, "ab", buffering=0)
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-X", "utf8", "-u", "-m", "collector.douyin_collector", "--login", "--wait-close"],
                    cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT, env=env,
                    **platform_utils.popen_kwargs(new_group=True, hide_console=True),
                )
            except Exception:
                log_file.close()
                raise service.ServiceError("无法启动 Chrome 登录窗口")
            self._login_process = proc

            def _watch_login(p: subprocess.Popen, fh: Any) -> None:
                p.wait()
                with self._lock:
                    if self._login_process is p:
                        self._login_process = None
                try:
                    fh.close()
                except Exception:
                    pass

            threading.Thread(target=_watch_login, args=(proc, log_file), daemon=True).start()
        return {"ok": True, "pid": proc.pid, "platform": "douyin", "message": "已打开 Chrome 登录窗口，扫码登录后直接关闭该窗口即可保存"}

    def launch(self, task_id: int) -> Dict[str, Any]:
        with self._lock:
            existing = self._processes.get(task_id)
            if existing and existing[0].poll() is None:
                raise service.ServiceError("任务正在运行")
            with db.session() as conn:
                task = service.get_task(conn, task_id)
                task_platform = str((task.get("config") or {}).get("platform") or "douyin").strip().lower()
                self._check_login_closed(task["mode"], task_platform)
                if service.is_task_active(task) and task["status"] != "queued":
                    raise service.ServiceError("任务当前状态不可启动")
                log_path = LOG_DIR / f"task-{task_id}.log"
                with open(log_path, "a", encoding="utf-8") as handle:
                    handle.write(
                        f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 准备启动任务 #{task_id} · {task['name']}\n"
                    )
                service.update_task(
                    conn, task_id, status="queued", log_path=str(log_path), started=True,
                    stats={**task.get("stats", {}), "progress": 0, "message": "任务已进入队列"},
                    error="", failure_reason="",
                )
            platform_utils.clear_stop_flag(platform_utils.stop_flag_path(LOG_DIR, task_id))
            env = platform_utils.subprocess_env(ROOT)
            log_file = open(log_path, "ab", buffering=0)
            try:
                process = subprocess.Popen(
                    [sys.executable, "-X", "utf8", "-u", "-m", "app.worker", "--task-id", str(task_id)],
                    cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT, env=env,
                    **platform_utils.popen_kwargs(new_group=True, hide_console=True),
                )
            except Exception:
                log_file.close()
                with db.session() as conn:
                    service.update_task(
                        conn, task_id, status="failed", finished=True, error="无法启动采集进程"
                    )
                raise
            self._processes[task_id] = (process, log_file)
            with db.session() as conn:
                service.update_task(conn, task_id, pid=process.pid)
            threading.Thread(target=self._wait, args=(task_id, process), daemon=True).start()
        return {"ok": True, "task_id": task_id, "pid": process.pid}

    def _wait(self, task_id: int, process: subprocess.Popen) -> None:
        code = process.wait()
        with self._lock:
            entry = self._processes.get(task_id)
            if entry and entry[0] is process:
                self._processes.pop(task_id, None)
                try:
                    entry[1].close()
                except Exception:
                    pass
        try:
            with db.session() as conn:
                task = service.get_task(conn, task_id)
                if task["status"] == "stopping":
                    service.update_task(
                        conn, task_id, status="stopped", finished=True,
                        failure_reason="用户手动停止任务",
                        stats={**task.get("stats", {}), "message": "任务已停止"},
                    )
                elif service.is_task_active(task):
                    error = f"采集进程异常退出（退出码 {code}），请查看运行日志"
                    service.update_task(
                        conn, task_id, status="failed", finished=True, error=error, failure_reason=error,
                        stats={**task.get("stats", {}), "message": error},
                    )
        except Exception:
            traceback.print_exc()
        # P1-09B：采集结束后，如开启自动补全开关则入队并启动批量补全（此时采集浏览器已退出）
        try:
            self._maybe_enqueue_auto_identity_batch(task_id)
        except Exception:
            traceback.print_exc()

    def stop(self, task_id: int) -> Dict[str, Any]:
        with db.session() as conn:
            task = service.get_task(conn, task_id)
            if not service.is_task_active(task):
                return {"ok": True, "task_id": task_id, "status": task["status"]}
            service.update_task(
                conn, task_id, status="stopping",
                stats={**task.get("stats", {}), "message": "正在停止任务…"},
            )
            pid = task.get("pid")
        stop_path = platform_utils.stop_flag_path(LOG_DIR, task_id)
        platform_utils.write_stop_flag(stop_path)
        with self._lock:
            entry = self._processes.get(task_id)
            process = entry[0] if entry else None
        platform_utils.terminate_process_tree(process, pid=pid, timeout=4.0)
        platform_utils.clear_stop_flag(stop_path)
        time.sleep(0.4)
        with db.session() as conn:
            current = service.get_task(conn, task_id)
            if service.is_task_active(current):
                service.update_task(
                    conn, task_id, status="stopped", finished=True,
                    failure_reason="用户手动停止任务",
                    stats={**current.get("stats", {}), "message": "任务已停止"},
                )
            current = service.get_task(conn, task_id)
        return {"ok": True, "task_id": task_id, "status": current["status"]}

    def restart(self, task_id: int) -> Dict[str, Any]:
        """重新运行已有任务：重置统计并启动新进程。"""
        with self._lock, db.session() as conn:
            task = service.get_task(conn, task_id)
            task_platform = str((task.get("config") or {}).get("platform") or "douyin").strip().lower()
            self._check_login_closed(task["mode"], task_platform)
            if service.is_task_active(task):
                raise service.ServiceError("任务仍在运行，请先停止")
            if task["mode"] == "real":
                active_real_id = self._find_active_real_task(conn, task_platform, exclude_task_id=task_id)
                if active_real_id is not None:
                    plat_label = service.PLATFORM_LABELS.get(task_platform, task_platform)
                    raise service.ServiceError(
                        f"已有{plat_label}真实采集任务 #{active_real_id} 正在运行，请等待它结束后再重跑"
                    )
            service.update_task(
                conn, task_id, status="queued", finished=False,
                stats={"progress": 0, "search_hits": 0, "scanned_videos": 0,
                       "videos_attempted": 0, "videos_succeeded": 0, "videos_failed": 0,
                       "comments_seen": 0,
                       "new_leads": 0, "updated_leads": 0, "new_evidence": 0,
                       "skipped": 0, "filtered_region": 0, "skipped_videos_region": 0,
                       "skipped_videos_dup": 0, "replies_expanded": 0, "errors": 0,
                       "message": "重新进入队列"},
                error="", failure_reason="", failed_items=[], started=True,
            )
            conn.execute(
                "UPDATE tasks SET finished_at = NULL, started_at = ?, error = NULL, failure_reason = '' WHERE id = ?",
                (db.now_iso(), task_id),
            )
        return self.launch(task_id)

    def launch_identity_lookup(self, lead_id: int) -> Dict[str, Any]:
        """按需发起单条线索的公开抖音号查询（互斥占用专用浏览器配置目录，绝不批量访问）。"""
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        with self._lock:
            self._check_login_closed("real", "douyin")
            with db.session() as conn:
                active_real_id = self._find_active_real_task(conn, "douyin")
                if active_real_id is not None:
                    raise service.ServiceError(f"抖音真实采集任务 #{active_real_id} 正在使用浏览器，请等待结束后再补全")
                target = service.mark_identity_lookup_pending(conn, lead_id)
                lookup_version = int(target.get("lookup_version") or 0)
                lead_snapshot = service.get_lead(conn, lead_id)
            env = platform_utils.subprocess_env(ROOT)
            log_path = LOG_DIR / f"identity-lookup-{lead_id}.log"
            log_file = open(log_path, "ab", buffering=0)
            try:
                proc = subprocess.Popen(
                    [
                        sys.executable, "-X", "utf8", "-u", "-m", "collector.douyin_collector",
                        "--lookup-lead-id", str(lead_id),
                        "--expected-version", str(lookup_version),
                    ],
                    cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT, env=env,
                    **platform_utils.popen_kwargs(new_group=True, hide_console=True),
                )
            except Exception:
                log_file.close()
                with db.session() as conn:
                    res = service.apply_identity_lookup_result(
                        conn, lead_id, error="无法启动单条补全进程", expected_version=lookup_version,
                    )
                with self._lock:
                    self._last_lookup = {
                        "lead_id": int(lead_id), "version": lookup_version,
                        "ok": False, "result": str(res.get("result") or "failed"),
                        "douyin_id": "", "error": str(res.get("error") or "无法启动单条补全进程"),
                        "finished_at": db.now_iso(),
                    }
                raise service.ServiceError("无法启动单条补全进程")
            with db.session() as conn:
                service.set_identity_lookup_pid(conn, lead_id, proc.pid, lookup_version)
            self._lookup_process = proc
            info = {
                "lead_id": int(lead_id),
                "nickname": target["nickname"],
                "pid": proc.pid,
                "version": lookup_version,
                "status": "pending",
                "started_at": db.now_iso(),
                "message": "正在打开该用户主页查询公开抖音号…",
            }
            self._lookup_info = info

            def _watch_lookup(p: subprocess.Popen, fh: Any, target_id: int, expected_ver: int) -> None:
                code = p.wait()
                try:
                    fh.close()
                except Exception:
                    pass
                final_outcome: Dict[str, Any] = {
                    "lead_id": target_id, "version": expected_ver,
                    "ok": False, "result": "failed", "douyin_id": "",
                    "error": "", "finished_at": db.now_iso(),
                }
                try:
                    with db.session() as conn:
                        row = conn.execute(
                            "SELECT douyin_id, douyin_id_status, douyin_id_source, douyin_id_lookup_result, "
                            "douyin_id_error, douyin_id_version FROM leads WHERE id = ?",
                            (target_id,),
                        ).fetchone()
                        if row:
                            cur_ver = int(row["douyin_id_version"] or 0)
                            cur_status = str(row["douyin_id_status"] or "")
                            cur_res = str(row["douyin_id_lookup_result"] or "")
                            cur_did = str(row["douyin_id"] or "")
                            if cur_status == "pending" and cur_ver == expected_ver:
                                err_msg = f"补全进程异常退出（退出码 {code}），请查看 logs/identity-lookup-{target_id}.log"
                                service.apply_identity_lookup_result(
                                    conn, target_id, error=err_msg,
                                    expected_version=expected_ver, result_code="interrupted",
                                )
                                final_outcome.update({
                                    "ok": False, "result": "interrupted",
                                    "douyin_id": cur_did, "error": err_msg,
                                })
                            elif cur_ver != expected_ver and cur_res != "ok" and cur_res != "failed":
                                final_outcome.update({
                                    "ok": False, "result": "stale",
                                    "douyin_id": cur_did,
                                    "error": "检测到更新的人工修改或补全请求，本次结果已丢弃",
                                })
                            elif cur_res == "ok":
                                final_outcome.update({
                                    "ok": True, "result": "ok",
                                    "douyin_id": cur_did, "error": "",
                                })
                            elif cur_res in ("failed", "interrupted"):
                                final_outcome.update({
                                    "ok": False, "result": cur_res,
                                    "douyin_id": cur_did,
                                    "error": str(row["douyin_id_error"] or "未获取到公开抖音号"),
                                })
                            else:
                                final_outcome.update({
                                    "ok": False, "result": "stale",
                                    "douyin_id": cur_did,
                                    "error": "补全结果未生效或被新操作覆盖",
                                })
                except Exception:
                    traceback.print_exc()
                with self._lock:
                    self._last_lookup = final_outcome
                    if self._lookup_process is p:
                        self._lookup_process = None
                        self._lookup_info = None

            threading.Thread(
                target=_watch_lookup, args=(proc, log_file, int(lead_id), lookup_version), daemon=True
            ).start()
        return {"ok": True, "lead": lead_snapshot, "lookup": dict(info)}

    def _maybe_enqueue_auto_identity_batch(self, task_id: int) -> Optional[Dict[str, Any]]:
        """采集任务结束后检查自动补全开关，满足条件则自动创建并启动批量补全任务（仅限抖音采集任务）。"""
        job_id: Optional[int] = None
        with db.session() as conn:
            task = service.get_task(conn, task_id)
            task_platform = str((task.get("config") or {}).get("platform") or "douyin").strip().lower()
            if task_platform != "douyin" or task["mode"] != "real" or task["status"] not in ("completed", "partial_success"):
                return None
            job = service.create_auto_identity_batch_job(conn, source_task_id=task_id)
            if not job:
                return None
            job_id = int(job["id"])
        try:
            return self.launch_identity_batch(job_id)
        except Exception as exc:
            with db.session() as conn:
                service.finalize_identity_batch_pause(conn, job_id, reason="browser_error", message=str(exc))
            return None

    def create_identity_batch(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """创建并启动批量公开抖音号补全任务（与抖音采集任务、登录窗口、单条补全严格互斥）。"""
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        with self._lock:
            self._check_login_closed("real", "douyin")
            with db.session() as conn:
                active_real_id = self._find_active_real_task(conn, "douyin")
                if active_real_id is not None:
                    raise service.ServiceError(f"抖音真实采集任务 #{active_real_id} 正在使用浏览器，请等待结束后再批量补全")
                active_job = service.get_active_identity_batch_job(conn)
                if active_job:
                    raise service.ServiceError(f"已有批量补全任务 #{active_job['id']} 正在进行，请先暂停或等待结束")
                job = service.create_identity_batch_job(conn, payload, mode="manual")
                job_id = int(job["id"])
        try:
            return self.launch_identity_batch(job_id)
        except Exception as exc:
            with db.session() as conn:
                service.finalize_identity_batch_pause(conn, job_id, reason="browser_error", message=str(exc))
            raise

    def launch_identity_batch(self, job_id: int) -> Dict[str, Any]:
        """启动批量补全后台进程（复用单一浏览器会话，不逐条启动 Chrome）。"""
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        job_id = int(job_id)
        with self._lock:
            self._check_login_closed("real", "douyin")
            with db.session() as conn:
                conn.execute("BEGIN IMMEDIATE")  # 子进程须在父进程登记 PID 后才能领取任务
                job = service.get_identity_batch_job(conn, job_id, include_items=False)
                if job["status"] not in ("queued",):
                    raise service.ServiceError(f"批量补全任务 #{job_id} 当前状态为「{job['status_label']}」，不能启动")
                active_job = service.get_active_identity_batch_job(conn)
                if active_job and int(active_job["id"]) != job_id:
                    raise service.ServiceError(f"已有批量补全任务 #{active_job['id']} 正在进行，请勿重复启动")
                active_real_id = self._find_active_real_task(conn, "douyin")
                if active_real_id is not None:
                    raise service.ServiceError(f"抖音真实采集任务 #{active_real_id} 正在使用浏览器，请等待结束后再批量补全")
                now_ts = db.now_iso()
                log_path = LOG_DIR / f"identity-batch-{job_id}.log"
                log_file = open(log_path, "ab", buffering=0)
                env = platform_utils.subprocess_env(ROOT)
                self._clear_batch_control(job_id)
                try:
                    proc = subprocess.Popen(
                        [
                            sys.executable, "-X", "utf8", "-u", "-m", "collector.douyin_collector",
                            "--identity-batch", "--job-id", str(job_id),
                        ],
                        cwd=str(ROOT), stdout=log_file, stderr=subprocess.STDOUT, env=env,
                        **platform_utils.popen_kwargs(new_group=True, hide_console=True),
                    )
                except Exception:
                    log_file.close()
                    service.finalize_identity_batch_pause(conn, job_id, reason="browser_error", message="无法启动批量补全进程")
                    raise service.ServiceError("无法启动批量补全进程")
                conn.execute(
                    "UPDATE identity_batch_jobs SET status = 'running', pid = ?, "
                    "started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END, "
                    "updated_at = ?, message = '正在启动批量补全…' WHERE id = ?",
                    (proc.pid, now_ts, now_ts, job_id),
                )
                self._batch_process = proc
                self._batch_info = {"job_id": job_id, "pid": proc.pid, "started_at": now_ts}
                log_path_str = str(log_path)
                threading.Thread(
                    target=self._watch_batch,
                    args=(proc, log_file, job_id, log_path_str),
                    daemon=True,
                ).start()
                job_data = service.get_identity_batch_job(conn, job_id)
        return {"ok": True, "job": job_data}

    def _watch_batch(self, proc: subprocess.Popen, log_file: Any, job_id: int, log_path: str) -> None:
        code = proc.wait()
        try:
            log_file.close()
        except Exception:
            pass
        try:
            self._finish_batch_process(proc, job_id, code, log_path)
        except Exception:
            traceback.print_exc()

    def _finish_batch_process(self, proc: subprocess.Popen, job_id: int, code: int, log_path: str = "") -> Dict[str, Any]:
        """观察线程和暂停/停止请求可能同时收尾。仅当前进程能收尾一次。"""
        with self._lock, db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            job = service.get_identity_batch_job(conn, job_id, include_items=False)
            if self._batch_process is not proc:
                return job
            self._batch_process = None
            self._batch_info = None
            if job["pid"] not in (None, proc.pid):
                return job
            self._clear_batch_control(job_id)
            if job["pid"] != proc.pid:
                return job  # 已正常收尾或已经重新排队
            if job["status"] == "stopping":
                return service.finalize_identity_batch_stop(conn, job_id)
            if job["status"] == "pausing":
                return service.finalize_identity_batch_pause(conn, job_id, reason="user")
            if job["status"] == "running":
                return service.finalize_identity_batch_pause(
                    conn, job_id, reason="interrupted",
                    message=f"批量补全进程异常退出（退出码 {code}），已保留断点。日志 {log_path}",
                )
            return job

    def _wait_batch_control(self, proc: subprocess.Popen, job_id: int) -> Dict[str, Any]:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.15)
        if proc.poll() is None:
            with self._lock:
                if self._batch_process is proc:
                    platform_utils.terminate_process_tree(proc, pid=proc.pid, timeout=3.0)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and proc.poll() is None:
                time.sleep(0.1)
        code = proc.poll()
        if code is None:
            raise service.ServiceError("批量补全进程尚未退出，请稍后刷新任务状态")
        return self._finish_batch_process(proc, job_id, code)

    def pause_identity_batch(self, job_id: int) -> Dict[str, Any]:
        job_id = int(job_id)
        proc: Optional[subprocess.Popen] = None
        with self._lock:
            if self._batch_process is not None and self._batch_process.poll() is None:
                running_job_id = int((self._batch_info or {}).get("job_id") or 0)
                if running_job_id != job_id:
                    raise service.ServiceError(
                        f"批量补全任务 #{job_id} 与当前运行任务不一致（当前运行 #{running_job_id}），禁止操作其他任务进程"
                    )
                proc = self._batch_process
                self._write_batch_control(job_id, "pause")
                with db.session() as conn:
                    conn.execute(
                        "UPDATE identity_batch_jobs SET status = 'pausing', message = '正在暂停，等待当前线索收尾并释放浏览器…', updated_at = ? "
                        "WHERE id = ? AND status IN ('queued', 'running')",
                        (db.now_iso(), job_id),
                    )
            else:
                with db.session() as conn:
                    job = service.get_identity_batch_job(conn, job_id, include_items=False)
                    status = job["status"]
                    if status in ("paused", "stopped", "completed", "interrupted"):
                        return {"ok": True, "job": job}
                    if status == "pausing":
                        job = service.finalize_identity_batch_pause(conn, job_id, reason="user")
                    elif status == "stopping":
                        job = service.finalize_identity_batch_stop(conn, job_id)
                    else:
                        job = service.finalize_identity_batch_pause(conn, job_id, reason="user")
                    return {"ok": True, "job": job}
        if proc is not None:
            job = self._wait_batch_control(proc, job_id)
        return {"ok": True, "job": job}

    def stop_identity_batch(self, job_id: int) -> Dict[str, Any]:
        job_id = int(job_id)
        proc: Optional[subprocess.Popen] = None
        with self._lock:
            if self._batch_process is not None and self._batch_process.poll() is None:
                running_job_id = int((self._batch_info or {}).get("job_id") or 0)
                if running_job_id != job_id:
                    raise service.ServiceError(
                        f"批量补全任务 #{job_id} 与当前运行任务不一致（当前运行 #{running_job_id}），禁止操作其他任务进程"
                    )
                proc = self._batch_process
                self._write_batch_control(job_id, "stop")
                with db.session() as conn:
                    conn.execute(
                        "UPDATE identity_batch_jobs SET status = 'stopping', message = '正在停止并保存断点…', updated_at = ? "
                        "WHERE id = ? AND status IN ('queued', 'running', 'pausing', 'paused')",
                        (db.now_iso(), job_id),
                    )
            else:
                with db.session() as conn:
                    job = service.get_identity_batch_job(conn, job_id, include_items=False)
                    if job["status"] == "stopped":
                        return {"ok": True, "job": job}
                    if job["status"] in ("completed",):
                        raise service.ServiceError("批量补全任务已完成，无需停止")
                    job = service.finalize_identity_batch_stop(conn, job_id)
                    return {"ok": True, "job": job}
        if proc is not None:
            job = self._wait_batch_control(proc, job_id)
        return {"ok": True, "job": job}

    def resume_identity_batch(self, job_id: int) -> Dict[str, Any]:
        job_id = int(job_id)
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        with self._lock:
            self._check_login_closed("real", "douyin")
            with db.session() as conn:
                active_real_id = self._find_active_real_task(conn, "douyin")
                if active_real_id is not None:
                    raise service.ServiceError(f"抖音真实采集任务 #{active_real_id} 正在使用浏览器，请等待结束后再继续批量补全")
                service.resume_identity_batch_job(conn, job_id)
        try:
            return self.launch_identity_batch(job_id)
        except Exception as exc:
            with db.session() as conn:
                service.finalize_identity_batch_pause(conn, job_id, reason="browser_error", message=str(exc))
            raise

    def retry_failed_identity_batch(self, job_id: int) -> Dict[str, Any]:
        job_id = int(job_id)
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        with self._lock:
            self._check_login_closed("real", "douyin")
            with db.session() as conn:
                active_real_id = self._find_active_real_task(conn, "douyin")
                if active_real_id is not None:
                    raise service.ServiceError(f"抖音真实采集任务 #{active_real_id} 正在使用浏览器，请等待结束后再重试失败项")
                service.retry_failed_identity_batch_job(conn, job_id)
        try:
            return self.launch_identity_batch(job_id)
        except Exception as exc:
            with db.session() as conn:
                service.finalize_identity_batch_pause(conn, job_id, reason="browser_error", message=str(exc))
            raise

    def shutdown(self) -> None:
        with self._lock:
            entries = list(self._processes.items())
            login_proc = self._login_process
            xhs_login_proc = self._xhs_login_process
            lookup_proc = self._lookup_process
            batch_proc = self._batch_process
            batch_job_id = (self._batch_info or {}).get("job_id")
        for task_id, (process, log_file) in entries:
            stop_path = platform_utils.stop_flag_path(LOG_DIR, task_id)
            platform_utils.write_stop_flag(stop_path)
            if process.poll() is None:
                platform_utils.terminate_process_tree(process, timeout=2.0)
            platform_utils.clear_stop_flag(stop_path)
            try:
                log_file.close()
            except Exception:
                pass
        if login_proc is not None and login_proc.poll() is None:
            platform_utils.terminate_process_tree(login_proc, timeout=1.5)
        if xhs_login_proc is not None and xhs_login_proc.poll() is None:
            platform_utils.terminate_process_tree(xhs_login_proc, timeout=1.5)
        if lookup_proc is not None and lookup_proc.poll() is None:
            platform_utils.terminate_process_tree(lookup_proc, timeout=1.5)
        if batch_proc is not None and batch_proc.poll() is None:
            if batch_job_id:
                # 尽量通知批量进程优雅退出，超时后终止，避免占用 Chrome 配置目录
                try:
                    self._write_batch_control(int(batch_job_id), "stop")
                except Exception:
                    pass
                deadline = time.time() + 2.0
                while time.time() < deadline and batch_proc.poll() is None:
                    time.sleep(0.1)
            if batch_proc.poll() is None:
                platform_utils.terminate_process_tree(batch_proc, timeout=1.5)
            if batch_job_id:
                self._clear_batch_control(int(batch_job_id))
        try:
            with db.session() as conn:
                service.recover_interrupted_batches(conn)
                service.recover_interrupted_identity_lookups(conn)
        except Exception:
            pass


class RadarServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: Tuple[str, int], instance_id: Optional[str] = None) -> None:
        super().__init__(address, RadarHandler)
        self.task_manager = TaskManager()
        self.bound_port = address[1]
        self.instance_id = instance_id or uuid.uuid4().hex
        self.pid = os.getpid()
        self.root_dir = ROOT.resolve()
        self.data_dir = DATA_DIR.resolve()
        self.db_path = db.DB_PATH.resolve()


class RadarHandler(BaseHTTPRequestHandler):
    server_version = f"DanZhaoRadar/{__version__}"

    @property
    def manager(self) -> TaskManager:
        return self.server.task_manager  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        if "/api/" in (args[0] if args else ""):
            sys.stdout.write(f"[{datetime.now().strftime('%H:%M:%S')}] {fmt % args}\n")
            sys.stdout.flush()

    def _allowed_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        return parsed.hostname in ("127.0.0.1", "localhost", "::1")

    def _send(self, status: int, body: bytes, content_type: str, headers: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"ok": False, "error": message}, status)

    def _read_raw_body(self, max_bytes: int) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise service.ServiceError("无效的请求长度")
        if length <= 0:
            return b""
        if length > max_bytes:
            raise service.ServiceError(f"上传内容过大（上限 {max_bytes // (1024 * 1024)} MB）")
        return self.rfile.read(length)

    def _read_json(self, max_bytes: int = 8 * 1024 * 1024) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise service.ServiceError("无效的请求长度")
        if length <= 0:
            return {}
        if length > max_bytes:
            raise service.ServiceError(f"请求内容过大（上限 {max_bytes // (1024 * 1024)} MB）")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise service.ServiceError("请求体不是有效的 JSON")
        if not isinstance(payload, dict):
            raise service.ServiceError("请求体必须是 JSON 对象")
        return payload

    def _query(self) -> Dict[str, str]:
        parsed = parse_qs(urlparse(self.path).query, keep_blank_values=False)
        return {key: values[-1] for key, values in parsed.items() if values}

    def _int_param(self, query: Dict[str, str], key: str, default: Optional[int] = None) -> Optional[int]:
        value = query.get(key)
        if value in (None, ""):
            return default
        try:
            return int(value)
        except ValueError:
            raise service.ServiceError(f"参数 {key} 必须是整数")

    def _dispatch(self, method: str) -> None:
        if not self._allowed_origin():
            self._error("仅允许本机来源访问", HTTPStatus.FORBIDDEN)
            return
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if not path.startswith("/api/"):
            if method in ("GET", "HEAD"):
                self._serve_static(path)
            else:
                self._error("接口不存在", HTTPStatus.NOT_FOUND)
            return
        try:
            query = self._query()
            ctype = (self.headers.get("Content-Type") or "").lower()
            is_binary_upload = (
                method == "POST"
                and path in ("/api/system/restore", "/api/leads/backfill/preview", "/api/leads/backfill/apply")
                and ("application/octet-stream" in ctype or "application/x-sqlite3" in ctype or "spreadsheetml" in ctype)
            )
            if is_binary_upload:
                max_sz = 64 * 1024 * 1024 if path == "/api/system/restore" else 16 * 1024 * 1024
                payload = {"_raw_bytes": self._read_raw_body(max_sz)}
            elif method in ("POST", "PATCH", "PUT"):
                max_json = 90 * 1024 * 1024 if path == "/api/system/restore" else (
                    24 * 1024 * 1024 if path.startswith("/api/leads/backfill/") else 8 * 1024 * 1024
                )
                payload = self._read_json(max_bytes=max_json)
            else:
                payload = {}
            self._route_api(method, path, query, payload)
        except service.ServiceError as exc:
            self._error(str(exc), HTTPStatus.BAD_REQUEST)
        except BrokenPipeError:
            pass
        except Exception as exc:
            traceback.print_exc()
            self._error(f"服务内部错误：{exc}", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _route_api(self, method: str, path: str, query: Dict[str, str], payload: Dict[str, Any]) -> None:
        if method == "GET" and path == "/api/health":
            with db.session() as conn:
                base = service.health(conn)
            self._json({
                **base,
                "version": __version__,
                "pid": getattr(self.server, "pid", os.getpid()),
                "instance_id": getattr(self.server, "instance_id", ""),
                "root_dir": str(getattr(self.server, "root_dir", ROOT.resolve())),
                "data_dir": str(getattr(self.server, "data_dir", DATA_DIR.resolve())),
                "db_path": str(getattr(self.server, "db_path", db.DB_PATH.resolve())),
            })
            return
        if method == "GET" and path == "/api/system":
            import importlib.util
            cookies_path = platform_utils.find_chrome_cookies(PROFILE_DIR)
            xhs_cookies_path = platform_utils.find_chrome_cookies(XHS_PROFILE_DIR)
            browser_info = platform_utils.detect_browser()
            profile_updated = ""
            if cookies_path is not None:
                try:
                    profile_updated = datetime.fromtimestamp(cookies_path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                except OSError:
                    profile_updated = ""
            xhs_profile_updated = ""
            if xhs_cookies_path is not None:
                try:
                    xhs_profile_updated = datetime.fromtimestamp(xhs_cookies_path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                except OSError:
                    xhs_profile_updated = ""
            with db.session() as conn:
                xhs_ed = str(db.get_settings(conn).get("xhs_site_edition") or "cn")
            self._json({
                "ok": True,
                "version": __version__,
                "python": platform.python_version(),
                "platform": platform.system(),
                "playwright_installed": importlib.util.find_spec("playwright") is not None,
                "browser_found": bool(browser_info.get("found")),
                "browser_name": browser_info.get("browser_name") or "",
                "chrome_profile_exists": PROFILE_DIR.exists(),
                "chrome_cookies_exists": cookies_path is not None,
                "chrome_profile_updated_at": profile_updated,
                "login_window_open": self.manager.is_login_open(),
                "xhs_profile_exists": XHS_PROFILE_DIR.exists(),
                "xhs_cookies_exists": xhs_cookies_path is not None,
                "xhs_profile_updated_at": xhs_profile_updated,
                "xhs_login_window_open": self.manager.is_xhs_login_open(),
                "xhs_site_edition": xhs_ed,
                "identity_lookup_open": self.manager.is_lookup_open(),
                "identity_batch_active": self.manager.is_batch_active(),
                "data_dir": str(DATA_DIR),
                "db_path": str(db.DB_PATH),
            })
            return
        if method == "GET" and path == "/api/system/backup":
            from . import ops_features
            raw_bytes, meta = ops_features.create_sqlite_backup_bytes(db.DB_PATH)
            ts = datetime.now().strftime("%Y%m%d_%H%M")
            ascii_name = f"danzhao_full_backup_{ts}.db"
            utf8_name = f"单招线索雷达_全库备份_{ts}.db"
            headers = {
                "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(utf8_name)}",
                "Cache-Control": "no-store",
                "X-Backup-Integrity": str(meta.get("integrity", "ok")),
            }
            self._send(200, raw_bytes, "application/x-sqlite3", headers)
            return
        if method == "POST" and path == "/api/system/restore":
            import base64
            from . import ops_features
            raw_bytes = payload.get("_raw_bytes")
            if raw_bytes is None:
                b64 = payload.get("backup_base64")
                if not isinstance(b64, str) or not b64.strip():
                    raise service.ServiceError("请上传 SQLite (.db) 全库备份文件")
                try:
                    raw_bytes = base64.b64decode(b64.split(",", 1)[-1], validate=False)
                except Exception:
                    raise service.ServiceError("备份文件解码失败")
            is_preview = (
                query.get("preview") in ("1", "true")
                or service._truthy(payload.get("preview"))
            )
            if is_preview:
                result = ops_features.inspect_sqlite_backup_bytes(raw_bytes, db.DB_PATH)
                self._json(result)
                return
            if self.manager.is_batch_active():
                raise service.ServiceError("当前有批量补全任务正在运行，请先停止后再恢复全库")
            with db.session() as conn:
                running_real = conn.execute(
                    "SELECT id FROM tasks WHERE mode = 'real' AND status IN ('queued', 'running', 'stopping', 'waiting_verification') LIMIT 1"
                ).fetchone()
                if running_real:
                    raise service.ServiceError(f"当前有采集任务 #{running_real['id']} 正在运行，请先停止后再恢复全库")
            result = ops_features.restore_sqlite_backup_bytes(raw_bytes, db.DB_PATH)
            self._json(result)
            return
        if method == "POST" and path == "/api/system/login":
            self._json(
                self.manager.launch_login(
                    target_platform=str(payload.get("platform") or "douyin"),
                    edition=payload.get("edition"),
                )
            )
            return
        if method == "GET" and path == "/api/overview":
            blind = query.get("blind") in ("1", "true")
            with db.session() as conn:
                self._json({"ok": True, **service.overview(conn, blind=blind)})
            return
        if method == "GET" and path == "/api/analytics/conversion":
            blind = query.get("blind") in ("1", "true")
            with db.session() as conn:
                self._json({"ok": True, **service.conversion_rankings(conn, blind=blind)})
            return
        if method == "GET" and path == "/api/leads/export/preview":
            filters = self._lead_query(query, for_export=True)
            with db.session() as conn:
                result = service.preview_leads_export(conn, **filters)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path in ("/api/leads/backfill/preview", "/api/leads/backfill/apply"):
            import base64
            from . import ops_features
            raw_bytes = payload.get("_raw_bytes")
            csv_text = payload.get("csv_text") if isinstance(payload.get("csv_text"), str) else None
            filename = str(payload.get("filename") or query.get("filename") or "")
            if raw_bytes is None and csv_text is None:
                b64 = payload.get("content_base64")
                if isinstance(b64, str) and b64.strip():
                    try:
                        raw_bytes = base64.b64decode(b64.split(",", 1)[-1], validate=False)
                    except Exception:
                        raise service.ServiceError("上传文件内容解码失败")
            note_mode = str(payload.get("note_mode") or query.get("note_mode") or "append").strip().lower()
            if "skip_nickname_mismatch" in payload:
                skip_mismatch = bool(payload.get("skip_nickname_mismatch"))
            elif "skip_nickname_mismatch" in query:
                skip_mismatch = service._truthy(query.get("skip_nickname_mismatch"))
            else:
                skip_mismatch = True
            with db.session() as conn:
                if path.endswith("/preview"):
                    res = ops_features.preview_backfill_leads(
                        conn,
                        filename=filename,
                        raw_bytes=raw_bytes,
                        csv_text=csv_text,
                        note_mode=note_mode,
                        skip_nickname_mismatch=skip_mismatch,
                    )
                    res.pop("_internal_items", None)
                else:
                    res = ops_features.apply_backfill_leads(
                        conn,
                        filename=filename,
                        raw_bytes=raw_bytes,
                        csv_text=csv_text,
                        note_mode=note_mode,
                        skip_nickname_mismatch=skip_mismatch,
                    )
            self._json(res)
            return
        if method == "GET" and path == "/api/leads/export":
            filters = self._lead_query(query, for_export=True)
            with db.session() as conn:
                csv_text = service.export_leads_csv(conn, **filters)
            ascii_name, utf8_name = self._export_filenames(filters, "csv")
            headers = {
                "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(utf8_name)}",
                "Cache-Control": "no-store",
            }
            self._send(200, csv_text.encode("utf-8"), "text/csv; charset=utf-8", headers)
            return
        if method == "GET" and path == "/api/leads/export.xlsx":
            filters = self._lead_query(query, for_export=True)
            with db.session() as conn:
                workbook = service.export_leads_xlsx(conn, **filters)
            ascii_name, utf8_name = self._export_filenames(filters, "xlsx")
            headers = {
                "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(utf8_name)}",
                "Cache-Control": "no-store",
            }
            self._send(
                200, workbook,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers,
            )
            return
        if method == "GET" and path == "/api/leads/trash":
            filters = self._lead_query(query)
            filters["deleted"] = "1"
            filters["sort"] = query.get("sort") or "deleted_at"
            with db.session() as conn:
                self._json({"ok": True, **service.list_leads(conn, **filters)})
            return
        if method == "GET" and path == "/api/leads":
            filters = self._lead_query(query)
            with db.session() as conn:
                self._json({"ok": True, **service.list_leads(conn, **filters)})
            return
        if method == "GET" and path == "/api/identity/progress":
            scope = "all" if query.get("scope") == "all" else "current"
            limit = self._int_param(query, "failed_limit", 20) or 20
            blind = query.get("blind") in ("1", "true")
            with db.session() as conn:
                data = service.identity_progress(conn, scope=scope, failed_limit=limit, blind=blind)
                batch_meta = service.list_identity_batch_jobs(conn, limit=1, blind=blind)
                batch_overview = batch_meta.get("active_job") or batch_meta.get("latest_job")
            active = self.manager.active_lookup()
            stale_pending = int(data["summary"].get("pending", 0)) if active is None else 0
            self._json({
                "ok": True, **data,
                "active_lookup": active,
                "last_lookup": self.manager.last_lookup(),
                "stale_pending_count": stale_pending,
                "batch": batch_overview,
                "batch_process_active": self.manager.is_batch_active(),
            })
            return
        if method == "GET" and path == "/api/identity/batch":
            blind = query.get("blind") in ("1", "true")
            with db.session() as conn:
                limit = self._int_param(query, "limit", 10) or 10
                data = service.list_identity_batch_jobs(conn, limit=limit, blind=blind)
                job_id_raw = str(query.get("job_id") or "").strip()
                detail = None
                if job_id_raw.isdigit():
                    detail = service.get_identity_batch_job(conn, int(job_id_raw), blind=blind)
                elif data.get("active_job"):
                    detail = service.get_identity_batch_job(conn, int(data["active_job"]["id"]), blind=blind)
                elif data.get("resumable_job") and (
                    int(data["resumable_job"]["summary"].get("pending", 0))
                    + int(data["resumable_job"]["summary"].get("running", 0))
                    + int(data["resumable_job"]["summary"].get("captcha", 0))
                    + int(data["resumable_job"]["summary"].get("login_expired", 0))
                ) > 0:
                    detail = service.get_identity_batch_job(conn, int(data["resumable_job"]["id"]), blind=blind)
                elif data.get("latest_job"):
                    detail = service.get_identity_batch_job(conn, int(data["latest_job"]["id"]), blind=blind)
            self._json({
                "ok": True, **data,
                "job": detail,
                "process_active": self.manager.is_batch_active(),
                "active_process": self.manager.active_batch(),
            })
            return
        if method == "POST" and path == "/api/identity/batch/preview":
            blind = query.get("blind") in ("1", "true") or service._truthy(payload.get("blind"))
            with db.session() as conn:
                preview = service.preview_identity_batch(conn, payload, blind=blind)
            self._json({"ok": True, **preview})
            return
        if method == "POST" and path == "/api/identity/batch":
            blind = query.get("blind") in ("1", "true") or service._truthy(payload.get("blind"))
            if blind:
                payload = {**payload, "blind": True}
            result = self.manager.create_identity_batch(payload)
            if blind:
                if isinstance(result.get("job"), dict):
                    result = {**result, "job": service.mask_identity_batch_payload(result["job"])}
            self._json(result, HTTPStatus.ACCEPTED)
            return
        match = re.fullmatch(r"/api/identity/batch/(\d+)/(pause|resume|stop|retry)", path)
        if match and method == "POST":
            job_id = int(match.group(1))
            action = match.group(2)
            blind = query.get("blind") in ("1", "true") or service._truthy(payload.get("blind"))
            if action == "pause":
                result = self.manager.pause_identity_batch(job_id)
            elif action == "resume":
                result = self.manager.resume_identity_batch(job_id)
            elif action == "stop":
                result = self.manager.stop_identity_batch(job_id)
            else:
                result = self.manager.retry_failed_identity_batch(job_id)
            if blind and isinstance(result.get("job"), dict):
                result = {**result, "job": service.mask_identity_batch_payload(result["job"])}
            self._json(result)
            return
        if method == "POST" and path == "/api/identity/recover":
            if self.manager.is_lookup_open() or self.manager.is_batch_active():
                raise service.ServiceError("当前有正在执行的补全任务，请等待结束后再恢复失效记录")
            with db.session() as conn:
                recovered = service.recover_interrupted_identity_lookups(conn)
            self._json({"ok": True, "recovered": recovered})
            return
        match = re.fullmatch(r"/api/leads/(\d+)/identity/lookup", path)
        if match and method == "POST":
            lead_id = int(match.group(1))
            result = self.manager.launch_identity_lookup(lead_id)
            if query.get("blind") in ("1", "true"):
                with db.session() as conn:
                    result["lead"] = service.get_lead(conn, lead_id, blind=True)
            self._json(result, HTTPStatus.ACCEPTED)
            return
        match = re.fullmatch(r"/api/leads/(\d+)/identity", path)
        if match:
            lead_id = int(match.group(1))
            if method == "GET":
                with db.session() as conn:
                    self._json({"ok": True, "identity": service.get_lead_identity(conn, lead_id)})
                return
            if method in ("PATCH", "PUT", "POST"):
                with db.session() as conn:
                    result = service.update_lead_identity(
                        conn, lead_id, payload, blind=query.get("blind"),
                    )
                self._json({"ok": True, **result})
                return
        match = re.fullmatch(r"/api/leads/(\d+)/annotation", path)
        if match:
            lead_id = int(match.group(1))
            if method == "GET":
                with db.session() as conn:
                    self._json({"ok": True, "annotation": service.get_annotation(conn, lead_id)})
                return
            if method in ("PUT", "PATCH"):
                with db.session() as conn:
                    annotation = service.set_annotation(conn, lead_id, payload)
                self._json({"ok": True, "annotation": annotation})
                return
            if method == "DELETE":
                with db.session() as conn:
                    deleted = service.delete_annotation(conn, lead_id)
                self._json({"ok": True, "deleted": deleted})
                return
        if method == "GET" and path == "/api/annotations/evaluation":
            with db.session() as conn:
                self._json({"ok": True, **service.annotation_evaluation(conn, blind=query.get("blind"))})
            return
        if method in ("GET", "POST") and path == "/api/annotations/sample":
            source: Dict[str, Any] = dict(query) if method == "GET" else payload
            grade = source.get("grade")
            limit = source.get("limit", 10)
            if isinstance(limit, str) and limit.strip() == "":
                limit = 10
            try:
                limit = int(limit)
            except (TypeError, ValueError):
                raise service.ServiceError("参数 limit 必须是整数")
            with db.session() as conn:
                result = service.sample_annotations(
                    conn, grade=grade, limit=limit, seed=source.get("seed"),
                    only_unannotated=source.get("only_unannotated"), blind=source.get("blind"),
                )
            self._json({"ok": True, **result})
            return
        # P1-08 评分体系重构：规则版本管理、一键回退、文本沙盒试算与新旧并行对比
        if method == "GET" and path == "/api/scoring/versions":
            with db.session() as conn:
                self._json({"ok": True, **service.list_scoring_versions(conn)})
            return
        if method == "POST" and path == "/api/scoring/versions":
            with db.session() as conn:
                result = service.create_scoring_version(conn, payload)
            self._json({"ok": True, **result})
            return
        match = re.fullmatch(r"/api/scoring/versions/(\d+)/(?:rollback|activate)", path)
        if match and method == "POST":
            version_id = int(match.group(1))
            with db.session() as conn:
                if service._truthy(payload.get("apply_to_leads")):
                    result = service.apply_scoring_version(conn, version_id)
                else:
                    result = service.rollback_scoring_version(conn, version_id)
            self._json({"ok": True, **result})
            return
        match = re.fullmatch(r"/api/scoring/versions/(\d+)/apply", path)
        if match and method == "POST":
            version_id = int(match.group(1))
            with db.session() as conn:
                result = service.apply_scoring_version(conn, version_id)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/scoring/apply":
            target = payload.get("version_id") or payload.get("version_code") or "v4.0-school"
            with db.session() as conn:
                result = service.apply_scoring_version(conn, target)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/scoring/rollback-legacy":
            with db.session() as conn:
                if service._truthy(payload.get("apply_to_leads")):
                    result = service.apply_scoring_version(conn, "v3-legacy")
                else:
                    result = service.rollback_scoring_version(conn, "v3-legacy")
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/scoring/evaluate-text":
            with db.session() as conn:
                result = service.evaluate_scoring_text(conn, payload)
            self._json({"ok": True, **result})
            return
        if method == "GET" and path == "/api/scoring/compare":
            with db.session() as conn:
                result = service.compare_scoring(
                    conn,
                    version_id=query.get("version_id") or None,
                    data_mode=query.get("data_mode") or None,
                    change_type=query.get("change_type") or None,
                    legacy_grade=query.get("legacy_grade") or None,
                    new_grade=query.get("new_grade") or None,
                    query=query.get("q") or None,
                    page=self._int_param(query, "page", 1) or 1,
                    page_size=self._int_param(query, "page_size", 20) or 20,
                    blind=query.get("blind") if query.get("blind") in ("1", "true") else None,
                )
            self._json({"ok": True, **result})
            return
        match = re.fullmatch(r"/api/leads/(\d+)/restore", path)
        if match and method == "POST":
            lead_id = int(match.group(1))
            with db.session() as conn:
                result = service.restore_leads(conn, [lead_id])
            self._json({"ok": True, **result})
            return
        match = re.fullmatch(r"/api/leads/(\d+)", path)
        if match:
            lead_id = int(match.group(1))
            if method == "GET":
                with db.session() as conn:
                    self._json({
                        "ok": True,
                        "lead": service.get_lead(
                            conn,
                            lead_id,
                            blind=query.get("blind"),
                            version_id=query.get("version_id") or None,
                        ),
                    })
                return
            if method == "PATCH":
                with db.session() as conn:
                    lead = service.update_lead(conn, lead_id, payload)
                    if query.get("blind") in ("1", "true"):
                        lead = service.get_lead(conn, lead_id, blind=True)
                self._json({"ok": True, "lead": lead})
                return
            if method == "DELETE":
                with db.session() as conn:
                    result = service.trash_leads(conn, [lead_id], reason="manual_delete")
                self._json({"ok": True, **result})
                return
        if method == "POST" and path == "/api/leads/restore":
            ids = payload.get("ids") or []
            if not isinstance(ids, list):
                raise service.ServiceError("ids 必须是列表")
            with db.session() as conn:
                result = service.restore_leads(conn, ids)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/leads/trash/purge":
            ids = payload.get("ids") or []
            if not isinstance(ids, list):
                raise service.ServiceError("ids 必须是列表")
            with db.session() as conn:
                result = service.purge_leads(conn, ids)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/leads/trash/empty":
            with db.session() as conn:
                result = service.empty_trash(conn)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/leads/bulk":
            ids = payload.get("ids") or []
            if not isinstance(ids, list):
                raise service.ServiceError("ids 必须是列表")
            with db.session() as conn:
                result = service.bulk_leads(conn, ids, str(payload.get("action") or ""), payload.get("value"))
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/leads/rescore":
            with db.session() as conn:
                rescored = service.rescore_all(conn)
            self._json({"ok": True, "rescored": rescored})
            return
        if method == "POST" and path == "/api/leads/cleanup-preview":
            include_unknown = service._truthy(payload.get("include_unknown_active"))
            with db.session() as conn:
                result = service.cleanup_expired_leads(
                    conn, dry_run=True, include_unknown_active=include_unknown
                )
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/leads/cleanup":
            include_unknown = service._truthy(payload.get("include_unknown_active"))
            with db.session() as conn:
                result = service.cleanup_expired_leads(
                    conn, dry_run=False, include_unknown_active=include_unknown
                )
            self._json({"ok": True, **result})
            return
        if method == "GET" and path == "/api/keywords":
            with db.session() as conn:
                items = service.list_keywords(conn)
                summary = service.keyword_governance_summary(conn, items)
            self._json({"ok": True, "items": items, "summary": summary})
            return
        if method == "POST" and path == "/api/keywords":
            with db.session() as conn:
                item = service.add_keyword(conn, payload.get("keyword"), payload.get("priority", 2), payload.get("notes", ""))
            self._json({"ok": True, "item": item}, 201)
            return
        if method == "POST" and path == "/api/keywords/disable-broad":
            with db.session() as conn:
                result = service.disable_broad_keywords(conn)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/keywords/apply-school-pack":
            disable_broad = True if "disable_broad" not in payload else service._truthy(payload.get("disable_broad"))
            groups = payload.get("groups") if isinstance(payload.get("groups"), list) else None
            with db.session() as conn:
                result = service.apply_school_keyword_pack(
                    conn, disable_broad=disable_broad, groups=groups,
                )
            self._json({"ok": True, **result})
            return
        if method == "GET" and path == "/api/keywords/suggestions":
            with db.session() as conn:
                items = service.keyword_suggestions(conn)
                summary = service.keyword_governance_summary(conn)
            self._json({"ok": True, "items": items, "summary": summary})
            return
        match = re.fullmatch(r"/api/keywords/(\d+)", path)
        if match:
            keyword_id = int(match.group(1))
            if method == "PATCH":
                with db.session() as conn:
                    item = service.update_keyword(conn, keyword_id, payload)
                self._json({"ok": True, "item": item})
                return
            if method == "DELETE":
                with db.session() as conn:
                    service.delete_keyword(conn, keyword_id)
                self._json({"ok": True})
                return
        if method == "GET" and path == "/api/watched-videos":
            plat_param = (query.get("platform") or "").strip().lower() or None
            with db.session() as conn:
                items = service.list_watched_videos(conn, platform=plat_param)
            self._json({"ok": True, "items": items})
            return
        if method == "POST" and path == "/api/watched-videos":
            raw_input = payload.get("urls") if "urls" in payload else payload.get("raw_input")
            with db.session() as conn:
                result = service.add_watched_videos(
                    conn,
                    raw_input,
                    label=str(payload.get("label") or ""),
                    note=str(payload.get("note") or ""),
                    platform=str(payload.get("platform") or "douyin"),
                )
            self._json({"ok": True, **result}, 201)
            return
        if method == "POST" and path == "/api/watched-videos/scan":
            with db.session() as conn:
                task_payload = service.build_watchlist_task_payload(conn, payload)
            task = self.manager.reserve_task(task_payload)
            if payload.get("auto_start", True):
                try:
                    launched = self.manager.launch(task["id"])
                except Exception:
                    with db.session() as conn:
                        service.update_task(conn, task["id"], status="failed", error="任务进程启动失败", finished=True)
                    raise
                with db.session() as conn:
                    task = service.get_task(conn, task["id"])
                self._json({"ok": True, "task": task, **launched}, 201)
            else:
                self._json({"ok": True, "task": task}, 201)
            return
        match = re.fullmatch(r"/api/watched-videos/(\d+)", path)
        if match:
            watch_id = int(match.group(1))
            if method == "PATCH":
                with db.session() as conn:
                    item = service.update_watched_video(conn, watch_id, payload)
                self._json({"ok": True, "item": item})
                return
            if method == "DELETE":
                with db.session() as conn:
                    service.delete_watched_video(conn, watch_id)
                self._json({"ok": True})
                return
        if method == "GET" and path == "/api/tasks":
            with db.session() as conn:
                self._json({"ok": True, "items": service.list_tasks(conn, 60)})
            return
        if method == "POST" and path == "/api/tasks":
            task = self.manager.reserve_task(payload)
            try:
                launched = self.manager.launch(task["id"])
            except Exception:
                with db.session() as conn:
                    service.update_task(conn, task["id"], status="failed", error="任务进程启动失败", finished=True)
                raise
            with db.session() as conn:
                task = service.get_task(conn, task["id"])
            self._json({"ok": True, "task": task, **launched}, 201)
            return
        match = re.fullmatch(r"/api/tasks/(\d+)", path)
        if match:
            task_id = int(match.group(1))
            if method == "GET":
                with db.session() as conn:
                    self._json({"ok": True, "task": service.get_task(conn, task_id)})
                return
            if method == "DELETE":
                with db.session() as conn:
                    task = service.get_task(conn, task_id)
                    if service.is_task_active(task):
                        raise service.ServiceError("请先停止运行中的任务")
                    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                try:
                    Path(task.get("log_path") or LOG_DIR / f"task-{task_id}.log").unlink(missing_ok=True)
                except OSError:
                    pass
                self._json({"ok": True})
                return
        match = re.fullmatch(r"/api/tasks/(\d+)/(stop|restart|retry-failed|log)", path)
        if match:
            task_id, action = int(match.group(1)), match.group(2)
            if action == "log" and method == "GET":
                with db.session() as conn:
                    task = service.get_task(conn, task_id)
                log_path = Path(task.get("log_path") or LOG_DIR / f"task-{task_id}.log")
                text = ""
                if log_path.exists():
                    try:
                        text = log_path.read_text(encoding="utf-8", errors="replace")[-40000:]
                    except OSError as exc:
                        text = f"日志读取失败：{exc}"
                self._json({"ok": True, "log": text, "task": task})
                return
            if action == "stop" and method == "POST":
                self._json(self.manager.stop(task_id))
                return
            if action == "restart" and method == "POST":
                self._json(self.manager.restart(task_id))
                return
            if action == "retry-failed" and method == "POST":
                retry_task = self.manager.reserve_task(payload, retry_from=task_id)
                if payload.get("auto_start", True):
                    try:
                        launched = self.manager.launch(retry_task["id"])
                    except Exception:
                        with db.session() as conn:
                            service.update_task(
                                conn, retry_task["id"], status="failed",
                                error="重试任务启动失败", failure_reason="重试任务启动失败", finished=True,
                            )
                        raise
                    with db.session() as conn:
                        retry_task = service.get_task(conn, retry_task["id"])
                    self._json({"ok": True, "task": retry_task, **launched}, 201)
                else:
                    self._json({"ok": True, "task": retry_task}, 201)
                return
        if method in ("POST", "PUT") and path in ("/api/ingest", "/api/import"):
            records = payload.get("records")
            if not isinstance(records, list):
                raise service.ServiceError("records 必须是数组")
            if len(records) > 3000:
                raise service.ServiceError("单次导入最多 3000 条记录")
            default_mode = payload.get("data_mode") if payload.get("data_mode") in service.VALID_MODES else "real"
            clean_records = []
            for record in records:
                if isinstance(record, dict):
                    copy = dict(record)
                    copy.setdefault("data_mode", default_mode)
                    clean_records.append(copy)
            task_id = payload.get("task_id")
            with db.session() as conn:
                stats = service.ingest_records(
                    conn, clean_records, task_id=int(task_id) if task_id else None
                )
            self._json({"ok": True, **stats})
            return
        if method == "POST" and path == "/api/demo/seed":
            with db.session() as conn:
                result = seed_demo(conn)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path in ("/api/demo/clear", "/api/leads/delete-demo"):
            with db.session() as conn:
                result = service.delete_demo_data(conn)
            self._json({"ok": True, **result})
            return
        if method == "GET" and path == "/api/settings":
            with db.session() as conn:
                self._json({"ok": True, "settings": db.get_settings(conn)})
            return
        if method in ("PATCH", "PUT", "POST") and path == "/api/settings":
            with db.session() as conn:
                saved = service.save_settings(conn, payload)
            self._json({"ok": True, "settings": saved})
            return
        self._error("接口不存在", HTTPStatus.NOT_FOUND)

    @staticmethod
    def _export_filenames(filters: Dict[str, Any], ext: str) -> tuple[str, str]:
        ts = datetime.now().strftime("%Y%m%d_%H%M")
        ascii_parts: list[str] = []
        utf8_parts: list[str] = ["单招线索"]
        tid = filters.get("task_id")
        if tid:
            scope = "all" if filters.get("task_scope") == "all" else "new"
            ascii_parts.append(f"task{tid}_{scope}")
            utf8_parts.append(f"任务{tid}_{'全部命中' if scope == 'all' else '仅新增'}")
        exp_status = filters.get("export_status")
        if exp_status == "unexported":
            ascii_parts.append("unexported")
            utf8_parts.append("未导出")
        elif exp_status == "exported":
            ascii_parts.append("exported")
            utf8_parts.append("已导出")
        if not ascii_parts:
            ascii_parts.append("leads")
        return f"{'_'.join(ascii_parts)}_{ts}.{ext}", f"{'_'.join(utf8_parts)}_{ts}.{ext}"

    def _lead_query(self, query: Dict[str, str], for_export: bool = False) -> Dict[str, Any]:
        blind_mode = query.get("blind") in ("1", "true")
        has_contact = query.get("has_contact")
        if has_contact not in ("1", "0"):
            has_contact = None
        data_mode = query.get("data_mode")
        if data_mode not in ("real", "demo"):
            data_mode = None
        raw_grade = query.get("grade") or ""
        valid_grades = [g.strip().upper() for g in raw_grade.split(",") if g.strip().upper() in ("S", "A", "B", "C")]
        grade_param = ",".join(dict.fromkeys(valid_grades)) if valid_grades else None
        raw_task_id = self._int_param(query, "task_id")
        task_id_param = raw_task_id if raw_task_id and raw_task_id > 0 else None
        raw_task_scope = (query.get("task_scope") or "").strip().lower()
        task_scope_param = ("all" if raw_task_scope == "all" else "new") if task_id_param else None
        raw_export_status = (query.get("export_status") or "").strip().lower()
        export_status_param = raw_export_status if raw_export_status in ("unexported", "exported") else None
        raw_school_fit = (query.get("school_fit") or "").strip().lower()
        if raw_school_fit == "recommended":
            school_fit_param: Optional[str] = "recommended"
        else:
            valid_fits = [f.strip() for f in raw_school_fit.split(",") if f.strip() in service.VALID_SCHOOL_FITS]
            school_fit_param = ",".join(dict.fromkeys(valid_fits)) if valid_fits else None
        matched_major_param = (query.get("matched_major") or "").strip() or None
        hide_mismatch_param = query.get("hide_mismatch") if query.get("hide_mismatch") in ("1", "true") else None
        raw_active_days = self._int_param(query, "active_days")
        active_days_param = raw_active_days if raw_active_days and raw_active_days > 0 else None
        raw_platform = (query.get("platform") or "").strip().lower()
        platform_param = raw_platform if raw_platform in service.VALID_PLATFORMS else None
        raw_dm_status = (query.get("dm_status") or "").strip().lower()
        dm_status_param = raw_dm_status if raw_dm_status in service.VALID_DM_STATUSES else None
        hide_dm_restricted_param = (
            query.get("hide_dm_restricted") if query.get("hide_dm_restricted") in ("1", "true") else None
        )
        filters: Dict[str, Any] = {
            "query": query.get("q") or None,
            "grade": grade_param,
            "status": query.get("status") if query.get("status") in service.VALID_STATUSES else None,
            "region": query.get("region") or None,
            "keyword": query.get("keyword") or None,
            "has_contact": has_contact,
            "data_mode": data_mode,
            "platform": platform_param,
            "dm_status": dm_status_param,
            "hide_dm_restricted": hide_dm_restricted_param,
            # 盲标下不解析自动评分筛选（即便传入非法值也忽略，不因被禁用的筛选报错）
            "min_score": None if blind_mode else self._int_param(query, "min_score"),
            "persona": query.get("persona") or None,
            "need_type": query.get("need_type") or None,
            "year_tag": query.get("year_tag") or None,
            "hide_noise": query.get("hide_noise") if query.get("hide_noise") in ("1", "true") else None,
            "hide_creator": query.get("hide_creator") if query.get("hide_creator") in ("1", "true") else None,
            "due_follow": query.get("due_follow") if query.get("due_follow") in ("1", "true") else None,
            "deleted": query.get("deleted") if query.get("deleted") in ("1", "true") else None,
            "annotation": query.get("annotation") if query.get("annotation") in ("annotated", "unannotated") else None,
            "annotation_label": (
                ",".join(keys) if (keys := service._annotation_label_keys(query.get("annotation_label"))) else None
            ),
            "douyin_id_status": (
                query.get("douyin_id_status")
                if query.get("douyin_id_status") in ("has_id", "unfetched", "missing", "pending", "resolved", "manual", "failed")
                else None
            ),
            "douyin_id": query.get("douyin_id") or None,
            "task_id": task_id_param,
            "task_scope": task_scope_param,
            "export_status": export_status_param,
            "school_fit": school_fit_param,
            "matched_major": matched_major_param,
            "hide_mismatch": hide_mismatch_param,
            "active_days": active_days_param,
            "blind": "1" if blind_mode else None,
        }
        if for_export and "mark_exported" in query:
            filters["mark_exported"] = query.get("mark_exported")
        if blind_mode:
            # 盲标下自动分级/评分/画像/本校匹配相关筛选一律忽略（列表与导出同样生效），
            # 防止通过收窄条件反推自动等级；人工标注、关键词、状态等非自动分级筛选保留。
            for key in (
                "grade", "min_score", "max_score", "persona", "need_type", "year_tag",
                "hide_noise", "hide_creator", "school_fit", "matched_major", "hide_mismatch",
            ):
                if key in filters:
                    filters[key] = None
        if not for_export:
            allowed_sorts = ("score", "last_seen", "last_active", "last_collected", "created_at", "next_follow", "deleted_at")
            filters.update({
                "sort": query.get("sort") if query.get("sort") in allowed_sorts else "score",
                "page": self._int_param(query, "page", 1) or 1,
                "page_size": self._int_param(query, "page_size", 20) or 20,
            })
        return filters

    def _serve_static(self, path: str) -> None:
        relative = "index.html" if path == "/" else path.lstrip("/")
        if relative == "favicon.ico":
            self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
            return
        candidate = (WEB_DIR / unquote(relative)).resolve()
        web_root = WEB_DIR.resolve()
        try:
            candidate.relative_to(web_root)
        except ValueError:
            self._error("禁止访问", HTTPStatus.FORBIDDEN)
            return
        if not candidate.is_file():
            self._error("页面不存在", HTTPStatus.NOT_FOUND)
            return
        content_type = (
            STATIC_MIME_TYPES.get(candidate.suffix.lower())
            or mimetypes.guess_type(str(candidate))[0]
            or "application/octet-stream"
        )
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        self._send(200, candidate.read_bytes(), content_type, {"Cache-Control": "no-store"})

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


def main() -> int:
    platform_utils.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="单招线索雷达本地服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument(
        "--seed-demo",
        action="store_true",
        help="空库首次启动时自动写入演示数据（默认不写入，保持空库）",
    )
    args = parser.parse_args()
    auto_seed_env = os.environ.get("RADAR_AUTO_SEED_DEMO", "").strip().lower() in ("1", "true", "yes")
    should_auto_seed = bool(args.seed_demo or auto_seed_env)
    db.init_db()
    with db.session() as conn:
        interrupted = service.recover_interrupted_tasks(conn)
        interrupted_lookups = service.recover_interrupted_identity_lookups(conn)
        interrupted_batches = service.recover_interrupted_batches(conn)
        total_now = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
        seeded_flag = conn.execute("SELECT value FROM settings WHERE key = 'seeded_demo_once'").fetchone()
        if should_auto_seed and total_now == 0 and seeded_flag is None:
            seed_demo(conn)
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES ('seeded_demo_once', 'true')"
            )
        refreshed = service.refresh_unclassified(conn)
        overview = service.overview(conn)
    instance_id = uuid.uuid4().hex
    try:
        server = RadarServer((args.host, args.port), instance_id=instance_id)
    except OSError as exc:
        print(f"启动失败：端口 {args.port} 无法监听（{exc}）。可换端口：--port 8766", file=sys.stderr, flush=True)
        return 1
    actual_port = server.server_address[1]
    platform_utils.clear_stop_flag(SHUTDOWN_FLAG_FILE)
    platform_utils.write_pid_file(
        PID_FILE,
        args.host,
        actual_port,
        app_name=APP_NAME,
        instance_id=instance_id,
        root_dir=ROOT,
        data_dir=DATA_DIR,
        db_path=db.DB_PATH,
        python_exe=sys.executable,
    )
    print("", flush=True)
    print(f"  单招线索雷达 v{__version__} · 本地服务已启动", flush=True)
    print(f"  控制台  http://127.0.0.1:{actual_port}", flush=True)
    print(f"  数据库  {db.DB_PATH}", flush=True)
    print(f"  当前线索：{overview['kpis']['total']} 条（真实 {overview['kpis']['real']} / 演示 {overview['kpis']['demo']}）", flush=True)
    if interrupted:
        print(f"  已恢复 {interrupted} 个因上次退出而中断的任务", flush=True)
    if refreshed:
        print(f"  已为 {refreshed} 条线索补算详细分类", flush=True)
    print("  按 Ctrl+C 停止服务", flush=True)
    print("", flush=True)

    stop_watcher = threading.Event()
    shutdown_started = threading.Event()

    def _trigger_graceful_shutdown() -> None:
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    def _shutdown(signum, frame):  # type: ignore[no-untyped-def]
        _trigger_graceful_shutdown()

    def _watch_shutdown_flag() -> None:
        while not stop_watcher.is_set():
            if platform_utils.matches_server_shutdown_flag(SHUTDOWN_FLAG_FILE, os.getpid(), instance_id):
                _trigger_graceful_shutdown()
                return
            stop_watcher.wait(0.2)

    threading.Thread(target=_watch_shutdown_flag, daemon=True).start()
    platform_utils.register_stop_signals(_shutdown)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop_watcher.set()
        server.task_manager.shutdown()
        server.server_close()
        db.checkpoint_wal(db.DB_PATH)
        platform_utils.clear_stop_flag(SHUTDOWN_FLAG_FILE)
        platform_utils.remove_pid_file(PID_FILE, expected_pid=os.getpid(), expected_instance_id=instance_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
