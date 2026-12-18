"""Cue 0.6.1 双轨回归。合成 PCM、替身解码及内存会话。"""
import base64
from collections import deque
import threading
import unittest
from unittest.mock import Mock, patch

from engine import asr
from engine.capture import without_playback
from engine.workspace import Workspace


SILENT = base64.b64encode(bytes(3200)).decode()
VOICE = base64.b64encode(b"\x00\x10\x00\xf0" * 800).decode()
QUESTION = "请确认所有验收步骤"
OTHER = "客户已经确认交付范围"


class Recognizer:
    def __init__(self, heard, status, language):
        self.heard, self.status = heard, status
        self.feed = Mock()
        self.close = Mock()
        self.discontinuity = Mock()

    def finish(self):
        self.status("finished", "")


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.done = threading.Event()
        self.now = 100.
        self.ws = Workspace(self.emit, recognizer=Recognizer, history=Mock(), agent=Mock())
        self.ws._now = lambda: self.now
        self.addCleanup(self.ws.close)

    def emit(self, event):
        self.events.append(event)
        if event["event"] == "stopped":
            self.done.set()

    def send(self, cmd, **fields):
        self.ws.handle(dict(cmd=cmd, sid=self.ws.sid, **fields))

    def start(self, **fields):
        self.done.clear()
        self.send("start", source="both", **fields)
        return self.ws.asr

    def stop(self, cmd="stop"):
        self.send(cmd)
        self.assertTrue(self.done.wait(2))
        self.assertFalse(self.ws.deferred_mic or self.ws.draining)
        self.assertIsNone(self.ws.asr)

    def pcm(self, channel, at, data=SILENT):
        self.send("pcm", channel=channel, receivedAt=at, data=data)

    def rows(self):
        return [(t["speaker"], t["text"]) for t in self.ws.ordered(self.ws.turns)]

    def test_mic_first_unrelated_neighbour_cannot_release_echo(self):
        lane = self.start()
        lane.heard("system", "前一句", (100, 100.6))
        lane.heard("mic", QUESTION, (100.7, 102.2))
        lane.heard("system", QUESTION, (100.68, 102.19))
        self.stop()
        self.assertEqual(self.rows(), [("other", "前一句"), ("other", QUESTION)])

    def test_interleaved_endpoints_do_not_flush_ambiguous_mic(self):
        lane = self.start()
        lane.heard("mic", QUESTION, (101, 103))
        lane.heard("system", OTHER, (102, 103.4))
        lane.heard("system", QUESTION, (101, 103))
        self.stop()
        self.assertEqual(self.rows(), [("other", QUESTION), ("other", OTHER)])

    def test_overlap_reply_and_later_repeat_survive_pause(self):
        lane = self.start()
        lane.heard("mic", QUESTION + "，好", (101, 103.3))
        lane.heard("system", QUESTION, (101, 103))
        lane.heard("mic", OTHER, (102, 104))
        lane.heard("mic", QUESTION, (104, 106))
        self.stop("pause")
        old = self.ws.sid
        self.send("resume")
        self.assertNotEqual(old, self.ws.sid)
        lane.heard("mic", "迟到旧音", (107, 108))
        lane.status("error", "迟到错误")
        self.done.clear()
        self.stop()
        self.assertEqual(self.rows(), [("other", QUESTION), ("me", "好"),
                                       ("me", OTHER), ("me", QUESTION)])
        self.assertEqual(self.ws.asr_issues, 0)

    def test_negation_and_magnitude_are_not_echo(self):
        for original, mic, end in (
            ("We can deliver by Friday", "We can't deliver by Friday", 3),
            ("We think we can", "We think we can't.", 3.4),
            ("We should approve the project", "We shouldn’t approve the project", 3),
            ("本季度预计收入十五万", "本季度预计收入十五万亿", 3.4),
            ("本季度预计收入15", "本季度预计收入15万", 3.4),
            ("本季度预计收入15", "本季度预计收入15.5万", 3.4),
            ("本季度预计收入15", "本季度预计收入15-18万", 3.4),
            ("请把订单总量调整为15", "请把订单总量调整为15%，好的", 3.4),
        ):
            with self.subTest(mic=mic):
                self.assertEqual(without_playback((mic, (1, end)), (original, (1, 3))), mic)

    def test_reply_after_percentage_preserves_short_reply(self):
        text = "请把订单总量调整为15%"
        self.assertEqual(without_playback((text + "，行", (1, 3.4)), (text, (1, 3))), "行")

    def test_gap_and_recovery_use_capture_clock_despite_queue_delay(self):
        lane = self.start()
        self.now = 120
        self.pcm("system", 109.9)
        self.send("gap", channel="system", receivedAt=110., dropped=True)
        self.send("gap", channel="system", receivedAt=110.5)
        self.pcm("system", 113)
        for i, span in enumerate(((109, 110), (110, 111), (112, 113.2), (113, 114))):
            lane.heard("mic", f"第{i}句", span)
        self.stop()
        self.assertEqual([s for s, _ in self.rows()], ["me", "room", "room", "me"])
        self.assertEqual(self.events[-1]["asr_issues"], 1)

    def test_stale_pcm_cannot_clear_newer_gap(self):
        lane = self.start()
        self.now = 120
        self.pcm("system", 109.9)
        self.send("gap", channel="system", receivedAt=110)
        self.pcm("system", 109.8)
        self.assertTrue(self.ws._system_missing())
        self.pcm("system", 111)
        self.assertFalse(self.ws._system_missing())
        self.send("gap", channel="system", receivedAt=110.5)
        self.assertFalse(self.ws._system_missing())
        self.pcm("system", 110.9)
        self.assertEqual(lane.feed.call_count, 2)

    def test_short_utterance_before_first_system_block_and_normal_mic_lead(self):
        lane = self.start()
        self.now = 120
        self.pcm("mic", 101.1, VOICE)
        self.pcm("mic", 101.2, VOICE)
        lane.heard("mic", "会前", (101, 101.2))
        self.stop("pause")
        self.done.clear()
        self.send("resume")
        self.now = 123
        self.pcm("mic", 122.1, VOICE)
        self.pcm("system", 122.11)
        self.pcm("mic", 122.2, VOICE)
        self.pcm("system", 122.21)
        self.ws.asr.heard("mic", "同时", (122, 122.2))
        self.stop()
        self.assertEqual(self.rows(), [("room", "会前"), ("me", "同时")])

    def test_startup_and_unannounced_stall_are_not_personal_speech(self):
        lane = self.start()
        self.now = 120
        for i in range(14):
            self.pcm("mic", 100.1 + i/10, VOICE)
        lane.heard("mic", "启动中", (100.1, 101.2))
        for i in range(14):
            self.pcm("system", 102 + i/10)
            self.pcm("mic", 102 + i/10, VOICE)
        lane.heard("mic", "正常静音", (102.2, 103))
        self.pcm("mic", 105, VOICE)
        self.pcm("system", 106)
        lane.heard("mic", "断流", (103.5, 104))
        self.stop()
        self.assertEqual(self.rows(), [("room", "启动中"), ("me", "正常静音"), ("room", "断流")])

    def test_bad_block_splits_only_affected_lane(self):
        lane = self.start()
        self.now = 120
        self.pcm("system", 110)
        for i, data in enumerate((None, [], "!", "AQ==")):
            self.pcm("system", 111 + i, data)
        self.assertTrue(self.ws._system_missing())
        self.assertEqual(lane.feed.call_count, 1)
        self.assertEqual(self.ws._position, 1)
        self.pcm("mic", 115, VOICE)
        self.pcm("system", 116)
        lane.heard("mic", "现场", (112, 115))
        self.stop()
        self.assertEqual(self.rows(), [("room", "现场")])
        self.assertEqual(self.events[-1]["asr_issues"], 4)

    def test_burst_has_bounded_waiters_and_no_tail_loss(self):
        lane = self.start()
        with self.ws.lock:
            for i in range(64):
                lane.heard("mic", f"本人的现场回答编号{i}", (100+i, 101+i))
            self.assertLessEqual(len(self.ws.deferred_mic), 6)
        self.stop()
        self.assertEqual(self.ws.count, 64)
        self.assertEqual(sum(e["event"] == "stopped" for e in self.events), 1)

    def test_saved_segments_release_expired_times_and_keep_unsaved_order(self):
        self.ws.turns = deque(maxlen=8)
        self.ws.history.save.return_value = "saved"
        for _ in range(3):
            lane = self.start(keep=True)
            for i in reversed(range(25)):
                lane.heard("system", f"句子{i}", (100+i, 101+i))
            self.stop()
            saved = self.ws.history.save.call_args.args[1]
            self.assertEqual([row["text"] for row in saved], [f"句子{i}" for i in range(25)])
        self.start(keep=False)
        self.assertEqual(len(self.ws.turn_times), 8)
        self.assertEqual(len(self.rows()), 8)

    def test_worker_drain_does_not_turn_silence_into_speech(self):
        self.enterContext(patch.object(asr, "_ensure_model", return_value="stub"))
        decode = self.enterContext(patch.object(asr, "_decode", return_value=QUESTION))
        self.ws.recognizer = None
        lane = self.start()
        self.addCleanup(lane._worker.join, 2)
        self.addCleanup(lane.close)
        self.now = 120
        for i in range(60):
            for channel in ("mic", "system"):
                self.pcm(channel, 100.1+i/10, SILENT if i < 55 else VOICE)
        self.stop()
        lane._worker.join(2)
        self.assertFalse(lane._worker.is_alive())
        self.assertEqual(decode.call_count, 2)
        self.assertEqual(self.rows(), [("other", QUESTION)])
        self.assertEqual(sum(e["event"] == "echo" for e in self.events), 1)
        self.assertFalse(lane._channels or lane._pending)
