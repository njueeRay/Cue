"""C3 实验隔离、评分和停止回归。补充探针不改盲集，不进分母。"""
from collections import Counter
import unittest
from unittest.mock import Mock

from scripts import auto08


class ScoringTest(unittest.TestCase):
    def test_rejects_changed_labels_before_replay(self):
        with self.assertRaises(ValueError):
            auto08.load_blind(Mock(read_bytes=lambda: b'{"cases":[]}'))

    def test_wrong_question_is_both_extra_and_miss(self):
        case = dict(id="synthetic", scene="评分测试", controls=[], target=2,
                    turns=[dict(id=1, start=0, end=300, at=400),
                           dict(id=2, start=400, end=900, at=950)])
        first = dict(event="pending", serial=1, focus=1, at=400, automatic=True)
        wrong = auto08.score(case, [first])
        self.assertTrue(wrong["miss"])
        self.assertEqual(wrong["extra"], [1])
        self.assertIn("发起压话", wrong["interrupts"])
        self.assertIn("未说完抢答", wrong["interrupts"])
        manual = dict(first, serial=2, focus=2, at=950, automatic=False)
        self.assertTrue(auto08.score(case, [manual])["miss"])
        right = dict(manual, automatic=True)
        dupe = auto08.score(case, [right, dict(right, serial=3, at=960)])
        self.assertFalse(dupe["miss"])
        self.assertEqual(dupe["extra"], [3])
        self.assertEqual(dupe["latency_ms"], {"at": 50, "from_final": 0})

    def test_late_content_is_a_stop_failure(self):
        active = dict(at=100, ended=420, serial=1, terminal="cancelled", call=150)
        leaked = dict(event="preview", at=500, serial=1)
        result = auto08.stop_check(("cancel", 420), [active], [leaked])
        self.assertTrue(result["failed"])
        self.assertEqual(result["leaked"], ["preview"])

    def test_nearest_rank_and_empty(self):
        self.assertIsNone(auto08.ranks([]))
        self.assertEqual(auto08.ranks(range(1, 21)), dict(n=20, p50=10, p95=19))


@unittest.skipUnless((auto08.OUT / "blind.json").exists(), "C3 冻结样本随 output 单独交付")
class BlindTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        blind = auto08.load_blind()
        cls.timing = blind["clock"]
        cls.cases = {c["id"]: c for c in blind["cases"]}
        cls.report, events = auto08.evaluate(blind)
        cls.traces = {t["id"]: t for t in events}

    def test_precommitted_coverage(self):
        self.assertEqual(len(self.cases), 84)
        self.assertEqual(Counter(c["scene"] for c in self.cases.values()),
                         dict.fromkeys(("可答", "转述", "纠错", "接话", "停顿", "跨语"), 14))
        self.assertEqual(sum(c["target"] is not None for c in self.cases.values()), 48)
        self.assertEqual(len(self.traces), 84)
        self.assertEqual(self.report["verdict"], "不开放")

    def test_default_denies_automatic_but_allows_manual(self):
        self.assertEqual(self.report["default"], dict(enabled=0, automatic=0, manual=2, completed=2))
        for t in self.traces.values():
            self.assertEqual(any(e["event"] == "call" for e in t["off"]), t["id"] in {"J08", "J09"})

    def test_all_pending_and_calls_accounted_for(self):
        total = self.report["groups"]["合计"]
        self.assertEqual(total["positive"] - total["missed"] + total["extra"], total["pending"])
        for trace in self.traces.values():
            for mode in ("on", "off"):
                events = trace[mode]
                for r in auto08.requests(events):
                    self.assertIn(r["terminal"], ("result", "cancelled"))
                    if r["call"] is not None:
                        self.assertEqual(r["first"], r["call"] + self.timing["preview"])
                for e in events:
                    if e["event"] == "call":
                        self.assertTrue(any(p["event"] == "pending" and p["serial"] == e["serial"]
                                            and p["focus"] == e["focus"] for p in events))

    def test_early_stop_and_inflight_cancel(self):
        stops = {r["id"]: r["stops"][0] for r in self.report["cases"] if r["stops"]}
        self.assertFalse(any(s["failed"] for s in stops.values()))
        self.assertEqual({i for i, s in stops.items() if s["active"] and not s["called"]},
                         {"C07", "P10", "P12"})
        self.assertEqual({i for i, s in stops.items() if s["late_offers"]},
                         {"C08", "J13", "P09", "P11", "P13"})
        self.assertEqual(stops["C05"]["active"], 0)
        self.assertTrue(any(e["event"] == "invalidated" and e["cueSerials"]
                            for e in self.traces["C05"]["on"]))

    def test_supplement_retract_before_finish(self):
        # C05 的原定撤回在结果之后。单独放慢替身，覆盖在途撤回。
        case = self.cases["C05"]
        events = auto08.replay(case["turns"], [], dict(self.timing, finish=3000), True)
        check = auto08.score(case, events)["stops"][0]
        self.assertEqual((check["active"], check["late_offers"], check["failed"]), (1, 1, False))

    def test_supplement_cancel_before_first_text_and_disable(self):
        case = self.cases["D01"]
        for op in ("cancel", "options"):
            with self.subTest(op=op):
                control = dict(op=op, at=case["turns"][0]["at"] + 400)
                if op == "options":
                    control["auto"] = False
                events = auto08.replay(case["turns"], [control], self.timing, True)
                self.assertEqual([e["event"] for e in events if e.get("cancelled")],
                                 ["offer_preview", "offer_finish"])
                self.assertFalse(any(e["event"] in ("preview", "result") for e in events))
                self.assertEqual(auto08.requests(events)[0]["terminal"], "cancelled")


if __name__ == "__main__":
    unittest.main()
