"""Cue 0.5 现场编排验收。运行 .venv/bin/python -B -m scripts.scenarios05。

只走 Workspace 消息入口与合成识别回调。模拟参与者不知道题库和标签。
手动或协议断言失败返回 1。自动仅作独立实验，误触和漏触单列。
"""
import base64
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(ROOT))

from engine.asr import _Channel
from engine.workspace import Workspace

OUTPUT = ROOT / "output/v052/scenarios.json"

# 话题、铺垫、第一问、追问、现场更正。保留口语、省略和中英混说。
MEETING = [
    ("交付", "客户希望周五交付。", "周五可以上线吗？", "能写进合同吗", "Friday is a target, not a commitment."),
    ("折扣", "首期采购三十套。", "能不能再便宜一点？", "如果只买十套呢", "更正，三十套只是询价。"),
    ("验收", "试点分三个地区。", "谁来验收？", "具体讲讲西区流程", "不是西区，是北区。"),
    ("排班", "假日有人值守。", "夜班怎么排？", "凌晨两点也有人吗", "改为电话值班，不驻场。"),
    ("运费", "这批货要走空运。", "谁承担运费？", "加急费也算在内吗", "刚才说错了，走铁路。"),
    ("续费", "订阅按年付费。", "什么时候续期？", "Can we opt out?", "Actually, renewal is monthly."),
    ("扩容", "节庆流量会翻倍。", "需要多少机器？", "为什么不先限流", "更正，峰值是平时的三倍。"),
    ("培训", "新人要学报表。", "可以远程授课吗？", "录屏谁来做", "取消了录屏安排。"),
    ("翻译", "发布会有两种语言。", "现场用同传吗？", "那字幕呢", "改成会后发双语稿。"),
    ("展位", "展厅只剩东侧。", "能放两张桌子吗？", "留多少过道", "不对，空位在南侧。"),
    ("抽检", "每箱装一百件。", "抽样比例是多少？", "不合格怎么退", "改为每批抽五件。"),
    ("账期", "财务需要预付款。", "首笔付多少？", "尾款最晚哪天", "撤回刚才的付款安排。"),
    ("客服", "周末咨询量增加。", "多久能回复？", "电话和邮件分开说", "一小时只是目标，不保证。"),
    ("试用", "新客户希望先试。", "能开通多久？", "到期能导出吗", "试用改到下月开始。"),
    ("上线范围", "先开放移动端。", "桌面端要等多久？", "给一个最晚日期", "移动端也不再首发。"),
    ("无障碍", "读屏还没验收。", "谁能参加测试？", "是否包括大字号", "更正，大字号另排。"),
    ("库存", "门店有十件现货。", "能调拨几件？", "只说今天的量", "我说错了，只有七件。"),
    ("备份", "原计划每周归档。", "恢复需要多久？", "What about weekends?", "Correction: daily snapshots only."),
    ("招聘", "下季预计增加人手。", "设计岗位招几人？", "先说预算上限", "不是增员，是内部轮岗。"),
    ("选址", "新办公室要靠近地铁。", "哪处更适合？", "Why that trade-off?", "预算改为每月两万。"),
]
INTERVIEW = [
    ("模型量化", "部署和量化分开做。", "你负责了哪一部分？", "那模型量化也是你做的吗？", "我只做部署，量化是同事做的。"),
    ("性能指标", "岗位要求提速百分之五十。", "你本人完成了多少？", "基线怎么测的", "更正，实测只有百分之十二。"),
    ("缓存", "缓存空间很小。", "你为什么选 LRU？", "Why that trade-off?", "Actually, we chose LFU."),
    ("编译", "编译过程很慢。", "瓶颈怎么定位？", "请说具体工具", "不是链接，是预处理。"),
    ("数据标注", "样本来自不同渠道。", "如何避免重复？", "那分歧呢", "我只负责抽样复核。"),
    ("可观测性", "日志增长很快。", "如何决定采样率？", "出错时也采样吗", "改为错误全量保留。"),
    ("离线同步", "用户有时断网。", "重连怎么合并？", "两边都改了呢", "说反了，客户端优先。"),
    ("带教", "新人第一次做评审。", "你怎么给反馈？", "举个意见没被采纳的例子", "更正，我当时是观察员。"),
    ("实验设计", "两个版本同时试用。", "如何分组？", "样本够不够", "不是按天，是按用户。"),
    ("无效需求", "客户临时增加范围。", "你如何拒绝？", "具体说一句当时的原话", "不对，最后只延期了一周。"),
    ("异常恢复", "有个任务中途失败。", "能从断点恢复吗？", "如果重复执行呢", "撤回之前的重试方案。"),
    ("排版", "英文标题经常太长。", "小屏如何显示？", "没有空格怎么办", "改为允许换行。"),
    ("能耗", "手表的续航不够。", "怎么找耗电大户？", "How did you measure it?", "I meant the idle case."),
    ("数据库", "查询要跨两张表。", "为什么不用索引？", "写入代价呢", "更正，已经有联合索引。"),
    ("无障碍测试", "表单需支持读屏。", "你怎样验收？", "只用键盘也能操作吗", "我只做键盘测试。"),
    ("进度冲突", "两个版本要同时发布。", "你如何排优先级？", "谁拍板", "不是我拍板，是业务负责人。"),
    ("国际化", "日期要跨时区展示。", "怎么处理夏令时？", "重复的小时呢", "说错了，存储统一用 UTC。"),
    ("推荐冷启动", "新用户没有历史。", "首屏展示什么？", "没有热榜时呢", "更正，首屏不做个性化。"),
    ("内存", "图像处理偶尔溢出。", "怎么查峰值？", "讲讲分块的代价", "改成逐行处理了。"),
    ("复盘", "需求反复变更。", "最大的教训是什么？", "重做会怎样", "我只负责记录，没有主导。"),
]

