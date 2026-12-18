import 'package:cue_client/bridge.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  late List<Packet> sent;
  late List<String> accepted;
  late bool disconnectOnDecision;
  void emit(String event, [Packet fields = const {}]) =>
      s.receive({'event': event, ...fields});
  Entry begin([int serial = 7]) {
    emit('chatPending', {'serial': serial, 'text': '核对公开资料'});
    return s.chat!;
  }

  void plan([String id = 'p1', String query = '甲公司', int serial = 7]) =>
      emit('chatSearch', {'serial': serial, 'planId': id, 'query': query});
  List<Packet> decisions() =>
      sent.where((p) => p['cmd'] == 'searchDecision').toList();

  setUp(() {
    sent = [];
    accepted = [];
    disconnectOnDecision = false;
    s = CueSession((packet) async {
      sent.add(packet);
      if (disconnectOnDecision && packet['cmd'] == 'searchDecision') {
        throw Exception('离线模拟发送失败');
      }
    })
      ..accepted = accepted.add;
    emit('hello', {'sid': 1, 'conversation_id': 'a'});
  });
  tearDown(() => s.dispose());

  for (final allow in [true, false]) {
    test('一次决定 allow=$allow，切窗保留原范围，双击和重复帧不重放', () {
      final row = begin();
      const query = '联发科 · AI SoC\n招聘要求';
      plan('p1', query);
      s.setCompact(true);
      plan('p1', '同 ID 替换内容');
      s.setCompact(false);
      expect(row.searchPlan, (id: 'p1', query: query));
      expect(s.chat, same(row));
      expect(decisions(), isEmpty);
      s.decideSearch(row, 'p1', allow);
      s.decideSearch(row, 'p1', !allow);
      plan();
      expect(row.searchPlan, isNull);
      expect(decisions().single, {
        'cmd': 'searchDecision',
        'sid': 1,
        'serial': 7,
        'planId': 'p1',
        'allow': allow,
      });
      expect(accepted, isEmpty);
      expect(row.steps, isEmpty);
      expect(s.chat, same(row));
      emit('chatResult', {'serial': 7, 'text': '完成'});
      expect(row.text, '完成');
    });
  }

  test('同轮新计划取代旧计划，原按钮、迟到回放和错误对象均不能消费', () {
    final row = begin();
    plan();
    plan('p2', '联发科');
    plan();
    s.decideSearch(row, 'p1', true);
    s.decideSearch(Entry(Role.chat, 0, '', serial: 7), 'p2', true);
    expect(decisions(), isEmpty);
    expect(row.searchPlan, (id: 'p2', query: '联发科'));
    s.decideSearch(row, 'p2', false);
    plan('p3', '联发科');
    expect(row.searchPlan?.id, 'p3');
    expect(decisions().single['allow'], false);
  });

  test('错误轮次、会话、代次及无效字段不污染当前计划', () {
    plan();
    final row = begin();
    for (final bad in <Packet>[
      {'serial': 8},
      {'serial': 7.5},
      {'serial': '7'},
      {'sid': 0},
      {'conversation_id': 'b'},
      {'planId': ' '},
      {'query': '\n'},
      {'query': 7},
    ]) {
      emit('chatSearch', {'serial': 7, 'planId': 'p1', 'query': '错', ...bad});
    }
    expect(row.searchPlan, isNull);
    plan();
    emit('chatProgress', {'serial': 8, 'message': '无关'});
    expect(row.searchPlan?.id, 'p1');
    final next = begin(8);
    expect(row.searchPlan, isNull);
    plan();
    expect(next.searchPlan, isNull);
    plan('p2', '乙', 8);
    s.decideSearch(row, 'p2', true);
    expect(decisions(), isEmpty);
    s.decideSearch(next, 'p2', true);
    expect(decisions().single['serial'], 8);
  });

  test('更正同轮重启，确认前后均不能放行旧计划，只有匹配回执消稿', () {
    final row = begin();
    plan();
    s.submit('我说的不是甲公司，是联发科');
    final steer = sent.single;
    expect(steer['cmd'], 'steer');
    expect(row.searchPlan, isNull);
    plan('late');
    s.decideSearch(row, 'p1', true);
    expect(accepted, isEmpty);
    emit('steered', {...steer, 'resetActivity': true});
    plan();
    plan('late');
    expect(row.searchPlan, isNull);
    plan('p2', '联发科');
    s.decideSearch(row, 'p1', true);
    expect(decisions(), isEmpty);
    expect(accepted, [steer['text']]);
    s.decideSearch(row, 'p2', true);
    expect(decisions().single['planId'], 'p2');
  });

  test('更正未确认保稿，原轮仍可停止', () {
    final row = begin();
    plan();
    s.submit('不要检索，只看资料');
    emit('notice', {
      'serial': 7,
      'requestId': sent.single['requestId'],
      'message': '补充超时'
    });
    s.decideSearch(row, 'p1', true);
    s.cancel('chat', row);
    expect(accepted, isEmpty);
    expect(sent.last['cmd'], 'cancel');
    expect(decisions(), isEmpty);
  });

  test('未决定时任一同轮进度均结束等待，即使文案重复或为空', () {
    final row = begin();
    for (final message in [row.progress, '']) {
      plan(message.isEmpty ? 'p2' : 'p1');
      final id = row.searchPlan!.id;
      emit('chatProgress', {'serial': 7, 'message': message});
      plan(id);
      s.decideSearch(row, id, true);
      expect(row.searchPlan, isNull);
    }
    expect(decisions(), isEmpty);
    expect(row.active, isTrue);
  });

  test('停止发出即清除，未收到取消回执也不能继续决定', () {
    final row = begin();
    plan();
    s.cancel('chat', row);
    plan('p2');
    s.decideSearch(row, 'p1', true);
    s.decideSearch(row, 'p2', true);
    expect(row.searchPlan, isNull);
    expect(sent.single['cmd'], 'cancel');
    expect(sent.single['serial'], 7);
  });

  test('接收前已按停止，补发取消期间不能展示或批准计划', () {
    s.submit('查资料');
    s.cancel('chat');
    emit('chatPending', {'serial': 7, 'requestId': sent.single['requestId']});
    plan();
    expect(s.chat!.searchPlan, isNull);
    s.decideSearch(s.chat!, 'p1', true);
    expect(sent.last, {'cmd': 'cancel', 'lane': 'chat', 'serial': 7, 'sid': 1});
    expect(decisions(), isEmpty);
  });

  test('投递失败不重放，仍可停止本轮，草稿不受影响', () async {
    disconnectOnDecision = true;
    final row = begin();
    plan();
    s.decideSearch(row, 'p1', true);
    await Future<void>.delayed(Duration.zero);
    expect(s.notice, contains('发送失败'));
    plan();
    s.decideSearch(row, 'p1', true);
    expect(row.searchPlan, isNull);
    expect(decisions(), hasLength(1));
    expect(accepted, isEmpty);
    s.cancel('chat', row);
    expect(sent.last['cmd'], 'cancel');
  });

  test('失败后重试相同范围仍需新决定，旧回调无效', () {
    final row = begin();
    plan();
    s.decideSearch(row, 'p1', true);
    emit('chatFailed', {'serial': 7, 'retryable': true});
    s.retryChat(row);
    emit('chatPending', {'serial': 8, 'requestId': sent.last['requestId']});
    plan('p2', '甲公司', 8);
    s.decideSearch(row, 'p1', true);
    expect(decisions(), hasLength(1));
    expect(s.chat!.searchPlan?.id, 'p2');
    s.decideSearch(s.chat!, 'p2', false);
    expect(decisions().map((p) => p['allow']), [true, false]);
  });

  for (final event in [
    'chatResult',
    'chatFailed',
    'chatCancelled',
    'invalidated',
    'fatal',
    'reset'
  ]) {
    test('$event 后清除计划且迟到帧无效', () {
      final row = begin();
      plan();
      emit(event, {
        'serial': 7,
        'text': '完成',
        'chatSerials': [7]
      });
      plan('p2');
      s.decideSearch(row, 'p1', true);
      expect(row.searchPlan, isNull);
      expect(s.chat, isNull);
      expect(decisions(), isEmpty);
    });
  }

  test('新对话可复用轮次，旧回调及旧会话帧不能代决定', () {
    final old = begin();
    plan();
    s.command('reset');
    s.decideSearch(old, 'p1', true);
    emit('reset', {'sid': 2, 'conversation_id': 'b'});
    final row = begin();
    plan();
    emit('chatSearch',
        {'serial': 7, 'conversation_id': 'a', 'planId': 'stale', 'query': '旧'});
    s.decideSearch(old, 'p1', true);
    expect(decisions(), isEmpty);
    s.decideSearch(row, 'p1', true);
    expect(decisions().single['sid'], 2);
  });

  for (final initial in [-1, 3]) {
    test('相同资料发布保留计划，版本 $initial，等待中不代发', () {
      if (initial >= 0) emit('context', {'rev': initial, 'documents': []});
      final row = begin();
      plan();
      s.publish([]);
      s.decideSearch(row, 'p1', true);
      emit('context', {
        'requestId': sent.single['requestId'],
        'rev': initial < 0 ? 0 : initial,
        'documents': []
      });
      expect(row.searchPlan?.id, 'p1');
      expect(decisions(), isEmpty);
      s.decideSearch(row, 'p1', false);
      expect(decisions().single['allow'], false);
    });
  }

  test('真实资料版本变化清除计划，迟到新 ID 也不能授权', () {
    emit('context', {'rev': 1, 'documents': []});
    final row = begin();
    plan();
    emit('context', {'rev': 2, 'documents': []});
    plan('p2');
    s.decideSearch(row, 'p1', true);
    expect(row.searchPlan, isNull);
    expect(decisions(), isEmpty);
  });

  test('重新发布相同非空资料期间才到的范围仍可拒绝，决定不含资料', () {
    const docs = [
      {'id': 'd', 'name': '资料', 'kind': 'prep', 'text': '仅用于准备'}
    ];
    emit('context', {'rev': 3, 'documents': docs});
    final row = begin();
    s.publish(s.files.confirmed);
    plan();
    emit('context',
        {'requestId': sent.single['requestId'], 'rev': 3, 'documents': docs});
    expect(row.searchPlan?.id, 'p1');
    s.decideSearch(row, 'p1', false);
    expect(decisions().single, {
      'cmd': 'searchDecision',
      'sid': 1,
      'serial': 7,
      'planId': 'p1',
      'allow': false,
    });
  });

  test('开听过程中才到的计划在失败后仍可操作，切窗及无关消息不代发', () {
    final row = begin();
    s.start();
    plan();
    emit('notice', {'message': '未能开听'});
    s.setCompact(true);
    emit('invalidated', {
      'cueSerials': [7]
    });
    expect(row.searchPlan?.id, 'p1');
    expect(decisions(), isEmpty);
    s.decideSearch(row, 'p1', true);
    expect(decisions().single['sid'], 1);
  });

  test('准备轮次跨段停听后不能重新批准，停听后新提问仍可决定', () {
    final row = begin();
    plan();
    emit('started', {'sid': 2, 'source': 'text', 'segment': 1});
    emit('stopped');
    plan('late');
    expect(row.searchPlan, isNull);
    final next = begin(8);
    plan('p2', '联发科', 8);
    s.decideSearch(next, 'p2', false);
    expect(decisions().single['sid'], 2);
  });

  for (final success in [false, true]) {
    test('开听期间不排队决定，失败仍可决定，成功跨阶段清除 success=$success', () {
      final row = begin();
      plan();
      s.start();
      s.decideSearch(row, 'p1', true);
      if (success) {
        emit('started', {'sid': 2, 'source': 'text', 'segment': 1});
        plan('p2');
        expect(row.searchPlan, isNull);
      } else {
        emit('notice', {'message': '开听失败'});
        expect(row.searchPlan?.id, 'p1');
      }
      expect(decisions(), isEmpty);
      s.decideSearch(row, 'p1', false);
      expect(decisions(), hasLength(success ? 0 : 1));
    });
  }
}
