#!/bin/bash
# 不安装 launchd 的临时启动方式：前台运行 server + scheduler（Ctrl+C 停止）
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"

if [ ! -f config.json ]; then
  cp config.example.json config.json
  echo "已从 config.example.json 生成 config.json，请先填入你自己的 API Key。"
fi

trap 'kill 0' EXIT

/usr/bin/python3 server.py &
SERVER_PID=$!
echo "Max 后端已启动：http://127.0.0.1:8765/"

while true; do
  /usr/bin/python3 scheduler.py || true
  sleep 60
done
