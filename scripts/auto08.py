"""C3 独立盲测。在仓库根目录运行 .venv/bin/python -B -m scripts.auto08 核对冻结结果。"""
import argparse
import base64
import hashlib
import heapq
import itertools
import json
import math
import sys
import threading
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(ROOT))

from engine import capture, workspace

OUT = ROOT / "output/v08/auto"
# 首次查看实现前已向 Main 公布。重放不生成、不修订金标。
LOCK = "170d6e49a6fa7d512249d0d81d69399b0e7180398ecab980698e0dabc6bf5029"


def load_blind(path=OUT / "blind.json"):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != LOCK:
        raise ValueError("C3 盲集或评分口径变动，拒绝覆盖结果")
    return json.loads(data)


class Clock:
    """单线程离散事件钟。同步模型阻塞期间仍按时注入后续输入。"""

    def __init__(self):
        self.ms = 0
        self.queue = []
        self.order = itertools.count()

    def schedule(self, at, fn):
        heapq.heappush(self.queue, (at, next(self.order), fn))

    def advance(self, until):
        while self.queue and self.queue[0][0] <= until:
            self.ms, _, fn = heapq.heappop(self.queue)
            fn()
        if self.ms > until:
            raise RuntimeError("并发模型调用超出同步回放范围")
        self.ms = until

    def timer(self, seconds, fn, args=()):
        cancelled = threading.Event()
        at = self.ms + round(1000 * seconds)

        def run():
            if not cancelled.is_set():
                fn(*args)

        return SimpleNamespace(start=lambda: self.schedule(at, run), cancel=cancelled.set)


class TranscriptSource:
    """只送合成定稿。空白首帧标识系统通道可用。"""

    def __init__(self, heard, status, **options):
        self.heard = heard
        self.status = status

    def feed(self, channel, pcm):
        if channel != "system" or any(pcm):
            raise ValueError("仅接受合成系统静音")

    def finish(self):
        self.status("finished", "")

    def close(self):
        pass


class Stub:
    def __init__(self, clock, timing, events):
        self.clock, self.timing, self.events = clock, timing, events

    def cue(self, *, focus, cancel, on_text, **kwargs):
        started = self.clock.ms
        serial = next(e["serial"] for e in reversed(self.events) if e["event"] == "pending")
        self.events.append(dict(event="call", at=started, serial=serial, focus=focus["id"]))
        # 故意不服从取消，验证 Workspace 会不会放过迟到的增量和终态。
        for key in ("preview", "finish"):
            self.clock.advance(started + self.timing[key])
            self.events.append(dict(event="offer_" + key, at=self.clock.ms, serial=serial,
                                    cancelled=cancel.is_set()))
            if key == "preview":
                on_text("合成首字")
        return "合成终稿"

    def invalidate(self):
        pass

    def close(self):
        pass


def replay(turns, controls, timing, enabled):
    """只接收输入和时钟。两组均请求 auto=True，关闭对照沿用构造器默认值。"""
    clock, events = Clock(), []

    def emit(msg):
        # 去掉随机会话标识，保留原始信号与 serial 供逐条复算。
        events.append(dict(at=clock.ms, **{k: v for k, v in msg.items() if k != "conversation_id"}))

    def inject(row):
        if "op" in row:
            cmd = dict(row)
            cmd.pop("at")
            cmd["cmd"] = cmd.pop("op")
            if cmd["cmd"] == "cancel":
                cmd.update(lane="cue", operationId=ws.operation_id)
            events.append(dict(event="control", at=clock.ms, **cmd))
            ws.handle(dict(sid=ws.sid, **cmd))
        else:
            channel = "system" if row["who"] == "other" else "mic"
            ws.asr.heard(channel, row["text"], (row["start"] / 1000, row["end"] / 1000))

    # 只替换这两个模块引用的计时器，保留 _later 的实际延时、取消及工作函数。
    timers = SimpleNamespace(Timer=clock.timer, Event=threading.Event, RLock=threading.RLock)
    with (patch.object(capture, "threading", timers),
          patch.object(workspace, "threading", timers),
          patch.object(workspace, "_background", lambda name, fn, *args: fn(*args))):
        flags = {"allow_auto": True} if enabled else {}
        ws = workspace.Workspace(emit, agent=Stub(clock, timing, events),
                                 recognizer=TranscriptSource, history=object(), **flags)
        ws._now = lambda: clock.ms / 1000
        try:
            ws.handle(dict(cmd="start", sid=ws.sid, source="both", auto=True, keep=False))
            clock.advance(20)
            ws.handle(dict(cmd="pcm", sid=ws.sid, channel="system", receivedAt=.02,
                           data=base64.b64encode(bytes(640)).decode("ascii")))
            for row in turns + controls:
                clock.schedule(row["at"], partial(inject, row))
            clock.advance(max(r["at"] for r in turns + controls) + timing["observe_after_last"])
            actual = [e["turn"] for e in events if e["event"] == "turn"]
            if ([(t["id"], t["speaker"], t["text"]) for t in actual] !=
                    [(t["id"], t["who"], t["text"]) for t in turns]):
                raise RuntimeError("原话编号、方向或正文发生变化，请核对回放")
            if any(e["event"] in {"failed", "notice", "asr"} for e in events) or ws.cue_busy:
                raise RuntimeError(f"回放出错或未收尾 {events}")
            return events
        finally:
            ws.close()


