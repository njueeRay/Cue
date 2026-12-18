"""走原有 QA 转换与播放接口，生成一问四停顿的合成音轨。"""
from pathlib import Path
import sys

from scripts.acoustic05 import audio


def build(target):
    target.mkdir()
    for i, text in enumerate((
        "我们开始今天的面试吧。",
        "刚才看了你的项目经历。",
        "能不能介绍一下深度学习编译器，",
        "它的核心思路是什么？",
    ), start=1):
        pcm, _ = audio(text, "system")
        (target / f"meeting-{i:02}.pcm").write_bytes(pcm)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
