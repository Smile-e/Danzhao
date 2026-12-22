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
from app.config import APP_NAME, DATA_DIR, LOG_DIR, PID_FILE, PROFILE_DIR, SHUTDOWN_FLAG_FILE, WEB_DIR  # noqa: E402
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

    def is_login_open(self) -> bool:
        with self._lock:
            return self._login_process is not None and self._login_process.poll() is None

    def launch_login(self) -> Dict[str, Any]:
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            raise service.ServiceError(f"尚未安装 Playwright，{platform_utils.install_hint_text()}")
        with self._lock:
            if self._login_process is not None and self._login_process.poll() is None:
                raise service.ServiceError("抖音登录窗口已打开，请在弹出的 Chrome 中完成登录")
            with db.session() as conn:
                active_real = conn.execute(
                    "SELECT id FROM tasks WHERE mode = 'real' AND ("
                    "status IN ('queued', 'running', 'stopping') "
                    "OR (status = 'waiting_verification' AND finished_at IS NULL)"
                    ") LIMIT 1"
                ).fetchone()
                if active_real:
                    raise service.ServiceError(f"真实采集任务 #{active_real['id']} 正在使用浏览器，请等待结束后再登录")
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
                try:
                    fh.close()
                except Exception:
                    pass

            threading.Thread(target=_watch_login, args=(proc, log_file), daemon=True).start()
        return {"ok": True, "pid": proc.pid, "message": "已打开 Chrome 登录窗口，扫码登录后直接关闭该窗口即可保存"}

    def launch(self, task_id: int) -> Dict[str, Any]:
        with self._lock:
            existing = self._processes.get(task_id)
            if existing and existing[0].poll() is None:
                raise service.ServiceError("任务正在运行")
            with db.session() as conn:
                task = service.get_task(conn, task_id)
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
        with db.session() as conn:
            task = service.get_task(conn, task_id)
            if task["mode"] == "real":
                active_real = conn.execute(
                    "SELECT id FROM tasks WHERE mode = 'real' AND ("
                    "status IN ('queued', 'running', 'stopping') "
                    "OR (status = 'waiting_verification' AND finished_at IS NULL)"
                    ") AND id != ? ORDER BY id DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                if active_real:
                    raise service.ServiceError(
                        f"已有真实采集任务 #{active_real['id']} 正在运行，请等待它结束后再重跑"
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

    def shutdown(self) -> None:
        with self._lock:
            entries = list(self._processes.items())
            login_proc = self._login_process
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

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise service.ServiceError("无效的请求长度")
        if length <= 0:
            return {}
        if length > 8 * 1024 * 1024:
            raise service.ServiceError("请求内容过大（上限 8 MB）")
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
            payload = self._read_json() if method in ("POST", "PATCH", "PUT") else {}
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
            browser_info = platform_utils.detect_browser()
            profile_updated = ""
            if cookies_path is not None:
                try:
                    profile_updated = datetime.fromtimestamp(cookies_path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
                except OSError:
                    profile_updated = ""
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
                "data_dir": str(DATA_DIR),
                "db_path": str(db.DB_PATH),
            })
            return
        if method == "POST" and path == "/api/system/login":
            self._json(self.manager.launch_login())
            return
        if method == "GET" and path == "/api/overview":
            with db.session() as conn:
                self._json({"ok": True, **service.overview(conn)})
            return
        if method == "GET" and path == "/api/leads/export":
            filters = self._lead_query(query, for_export=True)
            with db.session() as conn:
                csv_text = service.export_leads_csv(conn, **filters)
            filename = f"leads_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
            headers = {
                "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote('单招线索_' + filename)}",
                "Cache-Control": "no-store",
            }
            self._send(200, csv_text.encode("utf-8"), "text/csv; charset=utf-8", headers)
            return
        if method == "GET" and path == "/api/leads/export.xlsx":
            filters = self._lead_query(query, for_export=True)
            with db.session() as conn:
                workbook = service.export_leads_xlsx(conn, **filters)
            filename = f"leads_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
            headers = {
                "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{quote('单招线索_' + filename)}",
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
                result = service.rollback_scoring_version(conn, version_id)
            self._json({"ok": True, **result})
            return
        if method == "POST" and path == "/api/scoring/rollback-legacy":
            with db.session() as conn:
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
                self._json({"ok": True, "items": service.list_keywords(conn)})
            return
        if method == "POST" and path == "/api/keywords":
            with db.session() as conn:
                item = service.add_keyword(conn, payload.get("keyword"), payload.get("priority", 2), payload.get("notes", ""))
            self._json({"ok": True, "item": item}, 201)
            return
        if method == "GET" and path == "/api/keywords/suggestions":
            with db.session() as conn:
                self._json({"ok": True, "items": service.keyword_suggestions(conn)})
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
        if method == "GET" and path == "/api/tasks":
            with db.session() as conn:
                self._json({"ok": True, "items": service.list_tasks(conn, 60)})
            return
        if method == "POST" and path == "/api/tasks":
            with db.session() as conn:
                task = service.create_task(conn, payload)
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
                with db.session() as conn:
                    task = service.get_task(conn, task_id)
                if service.is_task_active(task):
                    raise service.ServiceError("任务仍在运行，请先停止")
                self._json(self.manager.restart(task_id))
                return
            if action == "retry-failed" and method == "POST":
                with db.session() as conn:
                    retry_task = service.create_retry_task(conn, task_id)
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

    def _lead_query(self, query: Dict[str, str], for_export: bool = False) -> Dict[str, Any]:
        blind_mode = query.get("blind") in ("1", "true")
        has_contact = query.get("has_contact")
        if has_contact not in ("1", "0"):
            has_contact = None
        data_mode = query.get("data_mode")
        if data_mode not in ("real", "demo"):
            data_mode = None
        raw_grade = query.get("grade") or ""
        valid_grades = [g.strip().upper() for g in raw_grade.split(",") if g.strip().upper() in ("A", "B", "C")]
        grade_param = ",".join(dict.fromkeys(valid_grades)) if valid_grades else None
        filters: Dict[str, Any] = {
            "query": query.get("q") or None,
            "grade": grade_param,
            "status": query.get("status") if query.get("status") in service.VALID_STATUSES else None,
            "region": query.get("region") or None,
            "keyword": query.get("keyword") or None,
            "has_contact": has_contact,
            "data_mode": data_mode,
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
        }
        if blind_mode:
            # 盲标下自动分级/评分/画像相关筛选一律忽略（列表与导出同样生效），
            # 防止通过收窄条件反推自动等级；人工标注、关键词、状态等非自动分级筛选保留。
            for key in ("grade", "min_score", "max_score", "persona", "need_type", "year_tag", "hide_noise", "hide_creator"):
                if key in filters:
                    filters[key] = None
        if not for_export:
            allowed_sorts = ("score", "last_seen", "last_active", "last_collected", "created_at", "next_follow", "deleted_at")
            filters.update({
                "sort": query.get("sort") if query.get("sort") in allowed_sorts else "score",
                "page": self._int_param(query, "page", 1) or 1,
                "page_size": self._int_param(query, "page_size", 20) or 20,
                "blind": query.get("blind") if query.get("blind") in ("1", "true") else None,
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
