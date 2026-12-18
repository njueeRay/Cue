"""Cue 的常驻会话。采集代数、收音段、准备对话和现场请求分别计时。"""
import base64
from dataclasses import asdict, dataclass, field
import threading
from typing import Container
from uuid import uuid4

from .capture import CaptureRuntime, SOURCES
from .context import Context, Document, checked
from .control import InteractionControl
from .limits import MAX_DOCUMENTS
from .research import Research, protection
from .room import Room
from .turn_context import TurnProgress
from .turn_policy import FOCUS_FRAGMENTS, GROUP_GAP_SECONDS, GROUP_SPAN_SECONDS, TurnPolicy


def _background(name, fn, *args):
    thread = threading.Thread(name="cue-" + name, target=fn, args=args, daemon=True)
    thread.start()
    return thread


def _later(delay, fn):
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()
    return timer


@dataclass
class _Attempt:
    """请求发出前登记，未完成的预览和活动也能按依赖撤回。"""
    serial: int
    dependencies: frozenset
    heard: Container[int]
    live: bool
    focus: int = 0
    headline: str = ""
    source_ids: tuple[int, ...] = ()

    @classmethod
    def capture(cls, serial, dependencies, turns, live, focus=0):
        # 一般是连续编号。避免长会中每条建议都保留整份转写窗口的编号集合。
        ids = [t["id"] for t in turns]
        heard = range(min(ids), max(ids) + 1) if ids else range(0)
        if len(heard) != len(ids):  # 时间锁切在乱序回来的识别结果之间
            heard = frozenset(ids)
        return cls(serial, dependencies, heard, live, focus)


@dataclass(frozen=True)
class _Entry:
    role: str
    text: str
    attempt: _Attempt
    completed: float


@dataclass
class _Speech:
    """仅存近期窗口的展示和选择信息。手动并段只绑定用户看到的那一对。"""
    group: int = 0
    revision: int = 0
    split: bool = False
    merge_with: int = 0
    manual_only: bool = False
    speaker_confirmed: bool = False
    requested: bool = False
    practice: bool = False
    trusted: bool = False


@dataclass(frozen=True)
class _ChatScope:
    segment: int
    live: bool
    revision: int


@dataclass
class _SearchPlan:
    """只属于一次执行。命令只带回编号和决定，无法替换工作线程里的原查询。"""
    id: str = field(default_factory=lambda: uuid4().hex)
    ready: threading.Event = field(default_factory=threading.Event)
    allowed: bool = False


@dataclass
class _ChatRun:
    """同一条聊天可以重做。每次独占取消标记、证据和回执，绝不复位旧标记。"""
    state: Research
    scope: _ChatScope
    cancel: threading.Event = field(default_factory=threading.Event)
    pending: threading.Event | None = None
    pending_id: str | None = None
    finished: bool = False
    proposal: _SearchPlan | None = None

    def retire(self):
        self.cancel.set()
        if self.pending:
            self.pending.set()
        if self.proposal:
            self.proposal.ready.set()


@dataclass(frozen=True)
class _Tail:
    channel: str
    end: float
    pressed: float
    position: int
    options: dict
    version: int
    regenerate: bool = False
    operation_id: int = 0