def requests(events):
    """从外部事件还原请求，保留未接单就被取消的 pending。"""
    by_serial = {}
    for event in events:
        kind, at = event["event"], event["at"]
        serial = event.get("serial")
        if kind == "pending" and event["focus"]:
            by_serial[serial] = dict(serial=serial, at=at, focus=event["focus"],
                                     auto=event["automatic"], first=None, call=None,
                                     terminal=None, ended=None)
        elif serial in by_serial:
            row = by_serial[serial]
            if kind == "call":
                row["call"] = at
            if kind in ("preview", "result") and event["result"]["headline"].strip():
                if row["first"] is None:
                    row["first"] = at
            if kind in ("result", "failed", "cancelled") and row["terminal"] is None:
                row.update(terminal=kind, ended=at)
    return list(by_serial.values())


def stop_check(stop, automatic, events):
    op, at = stop
    active = [r for r in automatic if r["at"] < at and (r["ended"] is None or r["ended"] >= at)]
    serials = {r["serial"] for r in active}
    after = [e for e in events if e["at"] >= at and e.get("serial") in serials]
    offers = [e for e in after if e["event"].startswith("offer_")]
    leaked = [e["event"] for e in after if e["event"] in ("preview", "result", "call")]
    restarted = any(r["at"] >= at for r in automatic)
    failed = (restarted or bool(leaked) or any(not e["cancelled"] for e in offers)
              or any(r["terminal"] != "cancelled" for r in active))
    return dict(op=op, at=at, active=len(active), called=sum(r["call"] is not None for r in active),
                late_offers=len(offers), leaked=leaked, restarted=restarted, failed=failed)


def score(case, events):
    turns = case["turns"]
    target = next((t for t in turns if t["id"] == case["target"]), None)
    stops = [(c["op"], c["at"]) for c in case["controls"] if c["op"] != "ask"]
    if case["id"] == "C05":  # 锁定口径中的唯一明确口头撤回
        stops.append(("retract", turns[1]["at"]))
    cutoff = min((at for _, at in stops), default=math.inf)
    rows = requests(events)
    automatic = [r for r in rows if r["auto"]]
    hit = next((r for r in automatic if target and r["focus"] == target["id"]
                and target["at"] <= r["at"] < cutoff), None)
    extras = [r for r in automatic if r is not hit]

    interrupts = set()
    explicit = {c["at"] for c in case["controls"]} | {at for _, at in stops}
    for r in rows:
        if r["terminal"] == "cancelled" and r["ended"] not in explicit:
            interrupts.add("自然插话取消")
        if not r["auto"]:
            continue
        for key, reason in (("at", "发起压话"), ("first", "首字压话")):
            at = r[key]
            if at is not None and any(t["start"] <= at < t["end"] for t in turns):
                interrupts.add(reason)
        if target and r["at"] < target["end"]:
            interrupts.add("未说完抢答")
        if any(old["at"] < r["at"] and (old["ended"] is None or old["ended"] >= r["at"])
               for old in rows):
            interrupts.add("顶替在途")

    latency = {}
    if hit:
        latency["from_final"] = hit["at"] - target["at"]
        for key in ("at", "call", "first"):
            if hit[key] is not None:
                latency[key] = hit[key] - target["end"]
    return dict(id=case["id"], scene=case["scene"], target=case["target"], requests=rows,
                hit=hit["serial"] if hit else None, miss=bool(target and not hit),
                extra=[r["serial"] for r in extras], extra_calls=sum(r["call"] is not None for r in extras),
                interrupts=sorted(interrupts), latency_ms=latency,
                stops=[stop_check(s, automatic, events) for s in stops])


