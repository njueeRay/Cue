"""真实 Codex 文字连测，仅使用固定的虚构商务资料。不打开设备，不写历史。"""
import json
import queue
import subprocess
import sys
import threading
import time


def main():
    pipe = subprocess.Popen([sys.executable, "-B", "-u", "-m", "engine.session"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    events = queue.Queue()
    reader = threading.Thread(target=lambda: [events.put(json.loads(line)) for line in pipe.stdout],
                              daemon=True)
    reader.start()
    sid = 0

    def send(cmd, **kw):
        print(json.dumps(dict(cmd=cmd, sid=sid, **kw), ensure_ascii=False), file=pipe.stdin, flush=True)

    def receive(event, limit=48):
        nonlocal sid
        start = time.monotonic()
        samples = []
        while True:
            msg = events.get(timeout=max(.01, limit-(time.monotonic()-start)))
            sid = msg["sid"]
            ms = int(1000*(time.monotonic()-start))
            if msg["event"] in ("notice", "chatCancelled", "failed"):
                raise RuntimeError(str(msg))
            if msg["event"] in ("chatPreview", "preview"):
                samples.append(ms)
            if msg["event"] == event:
                if event in ("chatResult", "result"):
                    result = msg.get("result", msg)
                    print(json.dumps(dict(event=event, provider=result["provider"], previews=samples,
                                          ms=ms, text=result.get("text") or result.get("headline"),
                                          warning=result["warning"]), ensure_ascii=False), flush=True)
                    assert result["provider"] == "codex" and samples
                return msg

    try:
        send("hello")
        cid = receive("hello")["conversation_id"]
        models = receive("models")
        assert models["items"]
        print("可用模型", len(models["items"]), models["preferred"], models["effort"], flush=True)
        send("options", model=models["preferred"], effort=models["effort"], online=True)
        assert receive("options")["online"]
        send("context", goal="只演示首批功能，导出交期不作承诺。", documents=[
            dict(id="scope", name="交付范围.md", text="松鹤试点首批包含登录和订单查询，批量导出尚在评估。", kind="project"),
            dict(id="private", name="单独查阅", text="不参与生成", kind="private")])
        receive("context")
        send("chat", text="我们把这次沟通的内部代号定为白帆。请结合资料帮我准备两句开场白。")
        response = receive("chatResult")
        assert "登录" in response["text"] or "查询" in response["text"]
        send("chat", text="我们刚才约定的内部代号是什么？请先给出代号，再单独写一句精简后的开场白。")
        response = receive("chatResult")
        assert "白帆" in response["text"]
        other = next((item for item in models["items"] if item["id"] != models["preferred"]
                      and "luna" in item["id"] and "low" in item["efforts"]), None)
        if other:
            send("options", online=True, model=other["id"], effort="low")
            choice = receive("options")
            assert choice["online"] and choice["model"] == other["id"]
            print("改用", choice["model"], choice["effort"], flush=True)
        send("chat", text="沿用刚才的内部代号，请写一句带代号的开场，保留不承诺导出日期的限制。")
        response = receive("chatResult")
        assert "白帆" in response["text"] and "导出" in response["text"]
        send("options", model=models["preferred"], effort=models["effort"], online=True)
        assert receive("options")["model"] == models["preferred"]
        send("start", source="text")
        first = receive("started")
        assert first["conversation_id"] == cid
        send("turn", speaker="other", text="请把确认的功能列成清单。")
        receive("turn")
        send("stop")
        assert receive("stopped")["total"] == 1
        send("start", source="text")
        second = receive("started")
        assert second["conversation_id"] == cid and second["sid"] > first["sid"]
        send("turn", speaker="me", text="我答应会后把清单发给财务。")
        receive("turn")
        send("stop")
        assert receive("stopped")["total"] == 2
        send("chat", text="我在现场实际承诺了什么？请引用原话。")
        response = receive("chatResult")
        assert "财务" in response["text"] and "白帆" not in response["text"]
        print("多轮、资料、停听后实际承诺核验通过。", flush=True)
    finally:
        pipe.stdin.close()
        pipe.wait(timeout=10)
        reader.join(2)
        pipe.stdout.close()


if __name__ == "__main__":
    main()
