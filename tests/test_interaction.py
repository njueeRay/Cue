"""Acceptance cases derived from the active ThinkRail requirements. Synthetic text only."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from engine.coach import suggest
from engine.history import History
from engine.session import Session, should_nudge


class InteractionTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.calls = []
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "History"
        self.history = History(self.directory)
        self.s = Session(self.events.append, self.fake, delay=0, history=self.history)
        self.s.authenticated = True
        self.addCleanup(self.s.reset)

    def fake(self, **params):
        self.calls.append(params)
        return {"headline": "可复核回答", "points": ["下一步"], "provider": "local", "source": "私有引用"}

    def send(self, cmd, **kwargs):
        self.s.handle(dict(cmd=cmd, sid=self.s.sid, **kwargs))

    def wait(self):
        self.s.timer.join(2)
        self.assertEqual(self.events[-1]["event"], "result")

    def test_manual_no_backfill_effort_switch_and_reset(self):
        self.send("start", online=True, model="first", effort="high")
        self.send("turn", text="初版什么时间交付？")
        self.assertFalse(self.s.auto)
        self.assertIsNone(self.s.timer)
        self.send("options", auto=True, online=True, model="second", effort="low", auto_codex=True)
        self.assertIsNone(self.s.timer)
        for text in ("请问这个项目，", "能否", "我们已经知道怎么做了。", "我想知道你是怎么", "预算还在评估。"):
            self.assertFalse(should_nudge(text))
            self.send("turn", text=text)
        self.assertFalse(self.calls)
        self.send("turn", text="确定交付日了吗？")
        self.wait()
        self.assertEqual([c["online"] for c in self.calls], [False, True])
        self.assertEqual((self.calls[-1]["model"], self.calls[-1]["effort"]), ("second", "low"))
        self.send("ask", id=1, action="cue")
        self.wait()
        self.assertEqual(self.events[-1]["focus"], 1)
        self.assertEqual(self.calls[-1]["focus"], "初版什么时间交付？")
        self.send("stop")
        self.send("reset")
        self.send("start")
        self.assertFalse(self.s.auto or self.s.keep or self.s.online or self.s.turns)
        self.assertFalse(self.directory.exists())

    def test_only_finished_answers_are_retained_on_opt_in(self):
        for keep in (False, True):
            self.send("start", keep=keep, goal="私有目标", notes="私有附件")
            self.send("turn", text="何时交付？")
            self.send("ask", action="cue")
            self.wait()
            self.assertFalse(self.directory.exists())
            self.send("stop")
            self.assertEqual(self.directory.exists(), keep)
            if keep:
                key = self.events[-1]["saved"]
                data = self.history.read(key)
                self.assertEqual(len(data["answers"]), 1)
                self.assertEqual(data["answers"][0]["focus"], data["turns"][0]["id"])
                self.assertNotIn("私有", str(data))
                self.assertEqual(len(list(self.directory.iterdir())), 1)
                self.send("delete", id=key)
                self.assertEqual(self.events[-1]["items"], [])

    def test_streamed_material_is_scoped_to_session(self):
        def answer(prompt, **kwargs):
            self.assertIn("ROLLBACK-42", prompt)
            self.assertNotIn("ROLLBACK-99", prompt)
            body = {"headline": "演练编号是 " + code + "，请以清单为准。",
                    "points": ["可出示演练清单"], "source": "ROLLBACK-42"}
            for c in json.dumps(body, ensure_ascii=False):
                kwargs["on_delta"](c)
            return body

        for code in ("ROLLBACK-42", "ROLLBACK-99", "ROLLBACK-420"):
            seen = []
            params = dict(mode="meeting", action="cue", goal="", turns=[], focus="该项目回滚演练的编号是什么？",
                          notes="项目回滚演练编号为 ROLLBACK-42。", cancel=threading.Event(), on_preview=seen.append)
            with patch("engine.coach.complete", side_effect=answer):
                result = suggest(**params, online=True)
            if code == "ROLLBACK-42":
                self.assertEqual(result["provider"], "codex")
                self.assertGreaterEqual(len(seen), 3)
                self.assertEqual(seen[0]["headline"], "演练编号是 ROLLBACK-42，")
                self.assertEqual(seen[-1]["points"], result["points"])
            else:
                self.assertEqual(result["provider"], "local")
                self.assertIn("ROLLBACK-42", result["headline"])
                self.assertNotIn(code, str(result))
                self.assertFalse(seen)

    def test_in_session_opt_in_requires_explicit_command_and_valid_model(self):
        self.s.model_list = [dict(id="swift", efforts=["low"])]
        self.send("start", auto=True)
        self.send("options", auto=True, online=True, model="swift")
        self.assertFalse(self.s.online)
        self.send("enableCodex", model="unavailable", effort="low")
        self.assertFalse(self.s.online)
        self.send("enableCodex", model="swift", effort="low")
        self.assertTrue(self.s.online and self.s.auto_codex)
        self.assertFalse(self.calls)
        self.send("turn", text="周五如何验收？")
        self.wait()
        self.assertEqual([c["online"] for c in self.calls], [False, True])

    def test_disable_auto_cancels_before_delay(self):
        self.s.delay = 5
        self.send("start", online=True, auto=True, auto_codex=True)
        self.send("turn", text="何时交付？")
        old = self.s.timer
        self.send("options", auto=False, online=True)
        old.join(1)
        self.assertFalse(old.is_alive())
        self.assertFalse(self.calls)
