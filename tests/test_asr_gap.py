"""用模拟收帧时钟和解码器验证双路断流，不依赖设备或模型。"""

import threading
import unittest
from unittest.mock import patch

from engine import asr
from tests.test_asr import tone


class ASRGapTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(asr, "monotonic"))
        self.enterContext(patch.object(asr, "_ensure_model", return_value="mock"))
        self.decode = self.enterContext(patch.object(asr, "_decode", return_value="测试语音"))
        self.texts = []
        self.states = []
        self.delivered = threading.Event()

    def start(self, *, timed=True):
        def record(*args):
            self.texts.append(args)
            self.delivered.set()

        self.recognizer = asr.WhisperASR(record, lambda s, _: self.states.append(s), timed=timed)
        self.addCleanup(self.recognizer._worker.join, 3)
        self.addCleanup(self.recognizer.close)
        return self.recognizer

    def feed(self, received, channel, pcm):
        self.clock.return_value = received
        self.recognizer.feed(channel, pcm)

    def drain(self):
        self.recognizer.finish()
        self.recognizer._worker.join(3)
        self.assertFalse(self.recognizer._worker.is_alive())
        self.assertEqual(self.states, ["loading", "ready", "finished"])
        return [call.args[0] for call in self.decode.call_args_list]

    def test_ten_second_gap_keeps_original_voiced_intervals(self):
        self.start()
        before, after = tone() * 2, tone(3000) * 2
        self.feed(.2, "system", before)
        self.feed(10.3, "system", b"")
        self.feed(10.4, "system", after)
        audio = self.drain()
        self.assertEqual([len(pcm) for pcm in audio], [6400, 6400])
        self.assertEqual(audio, [before, after])
        for (channel, _, (start, end)), expected in zip(self.texts, [0, 10.2], strict=True):
            self.assertEqual(channel, "system")
            self.assertAlmostEqual(start, expected)
            self.assertAlmostEqual(end, expected + .2)

    def test_other_channel_neither_masks_gap_nor_gets_cut(self):
        self.start(timed=False)
        self.feed(0, "mic", tone() * 2)
        self.feed(10, "system", tone())
        self.feed(10.1, "mic", tone(3000) * 2)
        self.feed(10.1, "system", tone())
        self.assertEqual(self.drain(), [tone() * 2, tone(3000) * 2, tone() * 2])
        self.assertEqual(self.texts, [("mic", "测试语音"), ("mic", "测试语音"), ("system", "测试语音")])

    def test_manual_cut_delivers_immediately_and_only_flushes_one_channel(self):
        a = self.start()
        self.feed(.1, "mic", tone())
        self.feed(.2, "system", tone() * 2 + b"\x01\x02\x03")
        a.discontinuity("system")
        self.assertTrue(self.delivered.wait(2))
        a.discontinuity("system")
        self.feed(.2, "mic", tone())
        self.feed(.4, "system", tone(3000) * 2)
        a.finish()
        a.discontinuity("system")
        self.feed(.6, "system", tone() * 2)
        self.assertEqual(self.drain(), [tone() * 2 + b"\x01\x02", tone() * 2, tone(3000) * 2])
        self.assertEqual([ch for ch, *_ in self.texts], ["system", "mic", "system"])

    def test_short_fragments_and_partial_frames_cannot_bridge_a_gap(self):
        a = self.start()
        self.feed(.1, "mic", tone() + b"\xff")
        self.feed(10.2, "mic", tone())
        a.discontinuity("mic")
        self.feed(10.4, "mic", tone() * 2)
        self.assertEqual(self.drain(), [tone() * 2])

    def test_large_replay_chunk_with_jitter_and_odd_split_stays_intact(self):
        self.start()
        data = tone() * 22
        self.feed(.2, "system", data[:6401])
        self.feed(2.3, "system", data[6401:])
        self.assertEqual(self.drain(), [data])

    def test_invalid_channel_and_close(self):
        a = self.start()
        with self.assertRaises(ValueError):
            a.discontinuity("other")
        self.feed(.2, "mic", tone() * 2)
        a.close()
        a.discontinuity("mic")
        a.finish()
        a._worker.join(3)
        self.assertFalse(a._worker.is_alive())
        self.decode.assert_not_called()
        self.assertNotIn("finished", self.states)
