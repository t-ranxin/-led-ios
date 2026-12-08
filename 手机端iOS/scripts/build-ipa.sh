#!/usr/bin/env bash
# 在 macOS 上生成未签名 IPA（CI 用的是同一套命令）。
# 用法：bash scripts/build-ipa.sh
set -euo pipefail

cd "$(dirname "$0")/.."

xcodebuild \
  -project LedSlave.xcodeproj \
  -target LedSlave \
  -configuration Release \
  -sdk iphoneos \
  -derivedDataPath build \
  CODE_SIGN_IDENTITY="" \
  CODE_SIGNING_REQUIRED=NO \
  CODE_SIGNING_ALLOWED=NO

APP="build/Build/Products/Release-iphoneos/LedSlave.app"
if [ ! -d "$APP" ]; then
  echo "找不到编译产物 $APP" >&2
  find build -name "*.app" -maxdepth 6 >&2 || true
  exit 1
fi

rm -rf out
mkdir -p out/Payload
cp -R "$APP" out/Payload/
(cd out && zip -qry LedSlave-unsigned.ipa Payload)

echo "已生成：out/LedSlave-unsigned.ipa"