# 独立于手动题库的预标注单轮盲样。正例为向本人提问、要求回应或补充，
# 负例含自问自答、引述、明确不用答，以及无授权、声源不合格的发言。
BLIND = [
    ("other", True, "请问你准备如何分配这笔经费？"),
    ("other", True, "谁来牵头对账"),
    ("other", True, "麻烦把风险按轻重讲一遍"),
    ("other", True, "请给我一个替代方案。"),
    ("other", True, "你们能把发票拆开吗？"),
    ("other", True, "然后呢？"),
    ("other", True, "我想听听你的反对理由。"),
    ("other", True, "你具体修过哪些问题？"),
    ("other", True, "能否举一个你失败的例子"),
    ("other", True, "为什么选这种编码格式？"),
    ("other", True, "Would you walk me through the design?"),
    ("other", True, "Tell me about your first release."),
    ("other", True, "What did you change personally"),
    ("other", True, "Explain the second assumption."),
    ("other", True, "这个 SLA 你们接得住吗"),
    ("other", True, "如果设备离线，下一步怎么办？"),
    ("other", False, "收到，辛苦了。"),
    ("other", False, "现在换我给大家做个演示。"),
    ("other", False, "我把问题记下来了，等会一起讨论。"),
    ("other", False, "为什么选蓝色？我自己来解释。"),
    ("other", False, "他昨天问我能不能赶上，我回了邮件。"),
    ("other", False, "请先别回答，我还没说完。"),
    ("other", False, "演示标题是《如何做好产品设计》。"),
    ("other", False, "能不能退票这个问题不用你答。"),
    ("other", False, "No need to respond, this is just a reminder."),
    ("other", False, "The slide is titled “Why now?”"),
    ("me", False, "我能先确认一下合同编号吗？"),
    ("me", False, "How do you define success?"),
    ("room", False, "你们的交付风险怎么处理？"),
    ("room", False, "你可以展开讲讲吗？"),
    ("echo", False, "能具体解释一下这个计划吗？"),
    ("before", False, "为什么安排两轮评审？"),
]


VOICE = base64.b64encode(b"\x00\x10\x00\xf0" * 1600).decode()
SILENCE = base64.b64encode(bytes(6400)).decode()


class SyntheticASR:
    """仅用本地分帧与端点时钟。定稿由脚本交给注册的回调。"""

    def __init__(self, heard, status, language):
        self.heard, self.status = heard, status
        self._channels = {"mic": _Channel(), "system": _Channel()}
        self.flushes = 0

    def feed(self, channel, pcm):
        list(self._channels[channel].feed(pcm))

    def flush(self):
        self.flushes += 1
        for stream in self._channels.values():
            stream.flush()

    def discontinuity(self, channel):
        self._channels[channel].flush()

    def finish(self):
        self.status("finished", "")

    def close(self):
        pass


