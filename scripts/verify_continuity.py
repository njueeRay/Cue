"""Cue 0.4 私有 stdio 集成回放。默认离线，不打开音频设备。

.venv/bin/python -B -m scripts.verify_continuity [--codex]
--codex 先验证离线链路，再用新进程仅重放同一条合成问题。
输出逐行 JSON，at_ms 相对各子进程启动，提示延时相对转换后的语音尾音。
"""
import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic, sleep

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.asr import _SNAPSHOT
from engine.live_check import MY_LINE, QUESTION, similarity
from scripts.verify_replay import convert, speech
from scripts.verify_voice import FRAME, Failure, check


def report(event, **fields):
    print(json.dumps(dict(event=event, **fields), ensure_ascii=False), flush=True)


def environment(home, online):
    # 默认 SenseVoice 在项目内。Whisper 的显式路径及备用快照仍按原 HOME 解析。
    env = dict(os.environ, HOME=str(home), PYTHONNOUSERSITE="1", HF_HUB_OFFLINE="1")
    if env.get("CUE_MODEL_DIR"):
        env["CUE_MODEL_DIR"] = str(Path(env["CUE_MODEL_DIR"]).expanduser().absolute())
    elif _SNAPSHOT.is_dir():
        link = home / _SNAPSHOT.relative_to(Path.home())
        link.parent.mkdir(parents=True)
        link.symlink_to(_SNAPSHOT, target_is_directory=True)
    if online:
        original = Path(env.get("CODEX_HOME") or Path.home() / ".codex")
        env["CODEX_HOME"] = str(original.expanduser().absolute())
        env["PATH"] = str(Path.home() / ".local/bin") + os.pathsep + env.get("PATH", "")
    else:
        # hello 会探测登录。bridge 优先查找 HOME/.local/bin，其次才是全局目录。
        binary = home / ".local/bin/codex"
        binary.parent.mkdir(parents=True)
        binary.symlink_to("/usr/bin/false")
        env["PATH"] = f"{binary.parent}:/usr/bin:/bin"
        env["CODEX_HOME"] = str(home / ".codex")
    return env


