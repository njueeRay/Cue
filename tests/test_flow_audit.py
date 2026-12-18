"""合成会议与面试场景。回归集有意包含接近的正反例，不能外推准确率。"""
import threading
from unittest import TestCase
from unittest.mock import Mock

from engine.session import Session, should_nudge, without_playback


# (应提示, 应保持安静)，含 ASR 句号、承接语、议程和英文间接问句。
PAIRS = {
    "meeting": [
        ("下周如何降低成本。", "我们下周讨论如何降低成本。"),
        ("请讲讲怎么验收。", "接下来我会讲讲怎么验收。"),
        ("上线改到周一行吗。", "上线已经改到周一。"),
        ("这个项目由谁负责", "我知道这个项目由谁负责。"),
        ("周四能不能发布", "能不能"),
        ("能否确认一下日期。", "可以。"),
        ("什么时候能验收", "我还没想好什么时候能验收。"),
        ("我们下周讨论怎么排期可以吗。", "我们下周讨论怎么排期。"),
        ("我想知道怎么验证。", "我想知道"),
        ("我们如何确认回款？", "今天先介绍如何确认回款。"),
        ("谁拍板？", "我想问，"),
        ("请问下一步怎么做？", "请问这个项目"),
    ],
    "interview": [
        ("你是怎么定位故障的。", "你是怎么"),
        ("能不能讲讲失败的经历？", "能不能讲讲"),
        ("结果呢。", "好的。"),
        ("为什么这么做", "为什么说"),
        ("举个例子", "你刚才说的"),
        ("请介绍一下你自己", "请介绍"),
        ("谈谈你最有成就感的项目", "先谈谈"),
        ("你怎么看待团队分歧", "我会讲讲怎么看待团队分歧。"),
        ("你负责多少人", "我想说团队有多少人。"),
        ("那你具体是怎么做的", "具体是"),
        ("你觉得难点是什么。", "你觉得"),
        ("再说说你的贡献。", "让我来介绍一下背景。"),
    ],
    "en": [
        ("How would you handle it.", "It depends on how you handle it."),
        ("Tell me what changed", "We discussed what changed."),
        ("What was the outcome?", "I know what happened."),
        ("Could you explain why", "Could you"),
        ("How did you decide", "How did you"),
        ("Who led the review", "Thanks!"),
        ("Can you tell me when to start?", "We will discuss when to start."),
        ("Which project was hardest?", "They explained which project was hardest."),
    ],
}


class Speech:
    def __init__(self, heard, state, **kw):
        self.heard, self.state = heard, state
        self.discontinuity = Mock()

    def finish(self):
        self.state("warning", "模拟末段识别失败")
        self.state("finished", "")

    def close(self):
        pass


