"""Opt-in live test of the installed SDK. Only synthetic text is sent.
Collect event kind, local item number and lengths. Never log model internals.
"""
import json
import threading
import time
from unittest.mock import patch

from engine.participant import Participant, _Output


def main():
    agent = Participant()
    cancel = threading.Event()
    started = time.monotonic()
    items, rows = {}, []
    streaming = threading.Event()
    lane = None
    def record(kind, **extra):
        rows.append(dict(ms=round((time.monotonic()-started)*1000), kind=kind, **extra))

    original = _Output.feed
    def feed(output, kind, p):
        if kind in ("item/started", "item/completed"):
            item = p.get("item", {})
            if item.get("type") == "agentMessage":
                ref = item.get("id")
                record(kind, item=items.setdefault(ref, len(items)+1), chars=len(item.get("text") or ""))
        if kind == "turn/completed":
            record(kind, status=p.get("turn", {}).get("status"))
        return original(output, kind, p)

    def supplement():
        if streaming.wait(45) and not cancel.is_set():
            record("steer")
            ok = agent.steer("现在请停止原来的长回答。最终只给一行，写出『清单已更新 J7』。",cancel)
            record("receipt", accepted=ok)
    try:
        client = agent._connect()
        model, effort = agent.live_options("", "")
        lane = agent._open(client, agent.version, model, effort, text_only=True)
        thread = threading.Thread(target=supplement, daemon=True)
        thread.start()
        with patch.object(_Output,"feed",feed):
            answer = agent._run(lane, "chat", "写出会议前需要准备的二十个不同事项，逐项说明，直接回答。",
                                None,cancel,lambda t:streaming.set() if len(t)>=20 else None,lambda _:None)
        thread.join(5)
        print(json.dumps(dict(events=rows, labelPresent="J7" in answer, finalChars=len(answer),
                              cliModel=model, effort=effort),ensure_ascii=False,indent=2))
        assert any(item.get("accepted") for item in rows) and "J7" in answer
    finally:
        cancel.set()
        if lane is not None:
            agent._drop(lane)
        agent.close()


if __name__=="__main__":
    main()