class Engine:
    def __init__(self, proc, online):
        self.proc = proc
        self.online = online
        self.origin = monotonic()
        self.sid = None
        self.turns = []
        self.automatic = []
        self.chats = 0
        self.events = Queue()
        Thread(target=self.read, daemon=True).start()

    def read(self):
        # 独立读管道，按到达时刻计时，避免送帧及主线程处理影响指标。
        for line in self.proc.stdout:
            self.events.put((monotonic(), line))
        self.events.put((monotonic(), b""))

    def send(self, cmd, **fields):
        if self.online:
            check(cmd in {"hello", "options", "start", "pcm", "stop"}, "拒绝发送额外资料")
        if cmd != "hello":
            fields.setdefault("sid", self.sid)
        self.proc.stdin.write((json.dumps(dict(cmd=cmd, **fields)) + "\n").encode())
        self.proc.stdin.flush()

    def wait(self, *expected, timeout=15):
        deadline = monotonic() + timeout
        while True:
            try:
                ts, line = self.events.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                raise Failure(f"等待 {'/'.join(expected)} 超时，sid={self.sid}") from None
            check(line, "引擎在返回 " + "/".join(expected) + " 前退出")
            msg = json.loads(line)
            kind = msg["event"]
            sid = msg["sid"]
            brief = {k: msg[k] for k in (
                "sid", "conversation_id", "state", "serial", "focus", "action", "channel",
                "automatic", "online", "auto", "auto_codex", "model", "effort", "provider",
                "available", "source", "keep", "start_count", "resumed", "paused", "count",
                "total", "timeout", "asr_issues", "save_failed", "rev", "pinned", "queued",
            ) if k in msg}
            if kind == "context":
                brief["kinds"] = [d["kind"] for d in msg["documents"]]
            if kind == "turn":
                brief.update(msg["turn"])
            if kind in ("asr", "notice", "fatal", "failed"):
                brief["message"] = msg["message"]
            if kind == "chatResult":
                brief["chars"] = len(msg["text"])
            if kind == "stopped":
                brief["saved"] = bool(msg["saved"])
            if "result" in msg:
                result = msg["result"]
                brief.update(provider=result.get("provider"), chars=len(result["headline"]),
                             warning=bool(result.get("warning")), engine_ms=msg.get("ms"))
            report(kind, at_ms=round((ts - self.origin) * 1000), **brief)
            if kind == "hello" and self.sid is None:
                self.sid = sid
            elif kind == "started" and kind in expected:
                check(sid > self.sid, "开听没有递增 sid")
                self.sid = sid
            check(sid == self.sid, "引擎回传过期或意外 sid")
            if kind in ("focus", "cleared") and kind not in expected:
                continue
            if kind == "asr" and msg["state"] == "loading":
                continue
            check(kind in expected, f"预期 {'/'.join(expected)}，收到 {kind}")
            return ts, msg

    def hello(self):
        self.send("hello")
        self.conversation = self.wait("hello")[1]["conversation_id"]
        check(self.conversation, "缺少对话标识")
        auth = self.wait("auth")[1]
        check(auth["available"] is self.online, "登录态与指定模式不符")
        models = self.wait("models", timeout=45)[1]
        model = models["preferred"]
        if self.online:
            check(model and model in [m["id"] for m in models["items"]], "无可用的首选模型")
        self.options = dict(auto=True, online=self.online, auto_codex=self.online, keep=False,
                            model=model, effort=models["effort"])
        self.send("options", **self.options)
        effective = self.wait("options")[1]
        check(all(effective[k] == v for k, v in self.options.items()),
              "自动提示、服务或留存设置不符")

    def start(self, start_count=0, resume=False):
        if resume:
            self.send("resume")
        else:
            self.send("start", source="both", language="zh", **self.options)
        _, event = self.wait("started")
        check(event["conversation_id"] == self.conversation and event["resumed"] is resume,
              "对话断开或恢复状态不符")
        check(event["source"] == "both" and all(event[k] == v for k, v in self.options.items()),
              "双路、自动提示或服务状态不符")
        check(self.wait("asr", timeout=45)[1]["state"] == "ready", "ASR 未就绪")
        check(event["start_count"] == start_count, "开听前的累计转写数不符")

    def stop(self, count, total, pause=False):
        self.send("pause" if pause else "stop")
        self.wait("draining")
        _, event = self.wait("stopped", timeout=20)
        check(event["paused"] is pause and (event["count"], event["total"]) == (count, total),
              "暂停状态、分段或累计转写数异常")
        check(not any(event[k] for k in ("timeout", "saved", "save_failed", "asr_issues")),
              "收尾超时、意外保存或识别异常")


