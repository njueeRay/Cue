"""生产入口与诊断隔离。只构造未连接的客户端，所有请求都交给内存替身。"""
from pathlib import Path
import subprocess
import sys
from textwrap import dedent
import threading
import unittest
from unittest.mock import Mock

from engine.limits import MAX_DOCUMENTS
from engine.turn_policy import TurnPolicy
from engine.workspace import Workspace
from tests.test_workspace05 import Agent


class RuntimeTests(unittest.TestCase):
    def create(self, agent=None, **kwargs):
        self.events = []
        self.w = Workspace(self.events.append, agent=agent or Agent(), history=Mock(), **kwargs)
        self.addCleanup(self.w.close)
        return self.w

    def send(self, cmd, **data):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **data))

    def test_cold_start_without_diagnostic_imports(self):
        # 测试发现本身可能早已加载诊断模块，需要独立的解释器。
        code = dedent("""
            import sys
            from engine.workspace import Workspace
            assert 'engine.session' not in sys.modules
            import engine.session
            w = Workspace(lambda _: None, history=object())
            assert type(w.agent).__module__ == 'engine.participant'
            w.close()
            forbidden = {'engine.' + name for name in
                         ('coach', 'dialogue', 'stream', 'codex_bridge', 'conversation')}
            loaded = forbidden.intersection(sys.modules)
            if loaded:
                raise RuntimeError(sorted(loaded))
        """)
        result = subprocess.run([sys.executable, "-B", "-c", code], timeout=15,
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_legacy_state_or_fallback_after_reset(self):
        w = self.create()
        legacy = {"prepared", "generate", "respond", "jobs", "online", "online_since",
                  "auto_codex", "demo", "mode", "notes", "answers", "warm", "model_list"}
        self.assertFalse(legacy.intersection(vars(w)))
        self.assertTrue({"Session", "Conversation"}.isdisjoint(c.__name__ for c in type(w).__mro__))
        self.send("reset")
        self.assertFalse(legacy.intersection(vars(w)))
        self.send("start", source="text", demo=True, online=False, auto=True)
        self.assertFalse(w.auto)
        self.send("turn", text="什么时候开始？")
        self.assertFalse(w.agent.cues or w.cue_busy)
        w.agent.cue = Mock(side_effect=RuntimeError("测试中断"))
        self.send("ask", action="latest")
        w.timer.join(1)
        w.agent.cue.assert_called_once()
        self.assertEqual(self.events[-1]["event"], "failed")
        self.assertFalse(w.last_cue or w.messages)

    def test_policy_is_replaceable_and_manual_has_no_auto_delay(self):
        trigger = Mock(side_effect=lambda text: text == "信号甲")
        policy = TurnPolicy(should_nudge=trigger, is_correction=lambda text: text == "信号乙")
        w = self.create(policy=policy, allow_auto=True, delay=30)
        self.send("start", source="text", auto=True)
        self.send("turn", text="今天怎么安排？")
        self.assertFalse(w.cue_busy)
        self.send("turn", text="信号甲")
        self.assertTrue(w.cue_busy and w.automatic)
        self.assertEqual(w.timer.interval, 30)
        self.send("cancel", lane="cue")
        self.send("ask", action="latest")
        self.assertEqual(w.timer.interval, 0)
        w.timer.join(1)
        self.assertEqual([call["focus"]["id"] for call in w.agent.cues], [2])
        self.send("turn", text="更正上一句")
        self.assertTrue(w.last_cue)
        self.send("turn", text="信号乙")
        self.assertTrue(w.last_cue)  # 可替换的策略也不能跨发言撤回。
        self.send("turn", text="明天怎么安排？")
        self.send("ask", action="latest")
        w.timer.join(1)
        self.assertEqual(w.agent.cues[-1]["focus"]["id"], 5)
        self.send("turn", text="信号乙")
        self.assertIsNone(w.last_cue)
        self.assertEqual(len(w.messages), 1)

    def test_hypothetical_questions_do_not_retract_suggestions(self):
        w = self.create()
        self.send("start", source="text")
        self.send("turn", text="介绍一下计划")
        self.send("ask", action="latest")
        w.timer.join(1)
        suggestion = w.last_cue
        self.assertIsNotNone(suggestion)
        history = w.messages.copy()
        for question in ("如果我说错了怎么办？", "假如交付改到下周呢", "万一客户撤回申请，该如何处理。",
                         "要是对方不保证交期，还可以签约吗？", "假设流程有变，是否需要更正记录？",
                         "假如时间需要调整，改到周五，大家怎么看？", "What if I misspoke?",
                         "If I misspoke, should I retract that",
                         "How should we respond if they withdraw the offer"):
            with self.subTest(question=question):
                self.assertFalse(w.policy.is_correction(question))
                self.send("turn", text=question)
                self.assertIs(w.last_cue, suggestion)
                self.assertEqual(w.messages, history)
        self.assertFalse(w.auto)
        self.assertEqual(len(w.agent.cues), 1)
        self.send("turn", text="刚才说错了，改为周五，可以吗？")
        self.assertIs(w.last_cue, suggestion)
        self.assertEqual(w.messages, history)

    def test_statements_and_denials_are_not_withdrawal_commands(self):
        policy = TurnPolicy()
        for text in ("我说错了，如果改到明天会怎样？", "假设可以改期呢？更正，还是周三。",
                     "如果条件不满足，我们不保证交付。", "这不是承诺，明白吗？",
                     "如果你问我是否确定，我不能承诺。", "要是交付有风险，我不保证，明白吗？",
                     "Friday is a target, not a commitment.",
                     "What if we withdraw? Actually, I meant Friday."):
            with self.subTest(text=text):
                self.assertFalse(policy.is_correction(text))
        for text in ("刚才说错了，撤回上一个问题。", "撤回上一句。", "Scratch that."):
            self.assertTrue(policy.is_correction(text), text)

    def test_prime_receives_selected_model_once_per_segment(self):
        entered = threading.Event()
        calls = []

        class Primed(Agent):
            def prime(self, model, effort):
                calls.append((model, effort))
                entered.set()

        self.create(agent=Primed())
        self.send("start", source="text", model="sample", effort="low")
        self.assertTrue(entered.wait(1))
        self.send("pause")
        self.send("resume")
        self.assertEqual(calls, [("sample", "low")])

    def test_document_limit_and_correlated_rejection(self):
        w = self.create()
        docs = [dict(id=str(i), name="资料", text="样例", kind="prep") for i in range(MAX_DOCUMENTS)]
        self.send("context", documents=docs, requestId="valid")
        self.assertEqual(self.events[-1]["event"], "context")
        self.send("context", documents=docs + [docs[0]], requestId="over")
        self.assertEqual(self.events[-1]["requestId"], "over")
        self.assertEqual(self.events[-1]["message"], f"一场对话最多使用 {MAX_DOCUMENTS} 份资料")
        self.assertEqual(len(w.context.documents), MAX_DOCUMENTS)
        self.send("chat", text="检查", requestId="blocked")
        self.assertEqual(self.events[-1]["requestId"], "blocked")
        self.assertFalse(w.agent.chats)
