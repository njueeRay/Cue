"""可替换的发言衔接及本轮信号策略，不生成答案。"""
from dataclasses import dataclass
import re
from typing import Callable

from .capture import normalize

QUESTION = re.compile(
    r"[?？]|请(?:问|你|介绍|讲|说|确认|解释|描述|分享|谈|举|给|帮|把|将|再)|能否|能不能|可以吗|行吗|"
    r"什么|为什么|如何|怎么|怎样|几[天周月个点步轮次年号项]|哪[一天位个些种里件块项家次条方面]|谁|多久|多少|是否|对吗|"
    r"[吗呢嘛][。！]?$|(?:能|可以|行|一下|好|有|需要|来|对)么[。！]?$|"
    r"谈谈|讲讲|说说|介绍一下|举个|何时|为啥|有没有|要不要|可不可以|听听你(?:们)?的(?:看法|意见|建议|想法)|"
    r"^(?:那|再|也|你|麻烦|能|可以|请你?)? *(?:说|谈|讲|介绍|复盘|展开|举例|解释|描述|分析|分享|补充)(?:一下|下)|"
    r"\b(?:why|what|how|which|when|who|where|tell me|can you|could you|would you)\b", re.I,
)
INCOMPLETE = re.compile(
    r"[,，、：:…]$|(?:你是怎么|具体是|先谈谈|我想问|能不能|为什么说|是否可以|你刚才说的|能不能讲讲)[。]*$"
    r"|^(?:请问|请你|请介绍|能否|可以说一下|你觉得|如何看待|请问一下|我想知道|我想问一下|"
    r"请问(?:这个|那个)(?:项目|问题|事情|方案|岗位)|how did you|could you)[。…]*$"
    r"|^(?:请问|请你)?(?:你的|你们的|这个|那个|刚才的|我们想知道|能不能说说)[。…]*$", re.I,
)
# Reported questions and explanations can contain all the same words as a request.
REPORTED = re.compile(
    r"^(?:我(?:们)?(?:已经|都|还不|也|还|不)?(?:知道|明白|理解|确定|介绍|来介绍|会|想说|在想|不太清楚)|"
    r"下面我来|接下来我|让我来|(?:客户|对方|老板|主管|同事|他|她|大家|面试官|候选人).{0,8}(?:问|想知道|想了解|关心)|"
    r"(?:这|那|上一个|下一个|我们(?:的)?|第.{1,3}个)问题是|这(?:就)?是为什么|"
    r".{0,16}(?:说|说过)(?:他|她|自己|我们)?(?:知道|理解|不清楚)|"
    r".{1,20}(?:还没|尚未|有待|暂未)(?:确认|确定|决定|搞清|落实)|"
    r"(?:如何|怎么|什么|哪|谁).{0,12}(?:这块|这部分|的问题|的事).{0,6}(?:我|他|她)|"
    r"至于.{1,25}[，,](?:我们?|他|她)|.{0,20}[，,].{0,8}(?:就会|稍后|后续|再来)(?:定|确认|决定|通知|说明)|"
    r"(?:it depends on|(?:i|we|they) (?:discussed|explained|understand|know|will))\b)", re.I,
)
AGENDA = re.compile(
    r"^(?:我们?|大家|咱们|团队|会议|今天|下周|接下来).{0,12}"
    r"(?:讨论|讲讲|介绍|分享|说明|分析|展示|研究|回顾|演示|聊聊|还没想好|没想清楚)"
)
ACK = re.compile(r"^(?:好[的啊]?|对[的啊]?|是的|可以|谢谢|明白[了]?|知道了|收到|没问题|嗯+|哦+|ok(?:ay)?|thanks?|yes|no|right|thankyou)$")