class ParticipantProbe:
    """只记录交给参与者的参数，生成与题目、标签、上下文无关的流水号。"""

    def __init__(self, record):
        self.record = record
        self.gate = None
        self.fail_next = False

    def hold(self):
        self.gate = threading.Event(), threading.Event()
        return self.gate

    def chat(self, *, cancel, on_text, on_progress, **payload):
        state = payload.pop("research", None)
        if state is not None:
            payload["research"] = dict(request=state.request, live=state.live,
                                       protected_count=len(state.protected or ()))
        row = self.record("chat_request", **payload)
        return f"chat-{row['seq']}"

    def cue(self, *, cancel, on_text, on_progress, **payload):
        row = self.record("cue_request", **payload)
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("模拟请求中断")
        if self.gate:
            entered, release = self.gate
            self.gate = None
            entered.set()
            # 故意不响应取消，模拟已经在路上的旧回调。
            if not release.wait(4):
                raise TimeoutError("模拟参与者未释放")
            self.record("late_callback", cancelled=cancel.is_set(), request=row["seq"])
        on_text(f"partial-{row['seq']}")
        return f"final-{row['seq']}"

    def invalidate(self):
        self.record("invalidate")

    def close(self):
        pass


class Scene:
    def __init__(self, name, auto=False):
        self.zero = time.monotonic()
        self.lock = threading.Condition()
        self.events = []
        self.errors = []
        self.data = dict(id=name, errors=self.errors, events=self.events)
        self.agent = ParticipantProbe(self.record)
        self.w = Workspace(self.emit, agent=self.agent, history=object(),
                           recognizer=SyntheticASR, allow_auto=auto)

    def ms(self, t):
        return round((t - self.zero) * 1000, 4)

    def record(self, kind, **kw):
        with self.lock:
            row = dict(seq=len(self.events), ms_at=self.ms(time.monotonic()), event=kind, **kw)
            self.events.append(row)
            self.lock.notify_all()
            return row

    def emit(self, msg):
        fields = dict(msg)
        fields.pop("conversation_id", None)
        for k in ("pressed", "end"):
            if k in fields:
                fields[k + "_ms"] = self.ms(fields.pop(k))
        self.record(fields.pop("event"), **fields)

    def rows(self, kind, start=0):
        with self.lock:
            return [r for r in self.events[start:] if r["event"] == kind]

    def check(self, ok, reason):
        if not ok:
            self.errors.append(reason)

    def send(self, cmd, **params):
        msg = dict(cmd=cmd, sid=self.w.sid, **params)
        row = self.record("input", **msg)
        if cmd == "pcm":
            msg["data"] = VOICE if msg["data"] == "voice" else SILENCE
        self.w.handle(msg)
        return row

    def say(self, text, channel="system", span=None):
        self.record("asr_final", channel=channel, text=text,
                    span_ms=[self.ms(t) for t in span] if span else None)
        self.w.asr.heard(channel, text, span)

    def press(self):
        return self.send("ask", action="latest")

    def wait(self, kind, start, timeout=2):
        with self.lock:
            if not self.lock.wait_for(lambda: self.rows(kind, start), timeout):
                raise TimeoutError(f"未收到 {kind}")
            return self.rows(kind, start)[0]

    def stop(self, pause=False):
        row = self.send("pause" if pause else "stop")
        event = self.wait("stopped", row["seq"])
        self.check(event["paused"] == pause and not event["timeout"] and not event["asr_issues"],
                   "停听或暂停异常")
        return event

    def join(self, worker=None):
        worker = worker or self.w.timer
        if worker:
            worker.join(2)
            if worker.is_alive():
                raise TimeoutError("等待请求结束超时")

    def chat(self, text):
        row = self.send("chat", text=text)
        self.wait("chatResult", row["seq"])
        return self.rows("chat_request", row["seq"])[0]

    def finish(self, start, expected, action="cue"):
        self.join()
        calls = self.rows("cue_request", start)
        self.check(len(calls) == 1, f"{action} 请求数 {len(calls)}，应为 1")
        if not calls:
            raise AssertionError("缺少现场请求")
        call = calls[0]
        locked = [r for r in self.rows("pending", start) if not r.get("waiting")]
        previews, results = self.rows("preview", start), self.rows("result", start)
        self.check(len(locked) == len(previews) == len(results) == 1, "锁题、预览、终稿数量错误")
        if not locked or not previews or not results:
            raise AssertionError("现场事件不完整")
        lock, preview, result = locked[0], previews[0], results[0]
        focus = call["focus"]
        self.check(focus["text"] == expected and focus["speaker"] == "other" and
                   call["action"] == action and lock["action"] == action and not lock["automatic"],
                   f"错题或动作错误，目标 {expected}，实收 {focus['text']}")
        self.check(lock["seq"] < call["seq"] < preview["seq"] < result["seq"] and
                   lock["serial"] == preview["serial"] == result["serial"] and
                   lock["focus"] == preview["focus"] == result["focus"] == focus["id"],
                   "焦点、序号或流式顺序不一致")
        self.check(result["result"]["headline"] == f"final-{call['seq']}" and
                   preview["result"]["headline"] == f"partial-{call['seq']}", "响应串线")
        return call


