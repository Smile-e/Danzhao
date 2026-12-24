from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import db, platform_utils, service, stopflag  # noqa: E402
from app.config import LOG_DIR  # noqa: E402
from app.demo import demo_records  # noqa: E402


def _handle_stop(signum, frame):  # type: ignore[no-untyped-def]
    stopflag.request_stop()


platform_utils.ensure_utf8_stdio()
platform_utils.register_stop_signals(_handle_stop)


def run_demo_task(task_id: int) -> int:
    with db.session() as conn:
        task = service.get_task(conn, task_id)
        if task["status"] not in ("queued", "running"):
            return 0
        service.update_task(
            conn, task_id, status="running", pid=os.getpid(), started=True,
            stats={"progress": 1, "message": "正在加载演示样本", "comments_seen": 0,
                   "new_leads": 0, "updated_leads": 0, "new_evidence": 0, "skipped": 0,
                   "filtered_region": 0},
        )
    records = demo_records()
    total = len(records)
    cumulative = {"new_leads": 0, "updated_leads": 0, "new_evidence": 0, "skipped": 0, "filtered_region": 0}
    chunk_size = 4
    for start in range(0, total, chunk_size):
        if stopflag.is_stop_requested():
            break
        batch = records[start:start + chunk_size]
        with db.session() as conn:
            stats = service.ingest_records(conn, batch, task_id=task_id)
            for key in cumulative:
                cumulative[key] += stats[key]
            seen = min(total, start + len(batch))
            service.update_task(
                conn, task_id, status="running",
                stats={
                    "progress": min(99, int(seen / total * 100)),
                    "comments_seen": seen,
                    "scanned_videos": 6,
                    "message": f"正在分析第 {seen}/{total} 条演示评论",
                    "current_keyword": batch[0].get("keyword", ""),
                    **cumulative,
                },
            )
        time.sleep(0.35)
    with db.session() as conn:
        if stopflag.is_stop_requested():
            service.update_task(
                conn, task_id, status="stopped", finished=True,
                stats={"message": "任务已停止", **cumulative},
            )
            return 0
        service.update_task(
            conn, task_id, status="completed", finished=True,
            stats={
                "progress": 100, "scanned_videos": 6, "comments_seen": total,
                "message": "演示采集完成", "current_keyword": "", **cumulative,
            },
        )
    return 0


def main() -> int:
    platform_utils.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="单招线索雷达采集任务工作进程")
    parser.add_argument("--task-id", type=int, required=True)
    args = parser.parse_args()
    stop_path = platform_utils.stop_flag_path(LOG_DIR, args.task_id)
    stopflag.reset()
    stopflag.bind_stop_file(stop_path)
    db.init_db()
    with db.session() as conn:
        task = service.get_task(conn, args.task_id)
    try:
        if task["mode"] == "demo":
            return run_demo_task(args.task_id)
        task_platform = str((task.get("config") or {}).get("platform") or "douyin").strip().lower()
        try:
            if task_platform == "xiaohongshu":
                from collector.xhs_collector import run_task
            else:
                from collector.douyin_collector import run_task
        except ModuleNotFoundError as exc:
            label = "小红书" if task_platform == "xiaohongshu" else "抖音"
            with db.session() as conn:
                service.update_task(
                    conn, args.task_id, status="failed", finished=True,
                    error=str(exc), failure_reason=str(exc),
                )
            print(f"无法加载{label}采集器：{exc}", flush=True)
            return 1
        try:
            return int(run_task(args.task_id) or 0)
        except Exception as exc:  # 采集器内部会尽量自行更新状态，这里兜底
            with db.session() as conn:
                current = service.get_task(conn, args.task_id)
                if service.is_task_active(current):
                    service.update_task(
                        conn, args.task_id, status="failed", finished=True,
                        error=str(exc), failure_reason=str(exc),
                    )
            print(f"任务异常退出：{exc}", flush=True)
            return 1
    finally:
        platform_utils.clear_stop_flag(stop_path)
        stopflag.reset()


if __name__ == "__main__":
    raise SystemExit(main())
