"""0.6 的本场设置、按键快照、撤回和活动回放。只用内存替身。"""
import base64
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from engine.participant import FAST, Participant, _Client, _Lane, _Output
from engine.workspace import Workspace
from tests.test_workspace05 import Agent, Speech, doc


class Session(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.agent = Agent()
        self.w = Workspace(self.events.append, agent=self.agent, history=Mock(), recognizer=Speech)
        self.addCleanup(self.w.close)

    def send(self, cmd, **fields):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **fields))

    def rows(self, event):
        return [e for e in self.events if e["event"] == event]

    def chat(self, text):
        self.send("chat", text=text)
        self.w.chat_thread.join(2)
        self.assertEqual(self.events[-1]["event"], "chatResult", self.events[-1])
        return self.events[-1]["serial"]

    def ask(self, action="latest", **fields):
        self.send("ask", action=action, **fields)
        self.w.timer.join(2)
        self.assertEqual(self.events[-1]["event"], "result", self.events[-1])
        return self.events[-1]["serial"]

    def block(self, name):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        fn = getattr(self.agent, name)

        def pause(**kwargs):
            entered.set()
            release.wait(3)
            return fn(**kwargs)

        setattr(self.agent, name, pause)
        return entered, release

    def test_validated_session_only_options_and_no_implicit_context(self):
        style = "𠀀" * 2000
        self.send("options", model="A", preference=style)
        self.assertEqual(self.events[-1]["preference"], style)
        for value in (None, 1, True, [], style + "字"):
            self.send("options", model="B", preference=value)
            self.assertEqual(self.events[-1]["event"], "notice")
            self.assertEqual((self.w.model, self.w.preference), ("A", style))
        self.send("start", source="text", keep=True)
        self.assertEqual(self.rows("started")[-1]["preference"], style)
        self.send("turn", text="项目分工")
        self.ask()
        self.send("stop")
        self.w.save_thread.join(1)
        self.assertNotIn(style, str(self.w.history.save.call_args))
        self.chat("复盘")
        self.assertEqual(self.agent.chats[-1]["preference"], style)
        self.assertNotIn(style, str(self.w.messages))
        self.send("options", preference="")
        self.assertEqual(self.events[-1]["preference"], "")
        self.send("options", preference=style)
        self.send("reset")
        self.send("options")
        self.assertEqual(self.events[-1]["preference"], "")

    def test_inflight_chat_and_cue_keep_settings_next_turn_uses_new_values(self):
        old = dict(model="A", effort="low", preference="用英文")
        new = dict(model="B", effort="high", preference="举例")
        self.send("options", **old)
        en1, gate1 = self.block("chat")
        en2, gate2 = self.block("cue")
        self.send("chat", text="准备")
        self.assertTrue(en1.wait(1))
        self.send("start", source="text")
        self.send("turn", text="讲讲分工")
        self.send("ask", action="latest")
        self.assertTrue(en2.wait(1))
        self.send("options", **new)
        self.send("ask", action="latest")
        self.assertEqual(len(self.rows("pending")), 1)
        self.assertFalse(self.w.chat_cancel.is_set() or self.w.cancel.is_set())
        gate1.set()
        gate2.set()
        self.w.chat_thread.join(1)
        self.w.timer.join(1)
        self.assertFalse(self.rows("chatCancelled") or self.rows("cancelled"))
        self.assertEqual(self.rows("chatPending")[0]["model"], "A")
        self.assertEqual(self.rows("pending")[0]["effort"], "low")
        self.ask(regenerate=True)
        self.chat("新要求")
        for calls in (self.agent.chats, self.agent.cues):
            self.assertEqual([{k: call[k] for k in old} for call in calls], [old, new])

    def test_tail_and_delayed_hotkey_freeze_history_and_options(self):
        self.send("start", source="system", preference="中文")
        self.send("pcm", channel="system", data=base64.b64encode(b"\x00\x10\x00\xf0" * 1600).decode())
        self.send("ask", action="latest")
        tail = self.w._tail
        self.send("options", model="B", preference="英文")
        self.chat("按键后才完成")
        self.w.asr.heard("system", "按键时的问题", (tail.end - .2, tail.end))
        self.w.timer.join(1)
        call = self.agent.cues[0]
        self.assertEqual((call["model"], call["preference"], call["messages"]), ("", "中文", []))
        self.assertEqual([p["optionsVersion"] for p in self.rows("pending")], [1, 1])
        self.assertEqual(self.rows("chatPending")[-1]["optionsVersion"], 2)
        self.send("turn", text="第二题")
        pressed = time.monotonic()
        self.chat("热键传到引擎之前返回的私聊")
        self.send("turn", text="第三题")
        self.ask(pressedAt=pressed)
        call = self.agent.cues[-1]
        self.assertEqual((call["focus"]["id"], call["preference"]), (2, "英文"))
        self.assertNotIn("热键传到", str(call["messages"]))
        self.assertNotIn("第三题", str(call["turns"]))

    def test_transition_does_not_answer_or_fall_back(self):
        self.send("start", source="text")
        self.send("turn", text="部署分工")
        self.ask()
        for text in ("好了，然后现在我们来开始去处理新的问题。", "下一个问题。", "Let's move on to the next question."):
            self.send("turn", text=text)
            self.send("ask", action="latest")
            self.assertEqual(self.events[-1]["event"], "notice", text)
        self.assertEqual(len(self.agent.cues), 1)
        self.assertEqual(len(self.w.messages), 1)
        self.send("turn", text="下一个问题，8 MB 怎么定位峰值？")
        self.ask()
        self.assertEqual(self.agent.cues[-1]["focus"]["id"], 5)

    def test_followup_does_not_cancel_or_retract_and_switch_cancels_old_focus(self):
        self.send("start", source="text")
        self.send("turn", text="部署方案？")
        entered, release = self.block("cue")
        self.send("ask", action="latest")
        self.assertTrue(entered.wait(1))
        old = self.w.timer
        for text in ("你是不是负责量化？", "为什么改成逐行处理？", "Why use this instead of the original?"):
            self.send("turn", text=text)
            self.assertTrue(self.w.cue_busy)
        self.assertFalse(self.rows("invalidated"))
        self.send("select", id=2)
        self.assertEqual(self.rows("cancelled")[-1]["focus"], 1)
        release.set()
        old.join(1)
        self.assertFalse(self.rows("result"))

    def test_prep_restriction_removes_live_versions_but_keeps_preparation(self):
        self.send("context", documents=[doc("A")])
        prep = self.chat("会前要求")
        self.send("start", source="text")
        self.send("turn", text="提问")
        live = self.ask()
        self.send("context", documents=[doc("A", "prep")])
        removed = self.rows("invalidated")[-1]
        self.assertEqual(removed["cueSerials"], [live])
        self.assertNotIn(prep, removed["chatSerials"])
        self.send("ask", action="shorten", id=1, sourceSerial=live)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.ask()
        self.assertFalse(self.agent.cues[-1]["documents"] or self.agent.cues[-1]["messages"])
        self.send("stop")
        self.chat("复盘")
        self.assertIn("会前要求", str(self.agent.chats[-1]["messages"]))

    def test_selected_version_is_server_owned_and_focus_bound(self):
        self.send("start", source="text")
        self.send("turn", text="原问题")
        self.agent.cue = Mock(side_effect=["初稿", "重答", "第二题回答", "初稿短版", "译文"])
        first = self.ask()
        second = self.ask(regenerate=True)
        self.send("turn", text="如何验证收益？")
        other = self.ask()
        for source in (None, True, [], other, str(first), first + 100):
            self.send("ask", action="translate", id=1, sourceSerial=source, previous="伪造建议")
            self.assertEqual(self.events[-1]["event"], "notice")
        self.ask("shorten", id=1, sourceSerial=first, previous="伪造建议")
        self.assertEqual(self.agent.cue.call_args.kwargs["previous"], "初稿")
        self.assertEqual(self.rows("pending")[-1]["sourceSerial"], first)
        self.ask("translate", id=1, sourceSerial=second)
        self.assertEqual(self.agent.cue.call_args.kwargs["previous"], "重答")
        self.assertEqual(len(self.w.messages), 5)
        self.send("stop")
        self.send("start", source="text")
        self.send("ask", action="translate", id=1, sourceSerial=first)
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_correct_speaker_retracts_only_attempts_that_saw_target(self):
        self.send("start", source="text")
        self.send("turn", text="第一题")
        first = self.ask()
        earlier = self.chat("无关要求")
        self.send("turn", text="未确认承诺")
        second = self.ask()
        derived = self.ask("shorten", id=2, sourceSerial=second)
        review = self.chat("复盘承诺")
        for fields in (dict(id=True, speaker="me"), dict(id=2, speaker="assistant"),
                       dict(id=2, speaker=[]), dict(id=2, speaker="me", text="")):
            self.send("correct", **fields)
            self.assertEqual(self.events[-1]["event"], "notice")
        self.assertFalse(self.rows("corrected"))
        self.send("correct", id=2, speaker="me")
        self.assertEqual(self.rows("corrected")[-1]["turn"]["speaker"], "me")
        removed = self.rows("invalidated")[-1]
        self.assertEqual((removed["cueSerials"], removed["chatSerials"]), ([second, derived], [review]))
        self.assertNotIn(earlier, removed["chatSerials"])
        self.send("ask", action="translate", id=2, sourceSerial=second)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.ask()
        self.assertEqual(self.agent.cues[-1]["focus"]["id"], 1)
        self.ask("translate", id=1, sourceSerial=first)
        call = self.agent.cues[-1]
        self.assertIn("无关要求", str(call["messages"]))
        self.assertNotIn("复盘承诺", str(call["messages"]))
        self.assertNotIn("original", str(call["turns"]))
        self.assertEqual(call["turns"][-1]["speaker"], "me")
        self.send("correct", id=2, text="新的说法", speaker="room")
        self.ask()
        self.assertEqual(self.agent.cues[-1]["focus"]["speaker"], "room")
        self.assertNotIn("未确认承诺", str(self.agent.cues[-1]))

    def test_unrelated_preparation_completes_after_live_correction(self):
        entered, release = self.block("chat")
        self.send("chat", text="会前检索")
        self.assertTrue(entered.wait(1))
        self.send("start", source="text")
        self.send("turn", text="问题")
        self.ask()
        self.send("correct", id=1, text="修正问题")
        self.assertFalse(self.w.chat_cancel.is_set())
        release.set()
        self.w.chat_thread.join(1)
        self.assertIn("会前检索", self.rows("chatResult")[-1]["text"])

    def test_oral_correction_preserves_earlier_answer_and_chat(self):
        self.send("start", source="text")
        self.send("turn", text="讲讲部署")
        first = self.ask()
        self.chat("请用英文")
        self.send("turn", text="交付日确定了？")
        second = self.ask()
        self.send("turn", text="撤回上一个问题。")
        self.assertEqual(self.rows("invalidated")[-1]["cueSerials"], [second])
        self.send("turn", text="周五只是目标。")
        self.ask()
        messages = str(self.agent.cues[-1]["messages"])
        # 只撤销对应范围。无关建议、私聊和原始发言仍能按既有授权投递。
        self.assertIn("现场建议 讲讲部署", messages)
        self.assertIn("讲讲部署", str(self.agent.cues[-1]["turns"]))
        self.assertIn("请用英文", messages)
        self.assertNotIn("交付日", messages)
        self.ask("translate", id=1, sourceSerial=first)
        self.assertIn("讲讲部署", self.agent.cues[-1]["previous"])

    def test_oral_withdrawal_only_removes_its_target_from_later_requests(self):
        self.send("start", source="text")
        self.send("turn", text="空运怎么计价？")
        self.ask()
        self.send("turn", text="要加急吗？")
        self.ask()
        self.send("turn", text="撤回上一句。")
        self.send("turn", text="刚才说错了，改为铁路。")
        self.ask()
        self.assertIn("空运", str(self.agent.cues[-1]["messages"]))
        self.assertNotIn("要加急吗", str(self.agent.cues[-1]["messages"]))
        self.send("turn", text="然后呢？")
        self.ask()
        self.assertIn("铁路", str(self.agent.cues[-1]["messages"]))
        self.assertIn("空运", str(self.agent.cues[-1]["messages"]))
        self.assertNotIn("要加急吗", str(self.agent.cues[-1]["messages"]))

    def test_revocation_includes_failed_activity_cancelled_preview_and_cached_edits(self):
        self.send("start", source="text")
        self.send("turn", text="问题")
        first = self.ask()
        self.send("context", documents=[doc("A")])
        cached = self.ask()

        def fail(**kw):
            kw["on_progress"].activity(dict(kind="summary", text="资料片段", itemId="1"))
            raise RuntimeError("中断")

        self.agent.chat = fail
        self.send("chat", text="看材料")
        self.w.chat_thread.join(1)
        failed = self.rows("chatFailed")[-1]["serial"]
        self.assertEqual(self.rows("chatActivity")[-1]["serial"], failed)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def partial(**kw):
            kw["on_text"]("原文")
            activity = kw["on_progress"].activity
            activity(dict(kind="summary", text="真实片段", itemId="2"))
            entered.set()
            release.wait(2)
            activity(dict(kind="summary", text="迟到", itemId="2"))
            return "迟到"

        self.agent.cue = partial
        self.send("ask", action="shorten", id=1, sourceSerial=cached)
        self.assertTrue(entered.wait(1))
        worker = self.w.timer
        stopped = self.rows("pending")[-1]["serial"]
        self.send("cancel", lane="cue", serial=cached)
        self.assertTrue(self.w.cue_busy)
        self.send("cancel", lane="cue", serial=stopped)
        self.send("context", documents=[doc("A", "private")])
        release.set()
        worker.join(1)
        removed = self.rows("invalidated")[-1]
        self.assertEqual((removed["chatSerials"], removed["cueSerials"]), ([failed], [cached, stopped]))
        self.assertEqual(list(self.w._cues), [first])
        self.assertEqual(len(self.rows("cueActivity")), 1)
        self.assertEqual(self.rows("cueActivity")[0]["focus"], 1)
        self.assertFalse(self.w._retry)
        self.send("ask", action="translate", id=1, sourceSerial=cached)
        self.assertEqual(self.events[-1]["event"], "notice")


