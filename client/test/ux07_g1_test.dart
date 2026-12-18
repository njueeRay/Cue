import 'package:cue_client/bridge.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  late List<Packet> sent;
  late List<String> accepted;
  void emit(String event, [Packet body = const {}]) =>
      s.receive({'event': event, ...body});

  void start({int sid = 2, int segment = 1, bool resume = false}) {
    emit('started',
        {'sid': sid, 'segment': segment, 'resumed': resume, 'source': 'both'});
    sent.clear();
  }

  setUp(() {
    sent = [];
    accepted = [];
    s = CueSession((m) async {
      sent.add(m);
    })
      ..accepted = accepted.add;
    emit('hello', {'sid': 1, 'conversation_id': 'g1'});
  });
  tearDown(() => s.dispose());

  Entry supplement() {
    s.submit('查一下甲公司');
    emit('chatPending', {'serial': 3, 'requestId': sent.last['requestId']});
    s.submit('不要联网');
    emit('steered',
        {'serial': 3, 'requestId': sent.last['requestId'], 'text': '不要联网'});
    return s.chat!;
  }

  test('F01 未授权的取消不暴露重试，不能把有补充的旧任务还原为首问', () {
    final old = supplement();
    s.cancel('chat');
    emit('chatCancelled', {'serial': 3});
    sent.clear();
    s.retryChat(old);
    expect(sent, isEmpty);
    expect(s.retry, isNull);
    expect(old.additions, ['不要联网']);
    expect(old.status, Status.cancelled);
  });

  for (final terminal in ['chatCancelled', 'chatFailed']) {
    test('F01 $terminal 允许重试只引用原任务，不重发正文、补充或技能', () {
      emit('context', {'rev': 7, 'documents': []});
      final old = supplement();
      emit(terminal, {'serial': 3, 'retryable': true});
      expect(s.retry, same(old));
      sent.clear();
      s.retryChat(old);
      expect(sent.single, {
        'cmd': 'chat',
        'sid': 1,
        'requestId': isA<String>(),
        'retry': 3,
        'expectedLive': false,
        'expectedRevision': 7
      });
      emit('chatPending', {'serial': 4, 'requestId': sent.single['requestId']});
      expect(s.entries.where((e) => e.role == Role.user), hasLength(1));
      expect(old.additions, ['不要联网']);
      expect(accepted, ['查一下甲公司', '不要联网']);
    });
  }

  test('F01 资料版本变化后旧终态不能恢复重试资格', () {
    emit('context', {'rev': 1, 'documents': []});
    final old = supplement();
    emit('context', {'rev': 2, 'documents': []});
    emit('chatCancelled', {'serial': 3, 'retryable': true});
    sent.clear();
    s.retryChat(old);
    expect(sent, isEmpty);
    expect(s.retry, isNull);
    expect(old.additions, ['不要联网']);
  });

  test('F01 发出和接收之间资料变化，回执不能重绑到新的版本', () {
    emit('context', {'rev': 3, 'documents': []});
    s.submit('只看已确认资料');
    final request = sent.single;
    expect(request['expectedRevision'], 3);
    emit('context', {'rev': 4, 'documents': []});
    emit('chatPending', {'serial': 1, 'requestId': request['requestId']});
    emit('chatFailed', {'serial': 1, 'retryable': true});
    expect(s.retry, isNull);
    expect(sent, hasLength(1));
  });

  test('F01 跨阶段迟到回执不重新开放重试，也不删原补充', () {
    final old = supplement();
    start();
    emit('chatFailed', {'serial': 3, 'retryable': true});
    s.retryChat(old);
    expect(sent, isEmpty);
    expect(s.retry, isNull);
    expect(old.additions, ['不要联网']);
  });

  test('F01 后端拒绝一次重试后禁止回退成首问或再次提交', () {
    final old = supplement();
    emit('chatFailed', {'serial': 3, 'retryable': true});
    sent.clear();
    s.retryChat(old);
    emit('notice', {'requestId': sent.single['requestId'], 'message': '资料已变化'});
    s.retryChat(old);
    expect(sent.single['retry'], 3);
    expect(s.retry, isNull);
    expect(s.waiting, isFalse);
    expect(s.notice, '资料已变化');
  });

  for (final success in [true, false]) {
    test('F01 开听期间输入，只有切换成功才以现场授权投递 success=$success', () {
      s.start();
      s.submit('现场提问');
      expect(sent.where((m) => m['cmd'] == 'chat'), isEmpty);
      if (success) {
        emit('started', {'sid': 2, 'segment': 1, 'source': 'both'});
        final chat = sent.where((m) => m['cmd'] == 'chat').single;
        expect(chat['sid'], 2);
        expect(chat['expectedLive'], true);
      } else {
        emit('notice', {'message': '无法开听'});
        expect(sent.where((m) => m['cmd'] == 'chat'), isEmpty);
        expect(s.waiting, isFalse);
        expect(s.notice, contains('未发送'));
      }
      expect(accepted, isEmpty);
    });
  }

  Packet attach() {
    emit('import', {'name': '现场资料.md', 'text': '仅作合成测试'});
    s.submit('现场草稿');
    final request = sent.single;
    expect(request['cmd'], 'context');
    return {
      'requestId': request['requestId'],
      'documents': request['documents'],
      'rev': 8
    };
  }

  for (final when in ['stop', 'draining', 'stopped']) {
    test('F01 $when 到达现场附件回执，不代发，保留文字和可见提示', () {
      start();
      final ack = attach();
      s.command('stop');
      if (when != 'stop') emit('draining');
      if (when == 'stopped') emit('stopped');
      emit('context', ack);
      if (when != 'stopped') emit('stopped');
      emit('context', ack);
      expect(sent.where((m) => m['cmd'] == 'chat'), isEmpty);
      expect(s.awaitingAcceptance, isFalse);
      expect(s.notice, contains('未发送'));
      expect(accepted, isEmpty);
      expect(s.files.confirmed.single.name, '现场资料.md');
      s.submit('现场草稿');
      expect(sent.last['expectedLive'], isFalse);
      expect(sent.last['expectedRevision'], 8);
    });
  }

  test('F01 同阶段附件回执只提交一次，使用确认后的版本', () {
    start();
    final ack = attach();
    emit('context', ack);
    emit('context', ack);
    final chat = sent.where((m) => m['cmd'] == 'chat').single;
    expect(chat['expectedLive'], isTrue);
    expect(chat['expectedRevision'], 8);
    expect(accepted, isEmpty);
    emit('chatPending', {'serial': 1, 'requestId': chat['requestId']});
    expect(accepted, ['现场草稿']);
  });

  test('F01 宿主主动停采时不依赖本地 stop，保存成功也保留未发提示', () {
    start();
    final ack = attach();
    emit('draining');
    emit('context', ack);
    emit('stopped', {'saving': true, 'asr_issues': 1});
    emit('saveResult', {'saved': 'record'});
    expect(sent.where((m) => m['cmd'] == 'chat'), isEmpty);
    expect(s.notice, contains('未发送'));
    expect(s.notice, contains('中断'));
    expect(accepted, isEmpty);
  });

  test('F01 同 sid 阶段或版本冲突由请求回执拒绝，旧回执不清新稿', () {
    start();
    s.submit('原稿');
    final first = sent.single;
    expect(first['expectedLive'], true);
    expect(first.containsKey('expectedRevision'), isFalse);
    emit('stopped');
    emit('notice', {'requestId': first['requestId'], 'message': '阶段已变'});
    expect(s.waiting, isFalse);
    expect(s.notice, '阶段已变');
    emit('context', {'documents': [], 'rev': 0});
    s.submit('修改稿');
    final next = sent.last;
    expect(next['sid'], first['sid']);
    expect(next['expectedLive'], false);
    expect(next['expectedRevision'], 0);
    emit('chatPending', {'serial': 9, 'requestId': first['requestId']});
    expect(s.waiting, isTrue);
    emit('notice', {'requestId': next['requestId'], 'message': '资料已变'});
    expect(s.waiting, isFalse);
    expect(accepted, isEmpty);
    expect(s.notice, '资料已变');
  });

  Entry speech(int id,
      {bool mic = false,
      bool echo = false,
      int capture = 1,
      bool confirmed = false,
      bool manual = false,
      int? group}) {
    emit('turn', {
      'turn': {
        'id': id,
        'text': id == 3 ? '以及约束条件' : '请说明范围',
        'speaker': mic ? 'room' : 'other'
      },
      'channel': mic ? 'mic' : 'system',
      'start': id == 2 ? 1.18 : id.toDouble(),
      'end': id + 0.5,
      'captureId': capture,
      'suspectedEcho': echo,
      'speakerConfirmed': confirmed,
      'manualOnly': manual || echo,
      'groupStartId': group ?? id,
      'revision': id,
    });
    return s.turn(s.segment, id)!;
  }

  test('F03/F07 双路回声保留可查，跨过回声只选择同源系统原话', () {
    start();
    final a = speech(1);
    final b = speech(3, group: 1);
    final echo = speech(2, mic: true, echo: true);
    expect(s.entries.where((e) => e.role == Role.speech), [a, echo, b]);
    s.selectSpeech(b);
    s.selectSpeech(a, extend: true);
    expect(s.selectedSpeech, [a, b]);
    s.ask();
    expect(sent.single['sourceIds'], [1, 3]);
    expect(sent.single['sourceRevisions'], [1, 3]);
    expect(s.headOf(b), same(a));
    expect(s.paragraphs.skip(1), [
      [a, b],
      [echo]
    ]);
    emit('pending', {
      'serial': 4,
      'operationId': 4,
      'focus': 3,
      'sourceIds': [1, 3],
      'sourceRevisions': [1, 3]
    });
    expect(s.quoteFor(s.cue!), '请说明范围 以及约束条件');
    expect(s.selectedSpeech, isEmpty);
    s.askRange(echo, echo);
    expect(sent.last['sourceIds'], [2]);
  });

  test('F03/F07 人工分段保持独立，跨回声可显式并段及扩选', () {
    start();
    final a = speech(1);
    final echo = speech(2, mic: true, echo: true);
    final b = speech(3);
    expect(s.paragraphs.skip(1), [
      [a],
      [echo],
      [b]
    ]);
    expect(s.canMerge(b), isTrue);
    s.mergeBefore(b);
    expect(sent.single['splitBefore'], isFalse);
    s.askRange(a, b);
    expect(sent.last['sourceIds'], [1, 3]);
  });

  for (final confirmed in [true, false]) {
    test('F03/F07 已确认说话人或跨采集代次不可跳过 confirmed=$confirmed', () {
      start();
      final a = speech(1);
      speech(2,
          mic: true,
          echo: true,
          confirmed: confirmed,
          capture: confirmed ? 1 : 2);
      final b = speech(3, group: 1);
      s.askRange(a, b);
      expect(sent, isEmpty);
      expect(s.headOf(b), same(b));
      expect(s.canMerge(b), isFalse);
    });
  }

  test('F03/F07 真实插话和仅需手选的麦克风仍会隔断选区', () {
    start();
    final a = speech(1);
    speech(2, mic: true, manual: true);
    final b = speech(3, group: 1);
    s.askRange(a, b);
    expect(sent, isEmpty);
    expect(s.headOf(b), same(b));
    expect(s.canMerge(b), isFalse);
  });

  Entry answering() {
    speech(1);
    emit('pending', {'serial': 4, 'focus': 1, 'operationId': 2});
    emit('preview', {'serial': 4, 'operationId': 2, 'text': '正在读'});
    return s.cue!;
  }

  test('A4 跟随只更新焦点，停听后仍能按原题完成，不能改答已结束采集段', () {
    start();
    final active = answering();
    speech(3);
    emit('focus', {'focus': 3, 'queued': 3});
    expect(s.candidate, same(s.turn(1, 3)));
    expect(s.cue, same(active));
    emit('draining');
    emit('stopped');
    expect(s.candidate, isNull);
    emit('result', {'serial': 4, 'operationId': 2, 'focus': 1, 'text': '原题答案'});
    expect(active.status, Status.done);
    expect(s.quoteFor(active), '请说明范围');
    expect(s.cue, isNull);
    s.retryCue(active);
    expect(sent.where((m) => m['cmd'] == 'ask'), isEmpty);
  });

  test('A4 尾音取消后不猜最新题，主动改答不接收旧终态', () {
    start();
    emit('pending',
        {'focus': 0, 'waiting': true, 'serial': 1, 'operationId': 1});
    final waiting = s.cue!;
    emit('cancelled', {'focus': 0, 'serial': 1, 'operationId': 1});
    s.retryCue(waiting);
    expect(sent, isEmpty);
    final old = answering();
    emit('stopped');
    start(sid: 3, segment: 2);
    final fresh = speech(3);
    emit('focus', {'focus': 0, 'queued': 3});
    expect(s.candidate, same(fresh));
    s.ask('cue', fresh.id);
    emit('pending', {'serial': 5, 'operationId': 5, 'focus': 3});
    emit('result', {'serial': 4, 'operationId': 2, 'focus': 1, 'text': '迟到'});
    expect(old.status, Status.cancelled);
    expect(old.text, '正在读');
    expect(s.cue!.text, isEmpty);
    expect(s.cue!.id, 3);
    expect(s.cue!.segment, 2);
  });

  for (final paused in [true, false]) {
    test('A4 paused=$paused 保留原答，停采后显式停止仍命中同一操作', () {
      start();
      final active = answering();
      s.command(paused ? 'pause' : 'stop');
      emit('draining');
      emit('stopped', {'paused': paused});
      expect(s.cue, same(active));
      expect(active.active, isTrue);
      s.cancel('cue', active);
      expect(sent.last, {
        'cmd': 'cancel',
        'lane': 'cue',
        'sid': 2,
        'serial': 4,
        'operationId': 2
      });
      emit('cancelled', {'serial': 4, 'operationId': 2});
      expect(s.cue, isNull);
      expect(active.text, '正在读');
      expect(active.retryable, isFalse);
    });

    test('A4 paused=$paused 重开后沿用新 sid，旧答只在原行完成', () {
      start();
      final active = answering();
      emit('stopped', {'paused': paused});
      start(sid: 3, segment: paused ? 1 : 2, resume: paused);
      emit('result', {'sid': 2, 'serial': 4, 'operationId': 2, 'text': '旧代次'});
      expect(s.cue, same(active));
      emit('result', {'sid': 3, 'serial': 4, 'operationId': 2, 'text': '最终稿'});
      expect(active.status, Status.done);
      expect(active.text, '最终稿');
      expect(s.latestAnswer, paused ? same(active) : isNull);
      expect(s.cue, isNull);
    });
  }
}
