"""Explicit, bounded, physical audio test. Only a recognized fixed question leaves the Mac."""
import json
import math
import base64
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from array import array
from difflib import SequenceMatcher

from .session import Session, normalize
from .coach import suggest

QUESTION = "请问这个项目怎么确保按时交付？"
REFERENCE = "今天我们先确认验收清单。"
MY_LINE = "我来负责订单查询，周五可以验收。"


def similarity(text, target):
    basic = text.translate(str.maketrans("請問這個項麼時應對戰負責訂單詢週驗", "请问这个项么时应对战负责订单询周验"))
    return round(100 * SequenceMatcher(None, normalize(basic), normalize(target)).ratio())


class Check(Session):
    """Separate process mode. Do not record audio, transcripts or any generated text."""
    def __init__(self, emit, path=None, playback_only=False):
        self.playback_only = playback_only
        self.origin = time.monotonic()
        self.raw_emit = emit
        self.out = None
        self.playback = None
        self.metrics = {}
        self.used = False
        self.armed = False
        self.expected_id = None
        self.path = path or Path("output") / f"live-{os.getpid()}.jsonl"
        super().__init__(self.track, self.generate_check, warm=True)
        self.record("ready", playback_only=playback_only)

    def record(self, event, **values):
        if not self.out:
            self.path.parent.mkdir(exist_ok=True, parents=True)
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            self.out = os.fdopen(fd, "w", buffering=1)
        self.out.write(json.dumps(dict(ms=round((time.monotonic()-self.origin)*1000), event=event, **values)) + "\n")

    def track(self, msg):
        event = msg["event"]
        safe = {}
        if event == "turn":
            turn = msg["turn"]
            safe.update(channel=msg["channel"], speaker=turn["speaker"], id=turn["id"],
                        chars=len(turn["text"]), question=similarity(turn["text"], QUESTION),
                        mic_phrase=similarity(turn["text"], MY_LINE), reference=similarity(turn["text"], REFERENCE))
        elif event in ("draft", "preview", "result", "pending", "failed", "cleared"):
            result = msg.get("result", {})
            safe.update(focus=msg["focus"], provider=result.get("provider"), elapsed=msg.get("ms"),
                        online=msg.get("online"), auto=msg.get("automatic"),
                        warning=bool(result.get("warning")), chars=len(result.get("headline", "")))
        elif event == "echo":
            safe.update(partial=msg["partial"])
        elif event == "asr":
            safe.update(state=msg["state"])
        elif event == "models":
            safe.update(count=len(msg["items"]))
        elif event == "started":
            safe.update(model=msg["model"], effort=msg["effort"], online=msg["online"], auto=msg["auto"])
        elif event == "stopped":
            safe.update(count=msg["count"], saved=bool(msg["saved"]), timeout=msg["timeout"])
        self.record(event, **safe)
        self.raw_emit(msg)

    def heard(self, sid, channel, text, span=None):
        if span and self.sid == sid:
            self.record("decoded", channel=channel, chars=len(text), reference=similarity(text, REFERENCE),
                        question=similarity(text, QUESTION),
                        mic_phrase=similarity(text, MY_LINE), start=round(1000*(span[0]-self.origin)),
                        end=round(1000*(span[1]-self.origin)))
        super().heard(sid, channel, text, span)

    def generate_check(self, **kwargs):
        if kwargs["online"]:
            if similarity(kwargs["focus"], QUESTION) != 100:
                raise ValueError("Only the fixed test question is allowed")
            kwargs.update(goal="", notes="", focus=QUESTION, turns=[dict(speaker="other", text=QUESTION)])
        return suggest(**kwargs)

    def request(self, action, selected=None, delay=0, automatic=False):
        if not automatic or action != "cue":
            return
        target = self.turns[-1]
        if (not self.armed or self.expected_id or target["speaker"] != "other"
                or similarity(target["text"], QUESTION) != 100):
            self.record("would_trigger_local_only", focus=selected)
            return
        self.expected_id = selected
        super().request(action, selected, delay, automatic)

    def handle(self, msg):
        cmd = msg.get("cmd")
        if cmd == "start":
            if self.used:
                return
            self.used = True
            if self.playback_only:
                msg = dict(cmd="start", source="system", language="zh")
            else:
                msg = dict(msg, source="both", mode="meeting", auto=True, auto_codex=True, keep=False,
                           notes="", goal="", language="zh")
        elif cmd in ("hello", "models"):
            if self.playback_only:
                if cmd == "hello":
                    self.send("hello", available=False)
                return
        elif msg.get("sid") != self.sid:
            return
        elif cmd == "play" and not self.playback_only and self.active and not self.armed:
            self.armed = True
            self.record("prompt_start")
            self.playback = subprocess.Popen(["/usr/bin/say", "-v", "Tingting", QUESTION],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
            def finish_playback():
                self.record("prompt_end", code=self.playback.wait())
            threading.Thread(target=finish_playback, daemon=True).start()
            return
        elif cmd == "meter":
            channel = msg["channel"]
            if channel in ("mic", "system") and msg["state"] in ("running","connecting","error","ended"):
                # Native status only. Do not forward arbitrary device names.
                reason = str(msg.get("reason",""))
                code = re.search(r"OSStatus (-?\d+)", reason)
                self.record("device", channel=channel, state=msg["state"], code=int(code[1]) if code else None,
                            tap="Core Audio" in reason, permission="授权" in reason or "访问受限" in reason)
            return
        elif cmd == "marker":
            if msg.get("name") in ("video", "mic", "reference", "stream", "render", "released", "deadline"):
                self.record(msg["name"])
            return
        elif cmd == "pcm" and self.active:
            raw = array("h",base64.b64decode(msg["data"],validate=True))
            rms = math.sqrt(sum(i*i for i in raw) / max(len(raw),1))
            channel = msg["channel"]
            count, peak, last = self.metrics.get(channel, (0, 0, 0))
            count += 1
            if rms >= 150:
                last = round((time.monotonic()-self.origin)*1000)
            peak = max(peak, int(rms))
            if count == 1 or count % 20 == 0:
                self.record("level", channel=channel, frames=count, peak=peak, last_signal=last)
                peak = 0
            self.metrics[channel] = count, peak, last
        elif cmd not in ("stop","flush","cancel","gap"):
            return
        if cmd == "stop" and self.playback and self.playback.poll() is None:
            self.playback.terminate()
        super().handle(msg)
