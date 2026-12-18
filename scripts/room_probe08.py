"""显式执行 --live。合成数据经真实 Workspace 和 SDK。只保存不含原文的统计。"""
import argparse
from collections import Counter
import json
import threading
import time
from unittest.mock import patch

from engine.workspace import Workspace
from engine.participant import Participant


def check(predicate, rule):
    if not predicate:
        raise RuntimeError(rule)


def run():
    events, opened, sent, closed = [], [], [], []
    changes = threading.Condition()
    def receive(row):
        with changes:
            events.append((time.monotonic(), row))
            changes.notify_all()

    agent = Participant()
    w = Workspace(receive, agent=agent)
    def command(kind, **data):
        w.handle(dict(cmd=kind, sid=w.sid, **data))

    rows = []
    rejected = []
    def room(op, *, expected=(), deny=False, **data):
        before = len(sent)
        t = time.monotonic()
        start = len(events)
        command("room", op=op, requestId=str(start), **data)
        def messages():
            return events[start:]
        acks = [r for _,r in messages() if r["event"] == "roomAck"]
        check(len(acks) == 1 and acks[0]["ok"] is not deny, "roomAck")
        if deny:
            check(before == len(sent) and not any(
                row["event"] == "roomPost" for _, row in messages()), "denial must not enqueue")
            rejected.append(op)
            return
        if "serial" not in acks[0]:
            check(before == len(sent), "unexpected model turn")
            return
        def replies():
            return [(at, r) for at,r in messages() if r["event"] == "roomReply"]
        with changes:
            check(changes.wait_for(lambda: any(r["status"] in ("done","failed","cancelled")
                                                for _,r in replies()), timeout=90), "timed out")
        end, final = replies()[-1]
        check(final["status"] == "done" and len(sent) == before+1, "completion")
        output = final["text"]
        if op == "review":
            check("第 2、7 题曾求助" in output, "personal review")
        if op in ("submit", "begin", "skip"):
            check(output.count("？") + output.count("?") == 1, "one question")
        prompt = sent[-1]["input"][0]["text"]
        allowed = [token for token in TOKENS if token in prompt]
        check(allowed == list(expected) and "PREFERENCE_PRIVATE" not in prompt and
              "ORAL_DRAFT" not in prompt and
              "HELP_PRIVATE" not in prompt and "曾求助" not in prompt, "allowed projection")
        first = next(at for at,r in replies() if r["text"])
        rows.append(dict(op=op, checkCount=len(TOKENS), present=[TOKENS.index(tok) for tok in allowed],
                         firstMs=round(1000*(first-t)), totalMs=round(1000*(end-t)), chars=len(output)))

    try:
        c = agent._connect()
        model, effort = agent.live_options("", "")
        command("options", model=model, effort=effort, preference="PREFERENCE_PRIVATE")
        # 一次真实私人对话先进入 Workspace；不用偏好字段模拟历史。
        command("start", source="text")
        command("chat", text="这是私人合成测试，只答收到。" + TOKENS[0])
        w.chat_thread.join(90)
        check(not w.chat_busy and any(TOKENS[0] in msg.text for msg in w.messages), "private chat")
        check(any(row['event']=="chatResult" for _,row in events), "private completion")
        command("context", documents=[dict(id="public", name="brief", text=TOKENS[2], kind="project")])
        write, raw = c._proc.stdin.write, c._request_raw
        def capture(line):
            msg = json.loads(line)
            if msg.get("method") == "turn/start":
                params = msg["params"]
                check(len(params["input"]) == 1 and params["input"][0]["type"] == "text"
                      and params["environments"] == [], "text only")
                sent.append(params)
            return write(line)

        def observe(method, params=None):
            r = raw(method, params)
            if method == "thread/start":
                config = params["config"]
                check(config["web_search"] == "disabled" and not params["dynamicTools"]
                      and not params["selectedCapabilityRoots"] and not config["skills"]["include_instructions"]
                      and not config["plugins"]["_default"]["enabled"]
                      and all(not opt["enabled"] for opt in config["mcp_servers"].values())
                      and r["thread"]["ephemeral"] and r["thread"].get("turns") == []
                      and r["sandbox"]["type"] == "readOnly"
                      and not r["sandbox"]["networkAccess"] and r["approvalPolicy"] == "never", "permission")
                opened.append(r["thread"]["id"])
            if method == "thread/unsubscribe":
                closed.append(params["threadId"])
            return r

        with patch.object(c._proc.stdin,"write",capture), patch.object(c,"_request_raw",observe):
            def join(**data):
                room("join", name="评审", role="核对测试", revision=w.rev, **data)
            def send(i, expected=()):
                room("send", targets=[i], replyTo=i, text="这是合成检查，请只回收到。",
                     draft=TOKENS[4], expected=expected)
            join()
            send(1)
            join(topic=TOKENS[1], docs=["public"], channels=["system"], history=TOKENS[5])
            begin = time.monotonic()
            time.sleep(.04)
            w.append("other", TOKENS[3], "system", span=(begin, time.monotonic()))
            send(2, [TOKENS[i] for i in (1,2,3,5)])
            room("pause", id=2)
            room("send", targets=[2], replyTo=2, text="禁止投递", deny=True)
            send(1)
            room("leave", id=2)
            room("send", targets=[2], replyTo=2, text="禁止投递", deny=True)
            join()
            send(3)
            room("join", name="访谈者", role="围绕如何讲清项目，轮流练习。每题只写一个短问句，以中文问号结尾。复盘写两句话。",
                 topic="端侧语音识别项目", practice=True, revision=w.rev)
            room("begin", id=4, step=0)
            for step, text in enumerate(ANSWERS, 1):
                check(w.room.members[4].step == step, "step")
                n = len(sent)
                w.append("me", "ORAL_DRAFT", "mic")
                if step in (2,7):
                    room("help", id=4, step=step, draft="HELP_PRIVATE")
                check(len(sent)==n, "no automatic follow-up")
                if step == 10:
                    room("review", id=4, step=step)
                elif not text:
                    room("skip", id=4, step=step)
                else:
                    room("submit", id=4, step=step, text=text)
            deadline = time.monotonic()+5
            while time.monotonic() < deadline and len(closed) < len(opened):
                time.sleep(.02)
            check(len(opened) == len(set(opened)) == len(sent) == 15 and Counter(opened)==Counter(closed)
                  and opened==[s["threadId"] for s in sent], "thread isolation")
        return dict(passed=True, model=model, effort=effort, matrix=24, opened=len(opened),
                    released=len(closed), privateChat=True, denied=len(rejected), rows=rows)
    finally:
        w.close()


TOKENS = ("private_A8", "topic_B8", "document_C8", "voice_D8", "draft_E8", "history_F8")
ANSWERS = ("我负责开发板部署。", "我先对照离线样例，再用固定数据复测。", "我用端到端延迟和识别字错率评估。", "",
           "量化由同事负责，我只验证最终部署。", "我重新采样并统一了输入格式。", "没有数据前我不会承诺降幅。",
           "我会做回归并分批发布。", "上线后跟踪异常样本，再决定是否回退。", "")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    print(json.dumps(run(), ensure_ascii=False, indent=2))
