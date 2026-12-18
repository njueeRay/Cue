import json
import math
import unittest

import numpy as np

from scripts import aec09 as exp
from scripts.aec09_report import measure


class AEC09(unittest.TestCase):
    def test_critical(self):
        row = dict(near="我不同意，周五发第二版。", neg="不同意", digit="二",
                   tail_ms=2000, onset_ms=200, dsp_ms=4, blocks=40,
                   events=[dict(lane="mic", span=[100.2,102], text="我们同意周五发第2版。",
                                ready_ms=2500, decode_ms=50)])
        measure(row)
        self.assertTrue(row["lost_neg"])
        self.assertFalse(row["lost_digit"])
        self.assertEqual((row["chars"], row["errors"]), (10,1))
        self.assertEqual(row["latency_ms"], 550.1)
        row["events"][0]["text"] = "第20版"
        measure(row)
        self.assertTrue(row["lost_digit"])
        row["events"].clear()
        measure(row)
        self.assertIsNone(row["latency_ms"])
        self.assertEqual(row["errors"], row["chars"])

    def test_frame_boundary(self):
        with self.assertRaises(ValueError):
            exp.cancel(None, np.zeros(320, "<i2"), np.zeros(319, "<i2"), None)

    @unittest.skipUnless(exp.LIB.exists(), "需项目缓存 SpeexDSP")
    def test_reset(self):
        rng = np.random.default_rng(9)
        ref = rng.integers(-5000,5000,32000,dtype="<i2")
        mic = np.roll(ref,320)
        lib = exp.library()
        out = exp.cancel(lib, mic, ref, 16000)
        self.assertFalse(np.array_equal(out,mic))
        np.testing.assert_array_equal(out[16000:], exp.cancel(lib,mic[16000:],ref[16000:],None))

    @unittest.skipUnless((exp.OUT/"rows.json").exists(), "先运行合成实验")
    def test_evidence(self):
        rows = json.loads((exp.OUT/"rows.json").read_text())
        self.assertEqual(len(rows),60)
        for a,b in zip(rows[::2],rows[1::2]):
            self.assertEqual({a["arm"],b["arm"]},{"A","B"})
            for key in ("ref_sha","mic_sha","mode","profile","index"):
                self.assertEqual(a[key],b[key])
            for row in (a,b):
                if row["mode"] == "双讲":
                    self.assertGreater(row["overlap_ms"],0)
                self.assertEqual(row["chars"],sum(c.isalnum() for c in row["near"]))
                copy = row.copy()
                measure(copy)
                self.assertEqual(row, copy)
        report = (exp.OUT/"summary.md").read_text()
        for arm in "AB":
            for label in ("全部","双讲合计"):
                sub = [r for r in rows if r["arm"] == arm and
                       (label == "全部" or r["mode"] == "双讲")]
                times = sorted(r["latency_ms"] for r in sub if r["latency_ms"] is not None)
                line = next(s for s in report.splitlines() if s.startswith(f"|{label}|{arm}|"))
                cer = sum(r["errors"] for r in sub)/sum(r["chars"] for r in sub)
                self.assertIn(f"|{cer:.2%}|",line)
                self.assertIn(" / ".join(str(times[math.ceil(len(times)*p)-1])
                                         for p in (.5,.95)),line)
