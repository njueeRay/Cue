"""C2 原生委派离线核验。不得打开 SDK 连接或发起推理。"""
from copy import deepcopy
from io import StringIO
import json
from queue import Queue
from types import SimpleNamespace
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import native_delegate08 as native


class NativeGuardTest(unittest.TestCase):
    def test_only_agent_settings_differ(self):
        original = {k: json.loads(v) for k, v in (s.split("=", 1) for s in native.baseline.SETTINGS)}
        cfg = native.settings("example")
        self.assertEqual({k for k in cfg if cfg[k] != original.get(k)}, {
            "agents.enabled", "features.multi_agent", "agents.max_depth",
            "agents.max_concurrent_threads_per_session", "agents.default_subagent_model",
            "agents.default_subagent_reasoning_effort"})
        self.assertEqual(cfg["agents.max_depth"], 1)
        self.assertEqual(cfg["agents.max_concurrent_threads_per_session"], 1)
        for key in ("features.shell_tool", "features.multi_agent_v2", "skills.include_instructions"):
            self.assertIs(cfg[key], False)
        args = native.launch(Path("/synthetic/home"), "/synthetic/empty", "example").launch_args_override
        self.assertEqual(args[:2], ("/usr/bin/sandbox-exec", "-p"))
        self.assertIn("AGENTS.md", args[2])
        self.assertIn("config.toml", args[2])
        self.assertEqual(args[-3:], ("app-server", "--listen", "stdio://"))
        self.assertEqual({k: json.loads(v) for k, v in (s.split("=", 1) for s in args[5:-3:2])}, cfg)

    def test_product_stays_closed(self):
        for kind in ("subAgentActivity", "collabAgentToolCall"):
            with self.assertRaises(RuntimeError):
                native._check_event_scope("item/started", {"item": {"type": kind}}, False)

    def test_missing_usage_unknown_and_repeated_cumulative_not_summed(self):
        last = dict(inputTokens=100, outputTokens=10, cachedInputTokens=50, reasoningOutputTokens=2, totalTokens=110)
        total = {k: v * 2 for k, v in last.items()}
        rows = [dict(event="thread/tokenUsage/updated", usage=dict(last=last, total=t)) for t in (last, total)]
        self.assertEqual(native.tokens(rows), total)
        self.assertIsNone(native.add_tokens(native.tokens([]), total))
        with self.assertRaisesRegex(RuntimeError, "差分"):
            native.tokens(rows + rows)

    def test_observer_stops_on_unexpected_or_repeated_activity(self):
        client = SimpleNamespace(config=SimpleNamespace(cwd="/synthetic"), events=Queue())
        item = dict(type="subAgentActivity", agentThreadId="child", kind="started")
        for invalid in (item, dict(item, agentThreadId="extra"), dict(type="commandExecution")):
            now = native.time.monotonic()
            for event in (item, invalid):
                client.events.put((now, "item/started", dict(threadId="parent", turnId="turn", item=event)))
            client.events.put((now, "error", {}))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(RuntimeError, "重复|非预期|未授权"):
                native.observe_turn(client, "parent", "turn", now, 1, StringIO())
            self.assertEqual(client.events.get_nowait()[1], "error")

    def test_case_timeout(self):
        client = SimpleNamespace(config=SimpleNamespace(cwd="/synthetic"), events=Queue())
        with self.assertRaises(TimeoutError):
            native.observe_turn(client, "parent", "turn", native.time.monotonic() - 60, 1, StringIO())

    def test_existing_log_blocks_new_batch(self):
        with patch.object(native, "OUT") as out, patch.object(native, "run_one") as run:
            out.glob.return_value = ["synthetic.jsonl"]
            with self.assertRaisesRegex(RuntimeError, "禁止重发"):
                native.live()
            run.assert_not_called()


@unittest.skipUnless((native.OUT / "02.jsonl").exists() and (native.baseline.OUT / "trials.jsonl").exists(),
                     "本地实测日志未随仓库分发")
class NativeTraceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = native.read_log(native.OUT / "02.jsonl")
        cls.ref = native.reference()[1]

    def test_parent_alone_or_wait_is_not_delegation(self):
        child = native.one(self.rows, "thread/read")["thread"]
        for missing in ("thread/read", "turn/completed", "turn/started"):
            rows = [r for r in self.rows if r.get("thread") != child or r["event"] != missing]
            with self.subTest(missing=missing), self.assertRaises(RuntimeError):
                native.verify_trial(rows, self.ref)
        for kind in ("subAgentActivity", "collabAgentToolCall"):
            with self.subTest(kind=kind), self.assertRaises(RuntimeError):
                native.verify_trial([r for r in self.rows if r.get("item") != kind], self.ref)

    def test_child_cost_unknown_without_child_event(self):
        child = native.one(self.rows, "thread/read")["thread"]
        rows = [r for r in self.rows if r.get("thread") != child or "usage" not in r]
        trial = native.verify_trial(rows, self.ref)
        self.assertIsNone(trial["usage"])
        self.assertIsNone(trial["child"]["usage"])
        self.assertGreater(trial["parent"]["usage"]["totalTokens"], 0)

    def test_isolation_identity_and_verbatim(self):
        for event, changes in (("open", {"network": True}), ("thread/read", {"parent": "wrong"}),
                               ("thread/read", {"depth": 2}), ("thread/read", {"ephemeral": False}),
                               ("request", {"materialHash": ""}), ("end", {"approvals": ["fake"]})):
            rows = deepcopy(self.rows)
            native.one(rows, event).update(changes)
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                native.verify_trial(rows, self.ref)
        for item, changes in (("agentMessage", {"answer": "不同"}), ("collabAgentToolCall", {"tool": "sendInput"}),
                              ("subAgentActivity", {"agent": "wrong"}), ("userMessage", {"item": "commandExecution"})):
            rows = deepcopy(self.rows)
            next(r for r in rows if r.get("item") == item and r["event"] == "item/completed").update(changes)
            with self.subTest(item=item), self.assertRaises(RuntimeError):
                native.verify_trial(rows, self.ref)

    @unittest.skipUnless((native.OUT / "10.jsonl").exists(), "实测未完成")
    def test_local_pairs(self):
        result = native.report()
        self.assertEqual(len(result["trials"]), 10)
        self.assertEqual(result["native"]["usage"], native.add_tokens(result["childUsage"], result["parentUsage"]))
        self.assertEqual(result["single"]["usage"]["totalTokens"],
                         sum(r["usage"]["last"]["totalTokens"] for r in native.reference()))


if __name__ == "__main__":
    unittest.main()
