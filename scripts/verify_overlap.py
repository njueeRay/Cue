"""用离线合成语音复现外放回声和用户立即接话。不会打开设备、保存音频或调用 Codex。"""
import base64
import json
from threading import Event
import time
import numpy as np

from engine.session import Session
from engine.live_check import QUESTION, MY_LINE, similarity
from scripts.verify_voice import synthesize, FRAME, check


def verify():
    remote = synthesize(QUESTION)
    own = synthesize(MY_LINE)
    echo = (np.frombuffer(remote, dtype="<i2") * .4).astype("<i2").tobytes()
    mic = bytes(1280) + echo + bytes(3200) + own
    extent = len(mic) + -len(mic) % FRAME + FRAME * 9
    tracks = [("system", remote.ljust(extent, b"\0")), ("mic", mic.ljust(extent, b"\0"))]
    ready, stopped = Event(), Event()
    events = []

    def receive(msg):
        events.append(msg)
        if msg.get("state") == "ready":
            ready.set()
        if msg["event"] == "stopped":
            stopped.set()

    session = Session(receive)

    def send(cmd, **payload):
        session.handle(dict(cmd=cmd, sid=session.sid, **payload))

    try:
        send("start", source="both", auto=True)
        check(ready.wait(20), "本地识别器未就绪")
        origin = time.monotonic()
        for offset in range(0, extent, FRAME):
            time.sleep(max(0, origin+(offset+FRAME)/32000-time.monotonic()))
            for channel, pcm in tracks:
                send("pcm", channel=channel, data=base64.b64encode(pcm[offset:offset+FRAME]).decode("ascii"))
        send("stop")
        check(stopped.wait(14), "会话未停止")
        turns = [e["turn"] for e in events if e["event"] == "turn"]
        partial = any(e["event"] == "echo" and e["partial"] for e in events)
        pending = [e for e in events if e["event"] == "pending"]
        print(json.dumps(dict(turns=turns, partial_echo=partial, triggers=len(pending)), ensure_ascii=False))
        check([t["speaker"] for t in turns] == ["other", "me"], "两路归属不正确")
        check(similarity(turns[0]["text"], QUESTION) == 100, "测试题识别有误")
        check(similarity(turns[1]["text"], MY_LINE) >= 90 and partial, "接话丢失或回声仍在")
        check(len(pending)==1 and pending[0]["automatic"] and not pending[0]["online"], "触发异常")
    finally:
        send("reset")


if __name__ == "__main__":
    verify()
