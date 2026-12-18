"""串行验收 当前 Cue macOS QA 包。只用合成资料和音轨，在线模式消耗 Codex 用量。"""
import argparse
import json
import os
from pathlib import Path
from subprocess import run
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = next(s.split()[1].split("+")[0] for s in (ROOT / "client/pubspec.yaml").read_text().splitlines() if s.startswith("version: "))
APP = ROOT / f"build/Cue-{VERSION}-QA.app/Contents/MacOS/Cue"
MODES = ("input", "inputPrefix", "supplement", "windows", "abort", "journey", "correct", "range", "table",
         "rooms", "practice", "solo")
CASES = ROOT / "output/v052/acoustic-prompts.json"


def verify(folder, name):
    records = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    if not records or records[-1][1] != "PASS":
        raise ValueError(f"{folder} 没有通过终态")
    labels = [m for _, m in records if isinstance(m, str)]
    if any(m.startswith("FAIL") for m in labels) or "PASS no Flutter errors" not in labels:
        raise ValueError(f"{folder} 有异常")
    shots = [m[5:] for m in labels if m.startswith("shot ")]
    for shot in shots:
        with (folder / f"{shot}.png").open("rb") as f:
            if f.read(8) != b"\x89PNG\r\n\x1a\n":
                raise ValueError(f"{folder} 截图损坏")
    rows = [m for _, m in records if isinstance(m, dict)]
    if name in ("input", "supplement", "correct"):
        chats = [m for m in rows if m.get("event") == "chatPending"]
        results = [m for m in rows if m.get("event") == "chatResult"]
        if len(chats) != 1 or len(results) != 1 or results[0]["serial"] != chats[0]["serial"]:
            raise ValueError(f"{folder} 未在同一轮完成唯一回答")
        result = results[0]["text"]
        if name == "input" and ("7319" not in result or "最后一页" not in chats[0]["text"]):
            raise ValueError("未保留原问题或缺少末页答案")
        if name in ("correct", "supplement"):
            acks = [i for i, r in enumerate(rows) if r.get("event") == "steered"]
            if len(acks) != 1 or rows[acks[0]]["serial"] != chats[0]["serial"]:
                raise ValueError("补充回执数量或轮次异常")
            if name == "correct":
                offers = [r for r in rows if r.get("event") == "chatSearch"]
                if len(offers) != 2 or len({r["planId"] for r in offers}) != 2:
                    raise ValueError("新旧检索未分别展示确认范围")
                if "来源待核（来源待核）" in result:
                    raise ValueError("同一个未核实的链接被重复标注")
            if name == "correct" and ("联发科" not in result or "https://" not in result or
                                      any("库迪" in str(r) for r in rows[acks[0]+1:]
                                          if r.get("event") in ("chatActivity", "chatProgress", "chatResult"))):
                raise ValueError("旧查询污染或新查询缺少来源")
            if name == "supplement" and "X7" not in result:
                raise ValueError("缺少补充指令中的标记")
    if name in ("rooms", "practice"):
        posts = [r for r in rows if r.get("event") == "roomPost"]
        done = [r for r in rows if r.get("event") == "roomReply" and r["status"] == "done"]
        expected = [1, 3] if name == "rooms" else [1, 1, 1]
        if [r["replyTo"] for r in posts] != expected or [(r["serial"], r["id"]) for r in done] != list(enumerate(expected, 1)):
            raise ValueError("成员接收范围或回执不符")
        if name == "practice" and ([r["op"] for r in posts] != ["begin", "submit", "review"]
                                   or "延迟复测" not in posts[1]["text"] or "曾求助" not in done[-1]["text"]):
            raise ValueError("提交或个人复盘异常")
    if name == "bench":
        ids = [r["id"] for r in json.loads(CASES.read_text())]
        lines = (folder / "bench.jsonl").read_text().splitlines()
        if [json.loads(line)["id"] for line in lines] != ids:
            raise ValueError("基准题目或顺序不一致")
    print(f"{name} PASS · {sum(x.startswith('PASS ') for x in labels)} 项检查 · {len(shots)} 张截图")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="只复核已有记录，不启动应用")
    parser.add_argument("--bench", action="store_true", help="另做 40 题真实服务计时")
    parser.add_argument("--modes", choices=(*MODES, "bench"), nargs="+", help="仅运行指定的独立旅程，bench 使用真实在线模型")
    parser.add_argument("--out", type=Path, help="指定空输出目录")
    args = parser.parse_args()
    base = ROOT / "output" / ("v" + VERSION.replace(".", ""))
    if not args.verify:
        base.mkdir(parents=True, exist_ok=True)
    out = args.verify or (args.out and args.out.resolve()) or Path(tempfile.mkdtemp(dir=base, prefix="journey-"))
    print(out, flush=True)
    if args.out and not args.verify:
        out.mkdir(parents=True, exist_ok=False)
    for mode in args.modes or (*MODES, *(("bench",) if args.bench else ())):
        folder = out / ("accepted" if mode == "bench" else mode + "-ok")
        if not args.verify:
            folder.mkdir()
            cmd = [str(APP), "--smoke-codex"]
            if mode in ("bench", "range"):
                cmd.append("--bench")
            with (folder / "console.log").open("w") as log:
                run(cmd, check=True, cwd="/tmp", stdout=log, stderr=log,
                    env=dict(os.environ, CUE_QA_MODE=mode, CUE_QA_OUT=str(folder),
                             CUE_QA_CASES=str(CASES)))
        verify(folder, mode)


if __name__ == "__main__":
    main()
