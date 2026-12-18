"""只用合成 PCM 和替身，检查 9 秒附近断句、时间戳与双路排空。"""
import unittest
from unittest.mock import patch

from engine import asr
from tests.test_asr import tone


FRAME = 640
A, B = tone()[:FRAME], tone(4000)[:FRAME]
ZERO = bytes(FRAME)


def replay(pcm, chunk=3200):
    stream = asr._Channel()
    for start in range(0, len(pcm), chunk):
        block = pcm[start:start + chunk]
        stream.received_at = 100 + (start + len(block)) / 32000
        for cut in stream.feed(block):
            if cut:
                yield cut, stream.interval
    cut = stream.flush()
    if cut:
        yield cut, stream.interval


class EndpointTests(unittest.TestCase):
    def test_unaligned_end_does_not_include_next_partial_frame(self):
        for size in (1, 2, 318, 639):
            with self.subTest(size=size):
                [(cut, span)] = replay(A * 10 + ZERO[:size], 1153)
                self.assertEqual(cut, A * 10 + ZERO[:size // 2 * 2])
                self.assertAlmostEqual(span[0], 100)
                self.assertAlmostEqual(span[1], 100.2)

    def test_last_word_over_cap_uses_pause_without_skipping_or_repeating_pcm(self):
        # 跨过上限后仅余 20~160 ms，硬切会把这段误作独立短音丢掉。
        for excess in (1, 4, 8, 9, 40):
            pcm = A * 390 + ZERO * 12 + B * (48 + excess)
            for chunk in (3200, 977, len(pcm)):
                with self.subTest(excess=excess, chunk=chunk):
                    result = list(replay(pcm, chunk))
                    self.assertEqual(len(result), 2)
                    (one, first), (two, second) = result
                    self.assertTrue(one.startswith(A * 390))
                    self.assertTrue(two.endswith(B * (48 + excess)))
                    self.assertTrue(one + two == pcm)
                    self.assertLessEqual(max(len(one), len(two)), 450 * FRAME)
                    self.assertAlmostEqual(first[0], 100)
                    self.assertAlmostEqual(first[1], 107.8)
                    self.assertAlmostEqual(second[0], 108.04)
                    self.assertAlmostEqual(second[1], 109 + excess * .02)

    def test_latest_pause_must_leave_enough_voiced_frames(self):
        for mid in (35, 40):
            # 最后一次停顿后到硬切点分别有 11、6 帧，后者应回退至前一次停顿。
            pcm = A * 380 + ZERO * 12 + B * mid + ZERO * 12 + A * (50 - mid)
            (one, first), (two, second) = replay(pcm)
            self.assertTrue(one + two == pcm)
            self.assertAlmostEqual(first[1], 108.54 if mid == 35 else 107.6)
            self.assertAlmostEqual(second[0], first[1] + .24)
            self.assertAlmostEqual(second[1], 109.08)

    def test_shorter_phrase_and_natural_end_still_one_cut(self):
        for voiced in (9, 47):
            pcm = A * 390 + ZERO * 12 + B * voiced
            [(cut, span)] = replay(pcm + ZERO * 25)
            self.assertTrue(cut.startswith(pcm))
            self.assertAlmostEqual(span[1], 100 + len(pcm) / 32000)

    def test_hard_limit_if_no_safe_pause_or_too_little_voice_resumed(self):
        for pcm in (A * 450, A * 332 + ZERO * 15 + A * 103, A * 380 + ZERO * 5 + B * 65,
                    A * 430 + ZERO * 12 + B * 8):
            [(cut, span)] = replay(pcm)
            self.assertTrue(cut == pcm)
            self.assertAlmostEqual(span[1], 109)

    def test_cut_keeps_arrival_times_with_jitter_then_resets_on_gap(self):
        s = asr._Channel()
        s.received_at = 40
        self.assertFalse(list(s.feed(A * 390 + ZERO * 12)))
        s.received_at = 41.2
        [first] = s.feed(B * 49)
        self.assertTrue(first.startswith(A * 390))
        self.assertAlmostEqual(s.interval[1], 39.76)
        self.assertAlmostEqual(s.onset, 40.22)
        self.assertAlmostEqual(s.offset, 41.2)
        s.received_at = 52
        [tail, whole] = s.feed(A * 450)
        self.assertTrue(first + tail == A * 390 + ZERO * 12 + B * 49)
        self.assertTrue(whole == A * 450)
        self.assertAlmostEqual(s.interval[0], 43)
        self.assertAlmostEqual(s.interval[1], 52)

    def test_many_endpoints_preserve_samples_and_monotonic_spans(self):
        # 轮流遇到可前移的硬切、普通静音和恰好 9 秒的无停顿输入。
        pcm = ((A * 390 + ZERO * 12 + B * 52 + ZERO * 24 +
                B * 19 + ZERO * 24 + A * 450) * 10)
        for chunk in (3200, 3001, len(pcm)):
            with self.subTest(chunk=chunk):
                turns = list(replay(pcm, chunk))
                self.assertEqual(len(turns), 40)
                self.assertTrue(b"".join(p for p, _ in turns) == pcm)
                last = 100
                for audio, (start, end) in turns:
                    self.assertLessEqual(len(audio), 450 * FRAME)
                    self.assertGreaterEqual(start + 1e-8, last)
                    self.assertGreater(end, start)
                    last = end
                self.assertAlmostEqual(last, 100 + len(pcm) / 32000)

    def test_both_lanes_keep_queued_intervals_when_finishing(self):
        events, states = [], []
        with patch.object(asr, "_ensure_model", return_value="mock"), \
                patch.object(asr, "_decode", return_value="原始输出。") as decode:
            worker = asr.WhisperASR(lambda *args: events.append(args),
                                    lambda state, _: states.append(state), timed=True)
            self.addCleanup(worker.close)
            worker._channels["mic"].received_at = 49
            worker.feed("mic", A * 20)
            worker._channels["system"].received_at = 50
            system = A * 390 + ZERO * 12 + B * 52
            worker.feed("system", system)
            worker.finish()
            worker._worker.join(3)
            self.assertFalse(worker._worker.is_alive())
        self.assertEqual(states, ["loading", "ready", "finished"])
        self.assertEqual([a for a, _, _ in events], ["system", "mic", "system"])
        self.assertEqual([t for _, t, _ in events], ["原始输出。"] * 3)
        self.assertAlmostEqual(events[0][2][1], 48.72)
        self.assertAlmostEqual(events[1][2][1], 49)
        self.assertAlmostEqual(events[2][2][1], 50)
        before, mic, after = [call.args[0] for call in decode.call_args_list]
        self.assertTrue(before + after == system and mic == A * 20)
