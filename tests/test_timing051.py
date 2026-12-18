"""按键时序回归。仅合成帧、内存会话及替身解码器。"""
import base64
import time
import unittest
from unittest.mock import Mock, patch

from engine import asr
from engine.workspace import Workspace
from tests.test_workspace05 import Agent, Speech


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.agent = Agent()
        self.w = Workspace(self.events.append, agent=self.agent, history=Mock(), recognizer=Speech)
        self.addCleanup(self.w.close)

    def send(self, cmd, **kw):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **kw))

    def pcm(self, at, frames=10):
        data = base64.b64encode(b"\x00\x10\x00\xf0" * (160 * frames)).decode()
        self.send("pcm", channel="system", data=data, receivedAt=at)

    def wait(self, event):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            for row in reversed(self.events):
                if row["event"] == event:
                    return row
            time.sleep(.002)
        self.fail(event)

    def test_delayed_hotkey_excludes_later_turn_and_context(self):
        self.send("start", source="text")
        self.send("turn", text="按键前")
        pressed = time.monotonic()
        self.send("turn", text="下一题")
        self.send("ask", action="latest", pressedAt=pressed)
        self.assertEqual(self.wait("result")["focus"], 1)
        self.assertEqual(self.wait("pending")["pressed"], pressed)
        self.assertEqual([t["text"] for t in self.agent.cues[0]["turns"]], ["按键前"])
        self.assertEqual(self.w.queued, 2)

    def test_delayed_hotkey_freezes_audio_position(self):
        self.send("start", source="system")
        first = time.monotonic()
        self.pcm(first)
        pressed = time.monotonic()
        time.sleep(.001)
        later = time.monotonic()
        self.pcm(later)
        self.send("ask", action="latest", pressedAt=pressed)
        self.assertEqual((self.w._tail.position, self.w._tail.end), (1, first))
        self.w.asr.heard("system", "下一题", (first, later))
        self.assertFalse(self.agent.cues)
        self.w.asr.heard("system", "本题", (first-.1, first))
        self.assertEqual(self.wait("result")["focus"], 2)
        self.assertEqual(self.wait("pending")["position"], 1)
        self.assertEqual([t["text"] for t in self.agent.cues[0]["turns"]], ["本题"])

    def test_invalid_press_never_selects_current_question(self):
        self.send("start", source="text")
        self.send("turn", text="下一题")
        for at in (True, "bad", float("nan"), time.monotonic()+10, self.w._capture_start-1):
            self.send("ask", action="latest", pressedAt=at)
        self.assertFalse(self.agent.cues or self.w.cue_busy)
        self.assertFalse(any(m["event"] == "pending" for m in self.events))

    def test_expired_tail_does_not_restart_on_same_audio(self):
        self.send("start", source="system")
        self.w.asr.heard("system", "旧题")
        self.pcm(time.monotonic())
        pressed = time.monotonic()
        self.w.TAIL_TIMEOUT = .01
        time.sleep(.02)
        self.send("ask", action="latest", pressedAt=pressed)
        self.send("ask", action="latest")
        self.assertEqual(sum(e["event"] == "failed" for e in self.events), 2)
        self.assertFalse(self.w.cue_busy or self.w._tail or self.agent.cues)
        self.w.asr.flush.assert_not_called()

    def start_decoder(self):
        self.enterContext(patch.object(asr, "_ensure_model", return_value="mock"))
        self.enterContext(patch.object(asr, "_decode", return_value=""))
        self.w.recognizer = None
        self.send("start", source="system")
        self.addCleanup(self.w.asr._worker.join, 1)
        self.addCleanup(self.w.asr.close)
        self.send("turn", text="旧题")

    def test_empty_decode_finishes_without_reusing_previous_question(self):
        self.start_decoder()
        at = time.monotonic()
        self.pcm(at)
        self.assertEqual(self.w._audio_end["system"], at)
        self.send("ask", action="latest", pressedAt=time.monotonic())
        self.wait("failed")
        self.assertFalse(self.w.cue_busy or self.w._tail or self.agent.cues)
        self.send("turn", text="补录本题")
        self.send("ask", action="latest")
        self.assertEqual(self.wait("result")["focus"], 2)

    def test_short_fragment_has_no_decoder_job(self):
        self.start_decoder()
        self.pcm(time.monotonic(), 2)
        self.send("ask", action="latest")
        self.assertFalse(self.w.cue_busy or self.w._tail or self.agent.cues)
        self.assertEqual(self.wait("failed")["focus"], 0)
        asr._decode.assert_not_called()