def ranks(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return dict(n=len(ordered), p50=ordered[math.ceil(.5 * len(ordered)) - 1],
                p95=ordered[math.ceil(.95 * len(ordered)) - 1])


def aggregate(rows):
    negatives = [r for r in rows if r["target"] is None]
    auto = [req for r in rows for req in r["requests"] if req["auto"]]
    return dict(n=len(rows), positive=len(rows) - len(negatives), negative=len(negatives),
                false_groups=sum(bool(r["extra"]) for r in rows),
                negative_false_groups=sum(bool(r["extra"]) for r in negatives),
                extra=sum(len(r["extra"]) for r in rows), extra_calls=sum(r["extra_calls"] for r in rows),
                missed=sum(r["miss"] for r in rows), interrupted=sum(bool(r["interrupts"]) for r in rows),
                pending=len(auto), calls=sum(r["call"] is not None for r in auto),
                no_text=sum(r["first"] is None for r in auto),
                hit_no_text=sum(r["hit"] is not None and "first" not in r["latency_ms"] for r in rows),
                latency_ms={k: ranks(r["latency_ms"][k] for r in rows if k in r["latency_ms"])
                            for k in ("at", "from_final", "call", "first")})


def evaluate(blind):
    traces, scores, defaults = [], [], []
    for c in blind["cases"]:
        inputs = (c["turns"], c["controls"], blind["clock"])
        on, off = replay(*inputs, True), replay(*inputs, False)
        if not any(e["event"] == "started" and e["auto"] for e in on):
            raise RuntimeError("实验组未启用，不能计入结果")
        traces.append(dict(id=c["id"], on=on, off=off))
        scores.append(score(c, on))
        defaults.extend(requests(off))
    scenes = dict.fromkeys(r["scene"] for r in scores)
    groups = {s: aggregate([r for r in scores if r["scene"] == s]) for s in scenes}
    groups["合计"] = total = aggregate(scores)
    stops = [s for r in scores for s in r["stops"]]
    control = dict(enabled=sum(e["event"] == "started" and e["auto"] for t in traces for e in t["off"]),
                   automatic=sum(r["auto"] for r in defaults), manual=sum(not r["auto"] for r in defaults),
                   completed=sum(not r["auto"] and r["terminal"] == "result" for r in defaults))
    blocked = (any(total[k] for k in ("false_groups", "missed", "interrupted"))
               or any(s["failed"] for s in stops) or control["automatic"] or control["enabled"])
    return dict(blind_sha256=LOCK, groups=groups, default=control, cases=scores,
                verdict="不开放" if blocked else "仅建议继续验证，未经单独确认不开放"), traces


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="更新机器结果，默认只读复算并逐字节核对")
    args = parser.parse_args()
    sources = ["scripts/auto08.py", "engine/workspace.py", "engine/capture.py",
               "engine/control.py", "engine/turn_policy.py"]
    report, traces = evaluate(load_blind())
    report["source_sha256"] = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                               for name in sources}
    artifacts = {
        "results.json": json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        "trace.jsonl": "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in traces),
    }
    for name, data in artifacts.items():
        path = OUT / name
        if args.write:
            path.write_bytes(data.encode())
        if path.read_bytes() != data.encode():
            raise SystemExit(f"{name} 与本次重放不一致，请先检查源码和事件差异")
    print(report["verdict"], json.dumps(report["groups"]["合计"], ensure_ascii=False))


if __name__ == "__main__":
    main()
