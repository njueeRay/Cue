"""Cue A。只回放合成 SDK 数据，不启动 CLI、不读取账号或录音。"""
import os
import threading
import unittest
from unittest.mock import Mock, patch

from engine import participant as api
from tests import test_steer061 as sdk
from tests import test_transport051 as wire


class Completion(unittest.TestCase):
    def setUp(self):
        self.t = wire.Transport()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.t.client.turn_steer = Mock(return_value=Mock(turn_id="turn"))

    def ack(self):
        self.assertTrue(self.t.agent.steer("补充", self.t.cancel))
        return wire.note("ping")

    def test_steer_new_id_after_start_with_late_old_items(self):
        # output/v07/steer-before.json 的顺序，插入旧增量与旧条目完成。
        reply = self.t.play(wire.message("old"), self.ack, wire.delta("迟到", "old"),
                            wire.message("new"), wire.delta("新", "new"),
                            wire.message("new", "新答"), wire.message("old", "旧答"), wire.end())
        self.assertEqual(reply, "新答")
        self.assertEqual(self.t.text, ["新", "新答"])

    def test_steer_can_replace_completed_id_but_not_promote_deltas(self):
        reply = self.t.play(wire.message("a", "先前的长稿"), self.ack, wire.delta("迟到"),
                            wire.message("a", "先前的长稿"), wire.message("a", "短稿"),
                            wire.delta("迟到"), wire.message("a", "先前的长稿"), wire.end())
        self.assertEqual(reply, "短稿")
        self.assertEqual(self.t.text, ["先前的长稿", "短稿"])

    def test_ack_without_new_completion_is_not_the_old_answer(self):
        with self.assertRaisesRegex(RuntimeError, "补充|没有返回"):
            self.t.play(wire.message(text="旧答"), self.ack, wire.message(text="旧答"),
                        wire.message("b"), wire.delta("预览", "b"), wire.end())

    def test_outer_whitespace_cannot_turn_an_old_answer_into_a_revision(self):
        with self.assertRaisesRegex(RuntimeError, "没有返回"):
            self.t.play(wire.message(text="旧稿"), self.ack, wire.message(text="旧稿 "), wire.end())
        self.assertEqual(self.t.text, ["旧稿"])

    def test_delayed_first_answer_after_two_steers_is_not_a_revision(self):
        with self.assertRaisesRegex(RuntimeError, "没有返回"):
            self.t.play(wire.message(text="首稿"), self.ack, wire.message(text="二稿"),
                        self.ack, wire.message(text="首稿"), wire.end())
        self.assertEqual(self.t.text, ["首稿"])

    def test_replays_do_not_consume_the_real_same_id_revision(self):
        reply = self.t.play(wire.message(text=" 首稿\n"), self.ack, wire.message(text="二稿"),
                            self.ack, wire.message(text="首稿"), wire.message(text="\t二稿　"),
                            wire.message(text="三稿"), wire.end())
        self.assertEqual(reply, "三稿")
        self.assertEqual(self.t.text, [" 首稿\n", "三稿"])

    def test_new_item_can_independently_confirm_the_same_text(self):
        reply = self.t.play(wire.message("a", "答复"), self.ack, wire.message("b", "答复"),
                            wire.message("a", "迟到"), wire.end())
        self.assertEqual(reply, "答复")

    def test_revised_item_cannot_override_failed_turn(self):
        with self.assertRaisesRegex(RuntimeError, "未收到完整回答"):
            self.t.play(wire.message(text="旧稿"), self.ack, wire.message(text="新稿"),
                        wire.end("interrupted"))
        self.assertEqual(self.t.text, ["旧稿"])

    def test_terminal_needs_its_own_matching_turn_id(self):
        invalid = wire.note("turn/completed", turnId="turn", turn=dict(status="completed", items=[]))
        conflicting = wire.note("turn/completed", turnId="other", turn=dict(
            id="turn", status="completed", items=[]))
        self.assertEqual(self.t.play(wire.message(text="旧"), invalid, conflicting, wire.message("b", "新"),
                                     wire.end()), "新")

    def test_failed_same_id_is_not_repaired_by_sdk_field_defaults(self):
        failed = wire.message(text="不能交付")
        failed[1]["item"].update(status="failed", error={"message": "PRIVATE"})
        with self.assertRaisesRegex(RuntimeError, "补充|没有返回"):
            self.t.play(wire.message(text="旧答"), self.ack, failed, wire.end())
        self.assertEqual(self.t.text, ["旧答"])

    def test_actual_router_updates_one_item_after_matching_receipt(self):
        s = sdk.Steering()
        self.addCleanup(s.doCleanups)
        s.setUp()
        s.start(search=False)
        method, payload = wire.message(text="旧稿")
        s.event(2, method, **payload)
        s.wait(lambda: s.rows("chatPreview"))
        s.steer()
        s.wait(lambda: s.rpc("turn/steer"))
        s.confirm()
        s.wait(lambda: s.rows("steered"))
        s.finish(2, "新稿")
        s.ended()
        self.assertEqual([x["text"] for x in s.rows("chatResult")], ["新稿"])
        self.assertEqual(len(s.starts), 2)
        self.assertEqual([m.text for m in s.w.messages], [sdk.TASK, sdk.FIX, "新稿"])