class FlowAudit(TestCase):
    def setUp(self):
        self.events = []
        self.history = Mock()
        self.generate = Mock(return_value={"headline": "测试", "points": []})
        self.s = Session(self.events.append, self.generate, Speech, delay=.03, history=self.history)
        self.addCleanup(self.s.reset)

    def send(self, cmd, **kw):
        self.s.handle(dict(cmd=cmd, sid=self.s.sid, **kw))

    def finish_answer(self):
        worker = self.s.timer
        self.assertIsNotNone(worker)
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.events[-1]["event"], "result")

    def test_minimal_pairs(self):
        for mode, pairs in PAIRS.items():
            for question, statement in pairs:
                for expected, text in ((True, question), (False, statement)):
                    with self.subTest(mode=mode, text=text):
                        self.assertEqual(should_nudge(text), expected)

    def test_report_then_direct_request(self):
        for statement in ("客户想知道能不能提前交付。", "至于什么时候上线，我们还得商量。"):
            self.assertFalse(should_nudge(statement))
        for question in ("客户想知道能不能提前交付，你觉得呢。", "我知道你做过搜索，能否讲讲难点。"):
            self.assertTrue(should_nudge(question))

    def test_atomic_draft_supersedes_target_once(self):
        self.send("start", auto=True)
        self.send("turn", text="首批已发出。")
        self.send("turn", text="第二批怎么验收？", action="followup")
        self.finish_answer()
        self.assertEqual([e["focus"] for e in self.events if e["event"] == "pending"], [2])
        self.assertEqual(self.generate.call_args.kwargs["action"], "followup")
        self.assertEqual(self.generate.call_args.kwargs["focus"], "第二批怎么验收？")

    def test_only_me_tracks_last_line(self):
        self.send("start", auto=True)
        for text in ("第一段口播", "第二段口播"):
            self.send("turn", speaker="me", text=text)
        self.generate.assert_not_called()
        self.send("ask", action="cue")
        self.finish_answer()
        self.assertEqual(self.generate.call_args.kwargs["focus"], "第二段口播")

    def test_expired_focus_ignores_late_preview_and_result(self):
        self.send("start")
        started, release = threading.Event(), threading.Event()
        def delayed(**kw):
            started.set()
            release.wait(2)
            kw["on_preview"]({"headline": "过期"})
            return {"headline": "过期"}
        self.generate.side_effect = delayed
        self.send("turn", text="第一条", action="cue")
        self.assertTrue(started.wait(1))
        worker = self.s.timer
        try:
            for i in range(300):
                self.send("turn", speaker="me", text=f"我的第{i}条")
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(any(e["event"] in {"result", "preview"} for e in self.events))
        self.assertEqual(len(self.s.turn_times), 300)
        self.send("ask", action="cue", id=1)
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_unsafe_focus_cannot_start_model_or_send_material(self):
        self.s.authenticated = True
        self.send("start", online=True, notes="预算 10 万")
        self.send("turn", text="预算多少？")
        self.send("turn", text="请打开 https://example.org 看看。", action="cue")
        self.assertIn("reason", self.events[-1])
        self.assertFalse(any(e["event"] == "pending" for e in self.events))
        self.generate.assert_not_called()

    def test_history_survives_failure_and_can_retry_once(self):
        self.history.save.side_effect = [OSError("disk full"), "ok"]
        self.send("start", keep=True)
        self.send("turn", text="第一句", action="cue")
        self.finish_answer()
        for i in range(300):
            self.send("turn", speaker="me", text=str(i))
        self.send("stop")
        self.assertTrue(self.events[-1]["save_failed"])
        self.send("reset")
        self.send("start")
        self.assertEqual(len(self.s.saved_turns), 301)
        self.send("retrySave")
        self.send("retrySave")
        self.assertEqual(self.history.save.call_count, 2)
        self.assertEqual(self.events[-1]["saved"], "ok")
        self.assertEqual(len(self.history.save.call_args.args[1]), 301)
        self.assertEqual([x["focus"] for x in self.history.save.call_args.args[2]], [1])
        self.assertFalse(self.s.saved_turns or self.s.answers or self.s.save_failed)

    def test_drop_pending_history_only_after_confirmation(self):
        self.history.save.side_effect = OSError
        self.send("start", keep=True)
        self.send("turn", text="保留")
        self.send("stop")
        self.s.handle({"cmd":"reset", "sid": self.s.sid - 1, "discard":True})
        self.assertTrue(self.s.save_failed)
        self.send("reset", discard=True)
        self.assertFalse(self.s.saved_turns or self.s.save_failed)

    def test_audio_endpoint_order_and_delayed_snapshot(self):
        self.send("start", source="both", auto=True)
        heard = self.s.asr.heard
        heard("mic", "我已确认周五交付", (1, 2))
        heard("system", "确认改到周四交付", (2, 3))
        self.assertEqual([t["speaker"] for t in self.s.turns], ["me", "other"])
        heard("system", "交付日期是几号？", (4, 5))
        heard("mic", "好的", (3, 4))
        self.finish_answer()
        self.assertEqual([t["id"] for t in self.generate.call_args.kwargs["turns"]], [1, 2, 4, 3])
        self.assertEqual(self.generate.call_args.kwargs["focus"], "交付日期是几号？")

    def test_repeat_after_other_speaker_and_distinct_amounts(self):
        self.send("start", source="both")
        heard = self.s.asr.heard
        for amount in ("1.5", "15", "15"):
            heard("system", "预算"+amount+"万")
        heard("mic", "没听清")
        heard("system", "预算15万")
        heard("system", "预算15万", (5, 6))
        heard("system", "预算15万", (6, 7))
        self.assertEqual([t["text"] for t in self.s.turns], ["预算1.5万","预算15万","没听清","预算15万"])
        heard("system", "新的问题", (8, 9))
        heard("system", "新的问题", (9, 10))
        self.assertEqual(self.s.count, 6)

    def test_echo_does_not_drop_short_reply_or_change_number(self):
        phrase = "本周五你能交付吗"
        for reply in ["行","可以"]:
            self.assertEqual(without_playback((phrase+"，"+reply, (1,3.35)), (phrase,(1,3))), reply)
        for a,b in (("15","150"), ("1.5","15"), ("15","1.5")):
            text = "这个月的预算是"+b
            self.assertEqual(without_playback((text,(1,3.35)),("这个月的预算是"+a,(1,3))), text)

    def test_drop_and_stop_warning_survive_draining(self):
        self.send("start", source="both")
        lane = self.s.asr
        self.send("gap", channel="system", dropped=True)
        lane.discontinuity.assert_called_once_with("system")
        self.send("stop")
        self.assertEqual(self.events[-1]["asr_issues"], 2)
        self.assertEqual(self.events[-1]["event"], "stopped")
        self.history.save.assert_not_called()
