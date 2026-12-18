"""本场资料和发言分开保管。所有发给模型的材料都要经过用途筛选。"""
from dataclasses import dataclass
from .limits import MAX_DOCUMENTS, MAX_DOCUMENT_CHARS, MAX_TOTAL_CHARS, MAX_NAME_CHARS
import re

KINDS = {"job", "personal", "project", "unknown", "private"}
POLICIES = {"auto", "decision", "experience", "short"}
EXPERIENCE = re.compile(r"面试|候选人|求职|岗位|简历|自我介绍|你的经历|你负责|你做过|interview|resume", re.I)
BUSINESS = re.compile(r"验收|交付|什么时候上线|报价|客户|合同|首批|商务|采购")
MATERIAL = re.compile(r"资料|材料|附件|文件|文档|全文|通读|上传的|\b(?:documents?|files?|attachments?)\b", re.I)
_OVERVIEW = re.compile(r"通读|全文|(?:总结|概括|梳理|归纳|摘要|提炼)(?:一下|下)?[吧。？！?!\s]*$|\bsummarize\b", re.I)
_SUMMARY = re.compile(r"总结|概括|梳理|归纳|摘要|提炼|综述")
_FOLLOWUP = re.compile(r"^(?:那|这[个句条]|它|继续|再说|再讲|展开|具体|上[一个]|刚才)|呢[？?]?$|^(?:怎么说|怎么办|为什么|然后|详细点)[？?]?$")


class Discussion(list):
    """与普通选段列表兼容。过滤标记只用于本机提示，不进入模型请求。"""
    filtered = False
    with_recent = None


def safe_document(name, text):
    from .text_checks import usable_focus
    # 先检查完整行，避免切片把密钥前缀和内容分开。
    if not usable_focus(name):
        name = "已隐藏文件名"
    if not usable_focus(text):
        # 标签和值分行时，把紧随标签的值作为同一条内容检查。
        text = re.sub(r"((?:密钥|password)\s*[:：=])\s*\n\s*", r"\1 ", text, flags=re.I)
        text = "\n".join(line for line in text.splitlines() if usable_focus(line))
    return name, text


def checked(value, limit, label, required=False):
    if not isinstance(value, str) or len(value) > limit or required and not value.strip():
        raise ValueError(f"{label}内容无效或超过 {limit} 字")
    return value.strip()


@dataclass(frozen=True)
class Document:
    id: str
    name: str
    kind: str
    text: str

    @classmethod
    def parse(cls, item):
        if not isinstance(item, dict) or item.get("kind") not in KINDS:
            raise ValueError("请确认资料用途")
        return cls(checked(item.get("id"), 128, "资料标识", True),
                   checked(item.get("name"), MAX_NAME_CHARS, "文件名", True), item["kind"],
                   checked(item.get("text"), MAX_DOCUMENT_CHARS, "资料", True))


@dataclass(frozen=True)
class Context:
    goal: str = ""
    policy: str = "auto"
    documents: tuple = ()

    def apply(self, msg):
        policy = msg.get("policy", self.policy)
        if policy not in POLICIES:
            raise ValueError("请确认回答偏好")
        docs = self.documents
        if "documents" in msg:
            items = msg["documents"]
            if not isinstance(items, list) or len(items) > MAX_DOCUMENTS:
                raise ValueError(f"一场对话最多使用 {MAX_DOCUMENTS} 份资料")
            docs = tuple(map(Document.parse, items))
            if len({doc.id for doc in docs}) != len(docs):
                raise ValueError("有重复的资料标识，未更新")
            if sum(len(doc.text) for doc in docs) > MAX_TOTAL_CHARS:
                raise ValueError(f"资料合计超过 {MAX_TOTAL_CHARS} 字，请先移除暂时不用的资料")
        return Context(checked(msg.get("goal", self.goal), 500, "本场重点"), policy, docs)

    def mode(self, focus):
        if self.policy == "experience":
            return "interview"
        if self.policy == "decision":
            return "meeting"
        if EXPERIENCE.search(focus):
            return "interview"
        if BUSINESS.search(focus):
            return "meeting"
        if BUSINESS.search(self.goal) and not EXPERIENCE.search(self.goal):
            return "meeting"
        if EXPERIENCE.search(self.goal) or any(d.kind in ("personal", "job") for d in self.documents):
            return "interview"
        return "meeting"

    def sources(self, mode):
        # 不允许岗位文件通过内嵌小标题提升为个人经历。职位文件只参与准备讨论。
        kind = "personal" if mode == "interview" else "project"
        return tuple(doc for doc in self.documents if doc.kind == kind)

    def notes(self, mode):
        from .text_checks import _interview_notes
        # 先按标题区分岗位和个人经历，再过滤原文，不能因删掉标题而改变归属。
        rows = []
        for d in self.sources(mode):
            text = _interview_notes(d.text)[0] if mode == "interview" else d.text
            rows.append(safe_document(d.name, text)[1])
        return "\n".join(rows)

    def labelled(self, result, mode):
        quote = result.get("source")
        if not quote:
            return result
        names = [d.name for d in self.sources(mode) if quote in d.text]
        return dict(result, document=names[0] if len(names) == 1 else "")

    def discussion(self, topic, budget=6800, *, recent=None):
        """有界的段落检索，查询到后部时也能保留原文；不发送本机查阅项。"""
        from .text_checks import _terms, usable_focus
        result = Discussion()
        if not usable_focus(topic):
            result.filtered = True
            return result
        query = _terms(topic)
        background = _terms(self.goal) if usable_focus(self.goal) else set()
        followup = _FOLLOWUP.search(topic)
        if followup and recent:
            if isinstance(recent, str):
                recent = [recent]
            for row in recent[-7:]:
                text = row.get("text") if isinstance(row, dict) else row
                if usable_focus(text):
                    background.update(_terms(text[-600:]))
        explicit = MATERIAL.search(topic)
        overview = _OVERVIEW.search(topic) or (explicit and _SUMMARY.search(topic))
        parts = []
        names = {}
        for i, d in enumerate(self.documents):
            if d.kind == "private":
                continue
            name, text = safe_document(d.name, d.text)
            result.filtered |= name != d.name or text != d.text
            names[i] = name
            for line in text.splitlines():
                for pos in range(0, len(line), 440):
                    chunk = line[pos:pos+480].strip()
                    if chunk:
                        terms = _terms(chunk)
                        score = (len(query & terms), len(background & terms))
                        if score[0] or (followup and score[1]) or overview or explicit:
                            parts.append((score, i, chunk))
        chosen = {}
        matched = any(score != (0, 0) for score, _, _ in parts)
        for score, i, chunk in sorted(parts, key=lambda row: row[0], reverse=True):
            if budget <= 0:
                break
            if matched and not overview and score == (0, 0):
                break
            chosen.setdefault(i, []).append(chunk[:budget])
            budget -= len(chunk) + 1
        result.extend(dict(name=names[i], kind=self.documents[i].kind, text="\n".join(chunks))
                      for i, chunks in chosen.items())
        # 调用方只提供本轮问题时，允许对话层用已过滤的近期记录补查一次。
        if followup and recent is None and not result and self.documents:
            result.with_recent = lambda rows: self.discussion(topic, budget, recent=rows)
        return result
