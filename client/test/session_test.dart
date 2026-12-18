import 'package:cue_client/bridge.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late List<Packet> sent;
  late CueSession s;
  void event(String name, [Packet body = const {}]) =>
      s.receive({'event': name, ...body});
  void live() => event('started', {'sid': 2, 'segment': 1, 'source': 'text'});
  void speech(int n) => event('turn', {
        'turn': {'id': n, 'speaker': 'other', 'text': '问题 $n'},
        'channel': 'typed'
      });
  setUp(() {
    sent = [];
    s = CueSession((command) async {
      sent.add(command);
    });
    event('hello', {'sid': 1, 'conversation_id': 'a'});
  });
  tearDown(() => s.dispose());

  for (final resume in [false, true]) {
    final cmd = resume ? 'resume' : 'start';
    void listen() => resume ? s.command('resume') : s.start();
    void prepare() {
      if (resume) {
        live();
        event('stopped', {'paused': true});
        sent.clear();
      }
    }

    test('$cmd 等附件和私聊接收，接收后允许两路并行', () {
      prepare();
      final old = s.sid;
      event('import', {'name': '大附件', 'text': '字' * 60000});
      s.submit('核查');
      final req = sent.single;
      listen();
      expect(s.notice, contains('确认'));
      expect(sent, hasLength(1));
      event('context', {
        'sid': old,
        'requestId': req['requestId'],
        'documents': req['documents']
      });
      final chat = sent.last;
      expect(chat['cmd'], 'chat');
      expect(chat['sid'], old);
      listen();
      expect(sent, hasLength(2));
      event('chatPending', {'serial': 1, 'requestId': chat['requestId']});
      expect(s.waiting, isFalse);
      listen();
      expect(sent.last['cmd'], cmd);
      event('started',
          {'sid': old + 1, 'resumed': resume, 'segment': 1, 'source': 'text'});
      expect(s.chat!.active, isTrue);
      expect(s.canAsk, isTrue);
      event('chatResult', {'serial': 1, 'text': '完成', 'sid': old + 1});
      expect(s.chat, isNull);
    });

    test('$cmd 在途设置、导入与消息只用新 sid 发送一次', () {
      prepare();
      listen();
      final next = s.sid + 1;
      sent.clear();
      s.applyOptions('m', 'low', '先结论', false);
      s.send('import');
      s.submit('问题');
      event('notice', {'code': 'transition', 'message': '过渡语'});
      expect(sent, isEmpty);
      event('started',
          {'sid': next, 'resumed': resume, 'segment': 1, 'source': 'text'});
      final actions = sent.where((m) => m['cmd'] != 'compact');
      expect(actions.map((m) => m['cmd']), ['options', 'import', 'chat']);
      expect(actions.every((m) => m['sid'] == next), isTrue);
      event(
          'chatPending', {'requestId': actions.last['requestId'], 'serial': 2});
      expect(s.waiting, isFalse);
    });

    test('$cmd 取消直接收尾，不开窗不启动音源，后续可重新开听', () {
      prepare();
      listen();
      final next = s.sid + 1;
      sent.clear();
      final length = s.entries.length;
      event('started',
          {'aborted': true, 'sid': next, 'segment': 1, 'source': 'both'});
      expect(s.sid, next);
      expect(s.phase, 'draining');
      expect(s.entries, hasLength(length));
      expect(s.audio, isEmpty);
      expect(sent, isEmpty);
      event('draining', {'sid': next});
      event('stopped', {'sid': next});
      expect(s.blocked, isFalse);
      expect(s.compact, isFalse);
      expect(sent.any((m) => m['enabled'] == true), isFalse);
      s.start();
      expect(sent.last['sid'], next);
      expect(sent.last['cmd'], 'start');
    });
  }

  test('旧 sid、错序、异路同序号、空快照与跨开听私聊', () {
    event('chatPending', {'serial': 4, 'text': '开始'});
    event('chatPreview', {'serial': 4, 'text': '旧'});
    event('chatPreview', {'serial': 4, 'text': ''});
    live();
    speech(1);
    event('pending', {'serial': 4, 'focus': 1});
    event('preview', {
      'serial': 4,
      'focus': 1,
      'result': {'headline': '甲'}
    });
    event('chatPreview', {'serial': 4, 'delta': '新', 'sid': 2});
    event('chatPreview', {'serial': 4, 'delta': '错', 'sid': 1});
    event('chatPreview', {'serial': 4, 'delta': '错', 'conversation_id': 'b'});
    event('chatPreview', {'serial': 3, 'text': '错'});
    event('preview', {
      'serial': 4,
      'focus': 2,
      'result': {'headline': '错'}
    });
    expect(s.chat!.text, '新');
    expect(s.cue!.text, '甲');
    final first = s.cue!;
    speech(2);
    expect(s.cue, first);
    event('pending', {'serial': 5, 'focus': 2});
    event('cancelled', {'serial': 4});
    event('result', {
      'serial': 4,
      'focus': 1,
      'result': {'headline': '迟到'}
    });
    expect(first.status, Status.cancelled);
    expect(first.text, '甲');
    expect(s.cue!.id, 2);
    s.cancel('cue');
    expect(sent.last, {'lane': 'cue', 'cmd': 'cancel', 'sid': 2, 'serial': 5});
    event('cancelled', {'serial': 5});
    expect(s.chat!.active, true);
    event('chatResult', {'serial': 4, 'text': '完整'});
    expect(s.entries[1].text, '完整');
  });

  test('附件先确认用途和版本，拒绝错配回执，成功后才发问', () {
    event('import', {'name': '材料.md', 'text': '材料'});
    event('import', {'name': '材料.md', 'text': '隐私'});
    expect(s.files.staged.last.label, '材料.md · 版本 2');
    s.changeDocument(s.files.staged.last, 'private');
    s.changeDocument(s.files.staged.first, 'prep');
    s.submit('核查');
    final req = sent.single;
    expect(req['cmd'], 'context');
    expect(req.rows('documents').map((d) => d['kind']), ['prep', 'private']);
    event('context', {'requestId': '错', 'documents': req['documents']});
    event('context', {'documents': []});
    expect(sent.length, 1);
    event('context', {
      'requestId': req['requestId'],
      'documents': req['documents'],
      'rev': 2
    });
    final chat = sent.last;
    expect(chat['cmd'], 'chat');
    expect(chat.containsKey('documents'), false);
    expect(s.files.staged, isEmpty);
    event('chatPending',
        {'serial': 1, 'text': '核查', 'requestId': chat['requestId']});
    expect(s.chat!.documents, {'doc-1'});
    event('chatActivity', {'serial': 1, 'kind': 'summary', 'text': '材料摘要'});
    event('chatResult', {'serial': 1, 'text': '引用材料'});
    final row = s.entries.last;
    s.changeDocument(s.files.confirmed.first);
    event('context', {
      'requestId': sent.last['requestId'],
      'documents': sent.last['documents'],
      'rev': 3
    });
    expect(row.status, Status.withdrawn);
    expect(row.steps, isEmpty);
    expect(row.text, isEmpty);
    expect(s.files.find('doc-1'), isNull);
    event('chatPreview', {'serial': 1, 'text': '迟到'});
    expect(row.text, isEmpty);
  });

  test('缺失确认、超限、拒绝和桥接失败保留草稿', () async {
    final accepted = <String>[];
    s.accepted = accepted.add;
    event('import', {'name': '超限', 'text': '中' * 60001});
    s.submit('草稿');
    expect(sent, isEmpty);
    s.changeDocument(s.files.staged.single);
    event('import', {'name': '资料', 'text': '原文'});
    s.submit('草稿');
    event('context', {'requestId': sent.last['requestId'], 'documents': []});
    expect(s.invalidContext, true);
    expect(sent.length, 1);
    expect(s.files.staged.length, 1);
    s.submit('草稿');
    event('notice', {'message': '不通过', 'requestId': sent.last['requestId']});
    expect(s.publication, isNull);
    expect(accepted, isEmpty);
    final failed = CueSession((_) async {
      throw PlatformException(code: 'failed');
    });
    failed.receive({'event': 'hello'});
    failed.submit('消息');
    await Future<void>.delayed(Duration.zero);
    expect(failed.waiting, isFalse);
    expect(failed.notice, contains('发送失败'));
    failed.dispose();
  });

  test('更正和 invalidated 只撤相应通道与版本，旧活动不会重现', () {
    live();
    speech(1);
    event('pending', {'serial': 9, 'focus': 1});
    event('result', {
      'serial': 9,
      'focus': 1,
      'result': {'headline': '回答一'}
    });
    final first = s.latestAnswer!;
    s.ask('shorten', 1, null, 9);
    expect(sent.last['sourceSerial'], 9);
    event('pending',
        {'serial': 10, 'focus': 1, 'sourceSerial': 9, 'action': 'shorten'});
    event('cueActivity', {'serial': 10, 'kind': 'search', 'text': '词条'});
    event('preview', {
      'serial': 10,
      'result': {'headline': '临时'}
    });
    final second = s.cue!;
    event('chatPending', {'serial': 10, 'text': '私聊'});
    event('chatPreview', {'serial': 10, 'text': '保留'});
    event('invalidated', {
      'cueSerials': [10],
      'chatSerials': []
    });
    event('corrected', {
      'turn': {'id': 1, 'speaker': 'me', 'text': '新文字', 'original': '问题 1'}
    });
    expect(s.turn(1, 1)!.speaker, 'me');
    expect(s.turn(1, 1)!.text, '新文字');
    expect(s.chat!.text, '保留');
    expect(first.text, '回答一');
    expect(second.text, isEmpty);
    expect(second.steps, isEmpty);
    expect(second.status, Status.withdrawn);
    event('result', {
      'serial': 10,
      'result': {'headline': '迟到'}
    });
    expect(second.text, isEmpty);
  });

  test('开听、尾音等待、暂停、恢复、停听、保存与重置', () {
    live();
    expect(sent.single, {
      'cmd': 'compact',
      'enabled': true,
      'value': true,
      'pinned': true,
      'sid': 2
    });
    event('hotkey', {'sid': 2, 'pressedAt': 1.000009});
    expect(sent.last['pressedAt'], 1.000009);
    s.ask();
    expect(sent.last.containsKey('pressedAt'), false);
    event('pending', {'focus': 0, 'serial': 1, 'waiting': true});
    speech(1);
    event('pending', {'focus': 1, 'serial': 2});
    expect(s.entries.where((e) => e.role == Role.cue).length, 1);
    event('draining');
    event('stopped', {'paused': true});
    final before = sent.length;
    event('hotkey', {'sid': 2, 'pressedAt': 3});
    expect(sent.length, before);
    event('started', {'sid': 3, 'resumed': true, 'source': 'text'});
    expect(s.segment, 1);
    event('stopped', {'saving': true});
    s.start();
    expect(sent.last['cmd'], 'compact');
    event('saveResult', {'saved': 'record'});
    expect(s.saving || s.saveFailed, false);
    event('reset', {'sid': 4, 'conversation_id': 'b'});
    event('chatPending', {'sid': 3, 'serial': 45, 'text': '迟到'});
    expect(s.entries, isEmpty);
    expect(s.conversation, 'b');
    expect(s.files.all, isEmpty);
  });

  test('目录、偏好上限、在途型号快照和补充文字确认', () {
    s.applyOptions('m', 'low', '字' * 2001, false);
    expect(sent, isEmpty);
    s.applyOptions('m', 'low', '字' * 2000, true);
    expect(sent.single['keep'], true);
    event('chatPending',
        {'serial': 7, 'text': '请求', 'model': 'm', 'effort': 'low'});
    s.applyOptions('n', 'medium', '中文', false);
    expect(s.chat!.config, 'm · 低');
    expect(sent.last['preference'], '中文');
    s.submit('补充');
    expect(sent.last['cmd'], 'steer');
    event('steered', {'serial': 7, 'text': '补充', 'requestId': '旧'});
    expect(s.chat!.additions, isEmpty);
    event('steered',
        {'serial': 7, 'text': '补充', 'requestId': sent.last['requestId']});
    expect(s.chat!.additions, ['补充']);
    event('chatFailed', {'serial': 7, 'message': '失败'});
    s.retryChat(s.retry!);
    expect(sent.last['retry'], 7);
    expect(sent.last.containsKey('text'), false);
    event('chatPending', {'serial': 8, 'requestId': sent.last['requestId']});
    expect(s.entries.where((e) => e.role == Role.user).length, 1);
    expect(s.entries.where((e) => e.role == Role.chat).length, 2);
  });

  test('同一 itemId 的检索和累计摘要在各自通道内原位更新，终态不倒退', () {
    live();
    speech(1);
    event('chatPending', {'serial': 11, 'text': '检索'});
    event('pending', {'serial': 11, 'focus': 1});
    void step(String lane, String item, String kind, String text,
        {String? status, String? url, int serial = 11}) {
      event('${lane}Activity', {
        'serial': serial,
        'itemId': item,
        'kind': kind,
        'text': text,
        if (status != null) 'status': status,
        if (url != null) 'url': url
      });
    }

    for (final lane in ['chat', 'cue']) {
      step(lane, 'web:0:webSearch:x', 'search', '词', status: 'started');
      step(lane, 'web:0:summary:r:0', 'summary', '首');
      step(lane, 'web:0:webSearch:x', 'search', '目标词', status: 'completed');
      step(lane, 'web:0:webSearch:x', 'search', '旧消息', status: 'started');
      step(lane, 'web:0:summary:r:0', 'summary', '首段 $lane');
      step(lane, 'web:0:summary:r:0', 'summary', '首段 $lane');
      step(lane, 'web:0:summary:r:1', 'summary', '次段');
      step(lane, 'web:0:webSearch:y', 'openPage', 'https://example.org',
          url: 'https://example.org', status: 'started');
      step(lane, 'web:0:webSearch:y', 'openPage', 'https://example.org',
          url: 'https://example.org', status: 'failed');
      step(lane, 'web:0:webSearch:z', 'findInPage', '页内', status: 'started');
      step(lane, 'web:0:webSearch:z', 'findInPage', '页内',
          status: 'completed', url: 'https://example.org');
      step(lane, 'web:1:webSearch:x', 'search', '第二次尝试', status: 'completed');
      step(lane, 'web:0:summary:r:1', 'summary', '过期包', serial: 10);
      step(lane, 'web:0:summary:r:2', 'summary', '  ');
      step(lane, 'untrusted', 'reasoning', '不应展示');
      final steps = (lane == 'chat' ? s.chat : s.cue)!.steps;
      expect(steps.map((row) => row['text']),
          ['目标词', '首段 $lane', '次段', 'https://example.org', '页内', '第二次尝试']);
      expect(steps.first['status'], 'completed');
      expect(steps[3]['status'], 'failed');
      expect(steps[4]['url'], 'https://example.org');
    }
    final chat = s.chat!, cue = s.cue!;
    event('chatFailed', {'serial': 11, 'message': '连接中断'});
    step('chat', 'web:0:summary:r:0', 'summary', '迟到');
    expect(chat.steps[1]['text'], '首段 chat');
    event('invalidated', {
      'chatSerials': [11]
    });
    expect(chat.steps, isEmpty);
    expect(cue.steps[1]['text'], '首段 cue');
  });

  test('引擎裁去附件首尾空白后的确认仍可继续发送', () {
    event('import', {'name': ' 会议.md ', 'text': '  内容\n'});
    s.submit('核对');
    event('context', {
      'rev': 1,
      'requestId': sent.single['requestId'],
      'documents': [
        {'id': 'doc-1', 'kind': 'unknown', 'name': '会议.md', 'text': '内容'}
      ]
    });
    expect(sent.last['cmd'], 'chat');
    expect(s.files.confirmed.single.text, '内容');
  });

  test('过渡语提示只在有效 turn 或现场 pending 时清除，不清其他错误', () {
    live();
    void transition() =>
        event('notice', {'code': 'transition', 'message': '过渡语'});
    transition();
    event('focus', {'focus': 1});
    event('turn', {
      'sid': 1,
      'turn': {'id': 1, 'speaker': 'other', 'text': '旧'}
    });
    expect(s.notice, '过渡语');
    speech(1);
    expect(s.notice, isEmpty);
    transition();
    event('pending', {'serial': 3, 'focus': 1});
    expect(s.notice, isEmpty);
    transition();
    event('pending', {'serial': 2, 'focus': 1});
    expect(s.notice, '过渡语');
    event('notice', {'message': '设备中断'});
    speech(2);
    event('pending', {'serial': 4, 'focus': 2});
    expect(s.notice, '设备中断');
  });
}