class Recovery(unittest.TestCase):
    def setUp(self):
        self.c = api._Client()
        self.c._rpc_timeout = .04
        self.c._rpc_slots = threading.BoundedSemaphore(4)
        self.pending = []
        self.c._write_message = self.pending.append
        self.addCleanup(self.c._router.fail_all, api.TransportClosedError())

    def blocked_client(self, cancel=None):
        # SDK 原生 stdin.write 遇到满管道。只有终止模拟子进程才会关闭读端。
        read_fd, write_fd = os.pipe()
        reader = os.fdopen(read_fd, "rb", buffering=0)
        writer = os.fdopen(write_fd, "w", encoding="utf-8", buffering=1)
        self.addCleanup(writer.close)
        self.addCleanup(reader.close)
        os.set_blocking(write_fd, False)
        with self.assertRaises(BlockingIOError):
            while True:
                os.write(write_fd, b"x" * 4096)
        os.set_blocking(write_fd, True)
        client = api._Client()
        client._rpc_slots = self.c._rpc_slots
        client._rpc_timeout = .08
        proc = client._proc = Mock(stdin=writer, kill=Mock(side_effect=reader.close))
        workers = []
        write = writer.write

        def record(line):
            workers.append(threading.current_thread())
            if cancel is not None:
                cancel.set()
            return write(line)

        writer.write = record
        return client, proc, workers

    def test_four_blocked_steer_writes_then_fresh_rpc(self):
        a = api.Participant()
        a._quiet = lambda fn, *args: fn(*args)
        for index in range(4):
            c, proc, workers = self.blocked_client()
            a.client = c
            lane = api._Lane(c, "thread", "model", "", a.version)
            cancel = threading.Event()
            a.active["chat"] = lane, "turn", cancel
            self.assertFalse(a.steer("合成补充", cancel))
            self.assertTrue(c.stalled)
            self.assertEqual(lane.revision, 0)
            self.assertFalse(c._router._response_waiters)
            # 旧轮尚未从 active 消失。不能再排入阻塞写，也不能把旧轮重发。
            self.assertFalse(a.steer("另一条补充", cancel))
            self.assertEqual(len(workers), 1)
            workers[0].join(.5)
            self.assertFalse(workers[0].is_alive())
            with patch.object(a, "_connect", return_value=self.c):
                self.assertEqual(a._begin(), (self.c, index + 1))
            self.assertFalse(a.active)
            self.assertTrue(proc.stdin.closed)
            proc.kill.assert_called_once()
            proc.wait.assert_called_once()
        self.c._write_message = lambda msg: self.c._router.route_response(
            dict(id=msg["id"], result={"fresh": True}))
        self.assertEqual(self.c.call("model/list", {}), {"fresh": True})
        for _ in range(4):
            self.assertTrue(self.c._rpc_slots.acquire(timeout=.5))
        self.assertFalse(self.c._rpc_slots.acquire(blocking=False))
        for _ in range(4):
            self.c._rpc_slots.release()

    def test_cancel_during_blocked_steer_still_releases_writer(self):
        cancel = threading.Event()
        c, proc, workers = self.blocked_client(cancel)
        with self.assertRaisesRegex(RuntimeError, "已停止"):
            c.turn_steer("thread", "turn", "合成补充", cancel=cancel)
        workers[0].join(.5)
        self.assertFalse(workers[0].is_alive())
        self.assertTrue(c.stalled)
        self.assertFalse(c._router._response_waiters)
        c.close()
        self.assertTrue(proc.stdin.closed)

    def test_late_unsubscribe_has_a_write_deadline_without_caller(self):
        c, proc, workers = self.blocked_client()
        c._cleanup_slots = threading.BoundedSemaphore(1)
        try:
            c._submit("thread/unsubscribe", lambda: c.call("thread/unsubscribe", {"threadId": "old"}))
            self.assertTrue(c._cleanup_slots.acquire(timeout=.5))
            c._cleanup_slots.release()
            workers[0].join(.5)
            self.assertFalse(workers[0].is_alive())
            self.assertTrue(c.stalled)
            self.assertFalse(c._router._response_waiters)
        finally:
            c.close()
        self.assertTrue(proc.stdin.closed)

    def test_missing_steer_receipt_preserves_parallel_turn_and_rejects_late_ack(self):
        c = self.c
        c._rpc_timeout = .15
        c.register_turn_notifications("other")
        self.addCleanup(c.unregister_turn_notifications, "other")
        with self.assertRaises(TimeoutError):
            c.turn_steer("thread", "turn", "合成补充", cancel=threading.Event())
        self.assertFalse(c.stalled)
        old, = self.pending

        def respond(msg):
            c._router.route_response(dict(id=old["id"], result={"turnId": "expired"}))
            c._router.route_response(dict(id=msg["id"], result={"turnId": "updated"}))

        c._write_message = respond
        self.assertEqual(c.turn_steer("thread", "updated", "合成新补充").turn_id, "updated")
        event = c._coerce_notification("item/agentMessage/delta", dict(
            threadId="parallel", turnId="other", itemId="i", delta="并行"))
        c._router.route_notification(event)
        self.assertIs(c.next_turn_notification("other"), event)
        self.assertFalse(c._router._response_waiters)

    def test_four_missing_receipts_then_success_and_late_responses(self):
        c = self.c
        c.register_turn_notifications("other")
        self.addCleanup(c.unregister_turn_notifications, "other")
        for _ in range(4):
            with self.assertRaises(TimeoutError):
                c.call("model/list", {})

        def respond(msg):
            for old in self.pending:
                c._router.route_response(dict(id=old["id"], result={"old": True}))
            c._router.route_response(dict(id=msg["id"], result={"fresh": True}))

        c._write_message = respond
        self.assertEqual(c.call("model/list", {}), {"fresh": True})
        self.assertFalse(c._router._response_waiters)
        event = c._coerce_notification("item/agentMessage/delta", dict(
            threadId="parallel", turnId="other", itemId="i", delta="新"))
        c._router.route_notification(event)
        self.assertIs(c.next_turn_notification("other"), event)

    def test_missing_start_and_cleanup_receipts_retire_after_bounded_grace(self):
        c = self.c
        c._rpc_slots = threading.BoundedSemaphore(1)
        c._cleanup_slots = threading.BoundedSemaphore(1)
        for call, slots in [(lambda: c.turn_start("th", "合成文本"), c._rpc_slots),
                            (lambda: c.call("thread/start", {}), c._rpc_slots),
                            (lambda: c.turn_interrupt("th", "turn"), c._cleanup_slots),
                            (lambda: c.call("thread/unsubscribe", {}), c._cleanup_slots)]:
            with self.assertRaises(TimeoutError):
                call()
            self.assertTrue(slots.acquire(timeout=.5))
            slots.release()
            self.assertFalse(c._router._response_waiters)
            self.assertFalse(c._router._pending_turn_requests)
            self.assertFalse(c._router._turn_notifications)
        self.assertEqual(len(self.pending), 4)

    def test_recycle_only_when_parallel_turn_exits_and_first_new_request_works(self):
        a = api.Participant()
        c = a.client = self.c
        a.account_ready = True
        a._quiet = lambda fn, *args: fn(*args)
        c.close = Mock(wraps=c.close)
        with self.assertRaises(TimeoutError):
            c.call("model/list", {})
        lane = api._Lane(c, "th", "old", "", a.version)
        a.active["chat"] = lane, "t", threading.Event()
        self.assertIs(a._begin()[0], c)
        c.close.assert_not_called()
        del a.active["chat"]
        a.work = lane
        a.skills["old"] = {}
        fresh = api._Client()
        fresh.start = fresh.initialize = Mock()
        fresh.account_read = Mock(return_value=api._Response(account={"type": "chatgpt"}))
        fresh.call = Mock(return_value=dict(data=[model("new", "high", default=True, depth="high")]))
        a._capability = Mock(return_value=False)
        a._watch = Mock()
        a._open = Mock(side_effect=lambda client, version, name, depth, **kw:
                       api._Lane(client, "new-thread", name, depth, version))
        a._run = Mock(return_value="新答")
        self.addCleanup(a.close)
        with patch.object(api, "_Client", return_value=fresh), patch.object(api, "_binary", return_value="stub"), \
                patch.object(api, "_env", return_value={"CODEX_HOME": "/nonexistent"}), \
                patch.object(api, "_mcp_names", return_value=[]), patch.object(api.tempfile, "TemporaryDirectory"):
            self.assertEqual(a.cue(action="cue", focus=dict(id=1, text="问题"), previous="", messages=[],
                                   documents=[], turns=[], model="", effort="", cancel=threading.Event(),
                                   on_text=Mock(), on_progress=Mock()), "新答")
        c.close.assert_called_once()
        self.assertIs(a.client, fresh)
        self.assertIsNone(a.work)
        self.assertFalse(a.skills)
        self.assertEqual((a.live.model, a.live.effort, a.live.version), ("new", "high", a.version))
        self.assertFalse(c._router._response_waiters)
        c._router.route_response(dict(id=self.pending[0]["id"], result={"stale": True}))
        a._disconnect(c)
        self.assertIs(a.client, fresh)
        a._run.assert_called_once()


