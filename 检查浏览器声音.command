#!/bin/zsh
cd "${0:A:h}" || exit 1
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
if [[ ! -x .venv/bin/python || ! -x build/Cue.app/Contents/MacOS/Cue ]]; then
  print "请先按 README.md 准备本地依赖并构建 Cue。"
  exit 1
fi
print "将用 Chrome 和本机播放器各播一遍合成语音。请暂停其他播放，结束正在进行的 Cue 会话。"
print "只检测系统声音，本机转写，最长 22 秒。麦克风、线上回答和会话保存均关闭。"
print "若系统弹窗，请允许 Cue 录制系统音频。按回车开始，按 Control-C 取消。"
read -r || exit 1
if .venv/bin/python -B -m scripts.verify_playback; then
  print "通过。浏览器和本机播放均识别出测试句，设备释放已确认。"
else
  print "未通过。请看上方失败步骤，确认 Chrome、ffmpeg 及系统音频权限。若刚授权，请等旧窗口退出后重新检测。"
  exit 1
fi
