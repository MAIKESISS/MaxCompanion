#!/bin/bash
# 卸载 macOS launchd 后台服务（不会删除你的数据）
set -euo pipefail

UID_="$(id -u)"
LAUNCH_DIR="$HOME/Library/LaunchAgents"

for label in server scheduler; do
  /bin/launchctl bootout "gui/$UID_/com.user.max.$label" 2>/dev/null || true
  rm -f "$LAUNCH_DIR/com.user.max.$label.plist"
done

echo "已卸载 Max 后台服务。项目目录与聊天数据未被删除。"
