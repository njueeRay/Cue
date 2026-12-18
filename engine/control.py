"""多段收音的会话代数、选择与命令边界。与 CaptureRuntime 配合使用。"""
import threading
from uuid import uuid4


class InteractionControl:
    TURN_LIMIT = 4096

    def __init__(self, *args, **kwargs):
        self.chat_cancel = threading.Event()
        self.chat_id = 0
        self._closed = False
        super().__init__(*args, **kwargs)

    def reset(self):
        self.chat_cancel.set()
        self.chat_id += 1
        self.chat_busy = self.cue_busy = False
        self.operation_id = 0
        super().reset()
        self.conversation_id = uuid4().hex
        self.rev = 0
        self.last_cue = None
        self.pause_requested = self.paused = False
        self.pinned = self.automatic = False
        self.queued = self.start_count = 0
        self.auto_since = float("inf")
        self.language = "zh"

    def begin_capture(self, resumed, **fields):
        # sid 是每次收音的代数。私聊以 conversation_id 和 chat_id 为界。
        self.sid += 1
        self.played.clear()
        self.last_spoken = None
        self.paused = self.pause_requested = False
        self.active = True
        self.send("started", source=self.source, start_count=self.start_count, resumed=resumed,
                  conversation_id=self.conversation_id, **fields, **self._options())
        self.focus()
        self.open_asr(self.language)

    def cancel_chat(self):
        self.chat_cancel.set()
        if self.chat_busy:
            self.chat_busy = False
            self.send("chatCancelled", serial=self.chat_id)

    def cancel_cue(self, *, focus=None):
        if self.cue_busy:
            self.send("cancelled", serial=self.serial, operationId=self.operation_id,
                      focus=self.focus_id if focus is None else focus)
        self.cue_busy = False
        self.invalidate()

    def _cancel_capture_cue(self):
        # 旧 Conversation 的建议仍与收音同生命周期。
        self.cancel_cue()

    def focus(self):
        self.send("focus", focus=self.focus_id, queued=self.queued, pinned=self.pinned)

    def clear(self, reason=""):
        self.cancel_cue()
        self.last_cue = None
        if self.focus_id:
            self.send("cleared", focus=self.focus_id, reason=reason)

    def find_turn(self, number):
        if type(number) is not int:
            return None
        return next((t for t in reversed(self.turns) if t["id"] == number), None)

    def select(self, number, pinned):
        if not self.find_turn(number):
            self.send("notice", message="原话已不在当前窗口中。")
            return False
        if self.focus_id != number:
            self.clear()
            self.focus_id = number
        self.pinned = pinned
        if self.queued <= number:
            self.queued = 0
        self.focus()
        return True

    def handle(self, msg):
        with self.lock:
            if self._closed:
                return
            cmd = msg.get("cmd")
            if cmd == "hello":
                self.send("hello", conversation_id=self.conversation_id, available=False)
                self.probe()
                return
            if type(msg.get("sid")) is not int or msg.get("sid") != self.sid:
                return
            receipt = {}
            if cmd == "steer":
                target = msg.get("serial", self.chat_id)
                receipt = dict(serial=target if type(target) is int else self.chat_id)
                if type(target) is not int or target != self.chat_id:
                    self.send("notice", requestId=msg.get("requestId"), **receipt,
                              message="这次补充对应的回答已结束，请检查后重新发送。")
                    return
            try:
                self.dispatch(cmd, msg)
            except ValueError as error:
                if cmd in {"context", "chat", "steer", "options", "start", "correct"}:
                    self.send("notice", requestId=msg.get("requestId"), message=str(error), **receipt)
                else:
                    self.send("notice", message="输入格式错误，未处理。")

    def dispatch(self, cmd, msg):
        if cmd == "reset":
            if self.active or self.draining or self.paused:
                self.send("notice", message="请先结束收音。")
            elif self.save_failed and msg.get("discard") is not True:
                self.send("notice", message="本场尚未保存。请重试或明确放弃保存。")
            else:
                self.reset()
                self.send("reset", conversation_id=self.conversation_id)
        elif cmd == "options":
            self.configure(msg)
            self.send("options", **self._options())
        elif cmd == "start":
            self.start(msg)
        elif cmd == "resume" and self.paused:
            self.start(msg, resumed=True)
        elif cmd in ("pause", "stop") and (self.active or self.paused and cmd == "stop"):
            self.pause_requested = cmd == "pause"
            self._cancel_capture_cue()
            self.drain()
        elif cmd == "cancel":
            if msg.get("lane") == "chat":
                if "serial" not in msg or type(msg["serial"]) is int and msg["serial"] == self.chat_id:
                    self.cancel_chat()
            elif msg.get("lane", "cue") == "cue":
                # 等尾音和实际执行各有 serial。传了操作号就不能再用 serial 放宽校验。
                if "operationId" in msg:
                    if self.cue_busy and type(msg["operationId"]) is int and msg["operationId"] == self.operation_id:
                        self.cancel_cue()
                elif "serial" not in msg or type(msg["serial"]) is int and msg["serial"] == self.serial:
                    self.cancel_cue()
        elif cmd == "models":
            self.probe()
        elif cmd in {"history", "read", "delete"} and not (self.active or self.draining):
            self.history_command(cmd, msg)
        elif cmd in {"flush", "gap", "pcm"} and self.active and self.asr:
            if cmd == "flush" or msg.get("channel") in (
                    ("mic", "system") if self.source == "both" else (self.source,)):
                self._audio_input(cmd, msg)
