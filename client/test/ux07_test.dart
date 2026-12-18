import 'package:cue_client/bridge.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  late List<Packet> sent;
  void emit(String event, [Packet body = const {}]) =>
      s.receive({'event': event, ...body});

  void speech(int id, double start,
      {int? group,
      String channel = 'system',
      String speaker = 'other',
      String? text,
      int capture = 2,
      int revision = 0,
      bool echo = false,
      String event = 'turn'}) {
    emit(event, {
      'channel': channel,
      'captureId': capture,
      'revision': revision,
      'groupStartId': group ?? id,
      'suspectedEcho': echo,
      'start': start,
      'end': start + 1.25,
      'turn': {'id': id, 'speaker': speaker, 'text': text ?? '原话$id'}
    });
  }

  void pending(int serial, int focus,
          {int? operation, List<int>? ids, List<int>? revisions}) =>
      emit('pending', {
        'serial': serial,
        'operationId': operation ?? serial,
        'focus': focus,
        'action': focus == 0 ? 'latest' : 'cue',
        'waiting': focus == 0,
        'sourceIds': ids ?? (focus == 0 ? <int>[] : [focus]),
        if (revisions != null) 'sourceRevisions': revisions,
      });

  setUp(() {
    sent = [];
    s = CueSession((command) async {
      sent.add(command);
    });
    emit('hello', {'sid': 1, 'conversation_id': 'a'});
    emit('started', {'sid': 2, 'source': 'both', 'segment': 1});
    sent.clear();
  });
  tearDown(() => s.dispose());

  Entry row(int id) => s.turn(s.segment, id)!;
  List<List<int>> groups() => [
        for (final p in s.paragraphs)
          if (p.first.role == Role.speech) [for (final t in p) t.id]
      ];

  test('A2 四片段可合读，逐句原文不变，拆并在回执后生效', () {
    const fragments = ['第一点。', '请继续。', '那请你介绍一下 TVM 的这个核心的。', '这个概念吧。'];
    for (final (i, text) in fragments.indexed) {
      speech(i + 1, 30 + 2.5 * i, group: 1, text: text);
    }
    expect(groups(), [
      [1, 2, 3, 4]
    ]);
    expect(s.paragraphs.last.map((e) => e.text), fragments);
    final third = row(3);
    expect(s.headOf(third), same(row(1)));
    expect(s.elapsedFor(third), const Duration(seconds: 5));
    expect(third.end, 36.25);
    s.splitBefore(third);
    expect(sent.single,
        {'cmd': 'correct', 'id': 3, 'splitBefore': true, 'sid': 2});
    expect(groups(), hasLength(1));
    void regroup(int group) {
      for (final id in [3, 4]) {
        speech(id, 30 + (id - 1) * 2.5,
            group: group, text: fragments[id - 1], event: 'corrected');
      }
    }

    regroup(3);
    expect(groups(), [
      [1, 2],
      [3, 4]
    ]);
    expect(s.headOf(row(4)), same(third));
    expect(third.original, isEmpty);
    expect(s.canMerge(third), isTrue);
    s.mergeBefore(third);
    expect(sent.last['splitBefore'], false);
    regroup(1);
    expect(groups(), [
      [1, 2, 3, 4]
    ]);
    expect(row(3), same(third));
    expect(third.original, isEmpty);
  });

  test('A1 同源换人、回声、设备切换、私聊打断视觉连续，未知身份不补姓名', () {
    speech(1, 1);
    speech(2, 2, group: 1, speaker: 'room');
    speech(3, 3, group: 1, speaker: 'room', echo: true);
    speech(4, 4, group: 1, speaker: 'room');
    speech(5, 5, group: 1, speaker: 'room', capture: 3);
    emit('chatPending', {'serial': 2, 'text': '私下问'});
    speech(6, 6, group: 1, speaker: 'room', capture: 3);
    speech(7, 7, group: 1, channel: 'mic', speaker: '', capture: 3);
    expect(groups(), [
      [1],
      [2],
      [3],
      [4],
      [5],
      [6],
      [7]
    ]);
    expect(row(7).speaker, isEmpty);
    for (var i = 2; i <= 7; i++) {
      expect(s.canMerge(row(i)), isFalse);
      s.mergeBefore(row(i));
    }
    s.askRange(row(2), row(4));
    s.askRange(row(4), row(5));
    s.askRange(row(6), row(7));
    expect(sent, isEmpty);
    s.askRange(row(3), row(3));
    expect(sent.single['sourceIds'], [3]);
    expect(s.chat!.active, isTrue);
  });

  test('A3 可反向跨段选中，跨窗和热键只发送所选版本，回执后清除', () {
    speech(4, 10.25, text: '前提');
    speech(1, 11.75, group: 4, text: '第一部分');
    speech(2, 18, text: '第二部分', revision: 1);
    s.selectSpeech(row(2));
    s.selectSpeech(row(1), extend: true);
    expect(sent, isEmpty);
    s.setCompact(false);
    speech(3, 22, text: '另一题');
    expect(s.selectedSpeech, [row(1), row(2)]);
    emit('hotkey', {'sid': 2, 'pressedAt': 23.123});
    expect(sent.last, {
      'cmd': 'ask',
      'sid': 2,
      'action': 'cue',
      'startId': 1,
      'id': 2,
      'sourceIds': [1, 2],
      'sourceRevisions': [0, 1]
    });
    expect(s.selectedSpeech, hasLength(2));
    pending(2, 2, ids: [1, 2], revisions: [0, 1]);
    final answer = s.cue!;
    expect(s.quoteFor(answer), '第一部分 第二部分');
    expect(s.selectedSpeech, isEmpty);
    expect(s.headOf(row(answer.sourceIds.first)), same(row(4)));
    emit('result', {'serial': 2, 'focus': 2, 'text': '完成'});
    s.retryCue(answer);
    expect(sent.last['sourceIds'], [1, 2]);
    expect(sent.last['regenerate'], true);
    emit('invalidated', {
      'cueSerials': [2]
    });
    expect(s.quoteFor(answer), isEmpty);
    final count = sent.length;
    s.retryCue(answer);
    expect(sent.length, count);
  });

  test('A3 选区冻结，迟到插入不多发一句，旧回执不消除下一次选择', () {
    speech(2, 8);
    speech(1, 20);
    s.selectSpeech(row(2));
    s.selectSpeech(row(1), extend: true);
    final anchor = row(2);
    speech(3, 14);
    speech(4, 4);
    expect(s.elapsedFor(anchor), const Duration(seconds: 4));
    expect(s.selectedSpeech, [anchor, row(1)]);
    s.ask();
    expect(sent, isEmpty);
    expect(s.notice, contains('重新选择'));
    s.selectSpeech(row(1), extend: true);
    s.ask();
    expect(sent.single['sourceIds'], [2, 3, 1]);
    s.selectSpeech(row(4));
    pending(4, 1, ids: [2, 3, 1]);
    expect(s.selectedSpeech.single, same(row(4)));
    s.clearSelection();
    expect(s.cue!.active, isTrue);
    expect(sent, hasLength(1));
  });

  test('A3 原位更正，迟到旧版本不能回填、拼接或重试', () {
    speech(1, 1, text: '原文');
    final first = row(1);
    pending(2, 1, revisions: [0]);
    emit('result', {'serial': 2, 'text': '完成'});
    final answer = s.latestAnswer!;
    s.selectSpeech(first);
    speech(1, 1, text: '改字', event: 'corrected', revision: 1);
    speech(1, 1, text: '改字二', event: 'corrected', revision: 2);
    speech(1, 1, text: '旧版本', event: 'corrected', revision: 1);
    speech(1, 1, text: '旧回放');
    expect(row(1), same(first));
    expect(first.original, '原文');
    expect(first.text, '改字二');
    expect(first.revision, 2);
    expect(s.quoteFor(answer), '原话已更正');
    s.ask();
    s.retryCue(answer);
    expect(sent, isEmpty);
    s.selectSpeech(first);
    s.ask();
    expect(sent.single['sourceRevisions'], [2]);
  });

  test('A4 选句不打断，改答只替换现场请求，旧增量和普通否定不撤答', () {
    speech(1, 1);
    pending(2, 1);
    final old = s.cue!;
    emit('preview', {'serial': 2, 'text': '正在读'});
    emit('chatPending', {'serial': 2, 'text': '私下问'});
    final private = s.chat!;
    speech(2, 4, channel: 'mic', speaker: 'me');
    emit('focus', {'focus': 1, 'queued': 2});
    expect(s.candidate, isNull);
    speech(3, 5, channel: 'mic', speaker: 'room', echo: true);
    emit('focus', {'focus': 1, 'queued': 3});
    expect(s.candidate, isNull);
    speech(4, 8, text: '新版不再支持导出');
    emit('focus', {'focus': 1, 'queued': 4});
    expect(s.candidate, same(row(4)));
    s.selectSpeech(row(4));
    s.clearSelection();
    expect(sent, isEmpty);
    expect(old.active, isTrue);
    s.ask('cue', s.candidate!.id);
    expect(sent.single, {'cmd': 'ask', 'action': 'cue', 'id': 4, 'sid': 2});
    expect(s.cue, same(old));
    pending(5, 4);
    expect(s.candidate, isNull);
    expect(old.status, Status.cancelled);
    expect(old.text, '正在读');
    emit('preview', {'serial': 2, 'operationId': 2, 'text': '晚到'});
    emit('cancelled', {'serial': 5, 'operationId': 2});
    emit('cleared', {'serial': 5, 'operationId': 2});
    expect(s.cue!.active, isTrue);
    expect(s.cue!.text, isEmpty);
    expect(s.chat, same(private));
    expect(s.live, isTrue);
    emit('result', {'serial': 5, 'focus': 4, 'text': '新回答'});
    emit('result', {'serial': 5, 'focus': 4, 'text': '重复完成'});
    expect(s.latestAnswer!.text, '新回答');
    expect(old.text, '正在读');
  });

  test('A3 同一末句不同范围不去重，重复同一范围仅回跳', () {
    speech(1, 1);
    speech(2, 3, group: 1);
    pending(2, 2, ids: [1, 2]);
    final revealed = <Entry>[];
    s.reveal = revealed.add;
    s.askRange(row(1), row(2));
    expect(revealed, [s.cue]);
    expect(sent, isEmpty);
    s.askRange(row(2), row(2));
    expect(sent.single['startId'], 2);
    expect(sent.single['sourceIds'], [2]);
    expect(sent.single['id'], 2);
    pending(3, 2);
    s.askRange(row(1), row(2));
    expect(sent.last['startId'], 1);
    expect(sent.last['id'], 2);
  });

  test('F07 交叠按开始秒和稳定 ID 排，回调顺序不决定先后', () {
    speech(2, 10.5);
    speech(3, 10.25, speaker: 'me', channel: 'mic');
    speech(1, 10.5);
    expect(s.entries.where((r) => r.role == Role.speech).map((r) => r.id),
        [3, 1, 2]);
  });

  test('F07 更正起点而采集顺序不变时，原话仍在自己的回答之前', () {
    speech(1, 5);
    pending(2, 1);
    final before = s.entries.toList();
    speech(1, 5.25, event: 'corrected', revision: 1);
    expect(s.entries, before);
    expect(row(1).start, 5.25);
    speech(2, 9);
    speech(2, 4, event: 'corrected', revision: 1);
    expect(s.entries.skip(1), [row(2), row(1), s.cue]);
    expect(s.elapsedFor(row(1)), const Duration(milliseconds: 1250));
  });

  test('重绘前已插入片段或切题，旧的整段答与停止按钮都不能操作新内容', () {
    speech(1, 2);
    speech(3, 6, group: 1);
    final visible = s.paragraphs.last;
    pending(2, 3);
    final old = s.cue!;
    speech(2, 4, group: 1);
    s.askRange(visible.first, visible.last, visible: visible);
    pending(4, 2);
    s.cancel('cue', old);
    expect(sent, isEmpty);
    expect(s.cue!.stopping, isFalse);
    expect(s.notice, contains('重新选择'));
    s.cancel('cue', s.cue);
    expect(sent.single['operationId'], 4);
  });

  test('4096 条原话中间插入和修订保留全部引用与已选锚点', () {
    for (var i = 1; i <= 4096; i++) {
      if (i != 1000) speech(i, i * 2.0, group: i - (i - 1) % 4);
    }
    final selected = row(4002);
    s.selectSpeech(selected);
    speech(1000, 2000, group: 997);
    speech(2, 4, group: 1, revision: 1, event: 'corrected', text: '更正');
    final projection = s.paragraphs;
    expect(projection, hasLength(1025));
    expect(projection.expand((group) => group), s.entries);
    expect(s.selectedSpeech.single, same(selected));
    expect(s.headOf(selected), same(row(4001)));
    pending(2, 4002);
    emit('preview', {'serial': 2, 'text': '正文'});
    expect(s.paragraphs.last.single, same(s.cue));
    expect(s.selectedSpeech.single, same(selected));
  });

  test('F02 等待时停止，定稿只更新原行，旧结果不得复活', () {
    pending(2, 0);
    final waiting = s.cue!;
    s.cancel('cue');
    speech(1, 2);
    pending(4, 1, operation: 2);
    expect(s.cue, same(waiting));
    expect(s.cue!.stopping, isTrue);
    expect(sent.single, {
      'cmd': 'cancel',
      'sid': 2,
      'lane': 'cue',
      'operationId': 2,
      'serial': 2
    });
    emit('cancelled', {'serial': 4, 'operationId': 2});
    emit('result', {'serial': 4, 'focus': 1, 'text': '旧结果'});
    expect(waiting.status, Status.cancelled);
    expect(waiting.text, isEmpty);
    expect(s.cue, isNull);
  });

  test('F08 同一最新题入口，快捷键原样传原生时间，点击留给宿主补时', () {
    speech(1, 2);
    pending(2, 1);
    final revealed = <Entry>[];
    s.reveal = revealed.add;
    s.ask();
    emit('hotkey', {'sid': 2, 'pressedAt': 3.500001});
    emit('hotkey', {'sid': 1, 'pressedAt': 2.5});
    expect(sent, [
      {'cmd': 'ask', 'action': 'latest', 'sid': 2},
      {'cmd': 'ask', 'action': 'latest', 'sid': 2, 'pressedAt': 3.500001}
    ]);
    expect(revealed, isEmpty);
    expect(s.cue!.id, 1);
  });

  test('旧协议不猜跨句，等尾音的停止在锁题后仅重绑新序号', () {
    for (final id in [1, 2]) {
      emit('turn', {
        'channel': 'mic',
        'turn': {'id': id, 'speaker': 'room', 'text': '第$id句'}
      });
    }
    expect(s.elapsedFor(row(2)), isNull);
    expect(groups(), [
      [1],
      [2]
    ]);
    s.askRange(row(1), row(2));
    expect(sent, isEmpty);
    s.askRange(row(2), row(2));
    expect(sent.single['id'], 2);
    emit('pending', {'serial': 2, 'focus': 0, 'waiting': true});
    s.cancel('cue');
    emit('pending', {'serial': 4, 'focus': 2});
    emit('pending', {'serial': 4, 'focus': 2});
    expect(sent.skip(1), [
      {'cmd': 'cancel', 'lane': 'cue', 'sid': 2, 'serial': 2},
      {'cmd': 'cancel', 'lane': 'cue', 'sid': 2, 'serial': 4},
    ]);
    expect(s.quoteFor(s.cue!), '第2句');
    emit('result', {'serial': 4, 'focus': 2, 'text': '已停止的旧稿'});
    expect(s.entries.last.status, Status.cancelled);
    expect(s.entries.last.text, isEmpty);
    expect(s.latestAnswer, isNull);
  });

  test('A1 只给自动转写标声源，来自不明麦克风的候选需手选', () {
    speech(1, 1);
    pending(2, 1);
    emit('turn', {
      'channel': 'mic',
      'manualOnly': true,
      'groupStartId': 2,
      'turn': {'id': 2, 'speaker': 'room', 'text': '可能来自现场'}
    });
    emit('focus', {'focus': 1, 'queued': 2});
    expect(row(1).speakerConfirmed, isFalse);
    expect(s.candidate, isNull);
    s.askRange(row(2), row(2));
    expect(sent.single['sourceIds'], [2]);
    emit('corrected', {
      'channel': 'mic',
      'speakerConfirmed': true,
      'manualOnly': false,
      'revision': 1,
      'turn': {'id': 2, 'speaker': 'other', 'text': '可能来自现场'}
    });
    expect(row(2).speakerConfirmed, isTrue);
    expect(s.candidate, same(row(2)));
    emit('turn', {
      'channel': 'typed',
      'turn': {'id': 3, 'speaker': 'me', 'text': '补录'}
    });
    expect(row(3).speakerConfirmed, isTrue);
  });

  test('A3 暂停和恢复保留同段，重开和新会话隔离选中及定稿', () {
    speech(1, 1);
    s.selectSpeech(row(1));
    final old = row(1);
    emit('stopped', {'paused': true});
    emit('started', {'resumed': true, 'sid': 3, 'source': 'both'});
    speech(2, 3, capture: 3, group: 1);
    expect(groups(), [
      [1],
      [2]
    ]);
    expect(s.selectedSpeech.single, old);
    emit('stopped');
    emit('started', {'sid': 4, 'segment': 2, 'source': 'mic'});
    expect(s.selectedSpeech, isEmpty);
    speech(1, 0.5, capture: 4, speaker: 'me', channel: 'mic');
    sent.clear();
    s.askRange(old, row(1));
    expect(sent, isEmpty);
    s.askRange(row(1), row(1));
    expect(sent.single['sid'], 4);
    expect(s.elapsedFor(row(1)), Duration.zero);
    s.selectSpeech(row(1));
    emit('reset', {'sid': 5, 'conversation_id': 'b'});
    emit('pending', {'sid': 4, 'serial': 6, 'focus': 1, 'operationId': 4});
    expect(s.turn(1, 1), isNull);
    expect(s.entries, isEmpty);
    expect(s.selectedSpeech, isEmpty);
    expect(s.cue, isNull);
  });

  test('A4 停止请求传输失败恰遇定稿，允许在新执行序号重试', () async {
    final transport = CueSession((m) async {
      if (m['cmd'] == 'cancel') {
        sent.add(m);
        if (m['serial'] == 2) throw PlatformException(code: 'offline');
      }
    });
    addTearDown(transport.dispose);
    transport.receive({'event': 'started', 'sid': 2, 'segment': 1});
    transport.receive(
        {'event': 'pending', 'serial': 2, 'operationId': 2, 'focus': 0});
    transport.cancel('cue');
    transport.receive(
        {'event': 'pending', 'serial': 4, 'operationId': 2, 'focus': 1});
    await Future<void>.delayed(Duration.zero);
    expect(transport.notice, contains('发送失败'));
    expect(transport.cue!.stopping, isFalse);
    transport.cancel('cue');
    expect(sent.last['operationId'], 2);
    expect(sent.last['serial'], 4);
  });

  test('A4 等待、定稿、取消、改答和迟到终态的 8 种事件交错，各回放 20 次', () {
    speech(1, 1);
    speech(2, 8);
    emit('chatPending', {'serial': 2, 'text': '私聊'});
    final chat = s.chat!;
    for (var round = 0; round < 20; round++) {
      for (var scenario = 0; scenario < 8; scenario++) {
        final op = (round * 8 + scenario + 1) * 10;
        final locked = op + 2;
        final next = op + 4;
        sent.clear();
        pending(op, 0);
        final old = s.cue!;
        void lock() => pending(locked, 1, operation: op);
        void stop() {
          s.cancel('cue');
          s.cancel('cue');
        }

        void terminal(int serial, String event) =>
            emit(event, {'serial': serial, 'operationId': op, 'text': '旧终帧'});
        switch (scenario) {
          case 0:
            stop();
            terminal(op, 'cancelled');
            lock();
          case 1:
            stop();
            lock();
            terminal(locked, 'cancelled');
          case 2:
            lock();
            stop();
            terminal(locked, 'result');
          case 3:
            lock();
            stop();
            terminal(locked, 'failed');
          case 4:
            lock();
            terminal(locked, 'result');
            stop();
          case 5:
            stop();
            pending(next, 2);
            terminal(locked, 'cancelled');
          case 6:
            lock();
            emit('preview', {'serial': locked, 'text': '已读'});
            stop();
            emit('preview', {'serial': locked, 'text': '迟到预览'});
          case 7:
            lock();
            terminal(op, 'failed');
            expect(s.cue, same(old));
            terminal(locked, 'result');
            terminal(locked, 'cancelled');
        }
        pending(next, 2);
        emit('result', {'serial': next, 'operationId': op, 'text': '错操作'});
        emit('preview', {'serial': next, 'operationId': next, 'text': '正确'});
        pending(next + 1, 1, operation: op);
        terminal(locked, 'result');
        expect(s.cue!.text, '正确');
        expect(s.cue!.stopping, isFalse);
        expect(s.chat, same(chat));
        final completed = scenario == 4 || scenario == 7;
        expect(old.status, completed ? Status.done : Status.cancelled);
        expect(
            old.text,
            completed
                ? '旧终帧'
                : scenario == 6
                    ? '已读'
                    : '');
        expect(sent, hasLength(completed ? 0 : 1));
        if (!completed) expect(sent.single['operationId'], op);
        emit('result', {'serial': next, 'operationId': next, 'text': '新终帧'});
        expect(s.latestAnswer!.text, '新终帧');
      }
    }
    expect(s.entries.where((e) => e.role == Role.cue), hasLength(320));
  });

  test('目录默认和手动选项分开，刷新不改已经开始的回答参数', () {
    emit('models', {
      'preferred': 'm',
      'items': [
        {
          'id': 'm',
          'name': '模型甲',
          'defaultEffort': 'medium',
          'liveEffort': 'low'
        }
      ]
    });
    expect(s.description(), contains('模型甲'));
    expect(s.description(), contains('私聊 中'));
    expect(s.description(), contains('回答 低'));
    expect(s.options['model'], '');
    expect(s.options['effort'], '');
    emit('pending', {'serial': 2, 'focus': 1, 'model': 'm', 'effort': 'low'});
    emit('models', {
      'items': [
        {'id': 'n', 'default': true, 'defaultEffort': 'high'}
      ]
    });
    expect(s.defaultModel?['id'], 'n');
    expect(s.description(), contains('高'));
    expect(s.cue!.config, '模型甲 · 低');
    s.applyOptions('n', 'medium', '', false);
    expect(s.description(), 'n · 中');
  });
}