def timed_press(s, text, phase, early, hint=False):
    begin = len(s.events)
    asr = s.w.asr
    flushes = asr.flushes
    s.send("pcm", channel="system", data="voice")
    if not early:
        asr.flush()
    stream = asr._channels["system"]
    span = (stream.onset, stream.offset) if early else stream.interval
    if not early:
        s.say(text, span=span)
        s.say("我想想", "mic")
    s.check(not s.rows("cue_request", begin) and not s.rows("pending", begin), "按键前自行请求")
    key = s.press()
    if early:
        s.press()
        s.check(asr.flushes == flushes + 1, "早按连按没有合并收尾")
        s.check(not s.rows("cue_request", begin), "等待尾音时错误回退旧题")
        if hint:
            notice = s.wait("notice", key["seq"])
            s.check("还在听清" in notice["message"], "尾音未定稿时没有正确提示")
        s.say("等一下", "mic")
        s.say(text, span=span)
    call = s.finish(begin, text)
    feedback = s.rows("pending", begin)[0]
    final = next(r for r in s.rows("turn", begin) if r["turn"]["text"] == text)
    preview = s.rows("preview", begin)[0]
    result = s.rows("result", begin)[0]
    s.check(bool(feedback.get("waiting")) == early and "position" in feedback and
            key["ms_at"] <= feedback["pressed_ms"] <= feedback["ms_at"] and
            final["seq"] < call["seq"], "按键时刻、音频位置或锁题顺序异常")
    s.check(("等一下" not in str(call["turns"])) if early else
            call["turns"][-1]["speaker"] == "me", "按键时插话快照错误")
    if phase == "warm" and not early:
        queue = [r for r in s.rows("focus", begin) if r["seq"] < key["seq"]]
        s.check(queue and queue[-1]["queued"] == final["turn"]["id"] and
                queue[-1]["focus"] == s.rows("result")[0]["focus"], "新题抢占旧答或未排队")
    s.data.setdefault("timing", []).append(dict(
        phase=phase, early=early, hint=hint, expected=text, actual=call["focus"]["text"],
        tail_ms=s.ms(span[1]), key_ms=key["ms_at"], feedback_ms=feedback["ms_at"],
        turn_ms=final["ms_at"], request_ms=call["ms_at"],
        mock_preview_ms=preview["ms_at"], mock_final_ms=result["ms_at"]))
    again = s.press()
    s.join()
    s.check(not s.rows("pending", again["seq"]) and not s.rows("cue_request", again["seq"]),
            "同题终稿后连按重复请求")
    return call


