"""双轨加速长会。项目根目录执行 .venv/bin/python -B -m scripts.stress061 --hours 4。

固定 100 ms S16LE 块，走 Workspace、分帧、VAD、识别线程、回声和实际排空。
只替换模型、解码、时钟和外部依赖。每个场景等待回调，避免加速器制造虚假过载。
"""
import argparse
import base64
from collections import Counter
import gc
import json
import resource
import struct
import sys
import threading
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch

from engine import asr, workspace


QUESTION = "请确认本期验收范围"
REPLY = "可以"
ROOM = "待核实"
OTHER = "我有补充"
TEXT = {1000: QUESTION, 500: QUESTION, 1200: OTHER, 1400: QUESTION + "，" + REPLY, 1600: ROOM}
SILENCE = base64.b64encode(bytes(3200)).decode()
BLOCKS = {level: base64.b64encode(struct.pack("<hh", level, -level) * 800).decode() for level in TEXT}
REMOTE = ("other", QUESTION)
# 系统幅度、麦克风幅度、预期发言、回声标记（None 无，False 整句，True 只去掉前缀）。
CASES = (
    (1000, 0, [REMOTE], None),
    (1000, 500, [REMOTE], False),
    # 两个音轨起止完全重合且内容不同，保留两句，不把第二句归给本人。
    (1000, 1200, [REMOTE, ("room", OTHER)], None),
    (1000, 1400, [REMOTE, ("me", REPLY)], True),
    (None, 1600, [("room", ROOM)], None),
    (0, 0, [], None),
)


def decode(pcm, *_):
    # 前导静音后第一帧的幅度编码了模拟解码文本。
    level = next(n for n in memoryview(pcm).cast("h") if n)
    return TEXT[level]


def run(hours):
    counts = Counter()
    samples = []
    ready, delivered, stopped = threading.Event(), threading.Event(), threading.Event()
    rows, echoes = [], []
    now = 100.
    expected = 0

    def emit(event):
        kind = event["event"]
        if kind == "asr" and event["state"] == "ready":
            ready.set()
        elif kind == "asr" and event["state"] in ("error", "warning"):
            counts["issues"] += 1
        elif kind == "turn":
            turn = event["turn"]
            rows.append((turn["speaker"], turn["text"]))
            counts[turn["speaker"]] += 1
        elif kind == "echo":
            echoes.append(event["partial"])
            counts["partial_echo" if event["partial"] else "echo"] += 1
        elif kind == "stopped":
            counts["stop"] += 1
            counts["timeout"] += int(event["timeout"])
            counts["asr_issues"] = event["asr_issues"]
            stopped.set()
        if kind in ("turn", "echo") and len(rows) + len(echoes) == expected:
            delivered.set()

    def send(cmd, **fields):
        ws.handle(dict(cmd=cmd, sid=ws.sid, **fields))

    ws = workspace.Workspace(emit, agent=SimpleNamespace(close=lambda: None), history=object())
    ws._now = lambda: now
    start = time.perf_counter()
    tracemalloc.start()
    with patch.object(asr, "_ensure_model", lambda *_: "synthetic"), patch.object(asr, "_decode", decode):
        send("start", source="both", keep=False, auto=False)
        lane = ws.asr
        try:
            assert ready.wait(3)
            for n in range(hours * 1800):
                case = n % len(CASES)
                system, mic, turns, echo = CASES[case]
                rows.clear()
                echoes.clear()
                delivered.clear()
                expected = len(turns) + (echo is not None)
                if system is None:
                    send("gap", channel="system", receivedAt=now, dropped=False)
                    counts["gaps"] += 1
                lanes = (("system", system), ("mic", mic))
                if n % 2:
                    lanes = lanes[::-1]
                for tick in range(20):
                    now = 100. + n*2 + (tick+1)/10
                    for channel, level in lanes:
                        if level is None:
                            continue
                        voiced = level and 4 <= tick < (14 if level == 1400 else 12)
                        send("pcm", channel=channel, receivedAt=now, data=BLOCKS[level] if voiced else SILENCE)
                        counts["pcm"] += 1
                        counts["silence"] += int(not voiced)
                if expected and not delivered.wait(2):
                    raise AssertionError((n, rows, echoes, counts))
                with ws.lock:
                    assert sorted(rows) == sorted(turns), (n, rows, turns)
                    assert echoes == ([] if echo is None else [echo]), (n, echoes)
                    assert not ws.deferred_mic and not ws.saved_turns
                    assert len(ws.turn_times) == len(ws.turns) <= ws.TURN_LIMIT
                if (n+1) % 900 == 0:
                    gc.collect()
                    current, peak = tracemalloc.get_traced_memory()
                    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    samples.append(dict(minutes=(n+1)//30, turns=ws.count, window=len(ws.turns),
                                        times=len(ws.turn_times), gap_window=len(ws.system_gaps),
                                        press_window={lane: len(queue) for lane, queue in ws._press_frames.items()},
                                        waiting=len(ws.deferred_mic),
                                        heap_bytes=current, peak_heap_bytes=peak,
                                        peak_rss_bytes=rss if sys.platform == "darwin" else rss*1024))
            send("stop")
            assert stopped.wait(3)
            lane._worker.join(3)
            assert not lane._worker.is_alive() and not lane._channels and not lane._pending
            assert counts["stop"] == 1 and not (counts["timeout"] or counts["asr_issues"] or counts["issues"])
            assert ws.count == hours * 2100
            assert counts["pcm"] == hours * 66000 and counts["silence"] == hours * 46200
            assert counts["echo"] == counts["partial_echo"] == counts["me"] == counts["gaps"] == hours * 300
            assert counts["room"] == hours * 600
            assert len(ws.turn_times) == min(ws.count, ws.TURN_LIMIT)
        finally:
            ws.close()
            lane.close()
            lane._worker.join(3)
            tracemalloc.stop()
    return dict(simulated_hours=hours, elapsed_seconds=round(time.perf_counter() - start, 3),
                totals=dict(counts), memory=samples, turns=ws.count, worker_stopped=not lane._worker.is_alive())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=int, default=4, choices=range(1, 25))
    if not __debug__:
        parser.error("请开启断言，勿使用 -O")
    print(json.dumps(run(parser.parse_args().hours), indent=2))
