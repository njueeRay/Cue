"""显式运行一条极短合成请求。仅输出模型、延时、增量计数和校验结果。"""
import argparse
import json
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from engine import stream, sdk_text

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}},
          "required": ["n"], "additionalProperties": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="")
    parser.add_argument("--effort", default="minimal")
    parser.add_argument("--list", action="store_true", help="仅列出文本模型，不生成")
    args = parser.parse_args()
    if args.list:
        print(json.dumps(stream.models(), ensure_ascii=False, indent=2))
        return
    stats, pieces = {}, []
    start = time.monotonic()

    def ms():
        return round((time.monotonic() - start) * 1000)

    choose = stream._choose

    def record(rows, model, effort):
        stats["models"] = [m["id"] for m in rows]
        stats["default"] = next((m["id"] for m in rows if m["default"]), None)
        stats["model"], stats["effort"] = choice = choose(rows, model, effort)
        stats["catalog_ms"] = ms()
        return choice

    call = sdk_text._TextClient.call

    def observe(rpc, method, params):
        response = call(rpc, method, params)
        if method == "thread/start":
            stats["workspace_roots"] = len(response.get("runtimeWorkspaceRoots", []))
            stats["instruction_sources"] = len(response["instructionSources"])
            stats["ephemeral"] = response["thread"]["ephemeral"]
            stats["thread_ms"] = ms()
        return response

    def delta(piece):
        stats.setdefault("first_delta_ms", ms())
        pieces.append(piece)

    with patch.object(stream, "_choose", record), patch.object(sdk_text._TextClient, "call", observe):
        value = stream.complete("1+1=? Return n.", schema=SCHEMA, cancel=threading.Event(),
                                model=args.model, effort=args.effort, on_delta=delta)
    stats.update(total_ms=ms(), deltas=len(pieces))
    try:
        stats["ok"] = value == {"n": 2} == json.loads("".join(pieces))
    except ValueError:
        stats["ok"] = False
    print(json.dumps(stats, ensure_ascii=False))
    if not stats["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