def manual(s, domain, i, case):
    topic, lead, first, follow, correction = case
    s.data.update(domain=domain, topic=topic, expected=[first, follow, correction])
    instruction = f"讨论{topic}，之后都用英文短答。"
    s.chat(instruction)
    evidence = dict(id="v1", name="材料.md", kind="project" if domain == "meeting" else "personal",
                    text=f"{topic}的公开备注，记录号 {i}。")
    private = dict(id="desk", name="本地.md", kind="private", text="本地标记-松鼠")
    restricted = dict(id="prep", name="内参.md", kind="prep", text="准备标记-云杉")
    s.send("context", documents=[evidence, private, restricted])
    prep = s.chat("排练备注-水杉")
    s.check(prep["documents"] == [evidence, restricted] and "松鼠" not in str(prep),
            "准备资料授权错误")
    s.send("start", source="both", keep=False)
    s.check(not s.rows("started")[-1]["auto"], "默认开启了自动")
    s.say(lead)
    cold = timed_press(s, first, "cold", early=i % 2 == 0)
    s.check([t["text"] for t in cold["turns"] if t["speaker"] == "other"] == [lead, first],
            "首题缺铺垫或顺序错误")
    s.check(len(s.rows("chat_request")) == 2 and len(s.rows("cue_request")) == 1,
            "手动模式有额外发送")
    note = f"私聊备注-{topic}，保留限定词。"
    live = s.chat(note)
    warm = timed_press(s, follow, "warm", early=i % 2 != 0, hint=i == 1)
    s.check([t["text"] for t in warm["turns"] if t["speaker"] == "other"] == [lead, first, follow],
            "追问没有按顺序保留铺垫与前题")
    s.check(note in [m["text"] for m in warm["messages"]], "未带入已完成的现场备注")
    s.check(any(t["speaker"] == "me" for t in warm["turns"]), "本人插话未传递")
    if i % 4 == 0:
        for action in ("shorten", "translate"):
            previous = s.rows("result")[-1]["result"]["headline"]
            row = s.send("ask", action=action, id=warm["focus"]["id"])
            edit = s.finish(row["seq"], follow, action)
            s.check(edit["previous"] == previous, "改写未指向指定答案")
        row = s.send("ask", action="cue", id=cold["focus"]["id"])
        s.finish(row["seq"], first)
        s.finish(s.press()["seq"], follow)
    if i % 4 == 1:
        entered, release = s.agent.hold()
        s.send("ask", action="followup", id=warm["focus"]["id"])
        if not entered.wait(2):
            raise TimeoutError("未进入待取消请求")
        worker = s.w.timer
    before = len(s.events)
    s.say(correction)
    if i % 4 == 1:
        release.set()
        s.join(worker)
        s.check(s.rows("cancelled", before) and
                any(e["cancelled"] for e in s.rows("late_callback", before)),
                "更正未取消在途请求")
        s.check(not s.rows("result", before) and not s.rows("preview", before), "迟到旧答重现")
    s.check(bool(s.rows("cleared", before)), "明确更正未撤下旧答")
    fixed = s.finish(s.press()["seq"], correction)
    s.check(not any("final-" in m["text"] for m in fixed["messages"]), "更正后仍带旧建议")
    s.check(fixed["turns"][-1]["text"] == correction, "丢失更正")
    for req in [live, *s.rows("cue_request")]:
        s.check(req["documents"] == [evidence] and instruction in [m["text"] for m in req["messages"]]
                and not any(x in str(req) for x in ("松鼠", "云杉", "水杉", f"chat-{prep['seq']}")),
                f"请求 #{req['seq']} 上下文或授权隔离错误")
        s.check(note not in str(req["turns"]), "私聊混入发言")
    s.check(not any(note in e["turn"]["text"] for e in s.rows("turn")), "私聊变成原话")
    s.stop()


def preempt(s):
    """旧题已进入模拟参与者。新话轮仅排队，第二次主动请求才允许抢占。"""
    s.send("start", source="both")
    s.say("讲讲你个人承担的工作。")
    entered, release = s.agent.hold()
    start = s.press()["seq"]
    if not entered.wait(2):
        raise TimeoutError("旧题未发出")
    old = s.w.timer
    try:
        s.press()
        s.check(len(s.rows("pending", start)) == len(s.rows("cue_request", start)) == 1,
                "在途同题连按重复调用")
        s.say("我先说", "mic")
        s.say("先讲交接，不要展开原理")
        queued = s.rows("focus")[-1]
        s.check(queued["focus"] == 1 and queued["queued"] == 3 and
                not s.rows("cancelled", start), "在途旧题提前被抢占")
        s.finish(s.press()["seq"], "先讲交接，不要展开原理")
    finally:
        release.set()
        s.join(old)
    s.check(s.rows("late_callback")[-1]["cancelled"] and
            len(s.rows("preview")) == len(s.rows("result")) == 1 and
            s.rows("result")[0]["focus"] == 3, "已取消的首题仍然送达")
    s.stop()


