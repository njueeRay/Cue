"""双路归属与识别器生命周期。内存模拟收帧、解码和保存，不启动设备或模型。"""
import base64
import threading
import unittest
from unittest.mock import Mock, patch

from engine import asr
from engine.conversation import Conversation
from tests.test_asr import tone


PROMISE = "我答应周五交付"
SILENCE = base64.b64encode(bytes(640)).decode()


class Speech:
    def __init__(self, heard, status, language):
        self.heard, self.status = heard, status
        self.discontinuity = Mock()
        self.feed = Mock()
        self.flush = Mock()
        self.close = Mock()
        self.finish = Mock(side_effect=lambda: status("finished", ""))


class DropoutTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("engine.session.time")).monotonic
        self.clock.return_value = 100.0
        self.events = []
        self.s = Conversation(self.events.append, recognizer=Speech, history=Mock(), warm=False)
        self.addCleanup(self.s.reset)
        self.send("start", source="both")
        self.speech = self.s.asr

    def send(self, cmd, **data):
        self.s.handle(dict(cmd=cmd, sid=self.s.sid, **data))

    def gap(self, at=110, dropped=False):
        self.clock.return_value = at
        self.send("gap", channel="system", dropped=dropped)

    def recover(self, at=120):
        self.clock.return_value = at
        self.send("pcm", channel="system", data=SILENCE)

    def speakers(self):
        return [t["speaker"] for t in self.s.turns]

    def test_ended_until_pcm_and_no_automatic_answer_from_room(self):
        self.send("options", auto=True)
        self.gap()
        self.speech.discontinuity.assert_called_once_with("system")
        self.send("flush")
        self.send("pcm", channel="mic", data=SILENCE)
        self.send("pcm", channel="system", data="")
        self.speech.heard("system", "早先的发言", (104, 108))
        self.speech.heard("mic", PROMISE)
        self.speech.heard("mic", "周五能交吗？")
        self.assertEqual(self.s.turns[-2]["text"], PROMISE)
        self.assertEqual(self.speakers(), ["other", "room", "room"])
        self.assertFalse(any(e["event"] == "pending" for e in self.events))
        self.recover()
        self.speech.heard("mic", "我来")
        self.assertEqual(self.speakers()[-1], "me")
        self.send("stop")
        self.assertEqual(self.events[-1]["asr_issues"], 0)
        self.send("chat", text="我刚才承诺了什么？")
        self.s.chat_thread.join(2)
        recap = self.events[-1]
        self.assertEqual(recap["event"], "chatResult")
        self.assertIn(f"现场混合声「{PROMISE}」", recap["text"])
        self.assertNotIn(f"我方「{PROMISE}」", recap["text"])

    def test_delayed_spans_across_reconnects_and_exact_boundaries(self):
        self.gap(dropped=True)
        self.gap(115)  # 重复通知不能覆盖最初的断点
        self.recover()
        self.gap(130)
        self.recover(140)
        self.clock.return_value = 150
        for i, span in enumerate([(109, 110), (109, 111), (111, 112), (119, 121),
                                  (120, 125), (129, 141), (140, 142)]):
            self.speech.heard("mic", f"第{i}句", span)
        self.assertEqual(self.speakers(), ["me", "room", "room", "room", "me", "room", "me"])
        self.assertEqual([e["end"] for e in self.events if e["event"] == "turn"],
                         [110, 111, 112, 121, 125, 141, 142])
        self.send("stop")
        self.assertEqual(self.events[-1]["asr_issues"], 1)

    def test_deferred_mic_and_late_decode_keep_original_attribution(self):
        self.clock.return_value = 109
        self.speech.heard("mic", "我先核对一下范围", (105, 108))
        self.gap()
        self.clock.return_value = 115
        self.speech.heard("mic", PROMISE, (111, 114))
        self.assertEqual(len(self.s.deferred_mic), 2)
        self.recover()
        self.speech.heard("mic", "我答应周四交付", [115, 119])
        self.speech.heard("system", "恢复后的第一句话", (121, 123))
        self.assertFalse(self.s.deferred_mic)
        self.assertEqual(self.speakers(), ["me", "room", "room", "other"])
        self.assertEqual(self.s.turns[1]["text"], PROMISE)

    def test_pause_drains_and_resume_isolates_callbacks(self):
        self.gap()
        self.clock.return_value = 115
        self.speech.heard("mic", PROMISE, (111, 114))
        sid = self.s.sid
        self.send("pause")
        self.assertEqual(self.speakers(), ["room"])
        self.assertTrue(self.events[-1]["paused"])
        self.speech.close.assert_called_once()
        self.assertFalse(self.s.deferred_mic)
        self.send("resume")
        self.speech.heard("mic", "迟到的旧句")
        self.speech.status("error", "旧识别器")
        self.s.handle(dict(cmd="gap", sid=sid, channel="system", dropped=True))
        self.send("gap", channel="mic", dropped=False)
        self.s.asr.heard("mic", "新的话")
        self.assertEqual(self.speakers(), ["room", "me"])
        self.assertEqual(self.s.asr_issues, 0)

    def test_real_asr_queue_decodes_gap_audio_after_recovery(self):
        # 真实分帧、断句、后台队列和停采。只替换模型与时钟。
        self.send("stop")
        decoding, release = threading.Event(), threading.Event()

        def decode(*args):
            decoding.set()
            if not release.wait(3):
                raise TimeoutError
            return PROMISE

        self.enterContext(patch.object(asr, "monotonic", self.clock))
        self.enterContext(patch.object(asr, "_ensure_model", return_value="mock"))
        self.enterContext(patch.object(asr, "_decode", side_effect=decode))
        self.s.recognizer = None
        self.send("start", source="both", keep=True)
        worker = self.s.asr._worker
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.s.asr.close)
        self.addCleanup(release.set)
        data = base64.b64encode(tone() * 2).decode()
        self.gap()
        self.clock.return_value = 111
        self.send("pcm", channel="mic", data=data)
        self.send("flush")
        self.assertTrue(decoding.wait(2))
        self.recover()
        self.clock.return_value = 121
        self.send("pcm", channel="mic", data=data)
        self.send("stop")
        release.set()
        worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.speakers(), ["room", "me"])
        self.assertEqual(self.s.turn_times, {1: 111, 2: 121})
        saved = self.s.history.save.call_args.args[1]
        self.assertEqual([t["speaker"] for t in saved], ["room", "me"])
        self.assertEqual(self.events[-1]["event"], "stopped")
        self.assertIsNone(self.s.asr)

    def test_error_during_capture_closes_once_and_rejects_late_audio(self):
        self.gap()
        self.speech.heard("mic", PROMISE, (110, 111))
        self.speech.status("error", "识别失败")
        self.speech.status("ready", "迟到的就绪")
        self.speech.heard("mic", "迟到结果")
        self.send("turn", text="手动补录", speaker="me")
        self.send("stop")
        self.assertEqual(self.speakers(), ["room", "me"])
        self.assertEqual(self.events[-1]["asr_issues"], 1)
        self.speech.close.assert_called_once()
        self.assertIsNone(self.s.asr)

    def test_finish_and_close_exceptions_do_not_stall_or_double_stop(self):
        self.speech.finish.side_effect = RuntimeError("finish")
        self.speech.close.side_effect = RuntimeError("close")
        self.send("stop")
        self.speech.status("finished", "")
        self.s.finish(self.s.sid, timeout=True)
        self.assertFalse(self.s.draining)
        self.assertIsNone(self.s.drain_timer)
        self.assertIsNone(self.s.asr)
        self.assertEqual([e["event"] for e in self.events].count("stopped"), 1)
        self.assertEqual(self.events[-1]["asr_issues"], 2)

    def test_timeout_keeps_pending_mic_and_ignores_late_finish(self):
        self.gap()
        self.clock.return_value = 115
        self.speech.heard("mic", PROMISE, (111, 114))
        self.speech.finish.side_effect = None
        self.send("stop")
        self.assertTrue(self.s.draining)
        self.s.finish(self.s.sid, timeout=True)
        self.speech.status("finished", "")
        self.speech.heard("mic", "迟到结果")
        self.assertEqual(self.speakers(), ["room"])
        self.speech.close.assert_called_once()
        self.assertIsNone(self.s.drain_timer)
        self.assertTrue(self.events[-1]["timeout"])
        self.assertEqual([e["event"] for e in self.events].count("stopped"), 1)

    def test_unexpected_finish_reports_error_but_keeps_text_usable(self):
        self.speech.status("finished", "")
        self.assertEqual(self.events[-1]["state"], "error")
        self.speech.close.assert_called_once()
        self.send("turn", text="手动补录", speaker="me")
        self.assertEqual(self.speakers(), ["me"])

    def test_feed_failure_cannot_signal_recovery(self):
        self.gap()
        self.speech.heard("mic", PROMISE, (110, 111))
        self.speech.feed.side_effect = RuntimeError("feed")
        self.recover()
        self.assertEqual(self.speakers(), ["room"])
        self.speech.close.assert_called_once()
        self.assertIsNone(self.s.asr)
        self.assertFalse(self.s.deferred_mic)
        self.assertEqual(self.s.asr_issues, 1)

    def test_sync_startup_error_cannot_leave_a_live_recognizer(self):
        self.send("stop")
        instance = Mock()

        def failed(heard, status, language):
            status("error", "加载失败")
            return instance

        self.s.recognizer = failed
        self.send("start", source="both")
        self.assertIsNone(self.s.asr)
        self.send("stop")
        instance.close.assert_called_once()
        self.assertEqual(self.events[-1]["asr_issues"], 1)
