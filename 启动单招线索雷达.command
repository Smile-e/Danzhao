#!/bin/bash
# 单招线索雷达 · macOS 双击启动器
cd "$(dirname "$0")" || exit 1

PORT="${RADAR_PORT:-8765}"
URL="http://127.0.0.1:${PORT}"

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="python3"
fi

open_page() {
  if [ "${RADAR_NO_OPEN:-0}" != "1" ]; then
    open "$URL"
  fi
}

# 已经在运行：直接打开控制台
if curl -fsS "${URL}/api/health" >/dev/null 2>&1; then
  echo "单招线索雷达已经在运行：${URL}"
  open_page
  exit 0
fi

mkdir -p data
echo "正在启动单招线索雷达…"
nohup "$PY" -m app.server --port "$PORT" </dev/null > data/server.log 2>&1 &
SERVER_PID=$!
echo "$SERVER_PID" > data/server.pid

for _ in $(seq 1 30); do
  if curl -fsS "${URL}/api/health" >/dev/null 2>&1; then
    echo "启动成功：${URL}"
    open_page
    exit 0
  fi
  sleep 0.5
done

echo "启动失败，最近的日志如下："
tail -n 20 data/server.log 2>/dev/null || true
echo "可以把这段日志发给助手排查。"
open_page
exit 1