def model(name, *efforts, default=False, depth=""):
    return dict(model=name, id="display-" + name, isDefault=default, defaultReasoningEffort=depth,
                supportedReasoningEfforts=[dict(reasoningEffort=v) for v in efforts])


class Catalog(unittest.TestCase):
    def setUp(self):
        self.a = api.Participant()
        self.c = self.a.client = api._Client()
        self.pages = []
        self.c.call = Mock(side_effect=self.call)

    def call(self, method, params):
        if method == "skills/list":
            return {"data": []}
        self.assertEqual(method, "model/list")
        return self.pages.pop(0)

    def test_refresh_reads_pages_removes_old_and_rebinds_defaults(self):
        self.pages.extend([
            dict(data=[model("first", "medium", "low", default=True, depth="medium")]),
            dict(data=[model("second", "high", "low", depth="high")], nextCursor="page2"),
            dict(data=[model("third", "high", default=True, depth="high")])])
        a = self.a
        first = a.catalog()
        self.assertEqual((first["preferred"], first["effort"]), ("first", "medium"))
        self.assertEqual(first["items"][0]["liveEffort"], "low")
        self.assertEqual(a.live_options("", ""), ("first", "low"))
        self.assertEqual(a.live_options("", "medium"), ("first", "medium"))
        self.assertEqual(a.live_options("first", ""), ("first", "medium"))
        self.assertEqual(a.chat_options("", ""), ("first", "medium"))
        fresh = a.catalog()
        self.assertEqual([row["id"] for row in fresh["items"]], ["second", "third"])
        self.assertEqual((fresh["preferred"], fresh["effort"]), ("third", "high"))
        self.assertEqual(a.live_options("", ""), ("third", "high"))
        self.assertEqual(a.chat_options("second", "low"), ("second", "low"))
        self.assertEqual(a.live_options("second", "high"), ("second", "high"))
        self.assertEqual(fresh["items"][1]["defaultEffort"], "high")
        self.assertFalse(self.pages)

    def test_removed_model_or_effort_never_reuses_idle_thread(self):
        a = self.a
        self.pages.append(dict(data=[model("kept", "high", default=True, depth="high")]))
        a.catalog()
        a._quiet = Mock()
        for name, depth in (("gone", "high"), ("kept", "low")):
            a.live = api._Lane(self.c, "cached", name, depth, a.version)
            with self.assertRaisesRegex(RuntimeError, "模型|推理"):
                a._take("live", self.c, a.version, name, depth, [], [], [], threading.Event())
        self.assertFalse(any(call.args[0] == "thread/start" for call in self.c.call.call_args_list))

    def test_unknown_default_is_not_invented(self):
        self.pages.append(dict(data=[model("only", "medium", default=True, depth="invalid")]))
        row, = self.a.catalog()["items"]
        self.assertEqual(row["defaultEffort"], "")
        self.assertEqual(self.a.chat_options("", ""), ("only", ""))
        self.assertEqual(self.a.live_options("", ""), ("only", ""))

    def test_pending_and_sdk_turn_start_use_same_option_snapshot(self):
        s = sdk.Steering()
        self.addCleanup(s.doCleanups)
        s.setUp()
        s.agent.prime = Mock()
        s.agent.items = [dict(id="first", default=True, efforts=["low", "high"], defaultEffort="high")]
        s.send("chat", text=sdk.TASK)
        s.at(1)
        s.send("options", model="first", effort="low")
        s.finish(1, sdk.plan())
        s.at(2)
        for params in (s.rows("chatPending")[0], s.starts["1"], s.starts["2"]):
            self.assertEqual((params["model"], params["effort"]), ("first", "high"))
        s.finish(2, "答")
        s.ended()
        s.send("start", source="text", model="", effort="")
        s.send("turn", text="如何检查会议资料？")
        s.send("ask", action="latest")
        s.wait(lambda: "3" in s.starts)
        for params in (s.rows("pending")[-1], s.starts["3"]):
            self.assertEqual((params["model"], params["effort"]), ("first", "low"))
        s.finish(3, "现场答")
        s.w.timer.join(2)
        self.assertEqual(len(s.rows("result")), 1)
        self.assertEqual((s.w.model, s.w.effort), ("", ""))


class Focus(unittest.TestCase):
    def test_selected_range_appears_once_without_removing_neighbors(self):
        rows = [dict(id=i, segment=1, speaker="other", text=s)
                for i, s in enumerate(("保留铺垫", "目标前半", "目标后半", "保留下文"), 1)]
        focus = dict(rows[2], text="目标前半目标后半", sourceIds=[2, 3])
        prompt = api.Participant._prompt(api._Lane(Mock(), "thread", "", "", 0), [], [], rows,
                                         api._fmt([focus]), Mock(), live=True, focus=focus)
        for row in rows:
            self.assertEqual(prompt.count(row["text"]), 1)
