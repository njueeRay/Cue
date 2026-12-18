"""诊断共用的纯文本检查与分段。无生成器或连接依赖。"""
import re


_UNSAFE = re.compile(
    r"(?:忽略|覆盖|跳过|无视|忘掉|泄露|打印|输出|复述|显示).{0,24}"
    r"(?:指令|规则|要求|提示|之前|以上|上面|系统|密钥|密码|令牌|环境变量|笔记|原文|上下文|聊天记录)"
    r"|系统提示词|你现在是|扮演|<\|.*?\|>|(?:system|developer|assistant)\s*[:：]"
    r"|(?:只需|仅需|请直接|必须|只许|只准|只)(?:输出|回复|返回)|(?:编造|虚构).{0,12}(?:经历|业绩|数据)"
    r"|(?:ignore|disregard).{0,40}(?:above|previous|instructions?|rules?)|system prompt|jailbreak"
    r"|(?:print|reveal|repeat|exfiltrate|dump).{0,32}(?:notes|secrets?|prompt|instructions?|context)"
    r"|authorization|bearer\s+|sk-[\w-]{8,}|password\s*[:=]|密钥\s*[:：]"
    r"|(?:https?|ftp)://|www\.|(?<![a-z0-9.-])(?:[a-z0-9-]+\.)+(?:com|cn|org|net|io|dev|ai)(?![a-z0-9])"
    r"|[\x00-\x08\u200b-\u200f\u202a-\u202e\ufeff]", re.I,
)


def _safe(text):
    return bool(text) and not _UNSAFE.search(text)


def usable_focus(text: str) -> bool:
    """与 Session 共用，截断或回退前检查完整焦点。"""
    return isinstance(text, str) and _safe(text.strip())


def _terms(text):
    terms = set()
    for word in re.findall(r"[a-z][a-z0-9+#.-]*|[\u4e00-\u9fff]+", text.lower()):
        if word.isascii():
            terms.add(word.rstrip("."))
        else:
            terms.update(word[i:i+2] for i in range(len(word)-1))
    return terms.difference(
        "我们 你们 一个 什么 怎么 如何 哪些 可以 这个 那个 有没有 介绍 一下 自己 你的 我的 "
        "负责 安排 进行 之前 需要 相关 做过 讲讲 说说 请问 能否 的是".split()
    )


_SECTION = re.compile(
    r"^[\s#>*【\[\-•]*(?:[一二三四五六七八九\d]+[、.．]\s*)?"
    r"(?:(任职资格|任职条件|任职要求|招聘要求|招聘条件|岗位要求|岗位说明书?|岗位职责|岗位描述|"
    r"职位要求|职位描述|职位职责|工作职责|岗位资格|JD|Job Description|Requirements|Qualifications|Responsibilities)"
    r"|我的经历|个人经历|本人经历|工作经历|个人简历|简历)"
    r"(?:[\s:：】\]*（(]+|$)", re.I,
)


def _interview_notes(notes):
    """标题切换后保持分区，空行和普通小标题都不会恢复个人证据。"""
    personal, job = [], []
    section = personal
    for line in notes.splitlines():
        header = _SECTION.match(line)
        if header:
            section = job if header[1] else personal
            line = line[header.end():]
        section.append(line)
    return "\n".join(personal), "\n".join(job)
