"""B2：仅用合成 PCM、单调时钟和替身模型核对授权依据。"""
import base64
import unittest
from unittest.mock import Mock, patch

from engine import asr
from engine.workspace import Workspace
from tests.test_audio061 import Recognizer, VOICE


# 每块 100 ms。低于能量阈值但不为零，可逐字节检查是否混入解码。
LOW = b"\x32\x00\xce\xff" * 800
LOUD = base64.b64decode(VOICE)


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.w = Workspace(lambda _: None, agent=Mock(), history=Mock(), recognizer=Recognizer)
        self.addCleanup(self.w.close)
        self.now = 100.
        self.w._now = lambda: self.now
        self.trusted = self.w._trusted_interval

    def send(self, cmd, **data):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **data))

    def start(self, source="mic"):
        self.send("start", source=source)
        self.now = 200.

    def pcm(self, end, lane="mic", reliable=True, raw=LOUD):
        self.send("pcm", channel=lane, receivedAt=end, clockReliable=reliable,
                  data=base64.b64encode(raw).decode())

    def test_direct_timed_input_and_invalid_intervals(self):
        self.w.append("me", "合成原话", "mic", span=(98., 99.))
        self.assertTrue(self.w._speech[1].trusted)
        self.w.append("me", "缺少区间", "mic")
        self.assertFalse(self.w._speech[2].trusted)
        for a, b in [(None, 99), (False, 99), (-1, 99), (99, 99), (99, 98),
                     (99, 101), (float("nan"), 99), (99, float("inf"))]:
            self.assertFalse(self.trusted("mic", a, b), (a, b))

    def test_unreliable_before_and_after_eviction_and_speaker_edit(self):
        self.start()
        for i in range(1, 71):
            self.pcm(100 + i / 10, reliable=False)
            if i in (63, 70):
                self.w.asr.heard("mic", f"迟到原话{i}", (100., 100.2))
                self.send("correct", id=self.w.count, speaker="me")
                meta = self.w._speech[self.w.count]
                self.assertTrue(meta.speaker_confirmed)
                self.assertFalse(meta.trusted)
        self.pcm(107.1)
        self.pcm(107.2)
        self.assertTrue(self.trusted("mic", 107., 107.2))

    def test_jitter_between_blocks_but_no_padding_at_either_edge(self):
        self.start()
        for i in range(90):
            self.pcm(101.1 + i / 10 + (i % 2) * .000015)
        self.assertTrue(self.trusted("mic", 101., 110.000015))
        self.assertFalse(self.trusted("mic", 100.999985, 110.))
        self.assertFalse(self.trusted("mic", 101., 110.000030))
        self.pcm(110.102)
        self.assertFalse(self.trusted("mic", 109.9, 110.102))
        self.pcm(110.152)
        self.assertFalse(self.trusted("mic", 110.01, 110.152))  # 时钟回叠 50 ms

    def test_other_lane_gap_and_unverified_frame_cannot_supply_missing_time(self):
        self.start("both")
        self.pcm(101.1)
        self.pcm(101.1, "system", reliable=False)
        self.pcm(101.2, "system")
        self.assertTrue(self.trusted("mic", 101., 101.1))
        self.assertFalse(self.trusted("mic", 101., 101.2))
        self.assertFalse(self.trusted("system", 101., 101.2))
        self.send("gap", channel="mic", receivedAt=101.1)
        self.pcm(101.2)
        self.assertFalse(self.trusted("mic", 101., 101.2))
        self.assertTrue(self.trusted("mic", 101.1, 101.2))

    def test_unstamped_pcm_and_expired_clock_window(self):
        self.start()
        for i in range(1, 521):
            self.pcm(100 + i / 10)
        self.assertFalse(self.trusted("mic", 100., 100.2))
        self.assertTrue(self.trusted("mic", 151., 152.))
        self.send("pcm", channel="mic", data=VOICE)
        self.assertFalse(self.trusted("mic", self.now - .1, self.now))

    def test_decoder_receives_no_audio_outside_reported_span(self):
        self.enterContext(patch.object(asr, "_ensure_model", return_value="synthetic"))
        decode = self.enterContext(patch.object(asr, "_decode", return_value="授权后原话"))
        self.w.recognizer = None
        self.start()
        worker = self.w.asr
        self.addCleanup(worker._worker.join, 2)
        self.addCleanup(worker.close)
        # 入场前的低音、句中停顿、句末静音和不足一帧的尾巴。
        self.pcm(101., raw=LOW)
        self.pcm(101.1)
        self.pcm(101.2, raw=LOW)
        self.pcm(101.3)
        self.pcm(101.41, raw=LOW + LOUD[:320])
        self.send("stop")
        worker._worker.join(2)
        self.assertFalse(worker._worker.is_alive())
        self.assertEqual(decode.call_args.args[0], bytes(3200) + LOUD + LOW + LOUD + bytes(3520))
        self.assertAlmostEqual(self.w.turn_starts[1], 101.)
        self.assertAlmostEqual(self.w.turn_times[1], 101.3)
        self.assertTrue(self.w._speech[1].trusted)

    def test_pause_split_masks_both_halves_and_keeps_voice(self):
        stream = asr._Channel(mask_padding=True)
        stream.received_at = 109.2
        # 11 帧停顿，前段分到 6 帧，后段分到 5 帧。
        before, after = LOUD * 78, LOUD * 11
        first, = stream.feed(before + LOW * 2 + LOW[:640] + after)
        self.assertEqual(first, before + bytes(640 * 6))
        self.assertEqual(stream.flush(), bytes(640 * 5) + after)
