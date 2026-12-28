#!/bin/bash
# 安装 macOS launchd 后台服务（server 常驻 + scheduler 每分钟唤醒一次）
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
UID_="$(id -u)"
LAUNCH_DIR="$HOME/Library/LaunchAgents"
mkdir -p "$LAUNCH_DIR"

if [ ! -f "$DIR/config.json" ]; then
  cp "$DIR/config.example.json" "$DIR/config.json"
  echo "已从 config.example.json 生成 config.json，请先填入你自己的 API Key。"
fi

for label in server scheduler; do
  src="$DIR/launchd/com.user.max.$label.plist"
  dst="$LAUNCH_DIR/com.user.max.$label.plist"
  sed "s#__MAX_INSTALL_DIR__#$DIR#g" "$src" > "$dst"
  /bin/launchctl bootout "gui/$UID_/com.user.max.$label" 2>/dev/null || true
  /bin/launchctl bootstrap "gui/$UID_" "$dst"
done

echo "已安装并启动 Max 后台服务。"
echo "打开浏览器访问 http://127.0.0.1:8765/ 即可使用。"
