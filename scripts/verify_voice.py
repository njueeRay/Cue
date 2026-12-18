"""macOS 合成语音集成测试。默认本地，--codex 只对两条固定问题启用 Codex。"""

import argparse
import base64
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
import time
import wave

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np

from engine.coach import suggest
from engine.codex_bridge import available
from engine.session import Session, normalize


CASES = {
    "meeting": "请问这个项目怎么确保按时交付？",
    "interview": "请问你怎么应对项目中的挑战？",
}
FRAME = 3200  # 16 kHz × 100 ms × 2 bytes
VARIANTS = str.maketrans("請問這個項麼時應對戰", "请问这个项么时应对战")


class Failure(Exception):
    """只允许输出脚本自身的固定诊断信息。"""


def check(condition, message):
    if not condition:
        raise Failure(message)


def synthesize(question):
    with tempfile.TemporaryDirectory(prefix="cue-voice-") as tmp:
        src, dst = Path(tmp) / "test.aiff", Path(tmp) / "test.wav"
        for command in (
            ["/usr/bin/say", "-v", "Tingting", "-o", str(src), question],
            ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
             str(src), str(dst)],
        ):
            subprocess.run(command, check=True, timeout=20, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"})
        with wave.open(str(dst)) as wav:
            check((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2),
                  "转换后的音频格式错误")
            pcm = wav.readframes(wav.getnframes())
    # 以最后一个超过 ASR 能量门限的 20 ms 窗口末端为尾音。
    samples = np.frombuffer(pcm, dtype="<i2")
    windows = np.pad(samples, (0, -len(samples) % 320)).reshape(-1, 320)
    voiced = np.flatnonzero(windows.std(axis=1) >= 150)
    check(voiced.size, "合成音为空")
    return pcm[:int(voiced[-1] + 1) * 640]


def verify(mode, question, cloud):
    pcm = synthesize(question)
    events = Queue()

    def matches(text):
        # Whisper 可能输出繁体。仅放宽两道题的简繁体和标点差异。
        return normalize(text.translate(VARIANTS)) == normalize(question)

    def generate(**kwargs):
        if kwargs["online"]:
            turns = kwargs["turns"]
            check(cloud and kwargs["action"] == "cue" and kwargs["mode"] == mode
                  and not kwargs["goal"] and not kwargs["notes"] and len(turns) == 1
                  and turns[0]["speaker"] == "other" and turns[0]["text"] == kwargs["focus"]
                  and matches(kwargs["focus"]),
                  "拒绝发送非预设问题")
        return suggest(**kwargs)

    session = Session(lambda event: events.put((time.monotonic(), event)), generate=generate, warm=True)

    def send(cmd, **data):
        session.handle(dict(cmd=cmd, sid=session.sid, **data))

    def wait(name, timeout=15):
        deadline = time.monotonic() + timeout
        while True:
            try:
                ts, event = events.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                raise Failure(f"等待 {name} 超时") from None
            kind = event["event"]
            if kind == "asr":
                check(event["state"] not in ("warning", "error"), "ASR 报警或失败")
                kind = event["state"]
            if kind in ("loading", "cleared"):
                continue
            check(kind in name.split("|"), f"预期 {name}，实际为 {kind}")
            return ts, event

    try:
        send("start", mode=mode, source="system", language="zh", auto=True, online=cloud, auto_codex=cloud)
        _, started = wait("started")
        check(started["online"] == cloud, "未能启用所选服务")
        wait("ready", 45)
        # 按采集时钟实时送帧，补齐最后一帧并继续送静音，依赖自然断句。
        stream = pcm + bytes(-len(pcm) % FRAME + 6 * FRAME)
        start = time.monotonic()
        tail = start + len(pcm) / 32000
        for pos in range(0, len(stream), FRAME):
            frame = base64.b64encode(stream[pos:pos + FRAME]).decode("ascii")
            time.sleep(max(0, start + (pos + FRAME) / 32000 - time.monotonic()))
            send("pcm", channel="system", data=frame)

        transcribed, event = wait("turn", 35)
        turn = event["turn"]
        check(event["channel"] == "system" and turn["speaker"] == "other", "发言归属错误")
        check(matches(turn["text"]), "转写与固定问题不匹配")
        _, pending = wait("pending")
        check(pending["action"] == "cue" and pending["focus"] == turn["id"], "未自动触发")
        first, event = wait("draft|result", 25)
        first_kind = event["event"]
        final = first
        previews = []
        if first_kind == "draft":
            check(event["result"]["headline"].strip(), "首条提示为空")
            while True:
                final, event = wait("preview|result", 45)
                if event["event"] == "result":
                    break
                previews.append(round((final - tail) * 1000))
        result = event["result"]
        check(event["action"] == "cue" and result["headline"].strip() and result["points"],
              "最终提示不完整")
        check(tail <= transcribed <= first <= final, "事件顺序异常")
        send("stop")
        wait("draining")
        _, stopped = wait("stopped")
        check(not stopped["timeout"] and stopped["count"] == 1, "停止超时或转写条数异常")
        send("options", online=False, auto=False)
        check(not wait("options")[1]["online"], "未切回本地")
        send("ask", action="recap")
        check(wait("pending")[1]["action"] == "recap", "未触发复盘")
        _, event = wait("result")
        recap = event["result"]
        check(event["action"] == "recap" and recap["provider"] == "local"
              and recap["headline"].strip() and recap["points"], "本地复盘失败")
        provider = result["provider"]
        check(provider in ("local", "codex"), "未知提示来源")
        print(json.dumps(dict(
            mode=mode, question=question, transcript=turn["text"], provider=provider, auto=True,
            headline=result["headline"], stream_ms=previews,
            transcript_ms=round((transcribed - tail) * 1000),
            first_ms=round((first - tail) * 1000), first_event=first_kind,
            final_ms=round((final - tail) * 1000), stopped=True, recap="local",
        ), ensure_ascii=False), flush=True)
        check(provider == ("codex" if cloud else "local"), "提示服务发生回退")
        check(not cloud or (previews and previews[0] < round((final - tail) * 1000)), "缺少可读增量")
    finally:
        send("reset")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true", help="仅自动提示使用本机 Codex 登录态")
    args = parser.parse_args()
    if args.codex and not available():
        print("未找到 ChatGPT 登录态，未发起请求", file=sys.stderr)
        return 2
    failed = False
    for mode, question in CASES.items():
        try:
            verify(mode, question, args.codex)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, Failure) else type(exc).__name__
            print(f"{mode} 验证失败，{reason}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
