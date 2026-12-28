#!/bin/bash
# 构建 Max.app：原生窗口外壳（Swift WKWebView）+ 复用 MaxNotifier 图标
# 用法：bash build.sh
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_DIR="$ROOT/dist/Max.app"
ICON="$ROOT/assets/AppIcon.icns"

echo "== 1. 编译 Swift 外壳 =="
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"
swiftc -O -target arm64-apple-macos12 "$SRC_DIR/MaxWindow.swift" -o "$APP_DIR/Contents/MacOS/Max"

echo "== 2. 图标与 Info.plist =="
if [ -f "$ICON" ]; then cp "$ICON" "$APP_DIR/Contents/Resources/AppIcon.icns"; fi

cat > "$APP_DIR/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Max</string>
  <key>CFBundleDisplayName</key><string>Max</string>
  <key>CFBundleIdentifier</key><string>com.max.window</string>
  <key>CFBundleExecutable</key><string>Max</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
</dict>
</plist>
PLIST

echo "== 3. ad-hoc 签名并校验 =="
codesign --force --deep --sign - "$APP_DIR"
codesign --verify --deep --strict "$APP_DIR" && echo "   签名校验通过"

echo
echo "完成：$APP_DIR"
du -sh "$APP_DIR" | cut -f1
