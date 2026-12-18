"""旧诊断入口。线上请求全部交给一次性 SDK 文字适配，保留离线消息回放。"""
from .codex_runtime import _catalog, _check_thread, _mcp_names
from . import sdk_text
from .sdk_text import Prepared, _choose, _validate, models, preferred

_LIMIT = sdk_text._LIMIT


def complete(prompt, *, schema, cancel=None, model="", effort="minimal", on_delta=None, prepared=None):
    if schema is None:
        raise RuntimeError("需要 JSON 对象结构")
    return sdk_text._complete(prompt, schema=schema, cancel=cancel, model=model, effort=effort,
                              on_delta=on_delta, prepared=prepared, choose=_choose)


def _answer(events, on_delta=None, *, cancel=None):
    """回放已归属单轮的旧诊断事件，不负责读管道、请求配对或跨轮分发。"""
    messages = sdk_text._AnswerPreview(None, None)
    size = 0
    for event in events:
        sdk_text._check(cancel)
        method, p = event["method"], event["params"]
        if method == "turn/completed":
            if p["turn"]["status"] != "completed" or p["turn"].get("error"):
                break
            pieces = messages.finish()
        elif method == "item/agentMessage/delta":
            size += len(p["delta"])
            if size > _LIMIT:
                raise RuntimeError("Codex 输出过长")
            pieces = messages.feed(method, p)
        elif method in ("item/started", "item/completed"):
            if p["item"]["type"] in ("userMessage", "reasoning"):
                continue
            if p["item"]["type"] != "agentMessage":
                raise RuntimeError("出现非文字操作，已中止")
            pieces = messages.feed(method, p)
        elif method == "error":
            if p.get("willRetry") is True:
                messages.reset()
                continue
            break
        else:
            continue
        for piece in pieces:
            if on_delta is not None:
                on_delta(piece)
                sdk_text._check(cancel)
        if method == "turn/completed":
            if messages.text:
                return messages.text
            break
    raise RuntimeError("Codex 未返回完整回答")
