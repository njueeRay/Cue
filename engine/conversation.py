"""旧协议诊断和回放。桌面产品由 Workspace 协调。"""
from collections import deque
from dataclasses import asdict
import re
import threading
import time

from . import coach, stream
from .context import Context, checked
from .control import InteractionControl
from .session import Session, SOURCES, should_nudge

TURN_LIMIT = InteractionControl.TURN_LIMIT


class Conversation(InteractionControl, Session):
    def __init__(self, emit, *args, respond=None, **kwargs):
        self.respond = respond
        super().__init__(emit, *args, **kwargs)

    def reset(self):
        super().reset()
        self.context = Context()
        self.messages = deque(maxlen=60)
        self.online_since = float("inf")
        self.cue_is_latest = self.demo = False

    def prepare(self):
        if self.prepared:
            self.prepared.close()
            self.prepared = None
        if self.online and self.warm and not self.draining:
            self.prepared = stream.Prepared(self.model, self.effort)

    def _take(self, online):
        if not online:
            return None
        ready, self.prepared = self.prepared, None
        return ready

    def _return(self, prepared, online, cancel):
        if prepared:
            prepared.close()
        with self.lock:
            if online and not cancel.is_set() and self.online and not self.prepared:
                self.prepare()

    def _options(self):
        return dict(online=self.online, model=self.model, effort=self.effort,
                    auto=self.auto, auto_codex=self.auto_codex, keep=self.keep)

    def configure(self, msg):
        online = not self.demo and msg.get("online", self.online) is True
        model = msg.get("model", self.model)
        effort = msg.get("effort", self.effort)
        if online:
            preferred, default_effort = stream.preferred(self.model_list)
            model = model or preferred
            found = next((r for r in self.model_list if r["id"] == model), None)
            if not found or not self.authenticated:
                self.send("notice", message="尚未连接到 Codex，已使用本地提示。请在设置中重新检查。")
                online = False
            elif found["efforts"] and effort not in found["efforts"]:
                effort = default_effort if model == preferred else stream.preferred([found])[1]
            elif not found["efforts"]:
                effort = ""
        if not online:
            model, effort = "", ""
        new_auto = msg.get("auto", self.auto) is True
        auto_codex = online and new_auto and msg.get("auto_codex", self.auto_codex) is True
        if (online, model, effort) != (self.online, self.model, self.effort):
            self.cancel_chat()
            self.cancel_cue()
            self.online, self.model, self.effort = online, model, effort
            self.prepare()
        if self.automatic and (not new_auto or self.auto_codex != auto_codex):
            self.cancel_cue()
        # 识别结果可能在切换开关数秒后才到达。只以发言尾音所在的授权区间为准。
        now = time.monotonic()
        if new_auto != self.auto:
            self.auto_since = now if new_auto else float("inf")
        if auto_codex != self.auto_codex:
            self.online_since = now if auto_codex else float("inf")
        self.auto, self.auto_codex = new_auto, auto_codex
        if not (self.active or self.paused or self.draining or self.save_failed):
            self.keep = not self.demo and msg.get("keep", self.keep) is True

    def update_context(self, msg):
        new = self.context.apply(msg)
        if new != self.context:
            self.cancel_chat()
            if not set(self.context.documents).issubset(new.documents):
                # 旧答复里可能有已撤回的材料，保留 UI 上的历史，但不再次送进模型。
                self.messages.clear()
            self.context, self.goal = new, new.goal
            self.rev += 1
            self.clear("资料或重点已更新，可重新提问。")
        self.send("context", rev=self.rev, goal=self.goal, policy=new.policy,
                  documents=[asdict(doc) for doc in new.documents])

    def start(self, msg, resumed=False):
        if self.active or self.draining or self.paused != resumed or self.save_failed:
            self.send("notice", message="请等待上一段收音结束或处理未保存的记录。")
            return
        if not resumed:
            if self.demo:
                self.send("notice", message="请先退出免开麦体验。")
                return
            if msg.get("demo") is True:
                if self.turns or self.messages or self.context != Context() or self.chat_busy or self.online:
                    self.send("notice", message="请从空白的本地对话进入体验。")
                    return
                self.demo = True
                msg = dict(source="both", auto=True, online=False, keep=False, language="zh")
            self.configure(msg)
            source = msg.get("source")
            self.source = source if source in SOURCES else "text"
            self.language = "en" if msg.get("language") == "en" else "zh"
            self.start_count = self.count
            self.asr_issues = 0
            self.pinned, self.focus_id, self.queued = False, 0, 0
            self.last_cue = None
        self.begin_capture(resumed, demo=self.demo)

    def finish(self, sid, timeout=False):
        with self.lock:
            if self.sid != sid or not self.draining:
                return
            self.release_asr()
            self.paused = self.pause_requested
            if self.online and not self.paused:
                self.prepare()
            saved = "" if self.paused else self.save_pending()
            self.send("stopped", count=self.count-self.start_count, total=self.count,
                      paused=self.paused, timeout=timeout, saved=saved,
                      save_failed=self.save_failed, asr_issues=self.asr_issues)

    def on_turn(self, turn, channel, action, key):
        self.send("turn", turn=turn, channel=channel, end=self.turn_times[self.count])
        old = self.find_turn(self.focus_id)
        text = turn["text"]
        if (old and self.turn_times[self.count] >= self.turn_times[old["id"]] and
                coach.supersedes_answer(text, old["text"], self.last_cue, self.cue_busy)):
            self.clear("现场已更正 · " + text[:180])
            self.focus()
            return
        if not self.active:
            return
        external = turn["speaker"] == "other"
        question = external and should_nudge(text)
        if not old:
            self.pinned = False
            if self.focus_id:
                self.clear("原话已离开近期记录。")
            self.focus_id = 0
        if question and self.pinned:
            self.queued = self.count
            self.focus()
            return
        if question or not old or (not self.pinned and not self.cue_busy and
                                   not self.last_cue and not should_nudge(old["text"])):
            self.select(self.count, False)
            if question:
                self.consider_auto()
        elif turn["speaker"] == "me" and self.cue_busy and self.automatic:
            # 接话后不让迟到的自动建议抢占正在进行的发言。
            self.clear("已收到你的接话，可手动继续提问。")

    def consider_auto(self):
        if self.active and self.auto and self.turn_times[self.focus_id] >= self.auto_since:
            self.request("cue", automatic=True)

    def chat(self, text):
        text = checked(text, 6000, "消息", True)
        if self.chat_busy:
            self.send("notice", message="上一条仍在回答，请先停止或稍后重试。")
            return
        self.chat_id += 1
        job = self.chat_id
        self.chat_cancel = cancel = threading.Event()
        self.chat_busy = True
        history = list(self.messages)
        explicit = re.search(r"(?:现场|实时|刚才的|那条)(?:的)?(?:备选|提示|卡片|建议|说法)", text)
        implicit = self.cue_is_latest and "私聊" not in text and re.search(
            r"刚才|上一|回答|短|精简|改写|委婉|英文|刚刚|重说|这句|那句|展开", text)
        if self.last_cue and (explicit or implicit):
            history.append(dict(role="assistant", text="现场备选说法（未必说过）：" + self.last_cue["headline"]))
        turns = self.ordered(self.turns)
        context = self.context
        # 只将完成的问答一起写入，取消的提问不进入下一轮。
        params = dict(text=text, messages=history, turns=turns, live=self.active or self.paused,
                      goal=self.goal, model=self.model, effort=self.effort, online=self.online,
                      cancel=cancel, prepared=self._take(self.online))
        self.send("chatPending", serial=job, text=text)

        def preview(content):
            with self.lock:
                if job == self.chat_id and self.chat_busy and not cancel.is_set():
                    self.send("chatPreview", serial=job, text=content)

        def worker():
            try:
                respond = self.respond
                if respond is None:
                    from .dialogue import respond
                docs = context.discussion(text)
                if cancel.is_set():
                    return
                result = respond(**params, documents=docs, on_preview=preview)
                if not isinstance(result.get("text"), str) or not result["text"].strip():
                    raise ValueError
            except Exception:
                result = dict(text="这次没能生成回答。请检查模型连接后重试。", goal="",
                              provider="local", warning="回答生成失败")
            finally:
                self._return(params["prepared"], params["online"], cancel)
            with self.lock:
                if job == self.chat_id and not cancel.is_set():
                    self.chat_busy = False
                    self.cue_is_latest = False
                    self.messages.extend((dict(role="user", text=text),
                                          dict(role="assistant", text=result["text"])))
                    self.send("chatResult", serial=job, **result)

        self.chat_thread = threading.Thread(target=worker, name="cue-chat", daemon=True)
        self.chat_thread.start()

    def request(self, action, automatic=False):
        target = self.find_turn(self.focus_id)
        if not target or not (self.active or self.paused):
            return
        if not coach.usable_focus(target["text"]):
            self.clear("这句含链接或敏感内容，请先核实原话。")
            return
        self.cancel_cue()
        serial, sid = self.serial, self.sid
        self.cancel = cancel = threading.Event()
        self.cue_busy, self.automatic = True, automatic
        context = self.context
        mode = context.mode(target["text"])
        self.mode = mode
        online = self.online and (not automatic or
                                  self.auto_codex and self.turn_times[target["id"]] >= self.online_since)
        brief = {"experience": "先讲个人判断和已核实的行动。", "decision": "优先对齐确认事项和下一步。",
                 "short": "只给一句尽量短的可直接说的话。"}.get(context.policy, "")
        previous = self.last_cue
        if action == "shorten" and previous:
            brief = "把这条备选回答缩成一句，保留限制和否定，不能增加事实。" + previous["headline"]
        params = dict(mode=mode, goal=context.goal, brief=brief, focus=target["text"],
                      action="followup" if action == "followup" else "cue",
                      model=self.model, effort=self.effort, cancel=cancel)
        self.send("pending", focus=target["id"], action=action, online=online,
                  serial=serial, model=self.model, automatic=automatic)
        start = time.monotonic()

        def valid():
            return not cancel.is_set() and sid == self.sid and serial == self.serial and self.cue_busy

        def update(stage, result):
            with self.lock:
                if not valid():
                    return
                result = context.labelled(result, mode)
                if stage == "result":
                    self.cue_is_latest = True
                    self.last_cue = result
                    self.cue_busy = False
                self.send(stage, focus=target["id"], serial=serial, result=result,
                          action=action, ms=round(1000*(time.monotonic()-start)))

        def worker():
            if cancel.is_set():
                return
            if not self.jobs.acquire(timeout=1):
                with self.lock:
                    if valid():
                        self.cue_busy = False
                        self.send("failed", serial=serial, message="仍在结束上一条回答，请重试。")
                return
            prepared = None
            try:
                with self.lock:
                    if not valid():
                        return
                    params["turns"] = self.ordered(self.turns)[-300:]
                    prepared = self._take(online)
                params["notes"] = context.notes(mode)
                if online:
                    # 仅引用已核验来源，不把本地模板伪装成刚刚生成的答案。
                    early = self.generate(**params, online=False, on_preview=None)
                    quote = early.get("source", "")
                    if quote and any(quote in d.text for d in context.sources(mode)):
                        update("draft", dict(headline=quote, source=quote, provider="local",
                                             points=[], warning="原文片段 · 正在组织回答"))
                if cancel.is_set():
                    return
                result = self.generate(**params, prepared=prepared, online=online,
                                       on_preview=lambda r: update("preview", r))
                if (action == "shorten" and previous and result.get("provider") == "local"):
                    result = short_local(previous, result.get("warning", ""))
                update("result", result)
            except Exception:
                with self.lock:
                    if valid():
                        self.cue_busy = False
                        self.send("failed", serial=serial, focus=target["id"],
                                  message="本次提示未能生成，请重试或切换到本地。")
            finally:
                self.jobs.release()
                self._return(prepared, online, cancel)

        self.timer = threading.Timer(self.delay if automatic else 0, worker)
        self.timer.daemon = True
        self.timer.start()

    def dispatch(self, cmd, msg):
        if self.demo and cmd not in {"reset", "ask", "select", "unpin", "options", "stop", "pcm", "gap", "flush", "cancel"}:
            return
        if cmd == "context":
            self.update_context(msg)
        elif cmd == "chat":
            self.chat(msg.get("text"))
        elif cmd == "turn" and self.active:
            self.append("me" if msg.get("speaker") == "me" else "other",
                        checked(msg.get("text"), 6000, "原话", True))
        elif cmd in {"select", "ask", "unpin"} and (self.active or self.paused):
            if cmd == "unpin":
                number = self.queued
                self.queued, self.pinned = 0, False
                if number and self.select(number, False):
                    self.consider_auto()
                else:
                    self.focus()
            else:
                number = msg.get("id") or self.focus_id
                if self.select(number, True) and cmd == "ask":
                    self.request(msg.get("action", "cue"))
        elif cmd == "retrySave" and self.save_failed and not (self.active or self.draining):
            self.send("saveResult", saved=self.save_pending())
        else:
            super().dispatch(cmd, msg)


def short_local(previous, warning):
    """保留否定和条件，不能只截前半句。"""
    text = previous["headline"]
    compact = re.sub(r"^(?:我的建议是|我建议|我想先)", "", text)
    compact = re.sub(r"[，,]谁来同步相关人员[？?]$", "。", compact)
    if not compact or compact == text:
        compact = text
        warning = warning or "已仅保留首句。进一步改写可使用 Codex。"
    return dict(previous, headline=compact, points=[], provider="local", warning=warning)