# 仅识别完整过渡句。带有后续问题、条件或具体对象时仍按原话处理。
_TRANSITION = re.compile(
    r"(?:嗯|好[的了啊]?|行|然后|那么?|接下来|下面|现在|我们|咱们|来|开始|去|请)*"
    r"(?:(?:处理|进入|换到?|看|说|讨论|聊|问|讲)?(?:一?下|个|一个)?(?:新|下一个|下一|另一个)(?:的)?|换一?个)(?:问题|话题|题)[吧了]?"
    r"|(?:ok(?:ay)?|so|now|then|lets|well|wewill|canwe)*(?:moveon(?:to)?|goto|start|take)?(?:the|a)?(?:next|new)(?:question|topic)"
)


def is_transition(text):
    return bool(_TRANSITION.fullmatch(normalize(text)))


def should_nudge(text):
    text = text.strip()
    compact = normalize(text)
    if len(compact) < 2 or ACK.fullmatch(compact) or _TRANSITION.fullmatch(compact) or INCOMPLETE.search(text):
        return False
    if not QUESTION.search(text):
        return False
    if re.search(r"[?？]$|[吗嘛呢][。！]?$|请问|请你|你觉得", text):
        return True
    # A quoted “能不能” without a request to the listener is still a report.
    if REPORTED.search(text):
        return bool(re.search(r"[,，。！]\s*(?:那|所以)?(?:你|您|麻烦|请|能否|能不能)", text))
    return not AGENDA.search(text) or bool(re.search(r"能否|能不能", text))


# 只接受整句、明确指向前一条原话的撤回。普通改口仍作为原话保留。
# 是否确为当前回答的直接前驱由 Workspace 按采集顺序与锁题范围判断。
_RETRACTION = re.compile(
    r"(?:(?:我?(?:刚才)?说错了|更正)[，,：:]\s*)?"
    r"(?:我|请)?(?:撤回|收回)(?:上(?:一)?(?:句|条|题|个问题|个回答)|刚才的(?:问题|回答))"
    r"|(?:scratch|disregard) that|i (?:withdraw|retract) that", re.I,
)


def is_correction(text):
    return _RETRACTION.fullmatch(text.strip().rstrip("。！.!")) is not None


# 07 回放覆盖 0.18–3.8 秒停顿。阅读段延续到短停顿的上界，不延迟识别。
# 问题只取同段有界后缀，超长发言仍可手选。以下为可回放的体验策略。
GROUP_GAP_SECONDS = 1.8
GROUP_SPAN_SECONDS = 30.0
FOCUS_FRAGMENTS = 8
_OPEN_END = re.compile(r"[,，、：:…]$|[的与和或在把对将][。.]?$|\b(?:of|and|or|the|to|a)[.]?$", re.I)
_CLOSED_END = re.compile(r"[。！？!?；;.]$")
_RESTART = re.compile(r"^[^\s，,。][，,]\s*\S")
_BACK_REFERENCE = re.compile(r"^[他她它]们?的|\b(?:its|their|his|her)\b", re.I)


def continues_question(before, after):
    """读在同一段不代表同题。明显未完的短语优先于识别器自动补的句点。"""
    if is_transition(before) or is_transition(after) or is_correction(after):
        return False
    if INCOMPLETE.search(before) or _OPEN_END.search(before):
        return True
    # 自动标点可能把同一请求的对象与追问断开。指代仅作衔接信号，
    # 不改写同音字、不推断身份，且前句必须是尚未作答的请求。
    if _BACK_REFERENCE.search(after) and should_nudge(before) and should_nudge(after):
        return True
    if _CLOSED_END.search(before) or _RESTART.match(after):
        return False
    # 两个独立请求不能因为同人、同通道而拼接。沿用已有的完整请求信号。
    return not (should_nudge(before) and should_nudge(after))


@dataclass(frozen=True)
class TurnPolicy:
    should_nudge: Callable[[str], bool] = should_nudge
    is_correction: Callable[[str], bool] = is_correction
    is_transition: Callable[[str], bool] = is_transition
    continues_question: Callable[[str, str], bool] = continues_question