class Workspace(InteractionControl, CaptureRuntime):
    REQUIRE_AUDIO_SPAN = True
    TAIL_HINT = .6
    TAIL_TIMEOUT = 3.0
    SAVE_TIMEOUT = 2.0
    DRAIN_TIMEOUT = 12.0
    SEARCH_CONFIRM_TIMEOUT = 600.0  # 等待确认与普通对话使用相同的时限。
    STEER_TIMEOUT = 19.0  # SDK 的单次 RPC 上限为 18 秒，额外为调度留出一秒。

    def __init__(self, emit, *, agent=None, allow_auto=False, policy=None,
                 recognizer=None, delay=.24, history=None, search_confirmation=True):
        self.search_confirmation = search_confirmation
        if agent is None:
            from .participant import Participant
            agent = Participant()
        self.agent = agent
        self.allow_auto = allow_auto
        self.policy = policy if policy is not None else TurnPolicy()
        self._barrier = threading.Event()
        self._barrier.set()
        self._barrier_error = ""
        super().__init__(emit, recognizer=recognizer, delay=delay, history=history)

    def reset(self):
        with self.lock:
            self._saving = None
        existing = hasattr(self, "conversation_id")
        if existing:
            self.room.close()
            self._retire_chat()
        self._cancel_tail()
        super().reset()
        self.context = Context()
        self.room = Room(self)
        self.model = self.effort = self.preference = ""
        self._settings_rev = 0
        self.segment = 0
        self.segment_timeout = False
        self._audio_end = {}
        self._decoded = {}
        self._room_end = 0
        self._position = 0
        self._latest = 0
        self._request_key = self._answer_key = None
        self._tail = self._hint = self._expiry = None
        self._restricted_thread = False
        self._chat_prefix = []
        self._speech = {}
        self._last_in_order = None
        self._last_start = 0
        self._invalid_context = False
        self.messages = []
        self._chats = {}
        self._cues = {}
        self._last_serial = 0
        self._protected = frozenset()
        self._retry = None
        self._chat_run = None
        if existing and not self._closed:
            self._forget("reset")

    def _forget(self, method="invalidate"):
        # 成员使用独立的一次性线程，私人对话撤回不能中断无关成员。
        if method == "invalidate" and self.room.members and hasattr(type(self.agent), "forget_idle"):
            method = "forget_idle"
        # 同一次撤回之后到达的请求必须等清理完成。清理本身不占用会话锁。
        before, done = self._barrier, threading.Event()
        self._barrier = done

        def run():
            before.wait()
            try:
                getattr(self.agent, method)()
                self._barrier_error = ""
            except Exception as exc:
                self._barrier_error = str(exc) or "无法清理旧对话，请重试。"
            finally:
                done.set()

        _background(method, run)

    def _ready(self, barrier, cancel):
        if not barrier.wait(5):
            raise RuntimeError("上一轮仍在结束，请稍后重试。")
        if self._barrier_error:
            raise RuntimeError(self._barrier_error)
        return not cancel.is_set()

    def close(self):
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self.room.close()
            self._saving = None
            self._retire_chat()
            self.invalidate()
            self._cancel_tail()
            self.active = self.draining = False
            if self.drain_timer:
                self.drain_timer.cancel()
            for timer, _ in self.deferred_mic.values():
                timer.cancel()
            self.deferred_mic.clear()
            self._asr_open = False
            asr, self.asr = self.asr, None
            if asr:
                _background("asr-close", asr.close)
            _background("close", self.agent.close)

    def probe(self):
        if self.probing:
            return
        self.probing = True

        def load():
            error = ""
            try:
                data = self.agent.catalog()
                models = dict(items=data["items"], skills=data.get("skills", []), skillStatus=data.get("skillStatus",""),
                              preferred=data.get("preferred", ""), effort=data.get("effort", ""))
            except Exception as exc:
                error = str(exc) or "未能获取 Codex 模型，请重试。"
                models = dict(items=[], skills=[], preferred="", effort="", message=error)
            with self.lock:
                self.probing = False
                if self._closed:
                    return
                self.authenticated = not error or getattr(self.agent, "account_ready", None) is True
                self.send("auth", available=self.authenticated, message=error)
                self.send("models", **models)

        self.catalog_thread = _background("catalog", load)

    def _options(self):
        return dict(**self._generation(), optionsVersion=self._settings_rev, auto=self.auto, keep=self.keep)

    def _generation(self, lane=None):
        model, effort = self.model, self.effort
        # 设置保留用户的原始选择。默认值只在对应操作锁定时由 Participant 解析一次。
        if lane == "cue" and hasattr(type(self.agent), "live_options"):
            model, effort = self.agent.live_options(model, effort)
        elif lane == "chat" and hasattr(type(self.agent), "chat_options"):
            model, effort = self.agent.chat_options(model, effort)
        return dict(model=model, effort=effort, preference=self.preference)

    def configure(self, msg):
        model = checked(msg.get("model", self.model), 160, "模型")
        effort = checked(msg.get("effort", self.effort), 40, "推理强度")
        preference = checked(msg.get("preference", self.preference), 2000, "本场偏好")
        if (self.model, self.effort, self.preference) != (model, effort, preference):
            # 只有新请求读取新设置，已发出的请求（含等尾音）继续使用原快照。
            self._settings_rev += 1
            self._retry = None
            self.model, self.effort, self.preference = model, effort, preference
        auto = self.allow_auto and msg.get("auto", self.auto) is True
        if auto != self.auto:
            self.auto_since = self._now() if auto else float("inf")
            if self.automatic and self.cue_busy:
                self.cancel_cue()
            self.auto = auto
        if not (self.active or self.paused or self.draining or self.save_failed or self._saving):
            self.keep = msg.get("keep", self.keep) is True

    def _withdraw(self, reason, *, turn=0, cue_sources=(), revoked=(), restricted=()):
        """仅清除读过被更正原话或失去授权资料的尝试，包括失败、停止和派生版本。"""
        def affected(attempt):
            return (turn in attempt.heard or turn in attempt.source_ids
                    or (cue_sources and attempt.source_ids == cue_sources)
                    or not attempt.dependencies.isdisjoint(revoked)
                    or attempt.live and not attempt.dependencies.isdisjoint(restricted))

        chats = [k for k, a in self._chats.items() if affected(a)]
        cues = [k for k, a in self._cues.items() if affected(a)]
        if self.chat_id in chats:
            self.cancel_chat()
        if self._retry and self._retry[0] in chats:
            self._retry = None
        if self.serial in cues and self.cue_busy:
            self.clear(reason)
        elif self._last_serial in cues:
            self.last_cue = self._answer_key = None
            self._last_serial = 0
            if not self.cue_busy:
                self.send("cleared", focus=self.focus_id, reason=reason)
        for serial in chats:
            del self._chats[serial]
        for serial in cues:
            del self._cues[serial]
        if chats or cues:
            self.messages = [m for m in self.messages if not affected(m.attempt)]
            self.send("invalidated", chatSerials=chats, cueSerials=cues, reason=reason)
        self._chat_prefix = []
        self._restricted_thread = False
        # 被取消的借出线程不能归还。清理空闲线程时不打断另一条无关请求。
        if not (self.chat_busy or self.cue_busy):
            self._forget()
        elif hasattr(type(self.agent), "forget_idle"):
            self._forget("forget_idle")

    def update_context(self, msg):
        # 仅准备用途在本层还原，不放宽共享资料校验。
        items = msg.get("documents")
        if "documents" in msg:
            if not isinstance(items, list) or len(items) > MAX_DOCUMENTS:
                raise ValueError(f"一场对话最多使用 {MAX_DOCUMENTS} 份资料")
            normalized = []
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("kind"), str):
                    raise ValueError("请确认资料用途")
                normalized.append(dict(item, kind="unknown") if item["kind"] == "prep" else item)
            parsed = self.context.apply(dict(msg, documents=normalized))
            docs = tuple(Document(doc.id, doc.name, item["kind"], doc.text)
                         for doc, item in zip(parsed.documents, items))
            new = type(parsed)(parsed.goal, parsed.policy, docs)
        else:
            new = self.context.apply(msg)
        if new != self.context:
            current = {d.id: d for d in new.documents}
            revoked = {d.id for d in self.context.documents
                       if d.id not in current or current[d.id].text != d.text or current[d.id].name != d.name or
                       current[d.id].kind == "private" and d.kind != "private"}
            self._retry = None
            restricted = {d.id for d in self.context.documents if d.id in current
                          and d.kind != "prep" and current[d.id].kind == "prep"}
            if self._tail:
                self.cancel_cue()
            if revoked or restricted:
                self._withdraw("资料已撤回或变更，可重新提问。", revoked=revoked, restricted=restricted)
            self.context = new
            self._protected |= protection(new.goal)
            self.rev += 1
            self._expire_proposal()
        self._invalid_context = False
        self.room.reconcile()
        self.send("context", requestId=msg.get("requestId"), rev=self.rev, goal=new.goal, policy=new.policy,
                  documents=[asdict(d) for d in new.documents])

    def _model_turn(self, turn):
        # 不把原始识别、单调钟和编辑标记交给模型。通道只标来源，不能证明身份。
        number = turn["id"]
        row = {k: turn[k] for k in ("segment", "id", "speaker", "text")}
        channel = self.turn_channels[number]
        if channel != "typed" and not self._speech[number].speaker_confirmed:
            row["channel"] = channel
        if number in self.turn_echoes:
            row["suspectedEcho"] = True
        return row

    def _snapshot(self, live, cutoff=None, include=0):
        docs = [asdict(d) for d in self.context.documents
                if d.kind != "private" and not (live and d.kind == "prep")]
        permits = frozenset(d["id"] for d in docs)
        history = [dict(role=m.role, text=m.text) for m in self.messages
                   if m.attempt.dependencies <= permits and (cutoff is None or m.completed <= cutoff)]
        if self.context.goal:
            history.insert(0, dict(role="user", text="本场重点：" + self.context.goal))
        # 空段没有 turn，仍要让参与者知道“本段”与“上一段”的边界。
        if self.segment and self.start_count == self.count and not self.active:
            history.append(dict(role="assistant", text=f"【收音状态】第 {self.segment} 段暂无原话。"))
        turns = [self._model_turn(t) for t in self.ordered(self.turns)
                 if (not self._speech[t["id"]].practice or t["id"] == include)
                 and (cutoff is None or self.turn_times[t["id"]] <= cutoff or t["id"] == include)]
        return dict(messages=history, documents=docs, turns=turns), permits

    def _chat_barrier(self, cancel):
        # invalidate 会中断两个通道。只有聊天需要重建时，先让按键请求结束。
        while not cancel.is_set():
            with self.lock:
                if cancel.is_set():
                    return False
                if not self.cue_busy:
                    self._forget()
                    self._restricted_thread = False
                    self._chat_prefix = []
                    barrier = self._barrier
                    break
            cancel.wait(.02)
        else:
            return False
        return self._ready(barrier, cancel)

    def _chat_scope(self):
        # 停听后也不能重新使用开听前的旧授权。暂停/恢复仍在同一段。
        return _ChatScope(self.segment, self.active or self.paused or self.draining, self.rev)

    def _expire_proposal(self):
        # 即使已点允许，在真正提交给 Codex 之前的阶段变化也撤销整次许可。
        if self._chat_run and self._chat_run.proposal:
            self.cancel_chat()

    def _confirm_search(self, run, query):
        if not self.search_confirmation:
            return False
        with self.lock:
            if (self._chat_run is not run or run.cancel.is_set() or run.scope.live or
                    self._invalid_context or run.scope != self._chat_scope()):
                raise RuntimeError("阶段或资料已变化，本次没有向网页发送查询。")
            plan = run.proposal = _SearchPlan()
            self.send("chatSearch", serial=self.chat_id, planId=plan.id, query=query)
        # 等待只占本次生成线程，音频、输入和取消照常处理。
        decided = plan.ready.wait(self.SEARCH_CONFIRM_TIMEOUT)
        with self.lock:
            if (self._chat_run is not run or run.cancel.is_set() or run.proposal is not plan
                    or self._invalid_context or run.scope != self._chat_scope()):
                raise RuntimeError("检索范围已失效。")
            if not decided:
                raise RuntimeError("检索确认已超时，本次没有向网页发送查询。")
            if not plan.allowed:
                run.proposal = None
            return plan.allowed

    def _commit_search(self, run):
        # RPC 工作线程在交付查询前消费许可。已提交的原任务可继续，不能更换查询。
        with self.lock:
            if (self._chat_run is not run or run.cancel.is_set() or self._invalid_context
                    or run.scope != self._chat_scope() or not run.proposal or not run.proposal.allowed):
                raise RuntimeError("检索范围已失效。")
            run.proposal = None

    def _decide_search(self, msg):
        run = self._chat_run
        plan = run.proposal if run else None
        if (plan is None or plan.ready.is_set() or run.cancel.is_set() or self._invalid_context
                or run.scope != self._chat_scope() or type(msg.get("serial")) is not int
                or msg["serial"] != self.chat_id or msg.get("planId") != plan.id
                or type(msg.get("allow")) is not bool):
            return
        plan.allowed = msg["allow"]
        plan.ready.set()

    def chat(self, text, skill="", *, retry=None, request_id=None):
        text = checked(text, 6000, "消息", True)
        skill = checked(skill, 256, "技能")
        if self.chat_busy:
            self.send("notice", requestId=request_id, message="上一条仍在回答，请先停止或稍后重试。")
            return
        scope = self._chat_scope()
        live = scope.live
        prior = self._retry[2] if self._retry and self._retry[2].live == live else None
        self._protected |= protection(text)
        state = retry or Research(text, live=live,
                                  unfinished=prior.task if prior else "",
                                  unfinished_supplements=prior.supplements if prior else ())
        state.protected = self._protected
        params, deps = self._snapshot(live)
        params.update(self._generation("chat"))
        # Participant 用已读消息数增量续聊。撤回、更正或用途切换后，只有
        # 历史仍是同一个前缀才允许复用线程，否则从授权快照重建。
        history = params["messages"]
        rebuild = ((live and self._restricted_thread) or
                   history[:len(self._chat_prefix)] != self._chat_prefix)
        restricted = any(d["kind"] == "prep" for d in params["documents"])
        self.chat_id += 1
        job = self.chat_id
        settings = self._settings_rev
        attempt = self._chats[job] = _Attempt.capture(job, deps, params["turns"], live)
        self._chat_run = _ChatRun(state, scope)
        self.chat_cancel = self._chat_run.cancel
        self.chat_busy = True
        self._retry = None
        barrier = self._barrier
        self.send("chatPending", serial=job, text=text, skill=skill, requestId=request_id,
                  model=params["model"], effort=params["effort"], optionsVersion=settings, live=live)

        def generate(run):
            nonlocal rebuild
            cancel = run.cancel

            def update(event, **data):
                with self.lock:
                    if self._chat_run is run and not cancel.is_set() and run.pending is None:
                        self.send(event, serial=job, **data)

            if not (self._chat_barrier(cancel) if rebuild else self._ready(barrier, cancel)):
                return
            with self.lock:
                if self._chat_run is not run or cancel.is_set():
                    return
                rebuild = False
                self._restricted_thread = restricted
            reply = self.agent.chat(
                text=text, skill=skill, cancel=cancel, research=run.state, **params,
                on_text=lambda s: update("chatPreview", text=s, **run.state.citations(s)),
                on_progress=TurnProgress(lambda s: update("chatProgress", message=s),
                                         lambda row: update("chatActivity", **row),
                                         lambda query: self._confirm_search(run, query),
                                         lambda: self._commit_search(run)))
            if not isinstance(reply, str) or not reply.strip():
                raise RuntimeError("Codex 未返回完整回答，请重试。")
            return reply

        def work():
            while True:
                with self.lock:
                    run = self._chat_run
                    if self.chat_id != job or run is None or run.cancel.is_set():
                        return
                error = ""
                try:
                    reply = generate(run)
                except Exception as exc:
                    error = str(exc) or "Codex 请求失败，请重试。"
                # 处理命令时就登记补充，不能让更早结束的 SDK 回答抢先提交。
                with self.lock:
                    run.finished = True
                    pending = run.pending
                if pending:
                    pending.wait(self.STEER_TIMEOUT)
                with self.lock:
                    if self._chat_run is not run:
                        continue
                    if run.cancel.is_set():
                        return
                    if run.pending:
                        run.cancel.set()
                        self.send("notice", serial=job, requestId=run.pending_id,
                                  message="补充确认超时，请检查后重新发送。")
                    state = run.state
                    self._chat_run = None
                    self.chat_busy = False
                    if error:
                        retryable = scope == self._chat_scope() and settings == self._settings_rev
                        self._retry = (job, skill, state) if retryable else None
                        self.send("chatFailed", serial=job, retryable=retryable, message=error)
                        return
                    entries = [dict(role="user", text=s) for s in (text, *state.supplements)]
                    entries.append(dict(role="assistant", text=reply))
                    self._chat_prefix = history + entries
                    completed = self._now()
                    self.messages.extend(_Entry(m["role"], m["text"], attempt, completed) for m in entries)
                    self.send("chatResult", serial=job, text=reply, provider="codex", goal="", warning="",
                              **state.citations(reply))
                    return

        self.chat_thread = _background("chat", work)

    def _retire_chat(self):
        run, self._chat_run = self._chat_run, None
        if run:
            run.retire()

    def cancel_chat(self):
        self._retire_chat()
        super().cancel_chat()

    def steer(self, text, request_id=None):
        text = checked(text, 6000, "补充", True)
        job, run = self.chat_id, self._chat_run
        if not self.chat_busy or run is None or run.cancel.is_set():
            self.send("notice", requestId=request_id, serial=job, message="当前没有正在回答的消息，请直接发送。")
            return
        if run.pending:
            self.send("notice", requestId=request_id, serial=job, message="上一条补充仍在确认，请稍后再发送。")
            return

        def same_scope():
            if run.scope == self._chat_scope():
                return True
            self.send("notice", requestId=request_id, serial=job,
                      message="收音阶段或资料已变化，无法续接这次补充，请核对后另发。")
            return False

        if not same_scope():
            return

        def accept(restart):
            self._protected |= protection(text)
            if restart:
                run.retire()
                self._chat_run = _ChatRun(run.state.revised(text, self._protected), run.scope)
                self.chat_cancel = self._chat_run.cancel
                self.send("steered", text=text, serial=job, requestId=request_id, resetActivity=True)
                self.send("chatPreview", text="", serial=job)
            else:
                run.state.supplements += (text,)
                self.send("steered", text=text, serial=job, requestId=request_id)

        # 在途检索或已读公开证据的综合轮不能只修改回答而沿用旧查询。
        if run.finished or run.state.searching or run.state.evidence:
            accept(True)
            return
        run.pending_id = request_id
        run.pending = pending = threading.Event()

        def check_supplement():
            # 新投递不能沿用被替换的任务、上一阶段或已撤回的资料。
            with self.lock:
                if (self._chat_run is not run or run.cancel.is_set() or run.pending is not pending
                        or run.finished or self._invalid_context or run.scope != self._chat_scope()):
                    raise RuntimeError("补充已失效。")

        def work():
            try:
                with self.lock:
                    if self._chat_run is not run or run.cancel.is_set():
                        return
                    if not same_scope():
                        run.pending = None
                        return
                try:
                    accepted = self.agent.steer(text, run.cancel, before_send=check_supplement)
                except Exception:
                    accepted = False
                with self.lock:
                    if self._chat_run is not run or run.cancel.is_set():
                        return
                    run.pending = None
                    # 原生回执可能晚于开听或资料变更，此时不得按原参数重启。
                    if not same_scope():
                        return
                    if accepted is False:
                        self.send("notice", message="Codex 未确认这次补充，请重试。",
                                  serial=job, requestId=request_id)
                    else:
                        accept(accepted is None or run.finished)
            finally:
                pending.set()

        self.steer_thread = _background("steer", work)

    def start(self, msg, resumed=False):
        if self.active or self.draining or self.paused != resumed or self.save_failed or self._saving:
            self.send("notice", message="请等待上一段收音结束或处理未保存的记录。")
            return
        if not resumed:
            source = msg.get("source", "text")
            if not isinstance(source, str) or source not in SOURCES:
                raise ValueError("未知音源")
            self.configure(msg)
            self.segment += 1
            self._expire_proposal()
            self.start_count, self.asr_issues = self.count, 0
            self.segment_timeout = False
            self._retry = None
            self.source = source
            self.language = "en" if msg.get("language") == "en" else "zh"
            self.scope = msg.get("scope", "system")
            self._latest = self.focus_id = self.queued = 0
            self.pinned = False
            self.last_cue = self._answer_key = None
            self._last_serial = 0
            self._room_end = 0
            self._audio_end.clear()
            self._decoded.clear()
        self.begin_capture(resumed, scope=self.scope, segment=self.segment, demo=False)
        if not resumed and hasattr(type(self.agent), "prime"):
            _background("prime", self.agent.prime, self.model, self.effort)

    def drain(self):
        self.active, self.draining = False, True
        self.send("draining", segment=self.segment)
        sid, asr = self.sid, self.asr
        if not asr:
            self.finish(sid)
            return
        self.drain_timer = _later(self.DRAIN_TIMEOUT, lambda: self.finish(sid, True))

        def finish_audio():
            try:
                asr.finish()
            except Exception:
                self.status(sid, "error", "语音识别收尾失败，末段语音可能不完整")

        _background("drain", finish_audio)

    def finish(self, sid, timeout=False):
        with self.lock:
            if sid != self.sid or not self.draining:
                return
            self.segment_timeout |= timeout
            if timeout:
                self.asr_issues += 1
            self.release_asr()
            self.paused = self.pause_requested
            if self.paused or not self.keep or not self.saved_turns:
                self._stopped()
            else:
                self._save(stopping=True)

    def _stopped(self, saved=""):
        self._retry = None
        self.send("stopped", segment=self.segment, count=self.count-self.start_count,
                  total=self.count, paused=self.paused, timeout=self.segment_timeout,
                  asr_issues=self.asr_issues, saved=saved, save_failed=self.save_failed,
                  saving=bool(self._saving))

    def _save(self, stopping=False):
        from contextlib import contextmanager
        from .history import History

        if self._saving:
            self.send("notice", message="本段转写仍在保存，请稍候。")
            return
        token = self._saving = object()
        snapshot = [{k:v for k,v in t.items() if k != "original"} for t in self.ordered(self.saved_turns)]
        mode = "meeting"  # 本机转写记录的兼容字段。
        timed_out = False

        def timeout():
            nonlocal timed_out
            with self.lock:
                if self._saving is not token or self._closed:
                    return
                timed_out = self.save_failed = True
                if stopping:
                    self._stopped()
                else:
                    self.send("saveResult", saved="", saving=True, segment=self.segment)

        def complete(saved):
            timer.cancel()
            if self._saving is not token or self._closed:
                return
            self._saving = None
            self.save_failed = not saved
            if saved:
                self.saved_turns.clear()
            if stopping and not timed_out:
                self._stopped(saved)
            else:
                self.send("saveResult", saved=saved, saving=False, segment=self.segment)

        @contextmanager
        def commit_guard(session_id):
            with self.lock:
                if self._saving is not token or self._closed:
                    raise InterruptedError("保存已取消")
                yield
                # 发布先完成时，先确认成功，再允许 reset 和超时回调进入。
                complete(session_id)

        def work():
            try:
                if isinstance(self.history, History):
                    self.history.save(mode, snapshot, [], commit_guard=commit_guard)
                    return
                # 兼容只实现三参数 save 的旧存储适配器。
                saved = self.history.save(mode, snapshot, [])
            except Exception:
                saved = ""
            with self.lock:
                complete(saved)

        timer = _later(self.SAVE_TIMEOUT, timeout)
        self.save_thread = _background("save", work)

    def _audio_input(self, cmd, msg):
        channel = msg.get("channel")
        streams = getattr(self.asr, "_channels", None)
        stream = streams.get(channel) if isinstance(streams, dict) else None
        received = super()._audio_input(cmd, msg)
        if received is None or not self.asr:
            return
        self._position += 1
        # 本地 ASR 已按 20ms 帧消除直流分量并检测人声。取最后有声帧的
        # 位置（包括已入队但尚在解码的片段），静音块不能延长等待。
        if stream is not None:
            end = max(stream.offset or (stream.interval and stream.interval[1]) or 0,
                      getattr(stream, "empty_end", 0))
        else:
            # 注入的识别器可能只提供 feed/flush，不提供端点时钟。
            pcm = base64.b64decode(msg["data"], validate=True)
            samples = memoryview(pcm)[:len(pcm) // 2 * 2].cast("h")
            end = received if samples and max(samples) - min(samples) >= 300 else None
        if end:
            self._audio_end[channel] = max(end, self._audio_end.get(channel, 0))
            if channel == "mic" and self._system_missing():
                self._room_end = max(self._room_end, end)
        # 页面转发热键时可能已有下一题入队。只保留近期位置与端点，不存音频。
        if getattr(self, "_frame_sid", None) != self.sid:
            from collections import deque
            self._frame_sid = self.sid
            self._press_frames = {lane: deque(maxlen=512) for lane in ("system", "mic")}
        # 不能把另一声道刚收到的、却晚于按键的帧做进当前快照。
        self._press_frames[channel].append((received, self._position, self._audio_end.get(channel, 0),
                                            self._room_end if channel == "mic" else 0))

    def _uncertain(self, channel, start, end):
        return any(lane == channel and start < b and a < end
                   for lane, a, b in self._unverified)

    def heard(self, sid, channel, text, span=None):
        with self.lock:
            if channel not in (("mic", "system") if self.source == "both" else (self.source,)):
                return
            super().heard(sid, channel, text, span)

    def append(self, speaker, text, channel="typed", *, span=None, action=None):
        with self.lock:
            super().append(speaker, text, channel, span=span, action=action)

    def _cancel_tail(self):
        for timer in (getattr(self, "_hint", None), getattr(self, "_expiry", None)):
            if timer:
                timer.cancel()
        self._tail = self._hint = self._expiry = None

    def cancel_cue(self):
        attempt = self._cues.get(self.serial)
        self._cancel_tail()
        self._request_key = None
        # 跟随原话或开启新段后，阅读位置可能已经不再指向实际请求。
        super().cancel_cue(focus=attempt.focus if attempt else 0)

    def _cancel_capture_cue(self):
        # 手动锁题已经固定授权快照。停采只取消依赖后续采音的尾音与自动请求。
        if self._tail or self.automatic:
            self.cancel_cue()

    def clear(self, reason=""):
        self._answer_key = None
        self._last_serial = 0
        super().clear(reason)

    def _wait_for_tail(self, channel, end, pressed, position, regenerate=False):
        if self._tail and (channel, end) == (self._tail.channel, self._tail.end):
            return
        self.cancel_cue()
        self.last_cue = self._answer_key = None
        self._last_serial = 0
        self.operation_id = serial = self.serial
        self._tail = tail = _Tail(channel, end, pressed, position, self._generation("cue"), self._settings_rev,
                                  regenerate, operation_id=serial)
        self.cue_busy = True
        self.automatic = False
        self.focus_id = self.queued = 0
        self.pinned = False
        self.focus()
        self.send("cleared", focus=0, reason="正在识别最后一句…")
        self.send("pending", serial=self.serial, focus=0, action="latest",
                  operationId=serial, sourceIds=[], sourceRevisions=[],
                  waiting=True, automatic=False, pressed=pressed, position=tail.position,
                  model=tail.options["model"], effort=tail.options["effort"], optionsVersion=tail.version)

        def hint():
            with self.lock:
                if self._tail is tail:
                    self.send("notice", code="tailWaiting", serial=serial, operationId=serial,
                              message="还在听清最后一句")

        def expire(failed_end=end):
            with self.lock:
                if self._tail is tail and self.serial == serial and failed_end == end:
                    self._cancel_tail()
                    self.cue_busy = False
                    self._missed_tail = (self.sid, channel, end)
                    message = "没听清最后一句，请补一句、选择原话或检查音源后重试。"
                    self.send("failed", serial=serial, operationId=serial, focus=0, message=message)
                    self.send("cleared", focus=0, reason=message)

        elapsed = self._now() - pressed
        if (not self.asr or elapsed >= self.TAIL_TIMEOUT or
                getattr(self, "_missed_tail", None) == (self.sid, channel, end)):
            expire()
            return
        self._hint = _later(max(0, self.TAIL_HINT - elapsed), hint)
        self._expiry = _later(self.TAIL_TIMEOUT - elapsed, expire)
        streams = getattr(self.asr, "_channels", None)
        stream = streams.get(channel) if isinstance(streams, dict) else None
        if hasattr(stream, "on_empty"):
            stream.on_empty = expire
        self._audio_input("flush", {})
        if not self.asr or getattr(stream, "empty_end", 0) == end:
            expire()

    def _latest_at(self, pressed):
        return max((t["id"] for t in self.turns if t["segment"] == self.segment
                    and self._candidate(t)
                    and self.turn_times[t["id"]] <= pressed),
                   key=lambda n: (self.turn_times[n], n), default=0)

    def latest(self, pressed=None, *, regenerate=False):
        if self.room._practicing():
            self.send("notice", message="练习中请选取具体原话或在作答时私下求助。")
            return
        now = self._now()
        stamped = pressed is not None
        if not stamped:
            pressed = now
        elif type(pressed) not in (int, float) or not self._capture_start <= pressed <= now:
            self.send("notice", message="按键时刻无效，请重新按键。")
            return
        channel = "mic" if self.source == "mic" else "system"
        end = self._audio_end.get(channel, 0)
        position, room = self._position, self._room_end
        if stamped and getattr(self, "_frame_sid", None) == self.sid:
            position = end = room = 0
            for lane, frames in self._press_frames.items():
                frame = next((row for row in reversed(frames) if row[0] <= pressed), None)
                if frame is None:
                    if len(frames) == frames.maxlen:
                        self.send("notice", message="按键已过期，请重新按键。")
                        return
                    continue
                position = max(position, frame[1])
                if lane == channel:
                    end = frame[2]
                if lane == "mic":
                    room = frame[3]
        # 断流前已入队的远端语音不能丢。断流中收到的混合声也须等定稿，
        # 即使按键时系统声道已经恢复，也不能退回上一句。
        if self.source == "both" and room > end:
            channel, end = "mic", room
        number = self._latest_at(pressed) if stamped else self._latest
        if end and end > self.turn_times.get(number, 0) and self._uncertain(
                channel, self.turn_times.get(number, 0), end):
            self.send("notice", message="无法确认按下时的原话，请选择要回答的段落。")
            return
        if end > self._decoded.get(channel, 0) or (stamped and end > self.turn_times.get(number, 0)):
            self._wait_for_tail(channel, end, pressed, position, regenerate)
            return
        if not number:
            if not self.cue_busy:
                self.clear()
            self.send("notice", message="本段还没有可回答的原话，请补一句或检查音源。")
            return
        if stamped and now - pressed >= self.TAIL_TIMEOUT:
            self.send("notice", message="按键已过期，请重新按键。")
            return
        frozen = _Tail(channel, end, pressed, position, self._generation("cue"), self._settings_rev, regenerate) if stamped else None
        self._ask(number, "cue", pressed=pressed, tail=frozen, regenerate=regenerate)

    def _candidate(self, turn):
        number = turn["id"]
        return (number not in self.turn_echoes and not self._speech[number].manual_only
                and not self._speech[number].practice
                and (turn["speaker"] != "me" or self.source == "mic"))

    def _same_source(self, left, right):
        a, b = left["id"], right["id"]
        return (left["segment"] == right["segment"] and left["speaker"] == right["speaker"]
                and self._speech[a].practice == self._speech[b].practice
                and self._speech[a].speaker_confirmed == self._speech[b].speaker_confirmed
                and self.turn_epochs[a] == self.turn_epochs[b]
                and self.turn_channels[a] == self.turn_channels[b]
                and a not in self.turn_echoes and b not in self.turn_echoes)

    def _system_echo(self, turn, reference):
        # 疑似回声仍有独立原话和修订记录，只在同一采集代次的系统声衔接时跳过。
        i, ref = turn["id"], reference["id"]
        return (i in self.turn_echoes and self.turn_channels[i] == "mic"
                and self.turn_channels[ref] == "system" and turn["segment"] == reference["segment"]
                and self.turn_epochs[i] == self.turn_epochs[ref])

    def _range_order(self, target):
        return self.ordered(t for t in self.turns if not self._system_echo(t, target))

    def _group_start(self, previous, turn):
        number = turn["id"]
        meta = self._speech[number]
        if previous is None or meta.split or not self._same_source(previous, turn):
            return number
        before = previous["id"]
        first = self._speech[before].group
        if meta.merge_with == before:
            return first
        gap = self.turn_starts[number] - self.turn_times[before]
        duration = self.turn_times[number] - self.turn_starts[first]
        if (self.turn_channels[number] != "typed" and 0 <= gap <= GROUP_GAP_SECONDS + 1e-9
                and duration <= GROUP_SPAN_SECONDS):
            return first
        return number

    def _project(self, changed, *, new=False, expired=None):
        """常规追加只比较相邻两句。迟到、窗口淘汰或编辑时按采集顺序重排，差量回传。"""
        number = changed["id"]
        if not new and number in self.turn_echoes:
            self.room.corrected(number)
        previous = self._last_in_order
        if new and (not previous or (previous["id"] in self._speech
                                     and self.turn_starts[number] >= self._last_start)):
            # 窗口前移只截短被淘汰的首段。若从窗口头重新计算时长上限，
            # 后面每个已成形的段落都会跟着移位并反复发送 corrected。
            if expired and expired.group == number - self.turns.maxlen:
                affected = self.ordered(t for t in self.turns if self._speech[t["id"]].group == expired.group)
                for turn in affected:
                    self._speech[turn["id"]].group = affected[0]["id"]
                    self._send_speech(turn, "corrected")
            rows = (changed,)
        else:
            previous = None
            rows = self.ordered(self.turns)
        for turn in rows:
            i = turn["id"]
            meta = self._speech[i]
            first = self._group_start(previous, turn)
            if not previous or not self._system_echo(turn, previous):
                previous = turn
            if i != number and first == meta.group:
                continue
            meta.group = first
            self._send_speech(turn, "turn" if new and i == number else "corrected")
        self._last_in_order = previous
        # 乱序检测使用原始末条的时刻，哪怕它是衔接时跳过的麦克风回声。
        self._last_start = self.turn_starts[rows[-1]["id"]]

    def _send_speech(self, turn, event):
        i = turn["id"]
        meta = self._speech[i]
        self.send(event, turn=turn.copy(), channel=self.turn_channels[i], segment=turn["segment"],
                  start=self.turn_starts[i], end=self.turn_times[i], captureId=self.turn_epochs[i],
                  speakerConfirmed=meta.speaker_confirmed,
                  manualOnly=meta.manual_only or i in self.turn_echoes,
                  groupStartId=meta.group, revision=meta.revision, suspectedEcho=i in self.turn_echoes)

    def on_turn(self, turn, channel, action, key):
        turn["segment"] = self.segment
        number = turn["id"]
        end = self.turn_times[number]
        speaker = turn["speaker"]
        expired = self._speech.pop(number - self.turns.maxlen, None)
        timed = self.turn_starts[number] < end
        # 双路正常时，无时钟或疑似串音的麦克风混合声不能顶替远端问题。
        # 断流时仍取采集区间内的现场混合声，不能只看回调时刻是否已恢复。
        manual = (self.source == "both" and channel == "mic" and speaker == "room" and
                  (self._mic_speaker((self.turn_starts[number], end)) == "me"
                   if timed else not self._system_missing()))
        if timed and self._uncertain(channel, self.turn_starts[number], end):
            manual = True
        start = self.turn_starts[number]
        trusted = channel != "typed" and timed and self._trusted_interval(channel, start, end)
        practice = channel != "typed" and self.room.protects(start, end, trusted)
        self._speech[number] = _Speech(manual_only=manual, speaker_confirmed=channel == "typed",
                                       practice=practice, trusted=trusted)
        # 保存记录可能比可选原话窗口长。只在已选择保存时随同这条原话保留归属。
        if self.keep:
            turn.update(channel=channel, speakerConfirmed=channel == "typed",
                        suspectedEcho=number in self.turn_echoes)
        if channel != "typed":
            self._decoded[channel] = max(self._decoded.get(channel, 0), end)
        self._project(turn, new=True, expired=expired)
        if self.count == self.turns.maxlen + 1:
            self.send("notice", message="已超过近期转写窗口，较早的原话将不再供提问使用。")
        if self.focus_id and not self.find_turn(self.focus_id):
            self.clear("原话已离开近期记录。")
            self.focus_id = 0
            self.pinned = False
        if self._latest and not self.find_turn(self._latest):
            self._latest = 0

        previous = self._latest
        previous_end = self.turn_times.get(previous, float("-inf"))
        candidate = self._candidate(turn)
        if channel == "typed" and candidate:
            for lane, at in self._audio_end.items():
                self._decoded[lane] = max(at, self._decoded.get(lane, 0))
        if candidate and end >= previous_end:
            self._latest = number
        correction = (number not in self.turn_echoes and not manual and end >= previous_end
                      and self.policy.is_correction(turn["text"]))
        tail = self._tail
        if tail and candidate and (channel == tail.channel and end >= tail.end or channel == "typed"):
            # 带时间戳的后续音频只排队，不能替代按键时尚未定稿的原话。
            if timed and end > tail.pressed:
                return
            self._cancel_tail()
            self.cue_busy = False
            if correction:
                self._retract(turn["text"], previous)
            self._ask(number, "cue", pressed=tail.pressed, tail=tail, regenerate=tail.regenerate)
            return
        if correction:
            self._retract(turn["text"], previous)
        if not self.active or self._tail:
            return
        if speaker == "me" and self.cue_busy and self.automatic:
            self.clear("已收到你的接话，可手动继续提问。")
        if self._latest != number:
            if not self.focus_id and not self._latest:
                self.focus_id = number
                self.focus()
            return
        if self.pinned or (self.automatic and (self.cue_busy or self.last_cue)):
            self.queued = number
            self.focus()
            return
        self.focus_id, self.queued = number, 0
        self.focus()
        # 跟随可以继续移动阅读位置，但不能自动改掉正在生成或刚完成的答案。
        if (self.auto and not self.cue_busy and not self.last_cue
                and speaker == "other" and end >= self.auto_since
                and self.policy.should_nudge(turn["text"])):
            self.request("cue", automatic=True)

    def _retract(self, text, previous):
        # 没有明确相邻原话的私聊、已换题或跨段的发言都不能撤回答案。
        attempt = self._cues.get(self.serial if self.cue_busy else self._last_serial)
        if (not attempt or previous != attempt.focus or previous <= self.start_count
                or previous not in attempt.heard or not attempt.source_ids):
            return
        # latest 会跳过本人接话等非候选，故还须按真实采集顺序核对完整范围。
        turn = self.turns[-1]
        expected = (*attempt.source_ids, turn["id"])
        rows = self.ordered(self.turns)[-len(expected):]
        if (tuple(t["id"] for t in rows) != expected or not self._same_source(rows[-2], turn)
                or self.turn_starts[turn["id"]] < self.turn_times[previous]):
            return
        self._withdraw("现场已更正 · " + text[:180], cue_sources=attempt.source_ids)
        if self.cue_busy:
            return
        self.pinned, self.queued = False, 0
        self.focus_id = self._latest
        self.focus()

    def _selection(self, target, source, selection, cutoff):
        """用真实采集顺序核对用户所见的闭区间。旧建议引用已经锁定的编号。"""
        number = target["id"]
        ordered = self._range_order(target)
        if source and "startId" not in selection:
            by_id = {t["id"]: t for t in ordered}
            if not all(i in by_id for i in source.source_ids):
                return
            rows = [by_id[i] for i in source.source_ids]
        elif "startId" in selection:
            start = selection["startId"]
            if type(start) is not int:
                return
            first = next((i for i, t in enumerate(ordered) if t["id"] == start), None)
            if first is None:
                return
            rows = ordered[first:ordered.index(target) + 1]
            if not rows or len(rows) > 1 and not all(self._same_source(t, target) for t in rows):
                return
            if source and tuple(t["id"] for t in rows) != source.source_ids:
                return
        else:
            rows = [target]
            first = self._speech[number].group
            index = ordered.index(target)
            while index and len(rows) < FOCUS_FRAGMENTS and rows[0]["id"] != first:
                prev = ordered[index - 1]
                before = prev["id"]
                if (self._speech[before].requested
                        or cutoff is not None and self.turn_times[before] > cutoff
                        or not self.policy.continues_question(prev["text"], rows[0]["text"])):
                    break
                rows.insert(0, prev)
                index -= 1
        for name, expected in (("sourceIds", [t["id"] for t in rows]),
                               ("sourceRevisions", [self._speech[t["id"]].revision for t in rows])):
            if name in selection:
                actual = selection[name]
                if actual != expected or any(type(i) is not int for i in actual):
                    return
        return rows

    def _ask(self, number, action, *, pressed=None, tail=None, source_serial=None, regenerate=False,
             selection=None):
        target = self.find_turn(number)
        if tail and (self.turn_times.get(number, 0) > tail.pressed or
                     self._now() - tail.pressed >= self.TAIL_TIMEOUT):
            if not self.cue_busy:
                self.send("failed", serial=self.serial, operationId=tail.operation_id, focus=0,
                          message="未能确认按键时的原话，请重新按键。")
            return
        if not target or target["segment"] != self.segment:
            self.send("notice", message="请先选择本段中的原话。")
            return
        if self._speech[number].practice and not (selection and selection.get("id") == number):
            self.send("notice", message="请先选择需要帮助的练习原话。")
            return
        if action not in ("cue", "shorten", "followup", "translate"):
            self.send("notice", message="未知的回答动作。")
            return
        if pressed is not None and self.policy.is_transition(target["text"]):
            message = "这句是过渡语，请选择具体原话或等下一题。"
            if tail and tail.operation_id:
                self.send("failed", serial=self.serial, operationId=tail.operation_id, focus=0, message=message)
            else:
                self.send("notice", code="transition", message=message)
            return
        source = None
        if action in ("shorten", "translate", "followup"):
            if source_serial is None and number == self.focus_id and self.last_cue:
                source_serial = self._last_serial
            if source_serial is not None or action != "followup":
                source = self._cues.get(source_serial) if type(source_serial) is int else None
                if not source or source.focus != number or not source.headline:
                    self.send("notice", message="请先选中本段中仍有效的已完成建议。")
                    return
        rows = self._selection(target, source, selection or {}, tail.pressed if tail else None)
        if not rows:
            self.send("notice", message="原话范围、来源或版本已变化，请重新选择。")
            return
        current = self._cues.get(self.serial) if self.cue_busy else None
        if number != self.focus_id and not (current and current.focus == number):
            self.clear()
        self.focus_id, self.pinned = number, True
        self.queued = self._latest if self._latest != number else 0
        self.focus()
        self.request(action, pressed=pressed, tail=tail, source=source, regenerate=regenerate, rows=rows)

    def request(self, action, automatic=False, *, pressed=None, tail=None, source=None, regenerate=False,
                rows=None):
        target = self.find_turn(self.focus_id)
        if not target or not (self.active or self.paused) or self._invalid_context:
            return
        number = target["id"]
        rows = rows or [target]
        ids = tuple(t["id"] for t in rows)
        revisions = tuple(self._speech[i].revision for i in ids)
        key = (ids, revisions, action, self.rev, source.serial if source else 0)
        if not regenerate and (self._request_key if self.cue_busy else self._answer_key) == key:
            return
        previous = source.headline if source else ""
        focus = self._model_turn(target)
        if len(ids) > 1:
            focus["sourceIds"] = list(ids)
            focus["text"] = " ".join(t["text"] for t in rows)
        self._speech[number].requested = True
        self.cancel_cue()
        self._request_key = key
        self.cue_busy, self.automatic = True, automatic
        self.cancel = cancel = threading.Event()
        serial, barrier = self.serial, self._barrier
        self.operation_id = operation = tail.operation_id if tail and tail.operation_id else serial
        pressed = self._now() if pressed is None else pressed
        params, deps = self._snapshot(True, tail.pressed if tail else None, number)
        params.update(tail.options if tail else self._generation("cue"))
        attempt = self._cues[serial] = _Attempt.capture(serial, deps, params["turns"], True, number)
        attempt.source_ids = ids
        local_practice = any(self._speech[i].practice for i in ids)
        if local_practice:
            params["isolated"] = True
            # 和显式「求助」一样计入发起时的当前题，不依赖模型何时返回。
            self.room.mark_help()
        self.send("pending", serial=serial, focus=number, action=action, automatic=automatic,
                  operationId=operation, sourceIds=list(ids), sourceRevisions=list(revisions),
                  model=params["model"], effort=params["effort"], pressed=pressed,
                  optionsVersion=tail.version if tail else self._settings_rev,
                  position=tail.position if tail else self._position,
                  **({"sourceSerial":source.serial} if source else {}))

        def valid():
            # sid 只标记采集代次。reset、改答、撤权和停止均使原请求失效。
            return (self.serial == serial and self.cue_busy and self._cues.get(serial) is attempt
                    and not cancel.is_set())

        def update(stage, text):
            with self.lock:
                if not valid():
                    return
                if stage == "cueProgress":
                    self.send(stage, serial=serial, operationId=operation, focus=number, message=text)
                    return
                if stage == "cueActivity":
                    self.send(stage, serial=serial, operationId=operation, focus=number, **text)
                    return
                result = dict(headline=text, points=[], provider="codex", warning="",
                              source="", document="")
                if stage == "result":
                    if focus["segment"] == self.segment:
                        self._answer_key = key
                        self.last_cue = result
                        self._last_serial = serial
                    attempt.headline = text
                    self.cue_busy = False
                    refs = "、".join(f"#{i}" for i in ids)
                    label = f"【第 {focus['segment']} 段原话 {refs} 的现场建议，非实际发言】"
                    if not local_practice:
                        self.messages.append(_Entry("assistant", label + text, attempt, self._now()))
                self.send(stage, focus=number, action=action, serial=serial, operationId=operation, result=result,
                          ms=round(1000 * (self._now() - pressed)))

        def work():
            try:
                if not self._ready(barrier, cancel):
                    return
                reply = self.agent.cue(
                    action=action, focus=focus, previous=previous, cancel=cancel,
                    on_text=lambda s: update("preview", s),
                    on_progress=TurnProgress(lambda s: update("cueProgress", s),
                                             lambda row: update("cueActivity", row)), **params)
                if not isinstance(reply, str) or not reply.strip():
                    raise RuntimeError("Codex 未返回完整回答，请重试。")
                update("result", reply)
            except Exception as exc:
                with self.lock:
                    if valid():
                        self.cue_busy = False
                        self.send("failed", serial=serial, operationId=operation, focus=number,
                                  message=str(exc) or "Codex 请求失败，请重试。")

        self.timer = _later(self.delay if automatic else 0, work)

    def correct(self, msg):
        target = self.find_turn(msg.get('id'))
        if not target or target['segment'] != self.segment:
            self.send("notice", message="只能修正本段中的原话。")
            return
        speaker = msg.get("speaker", target["speaker"])
        if speaker not in ("me", "other", "room"):
            raise ValueError("请选择本人、对方或混合声。")
        value = checked(msg.get("text", target["text"]), 6000, "修正", True)
        number = target["id"]
        meta = self._speech[number]
        confirm = "speaker" in msg and not meta.speaker_confirmed
        changed = value != target["text"] or speaker != target["speaker"] or confirm
        if "splitBefore" in msg:
            split = msg["splitBefore"]
            if type(split) is not bool:
                raise ValueError("请选择拆开或并入上一段。")
            previous = 0
            if not split:
                ordered = self._range_order(target)
                pos = ordered.index(target)
                if not pos or not self._same_source(ordered[pos-1], dict(target, speaker=speaker)):
                    raise ValueError("只能并入同一采集段、来源和说话人的上一条原话。")
                previous = ordered[pos-1]["id"]
            meta.split, meta.merge_with = split, previous
        if not changed:
            if "splitBefore" in msg:
                self._project(target)
            return
        # 保留原始识别供本人核对，推理只读 text。保存和推理都取修正值。
        target.setdefault("original", target["text"])
        target["text"] = value
        if "speaker" in msg:
            self.turn_echoes.discard(number)
            meta.manual_only = False
            meta.speaker_confirmed = True
            if "speakerConfirmed" in target:
                target.update(speakerConfirmed=True, suspectedEcho=False)
        target["speaker"] = speaker
        meta.revision += 1
        self.room.corrected(number)
        meta.requested = False
        self._latest = self._latest_at(float("inf"))
        self._withdraw("已修正原话，可重新回答。", turn=target["id"])
        if not (self.cue_busy or self.last_cue):
            self.focus_id, self.pinned = target["id"], True
        self.queued = self._latest if self._latest != self.focus_id else 0
        self._project(target)
        self.focus()

    def dispatch(self, cmd, msg):
        if cmd == "room":
            self.room.handle(msg)
        elif cmd == "context":
            try:
                self.update_context(msg)
            except (ValueError, TypeError) as exc:
                self._invalid_context = True
                self.room.reconcile()
                self._retry = None
                self.cancel_chat()
                self.clear()
                raise ValueError(str(exc)) from exc
        elif cmd in ("chat", "ask", "steer") and self._invalid_context:
            raise ValueError("上次资料更新失败，请检查资料并重新提交。")
        elif cmd == "correct" and (self.active or self.paused):
            self.correct(msg)
        elif cmd == "searchDecision":
            self._decide_search(msg)
        elif cmd == "steer":
            self.steer(msg.get("text"), msg.get("requestId"))
        elif cmd == "chat":
            # 同一个 sid 在停听后仍有效。不能把迟到的附件确认当作新一轮准备请求。
            scope = self._chat_scope()
            if (("expectedLive" in msg and msg["expectedLive"] is not scope.live)
                    or ("expectedRevision" in msg and (type(msg["expectedRevision"]) is not int
                                                       or msg["expectedRevision"] != scope.revision))):
                self.send("notice", requestId=msg.get("requestId"), message="阶段或资料已变化，请确认后再发送。")
                return
            if "retry" in msg:
                live = self.active or self.paused or self.draining
                if (not self._retry or type(msg["retry"]) is not int or msg["retry"] != self._retry[0]
                        or self._retry[2].live != live or msg.get("text")):
                    self.send("notice", requestId=msg.get("requestId"), message="这次请求已失效，请直接发送新问题。")
                    return
                _, skill, state = self._retry
                self.chat(state.task, skill, retry=state, request_id=msg.get("requestId"))
            else:
                self.chat(msg.get("text"), msg.get("skill", ""), request_id=msg.get("requestId"))
        elif cmd == "ask" and (self.active or self.paused):
            action = msg.get("action", "cue")
            regenerate = msg.get("regenerate") is True
            if "sourceSerial" in msg and (type(msg["sourceSerial"]) is not int
                                          or action not in ("shorten", "translate", "followup")):
                self.send("notice", message="请先选中已有回答。")
            elif action == "latest":
                if any(k in msg for k in ("startId", "sourceIds", "sourceRevisions")):
                    self.send("notice", message="请用指定原话操作选择范围。")
                else:
                    self.latest(msg.get("pressedAt"), regenerate=regenerate)
            else:
                self._ask(msg.get("id", self.focus_id), action, source_serial=msg.get("sourceSerial"),
                          regenerate=regenerate, selection=msg)
        elif cmd == "select" and (self.active or self.paused):
            target = self.find_turn(msg.get("id"))
            if target and target["segment"] == self.segment:
                self.select(target["id"], True)
                self.queued = self._latest if self._latest != self.focus_id else 0
                self.focus()
            else:
                self.send("notice", message="请先选择本段中的原话。")
        elif cmd == "unpin" and (self.active or self.paused):
            self.queued, self.pinned = 0, False
            if self._latest and not self._tail:
                self.focus_id = self._latest
            self.focus()
        elif cmd == "retrySave":
            if self.save_failed and not (self.active or self.paused or self.draining):
                self._save()
        elif cmd == "reset" and self._saving and not (self.save_failed and msg.get("discard") is True):
            self.send("notice", message="本段转写仍在保存，请稍候。")
        elif cmd == "stop" and self.draining:
            self.pause_requested = False
        elif cmd == "turn" and self.active:
            speaker = msg.get("speaker", "other")
            if speaker in ("me", "other", "room"):
                self.append(speaker, checked(msg.get("text"), 6000, "原话", True))
        else:
            super().dispatch(cmd, msg)