def spoken_change(s, previous, change):
    """不按键也应立即撤回已显示的过时结论。"""
    s.data.update(expected="更正发生时清除旧卡，下一次请求不继承旧建议", correction=change)
    s.send("start", source="both")
    s.say(previous)
    s.finish(s.press()["seq"], previous)
    old = s.rows("result")[-1]
    before = len(s.events)
    s.say(change)
    s.check(any(r["focus"] == old["focus"] for r in s.rows("cleared", before)),
            "口语更正后没有立即撤下旧卡")
    s.check(not s.rows("pending", before), "尚未按键就发起请求")
    request = s.finish(s.press()["seq"], change)
    s.check(old["result"]["headline"] not in str(request["messages"]),
            "下一次请求仍含被更正的旧建议")
    s.stop()


def segments(s):
    s.send("start", source="both")
    conversation = s.w.conversation_id
    s.send("pcm", channel="system", data="silence")
    start = s.press()["seq"]
    s.check(s.rows("notice", start) and not s.rows("pending", start), "静音时请求了答案")
    s.say("第一批货到了吗？")
    s.say("到了", "mic")
    s.stop(pause=True)
    s.send("resume")
    s.check(s.rows("started")[-1]["segment"] == 1, "恢复后段号变化")
    s.agent.fail_next = True
    start = s.press()["seq"]
    s.join()
    s.check(s.rows("failed", start) and not s.rows("result", start), "失败未显式返回")
    call = s.finish(s.press()["seq"], "第一批货到了吗？")
    answer = s.rows("result")[-1]["result"]["headline"]
    s.check(s.stop()["count"] == 2, "首段原话数量不符")
    s.send("start", source="both")
    start = s.press()["seq"]
    s.check(s.rows("notice", start) and not s.rows("pending", start), "空白第二段串题")
    s.send("ask", action="cue", id=call["focus"]["id"])
    s.check(not s.rows("cue_request", start) and not s.rows("pending", start), "跨段选中旧题")
    end = s.stop()
    s.check(end["count"] == 0 and end["segment"] == 2 and s.w.conversation_id == conversation,
            "空段边界或会话标识错误")
    history = s.chat("这段和上一段我说了什么？你的建议呢？")
    s.check([(t["segment"], t["speaker"], t["text"]) for t in history["turns"]] ==
            [(1, "other", "第一批货到了吗？"), (1, "me", "到了")], "会后原话或归属错误")
    s.check(any(answer in m["text"] and m["role"] == "assistant" for m in history["messages"])
            and "第 2 段" in str(history["messages"]), "会后缺少建议或空段标记")


def ownership(s, claim):
    s.chat("回答用英文。")
    doc = dict(id="one", name="履历.md", kind="personal", text="项目代号白桦。")
    s.send("context", documents=[doc])
    s.chat(claim)
    s.send("start", source="both")
    question = "那模型量化也是你做的吗？"
    s.say(question)
    before = s.finish(s.press()["seq"], question)
    s.check([m["text"] for m in before["messages"] if m["role"] == "user"] ==
            ["回答用英文。", claim], "责任归属对照输入丢失")
    new = dict(doc, id="two", text="项目代号青松。")
    s.send("context", documents=[new])
    after = s.finish(s.press()["seq"], question)
    s.check(after["documents"] == [new] and "白桦" not in str(after)
            and claim not in str(after) and "回答用英文。" in str(after), "同名替换或关联历史失效")
    s.send("context", documents=[])
    clean = s.finish(s.press()["seq"], question)
    s.check(not clean["documents"] and "青松" not in str(clean) and claim not in str(clean)
            and "final-" not in str(clean) and "回答用英文。" in str(clean),
            "撤回后仍有旧证据或丢失无关偏好")
    s.stop()


def late_tail(s):
    s.send("start", source="both")
    s.say("旧题要不要继续？")
    s.send("pcm", channel="system", data="voice")
    key = s.press()
    span = s.w.asr._channels["system"].interval
    later = time.monotonic()
    s.say("后到的新题", span=(later-.001, later))
    s.check(not s.rows("cue_request"), "迟到的下一题替换了按键时的尾音")
    s.say("先说不能承诺的部分", span=span)
    call = s.finish(key["seq"], "先说不能承诺的部分")
    s.check("后到的新题" not in str(call["turns"]), "按键后才说的内容进入快照")
    s.finish(s.press()["seq"], "后到的新题")
    s.stop()


def tail_timeout(s):
    s.send("start", source="both")
    s.say("上个月的数是多少？")
    s.send("pcm", channel="system", data="voice")
    key = s.press()
    s.wait("failed", key["seq"], s.w.TAIL_TIMEOUT + 1)
    s.check(s.rows("notice", key["seq"]) and not s.rows("cue_request"), "尾音超时回退旧题或缺提示")
    s.send("turn", speaker="other", text="只说本月的数")
    s.finish(s.press()["seq"], "只说本月的数")
    s.stop()


