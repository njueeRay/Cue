"""B3 合成回放。保留真实 SDK 序列化、写锁、回执和通知路由，只替换进程管道。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import Mock, patch

from engine import participant as api
from engine.workspace import Workspace
from tests import test_transport051 as events


class MemberRPC(unittest.TestCase):
    def setUp(self):
        self.agent = a = api.Participant()
        self.client = c = a.client = api._Client(approval_handler=api._deny)
        a.home, a.servers = Path('/synthetic'), ['synthetic']
        a.items = [dict(id='model', default=True, efforts=['low'], defaultEffort='low')]
        c.config.cwd = str(Path.cwd())
        c._proc = Mock()
        c._proc.stdin.write.side_effect = self.write
        self.calls, self.deferred, self.overrides = [], {}, {}
        self.thread_fields = {'turns': []}
        self.hold = None
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=4))
        self.addCleanup(c._router.fail_all, api.TransportClosedError())
        self.addCleanup(a.invalidate)

    def rpc(self, method):
        return [msg['params'] for msg in self.calls if msg['method'] == method]

    def write(self, line):
        msg = json.loads(line)
        self.calls.append(msg)
        method = msg['method']
        num = len(self.rpc(method))
        result = {}
        if method == 'thread/start':
            cwd = self.client.config.cwd
            result = dict(model=msg['params'].get('model', 'model'), modelProvider='openai',
                          cwd=cwd, instructionSources=[],
                          runtimeWorkspaceRoots=[], approvalPolicy='never',
                          sandbox=dict(type='readOnly', networkAccess=False),
                          thread=dict(id=f'th-{num}', cwd=cwd, modelProvider='openai', ephemeral=True))
            result.update(self.overrides)
            result['thread'].update(self.thread_fields)
        elif method == 'turn/start':
            result = dict(turn=dict(id=str(num), status='inProgress', items=[], itemsView='full'))
        receipt = dict(id=msg['id'], result=result)
        if self.hold == method:
            self.deferred[method] = receipt
        else:
            self.client._router.route_response(receipt)
        return len(line)

    def release(self):
        self.client._router.route_response(self.deferred.pop(self.hold))
        self.hold = None

    def wait(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate():
            if time.monotonic() >= deadline:
                self.fail([m['method'] for m in self.calls[-10:]])
            time.sleep(.002)

    def submit(self, prompt='评审｜甲', *, label='member', wait=True):
        cancel, seen = threading.Event(), []
        args = dict(model='model', effort='low', cancel=cancel, on_text=seen.append)
        if label == 'member':
            task = self.pool.submit(self.agent.member, prompt=prompt, **args)
        else:
            args.update(messages=[dict(role='user', text='PRIVATE')], documents=[], turns=[],
                        on_progress=lambda _: None, preference='STYLE_ONLY')
            if label == 'chat':
                task = self.pool.submit(self.agent.chat, text=prompt, skill='',
                                        research=api.web.Research(prompt, live=True), **args)
            else:
                task = self.pool.submit(self.agent.cue, action='cue', focus=dict(text=prompt, id=1),
                                        previous='', **args)
        if wait:
            self.wait(lambda: task.done() or self.agent.active.get(label, (None, None, None))[2] is cancel)
            if task.done():
                self.fail(task.result())
        return task, cancel, seen

    def emit(self, turn, *entries):
        thread = self.rpc('turn/start')[turn - 1]['threadId']
        for method, fields in entries:
            payload = dict(threadId=thread, turnId=str(turn))
            payload.update(fields)
            event = self.client._coerce_notification(method, payload)
            self.client._router.route_notification(event)

    def finish(self, turn, text):
        self.emit(turn, events.message(text=text), events.end(tid=str(turn)))

    def test_member_requires_explicit_empty_initial_turns(self):
        old = dict(id='old', status='completed', items=[], itemsView='full')
        for index, fields in enumerate(({'turns': [old]}, {}, {'turns': None}, {'turns': {}},
                                        {'turns': False}, {'turns': ''}), 1):
            self.thread_fields = fields
            task, _, seen = self.submit('MEMBER_ONLY', wait=False)
            self.wait(lambda: task.done() or self.rpc('turn/start'))
            self.assertEqual(self.rpc('turn/start'), [], fields)
            with self.assertRaisesRegex(RuntimeError, '成员线程'):
                task.result(2)
            self.wait(lambda: len(self.rpc('thread/unsubscribe')) == index)
            self.assertEqual(self.rpc('thread/unsubscribe')[-1], dict(threadId=f'th-{index}'))
            self.assertFalse(seen or self.agent.active or self.rpc('turn/interrupt'))

    def test_non_member_text_thread_keeps_previous_contract(self):
        self.thread_fields = {}
        lane = self.agent._open(self.client, 0, 'model', 'low', text_only=True)
        self.assertEqual(lane.thread, 'th-1')
        self.agent._drop(lane)
        self.wait(lambda: self.rpc('thread/unsubscribe'))
        self.assertEqual(self.rpc('thread/unsubscribe'), [dict(threadId='th-1')])

    def test_exact_body_fresh_thread_and_permissions(self):
        for index, body in enumerate(('评审｜仅甲\n"保留引号" ', '评审｜仅乙'), 1):
            task, _, seen = self.submit(body)
            opened = self.rpc('thread/start')[-1]
            self.assertTrue(opened['ephemeral'])
            self.assertEqual((opened['approvalPolicy'], opened['sandbox']), ('never', 'read-only'))
            for key in ('dynamicTools', 'runtimeWorkspaceRoots', 'environments', 'selectedCapabilityRoots'):
                self.assertEqual(opened[key], [])
            cfg = opened['config']
            self.assertEqual(cfg['web_search'], 'disabled')
            self.assertFalse(cfg['skills']['include_instructions'] or cfg['plugins']['_default']['enabled'])
            self.assertFalse(cfg['mcp_servers']['synthetic']['enabled'])
            self.assertNotIn('私人沟通', opened['baseInstructions'])
            self.assertEqual(self.rpc('turn/start')[-1], dict(
                threadId=f'th-{index}', model='model', effort='low', environments=[],
                input=[dict(type='text', text=body)]))
            self.emit(index, events.message('meta', phase='commentary', text='不可见'),
                      events.message(), events.delta('答'))
            self.finish(index, f'答{index}')
            self.assertEqual(task.result(2), f'答{index}')
            self.assertEqual(seen, ['答', f'答{index}'])
        self.wait(lambda: len(self.rpc('thread/unsubscribe')) == 2)
        self.assertCountEqual(self.rpc('thread/unsubscribe'), [dict(threadId='th-1'), dict(threadId='th-2')])
        self.assertEqual(len(self.calls), 6)
        self.assertFalse(self.agent.work or self.agent.live or self.agent.active)

    def test_duplicate_private_id_never_gets_member_body_or_unsubscribe(self):
        chat, _, private = self.submit('CHAT_ONLY', label='chat')
        self.thread_fields['id'] = 'th-1'
        member, _, seen = self.submit('MEMBER_ONLY', wait=False)
        self.wait(lambda: member.done() or len(self.rpc('turn/start')) > 1)
        self.assertNotIn('MEMBER_ONLY', str(self.calls))
        with self.assertRaisesRegex(RuntimeError, '重复'):
            member.result(2)
        self.assertFalse(seen or self.rpc('thread/unsubscribe') or self.rpc('turn/interrupt'))
        self.finish(1, '私答')
        self.assertEqual((chat.result(2), private), ('私答', ['私答']))
        self.assertEqual(self.agent.work.thread, 'th-1')

        # 回执还带有错误权限时，也不能走「新线程校验失败」的退订路径。
        self.overrides['approvalPolicy'] = 'on-request'
        with self.assertRaisesRegex(RuntimeError, '重复'):
            self.agent.member(prompt='重试', model='', effort='', cancel=threading.Event(), on_text=self.fail)
        self.assertFalse(self.rpc('thread/unsubscribe'))
        self.overrides.clear()
        del self.thread_fields['id']
        fresh, _, _ = self.submit('获准新轮')
        self.finish(2, '成员答')
        self.assertEqual(fresh.result(2), '成员答')
        self.wait(lambda: self.rpc('thread/unsubscribe'))
        self.assertEqual(self.rpc('thread/unsubscribe'), [dict(threadId='th-4')])

    def test_duplicate_id_after_unsubscribe_and_reset_stays_retired(self):
        member, _, _ = self.submit()
        self.finish(1, '甲答')
        self.assertEqual(member.result(2), '甲答')
        self.wait(lambda: self.rpc('thread/unsubscribe'))
        self.agent.reset()
        self.thread_fields['id'] = 'th-1'
        for options in ({'text_only': True}, {'live': True}, {'planning': True}, {'public': True}, {}):
            with self.subTest(options=options), self.assertRaisesRegex(RuntimeError, '重复'):
                self.agent._open(self.client, self.agent.version, 'model', 'low', **options)
        self.assertEqual(self.rpc('thread/unsubscribe'), [dict(threadId='th-1')])
        self.assertEqual(len(self.rpc('turn/start')), 1)

    def test_uuid_alias_cannot_retire_original_or_be_reused_for_member(self):
        original = '01ab0000-1234-7000-8123-000000000000'
        self.thread_fields['id'] = original
        live = self.agent._open(self.client, 0, 'model', 'low', live=True)
        for alias in (original.upper(), original.replace('-', ''), '{' + original + '}', 'urn:uuid:' + original):
            self.thread_fields['id'] = alias
            with self.subTest(alias=alias), self.assertRaisesRegex(RuntimeError, '重复'):
                self.agent._open(self.client, 0, 'model', 'low', text_only=True)
        self.assertFalse(self.rpc('thread/unsubscribe'))
        self.agent._drop(live)
        self.wait(lambda: self.rpc('thread/unsubscribe'))
        self.assertEqual(self.rpc('thread/unsubscribe'), [dict(threadId=original)])

    def test_concurrent_new_threads_have_only_one_owner(self):
        self.thread_fields['id'] = 'same'
        barrier = threading.Barrier(2)

        def start(text_only):
            barrier.wait(timeout=2)
            return self.agent._open(self.client, 0, 'model', 'low', text_only=text_only)

        both = [self.pool.submit(start, value) for value in (True, False)]
        winner, = [task.result() for task in both if task.exception(2) is None]
        loser, = [task.exception() for task in both if task.exception() is not None]
        self.assertRegex(str(loser), '重复')
        self.assertFalse(self.rpc('thread/unsubscribe'))
        self.agent._drop(winner)
        self.wait(lambda: self.rpc('thread/unsubscribe'))
        self.assertEqual(self.rpc('thread/unsubscribe'), [dict(threadId='same')])

    def test_late_duplicate_cannot_unsubscribe_active_live_thread(self):
        live, _, scene = self.submit('LIVE_ONLY', label='live')
        self.thread_fields['id'] = 'th-1'
        self.hold = 'thread/start'
        c = self.client
        c._rpc_timeout = .2
        c._rpc_slots = threading.BoundedSemaphore(1)
        task, _, seen = self.submit(wait=False)
        with self.assertRaisesRegex(RuntimeError, '超时'):
            task.result(2)
        # 工作线程退出前会同步执行迟到回收回调，确认没有排入异步退订。
        with patch.object(c, '_submit', wraps=c._submit) as submit:
            self.release()
            self.assertTrue(c._rpc_slots.acquire(timeout=1))
            c._rpc_slots.release()
            submit.assert_not_called()
        self.assertFalse(seen or self.rpc('thread/unsubscribe'))
        self.finish(1, '现场答')
        self.assertEqual((live.result(2), scene), ('现场答', ['现场答']))

    def test_same_name_interleave_leave_disconnect_and_quota(self):
        # 两位同名成员顺序发言，私人问答和现场一直可用。四类各十次。
        members, interruptions = [], []
        for case, error in [('交错', ''), ('退出', '已停止'), ('断流', '回答流中断'), ('限额', '上限')]:
            for repeat in range(10):
                with self.subTest(case=case, repeat=repeat):
                    start = len(self.rpc('turn/start'))
                    chat, _, private = self.submit('CHAT_ONLY', label='chat')
                    live, _, scene = self.submit('LIVE_ONLY', label='live')
                    first, cancel, seen = self.submit('评审｜甲')
                    a, b = start + 3, start + 4
                    self.emit(a, events.message(), events.delta('甲'))
                    self.emit(start + 1, events.message(), events.delta('私'))
                    self.wait(lambda: seen and private)
                    if case == '交错':
                        self.finish(a, '甲答')
                        self.assertEqual(first.result(2), '甲答')
                    else:
                        if case == '退出':
                            interruptions.append(dict(threadId=self.rpc('turn/start')[a - 1]['threadId'], turnId=str(a)))
                            cancel.set()
                        else:
                            code = {'responseStreamDisconnected': {}} if case == '断流' else 'usageLimitExceeded'
                            self.emit(a, events.failure(code, message='SYNTHETIC'))
                        with self.assertRaisesRegex(RuntimeError, error):
                            first.result(2)
                    second, _, other = self.submit('评审｜乙')
                    old = self.rpc('turn/start')[a - 1]['threadId']
                    self.assertNotEqual(old, self.rpc('turn/start')[b - 1]['threadId'])
                    self.finish(a, '旧甲')
                    self.emit(b, events.note('item/completed', threadId=old, **events.message(text='串答')[1]))
                    self.finish(start + 2, '现场')
                    self.finish(b, '乙答')
                    self.finish(start + 1, '私答')
                    self.assertEqual((second.result(2), live.result(2), chat.result(2)), ('乙答', '现场', '私答'))
                    self.assertEqual((seen, other, private, scene),
                                     (['甲'] if error else ['甲', '甲答'], ['乙答'], ['私', '私答'], ['现场']))
                    turns = self.rpc('turn/start')
                    self.assertEqual(len(turns), b)
                    for turn, name in ((a, '甲'), (b, '乙')):
                        members.append(turns[turn - 1]['threadId'])
                        self.assertEqual(turns[turn - 1]['input'], [dict(type='text', text='评审｜' + name)])
                    self.assertFalse(self.agent.active or self.client._router._turn_notifications)
        self.assertEqual(len(set(members)), 80)
        # 私聊重建前缀时也会退订，只统计本次成员的 80 个独立线程。
        def retired():
            return [r['threadId'] for r in self.rpc('thread/unsubscribe') if r['threadId'] in members]

        self.wait(lambda: len(retired()) == 80)
        self.assertCountEqual(retired(), members)
        self.assertEqual(self.rpc('turn/interrupt'), interruptions)
        self.assertFalse(self.rpc('turn/steer'))

    def test_cancel_while_queued_for_sdk_write(self):
        self.hold = 'thread/start'
        task, cancel, seen = self.submit(wait=False)
        self.wait(lambda: self.deferred)
        router = self.client._router
        # 线程已就绪，等到正文已登记 waiter 且确实在等同一把 SDK 写锁。
        with self.client._lock:
            self.release()
            self.wait(lambda: router._pending_turn_requests and router._response_waiters)
            cancel.set()
            with self.assertRaisesRegex(RuntimeError, '已停止'):
                task.result(2)
        self.wait(lambda: self.rpc('thread/unsubscribe') and not router._response_waiters)
        self.assertFalse(seen or self.rpc('turn/start') or self.rpc('turn/interrupt'))
        self.assertNotIn('评审', str(self.calls))

    def test_room_document_revoked_at_write_then_next_same_name_member(self):
        rows = []
        w = Workspace(rows.append, agent=self.agent, history=Mock())
        self.addCleanup(w.close)

        def room(op, **fields):
            rid = str(len(rows))
            w.handle(dict(cmd='room', sid=w.sid, op=op, requestId=rid, **fields))
            ack, = [r for r in rows if r['event'] == 'roomAck' and r['requestId'] == rid]
            self.assertTrue(ack['ok'], ack)
            return ack

        doc = dict(id='one', kind='project', name='资料', text='REVOKED_DOC')
        w.handle(dict(cmd='context', sid=w.sid, documents=[doc], goal='PRIVATE_GOAL'))
        a = room('join', name='评审', role='甲', revision=w.rev, docs=['one'])['id']
        b = room('join', name='评审', role='乙', revision=w.rev, docs=[])['id']
        self.hold = 'thread/start'
        first = room('send', targets=[a], replyTo=a, text='REVOKED_BODY')
        self.wait(lambda: self.deferred)
        second = room('send', targets=[b], replyTo=b, text='ALLOWED_BODY')
        router = self.client._router
        with self.client._lock:
            self.release()
            self.wait(lambda: router._pending_turn_requests and router._response_waiters)
            w.handle(dict(cmd='context', sid=w.sid, documents=[]))
        self.wait(lambda: 'member' in self.agent.active)
        sent, = self.rpc('turn/start')
        self.assertIn('ALLOWED_BODY', sent['input'][0]['text'])
        for marker in ('REVOKED_DOC', 'REVOKED_BODY', 'PRIVATE_GOAL'):
            self.assertNotIn(marker, str(self.calls))
        self.finish(1, '乙答')
        self.wait(lambda: not w.room._running)
        terminal = [(r['id'], r['serial'], r['status']) for r in rows
                    if r['event'] == 'roomReply' and r['status'] in ('done', 'failed', 'cancelled')]
        self.assertEqual(terminal, [(a, first['serial'], 'cancelled'), (b, second['serial'], 'done')])
        self.assertEqual(len(self.rpc('turn/start')), 1)

    def test_late_turn_ack_is_interrupted_after_timeout(self):
        self.client._rpc_timeout = .25
        self.hold = 'turn/start'
        task, _, seen = self.submit(wait=False)
        with self.assertRaisesRegex(RuntimeError, '启动回执超时'):
            task.result(2)
        self.release()
        self.wait(lambda: self.rpc('turn/interrupt') and self.rpc('thread/unsubscribe'))
        self.assertEqual(self.rpc('turn/interrupt'), [dict(threadId='th-1', turnId='1')])
        self.assertEqual(len(self.rpc('turn/start')), 1)
        self.assertFalse(seen or self.client._router._turn_notifications or self.agent.active)

    def test_second_submission_cannot_race_an_unacknowledged_start(self):
        self.hold = 'turn/start'
        task, cancel, seen = self.submit(wait=False)
        self.wait(lambda: self.deferred)
        late = self.deferred.pop(self.hold)
        self.hold = None
        duplicate, _, _ = self.submit(wait=False)
        self.wait(lambda: duplicate.done() or len(self.rpc('turn/start')) > 1)
        self.assertEqual(len(self.rpc('turn/start')), 1)
        with self.assertRaises(RuntimeError):
            duplicate.result(2)
        cancel.set()
        # 撤权后下一位可立即接手，旧回执只清理对应轮次。
        replacement, _, other = self.submit('评审｜乙')
        self.client._router.route_response(late)
        with self.assertRaisesRegex(RuntimeError, '已停止'):
            task.result(2)
        self.wait(lambda: self.rpc('turn/interrupt'))
        self.assertEqual(self.rpc('turn/interrupt'), [dict(threadId='th-1', turnId='1')])
        self.finish(1, '旧答')
        self.finish(2, '乙答')
        self.assertEqual((replacement.result(2), seen, other), ('乙答', [], ['乙答']))

    def test_transport_closed_does_not_replay_or_report_partial_as_final(self):
        task, _, seen = self.submit()
        self.emit(1, events.message(), events.delta('半句'))
        self.wait(lambda: seen)
        self.client._router.fail_all(api.TransportClosedError('SYNTHETIC'))
        with self.assertRaisesRegex(RuntimeError, '连接已关闭'):
            task.result(2)
        self.finish(1, '迟到')
        self.assertEqual(seen, ['半句'])
        self.assertEqual(len(self.rpc('turn/start')), 1)
        self.assertFalse(self.client._router._turn_notifications or self.agent.active)

    def test_no_progress_uses_chat_deadline_and_native_interrupt(self):
        task, _, seen = self.submit()
        with patch.object(api, 'time', Mock(monotonic=Mock(return_value=time.monotonic() + 151))):
            with self.assertRaisesRegex(RuntimeError, '150 秒'):
                task.result(2)
        self.wait(lambda: self.rpc('turn/interrupt') and self.rpc('thread/unsubscribe'))
        self.assertEqual(self.rpc('turn/interrupt'), [dict(threadId='th-1', turnId='1')])
        self.assertFalse(seen or self.agent.active)

    def test_invalid_permissions_rejected_before_body(self):
        for change in (dict(approvalPolicy='on-request'), dict(runtimeWorkspaceRoots=['/synthetic']),
                       dict(sandbox=dict(type='readOnly', networkAccess=True)),
                       dict(instructionSources=['/untrusted/AGENTS.md']), dict(model='wrong-model')):
            self.overrides = change
            with self.assertRaisesRegex(RuntimeError, 'Codex'):
                self.agent.member(prompt='评审', model='', effort='', cancel=threading.Event(), on_text=self.fail)
        self.wait(lambda: len(self.rpc('thread/unsubscribe')) == 5)
        self.assertFalse(self.rpc('turn/start'))

    def test_allowed_global_instructions_do_not_attach_private_context(self):
        self.overrides['instructionSources'] = [str(self.agent.home / 'AGENTS.md')]
        private, _, _ = self.submit('PRIVATE_ONLY', label='chat')
        self.finish(1, '私答')
        private.result(2)
        member, _, _ = self.submit('MEMBER_ONLY')
        self.assertEqual(self.rpc('turn/start')[-1]['input'], [dict(type='text', text='MEMBER_ONLY')])
        self.finish(2, '成员答')
        self.assertEqual(member.result(2), '成员答')

    def test_forbidden_activity_interrupts_only_member(self):
        chat, _, private = self.submit('CHAT_ONLY', label='chat')
        for turn, tag in enumerate(('webSearch', 'commandExecution', 'mcpToolCall', 'collabAgentToolCall'), 2):
            task, _, seen = self.submit()
            self.emit(turn, events.note('item/started', item=dict(id='x', type=tag), startedAtMs=0))
            with self.assertRaisesRegex(RuntimeError, '未授权'):
                task.result(2)
            self.finish(turn, '迟到')
            self.assertFalse(seen)
            self.wait(lambda: len(self.rpc('turn/interrupt')) == turn - 1)
            self.assertEqual(self.rpc('turn/interrupt')[-1], dict(threadId=f'th-{turn}', turnId=str(turn)))
        self.finish(1, '私答')
        self.assertEqual((chat.result(2), private), ('私答', ['私答']))

    def test_preflight_cancel_blank_and_unsupported_options_do_not_open(self):
        for stopped, body, model, effort in [(True, '甲', '', ''), (False, ' ', '', ''),
                                              (False, '甲', 'missing', ''), (False, '甲', '', 'bad')]:
            cancel = threading.Event()
            if stopped:
                cancel.set()
            with self.assertRaises(RuntimeError):
                self.agent.member(prompt=body, model=model, effort=effort, cancel=cancel, on_text=self.fail)
        self.assertEqual(self.calls, [])
