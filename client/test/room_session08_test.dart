import 'package:cue_client/bridge.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  late List<Packet> sent;
  late List<String> accepted;
  String? fail;

  void emit(String event, [Packet data = const {}]) =>
      s.receive({'event': event, ...data});
  Packet person(int id, [Packet data = const {}]) => {
        'id': id,
        'name': '甲',
        'role': '核对',
        'paused': false,
        'practice': false,
        'docs': [],
        'channels': [],
        'phase': 'chat',
        'busy': 0,
        ...data,
      };
  Packet host(int step, [Packet data = const {}]) => person(3, {
        'practice': true,
        'step': step,
        'helped': [],
        'phase': step == 0 ? 'ready' : 'answering',
        'question': step == 0 ? '' : '问题$step',
        ...data,
      });
  void roster(List<Packet> members) => emit('roomState', {'members': members});
  void ack(Packet command, {bool ok = true, Packet extra = const {}}) =>
      emit('roomAck', {
        'requestId': command['requestId'],
        'op': command['op'],
        'ok': ok,
        if (!ok) 'message': '未接收',
        ...extra
      });
  void post(int serial, int id,
      {String op = 'send', String? text, List<int>? targets, String? key}) {
    final ids = targets ?? [id];
    emit('roomPost', {
      'serial': serial,
      'replyTo': id,
      'targets': ids,
      'requestId': key ?? 'post-$serial',
      'recipients': ids.map(s.memberLabel).toList(),
      'author': id == 0 ? '' : s.memberLabel(id),
      'op': op,
      'text': text ?? (op == 'send' ? '请核对' : ''),
    });
  }

  void reply(int serial, int id, String status,
          [String text = '', Packet data = const {}]) =>
      emit('roomReply', {
        'serial': serial,
        'id': id,
        'status': status,
        'text': text,
        ...data
      });
  Entry question() {
    roster([host(0)]);
    post(1, 3, op: 'begin');
    reply(1, 3, 'done', '问题1');
    roster([host(1)]);
    return s.entries.last;
  }

  setUp(() {
    sent = [];
    accepted = [];
    fail = null;
    s = CueSession((p) async {
      sent.add(p);
      if (p['cmd'] == fail) throw Exception('模拟断线');
    })
      ..accepted = accepted.add;
    emit('hello', {'sid': 1, 'conversation_id': 'a'});
  });
  tearDown(() => s.dispose());

  test('冷启动无资料邀请对齐引擎 rev=0，只发确认范围，ACK 与成员快照独立', () async {
    final result = s.room('join', {
      'name': '甲',
      'role': '核对',
      'revision': s.files.revision,
      'channels': ['system'],
      'skill': '私下技能',
      'text': '私聊',
      'id': 77,
    });
    final command = sent.single;
    expect(command, {
      'cmd': 'room',
      'sid': 1,
      'op': 'join',
      'requestId': isNotEmpty,
      'name': '甲',
      'role': '核对',
      'revision': 0,
      'docs': <String>[],
      'channels': ['system'],
      'topic': '',
      'history': '',
      'practice': false,
    });
    expect(s.roomPending('join'), isTrue);
    ack(command, extra: {'op': 'pause'});
    expect(s.roomPending('join'), isTrue);
    ack(command);
    expect(await result, isTrue);
    expect(s.members, isEmpty);
    roster([person(1)]);
    roster([person(1)]);
    expect(s.entries.single.text, contains('甲 · 1'));
    expect(s.targets, isEmpty);
    expect(sent, hasLength(1));
  });

  test('邀请校验上限、换行、练习来源、资料版本与用途；不能转发整份资料', () async {
    emit('context', {
      'rev': 5,
      'documents': [
        for (final kind in ['prep', 'private', 'project'])
          {'id': kind, 'name': '材料', 'text': '正文', 'kind': kind},
      ]
    });
    final base = <String, Object?>{'name': '甲', 'role': '核对', 'revision': 5};
    for (final bad in <Packet>[
      {'name': '  '},
      {'name': '甲\n乙'},
      {'name': '甲' * 41},
      {'role': ''},
      {'role': '说' * 2001},
      {'topic': '题' * 2001},
      {'history': '文' * 12001},
      {
        'channels': ['room']
      },
      {
        'channels': ['mic'],
        'practice': true
      },
      {'revision': 4},
      {
        'docs': ['project', 7]
      },
      {
        'docs': ['project', 'project']
      },
      {'practice': 1},
      {'channels': 'mic'},
      for (final id in ['prep', 'private', 'unknown'])
        {
          'docs': [id]
        },
    ]) {
      expect(await s.room('join', {...base, ...bad}), isFalse);
    }
    expect(sent, isEmpty);
    final result = s.room('join', {
      ...base,
      'docs': ['project'],
      'history': '选中内容'
    });
    final command = sent.single;
    expect(command['docs'], ['project']);
    expect(command.toString(), isNot(contains('正文')));
    ack(command, ok: false);
    expect(await result, isFalse);
    expect(s.notice, '未接收');
  });

  test('私聊生成中独立点名，同名成员只按编号；切窗和乱序回执不清错稿', () {
    roster([person(1), person(2), person(3)]);
    s.submit('私人问题');
    emit('chatPending', {'serial': 7, 'requestId': sent.last['requestId']});
    final private = s.chat!;
    final ids = [1, 2];
    s.address(ids, 2);
    ids.clear();
    s.submit('  请核对  ');
    final cmd = sent.last;
    expect(cmd, {
      'cmd': 'room',
      'op': 'send',
      'text': '请核对',
      'sid': 1,
      'requestId': isNotEmpty,
      'targets': [1, 2],
      'replyTo': 2
    });
    s.submit('重复');
    expect(sent, hasLength(2));
    s.setCompact(true);
    post(7, 2, targets: [1, 2], key: cmd.str('requestId'));
    post(7, 2, targets: [1, 2], key: cmd.str('requestId'));
    final row = s.entries.last;
    expect(row.memberId, 2);
    expect(row.memberName, '甲 · 2');
    expect(row.recipients, ['甲 · 1', '甲 · 2']);
    expect(s.entries.where((e) => e.role == Role.member).length, 1);
    reply(7, 1, 'done', '冒名');
    reply(7, 2, 'writing', '回');
    emit(
        'roomReply', {'serial': 7, 'id': 1, 'status': 'writing', 'delta': '错'});
    emit('roomReply',
        {'serial': 7, 'id': 2, 'status': 'writing', 'delta': '答中'});
    expect(row.text, '回答中');
    emit('invalidated', {
      'cueSerials': [7]
    });
    expect(row.text, '回答中');
    emit('chatPreview', {'serial': 7, 'text': '私聊回复'});
    expect(private.text, '私聊回复');
    expect(s.awaitingAcceptance, isTrue);
    ack(cmd, extra: {'sid': 0});
    ack(cmd, extra: {'conversation_id': 'b'});
    expect(accepted, ['私人问题']);
    ack(cmd);
    ack(cmd);
    expect(accepted, ['私人问题', '请核对']);
    expect(s.awaitingAcceptance, isFalse);
    reply(7, 2, 'done', '完整回答');
    reply(7, 2, 'writing', '迟到');
    expect(row.text, '完整回答');
    expect(row.status, Status.done);
    expect(s.canReadAloud(row), isFalse);
    expect(s.chat, same(private));
    s.address([], 0);
    s.submit('只补充私聊');
    expect(sent.last['cmd'], 'steer');
  });

  test('仅记录不生成；附件、技能、过长文字不拆发，成员上限 12000', () {
    roster([person(1), person(2)]);
    s.address([1, 2], 0);
    s.skill = '私人技能';
    s.submit('请核对');
    s.skill = '';
    s.submit('文' * 12001);
    emit('importPending', {'count': 1});
    s.submit('请核对');
    emit('import', {'name': '材料', 'text': '附件正文'});
    s.submit('请核对');
    expect(sent, isEmpty);
    s.changeDocument(s.files.staged.single);
    s.submit('文' * 12000);
    final cmd = sent.single;
    ack(cmd);
    post(1, 0,
        targets: [1, 2], text: cmd.str('text'), key: cmd.str('requestId'));
    expect(s.entries.last.role, Role.user);
    expect(s.entries.last.memberId, 0);
    expect(s.entries.last.recipients, ['甲 · 1', '甲 · 2']);
    expect(s.entries.any((e) => e.role == Role.member), isFalse);
    expect(accepted.single, cmd.str('text'));
  });

  test('回执失败、原目标变更后又选回、私聊资料确认时切目标均保稿', () {
    roster([person(1)]);
    s.address([1], 1);
    s.submit('原稿');
    ack(sent.last, ok: false);
    expect(s.awaitingAcceptance, isFalse);
    s.submit('原稿');
    s.address([], 0);
    s.address([1], 1);
    ack(sent.last);
    expect(accepted, isEmpty);
    s.address([], 0);
    emit('import', {'name': '材料', 'text': '私人文字'});
    s.submit('请核对');
    final context = sent.last;
    s.address([1], 1);
    emit('context', {
      'requestId': context['requestId'],
      'rev': 1,
      'documents': context['documents']
    });
    expect(sent.last, same(context));
    expect(accepted, isEmpty);
    expect(s.notice, contains('未发送'));
  });

  test('暂停或请离不改投，重邀只保留角色，旧身份与旧结果不能复活', () async {
    final original = person(1, {
      'topic': '主题',
      'history': '摘录',
      'channels': ['mic'],
      'docs': ['d']
    });
    roster([original, person(2)]);
    s.address([1, 2], 1);
    post(1, 1);
    final row = s.entries.last;
    reply(1, 1, 'writing', '保留已读');
    final pause = s.room('pause', {'id': 1});
    s.submit('不能改投');
    ack(sent.single);
    expect(await pause, isTrue);
    s.address([1], 1);
    expect(s.addressValid, isFalse);
    roster([
      {...original, 'paused': true},
      person(2)
    ]);
    roster([original, person(2)]);
    expect(s.addressValid, isFalse);
    s.submit('仍需确认');
    s.address([1], 1);
    expect(s.addressValid, isTrue);
    roster([person(2), person(3)]);
    reply(1, 1, 'done', '迟到');
    expect(row.text, '保留已读');
    expect(row.status, Status.cancelled);
    expect(
        s.formerMembers.single, {'name': '甲', 'role': '核对', 'practice': false});
    expect(s.addressValid, isFalse);
    s.submit('不应给同名成员');
    expect(sent, hasLength(1));
    expect(s.targets, [1]);
    s.address([], 0);
    s.submit('明确私聊');
    expect(sent.last['cmd'], 'chat');
  });

  test('第二位排队可取消，取消回执先到不吞重试，重试只生成新回答', () async {
    roster([person(1), person(2)]);
    post(1, 1);
    reply(1, 1, 'writing', '进行中');
    s.address([1], 1);
    s.submit('重复点名');
    expect(sent, isEmpty);
    s.address([2], 2);
    s.submit('第二位');
    ack(sent.single);
    post(2, 2);
    final row = s.entries.last;
    reply(2, 2, 'queued');
    expect(row.queued && row.active, isTrue);
    expect(await s.room('cancel', {'id': 1, 'serial': 2}), isFalse);
    final cancel = s.room('cancel', {'id': 2, 'serial': 2});
    expect(row.stopping, isTrue);
    ack(sent.last);
    expect(await cancel, isTrue);
    reply(2, 2, 'cancelled', '', {'retryable': true});
    expect(row.queued, isFalse);
    expect(row.retryable, isTrue);
    final retry = s.room('retry', {'id': 2, 'serial': 2, 'text': '无关草稿'});
    expect(sent.last.containsKey('text'), isFalse);
    post(3, 2, op: 'retry');
    ack(sent.last);
    expect(await retry, isTrue);
    expect(row.retryable, isFalse);
    reply(2, 2, 'done', '旧任务');
    reply(3, 2, 'done', '新回复');
    expect(row.status, Status.cancelled);
    expect(s.entries.last.text, '新回复');
    expect(s.entries.where((e) => e.role == Role.user), hasLength(2));
  });

  test('练习只接受显式操作，暂停保题，help 不传私聊或草稿，登记后可交原题', () async {
    final row = question();
    expect(s.practiceOpen, isTrue);
    s.address([3], 3);
    s.submit('不可泛发');
    s.address([], 0);
    roster([
      host(1, {'paused': true})
    ]);
    expect(s.member(3)!['question'], row.text);
    expect(s.practiceOpen, isTrue);
    expect(s.canReadAloud(row), isFalse);
    expect(await s.room('skip', {'id': 3, 'step': 1}), isFalse);
    roster([host(1)]);
    expect(s.canReadAloud(row), isTrue);
    expect(await s.room('submit', {'id': 3, 'step': 0, 'text': '过期'}), isFalse);
    expect(sent, isEmpty);
    final help =
        s.room('help', {'id': 3, 'step': 1, 'text': '只给 Cue', 'answer': '草稿'});
    expect(sent.single, {
      'cmd': 'room',
      'op': 'help',
      'id': 3,
      'step': 1,
      'sid': 1,
      'requestId': isNotEmpty
    });
    final data = <String, Object?>{'id': 3, 'step': 1, 'text': '本人作答'};
    expect(await s.room('submit', data), isFalse);
    roster([
      host(1, {
        'helped': [1]
      })
    ]);
    ack(sent.single);
    expect(await help, isTrue);
    final submit = s.room('submit', data);
    expect(sent.last['text'], '本人作答');
    expect(await s.room('submit', data), isFalse);
    ack(sent.last);
    expect(await submit, isTrue);
    expect(sent, hasLength(2));
    expect(accepted, isEmpty);
  });

  test('C1 终稿早于名册，重试新 serial 同题文，只有当前题可读，复盘后失效', () async {
    roster([host(0)]);
    post(1, 3, op: 'begin');
    reply(1, 3, 'writing', '问题');
    final first = s.entries.last;
    expect(s.canReadAloud(first), isFalse);
    reply(1, 3, 'done', '问题1');
    expect(s.canReadAloud(first), isFalse);
    expect(s.member(3)!['step'], 0);
    roster([host(1)]);
    expect(s.canReadAloud(first), isTrue);
    s.readAloud(first);
    final token = s.readingToken;
    expect(sent.single,
        {'cmd': 'readAloud', 'sid': 1, 'text': '问题1', 'token': token});
    final skip = s.room('skip', {'id': 3, 'step': 1, 'text': '不应交稿'});
    expect(sent.last.containsKey('text'), isFalse);
    expect(sent[1]['cmd'], 'stopReading');
    expect(s.readingToken, isEmpty);
    post(2, 3, op: 'skip');
    roster([
      host(1, {'busy': 2})
    ]);
    ack(sent.last);
    expect(await skip, isTrue);
    expect(s.canReadAloud(first), isFalse);
    reply(2, 3, 'failed', '', {'retryable': true});
    roster([host(1)]);
    final retry = s.room('retry', {'id': 3, 'serial': 2});
    post(3, 3, op: 'retry');
    roster([
      host(1, {'busy': 3})
    ]);
    ack(sent.last);
    expect(await retry, isTrue);
    reply(3, 3, 'done', '问题1');
    final next = s.entries.last;
    expect(s.canReadAloud(first), isFalse);
    expect(s.canReadAloud(next), isFalse);
    expect(s.member(3)!['step'], 1);
    roster([
      host(2, {'question': '问题1'})
    ]);
    expect(s.canReadAloud(first), isFalse);
    expect(s.canReadAloud(next), isTrue);
    expect(s.member(3)!['step'], 2);
    s.readAloud(next);
    emit('reading', {'token': token, 'state': 'stopped'});
    expect(s.isReading(next), isTrue);
    roster([
      host(2, {'phase': 'ended'})
    ]);
    expect(s.practiceOpen, isFalse);
    expect(s.readingToken, isEmpty);
    expect(s.canReadAloud(next), isFalse);
    post(4, 3, op: 'review');
    reply(4, 3, 'done', '复盘正文');
    roster([
      host(2, {'phase': 'ended'})
    ]);
    expect(s.canReadAloud(s.entries.last), isFalse);
  });

  test('空终稿不能提升预览为当前题目，错误状态或旧身份不能朗读', () {
    roster([host(0)]);
    post(1, 3, op: 'begin');
    final row = s.entries.last;
    reply(1, 3, 'writing', '问题1');
    reply(1, 3, 'done');
    roster([host(1)]);
    expect(row.status, Status.failed);
    expect(s.canReadAloud(row), isFalse);
    s.readAloud(row);
    expect(sent, isEmpty);
    post(2, 3, op: 'retry');
    reply(2, 3, 'done', '问题1');
    final current = s.entries.last;
    roster([
      host(1, {'paused': null})
    ]);
    expect(s.canReadAloud(current), isFalse);
    roster([host(1)]);
    s.readAloud(current);
    expect(s.isReading(current), isTrue);
    roster([]);
    expect(s.readingToken, isEmpty);
    expect(s.canReadAloud(current), isFalse);
    expect(sent.last['cmd'], 'stopReading');
  });

  test('开听与试音先停止朗读，暂停期间不可读，跨 sid 保留名册，旧 token 不影响本次', () {
    final row = question();
    s.readAloud(row);
    s.start(test: true);
    expect(
        sent.map((p) => p['cmd']), ['readAloud', 'stopReading', 'testSound']);
    expect(s.canReadAloud(row), isFalse);
    emit('testEnded');
    s.readAloud(row);
    final token = s.readingToken;
    s.start();
    expect(sent.map((p) => p['cmd']).toList().sublist(3),
        ['readAloud', 'stopReading', 'setHotkey', 'start']);
    emit('started', {'sid': 2, 'segment': 1, 'source': 'mic'});
    expect(s.canReadAloud(row), isFalse);
    emit('stopped', {'paused': true});
    expect(s.canReadAloud(row), isFalse);
    emit('started', {'sid': 3, 'resumed': true, 'source': 'mic'});
    emit('roomState', {'sid': 2, 'members': []});
    emit('stopped');
    expect(s.canReadAloud(row), isTrue);
    s.readAloud(row);
    expect(s.readingToken, isNot(token));
    emit('reading', {'token': token, 'state': 'failed', 'message': '过期'});
    expect(s.isReading(row), isTrue);
    emit('reading',
        {'token': s.readingToken, 'state': 'failed', 'message': '无可用声音'});
    expect(s.notice, '无可用声音');
    expect(s.readingToken, isEmpty);
    expect(row.text, '问题1');
  });

  test('资料改为仅准备，主持重置暂停，受影响终稿撤回，其他回答保留', () async {
    const doc = {'id': 'a', 'name': '材料', 'text': '正文', 'kind': 'project'};
    emit('context', {
      'rev': 1,
      'documents': [doc]
    });
    roster([
      person(1),
      host(0, {
        'docs': ['a']
      })
    ]);
    post(1, 1);
    reply(1, 1, 'done', '无关回答');
    final other = s.entries.last;
    post(2, 3, op: 'begin');
    reply(2, 3, 'done', '问题1');
    final row = s.entries.last;
    roster([
      person(1),
      host(1, {
        'docs': ['a'],
        'helped': [1]
      })
    ]);
    s.readAloud(row);
    roster([
      person(1),
      host(0, {'paused': true})
    ]);
    expect(s.readingToken, isEmpty);
    emit('context', {
      'rev': 2,
      'documents': [
        {...doc, 'kind': 'prep'}
      ]
    });
    expect(s.member(3)!['question'], '');
    expect(s.member(3)!['helped'], isEmpty);
    expect(s.member(3)!['docs'], isEmpty);
    expect(row.status, Status.withdrawn);
    expect(row.text, isEmpty);
    reply(2, 3, 'done', '过时答案');
    expect(row.text, isEmpty);
    expect(other.text, '无关回答');
    expect(await s.room('submit', {'id': 3, 'step': 1, 'text': '旧稿'}), isFalse);
  });

  test('挂起发送阻止换代，reset 清名册、历史与挂起项，旧帧不复活', () async {
    roster([person(1), person(2)]);
    roster([person(1)]);
    s.address([1], 1);
    s.submit('未确认');
    final send = sent.single;
    s.start();
    expect(sent, hasLength(1));
    final leave = s.room('leave', {'id': 1});
    emit('reset', {'sid': 2, 'conversation_id': 'b'});
    expect(await leave, isFalse);
    ack(send);
    emit('roomState', {
      'sid': 1,
      'members': [person(1)]
    });
    emit('roomPost', {'sid': 1, 'serial': 1, 'replyTo': 1});
    expect(accepted, isEmpty);
    expect(s.entries, isEmpty);
    expect(s.members, isEmpty);
    expect(s.formerMembers, isEmpty);
    expect(s.targets, isEmpty);
    expect(s.replyTo, 0);
    expect(s.awaitingAcceptance, isFalse);
    expect(s.addressValid, isTrue);
  });

  test('桥接失败与 fatal 释放等待，不重发、不清稿，终止挂起回答', () async {
    roster([person(1)]);
    fail = 'room';
    expect(await s.room('pause', {'id': 1}), isFalse);
    expect(s.roomPending('pause'), isFalse);
    fail = null;
    post(1, 1);
    final result = s.room('cancel', {'id': 1, 'serial': 1});
    emit('fatal', {'message': '断线'});
    expect(await result, isFalse);
    expect(s.entries.last.status, Status.cancelled);
    expect(s.entries.last.stopping, isFalse);
    expect(accepted, isEmpty);
    expect(sent, hasLength(2));
  });

  testWidgets('确认超时释放挂起，不自动重发，不让迟到成功回执清掉新稿', (tester) async {
    roster([person(1)]);
    s.address([1], 1);
    s.submit('待确认');
    final cmd = sent.single;
    await tester.pump(const Duration(seconds: 16));
    expect(s.awaitingAcceptance, isFalse);
    expect(sent, hasLength(1));
    expect(s.notice, contains('回执'));
    s.submit('第二稿');
    ack(cmd);
    expect(accepted, isEmpty);
    ack(sent.last);
    expect(accepted, ['第二稿']);
  });

  for (final stage in ['live', 'pause', 'stop', 'draining', 'closing']) {
    test('A03 $stage 同 sid 可取消排队、暂停和请离，不能越过成员或序号校验', () async {
      emit('started', {'sid': 2, 'segment': 1, 'source': 'mic'});
      roster([person(1), person(2)]);
      post(10, 1);
      reply(10, 1, 'writing', '甲正在答');
      post(11, 2);
      reply(11, 2, 'queued');
      if (stage == 'pause' || stage == 'stop') s.command(stage);
      if (stage == 'closing') emit('closeRequest');
      if (stage == 'draining') {
        s.command('stop');
        emit('draining');
      }
      sent.clear();
      expect(await s.room('cancel', {'id': 1, 'serial': 11}), isFalse);
      if (stage != 'live') {
        expect(
            await s.room('send', {
              'targets': [2],
              'replyTo': 0,
              'text': '禁止新增'
            }),
            isFalse);
        expect(await s.room('join', {'name': '乙', 'role': '核对'}), isFalse);
      }
      expect(sent, isEmpty);
      for (final op in ['cancel', 'pause', 'leave']) {
        final data = {'id': 2, if (op == 'cancel') 'serial': 11};
        final result = s.room(op, data);
        expect(sent, isNotEmpty, reason: '$stage 应立即发出 $op');
        final command = sent.removeLast();
        expect(command, {
          'cmd': 'room',
          'sid': 2,
          'op': op,
          'requestId': isNotEmpty,
          ...data
        });
        ack(command);
        expect(await result, isTrue);
      }
      expect(s.entries.last.status, Status.cancelled);
      expect(
          s.entries
              .where((e) => e.role == Role.member && e.memberId == 1)
              .single
              .active,
          isTrue);
    });
  }

  test('A03 开听与重置换代期间不挂起旧 sid 的撤权指令', () async {
    roster([person(1)]);
    post(5, 1);
    s.command('start');
    expect(await s.room('cancel', {'id': 1, 'serial': 5}), isFalse);
    emit('started', {'sid': 2, 'segment': 1, 'source': 'mic'});
    emit('stopped');
    s.command('reset');
    expect(await s.room('leave', {'id': 1}), isFalse);
    emit('reset', {'sid': 3, 'conversation_id': 'new'});
    expect(sent.where((p) => p['cmd'] == 'room'), isEmpty);
  });
}
