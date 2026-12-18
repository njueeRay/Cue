"""只用合成转写，检查交给 Codex 的实际提示和线程边界。"""
import threading
import unittest
from unittest.mock import Mock

from engine.participant import Participant, _Lane
from engine.turn_context import ContextLimitError, _MAX_CHARS, _context


def turn(i):
    return dict(id=i, segment=1, speaker="other", text=f"原话[{i}]".ljust(6000, "甲"))


def doc(kind="project", text="授权证据"):
    return dict(id=kind, name="参考", kind=kind, text=text)


class LongMeeting(unittest.TestCase):
    def setUp(self):
        agent = self.agent = Participant()
        agent.client = Mock()
        agent._quiet = Mock()
        agent._open = Mock(side_effect=lambda c, v, m, e, **kw: _Lane(c, "t", m, e, v))
        agent._plan_search = Mock(return_value=("", ""))
        agent._run = Mock(return_value="回答")
        self.progress = []
        self.rows = [turn(i) for i in range(1, 34)]
        self.params = dict(model="m", effort="low", cancel=threading.Event(), on_text=Mock(),
                           on_progress=self.progress.append, documents=[], messages=[])

    def ask(self, rows, index=0, **options):
        self.agent.cue(action="cue", previous="旧稿", focus=rows[index], turns=rows,
                       **(self.params | options))
        return self.agent._run.call_args.args[2]

    def test_selected_old_turn_once_recent_records_and_no_ui_loss(self):
        with self.assertRaises(ContextLimitError):
            _context([], [], self.rows)
        docs = [doc(), doc("prep", "仅准备内容"), dict(kind="private")]
        prompt = self.ask(self.rows, documents=docs, messages=[dict(role="user", text="最近讨论")])
        self.assertLessEqual(len(prompt), _MAX_CHARS)
        for text in (turn(1)["text"], turn(33)["text"], "授权证据", "最近讨论", "缩小范围"):
            self.assertEqual(prompt.count(text), 1)
        for text in ("仅准备内容", "旧稿", "原话[2]"):
            self.assertNotIn(text, prompt)
        self.assertIn("缩小范围", str(self.progress))
        self.assertEqual(self.rows, [turn(i) for i in range(1, 34)])

    def test_incremental_prefix_survives_large_full_snapshot(self):
        self.ask(self.rows[:24])
        lane = self.agent.live
        lane.usage = dict(last=dict(totalTokens=900), modelContextWindow=1000)
        prompt = self.ask(self.rows, -1)
        self.assertIs(lane, self.agent.live)
        self.assertFalse(self.progress)
        self.assertNotIn("原话[24]", prompt)
        for i in range(25, 34):
            self.assertEqual(prompt.count(turn(i)["text"]), 1)

    def test_partial_lane_reselect_then_rebuild_after_correction_and_revocation(self):
        self.ask(self.rows, documents=[doc()])
        lane = self.agent.live
        prompt = self.ask(self.rows + [turn(34)], 1, documents=[doc()])
        self.assertIs(lane, self.agent.live)
        self.assertIn("缩小范围", prompt)
        self.assertNotIn("授权证据", prompt)
        self.assertNotIn("原话[33]", prompt)
        for i in (2, 34):
            self.assertEqual(prompt.count(turn(i)["text"]), 1)
        corrected = self.rows + [dict(turn(34), text="更正", original="旧稿")]
        prompt = self.ask(corrected, 1)
        self.assertIsNot(lane, self.agent.live)
        self.assertIn("更正", prompt)
        self.assertNotIn("旧稿", prompt)
        self.assertNotIn("授权证据", prompt)

    def test_review_independent_from_live_and_uses_its_own_delta(self):
        self.ask(self.rows, -1)
        self.agent.chat(text="复盘", skill="", turns=self.rows,
                        **(self.params | dict(documents=[doc("prep", "准备材料"), dict(kind="private")])))
        prompt = self.agent._run.call_args.args[2]
        self.assertIn("准备材料", prompt)
        self.assertIn("原话[33]", prompt)
        self.assertIn("缩小范围", prompt)
        self.assertLessEqual(len(prompt), _MAX_CHARS)
        self.assertIsNot(self.agent.live, self.agent.work)
        self.assertNotIn("准备材料", self.ask(self.rows, 2))

    def test_escaped_documents_alone_cannot_fit(self):
        docs = [doc("project", '"'*50000), doc("personal", '\n'*50000)]
        with self.assertRaisesRegex(ContextLimitError, "减少资料") as error:
            self.ask(self.rows, documents=docs)
        self.assertNotIn("选定", str(error.exception))
        self.agent._run.assert_not_called()
        self.assertIsNone(self.agent.live)

    def test_workspace_select_old_turn_reports_scope_and_retains_all_rows(self):
        from engine.workspace import Workspace
        from tests.test_workspace05 import Speech

        events = []
        self.agent.prime = self.agent.close = Mock()
        workspace = Workspace(events.append, agent=self.agent, history=Mock(), recognizer=Speech)
        self.addCleanup(workspace.close)

        def send(cmd, **fields):
            workspace.handle(dict(cmd=cmd, sid=workspace.sid, **fields))

        send("start", source="text")
        for row in self.rows:
            send("turn", speaker="other", text=row["text"])
        send("ask", action="cue", id=1)
        workspace.timer.join(2)
        self.assertEqual(events[-1]["event"], "result")
        self.assertEqual(events[-1]["focus"], 1)
        self.assertTrue(any(e["event"] == "cueProgress" and "缩小范围" in e["message"] for e in events))
        self.assertEqual([r["text"] for r in workspace.turns], [r["text"] for r in self.rows])
