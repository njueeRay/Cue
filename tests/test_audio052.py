"""A18 离线回归。python -B -m tests.test_audio052 --bench 比较同一批合成帧。"""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from statistics import median
import sys
import threading
from time import perf_counter_ns
import unittest
from unittest.mock import patch
import weakref

import numpy as np

from engine import asr


def frame(amplitude, dc=0):
    return np.tile(np.array([dc-amplitude, dc+amplitude], dtype="<i2"), 160).tobytes()


class EndpointTests(unittest.TestCase):
    def test_dc_threshold_and_extremes(self):
        rng = np.random.default_rng(52)
        noise = rng.integers(-32768, 32768, size=(450, 320), dtype="<i2")
        edges = b"".join(frame(a, d) for a in (0, 149, 150, 151, 259, 260, 261)
                         for d in (-32000, 0, 32000))
        raw = edges + noise.tobytes()
        levels = np.frombuffer(raw, dtype="<i2").reshape(-1, 320).std(axis=1)
        for limit in (150, 260):
            np.testing.assert_array_equal(asr._voiced_frames(raw, limit), levels >= limit)

    def test_preroll_minimum_and_endpoint(self):
        ch = asr._Channel()
        voice, quiet = frame(150), frame(0, 9000)
        self.assertEqual(list(ch.feed(voice * 8 + quiet * 24)), [None])
        self.assertEqual(list(ch.feed(quiet * 13 + voice * 9 + quiet * 23)), [])
        self.assertEqual(list(ch.feed(quiet)), [quiet * 10 + voice * 9 + quiet * 24])

    def test_large_odd_chunks_are_bounded_and_lossless(self):
        ch = asr._Channel()
        raw = frame(32000) * 1812 + b"\x12\x34\x56"
        out = []
        for part in (raw[:1], raw[1:201], raw[201:]):
            for segment in ch.feed(part):
                self.assertEqual(len(segment), 450 * 640)
                out.append(segment)
            self.assertLess(len(ch.tail), 640)
            self.assertLess(len(ch.audio), 450 * 640)
        out.append(ch.flush())
        self.assertEqual(b"".join(out), raw[:-1])


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.entered = threading.Event()
        self.resume = threading.Event()
        self.enterContext(patch.object(asr, "_ensure_model", side_effect=self.load))
        self.decode = self.enterContext(patch.object(asr, "_decode", return_value="合成测试"))
        self.workers = []
        self.addCleanup(self.cleanup_workers)

    def load(self, *_):
        self.entered.set()
        if not self.resume.wait(4):
            raise TimeoutError
        return "mock"

    def start(self, callback):
        worker = asr.WhisperASR(callback, lambda *_: None)
        self.workers.append(worker)
        return worker

    def cleanup_workers(self):
        for w in self.workers:
            w.close()
        self.resume.set()
        for w in self.workers:
            w._worker.join(2)
            self.assertFalse(w._worker.is_alive())

    def test_cancel_while_other_session_holds_model(self):
        owner = self.start(lambda *_: None)
        self.assertTrue(self.entered.wait(1))
        waiter = self.start(lambda *_: None)
        waiter.close()
        waiter._worker.join(1)
        self.assertFalse(waiter._worker.is_alive())
        self.assertTrue(owner._worker.is_alive())
        self.decode.assert_not_called()

    def test_close_releases_handlers_before_inflight_load_finishes(self):
        def sink(*_):
            pass
        ref = weakref.ref(sink)
        w = self.start(sink)
        self.assertTrue(self.entered.wait(1))
        w._channels["mic"].on_empty = sink
        del sink
        w.close()
        w.close()
        self.assertIsNone(ref())
        self.assertFalse(w._pending or w._channels)

    def test_bounded_overload_and_two_lane_drain(self):
        events = []
        w = self.start(lambda lane, _: events.append(lane))
        self.assertTrue(self.entered.wait(1))
        for n in range(10):
            w.feed("system", frame(400+n) * 10)
            w.flush()
            self.assertLessEqual(len(w._pending), 3)
        self.assertEqual(w._dropped, 7)
        for lane in ("system", "mic"):
            w.feed(lane, frame(500) * 10)
        w.finish()
        w.finish()
        self.assertEqual(len(w._pending), 5)
        self.resume.set()
        w._worker.join(2)
        self.assertFalse(w._worker.is_alive())
        self.assertEqual(events, ["system"] * 3 + ["mic", "system"])
        self.assertFalse(w._pending or w._channels)


def benchmark():
    """只计分帧、VAD 和切句。生成、导入和逐段校验均在计时区间外。"""
    path = Path(__file__).resolve().parents[1] / "build/before-052/engine/asr.py"
    spec = spec_from_file_location("baseline_asr", path)
    old = module_from_spec(spec)
    spec.loader.exec_module(old)
    rng = np.random.default_rng(52)
    track = []
    for i in range(600):
        for lane in range(2):
            # 覆盖长句硬切、静音、短句、直流偏移和双路重叠。
            active = i < 110 or (i + 9 * lane) % 31 < 21
            pcm = (rng.integers(-4000, 4001, size=1600, dtype="<i2").tobytes()
                   if active else frame(0, 400) * 5)
            track.append((lane, (i+1)/10, pcm))

    def replay(module):
        lanes = [module._Channel(), module._Channel()]
        out = []
        for lane, at, pcm in track:
            ch = lanes[lane]
            ch.received_at = at
            for cut in ch.feed(pcm):
                out.append((lane, ch.interval, cut))
        for lane, ch in enumerate(lanes):
            tail = ch.flush()
            out.append((lane, ch.interval, tail))
        return out

    expected = replay(old)
    if replay(asr) != expected:
        raise AssertionError("合成音轨的切句、时间戳或字节有差异")
    measures = {old: [], asr: []}
    for i in range(9):
        for module in ((old, asr) if i % 2 == 0 else (asr, old)):
            start = perf_counter_ns()
            actual = replay(module)
            measures[module].append((perf_counter_ns() - start) / 1e6)
            if actual != expected:
                raise AssertionError("重复回放不一致")
            del actual
    for module, values in measures.items():
        print(module.__name__, "ms", [round(t, 3) for t in values], "median", round(median(values), 3))
    print("双路各 60 秒，逐字节及时间戳一致，非空片段", sum(bool(x[2]) for x in expected))


if __name__ == "__main__":
    if sys.argv[1:] == ["--bench"]:
        benchmark()
    else:
        unittest.main()
