#!/bin/bash
# Apple Silicon / macOS 15+. Run the SDK's macOS release target and link our AppKit host.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
mode="${1:-app}"
read -r version buildNumber < <(awk -F '[ +]+' '/^version: /{print $2, $3;exit}' client/pubspec.yaml)
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$buildNumber" =~ ^[0-9]+$ ]]
case "$mode" in
    app) target=lib/main.dart; flags=(); dest=build/Cue-$version.app; identity=local.meetingcue.desktop.flutter ;;
    qa) target=tool/integration.dart; flags=(-DCUE_QA); dest=build/Cue-$version-QA.app; identity=local.meetingcue.qa.flutter ;;
    *) echo 'usage: scripts/build_flutter06.sh [app|qa]' >&2; exit 2 ;;
esac
export CI=true FLUTTER_SUPPRESS_ANALYTICS=true
if [[ -x "$root/.cache/flutter-sdk/bin/flutter" ]]; then
    export PUB_CACHE="$root/.cache/flutter-pub" FLUTTER_ROOT="$root/.cache/flutter-sdk"
    export PATH="$FLUTTER_ROOT/bin:$PATH"
fi
mkdir -p build
out="$root/build/FlutterMac-$mode"
(
    cd client
    flutter pub get --enforce-lockfile
    flutter assemble --no-version-check --output="$out" \
      -dTargetPlatform=darwin -dTargetFile="$target" -dBuildMode=release \
      -dBuildName="$version" -dBuildNumber="$buildNumber" \
      -dConfiguration=Release -dDarwinArchs=arm64 -dTreeShakeIcons=false \
      -dTrackWidgetCreation=false -dDartObfuscation=false \
      -dSrcRoot="$PWD/macos" -dXcodeBuildScript=build release_macos_bundle_flutter_assets
)
make build/Cue.icns build/demo/ready
tmp=$(mktemp -d "$root/build/flutter-build.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
app="$tmp/Cue.app"
c="$app/Contents"
mkdir -p "$c/MacOS" "$c/Resources" "$c/Frameworks"
cp native/Info.plist "$c/"
/usr/bin/plutil -replace CFBundleIdentifier -string "$identity" "$c/Info.plist"
/usr/bin/plutil -replace CFBundleShortVersionString -string "$version" "$c/Info.plist"
/usr/bin/plutil -replace CFBundleVersion -string "$buildNumber" "$c/Info.plist"
cp build/Cue.icns "$c/Resources/"
if [[ "$mode" == qa ]]; then
    cp build/fixtures05/岗位说明.pdf "$c/Resources/"
    cp build/demo/{mic,system}.pcm "$c/Resources/"
    mkdir "$c/Resources/Bench"
    cp build/acoustic052/{meeting,interview}-??.pcm "$c/Resources/Bench/"
    .venv/bin/python -B -m scripts.range07 "$c/Resources/Range"
fi
for f in App FlutterMacOS; do
    ditto "$out/$f.framework" "$c/Frameworks/$f.framework"
    codesign --force --sign - "$c/Frameworks/$f.framework"
done
xcrun clang -O2 -Wall -Wextra -Werror -fmodules -fobjc-arc -mmacosx-version-min=15.0 \
    ${flags[@]+"${flags[@]}"} -F "$out" -Wl,-rpath,@executable_path/../Frameworks \
    native/FlutterMain.m native/CueDiagnostics.m native/CueHost.m native/CueHotkey.m native/MCAudio.m \
    -framework FlutterMacOS -framework Cocoa -framework AVFoundation -framework CoreMedia \
    -framework AudioToolbox -framework CoreAudio -framework ScreenCaptureKit -framework CoreGraphics \
    -framework UniformTypeIdentifiers -framework PDFKit -framework Carbon -larchive -o "$c/MacOS/Cue"
.venv/bin/python -B scripts/package_core06.py "$c/Resources/Core"
codesign --force --sign - "$app"
codesign --verify --strict --deep "$app"
if [[ -e "$dest" ]]; then
    [[ ! -L "$dest" && "$(/usr/bin/plutil -extract CFBundleIdentifier raw "$dest/Contents/Info.plist")" == "$identity" ]] || exit 3
    mv "$dest" "$tmp/previous.app"
fi
if ! mv "$app" "$dest"; then
    [[ ! -d "$tmp/previous.app" ]] || mv "$tmp/previous.app" "$dest"
    exit 4
fi
echo "$root/$dest"
