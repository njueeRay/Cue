#!/bin/bash
# 独立命令行测试，不运行应用、播放、录音、请求权限或启动 Python。
set -euo pipefail
cd "$(dirname "$0")/.."
out=output/v08/reading
mkdir -p "$out"
tmp="$(mktemp -d "$out/tmp.XXXXXX")"
cleanup_reading_test() {
    for file in "$tmp/test" "$tmp/result.txt"; do
        if [[ -f "$file" ]]; then unlink "$file"; fi
    done
    rmdir "$tmp"
}
trap cleanup_reading_test EXIT
xcrun clang -O2 -Wall -Wextra -Werror -fmodules -fobjc-arc -mmacosx-version-min=15.0 \
    tests/reading08.m native/CueHost.m native/CueHotkey.m native/MCAudio.m \
    -framework Cocoa -framework AVFoundation -framework CoreMedia -framework AudioToolbox \
    -framework CoreAudio -framework ScreenCaptureKit -framework CoreGraphics \
    -framework UniformTypeIdentifiers -framework PDFKit -framework Carbon -larchive -o "$tmp/test"
{
    printf 'macOS %s, SDK %s, %s\n' "$(sw_vers -productVersion)" "$(xcrun --show-sdk-version)" "$(uname -m)"
    shasum -a 256 native/CueHost.m tests/reading08.m scripts/reading08.sh
    "$tmp/test"
} | tee "$tmp/result.txt"
mv "$tmp/result.txt" "$out/result.txt"
