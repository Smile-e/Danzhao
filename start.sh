#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PORT="${RADAR_PORT:-8765}"
if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="python3"
fi

usage() {
  cat <<'EOF'
单招线索雷达 · 启动脚本

  ./start.sh                  启动本地控制台（默认 http://127.0.0.1:8765）
  ./start.sh serve --port 8800  指定端口启动
  ./start.sh login            打开独立 Chrome 窗口登录抖音（保存本地登录状态）
  ./start.sh login-xhs        打开独立 Chrome 窗口登录小红书（支持 --edition cn|global）
  ./start.sh install-collector  安装/重装真实采集依赖 Playwright
  ./start.sh test             运行自动化测试
  ./start.sh doctor           检查运行环境

也可使用环境变量 RADAR_PORT 指定默认端口。
EOF
}

COMMAND="${1:-serve}"
if [ "$#" -gt 0 ]; then shift; fi

case "$COMMAND" in
  serve|start)
    exec "$PY" -m app.server --port "$PORT" "$@"
    ;;
  login)
    exec "$PY" collector/douyin_collector.py --login
    ;;
  login-xhs)
    exec "$PY" collector/xhs_collector.py --login "$@"
    ;;
  install-collector)
    if [ ! -x ".venv/bin/python" ]; then
      python3 -m venv .venv
    fi
    export UV_CACHE_DIR="$PWD/.cache/uv"
    mkdir -p .cache
    if command -v uv >/dev/null 2>&1; then
      uv pip install --python .venv/bin/python -r collector/requirements.txt
    else
      .venv/bin/python -m pip install -r collector/requirements.txt
    fi
    ;;
  test)
    exec "$PY" -m unittest discover -s tests -v
    ;;
  doctor)
    "$PY" - <<'PY'
import importlib.util
import platform
from app import db
from app.config import DATA_DIR, PROFILE_DIR

db.init_db()
with db.session() as conn:
    total = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
print(f"Python       : {platform.python_version()}")
print(f"Playwright   : {'已安装' if importlib.util.find_spec('playwright') else '未安装（演示模式仍可用）'}")
print(f"浏览器配置   : {'已创建' if PROFILE_DIR.exists() else '尚未登录'}")
print(f"数据目录     : {DATA_DIR}")
print(f"数据库       : {db.DB_PATH}（{total} 条线索）")
PY
    ;;
  help|-h|--help)
    usage
    ;;
  *)
    usage
    exit 1
    ;;
esac
