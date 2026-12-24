from __future__ import annotations

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("RADAR_DATA_DIR", BASE_DIR / "data")).resolve()
DB_PATH = Path(os.environ.get("RADAR_DB_PATH", DATA_DIR / "radar.db")).resolve()
LOG_DIR = DATA_DIR / "logs"
PROFILE_DIR = DATA_DIR / "chrome-profile"
XHS_PROFILE_DIR = DATA_DIR / "xhs-chrome-profile"
EXPORT_DIR = DATA_DIR / "exports"
PID_FILE = DATA_DIR / "server.pid"
SHUTDOWN_FLAG_FILE = DATA_DIR / "server.stop"
WEB_DIR = BASE_DIR / "web"
COLLECTOR_SCRIPT = BASE_DIR / "collector" / "douyin_collector.py"
XHS_COLLECTOR_SCRIPT = BASE_DIR / "collector" / "xhs_collector.py"
WORKER_SCRIPT = BASE_DIR / "app" / "worker.py"

for _directory in (DATA_DIR, LOG_DIR, EXPORT_DIR):
    _directory.mkdir(parents=True, exist_ok=True)

APP_NAME = "单招线索雷达"
PLATFORM = "douyin"
SUPPORTED_PLATFORMS = ("douyin", "xiaohongshu")
XHS_SITE_EDITIONS = {
    "cn": {"label": "大陆版", "host": "xiaohongshu.com", "origin": "https://www.xiaohongshu.com"},
    "global": {"label": "海外版", "host": "rednote.com", "origin": "https://www.rednote.com"},
}
