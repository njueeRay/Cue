"""桌面引擎入口。Session 仅供单场诊断及旧协议回放使用。"""
import json
import signal
import sys
import threading
import time

from .capture import CaptureRuntime, SOURCES, clean, normalize, speech_key, without_playback
from .turn_policy import ACK, should_nudge


def available():
    from .codex_bridge import available as probe
    return probe()


class Session(CaptureRuntime):
    def __init__(self, emit, generate=None, recognizer=None, delay=.24, history=None, warm=None):
        from .coach import suggest
        self.generate = suggest if generate is None else generate
        self.warm = self.generate is suggest if warm is None else warm
        self.prepared = None
        self.model_list = []
        self.jobs = threading.BoundedSemaphore(3)
        super().__init__(emit, recognizer=recognizer, delay=delay, history=history,
                         clock=lambda: time.monotonic())

    def prepare(self):
        if self.prepared:
            self.prepared.close()
            self.prepared = None
        if self.warm and self.active and self.online:
            from .stream import Prepared
            self.prepared = Prepared(self.model, self.effort)

    def reset(self):
        super().reset()
        self.online = self.auto_codex = False
        self.prepare()
        self.answers = []
        self.model, self.effort = "", "minimal"
        self.mode, self.goal, self.notes = "meeting", "", ""

    def close(self):
        with self.lock:
            self.reset()

    def start(self, msg):
        self.reset()
        self.active = True
        self.mode = "interview" if msg.get("mode") == "interview" else "meeting"
        self.source = msg["source"] if msg.get("source") in SOURCES else "text"
        self.goal, self.notes = clean(msg.get("goal"), 240), clean(msg.get("notes"), 4000)
        self.online = msg.get("online") is True and (self.authenticated if self.authenticated is not None else available())
        self.auto_codex = self.online and msg.get("auto_codex") is True
        self.auto = msg.get("auto") is True
        self.keep = msg.get("keep") is True
        self.model, self.effort = clean(msg.get("model"), 100), clean(msg.get("effort"), 20) or "minimal"
        self.send("started", online=self.online, source=self.source, mode=self.mode,
                  auto=self.auto, keep=self.keep, model=self.model, effort=self.effort)
        self.prepare()
        self.open_asr(msg.get("language"))

    def on_turn(self, turn, channel, action, key):
        speaker, text = turn["speaker"], turn["text"]
        expired = self.focus_id and self.focus_id < self.turns[0]["id"]
        if expired:
            self.invalidate()
            self.focus_id = 0
        self.send("turn", turn=turn, channel=channel, end=self.turn_times[self.count])
        if not self.active:
            return
        if not self.focus_id:
            self.focus_id = self.count
        if action in ("cue", "followup"):
            self.request(action, self.count)
        elif speaker in {"other", "room"} and not ACK.fullmatch(key):
            self.invalidate()
            self.focus_id = self.count
            self.send("cleared", focus=self.count)
            if self.auto and speaker == "other" and should_nudge(text):
                self.request("cue", self.count, self.delay, automatic=True)
        elif speaker == "me" and not any(t["speaker"] != "me" for t in self.turns):
            self.invalidate()
            self.focus_id = self.count
            self.send("cleared", focus=self.count)

    def request(self, action, selected=None, delay=0, automatic=False):
        from .text_checks import usable_focus
        if not self.turns or self.draining or (not self.active and action != "recap"):
            return
        target = next((t for t in reversed(self.turns) if t["id"] == selected), None)
        if selected and not target:
            self.send("notice", message="该条已离开近期记录，请重新选择")
            return
        target = target or self.turns[-1]
        self.invalidate()
        serial, sid = self.serial, self.sid
        self.cancel = cancel = threading.Event()
        if action != "recap":
            self.focus_id = target["id"]
        if action != "recap" and not usable_focus(target["text"]):
            self.send("cleared", focus=target["id"], reason="这句含链接或敏感指令，请删去相关内容后重新提问。")
            return
        use_codex = self.online and (not automatic or self.auto_codex)
        self.send("pending", focus=target["id"], action=action, online=use_codex, serial=serial, model=self.model, automatic=automatic)
        params = dict(mode=self.mode, goal=self.goal, notes=self.notes,
                      model=self.model, effort=self.effort,
                      focus=target["text"], action=action, online=use_codex, cancel=cancel)

        def update(event, **kw):
            with self.lock:
                if self.sid == sid and serial == self.serial and not cancel.is_set():
                    if self.keep and event == "result" and action != "recap":
                        self.answers.append(dict(focus=target["id"], action=action, result=kw["result"]))
                    self.send(event, focus=target["id"], serial=serial, **kw)

        def work():
            if cancel.is_set():
                return
            if not self.jobs.acquire(timeout=1.0):
                update("failed", message="上一条仍在结束，请重试")
                return
            try:
                if cancel.is_set():
                    return
                with self.lock:
                    if cancel.is_set() or sid != self.sid or serial != self.serial:
                        return
                    params["turns"] = self.ordered(self.turns)
                start = time.monotonic()
                if use_codex:
                    with self.lock:
                        if cancel.is_set():
                            return
                        if self.prepared:
                            params["prepared"], self.prepared = self.prepared, None
                    draft = self.generate(**(params | {"online": False}), on_preview=None)
                    update("draft", result=draft)
                    if cancel.is_set():
                        return
                result = self.generate(**params, on_preview=lambda partial: update("preview", result=partial,
                    ms=round(1000 * (time.monotonic() - start))))
                update("result", result=result, action=action, ms=round(1000 * (time.monotonic() - start)))
            except Exception:
                update("failed", message="这一条未能生成，可重试或切换本地模式")
            finally:
                if "prepared" in params:
                    params["prepared"].close()
                self.jobs.release()
                if use_codex:
                    with self.lock:
                        if self.sid == sid and self.serial == serial and not self.prepared:
                            self.prepare()

        self.timer = threading.Timer(delay, work)
        self.timer.daemon = True
        self.timer.start()

    def drain(self):
        self.active, self.draining = False, True
        self.invalidate()
        self.prepare()
        self.send("draining")
        if self.asr:
            self.drain_timer = threading.Timer(12, self.finish, (self.sid, True))
            self.drain_timer.daemon = True
            self.drain_timer.start()
            try:
                self.asr.finish()
            except Exception:
                self.status(self.sid, "error", "语音识别收尾失败，末段语音可能不完整")
        else:
            self.finish(self.sid)

    def finish(self, sid, timeout=False):
        with self.lock:
            if sid != self.sid or not self.draining:
                return
            self.release_asr()
            saved = self.save_pending()
            self.send("stopped", timeout=timeout, count=self.count, saved=saved,
                      save_failed=self.save_failed, asr_issues=self.asr_issues)

    def save_pending(self):
        saved = ""
        if self.keep and self.saved_turns:
            try:
                saved = self.history.save(self.mode, self.ordered(self.saved_turns), list(self.answers))
            except (OSError, ValueError, TypeError):
                self.save_failed = True
                return ""
        self.save_failed = False
        self.saved_turns.clear()
        self.answers.clear()
        return saved

    def probe(self):
        if self.probing:
            return
        self.probing = True

        def load():
            ready = available()
            with self.lock:
                self.authenticated = ready
                self.send("auth", available=ready)
            listing = []
            if ready:
                try:
                    from .stream import models
                    listing = models()
                except Exception:
                    pass
            with self.lock:
                self.model_list = listing
                self.probing = False
                from .stream import preferred
                model, effort = preferred(listing)
                self.send("models", items=listing, preferred=model, effort=effort)
        threading.Thread(target=load, daemon=True).start()

    def handle(self, msg):
        with self.lock:
            cmd = msg.get("cmd")
            if cmd in {"start", "reset"} and msg.get("sid", self.sid) != self.sid:
                return
            if self.save_failed and cmd in {"start", "reset"}:
                if cmd != "reset" or msg.get("discard") is not True or msg.get("sid") != self.sid:
                    self.send("notice", message="本场还未保存，请重试或确认放弃。")
                    return
            if cmd == "hello":
                self.send("hello", available=False)
                self.probe()
            elif cmd == "models":
                self.probe()
            elif cmd == "reset":
                self.reset()
                self.send("reset")
            elif cmd == "start":
                self.start(msg)
            elif msg.get("sid") != self.sid:
                return
            elif cmd == "retrySave" and self.save_failed and not (self.active or self.draining):
                self.send("saveResult", saved=self.save_pending())
            elif cmd in {"history", "read", "delete"} and not (self.active or self.draining):
                self.history_command(cmd, msg)
            elif cmd == "cancel" and not self.draining:
                self.invalidate()
                if not self.prepared:
                    self.prepare()
                self.send("cancelled")
            elif cmd == "stop" and self.active:
                self.drain()
            elif cmd == "ask" and msg.get("action") in {"cue", "followup", "recap"}:
                if msg["action"] == "recap" and self.active:
                    return
                selected = None if msg["action"] == "recap" else msg.get("id") or self.focus_id
                self.request(msg["action"], selected)
            elif cmd == "enableCodex" and self.active and not self.online:
                model = clean(msg.get("model"), 100)
                effort = clean(msg.get("effort"), 20)
                row = next((r for r in self.model_list if r["id"] == model), None)
                if not self.authenticated or not row or (row["efforts"] and effort not in row["efforts"]):
                    self.send("notice", message="所选模型或强度不可用，保留本地模式。")
                    return
                self.invalidate()
                self.online = True
                self.auto_codex = self.auto
                self.model, self.effort = model, effort or "minimal"
                self.prepare()
                self.send("options", auto=self.auto, online=True, model=model, effort=self.effort)
            elif cmd == "options" and not self.draining:
                self.invalidate()
                self.auto = msg.get("auto") is True
                self.online = self.online and msg.get("online") is True
                self.auto_codex = self.online and msg.get("auto_codex", self.auto_codex) is True
                self.model = clean(msg.get("model", self.model), 100)
                self.effort = clean(msg.get("effort", self.effort), 20) or "minimal"
                if not self.online or not self.prepared or self.prepared.key != (self.model, self.effort):
                    self.prepare()
                self.send("options", auto=self.auto, online=self.online, model=self.model, effort=self.effort)
            elif self.active:
                if cmd == "turn":
                    self.append("me" if msg.get("speaker") == "me" else "other",
                                clean(msg.get("text"), 1000), action=msg.get("action"))
                elif cmd in {"gap", "pcm", "flush"} and self.asr:
                    self._audio_input(cmd, msg)


def main():
    from .preview_wire import PreviewWire
    wire = PreviewWire() if sys.argv[1:] == ['--preview-deltas'] else None
    out_lock = threading.Lock()

    def emit(obj):
        with out_lock:
            print(json.dumps(wire.encode(obj) if wire else obj, ensure_ascii=False), flush=True)

    if sys.argv[1:] in (["--live-check"], ["--playback-check"]):
        from .live_check import Check
        session = Check(emit, playback_only=sys.argv[1] == "--playback-check")
    else:
        from .workspace import Workspace
        session = Workspace(emit, search_confirmation=wire is not None)

    def shutdown(*_):
        session.close()
        time.sleep(.75)
        raise SystemExit

    signal.signal(signal.SIGTERM, shutdown)
    for line in sys.stdin:
        try:
            msg = json.loads(line)
            if isinstance(msg, dict):
                session.handle(msg)
        except Exception:
            session.send("notice", message="输入未能处理，请重试")
    session.close()


if __name__ == "__main__":
    main()
