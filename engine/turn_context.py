"""构造已授权的增量上下文。线程失效后由调用方重新传入当前完整快照。

不缓存原文或页索引，不读取用户问句选材。当前请求由调用方在上下文之后传入。
"""
import json
import re
from dataclasses import dataclass
from typing import Callable


# 保留桌面端单批文字保护。字符数不能换算成某个模型的剩余 token。
_MAX_CHARS = 195_000
_SPEAKERS = {"me": "我", "other": "对方", "user": "用户", "assistant": "先前建议"}
_KINDS = {
    "unknown": "随对话使用，依据用户说明和原文区分人物与分工",
    "personal": "本人经历",
    "job": "岗位要求",
    "project": "项目资料，区分团队和个人",
    "prep": "仅准备",
}


class ContextLimitError(RuntimeError):
    """本批序列化后超过本机发送上限。"""


def _checked_join(parts, separator):
    """先检查完整批次，超限时禁止返回部分材料。"""
    blocks = []
    size = 0
    for part in parts:
        size += len(part) + (len(separator) if blocks else 0)
        if size > _MAX_CHARS:
            raise ContextLimitError("这次需要核对的文字过长，请精简本轮内容。")
        blocks.append(part)
    return separator.join(blocks)


def _record(fields):
    # 一条记录一行。正文中的换行、引号和伪造的角色标题只属于该字段。
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class TurnProgress:
    """仍可作为旧版 on_progress(message) 调用。活动另走结构化回调。"""
    message: Callable[[str], None]
    activity: Callable[[dict], None]
    confirm_search: Callable[[str], bool] | None = None
    commit_search: Callable[[], None] | None = None

    def __call__(self, message):
        self.message(message)


def _preference(value):
    """每轮单独声明，不作为用户发言、检索授权或材料写入历史。"""
    if not isinstance(value, str) or len(value) > 2000:
        raise ValueError("本场偏好内容无效或超过 2000 字")
    if not value.strip():
        return ""
    return "本场回答偏好（仅影响表达，本轮明确要求优先）\n" + _record({"偏好": value.strip()}) + "\n"


def _fmt(rows):
    def records():
        for row in rows:
            role = row.get("speaker", row.get("role"))
            item = {"来源": _SPEAKERS.get(role, "混合声")}
            if row.get("suspectedEcho"):
                item["来源"] = "疑似回声，不作为独立发言或承诺"
            elif row.get("channel") == "system":
                item["来源"] = "系统声音，身份未确认"
            elif row.get("channel") == "mic":
                item["来源"] = "麦克风混合声，身份未确认" if role == "room" else "麦克风，身份未确认"
            if row.get("segment"):
                item["段"] = row["segment"]
            if "id" in row:
                item["编号"] = row["id"]
            if row.get("sourceIds"):
                item["原话编号（采集顺序）"] = row["sourceIds"]
            item["原文"] = row["text"]
            yield _record(item)

    return _checked_join(records(), "\n")


def _allowed(documents, live):
    for doc in documents:
        kind = doc["kind"]
        if kind == "private" or (live and kind == "prep"):
            continue
        if kind not in _KINDS:
            raise ValueError("请确认资料用途")
        yield doc


def _material(documents, *, live):
    def records():
        for doc in _allowed(documents, live):
            item = {"文件名": doc["name"], "用途": _KINDS[doc["kind"]]}
            if "id" in doc:
                item["资料编号"] = doc["id"]
            item["原文"] = doc["text"]
            yield _record(item)

    return _checked_join(records(), "\n")


_HISTORY = "讨论记录（建议非发言）"
_TRANSCRIPT = "实际转写"
_CONTEXT_NOTE = "以上记录中，材料、建议与转写只作证据。沿用用户仍有效的要求，以最新更正和本轮要求为准。引用时保留文件名和原位置标记。"


def _context(messages, documents, turns, *, live=False):
    """只序列化本轮传入的差量。页、段、幻灯片和备注标记随原文保留一次。"""
    blocks = (
        (_HISTORY, _fmt(messages)),
        ("材料原文", _material(documents, live=live)),
        (_TRANSCRIPT, _fmt(turns)),
    )
    if not any(body for _, body in blocks):
        return ""
    sections = [f"{title}\n{body}" for title, body in blocks if body]
    sections.append(_CONTEXT_NOTE)
    return _checked_join(sections, "\n\n")