def blind(s, source, speech):
    s.send("start", source="both")
    s.check(not s.rows("started")[-1]["auto"], "未授权即开启自动")
    end = time.monotonic()
    if source == "echo":
        s.say(speech, span=(end-.8, end))
    s.send("options", auto=True)
    s.check(s.rows("options")[-1]["auto"], "实验开关未生效")
    if source == "echo":
        s.say(speech, "mic", (end-.8, end))
        s.check(s.rows("echo") and len(s.rows("turn")) == 1, "回声未被识别")
    elif source == "before":
        s.say(speech, span=(end-.8, end))
    elif source == "room":
        s.send("gap", channel="system")
        s.say(speech, "mic")
    else:
        s.say(speech, "mic" if source == "me" else "system")
    s.join()
    s.stop()
    turns = s.rows("turn")
    role = source if source in ("room", "me") else "other"
    s.check(len(turns) == 1 and turns[0]["turn"]["speaker"] == role, "盲样声源不符")
    calls = s.rows("cue_request")
    pending = s.rows("pending")
    s.check(len(calls) == len(pending) == len(s.rows("result")) <= 1 and
            all(e["automatic"] for e in pending) and
            all(c["focus"]["text"] == speech for c in calls), "自动请求重复、错题或未完成")
    if source != "other":
        s.check(not calls and not pending, "不合格声源或授权前发言触发自动")


def auto_control(s, effect):
    s.send("start", source="both", auto=True)
    first = "你能解释一下为什么选择这个方案吗？"
    if effect == "disabled":
        s.say(first)
        s.join()
        s.check(not s.rows("started")[-1]["auto"] and not s.rows("pending")
                and not s.rows("cue_request"), "默认生产开关未拦截")
        s.stop()
        return
    entered, release = s.agent.hold()
    s.say(first)
    if not entered.wait(2):
        raise TimeoutError("未触发自动对照题")
    old = s.w.timer
    start = len(s.events)
    try:
        if effect == "manual":
            s.say("只说第二步的投入")
            s.finish(s.press()["seq"], "只说第二步的投入")
        elif effect == "speaker":
            s.say("我来答", "mic")
        elif effect == "correction":
            s.say("更正，撤回上一个问题。")
        else:
            s.send("options", auto=False)
    finally:
        release.set()
        s.join(old)
    serial = s.rows("pending")[0]["serial"]
    s.check(s.rows("pending")[0]["automatic"] and
            any(e["serial"] == serial for e in s.rows("cancelled", start))
            and s.rows("late_callback")[0]["cancelled"], "自动请求未撤销")
    s.check(not any(e["serial"] == serial for k in ("preview", "result") for e in s.rows(k)),
            "已撤销的自动结果重现")
    s.stop()


def run(name, fn, *args, auto=False):
    s = Scene(name, auto)
    try:
        fn(s, *args)
    except TimeoutError as exc:
        s.data["timeout"] = True
        s.errors.append(f"TimeoutError: {exc}")
    except Exception as exc:
        s.errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        s.w.close()
    if s.errors:
        print(name, *s.errors)
    return s.data


def stats(rows):
    def percentile(field, baseline):
        values = sorted(r[field] - r[baseline] for r in rows)
        return {f"p{p}": round(values[math.ceil(p * len(values) / 100) - 1], 4)
                for p in (50, 95) if values}

    return dict(n=len(rows), early=sum(r["early"] for r in rows),
                wrong_focus=sum(r["expected"] != r["actual"] for r in rows),
                key_to_pending_ms=percentile("feedback_ms", "key_ms"),
                key_to_request_ms=percentile("request_ms", "key_ms"),
                key_to_mock_preview_ms=percentile("mock_preview_ms", "key_ms"),
                tail_to_mock_preview_ms=percentile("mock_preview_ms", "tail_ms"),
                key_to_mock_final_ms=percentile("mock_final_ms", "key_ms"))


