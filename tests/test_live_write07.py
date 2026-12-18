"""现场回答等候 SDK 写锁时的授权边界。真实序列化与路由，只写内存 stdin。"""
import unittest
from contextlib import contextmanager

from tests import test_approval07 as approval


DOC = dict(id="1", name="a", kind="project", text="LIVE_DOC_ONLY")
BACKGROUND = "LIVE_BACKGROUND_ONLY"
QUESTION = "LIVE_QUESTION_ONLY"


class LiveWrite(unittest.TestCase):
    def setUp(self):
        self.fixture = approval.Approval()
        self.addCleanup(self.fixture.doCleanups)

    def session(self):
        s = self.fixture.session()
        s.send("context", documents=[DOC])
        s.send("start", source="text")
        s.send("turn", text=BACKGROUND)
        s.send("turn", text=QUESTION)
        return s

    @contextmanager
    def waiting(self, s):
        with self.fixture.blocked_flush(s) as held:
            # 退订已收到回执，但 flush 仍持有 SDK 写锁。后一个 waiter 属于现场请求。
            owner = s.agent._quiet(s.client.call, "thread/unsubscribe", {"threadId": "old"})
            self.assertTrue(held.wait(2))
            self.assertFalse(s.client._router._response_waiters)
            s.send("ask", action="latest")
            s.wait(lambda: s.client._router._response_waiters)
            self.assertFalse(s.rpc("turn/start"))
            pending, = s.rows("pending")
            self.assertEqual(pending["sourceIds"], [2])
            yield pending, s.w.timer  # 取消和重置会清空 timer，预先保留本次工作线程。
        owner.join(2)
        self.assertFalse(owner.is_alive())
        # Workspace 取消可先于底层发送线程退出。必须等原 waiter 释放再检查写入。
        s.wait(lambda: not s.client._router._response_waiters)

    def assert_unsent(self, s, worker):
        worker.join(2)
        self.assertFalse(worker.is_alive() or s.w.cue_busy)
        self.assertFalse(s.rows("preview") or s.rows("result") or s.rows("failed"))
        self.assertFalse(s.rpc("turn/start"))
        for text in (DOC["text"], BACKGROUND, QUESTION, "STYLE_ONLY"):
            self.assertNotIn(text, str(s.calls))

    def test_revoked_or_restricted_document_never_reaches_stdin(self):
        for change, documents in (
            ("remove", []),
            ("prep", [dict(DOC, kind="prep")]),
            ("private", [dict(DOC, kind="private")]),
            ("replace", [dict(DOC, text="NEW_DOC")]),
        ):
            with self.subTest(change=change):
                s = self.session()
                with self.waiting(s) as (pending, worker):
                    s.send("context", documents=documents)
                    self.assertEqual(s.rows("invalidated")[-1]["cueSerials"], [pending["serial"]])
                self.assert_unsent(s, worker)

    def test_correction_of_focus_or_background_never_writes_old_body(self):
        for number in (2, 1):
            with self.subTest(number=number):
                s = self.session()
                with self.waiting(s) as (pending, worker):
                    s.send("correct", id=number, text="REVISED_TEXT")
                    self.assertEqual(s.rows("invalidated")[-1]["cueSerials"], [pending["serial"]])
                self.assert_unsent(s, worker)

    def test_stop_generation_while_waiting_for_write(self):
        for by_operation in (True, False):
            with self.subTest(by_operation=by_operation):
                s = self.session()
                with self.waiting(s) as (pending, worker):
                    fields = {"operationId": pending["operationId"]} if by_operation else {}
                    s.send("cancel", lane="cue", serial=pending["serial"], **fields)
                    self.assertEqual([r["operationId"] for r in s.rows("cancelled")],
                                     [pending["operationId"]])
                self.assert_unsent(s, worker)

    def test_stop_capture_then_reset_invalidates_queued_body(self):
        s = self.session()
        with self.waiting(s) as (pending, worker):
            s.send("stop")
            self.assertTrue(s.w.cue_busy)
            s.send("reset")
            self.assertNotEqual(s.w.sid, pending["sid"])
        self.assert_unsent(s, worker)

    def test_revocation_during_live_flush_does_not_block_or_resend(self):
        s = self.session()
        with self.fixture.blocked_flush(s) as held:
            # 这次阻塞的是现场正文自己的 flush，已交给 stdin 的一份无法追回。
            s.send("ask", action="latest")
            worker = s.w.timer
            self.assertTrue(held.wait(2))
            request, = s.rpc("turn/start")
            self.assertIn(DOC["text"], request["params"]["input"][0]["text"])
            s.send("context", documents=[])
            self.assertEqual(s.rows("cancelled")[-1]["serial"], s.rows("pending")[-1]["serial"])
        worker.join(2)
        s.wait(lambda: not s.client._router._response_waiters)
        self.assertFalse(worker.is_alive() or s.rows("preview") or s.rows("result"))
        self.assertEqual(len(s.rpc("turn/start")), 1)

    def test_unchanged_authorization_sends_only_locked_snapshot(self):
        for action in ("add", "pause", "stop"):
            with self.subTest(action=action):
                s = self.session()
                with self.waiting(s) as (pending, worker):
                    s.send("turn", text="LATER_TURN")
                    if action == "add":
                        s.send("context", documents=[DOC, dict(DOC, id="2", text="LATER_DOC")])
                        self.assertEqual(len(s.rows("context")[-1]["documents"]), 2)
                    else:
                        s.send(action)
                        self.assertEqual(s.rows("stopped")[-1]["paused"], action == "pause")
                    self.assertTrue(s.w.cue_busy)
                s.wait(lambda: "live" in s.agent.active)
                request, = s.rpc("turn/start")
                body = request["params"]["input"][0]["text"]
                for text in (DOC["text"], BACKGROUND, QUESTION, "STYLE_ONLY"):
                    self.assertIn(text, body)
                for text in ("LATER_DOC", "LATER_TURN"):
                    self.assertNotIn(text, body)
                s.finish(1, "现场答")
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual([r["serial"] for r in s.rows("result")], [pending["serial"]])
                self.assertFalse(s.rows("cancelled") or s.rows("failed"))
