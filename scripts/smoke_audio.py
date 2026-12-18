"""为正式窗口生成独立的合成双轨输入，既不打开采集设备，也不读取历史录音。"""
from scripts.verify_continuity import clip, ROOT


def main():
    directory = ROOT / "build/demo"
    directory.mkdir(parents=True, exist_ok=True)
    question, _ = clip("system", "请介绍一下你在这个项目中的分工。")
    response, _ = clip("mic", "我负责在开发板上部署模型。")
    follow, _ = clip("system", "请问，模型量化也是你做的吗？")
    for source in ("system", "mic"):
        (directory / (source + ".pcm")).write_bytes(
            question[source] + response[source] + follow[source])


if __name__ == "__main__":
    main()
