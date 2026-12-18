import threading
import unittest
from unittest.mock import patch

from engine.session import Session, should_nudge


class FakeSpeech:
    def __init__(self, heard, state, language):
        self.heard, self.state = heard, state

    def close(self):
        pass

    def finish(self):
        self.heard("system", "最后决定周四验收。")
        self.state("finished", "")


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.called = threading.Event()
        self.finished = threading.Event()
        self.online = []
        self.enterContext(patch("engine.session.available", return_value=True))
        self.s = Session(self.receive, self.generate, FakeSpeech, delay=0)
        self.addCleanup(self.s.reset)

    def generate(self, **params):
        self.online.append(params["online"])
        return {"headline": params["focus"]}

    def receive(self, event):
        self.events.append(event)
        if event["event"] == "result":
            self.finished.set()

    def send(self, cmd, **data):
        self.s.handle({"cmd": cmd, "sid": self.s.sid, **data})

    def test_triggers(self):
        for text in ("好的。", "没问题", "明白了", "thanks", "谢谢！", "大家好"):
            self.assertFalse(should_nudge(text))
        for text in ("周四能交吗", "你的思路呢", "怎么测试", "周五能交吗", "How did you decide"):
            self.assertTrue(should_nudge(text))

    def test_only_external_and_dedup(self):
        self.send("start", source="both", auto=True)
        self.s.asr.heard("mic", "什么时候完成？")
        self.s.asr.heard("system", "好的")
        self.s.asr.heard("system", "好的。")
        self.assertEqual([t["speaker"] for t in self.s.turns], ["me", "other"])
        self.assertFalse(self.online)
        self.s.asr.heard("system", "改为周四吗？")
        self.assertTrue(self.finished.wait(1))
        self.assertEqual(self.online, [False])

    def test_manual_only_and_revoke(self):
        self.send("start", auto=True, online=True)
        self.send("turn", text="预算多少？")
        self.assertTrue(self.finished.wait(1))
        self.assertEqual(self.online, [False])
        self.finished.clear()
        self.send("ask", action="cue")
        self.assertTrue(self.finished.wait(1))
        self.assertEqual(self.online, [False, False, True])
        self.assertEqual(self.events[-2]["event"], "draft")
        self.send("options", online=False)
        self.send("options", online=True)
        self.assertFalse(self.s.online)

    def test_older_response_cannot_win(self):
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def slow(**params):
            if "周五" in params["focus"]:
                entered.set()
                release.wait(1)
                params["on_preview"]("不应显示")
                done.set()
            return self.generate(**params)

        self.s.generate = slow
        self.send("start", auto=True)
        self.send("turn", text="周五能交吗？")
        self.assertTrue(entered.wait(1))
        first = self.s.timer
        self.send("turn", text="改到周四行吗？")
        self.assertTrue(self.finished.wait(1))
        release.set()
        first.join(1)
        self.assertTrue(done.is_set())
        self.assertEqual([e["result"]["headline"] for e in self.events if e["event"] == "result"], ["改到周四行吗？"])
        self.assertFalse(any(e["event"] == "preview" for e in self.events))

    def test_stop_drains_and_reset_isolates(self):
        self.send("start", source="both", auto=True, notes="隐私")
        original, sid = self.s.asr, self.s.sid
        self.send("stop")
        self.assertEqual([e["event"] for e in self.events[-3:]], ["draining","turn","stopped"])
        self.assertFalse(self.online)
        self.send("ask", action="recap")
        self.assertTrue(self.finished.wait(1))
        self.assertIn("周四", self.events[-1]["result"]["headline"])
        self.send("reset")
        self.send("start")
        original.heard("mic", "旧会话")
        self.s.handle(dict(cmd="stop", sid=sid))
        self.assertTrue(self.s.active)
        self.assertFalse(self.s.turns)
        self.assertFalse(self.s.notes)

    def test_explicit_auto_codex_falls_back_when_logged_out(self):
        with patch("engine.session.available", return_value=False):
            self.send("start", online=True, auto=True, auto_codex=True)
        self.send("turn", text="交付日期怎么定？")
        self.assertTrue(self.finished.wait(1))
        self.assertEqual(self.online, [False])

    def test_expired_focus(self):
        self.send("start")
        self.send("turn", text="对方的问题")
        for _ in range(300):
            self.send("turn", text="我的回答", speaker="me")
        self.send("ask", action="cue", id=1)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.send("ask", action="cue")
        self.assertTrue(self.finished.wait(1))
        self.assertEqual(self.events[-1]["result"]["headline"], "我的回答")
