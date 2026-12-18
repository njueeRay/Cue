"""按客户端投递顺序重放计划、决定和 SDK 通知，只观察事件与实际线程请求。"""
import json
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import Mock

from tests import test_isolation051 as isolation
from tests import test_steer061 as sdk


class Approval(unittest.TestCase):
    def session(self, **options):
        s = sdk.Steering()
        self.addCleanup(s.doCleanups)
        s.setUp(**options)
        s.agent.prime = Mock()
        return s

    def offer(self, s, turn, *terms):
        s.at(turn)
        self.assertIn("outputSchema", s.starts[str(turn)])
        opened = s.public_count()
        s.finish(turn, sdk.plan(*terms))
        row = s.proposal(" ".join(terms))
        self.assertEqual(len(s.starts), turn)
        self.assertEqual(s.public_count(), opened)
        return row

    def pending(self, s):
        s.send("chat", text=sdk.TASK)
        return self.offer(s, 1, "甲公司", "招聘")

    def private(self, s, turn, *, previous_public=0):
        prompt = s.at(turn)
        # 复用私有线程时附件只在该线程首次输入里出现。
        thread = s.starts[str(turn)]["threadId"]
        inputs = [p["input"][0]["text"] for p in s.starts.values() if p["threadId"] == thread]
        self.assertIn("DOC_ONLY", inputs[0])
        self.assertIn("STYLE_ONLY", prompt)
        self.assertNotIn("outputSchema", s.starts[str(turn)])
        s.finish(turn, "依据现有资料")
        s.ended()
        self.assertEqual(s.rows("chatResult")[-1]["text"], "依据现有资料")
        self.assertEqual(s.public_count(), previous_public)

    def public(self, s, turn, row):
        self.assertEqual(s.at(turn), row["query"])
        self.assertEqual(s.public_count(), 1)
        s.web(turn, sdk.NEW)
        prompt = s.at(turn + 1)
        self.assertIn(sdk.NEW, prompt)
        self.assertIn("DOC_ONLY", prompt)
        s.finish(turn + 1, "公开结果 " + sdk.NEW)
        s.ended()
        self.assertEqual(s.rows("chatResult")[-1]["serial"], row["serial"])
        self.assertEqual(s.public_count(), 1)

    def test_local_only_instruction_before_wrong_proposal(self):
        s = self.session()
        s.send("chat", text="关于甲公司，不要搜索，只用本地资料讨论")
        row = self.offer(s, 1, "甲公司")
        s.decide(row, False)
        s.decide(row, True)
        self.private(s, 2)

    def test_negated_previous_target_is_not_sent(self):
        s = self.session()
        s.start(search=False)
        s.finish(2, "请确认目标")
        s.ended()
        s.send("chat", text="我说的不是甲公司，是联发科")
        row = self.offer(s, 3, "甲公司", "招聘")
        s.decide(row, False)
        self.private(s, 4)

    def test_mixed_plan_after_correction_can_be_replaced_before_sending(self):
        s = self.session()
        s.send("chat", text=sdk.TASK)
        s.at(1)
        s.steer()
        mixed = self.offer(s, 2, "联发科", "甲公司", "招聘")
        s.steer("只查联发科的招聘", "correct")
        self.assertIn("只查联发科的招聘", s.at(3))
        row = self.offer(s, 3, "联发科", "招聘")
        self.assertEqual(mixed["serial"], row["serial"])
        self.assertNotEqual(mixed["planId"], row["planId"])
        self.assertEqual(len(s.rows("chatPending")), 1)
        self.assertFalse(s.rpc("turn/steer"))
        s.decide(mixed, False)
        s.decide(row, True)
        self.public(s, 4, row)

    def test_same_serial_and_same_query_do_not_reuse_old_permission(self):
        s = self.session()
        first = self.pending(s)
        s.steer("请先核对一下范围")
        row = self.offer(s, 2, "甲公司", "招聘")
        self.assertEqual(row["serial"], first["serial"])
        self.assertNotEqual(row["planId"], first["planId"])
        s.decide(first, True)
        s.decide(row, False)
        self.private(s, 3)

    def test_double_click_cannot_replace_query_or_authorize_next_chat(self):
        s = self.session()
        row = self.pending(s)
        s.send("searchDecision", serial=row["serial"], planId=row["planId"],
               allow=True, query="DOC_ONLY")
        s.decide(row, True)
        s.decide(row, False)
        self.public(s, 2, row)
        s.send("chat", text=sdk.TASK)
        fresh = self.offer(s, 4, "甲公司", "招聘")
        self.assertNotEqual(fresh["serial"], row["serial"])
        self.assertNotEqual(fresh["planId"], row["planId"])
        s.decide(row, True)
        s.decide(fresh, False)
        self.private(s, 5, previous_public=1)

    def test_wrong_target_missing_fields_and_non_boolean_approval_are_ignored(self):
        s = self.session()
        row = self.pending(s)
        valid = dict(serial=row["serial"], planId=row["planId"], allow=True)
        s.w.handle(dict(cmd="searchDecision", sid=row["sid"] + 1, **valid))
        for key in valid:
            s.send("searchDecision", **{k: v for k, v in valid.items() if k != key})
        for key, values in (
            ("serial", [row["serial"] + 1, float(row["serial"]), str(row["serial"]), True, None]),
            ("planId", ["other", "", 1, True, None, [row["planId"]]]),
            ("allow", [1, "true", "false", [True]]),
        ):
            for value in values:
                s.send("searchDecision", **{**valid, key: value})
        s.decide(row, False)
        self.private(s, 2)

    def test_false_like_values_do_not_consume_the_decision(self):
        s = self.session()
        row = self.pending(s)
        s.send("searchDecision", serial=row["serial"], planId=row["planId"])
        for value in (None, "", 0, [], {}):
            s.decide(row, value)
        s.decide(row, True)
        self.public(s, 2, row)

    def test_cancel_stage_and_context_changes_expire_pending_plan(self):
        documents = [
            dict(id="1", name="a", kind="prep", text="DOC_ONLY"),
            dict(id="2", name="b", kind="prep", text="MORE"),
        ]
        for cmd, fields in (
            ("cancel", dict(lane="chat")),
            ("start", dict(source="text")),
            ("context", dict(documents=[])),
            ("context", dict(documents=documents)),
        ):
            with self.subTest(cmd=cmd, fields=fields):
                s = self.session()
                row = self.pending(s)
                if cmd == "cancel":
                    fields["serial"] = row["serial"]
                s.send(cmd, **fields)
                s.decide(row, True)
                s.ended()
                self.assertEqual([r["serial"] for r in s.rows("chatCancelled")], [row["serial"]])
                self.assertFalse(s.rows("chatResult") or s.rows("chatFailed"))
                self.assertEqual((s.public_count(), len(s.starts)), (0, 1))

    def assert_expired_before_public_turn(self, cmd, **fields):
        s = self.session()
        thread = isolation.ThreadIsolation()
        self.addCleanup(thread.doCleanups)
        thread.setUp()
        s.agent.items = [dict(id=thread.start["model"], default=True, efforts=[])]
        row = self.pending(s)
        # 仅公开线程恢复真实的 _open 和 SDK 调度，暂扣 thread/start 回包。
        s.agent.home, s.agent.servers = thread.home, ()
        s.client.config.cwd = str(thread.cwd)
        del s.agent._open, s.client.call

        def wire(msg):
            if msg["method"] == "thread/start":
                s.calls.append(msg)
            else:
                s.write(msg)

        s.client._write_message = wire
        s.decide(row, True)
        s.wait(lambda: s.rpc("thread/start"))
        request, = s.rpc("thread/start")
        try:
            self.assertEqual(request["params"]["config"]["web_search"], "live")
            self.assertEqual(len(s.rpc("turn/start")), 1)  # 仅规划
            revision = s.w.rev
            s.send(cmd, **fields)
            if cmd == "start":
                self.assertTrue(s.w.active)
            else:
                self.assertGreater(s.w.rev, revision)
        finally:
            s.client._router.route_response(dict(id=request["id"], result=thread.start))
        s.ended()
        self.assertEqual([r["serial"] for r in s.rows("chatCancelled")], [row["serial"]])
        self.assertFalse(s.rows("chatResult") or s.rows("chatFailed"))
        self.assertEqual(len(s.rpc("turn/start")), 1)
        s.wait(lambda: any(r["params"]["threadId"] == thread.start["thread"]["id"]
                           for r in s.rpc("thread/unsubscribe")))

    def test_stage_change_while_public_thread_starts_prevents_turn(self):
        self.assert_expired_before_public_turn("start", source="text")

    def test_new_context_revision_while_public_thread_starts_prevents_turn(self):
        # 保留原资料，只增加新授权，排除原资料撤回引发的通用取消。
        self.assert_expired_before_public_turn("context", documents=[
            dict(id="1", name="a", kind="prep", text="DOC_ONLY"),
            dict(id="2", name="b", kind="prep", text="MORE"),
        ])

    @contextmanager
    def blocked_flush(self, s):
        # 恢复 SDK 的序列化和真实写锁，只在模拟 stdin 第一次刷新时停住。
        c = s.client
        del c.call, c._write_message
        held, release, expired = threading.Event(), threading.Event(), threading.Event()

        def flush():
            if not held.is_set():
                held.set()
                if not release.wait(3):
                    expired.set()

        c._proc = Mock()
        c._proc.stdin.write.side_effect = lambda line: s.write(json.loads(line))
        c._proc.stdin.flush.side_effect = flush
        try:
            yield held
        finally:
            release.set()
        self.assertFalse(expired.is_set(), "等待 SDK 写入时阻塞了 Workspace 命令")

    def add_document(self, s):
        current = s.rows("context")[-1]
        extra = dict(id="2", name="b", kind="prep", text="MORE")
        s.send("context", documents=[*current["documents"], extra])
        self.assertGreater(s.w.rev, current["rev"])

    @contextmanager
    def queued_write(self, s, submit):
        cleanup = s.client.call
        before = len(s.starts)
        with self.blocked_flush(s) as held:
            worker = s.agent._quiet(s.client.call, "thread/unsubscribe", {"threadId": "old"})
            self.assertTrue(held.wait(2))
            # 占锁的退订已收到回执。其余退订沿用替身，避免误把它们当作待写正文。
            s.client.call = cleanup
            submit()
            s.wait(lambda: s.client._router._response_waiters)
            self.assertEqual(len(s.starts), before)
            self.assertFalse(s.rpc("turn/steer"))
            yield
        worker.join(2)
        self.assertFalse(worker.is_alive())
        # 取消可先于工作线程返回。等实际写入或撤销后再断言，补充只对已写请求回执。
        s.wait(lambda: not s.client._router._response_waiters or s.rpc("turn/steer"))
        if s.rpc("turn/steer"):
            s.confirm()
        s.wait(lambda: not s.client._router._response_waiters)

    def private_request(self, s, stage):
        if stage == "plan":
            return lambda: s.send("chat", text=sdk.TASK)
        if stage == "answer":
            s.send("chat", text=sdk.TASK)
            s.at(1)
            return lambda: s.finish(1, sdk.plan())
        s.start()
        return lambda: s.web(2, sdk.OLD)

    def invalidate_chat(self, s, action):
        serial = s.w.chat_id
        if action == "reset":
            sid = s.w.sid
            s.send("reset")
            self.assertNotEqual(s.w.sid, sid)
            return
        if action == "cancel":
            s.send("cancel", lane="chat", serial=serial)
        else:
            s.send("context", documents=[])
            self.assertIn(serial, s.rows("invalidated")[-1]["chatSerials"])
        self.assertEqual(s.rows("chatCancelled")[-1]["serial"], serial)

    def test_queued_private_start_is_dropped_on_cancel_reset_or_revocation(self):
        for stage in ("plan", "answer", "synthesis"):
            for action in ("cancel", "reset", "revoke"):
                with self.subTest(stage=stage, action=action):
                    s = self.session()
                    submit = self.private_request(s, stage)
                    before = len(s.starts)
                    with self.queued_write(s, submit):
                        self.invalidate_chat(s, action)
                    s.ended()
                    self.assertEqual(len(s.starts), before)
                    self.assertFalse(s.rows("chatResult") or s.rows("chatFailed"))

    def test_queued_private_start_keeps_authorized_snapshot(self):
        for stage in ("plan", "answer", "synthesis"):
            for action in ("start", "add"):
                with self.subTest(stage=stage, action=action):
                    s = self.session()
                    submit = self.private_request(s, stage)
                    with self.queued_write(s, submit):
                        if action == "start":
                            s.send("start", source="text")
                            self.assertTrue(s.w.active)
                        else:
                            self.add_document(s)
                    if stage == "plan":
                        plan = s.at(1)
                        self.assertIn(sdk.TASK, plan)
                        self.assertNotIn("DOC_ONLY", plan)
                        s.finish(1, sdk.plan())
                    turn = 3 if stage == "synthesis" else 2
                    prompt = s.at(turn)
                    self.assertIn("DOC_ONLY", prompt)
                    self.assertNotIn("MORE", prompt)
                    if stage == "synthesis":
                        self.assertIn(sdk.OLD, prompt)
                    s.finish(turn, "原任务完成")
                    s.ended()
                    self.assertIn("原任务完成", s.rows("chatResult")[-1]["text"])
                    self.assertFalse(s.rows("chatCancelled"))

    def test_queued_replanning_replaces_old_input(self):
        for stage in ("plan", "answer", "synthesis"):
            with self.subTest(stage=stage):
                s = self.session()
                submit = self.private_request(s, stage)
                turn = len(s.starts) + 1
                with self.queued_write(s, submit):
                    s.steer()
                    s.wait(lambda: s.rows("steered"))
                # 先查实际出站顺序，旧轮即使立刻被中断也不能漏报。
                s.wait(lambda: str(turn) in s.starts)
                first = s.starts[str(turn)]
                self.assertIn("outputSchema", first)
                prompt = first["input"][0]["text"]
                self.assertIn(sdk.FIX, prompt)
                self.assertNotIn(sdk.OLD, prompt)
                s.at(turn)
                s.finish(turn, sdk.plan(question="请确认目标？"))
                s.ended()
                self.assertEqual(len(s.starts), turn)

    def test_queued_steer_rechecks_target_and_scope(self):
        for action in ("cancel", "reset", "revoke", "start", "add", "finished", "unchanged"):
            with self.subTest(action=action):
                s = self.session()
                s.start(search=False)
                with self.queued_write(s, s.steer):
                    if action == "start":
                        s.send("start", source="text")
                        self.assertTrue(s.w.active)
                    elif action == "add":
                        self.add_document(s)
                    elif action == "finished":
                        s.finish(2, "原任务完成")
                        s.wait(lambda: s.w._chat_run.finished)
                    elif action == "unchanged":
                        s.send("context", documents=s.rows("context")[-1]["documents"])
                    else:
                        self.invalidate_chat(s, action)
                s.w.steer_thread.join(2)
                self.assertFalse(s.w.steer_thread.is_alive())
                if action == "unchanged":
                    request, = s.rpc("turn/steer")
                    self.assertEqual(request["params"]["input"][0]["text"], sdk.FIX)
                    self.assertEqual(s.rows("steered")[-1]["text"], sdk.FIX)
                else:
                    self.assertFalse(s.rpc("turn/steer") or s.rows("steered"))
                if action in ("start", "add", "finished"):
                    self.assertEqual(s.rows("notice")[-1]["requestId"], "s")
                if action in ("start", "add", "unchanged"):
                    s.finish(2, "原任务完成")
                s.ended()
                if action in ("start", "add", "finished", "unchanged"):
                    self.assertEqual(s.rows("chatResult")[-1]["text"], "原任务完成")
                self.assertEqual(len(s.starts), 2)

    def test_queued_live_response_respects_revocation_and_correction(self):
        for action in ("cancel", "revoke", "correct"):
            with self.subTest(action=action):
                s = self.session()
                s.send("context", documents=[dict(id="1", name="a", kind="project", text="DOC")])
                s.send("start", source="text")
                s.send("turn", text="待修正原话")
                with self.queued_write(s, lambda: s.send("ask", action="cue", id=1)):
                    worker = s.w.timer
                    serial = s.rows("pending")[-1]["serial"]
                    if action == "correct":
                        s.send("correct", id=1, text="修正后的原话")
                    elif action == "revoke":
                        s.send("context", documents=[])
                    else:
                        s.send("cancel", lane="cue", serial=serial)
                    self.assertEqual(s.rows("cancelled")[-1]["serial"], serial)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(len(s.starts), 0)
                self.assertFalse(s.rows("result") or s.rows("failed"))

    def test_permission_expires_while_public_turn_waits_for_sdk_write_lock(self):
        for action in ("cancel", "revoke", "steer", "reset", "start", "add"):
            with self.subTest(action=action):
                s = self.session()
                row = self.pending(s)
                with self.blocked_flush(s) as held:
                    worker = s.agent._quiet(
                        s.client.call, "thread/unsubscribe", {"threadId": "old"}
                    )
                    self.assertTrue(held.wait(2))
                    s.decide(row, True)
                    # 退订已收到回执但仍占锁，公开 RPC 已登记，尚未到达 stdin。
                    s.wait(lambda: s.client._router._response_waiters)
                    self.assertEqual(s.public_count(), 1)
                    self.assertEqual(len(s.rpc("turn/start")), 1)
                    if action == "cancel":
                        s.send("cancel", lane="chat", serial=row["serial"])
                    elif action == "revoke":
                        s.send("context", documents=[])
                    elif action == "steer":
                        s.steer()
                    elif action == "reset":
                        s.send("reset")
                    elif action == "start":
                        s.send("start", source="text")
                        self.assertTrue(s.w.active)
                    else:
                        self.add_document(s)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                # 取消可能早于实际写线程返回，须等 SDK 清理在途请求后再检查。
                s.wait(lambda: not s.client._router._response_waiters)
                self.assertEqual([p["input"][0]["text"] for p in s.starts.values()
                                  if "outputSchema" not in p], [])
                if action == "steer":
                    self.assertEqual(s.rows("steered")[-1]["serial"], row["serial"])
                    self.assertIn(sdk.FIX, s.at(2))
                    revised = self.offer(s, 2, "联发科", "招聘")
                    self.assertNotEqual(revised["planId"], row["planId"])
                    s.decide(revised, False)
                    self.private(s, 3, previous_public=1)
                else:
                    s.ended()
                    self.assertFalse(s.rows("chatResult") or s.rows("chatFailed"))
                    if action == "reset":
                        self.assertNotEqual(s.w.sid, row["sid"])
                    else:
                        self.assertEqual(s.rows("chatCancelled")[-1]["serial"], row["serial"])

    def test_sent_public_turn_survives_stage_and_context_change_during_flush(self):
        s = self.session()
        row = self.pending(s)
        with self.blocked_flush(s) as held:
            s.decide(row, True)
            self.assertTrue(held.wait(2))
            self.assertEqual(s.starts["2"]["input"][0]["text"], row["query"])
            self.add_document(s)
            s.send("start", source="text")
            self.assertTrue(s.w.active)
            self.assertFalse(s.rows("chatCancelled"))
        self.public(s, 2, row)
        self.assertNotIn("MORE", s.starts["3"]["input"][0]["text"])

    def test_reset_and_close_release_waiter_and_ignore_late_permission(self):
        for action in ("reset", "close"):
            with self.subTest(action=action):
                s = self.session()
                row = self.pending(s)
                worker = s.w.chat_thread
                if action == "close":
                    s.w.close()
                else:
                    s.send("reset")
                    self.assertNotEqual(s.w.sid, row["sid"])
                s.decide(row, True)
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual((s.public_count(), len(s.starts)), (0, 1))
                self.assertFalse(s.rows("chatResult") or s.rows("chatFailed"))

    def test_timeout_fails_and_retry_needs_fresh_decision(self):
        s = self.session()
        s.w.SEARCH_CONFIRM_TIMEOUT = 0
        first = self.pending(s)
        s.ended()
        failure, = s.rows("chatFailed")
        self.assertEqual(failure["serial"], first["serial"])
        self.assertIn("超时", failure["message"])
        self.assertEqual((s.public_count(), len(s.starts)), (0, 1))
        s.w.SEARCH_CONFIRM_TIMEOUT = 5
        s.send("chat", retry=first["serial"])
        row = self.offer(s, 2, "甲公司", "招聘")
        self.assertNotEqual(first["planId"], row["planId"])
        s.decide(first, True)
        s.decide(row, False)
        self.private(s, 3)

    def test_public_failure_does_not_grant_another_attempt(self):
        s = self.session()
        first = self.pending(s)
        s.decide(first, True)
        self.assertEqual(s.at(2), first["query"])
        s.event(2, "error", willRetry=False,
                error=dict(message="synthetic", codexErrorInfo="serverOverloaded"))
        s.ended()
        failure, = s.rows("chatFailed")
        s.send("chat", retry=failure["serial"])
        row = self.offer(s, 3, "甲公司", "招聘")
        self.assertNotEqual(row["planId"], first["planId"])
        s.decide(first, True)
        s.decide(row, False)
        self.private(s, 4, previous_public=1)

    def test_legacy_client_uses_existing_material_without_waiting(self):
        s = self.session(search_confirmation=False)
        s.send("chat", text=sdk.TASK)
        s.at(1)
        s.finish(1, sdk.plan("甲公司", "招聘"))
        self.private(s, 2)
        self.assertFalse(s.rows("chatSearch"))
