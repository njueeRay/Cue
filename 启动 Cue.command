#!/bin/zsh
cd "${0:A:h}" || exit 1
version="$(awk -F '[ +]+' '/^version: /{print $2;exit}' client/pubspec.yaml)"
for bundle in "$HOME/Applications/Cue $version.app" "$PWD/build/Cue-$version.app" "$HOME/Applications/Cue 0.6.1.app" "$HOME/Applications/Cue.app" "$PWD/build/Cue-0.6.app"; do
  if [[ -x "$bundle/Contents/MacOS/Cue" && "$(/usr/bin/plutil -extract CFBundleIdentifier raw "$bundle/Contents/Info.plist")" == local.meetingcue.desktop.flutter ]]; then
    exec /usr/bin/open "$bundle"
  fi
done
# 仅在未构建 Flutter 时启动单独命名的兼容宿主。
if [[ ! -x .venv/bin/python ]]; then
  print "请先按 README.md 安装本地依赖。"
  exit 1
fi
app="build/Cue-WebCompat.app"
/usr/bin/make -s APP="$app" all || exit 1
exec /usr/bin/open "$PWD/$app"
