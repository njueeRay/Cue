"""独立的一次性纯文字请求。传输、审批和轮次生命周期复用 Cue 的 SDK 适配。"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from uuid import uuid4

from openai_codex import CodexConfig
from openai_codex.models import Notification, UnknownNotification

from . import codex_runtime as runtime
from .participant import Participant, _Client, _data, _deny, _error, _settings

_TIMEOUT = 35
_LIMIT = 16384


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise RuntimeError("已取消")


def _choose(rows, model, effort):
    """尊重显式选择，缺省使用目录标记的默认模型或首个可见文本模型。"""
    if not rows:
        raise RuntimeError("没有可用的文本模型")
    if not model:
        model = next((r["id"] for r in rows if r.get("default")), rows[0]["id"])
    row = next((r for r in rows if r["id"] == model), None)
    if not row:
        raise RuntimeError("所选文本模型不可用")
    choices = row["efforts"]
    if effort in (None, "", "minimal"):
        order = ("minimal", "low", "none", "medium", "high", "xhigh", "max", "ultra")
        effort = next((e for e in order if e in choices), choices[0] if choices else "")
    elif effort not in choices:
        raise RuntimeError("所选模型不支持此推理强度")
    return model, effort


def preferred(rows):
    return _choose(rows, "", "") if rows else ("", "")


class _TextClient(_Client):
    """只检查 SDK 已分发的事件。拒绝工具后，即使模型继续回答也不交付结果。"""

    def __init__(self, config):
        self.failure = None
        self.size = 0
        self.fragments = None
        super().__init__(config, approval_handler=self._reject)

    def _reject(self, method, params):
        self.failure = "已拒绝工具或审批请求"
        return _deny(method, params)

    def check(self):
        if self.failure:
            raise RuntimeError(self.failure)

    def next_notification(self):
        event = super().next_notification()
        if event.method.startswith(("mcpServer/", "mcp/", "item/mcpToolCall/")):
            self.failure = "检测到 MCP 活动，已中止"
        return event

    def next_turn_notification(self, turn_id):
        event = super().next_turn_notification(turn_id)
        self.check()
        if event.method in ("item/started", "item/completed", "item/agentMessage/delta"):
            payload = event.payload
            params = payload.params if isinstance(payload, UnknownNotification) else _data(payload)
            if event.method == "item/agentMessage/delta":
                self.size += len(params["delta"])
                if self.size > _LIMIT:
                    raise RuntimeError("Codex 输出过长")
            elif params["item"]["type"] not in ("userMessage", "reasoning", "agentMessage"):
                raise RuntimeError("出现非文字操作，已中止")
            if (self.fragments is not None and params.get("threadId") == self.fragments.thread
                    and params.get("turnId") == turn_id):
                local_id = self.fragments.observe(event.method, params)
                if local_id is not None:
                    # 旧协议的匿名条目只在本轮补标识，供 Participant 校验完成事件。
                    item = dict(params["item"], id=local_id)
                    return Notification(event.method, UnknownNotification(dict(params, item=item)))
        elif event.method == "error" and self.fragments is not None:
            self.fragments.reset()
        return event


def _config(binary, cwd, env, servers):
    # 0.177.4 的 config.env 合并父环境。用 env -u 仅传待移除的键名，
    # 避免将代理、令牌值等放在命令行中，也不修改当前进程环境。
    flags = (*_settings(servers), "skills.include_instructions=false", "skills.bundled.enabled=false",
             "features.skip_host_skill_discovery=true",
             "features.skill_search=false", "features.tool_search=false",
             "features.search_tool=false", "features.standalone_web_search=false",
             "features.web_search_request=false", "features.web_search_cached=false")
    remove = [arg for key in os.environ.keys() - env.keys() for arg in ("-u", key)]
    args = ("/usr/bin/env", *remove, binary, *(arg for flag in flags for arg in ("-c", flag)),
            "app-server", "--listen", "stdio://")
    return CodexConfig(codex_bin=binary, cwd=cwd, env=env, client_name="cue",
                       client_title="Cue", launch_args_override=args)


def _auth(client):
    if (_data(client.account_read()).get("account") or {}).get("type") != "chatgpt":
        raise RuntimeError("请在 Codex 登录 ChatGPT 后重试。")
    client.check()


@contextmanager
def _session(cancel=None):
    """文字桥不探测网页能力、不枚举技能，不复用会议或工作线程。"""
    _check(cancel)
    binary = runtime._binary()
    if not binary:
        raise RuntimeError("没有找到本机 Codex CLI")
    env = runtime._env()
    agent = Participant()
    agent.home = Path(env.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    agent.servers = runtime._mcp_names(agent.home)
    directory = tempfile.TemporaryDirectory(prefix="cue-text-")
    with directory as cwd:
        client = _TextClient(_config(binary, cwd, env, agent.servers))
        try:
            client.start()
            client.initialize()
            _auth(client)
            _check(cancel)
            agent.client, agent.directory = client, directory
            threading.Thread(target=agent._watch, args=(client,), daemon=True).start()
            yield agent
        finally:
            with agent.lock:
                agent.closed = True
                agent.client = None
            client.close()


def available():
    try:
        with _session():
            return True
    except Exception:
        return False


def models(cancel=None):
    try:
        with _session(cancel) as agent:
            return runtime._catalog(agent.client, cancel=cancel)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(_error(exc)) from None


@contextmanager
def _prepared(cancel, model, effort, *, choose=_choose):
    with _session(cancel) as agent:
        client = agent.client
        agent.items = runtime._catalog(client, cancel=cancel)
        model, effort = choose(agent.items, model, effort)
        _check(cancel)
        client.check()
        lane = agent._open(client, agent.version, model, effort, text_only=True)
        try:
            client.check()
            _check(cancel)
            yield agent, lane
        finally:
            agent._drop(lane)


class _AnswerPreview:
    """文字与 JSON 共用同一交付边界。仅向前端追加已确认属于终稿的片段。"""
    def __init__(self, thread, append):
        self.thread, self.append = thread, append
        self.seen = False
        self.reset()

    def observe(self, method, params):
        item = params.get("item")
        if item is not None and item["type"] != "agentMessage":
            return
        self.seen = True
        for piece in self.feed(method, params):
            # 即使匿名条目标注 final_answer，也不能证明后续无 ID 的增量属于它。
            if self.source != self.anonymous:
                self._emit(piece)
        if item is not None and item.get("id") is None:
            return params.get("itemId") or self.anonymous

    def _emit(self, piece):
        self.value += piece
        self.append(self.value.strip())

    def verify(self, text):
        pieces = list(self.finish())
        if self.text is None or self.text.strip() != text:
            raise RuntimeError("Codex 未返回唯一且完整的回答")
        for piece in pieces:
            self._emit(piece)

    def reset(self):
        self.value = ""
        self.anonymous = uuid4().hex
        self.source = None
        self.legacy = {}
        self.ignored = set()
        self.early = {}
        self.text = None

    def feed(self, method, params):
        is_delta = method == "item/agentMessage/delta"
        item = params if is_delta else params["item"]
        key = None if is_delta else item.get("id")
        if key is None:
            key = params.get("itemId")
        phase = item.get("phase")
        if phase is None:
            phase = params.get("phase")
        if key is not None:
            if not isinstance(key, str) or not key:
                raise ValueError
            self.anonymous = None  # Don't splice unidentified fragments into a tagged stream.
        else:
            if method == "item/started" or (phase == "final_answer" and self.anonymous in self.ignored):
                self.anonymous = uuid4().hex
            if self.anonymous is None:
                return
            key = self.anonymous

        if key in self.ignored or (self.source is not None and key != self.source):
            return
        if (phase not in (None, "final_answer") or item.get("error")
                or item.get("status") in ("failed", "interrupted", "cancelled", "incomplete")):
            self.ignored.add(key)
            self.early.pop(key, None)
            return

        if phase == "final_answer":
            self.source = key
        if is_delta and params["delta"]:
            self.early.setdefault(key, []).append(params["delta"])
        if method == "item/completed":
            text = item["text"]
            if not isinstance(text, str) or len(text) > _LIMIT:
                raise ValueError
            # 缺少开头的片段不能直接追加到前端，等待本条完整文本。
            if not text.startswith("".join(self.early.get(key, ()))):
                self.early.pop(key, None)
            self.ignored.add(key)
            if self.source is None:
                self.legacy[key] = text
            else:
                self.text = text

        if self.source is not None:
            yield from self.early.pop(key, ())

    def finish(self):
        # A completed unphased item may still be superseded by a real final.
        # Don't replay stale or conflicting deltas, even from the same item.
        if self.source is None and len(self.legacy) == 1:
            key, self.text = next(iter(self.legacy.items()))
            if self.text and "".join(self.early.get(key, ())) == self.text:
                yield from self.early.pop(key, ())


class Prepared:
    """一次性预热。后台只建空线程，首次领取后才允许发送请求。"""

    def __init__(self, model, effort, idle=120):
        self.key = model, effort
        self.idle = idle
        self.ready = threading.Event()
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.connection = None
        self.claimed = False
        self.worker = threading.Thread(target=self._open, name="cue-warm", daemon=True)
        self.worker.start()

    def _open(self):
        try:
            with _prepared(self.closed, *self.key) as connection:
                self.connection = connection
                self.ready.set()
                if not self.closed.wait(self.idle):
                    with self.lock:
                        if not self.claimed:
                            self.closed.set()
                    self.closed.wait()
        except Exception:
            # 预热失败时没有发送过输入，领取者可安全使用新的临时线程。
            pass
        finally:
            self.connection = None
            self.closed.set()
            self.ready.set()

    def close(self):
        self.closed.set()

    @contextmanager
    def take(self, cancel, model, effort):
        with self.lock:
            if self.claimed:
                raise RuntimeError("此连接已使用")
            self.claimed = True
        try:
            deadline = time.monotonic() + _TIMEOUT
            while not self.ready.wait(.04):
                _check(cancel)
                if time.monotonic() >= deadline:
                    raise RuntimeError("Codex 预热等待超时")
            _check(cancel)
            connection = self.connection
            if not connection or self.closed.is_set() or self.key != (model, effort):
                self.close()
                with _prepared(cancel, model, effort) as fresh:
                    yield fresh
                return
            _, lane = connection
            _auth(lane.client)
            _check(cancel)
            yield connection
        finally:
            self.close()


def complete(prompt, *, schema=None, cancel=None, model="", effort="", on_delta=None, prepared=None):
    """仅追加新文字。已发前缀发生替换时终止，避免把两次尝试拼成伪造答案。"""
    return _complete(prompt, schema=schema, cancel=cancel, model=model, effort=effort,
                     on_delta=on_delta, prepared=prepared, choose=_choose)


def _complete(prompt, *, schema, cancel, model, effort, on_delta, prepared, choose):
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 24000:
        raise RuntimeError("输入为空或超过 24000 字符")
    if schema is not None and (not isinstance(schema, dict) or schema.get("type") != "object"):
        raise RuntimeError("需要 JSON 对象结构")
    cancel = cancel if cancel is not None else threading.Event()
    _check(cancel)
    sent = ""

    def append(text):
        nonlocal sent
        _check(cancel)
        if not isinstance(text, str) or len(text) > _LIMIT:
            raise RuntimeError("Codex 输出过长或格式异常")
        if on_delta is None:
            return
        if not text.startswith(sent):
            raise RuntimeError("Codex 已替换先前输出，本次流式回答已停止。")
        if text != sent:
            on_delta(text[len(sent):])
            sent = text
            _check(cancel)

    try:
        scope = (prepared.take(cancel, model, effort) if prepared is not None
                 else _prepared(cancel, model, effort, choose=choose))
        with scope as (agent, lane):
            _check(cancel)
            lane.schema, lane.timeout = schema, _TIMEOUT
            client = lane.client
            client.check()
            fragments = _AnswerPreview(lane.thread, append)
            client.fragments = fragments
            try:
                # Participant 的累计快照不含条目标识或阶段，不能作为第二条增量来源。
                text = agent._run(lane, "text", prompt, None, cancel, lambda _: None, lambda _: None)
            finally:
                client.fragments = None
            _check(cancel)
            client.check()
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("Codex 未返回完整回答")
            result = text
            if schema is not None:
                result = json.loads(text, parse_constant=_invalid_constant)
                if not isinstance(result, dict):
                    raise ValueError
                _validate(result, schema)
            if fragments.seen:
                fragments.verify(text)
            append(text)
            _check(cancel)
            return result
    except Exception as exc:
        _check(cancel)
        if type(exc) is RuntimeError:
            raise
        raise RuntimeError(_error(exc)) from None


def _invalid_constant(_):
    raise ValueError


def _check_basic(value, schema):
    """Local checks for Cue's object/array/scalar schema without optional MCP deps."""
    types = {"object": (dict,), "array": (list,), "string": (str,), "integer": (int,),
             "number": (int, float), "boolean": (bool,), "null": (type(None),)}
    kind = schema.get("type")
    if kind in types and type(value) not in types[kind]:
        raise ValueError
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError
    if isinstance(value, dict):
        fields = schema.get("properties", {})
        if not set(schema.get("required", ())).issubset(value):
            raise ValueError
        if schema.get("additionalProperties") is False and value.keys() - fields.keys():
            raise ValueError
        for key in fields.keys() & value.keys():
            _check_basic(value[key], fields[key])
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", _LIMIT):
            raise ValueError
        for entry in value:
            _check_basic(entry, schema.get("items", {}))


def _validate(result, schema):
    # Never fetch external schema references. The core installation has no MCP extras.
    try:
        from jsonschema import Draft202012Validator
        from referencing import Registry
    except ImportError:
        _check_basic(result, schema)
        return
    try:
        valid = Draft202012Validator(schema, registry=Registry()).is_valid(result)
    except Exception:
        valid = False
    if not valid:
        raise RuntimeError("Codex 回答与 JSON 结构不符")
