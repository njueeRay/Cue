"""无设备回放。只从合成句生成输入，不读用户录音，不连接任何采集设备。"""
import base64
import json
from pathlib import Path
from subprocess import run
import tempfile
from threading import Event
from time import monotonic, sleep

import numpy as np

from engine.history import History
from engine.live_check import MY_LINE, QUESTION, similarity
from engine.conversation import Conversation
from scripts.verify_playback import fixture, verify_decode
from scripts.verify_voice import FRAME, check, synthesize


def convert(channel, signal):
    # 模拟真实 HAL / CMSampleBuffer 的 Float32 48 kHz 输入。
    samples = np.asarray(signal, dtype="<f4")
    data = run(["build/audio-test", "--"+channel], input=samples.tobytes(),
               capture_output=True, check=True, timeout=12).stdout
    check(len(data) % FRAME == 0 and abs(len(data)/32000-len(samples)/48000) <= .11, "原生分帧时长异常")
    return data


def speech(text):
    x = np.frombuffer(synthesize(text), dtype="<i2") / 32768.
    return np.repeat(x, 3).astype("<f4")


def scenario(name, system, mic, expected, triggers, manual=False, stop_early=False):
    tracks = {k:convert(k,v) for k,v in (("system", system), ("mic", mic))}
    length = max(map(len, tracks.values()))
    tracks = {k:v.ljust(length, b"\0") for k,v in tracks.items()}
    ready, stopped = Event(), Event()
    log = []

    def emit(row):
        log.append((monotonic(),row))
        if row.get("state") == "ready":
            ready.set()
        if row["event"] == "stopped":
            stopped.set()

    with tempfile.TemporaryDirectory() as directory:
        history = Path(directory) / "history"
        session = Conversation(emit, history=History(history))
        def send(cmd, **data):
            session.handle(dict(cmd=cmd, sid=session.sid, **data))
        try:
            send("start", source="both", mode="meeting", language="zh", auto=not manual, online=False)
            check(ready.wait(30), "未加载本地 ASR")
            origin = monotonic()
            for offset in range(0, length, FRAME):
                sleep(max(0,origin+(offset+FRAME)/32000-monotonic()))
                for channel,pcm in tracks.items():
                    block = base64.b64encode(pcm[offset:offset+FRAME]).decode("ascii")
                    send("pcm", channel=channel, data=block)
            if not stop_early:
                sleep(.55)
            send("stop")
            check(stopped.wait(14), "停止超时")
            by_kind = lambda name: [r for _,r in log if r["event"] == name]
            turns = by_kind("turn")
            pending = by_kind("pending")
            results = by_kind("result")
            scores = [similarity(e["turn"]["text"], phrase) for e,(_,phrase) in zip(turns,expected)]
            speakers = [r["turn"]["speaker"] for r in turns]
            row = dict(case=name, duration=length/32000, speakers=speakers, scores=scores,
                       trigger_ids=[e["focus"] for e in pending], results=len(results), echo=len(by_kind("echo")),
                       stopped=not by_kind("stopped")[0]["timeout"], persisted=history.exists())
            print(json.dumps(row, ensure_ascii=False), flush=True)
            check(speakers == [who for who,_ in expected], name+" 话轮归属错误")
            check(all(s >= 90 for s in scores), name+" 固定句相似度低")
            check(row["trigger_ids"] == triggers and [r["focus"] for r in results] == triggers,
                  name+" 问题触发或结果错误")
            check(all(e["automatic"] and not e["online"] for e in pending), "意外调用")
            check(row["stopped"] and not row["persisted"] and not by_kind("failed")
                  and not any(r.get("state") in ("warning","error") for _,r in log), "停止、留存或识别异常")
            if name == "echo_then_reply":
                check(row["echo"] == 1, "未实际触发回声合并")
        finally:
            send("reset")


def main():
    with tempfile.TemporaryDirectory(prefix="cue-offline-") as tmp:
        fixture(Path(tmp), QUESTION)
        video = np.frombuffer(verify_decode(Path(tmp)), dtype="<f4").copy()
    zero = lambda n: np.zeros(round(n*48000), dtype="<f4")
    own = speech(MY_LINE)
    q = speech(QUESTION)
    follow = "我们什么时候可以验收？"
    again = "如果延期了怎么办？"
    statement = "我们下周讨论如何降低成本。"
    system = np.concatenate([zero(2), video, zero(1.4)])
    scenario("chrome_right_only", system, zero(1), [("other",QUESTION)], [1])
    scenario("silence_and_self_question", zero(9), np.r_[zero(1),q], [("me",QUESTION)], [])
    scenario("echo_then_reply", np.r_[q,zero(1)], np.r_[zero(.04),q*.4,zero(.1),own,zero(1.2)],
             [("other",QUESTION),("me",MY_LINE)], [1])
    scenario("manual", np.r_[q,zero(1.3)], zero(1), [("other",QUESTION)], [], manual=True)
    scenario("stop_in_speech", np.r_[q,zero(.12)], zero(1), [("other",QUESTION)], [], stop_early=True)
    # 真实时钟交替发送两路。陈述不应打断，问句仅触发一次。
    a, b, c = map(speech, (statement,follow,again))
    gap = zero(1.4)
    scenario("multi_turn", np.concatenate([a,gap,q,gap,zero(len(own)/48000),gap,b,gap,c,gap]),
             np.r_[zero((len(a)+len(q)+len(gap)*2)/48000),own],
             [("other",statement),("other",QUESTION),("me",MY_LINE),("other",follow),("other",again)],
             [2,4,5])


if __name__ == "__main__":
    main()
