"""C2 离线检查。禁止在测试中启动 Codex 或提交轮次。"""
import json
import unittest

from scripts import delegate08 as c2


class DelegateTest(unittest.TestCase):
    def test_score_preserves_ambiguity(self):
        gold = c2.CASES[4][2]
        self.assertEqual(c2.score("执行|丙|无|3|未知", gold), [True] * 4 + [False])
        self.assertEqual(c2.score(gold + "|否", gold), [False] * 5)
        self.assertEqual(c2.score(gold, gold), [True] * 5)

    def test_usage_must_balance(self):
        last = dict(inputTokens=20, cachedInputTokens=10, outputTokens=4,
                    reasoningOutputTokens=2, totalTokens=24)
        usage = dict(last=last, total={k: 2*v for k, v in last.items()})
        c2.check_usage(usage, last)
        with self.assertRaisesRegex(RuntimeError, "差分"):
            c2.check_usage(usage, {})
        with self.assertRaisesRegex(RuntimeError, "组成"):
            c2.check_usage(dict(usage, last=dict(last, cachedInputTokens=21)), last)

    def test_product_denies_collaboration(self):
        for public in (False, True):
            with self.assertRaises(RuntimeError):
                c2._check_event_scope("turn/completed", {"turn": {"items": [
                    {"type": "collabAgentToolCall", "tool": "spawnAgent"}]}}, public)

    @unittest.skipUnless((c2.OUT / "trials.jsonl").is_file(), "本地实测日志未随仓库分发")
    def test_local_audit_rejects_corruption(self):
        raw = (c2.OUT / "trials.jsonl").read_text().splitlines()
        events = [json.loads(line) for line in raw]
        verified = c2.verify(events)
        self.assertEqual(len(verified), 20)
        unsafe = dict(verified[0]["policy"], network=True)
        wrong = [not value for value in verified[0]["correct"]]
        for change in ({"inputHash": ""}, {"status": "interrupted"}, {"fresh": False},
                       {"policy": unsafe}, {"correct": wrong}):
            rows = [json.loads(line) for line in raw]
            next(r for r in rows if r["event"] == "result").update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                c2.verify(rows)
        with self.assertRaisesRegex(RuntimeError, "退订"):
            c2.verify(events[:-2] + events[-1:])


if __name__ == "__main__":
    unittest.main()