def main():
    cases = []
    timings = {}
    domains = {}
    for domain, corpus in (("meeting", MEETING), ("interview", INTERVIEW)):
        if len(set(c[0] for c in corpus)) < 20:
            raise ValueError(f"{domain} 必须有至少 20 个不同话题")
        group = [run(f"{domain}-{i+1:02}", manual, domain, i, case)
                 for i, case in enumerate(corpus)]
        cases.extend(group)
        domains[domain] = dict(total=len(group), passed=sum(not c["errors"] for c in group),
                               timeouts=sum(bool(c.get("timeout")) for c in group))
        timings[domain] = {phase: stats([t for c in group for t in c.get("timing", [])
                                        if t["phase"] == phase]) for phase in ("cold", "warm")}
    checks = [run("segments-retry", segments), run("late-tail", late_tail),
              run("tail-timeout", tail_timeout), run("manual-preempt", preempt),
              run("colleague", ownership, "量化是同事做的。"),
              run("self", ownership, "量化是我做的。"),
              run("spoken-zh", spoken_change, "周五交货，能安排签收吗？",
                  "刚才说的周五交货我收回，以周一为准。"),
              run("spoken-en", spoken_change, "Can we confirm the launch on Thursday?",
                  "Scratch that. The launch is on Monday, not Thursday.")]
    blind_cases = []
    for i, (source, label, text) in enumerate(BLIND):
        case = run(f"blind-{i+1:02}", blind, source, text, auto=True)
        counts = Counter(e["event"] for e in case["events"])
        actual = bool(counts["cue_request"])
        verdict = ("T" if actual == label else "F") + ("P" if actual else "N")
        case.update(source=source, speech=text, expected=label, triggered=actual,
                    verdict=verdict, requests=counts["cue_request"], cancelled=counts["cancelled"])
        blind_cases.append(case)
    controls = [run("auto-" + effect, auto_control, effect, auto=effect != "disabled")
                for effect in ("disabled", "manual", "speaker", "correction", "off")]
    all_runs = cases + checks + blind_cases + controls
    failures = {c["id"]: c["errors"] for c in all_runs if c["errors"]}
    confusion = Counter(c["verdict"] for c in blind_cases)
    mismatch = [c["id"] for c in blind_cases if c["verdict"] in ("FP", "FN")]
    positives = confusion["TP"] + confusion["FN"]
    negatives = confusion["TN"] + confusion["FP"]
    for case in blind_cases:
        if case["id"] in mismatch:
            print(case["id"], case["verdict"], case["speech"])
    summary = dict(manual_passed=sum(not c["errors"] for c in cases), manual_total=len(cases),
                   by_domain=domains, unexpected_timeouts=[c["id"] for c in all_runs if c.get("timeout")],
                   checks_passed=sum(not c["errors"] for c in checks), checks_total=len(checks),
                   auto_blind=dict(n=len(BLIND), **{k: confusion[k] for k in ("TP", "TN", "FP", "FN")},
                                   mismatches=mismatch,
                                   false_positive_rate=confusion["FP"]/negatives if negatives else None,
                                   miss_rate=confusion["FN"]/positives if positives else None,
                                   extra_requests=sum(c["requests"] for c in blind_cases),
                                   cancellations=sum(c["cancelled"] for c in blind_cases)),
                   auto_controls=dict(passed=sum(not c["errors"] for c in controls), total=len(controls),
                                      cancellations=sum(e["event"] == "cancelled"
                                                        for c in controls for e in c["events"])),
                   failures=failures)
    report = dict(
        generated_at=datetime.now(timezone.utc).isoformat(), summary=summary,
        scope="合成 PCM 端点、注入定稿、Workspace 真调度、模拟参与者。只判断编排，无设备、模型或界面证据。",
        scoring="只检查焦点、时序、上下文、权限及调用。模拟流式输出只含请求流水号。"
                "tail-timeout 和 segments-retry 主动注入故障。自动盲样错分独立报告，不影响退出码。",
        timing_basis="各场景单调时钟相对毫秒。cold/warm 为本场首次和第二次现场请求。"
                     "按键为输入 ask latest，反馈为 pending。每类含一次等候提示。分位数取最近秩。",
        screen_first_useful_ms=None, answer_quality=None, token_usage=None,
        auto_basis="独立单轮盲样，先固定标签，按实际参与者调用计触发。额外调用相对未按键的手动基线。"
                   "误触漏触单列，不计入手动结果。撤销与抢占另设对照组。",
        timings=timings, manual=cases, checks=checks, blind=blind_cases, auto_controls=controls)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())

