"""两路同音源技术词对照，仅离线合成。输出原始命中和归一化编辑距离。"""
import json
from pathlib import Path
from scripts import asr061 as replay
from scripts.acoustic05 import normalize

CASES = (
    ("TVM", "请介绍一下 TVM 的核心思路。"),
    ("NPU", "你在 NPU 上做过哪些优化？"),
    ("AI SoC", "我想了解 AI SoC 的开发流程。"),
    ("联发科", "我指的是联发科。"),
    ("编译器", "编译器怎样优化内存使用？"),
    ("量化", "模型量化是同事做的。"),
    ("算子融合", "如何衡量算子融合的收益？"),
    ("推理引擎", "如何比较两个推理引擎？"),
    ("吞吐率", "请说明吞吐率的变化。"),
    ("项目经历", "刚才看了你的项目经历。"),
)


def collect():
    replay.OUT = Path("output/v08/asr")
    replay.OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for term, ref in CASES:
        pcm = replay.synthesize(ref, 180)
        for lane in ("mic", "system"):
            result = replay.score(ref, replay.recognize(replay.asr, lane, pcm))
            heard = "".join(item["text"] for item in result["segments"])
            rows.append(dict(term=term, reference=ref, lane=lane, heard=heard,
                             hit=normalize(term) in normalize(heard),
                             edits=result["edits"], chars=result["chars"]))
    return rows


if __name__ == "__main__":
    print(json.dumps(collect(), ensure_ascii=False, indent=2))