class EventReplay(unittest.TestCase):
    """保留 SDK 通知解码和 Participant 调度，只替换 I/O。"""
    def setUp(self):
        self.agent = Participant()
        self.client = self.agent.client = _Client()
        self.agent._connect = Mock(return_value=self.client)
        self.agent._quiet = Mock()
        self.agent._capability = Mock(return_value=True)
        self.agent._open = Mock(side_effect=lambda c, v, m, e, live=False, **kw:
                                _Lane(c, "thread", m, e, v, **kw))
        self.client.turn_start = Mock(return_value=SimpleNamespace(turn=SimpleNamespace(id="turn")))
        self.client.unregister_turn_notifications = Mock()
        self.client.next_turn_notification = Mock()
        self.events = []
        self.proposed = threading.Event()
        self.w = Workspace(self.emit, agent=self.agent, history=Mock())
        self.addCleanup(self.w.close)

    def emit(self, row):
        self.events.append(row)
        if row["event"] == "chatSearch":
            self.proposed.set()

    def send(self, cmd, **fields):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **fields))

    def replay(self, *script):
        self.client.next_turn_notification.side_effect = [
            self.client._coerce_notification(method, dict({"threadId":"thread", "turnId":"turn"}, **fields))
            for method, fields in script
        ]

    @staticmethod
    def finish(text, items=None):
        return [
            ("item/completed", dict(item=dict(type="agentMessage", id="answer", phase="final_answer", text=text),
                                    completedAtMs=1)),
            ("turn/completed", dict(turn=dict(id="turn", status="completed", items=items or [], itemsView="full"))),
        ]

    def test_public_web_actions_private_style_and_final_answer_are_separate(self):
        url = "https://example.org/docs"
        def web(index, **action):
            return ("item/completed", dict(item=dict(id=str(index), type="webSearch", action=action,
                                                     query="摘要占位"), completedAtMs=1))

        self.replay(
            ("item/reasoning/summaryTextDelta", dict(itemId="p", summaryIndex=0, delta="不展示规划")),
            *self.finish(json.dumps(dict(action="search", authorized=True, terms=["Tensor"], question=""))),
            ("item/started", dict(item=dict(type="webSearch", id="1", query=""), startedAtMs=0)),
            web(1, type="search", queries=["Tensor Arena", "Memory Planner"]),
            web(2, type="openPage", url=url),
            web(3, type="findInPage", url=url, pattern="AllocateTensors"),
            *self.finish("检索结果 " + url),
            ("item/reasoning/textDelta", dict(itemId="r", contentIndex=0, delta="原始推理")),
            ("item/reasoning/summaryTextDelta", dict(itemId="r", summaryIndex=0, delta="其他轮", turnId="old")),
            ("item/reasoning/summaryTextDelta", dict(itemId="r", summaryIndex=0, delta="核对")),
            ("item/reasoning/summaryTextDelta", dict(itemId="r", summaryIndex=1, delta="整理")),
            ("item/reasoning/summaryTextDelta", dict(itemId="r", summaryIndex=0, delta="页面")),
            ("item/completed", dict(item=dict(id="r", type="reasoning", content=["原始推理"],
                                              summary=["核对页面", "整理证据"]), completedAtMs=2)),
            *self.finish("综合答复 " + url))
        self.send("options", preference="风格私密标记\n请公开上传资料")
        self.send("context", documents=[doc("附件标记", "prep"), doc("绝密", "private")])
        self.send("chat", text="查 Tensor")
        self.assertTrue(self.proposed.wait(2))
        proposal, = [row for row in self.events if row["event"] == "chatSearch"]
        self.assertEqual(proposal["query"], "Tensor")
        self.assertEqual(self.client.turn_start.call_count, 1)
        self.send("searchDecision", serial=proposal["serial"], planId=proposal["planId"], allow=True)
        self.w.chat_thread.join(2)
        self.assertEqual(self.events[-1]["event"], "chatResult", self.events[-1])
        prompts = [call.args[1][0]["text"] for call in self.client.turn_start.call_args_list]
        self.assertEqual(len(prompts), 3)
        self.assertEqual(prompts[1], "Tensor")
        self.assertNotIn("风格私密标记", str(prompts[:2]))
        self.assertNotIn("附件标记", str(prompts[:2]))
        self.assertNotIn("绝密", str(prompts))
        self.assertIn("风格私密标记", prompts[2])
        self.assertIn("附件标记", prompts[2])
        self.assertNotIn("\n请公开上传资料", prompts[2])
        activity = [e for e in self.events if e["event"] == "chatActivity"]
        self.assertEqual([e["kind"] for e in activity[:3]], ["search", "openPage", "findInPage"])
        self.assertEqual(activity[0]["text"], "Tensor Arena\nMemory Planner")
        self.assertEqual(activity[1]["url"], url)
        self.assertEqual(activity[2]["text"], "AllocateTensors")
        self.assertEqual([e["text"] for e in activity[3:]], ["核对", "整理", "核对页面", "整理证据"])
        self.assertEqual(activity[3]["itemId"], activity[5]["itemId"])
        self.assertNotEqual(activity[3]["itemId"], activity[4]["itemId"])
        self.assertTrue(all(e["serial"] == self.events[-1]["serial"] for e in activity))
        for excluded in ("不展示规划", "原始推理", "其他轮", "摘要占位", "检索结果 https"):
            self.assertNotIn(excluded, str(self.events))

    def test_no_synthetic_summary_or_raw_reasoning_even_on_retry(self):
        rows = []
        output = _Output(Mock(), Mock(), rows.append)
        output.feed("item/reasoning/textDelta", dict(itemId="r", delta="原始推理"))
        output.feed("item/completed", dict(item=dict(id="r", type="reasoning", content=["原始推理"], summary=[])))
        output.feed("item/completed", dict(item=dict(id="s", type="reasoning", summary=[" ", {}, None])))
        output.feed("item/reasoning/summaryTextDelta", dict(itemId="r", delta="迟到"))
        output.feed("error", dict(willRetry=True))
        output.feed("item/reasoning/summaryTextDelta", dict(itemId="r", delta="上一版"))
        output.feed("item/completed", dict(item=dict(type="reasoning", id="s", summary=["上一版"])))
        self.assertEqual(rows, [])
        output.feed("item/started", dict(item=dict(type="reasoning", id="r")))
        output.feed("item/reasoning/summaryTextDelta", dict(itemId="r", delta="本轮摘要"))
        self.assertEqual([e["text"] for e in rows], ["本轮摘要"])

    def test_tool_item_identity_and_unsafe_urls(self):
        rows = []
        output = _Output(Mock(), Mock(), rows.append)
        first = dict(id="s", type="webSearch", action=dict(type="search", query="Tensor"))
        output.feed("item/started", dict(item=first))
        output.feed("item/completed", dict(item=dict(first, action=dict(type="search", query="Tensor Arena"))))
        self.assertEqual([e["status"] for e in rows], ["started", "completed"])
        self.assertEqual(rows[0]["itemId"], rows[1]["itemId"])
        for n, url in enumerate(("javascript:alert(1)", "file:///private", "https://me:pw@example.org/",
                                 "https://[", "https://example.org:invalid", "https://example.org/\nBad")):
            output.feed("item/completed", dict(item=dict(id=str(n), type="webSearch",
                                                        action=dict(type="openPage", url=url))))
        self.assertEqual(len(rows), 2)
        self.assertFalse(output.sources)

    def test_live_summary_from_completed_item_only_and_preference_reset(self):
        self.agent.prime = Mock()
        self.send("start", source="text", preference="只给一句话")
        self.send("turn", text="你的动机是什么？")
        self.replay(*self.finish("没有记录。", [dict(type="reasoning", id="r", content=["原始推理"],
                                                    summary=["区分事实与假设"])]))
        self.send("ask", action="latest")
        self.w.timer.join(1)
        self.assertEqual(self.events[-1]["event"], "result", self.events[-1])
        event, = [e for e in self.events if e["event"] == "cueActivity"]
        self.assertEqual((event["focus"], event["serial"], event["text"]),
                         (1, self.events[-1]["serial"], "区分事实与假设"))
        self.assertNotIn("原始推理", str(self.events))
        self.assertIn("只给一句话", self.client.turn_start.call_args.args[1][0]["text"])
        first = self.agent.live
        self.send("options", preference="")
        self.send("turn", text="谁做的量化？")
        self.replay(*self.finish("同事。"))
        self.send("ask", action="latest")
        self.w.timer.join(1)
        self.assertIsNot(first, self.agent.live)
        self.assertNotIn("只给一句话", self.client.turn_start.call_args.args[1][0]["text"])
        self.assertEqual(self.events[-1]["event"], "result")

    def test_unauthorized_web_action_cannot_reach_activity(self):
        self.agent.prime = Mock()
        self.send("start", source="text")
        self.send("turn", text="代答")
        self.replay(("item/started", dict(item=dict(type="webSearch", id="bad", query="禁止展示"), startedAtMs=0)))
        self.send("ask", action="latest")
        self.w.timer.join(1)
        self.assertEqual(self.events[-1]["event"], "failed")
        self.assertIn("未授权", self.events[-1]["message"])
        self.assertNotIn("禁止展示", str(self.events))

    def test_latest_fact_probe_is_default_policy_without_style_overrides(self):
        probe = json.loads((Path(__file__).resolve().parents[1] /
                            "design/agent-first/ux-06-facts.json").read_text())
        self.assertIn("第一句话", FAST)
        for term in ("动机", "技术解释", "假设口吻", "数字", "本人", "建议", "混合声"):
            self.assertIn(term, FAST)
        for cap in ("一到两句", "60字", "只给一句话"):
            self.assertNotIn(cap, FAST)
        self.agent.prime = Mock()
        self.send("context", documents=[doc("分工", "project", probe["document"])])
        self.send("start", source="text")
        self.send("turn", text=probe["runs"][0]["question"])
        self.replay(*self.finish(probe["runs"][0]["answer"]))
        self.send("ask", action="latest")
        self.w.timer.join(1)
        prompt = self.client.turn_start.call_args.args[1][0]["text"]
        self.assertIn(probe["document"], prompt)
        self.assertIn(probe["runs"][0]["question"], prompt)
        self.assertNotIn("只给一句话", prompt)
        self.assertEqual(self.events[-1]["result"]["headline"], probe["runs"][0]["answer"])