@contextmanager
def engine(online=False):
    with tempfile.TemporaryDirectory(prefix="cue-replay-") as tmp:
        home = Path(tmp)
        command = [str(ROOT / ".venv/bin/python"), "-B", "-m", "engine.session"]
        with subprocess.Popen(command, cwd=ROOT, env=environment(home, online),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            client = Engine(proc, online)
            try:
                client.hello()
                yield client
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise Failure("引擎未随 stdin 关闭而退出") from None
            check(proc.returncode == 0 and not client.events.get(timeout=3)[1],
                  "引擎退出异常或有未消费的事件")
        check(not (home / "Library/Application Support/Cue/History").exists(), "意外创建历史")


def clip(channel, text):
    # 原生转换可能截掉不足一帧的末尾。先补静音，再从转换后的 PCM 测量尾音。
    signal = np.pad(speech(text), (0, 48000))
    tracks = {ch: convert(ch, signal if ch == channel else np.zeros_like(signal))
              for ch in ("system", "mic")}
    length = max(map(len, tracks.values()))
    pcm = np.frombuffer(tracks[channel], dtype="<i2").reshape(-1, 320)
    voiced = np.flatnonzero(pcm.std(axis=1) >= 150)
    check(voiced.size and not any(tracks["mic" if channel == "system" else "system"]),
          "原生转换后信号或静音轨异常")
    return {ch: data.ljust(length, b"\0") for ch, data in tracks.items()}, int(voiced[-1] + 1) * 640


def play(client, audio, channel, text, turn_id):
    tracks, end = audio
    if client.online:
        check(channel == "system" and text == QUESTION and turn_id == 1 and not client.turns
              and not any(tracks["mic"]), "仅允许单条固定合成问题")
    length = len(tracks[channel])
    origin = monotonic()
    for offset in range(0, length, FRAME):
        sleep(max(0, origin + (offset + FRAME) / 32000 - monotonic()))
        if offset < end <= offset + FRAME:
            tail = monotonic() - (offset + FRAME - end) / 32000
        for ch, data in tracks.items():
            client.send("pcm", channel=ch, data=base64.b64encode(data[offset:offset+FRAME]).decode())
    ts, event = client.wait("turn", timeout=35)
    turn = event["turn"]
    speaker = "other" if channel == "system" else "me"
    score = similarity(turn["text"], text)
    report("recognition", sid=client.sid, id=turn["id"], score=score, frames_per_track=length // FRAME,
           transcript_ms=round((ts - tail) * 1000))
    check(event["channel"] == channel and turn["speaker"] == speaker and turn["id"] == turn_id,
          "声道、说话人或转写编号不符")
    check(score >= (100 if text == QUESTION else 90), "转写偏离固定合成句")
    client.turns.append(turn)
    return tail


PROJECT = dict(id="p", kind="project", name="试点.md", text="项目按时交付以蓝桥清单为准，先核对验收范围。")
DOCUMENTS = [
    PROJECT,
    dict(id="j", kind="job", name="招聘.md", text="岗位要求独立负责星港项目交付。"),
    dict(id="s", kind="private", name="内部.md", text="项目按时交付的内部代号是紫杉。"),
]
FOLLOW = "我们什么时候可以验收？"
PRIVATE = "白桦是我的私聊标记，下一句怎么说？"


def chat(client, text):
    client.send("chat", text=text)
    _, pending = client.wait("chatPending")
    check(pending["text"] == text, "聊天输入不匹配")
    while True:
        _, reply = client.wait("chatPreview", "chatResult")
        check(reply["serial"] == pending["serial"] and reply["text"].strip(), "聊天回复错位或为空")
        check("紫杉" not in reply["text"], "聊天泄露私密资料")
        if reply["event"] == "chatResult":
            check(reply["provider"] == "local" and "失败" not in reply.get("warning", ""),
                  "聊天失败或未走本地")
            client.chats += 1
            return reply["text"]


def recap(client):
    text = chat(client, "请复盘所有现场原话。")
    # 使用实际转写，兼容 ASR 的简繁体、标点差异，重复提问也必须各保留一次。
    expected = [t["text"] for t in client.turns]
    check(all(text.count(line) == expected.count(line) for line in set(expected)),
          "纪要遗漏或重复了现场转写")
    check(not any(word in text for word in ("白桦", "蓝桥", "星港", "过期发言")),
          "纪要混入私聊、资料或过期发言")
    report("recap_ok", sid=client.sid, matched_ids=[t["id"] for t in client.turns])


def prompt(client, audio, text, turn_id):
    tail = play(client, audio, "system", text, turn_id)
    pending_at, pending = client.wait("pending")
    check(pending["automatic"] and pending["action"] == "cue" and pending["focus"] == turn_id
          and pending["online"] is client.online, "自动触发的目标、方式或服务不符")
    timings = {}
    while True:
        ts, event = client.wait("draft", "preview", "result", timeout=60 if client.online else 10)
        check(event["serial"] == pending["serial"] and event["focus"] == turn_id,
              "提示结果没有绑定当前问题")
        answer = event["result"]
        check(answer["headline"].strip(), "空提示")
        content = json.dumps(answer, ensure_ascii=False)
        check(not any(word in content for word in ("紫杉", "星港", "白桦")),
              "提示混入私聊、私密或招聘资料")
        timings.setdefault(event["event"], round((ts - tail) * 1000))
        if event["event"] == "result":
            break
    report("latency", sid=client.sid, focus=turn_id, provider=answer["provider"],
           pending_ms=round((pending_at - tail) * 1000), draft_ms=timings.get("draft"),
           first_preview_ms=timings.get("preview"), final_ms=timings["result"],
           pending_to_final_ms=round((ts - pending_at) * 1000), engine_ms=event.get("ms"),
           document=answer.get("document"), headline=answer["headline"])
    check(tail <= pending_at <= ts, "提示时间顺序异常")
    check(answer["provider"] == ("codex" if client.online else "local"), "提示服务发生回退")
    if not client.online:
        check(answer.get("document") == PROJECT["name"] and "蓝桥" in answer["source"],
              "本地提示未引用正确的项目资料")
    client.automatic.append(pending["focus"])


def stale(client, old_sid, pcm):
    # 同一根管道串行处理。用当前 options 确认已经越过旧命令，无需猜测等待时长。
    for offset in range(0, len(pcm), FRAME):
        client.send("pcm", sid=old_sid, channel="mic",
                    data=base64.b64encode(pcm[offset:offset+FRAME]).decode())
    client.send("turn", sid=old_sid, speaker="other", text="过期发言不应出现。")
    client.send("chat", sid=old_sid, text=PRIVATE)
    client.send("stop", sid=old_sid)
    client.send("reset", sid=old_sid)
    client.send("start", sid=old_sid, source="text", language="zh", **client.options)
    client.send("options", **client.options)
    client.wait("options")
    report("stale_probe", old_sid=old_sid, sid=client.sid, mic_frames=len(pcm) // FRAME,
           commands=["pcm", "turn", "chat", "stop", "reset", "start"])


def offline(question):
    reply = clip("mic", MY_LINE)
    follow = clip("system", FOLLOW)
    with engine() as client:
        chat(client, "下午讨论试点，怎么准备交付沟通？")
        context = dict(goal="确定验收范围", policy="decision", documents=DOCUMENTS)
        client.send("context", **context)
        _, snapshot = client.wait("context")
        check(snapshot["rev"] > 0 and all(snapshot[k] == v for k, v in context.items()),
              "重点、用途或资料回读不符")
        client.start()
        sid = client.sid
        prompt(client, question, QUESTION, 1)
        chat(client, PRIVATE)
        play(client, reply, "mic", MY_LINE, 2)
        client.stop(2, 2, pause=True)

        client.start(resume=True)
        stale(client, sid, reply[0]["mic"])
        prompt(client, follow, FOLLOW, 3)
        # 暂停、恢复属于同一段，只有再次 start 才重设计数基线。
        client.stop(3, 3)
        sid = client.sid
        recap(client)

        client.start(start_count=3)
        stale(client, sid, reply[0]["mic"])
        prompt(client, question, QUESTION, 4)
        client.stop(1, 4)
        recap(client)
    report("offline_ok", turns=len(client.turns), automatic=client.automatic,
           chats=client.chats, stale_discarded=True, history=False)


def codex(question):
    # 新的 HOME、进程、对话，无 chat、context、补录或本人发言。
    with engine(online=True) as client:
        client.start()
        prompt(client, question, QUESTION, 1)
        client.stop(1, 1)
    report("codex_ok", turns=len(client.turns), automatic=client.automatic, history=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--codex", action="store_true", help="另起引擎，用固定合成问题触发一次真实自动提示")
    args = parser.parse_args()
    os.chdir(ROOT)
    tempfile.tempdir = str(ROOT / ".cache")
    try:
        question = clip("system", QUESTION)
        offline(question)
        if args.codex:
            codex(question)
    except (Failure, OSError, subprocess.SubprocessError, KeyError, ValueError, Empty) as exc:
        report("error", reason=str(exc), kind=type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