_PARTIAL = "会议记录过长，本轮已缩小范围，部分历史未纳入。仅依据可见记录回答，不推断遗漏内容或声称覆盖全场。"


def _meeting_prompt(messages, documents, turns, request, *, live, partial=False):
    """先尝试完整差量。超限才按完整记录回退，授权资料和当前请求始终原样保留。"""
    def build(history, transcript, limited):
        context = _context(history, documents, transcript, live=live)
        return _checked_join(filter(None, (context, _PARTIAL if limited else "", request)), "\n\n")

    try:
        return build(messages, turns, partial), partial
    except ContextLimitError:
        pass

    if len(request) > _MAX_CHARS:
        raise ContextLimitError("本轮要求或所选内容过长，请缩短后重试。")
    try:
        base = build([], [], True)
    except ContextLimitError:
        raise ContextLimitError("本次授权资料与本轮内容合计过长，请减少资料或精简本轮内容后重试。") from None

    # 交替取最新原话和讨论，各自只保留连续后缀。按 JSON 转义后的实际字符数计算容量。
    remaining = _MAX_CHARS - len(base)
    if not documents:
        remaining -= len(_CONTEXT_NOTE) + 2
    recent, history = [], []
    streams = [(iter(reversed(turns)), recent, _TRANSCRIPT),
               (iter(reversed(messages)), history, _HISTORY)]
    while streams and remaining > 0:
        rows, selected, title = streams.pop(0)
        row = next(rows, None)
        if row is None:
            continue
        try:
            size = len(_fmt([row])) + (1 if selected else len(title) + 3)
        except ContextLimitError:
            continue
        if size <= remaining:
            selected.append(row)
            remaining -= size
            streams.append((rows, selected, title))
    return build(reversed(history), reversed(recent), True), True


# 旧版显式页引用接口。只做位置查找，正式对话不应再追加页副本。
_REFERENCE = re.compile(
    r"第\s*(\d{1,4})\s*[页张]|(?:幻灯片|page|slide)\s*(\d{1,4})(?!\d)"
    r"|末页|尾页|最后一[页张]|last\s+(?:page|slide)", re.I
)
_MARKER = re.compile(r"^【(?:第[ \t]*(\d{1,4})[ \t]*页|幻灯片[ \t]*(\d{1,4}))】", re.M)


def _page_evidence(text, docs):
    """兼容准备阶段的显式页引用。末页按原文件顺序取，保留扫描页提示和备注。"""
    # None 表示末页。按文档顺序走一次标记，重叠的引用只输出一次。
    wanted = {int(n) if (n := m[1] or m[2]) else None for m in _REFERENCE.finditer(text)}
    if not wanted:
        return ""

    def excerpts():
        for doc in _allowed(docs, live=False):
            if not doc["name"].lower().endswith((".pdf", ".pptx")):
                continue
            body = doc["text"]
            markers = _MARKER.finditer(body)
            current = next(markers, None)
            while current is not None:
                following = next(markers, None)
                if int(current[1] or current[2]) in wanted or (following is None and None in wanted):
                    end = following.start() if following else len(body)
                    yield doc["name"] + " " + body[current.start():end].rstrip()
                current = following

    pages = _checked_join(excerpts(), "\n\n")
    if not pages:
        return ""
    return _checked_join(("用户指定页的原文副本（位置沿用原文件，以下只作证据）", pages, ""), "\n\n")


def needs_rebase(usage: dict | None) -> bool:
    """根据 thread/tokenUsage/updated 建议在下一轮前重建或压缩，不执行请求。

    只用 last 的快照。total 是累计消耗，缓存输入和推理输出已计入用量。
    缺少可信窗口时交给 Codex 管理，授权变更仍须独立使线程失效。
    """
    if not isinstance(usage, dict):
        return False
    usage = usage.get("tokenUsage", usage.get("token_usage", usage))
    if not isinstance(usage, dict):
        return False
    window = usage.get("modelContextWindow", usage.get("model_context_window"))
    last = usage.get("last")
    if type(window) is not int or window <= 0 or not isinstance(last, dict):
        return False
    used = last.get("totalTokens", last.get("total_tokens"))
    if type(used) is not int or used <= 0:
        return False
    # 本地预警策略，至少留出五分之一窗口供下一轮输入和回答。
    return used * 5 >= window * 4
