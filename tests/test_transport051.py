"""只在内存中投递 0.177.4 通知。禁止启动进程、连接账号或发送真实请求。"""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openai_codex.errors import TransportClosedError, map_jsonrpc_error
from engine import participant as api


def note(method, **params):
    return method, params


def message(key='a', text=None, phase='final_answer'):
    item = dict(type='agentMessage', id=key, phase=phase, text=text or '')
    if text is None:
        return note('item/started', item=item, startedAtMs=0)
    return note('item/completed', item=item, completedAtMs=1)


def search(url=None):
    item = dict(id='s', type='webSearch', query='sample')
    if not url:
        return note('item/started', item=item, startedAtMs=0)
    item['results'] = [{'url': url}]
    return note('item/completed', item=item, completedAtMs=1)


def delta(text, key='a', **kwargs):
    return note('item/agentMessage/delta', itemId=key, delta=text, **kwargs)


def failure(code, retry=False, message='sample'):
    return note('error', error=dict(codexErrorInfo=code, message=message), willRetry=retry)


def end(status='completed', error=None, tid='turn'):
    return note('turn/completed', turn=dict(id=tid, status=status, items=[], itemsView='full', error=error))


RETRY = failure({'responseStreamDisconnected': {}}, retry=True)


class Transport(unittest.TestCase):
    def setUp(self):
        self.agent = api.Participant()
        self.client = self.agent.client = api._Client()
        self.lane = api._Lane(self.client, 'thread', '', '', 0)
        self.cancel = threading.Event()
        self.text, self.steps = [], []
        self.agent._quiet = lambda f, *a: f(*a)
        self.client._write_message = Mock(side_effect=self.respond)
        self.client.close = Mock(side_effect=AssertionError('不应关闭共享客户端'))
        self.client.unregister_turn_notifications = Mock(wraps=self.client.unregister_turn_notifications)
        self.now = 0
        self.enterContext(patch.object(api, 'time', SimpleNamespace(monotonic=lambda: self.now)))

    def respond(self, msg):
        self.assertIn(msg['method'], ('turn/start', 'turn/interrupt'))
        result = {}
        if msg['method'] == 'turn/start':
            result = {'turn': dict(id='turn', status='inProgress', items=[], itemsView='full')}
        self.client._router.route_response({'id': msg['id'], 'result': result})

    def event(self, entry):
        method, params = entry
        data = {'threadId': 'thread', **params}
        if method != 'turn/completed':
            data.setdefault('turnId', 'turn')
        return self.client._coerce_notification(method, data)

    def play(self, *events, label='chat'):
        if events:
            script = iter(events)

            def read(tid):
                self.assertEqual(tid, 'turn')
                event = next(script)
                if callable(event):
                    event = event()
                if isinstance(event, BaseException):
                    raise event
                return self.event(event)

            self.client.next_turn_notification = read
        return self.agent._execute(self.agent._run, self.lane, label, 'sample', None,
                                   self.cancel, self.text.append, self.steps.append)

    def at(self, second, entry):
        def tick():
            self.now = second
            return entry
        return tick

    def assert_closed(self, interrupted=False):
        expected = ['turn/start'] + (['turn/interrupt'] if interrupted else [])
        requests = [c.args[0] for c in self.client._write_message.call_args_list]
        self.assertEqual([r['method'] for r in requests], expected)
        if interrupted:
            self.assertEqual(requests[-1]['params'], {'threadId': 'thread', 'turnId': 'turn'})
        self.client.unregister_turn_notifications.assert_called_once_with('turn')
        self.assertNotIn('chat', self.agent.active)
        self.assertNotIn('turn', self.client._router._turn_notifications)
        self.client.close.assert_not_called()

    def test_progress_extends_chat_including_private_reasoning(self):
        thought = note('item/reasoning/summaryTextDelta', itemId='r', summaryIndex=0, delta='hidden')
        self.assertEqual(self.play(self.at(140, thought), self.at(180, message()),
                                   self.at(250, delta('甲')), self.at(390, delta('乙')),
                                   message(text='甲乙'), self.at(410, end())), '甲乙')
        self.assertEqual(self.text, ['甲', '甲乙'])
        self.assert_closed()

    def test_stall_with_heartbeats_retry_and_stale_data(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 回答连续 150 秒没有进展，已超时。$'):
            self.play(message(), self.at(1, delta('片段')), self.at(60, RETRY),
                      self.at(70, note('ping')), self.at(90, delta('迟到')),
                      self.at(110, delta('越界', threadId='other')),
                      self.at(140, RETRY), self.at(151, end()))
        self.assertEqual(self.text, ['片段'])
        self.assert_closed(interrupted=True)

    def test_progress_never_lifts_absolute_limit(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 回答超时，已达到 10 分钟上限。$'):
            self.play(message(), *(self.at(t, delta('字')) for t in range(100, 601, 100)))
        self.assertEqual(self.text[-1], '字' * 5)
        self.assert_closed(interrupted=True)

    def test_live_stays_bounded(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 现场回答超时，已达到 35 秒上限。$'):
            self.play(message(), self.at(33, delta('现场')), self.at(35, end()), label='live')
        self.assertNotIn('live', self.agent.active)
        self.assert_closed(interrupted=True)

    def test_retry_keeps_preview_when_second_attempt_fails(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 回答流中断，未收到完整回答。$'):
            self.play(message(), delta('已有片段'), RETRY, message('b'), delta('新', 'b'),
                      failure({'responseStreamDisconnected': {}}))
        self.assertEqual(self.text, ['已有片段'])
        self.assertEqual(len(self.steps), 1)
        self.assert_closed()

    def test_unexpected_search_on_private_lane_interrupts(self):
        with self.assertRaisesRegex(RuntimeError, '未授权'):
            self.play(search(), message(text='不应交付'), end())
        self.assertEqual(self.text, [])
        self.assert_closed(interrupted=True)

    def test_public_search_cannot_execute_commands(self):
        self.lane.public = True
        blocked = note('item/completed',item=dict(id='c',type='commandExecution'))
        with self.assertRaisesRegex(RuntimeError, '未授权'):
            self.play(search(), blocked, message(text='不应交付'), end())
        self.assert_closed(interrupted=True)

    def test_hidden_activity_in_terminal_items_is_rejected(self):
        method, params = end()
        params['turn']['items'] = [dict(type='mcpToolCall', id='a')]
        with self.assertRaisesRegex(RuntimeError, '未授权'):
            self.play(message('z','不应交付',None), (method,params))
        self.assertEqual(self.text, [])

    def test_unphased_draft_later_marked_as_commentary_never_streams(self):
        result = self.play(message(phase=None),delta('内部过程'),message('a','内部过程','commentary'),
                           message('b'),delta('答','b'),message('b','答复'),end())
        self.assertEqual(result,'答复')
        self.assertEqual(self.text,['答','答复'])

    def test_retry_same_id_no_stale_delta_or_completion(self):
        reply = self.play(message(), delta('上一版'), RETRY, delta('过期'), message(text='过期'),
                          message(), delta('新'), message(text='新稿'), delta('迟到'), end())
        self.assertEqual(reply, '新稿')
        self.assertEqual(self.text, ['上一版', '新稿'])
        self.assert_closed()

    def test_retry_cannot_promote_previous_draft(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 没有返回可读回答，请重试。$'):
            self.play(message(), delta('仅预览'), RETRY, end())
        self.assertEqual(self.text, ['仅预览'])
        self.assert_closed()

    def test_retry_resets_search_and_sources_even_for_same_ids(self):
        self.lane.public = True
        reply = self.play(search(), search('https://old.example'), message(), delta('旧'),
                          RETRY, search('https://late.example'), search(), search('https://new.example'),
                          message(), delta('新'), message(text='新 https://new.example'), end())
        self.assertEqual(reply, '新 https://new.example')
        self.assertEqual(self.lane.sources, ('https://new.example',))
        self.assertEqual(self.text, ['旧', '新', reply])
        self.assert_closed()

    def test_cannot_fill_missing_citations_with_search_candidates(self):
        self.lane.public = True
        with self.assertRaisesRegex(RuntimeError, '没有引用可与工具记录核对的地址'):
            self.play(search(), search('https://genuine.example'), message(),
                      message(text='新 https://invented.example'), end())
        self.assert_closed()

    def test_completed_search_without_source_is_not_verified(self):
        self.lane.public = True
        completed = note('item/completed', item=dict(type='webSearch', id='s', query='sample'), completedAtMs=1)
        with self.assertRaisesRegex(RuntimeError, '没有返回可核对的来源地址'):
            self.play(search(), completed, message(), message(text='https://invented.example'), end())
        self.assert_closed()

    def test_old_search_does_not_authorize_retry(self):
        self.lane.public = True
        with self.assertRaisesRegex(RuntimeError, '^Codex 没有执行本次搜索，请重试或换一个模型。$'):
            self.play(search(), search('https://old.example'), RETRY, search(),
                      message(), message(text='无依据'), end())
        self.assertEqual(self.text, [])
        self.assert_closed()

    def test_delayed_search_completion_after_retry_is_not_evidence(self):
        self.lane.public = True
        with self.assertRaisesRegex(RuntimeError, '^Codex 没有执行本次搜索，请重试或换一个模型。$'):
            self.play(search(), RETRY, search('https://late.example'), message(), message(text='无依据'), end())
        self.assertEqual(self.text, [])
        self.assert_closed()

    def test_isolation_and_unknown_notification_wrapper(self):
        reply = self.play(message('c', phase='commentary'), delta('过程', 'c'),
                          message('p', '阶段', 'partial_answer'), message(),
                          delta('错线程', threadId='other'), delta('错轮', turnId='old'),
                          end('failed', tid='old'), delta('正确'), message(text='正确'), end())
        self.assertEqual(reply, '正确')
        self.assertEqual(self.text, ['正确'])
        self.assert_closed()

    def test_error_and_partial_text_are_not_success(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 服务繁忙，请稍后重试。$'):
            self.play(message(), delta('半句'), end(error={'message': 'sample', 'codexErrorInfo': 'serverOverloaded'}))
        self.assertEqual(self.text, ['半句'])
        self.assert_closed()

    def test_interrupted_is_not_network(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 已中断本轮生成，未收到完整回答。$'):
            self.play(message(), delta('半句'), end('interrupted'))
        self.assertEqual(self.text, ['半句'])
        self.assert_closed()

    def test_cancel_during_start_receipt(self):
        interrupted = threading.Event()
        def late(msg):
            self.cancel.set()
            self.respond(msg)
            if msg['method'] == 'turn/interrupt':
                interrupted.set()
        self.client._write_message.side_effect = late
        with self.assertRaisesRegex(RuntimeError, '^已停止。$'):
            self.play()
        self.assertTrue(interrupted.wait(1))
        self.assert_closed(interrupted=True)

    def test_replaced_owner_rejects_callbacks_and_survives_cleanup(self):
        newer = self.lane, 'new-turn', threading.Event()

        def replace():
            self.agent.active['chat'] = newer
            return delta('迟到')

        with self.assertRaisesRegex(RuntimeError, '^已停止。$'):
            self.play(message(), replace)
        self.assertIs(self.agent.active.pop('chat'), newer)
        self.assertEqual(self.text, [])
        self.assert_closed(interrupted=True)

    def test_cancel_wakes_sdk_read_without_interrupt_response_or_shared_close(self):
        c = self.client
        c.register_turn_notifications('live')
        waiting = threading.Event()
        read = c.next_turn_notification
        self.agent._quiet = api.Participant._quiet
        interrupted = threading.Event()
        pending = []

        def hold_interrupt(msg):
            if msg['method'] == 'turn/interrupt':
                pending.append(msg)
                interrupted.set()
            else:
                self.respond(msg)

        c._write_message.side_effect = hold_interrupt

        def block(tid):
            waiting.set()
            return read(tid)

        c.next_turn_notification = block
        result = []

        def run():
            try:
                self.play()
            except RuntimeError as exc:
                result.append(str(exc))

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        try:
            self.assertTrue(waiting.wait(1))
            self.cancel.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertTrue(interrupted.wait(1))
            self.assertEqual(result, ['已停止。'])
            self.assert_closed(interrupted=True)
            live = self.event(delta('并行', turnId='live', threadId='other'))
            c._router.route_notification(live)
            self.assertIs(read('live'), live)
        finally:
            for msg in pending:
                self.respond(msg)
            c._router.fail_all(TransportClosedError())
            c.unregister_turn_notifications('live')
            worker.join(1)

    def test_rpc_expiration_late_receipt_does_not_restart_turn(self):
        c = self.client
        pending = []
        interrupted = threading.Event()

        def wire(msg):
            if msg['method'] == 'turn/start':
                pending.append(msg)
            else:
                self.respond(msg)
                interrupted.set()

        c._write_message.side_effect = wire
        c._rpc_timeout = .08
        with patch.object(api, 'time', time):
            with self.assertRaisesRegex(RuntimeError, '^Codex 启动回执超时，无法确认本轮是否已开始，未自动重发。$'):
                self.play()
        self.assertEqual(len(pending), 1)
        c.unregister_turn_notifications.assert_not_called()
        self.respond(pending[0])
        self.assertTrue(interrupted.wait(1))
        self.assert_closed(interrupted=True)
        self.assertFalse(self.agent.active)

    def test_deltas_and_turn_snapshot_are_not_item_completion(self):
        terminal = end()
        terminal[1]['turn']['items'] = [message(text='快照')[1]['item']]
        with self.assertRaisesRegex(RuntimeError, '^Codex 没有返回可读回答，请重试。$'):
            self.play(message(), delta('尚未完成'), terminal)
        self.assertEqual(self.text, ['尚未完成'])
        self.assert_closed()

    def test_last_completed_final_wins_over_unphased_and_unfinished(self):
        result = self.play(message('a', '甲'), message('b', '乙'), message('c', phase=None),
                           delta('覆盖', 'c'), message('c', '覆盖', None), message('d'), delta('草稿', 'd'), end())
        self.assertEqual(result, '乙')
        self.assertNotIn('覆盖', self.text)
        self.assertEqual(self.text[-1], '乙')
        self.assert_closed()

    def test_unphased_completed_fallback_only(self):
        self.assertEqual(self.play(message('a', '一', None), message('b', '二', None),
                                   message('c', '说明', 'commentary'), end()), '二')
        self.assert_closed()

    def test_interleaved_old_draft_cannot_overwrite_final(self):
        reply = self.play(message('old', phase=None), message('final', '定稿'),
                          delta('迟到的旧稿', 'old'), message('old', '迟到', None), end())
        self.assertEqual(reply, '定稿')
        self.assertEqual(self.text, ['定稿'])
        self.assert_closed()

    def test_failed_turn_never_commits_even_a_completed_item(self):
        error = {'message': 'sample', 'codexErrorInfo': 'usageLimitExceeded'}
        with self.assertRaisesRegex(RuntimeError, '^Codex 当前用量或预算已达上限，请检查剩余额度。$'):
            self.play(message(text='仅预览'), end('failed', error))
        self.assertEqual(self.text, ['仅预览'])
        self.assert_closed()

    def test_retry_cannot_use_completed_final_or_delayed_unseen_item(self):
        with self.assertRaisesRegex(RuntimeError, '^Codex 没有返回可读回答，请重试。$'):
            self.play(message(text='上次'), RETRY, message('late', '迟到'), end())
        self.assertEqual(self.text, ['上次'])
        self.assert_closed()

    def test_call_preserves_raw_thread_fields(self):
        data = {'thread': {'id': 't', 'extra': None}, 'newField': None, 'empty': [], 'v': False}
        def wire(msg):
            self.client._router.route_response({'id': msg['id'], 'result': data})
        self.client._write_message.side_effect = wire
        self.assertEqual(self.client.call('thread/start', {'ephemeral': True}), data)
        self.client._write_message.assert_called_once()

    def test_blocked_write_bounded_and_late_thread_unsubscribed(self):
        c = self.client
        release, done = threading.Event(), threading.Event()

        def wire(msg):
            if msg['method'] == 'thread/start':
                release.wait(2)
                c._router.route_response({'id': msg['id'], 'result': {'thread': {'id': 'late'}}})
            else:
                c._router.route_response({'id': msg['id'], 'result': {}})
                done.set()

        c._write_message.side_effect = wire
        c._rpc_timeout = .05
        try:
            with self.assertRaisesRegex(TimeoutError, '^thread/start$'):
                c.call('thread/start', {})
            self.assertFalse(done.is_set())
        finally:
            release.set()
        self.assertTrue(done.wait(1))
        self.assertEqual([(x.args[0]['method'], x.args[0]['params']) for x in c._write_message.call_args_list],
                         [('thread/start', {}), ('thread/unsubscribe', {'threadId': 'late'})])
        c.close.assert_not_called()

    def test_cancel_while_write_is_blocked_then_clean_late_turn(self):
        c = self.client
        release, done = threading.Event(), threading.Event()
        def wire(msg):
            if msg['method'] == 'turn/start':
                self.cancel.set()
                release.wait(2)
                self.respond(msg)
            else:
                self.respond(msg)
                done.set()

        c._write_message.side_effect = wire
        try:
            with self.assertRaisesRegex(RuntimeError, '^已停止。$'):
                self.play()
            c.unregister_turn_notifications.assert_not_called()
        finally:
            release.set()
        self.assertTrue(done.wait(1))
        self.assert_closed(interrupted=True)

    def test_stuck_requests_hold_slots_but_interrupt_has_reserved_capacity(self):
        c = self.client
        c._rpc_slots = threading.BoundedSemaphore(1)
        c._rpc_timeout = .05
        release = threading.Event()
        def wire(msg):
            if msg['method'] == 'model/list':
                release.wait(2)
                c._router.route_response({'id': msg['id'], 'result': {}})
            else:
                self.respond(msg)

        c._write_message.side_effect = wire
        try:
            with self.assertRaises(TimeoutError):
                c.call('model/list', {})
            with self.assertRaises(api.ServerBusyError):
                c.call('model/list', {})
            c.turn_interrupt('thread', 'other')
            self.assertEqual(c._write_message.call_count, 2)
            c.close.assert_not_called()
        finally:
            release.set()
        self.assertTrue(c._rpc_slots.acquire(timeout=1))
        c._rpc_slots.release()


class Diagnostics(unittest.TestCase):
    def test_fixed_safe_diagnostics(self):
        for error, expected in [
            ({'codexErrorInfo': 'contextWindowExceeded'}, '这场对话已超出模型可用范围，请精简资料后重试。'),
            ({'codexErrorInfo': 'usageLimitExceeded'}, 'Codex 当前用量或预算已达上限，请检查剩余额度。'),
            ({'codexErrorInfo': 'rateLimitExceeded'}, 'Codex 请求过于频繁，请稍后重试。'),
            ({'codexErrorInfo': 'modelNotFound'}, '所选模型不可用，请在设置里重新选择。'),
            ({'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode': 401}}}, '请在 Codex 登录 ChatGPT 后重试。'),
            ({'codexErrorInfo': {'responseStreamConnectionFailed': {}}}, '未能连接 Codex 服务，请检查网络后重试。'),
            ({'codexErrorInfo': {'responseTooManyFailedAttempts': {}}}, 'Codex 多次重试仍未完成，本轮已结束。'),
            (map_jsonrpc_error(-32000, 'retry limit', {'codex_error_info': 'server_overloaded'}),
             'Codex 多次重试仍未完成，本轮已结束。'),
            (map_jsonrpc_error(-32602, 'sample'), 'Codex 未接受本次请求，请检查输入和模型设置。'),
            (TransportClosedError('stderr_tail=SECRET login quota model'), '本机 Codex 进程连接已关闭，请重新连接后重试。'),
            (RuntimeError('model output SECRET'), 'Codex 未能完成本轮回答，未返回明确的失败原因。'),
            (TimeoutError('initialize'), 'Codex 请求回执超时，请稍后重试。'),
        ]:
            with self.subTest(error=error):
                self.assertEqual(api._error(error), expected)


if __name__ == '__main__':
    unittest.main()
