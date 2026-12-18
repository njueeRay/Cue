import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/response.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/style.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  final sent = <Packet>[];
  void emit(String event, [Packet data = const {}]) =>
      s.receive({'event': event, ...data});

  setUp(() {
    sent.clear();
    s = CueSession((p) async => sent.add(p));
    emit('hello', {'sid': 1, 'conversation_id': 'ui'});
  });
  tearDown(() => s.dispose());

  Packet member(int id, [Packet data = const {}]) => {
        'id': id,
        'name': '核对员',
        'role': '审查文字',
        'practice': false,
        'phase': 'chat',
        'paused': false,
        'busy': 0,
        'docs': [],
        'channels': [],
        ...data,
      };
  Packet host(int n, [Packet data = const {}]) => member(3, {
        'practice': true,
        'phase': n == 0 ? 'ready' : 'answering',
        'step': n,
        'question': n == 0 ? '' : '第$n题的原文',
        'helped': [],
        ...data,
      });
  void state(List<Packet> people) => emit('roomState', {'members': people});
  void ack(Packet p, {bool ok = true}) => emit('roomAck', {
        'op': p['op'],
        'requestId': p['requestId'],
        'ok': ok,
        if (!ok) 'message': '模拟拒绝'
      });
  void post(int serial, int id, String op,
          [String text = '', Packet? request]) =>
      emit('roomPost', {
        'serial': serial,
        'replyTo': id,
        'requestId': request?['requestId'] ?? 'p$serial',
        'targets': [id],
        'recipients': [s.memberLabel(id)],
        'author': s.memberLabel(id),
        'op': op,
        'text': text,
      });
  void reply(int serial, int id, String status, String text) =>
      emit('roomReply', {
        'serial': serial,
        'id': id,
        'status': status,
        'text': text,
        'retryable': status == 'failed',
      });
  void start() => emit('started', {'sid': 2, 'segment': 1, 'source': 'both'});
  void speech(int id, {String channel = 'mic', bool echo = false}) =>
      emit('turn', {
        'channel': channel,
        'suspectedEcho': echo,
        'groupStartId': id,
        'turn': {'id': id, 'speaker': 'me', 'text': '口述$id'}
      });
  Future<void> mount(WidgetTester t,
      [Size size = const Size(788, 850), double scale = 1]) async {
    t.view.physicalSize = size;
    t.view.devicePixelRatio = 1;
    t.platformDispatcher.textScaleFactorTestValue = scale;
    addTearDown(t.view.resetPhysicalSize);
    addTearDown(t.view.resetDevicePixelRatio);
    addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
    await t.pumpWidget(CueApp(session: s));
    await t.pumpAndSettle();
  }

  Finder key(String id) => find.byKey(Key(id));
  Future<void> tap(WidgetTester t, String id) async {
    final f = key(id);
    expect(f, findsOneWidget, reason: id);
    await t.ensureVisible(f);
    await t.pumpAndSettle();
    await t.tap(f);
    await t.pumpAndSettle();
  }

  Future<void> enter(WidgetTester t, String text,
      [String id = 'composer']) async {
    await t.ensureVisible(key(id));
    await t.enterText(key(id), text);
    await t.pumpAndSettle();
  }

  String draft(WidgetTester t) =>
      t.widget<TextField>(key('composer')).controller!.text;
  bool disabled(WidgetTester t, String id) =>
      t.widget<Tap>(key(id)).run == null;

  testWidgets('只填职责即可私密加入，保留当前成员和未发草稿', (t) async {
    state([member(1)]);
    await mount(t, const Size(360, 316));
    await tap(t, 'room-address');
    await tap(t, 'room-reply-1');
    await enter(t, '原草稿');
    await tap(t, 'add');
    await tap(t, 'room-invite');
    expect(key('room-history'), findsNothing);
    expect(key('room-preview'), findsNothing);
    await enter(t, '   ', 'room-role');
    expect(disabled(t, 'room-join'), isTrue);
    await enter(t, '检查工期风险', 'room-role');
    await tap(t, 'room-join');
    expect(sent.single['op'], 'join');
    expect(sent.single['name'], '成员');
    expect(sent.single['role'], '检查工期风险');
    expect(sent.single['practice'], isFalse);
    for (final field in ['docs', 'channels', 'topic', 'history']) {
      expect(sent.single[field], isEmpty);
    }
    state([
      member(1),
      member(2, {'name': '成员'})
    ]);
    ack(sent.single);
    await t.pumpAndSettle();
    expect(s.targets, [1]);
    expect(s.replyTo, 1);
    expect(draft(t), '原草稿');
  });

  testWidgets('同名成员单选即切换，离场后直接选其他人，不带出原稿', (t) async {
    state([member(1), member(2)]);
    await mount(t);
    await tap(t, 'room-address');
    expect(key('room-target-1'), findsNothing);
    expect(key('room-record'), findsNothing);
    expect(key('room-apply'), findsNothing);
    await tap(t, 'room-reply-1');
    await enter(t, '仅给一号');
    state([member(2)]);
    await t.pumpAndSettle();
    await tap(t, 'room-address');
    expect(key('room-remove-invalid'), findsNothing);
    expect(key('room-private'), findsOneWidget);
    await tap(t, 'room-reply-2');
    expect(s.targets, [2]);
    expect(s.replyTo, 2);
    expect(draft(t), isEmpty);
    expect(sent, isEmpty);
  });

  testWidgets('从原入口邀请，授权预览、资料版本、失败重试和无授权重邀', (t) async {
    void docs(int rev) => emit('context', {
          'rev': rev,
          'documents': [
            for (final kind in ['private', 'prep', 'project'])
              {'id': kind, 'name': kind, 'kind': kind, 'text': '不得透传的原文'}
          ]
        });
    docs(2);
    await mount(t);
    expect(key('room-address'), findsNothing);
    expect(key('options'), findsOneWidget);
    await enter(t, '私人内容');
    await tap(t, 'add');
    await tap(t, 'room-invite');
    expect(disabled(t, 'room-join'), isTrue);
    await enter(t, '甲' * 41, 'room-name');
    await enter(t, '审查文字', 'room-role');
    expect(disabled(t, 'room-join'), isTrue);
    await enter(t, '核对员', 'room-name');
    await tap(t, 'room-options');
    expect(key('room-doc-prep'), findsNothing);
    expect(key('room-doc-private'), findsNothing);
    await enter(t, '共享主题', 'room-topic');
    await enter(t, '同意分享的摘录', 'room-history');
    await tap(t, 'room-doc-project');
    docs(3);
    await t.pumpAndSettle();
    expect(disabled(t, 'room-preview'), isTrue);
    await tap(t, 'room-clear-docs');
    await tap(t, 'room-doc-project');
    await tap(t, 'room-system');
    await tap(t, 'room-preview');
    expect(sent, isEmpty);
    expect(
        find.text('私聊、求助和草稿不共享。成员使用独立线程，沿用 Codex 账号级指令，计入用量。'), findsOneWidget);
    docs(4);
    await t.pumpAndSettle();
    expect(disabled(t, 'room-join'), isTrue);
    await tap(t, 'room-edit');
    await tap(t, 'room-doc-project');
    await tap(t, 'room-preview');
    await tap(t, 'room-join');
    expect(sent.single['docs'], ['project']);
    expect(sent.single['channels'], ['system']);
    expect(sent.single['revision'], 4);
    expect(sent.single['history'], '同意分享的摘录');
    expect(sent.single.toString(), isNot(contains('私人内容')));
    expect(sent.single.toString(), isNot(contains('不得透传的原文')));
    expect(disabled(t, 'room-join'), isTrue);
    ack(sent.single, ok: false);
    await t.pumpAndSettle();
    await tap(t, 'room-join');
    state([
      member(1, {
        'topic': '共享主题',
        'history': '同意分享的摘录',
        'channels': ['system'],
        'docs': ['project']
      })
    ]);
    ack(sent.last);
    await t.pumpAndSettle();
    expect(draft(t), '私人内容');
    expect(s.targets, isEmpty);
    await tap(t, 'room-address');
    await tap(t, 'room-detail-1');
    expect(find.textContaining('独立线程'), findsNothing);
    await tap(t, 'room-scope-1');
    expect(find.textContaining('独立线程'), findsOneWidget);
    await tap(t, 'room-leave-1');
    expect(sent.last['op'], 'leave');
    state([]);
    ack(sent.last);
    await t.pumpAndSettle();
    await tap(t, 'room-private');
    await tap(t, 'add');
    await tap(t, 'room-invite');
    await tap(t, 'room-reinvite-0');
    await tap(t, 'room-join');
    expect(sent.last['name'], '核对员');
    for (final field in ['docs', 'channels', 'topic', 'history']) {
      expect(sent.last[field], isEmpty);
    }
    ack(sent.last);
    await t.pumpAndSettle();
  });

  testWidgets('三位同名成员、私人草稿分开，点名、仅记录、暂停失效不改投', (t) async {
    state([member(1), member(2), member(3)]);
    await mount(t);
    await enter(t, '自己的草稿');
    await tap(t, 'room-address');
    await tap(t, 'room-more');
    await tap(t, 'room-target-1');
    await tap(t, 'room-reply-2');
    await tap(t, 'room-apply');
    expect(draft(t), isEmpty);
    await enter(t, '共享');
    await tap(t, 'send');
    expect(sent.single['targets'], [1, 2]);
    expect(sent.single['replyTo'], 2);
    await enter(t, '下一条');
    ack(sent.last);
    await t.pumpAndSettle();
    expect(draft(t), '下一条');
    await tap(t, 'room-address');
    await tap(t, 'room-more');
    await tap(t, 'room-record');
    await tap(t, 'room-apply');
    await enter(t, '记录');
    await tap(t, 'send');
    expect(sent.last['replyTo'], 0);
    ack(sent.last);
    await t.pumpAndSettle();
    await enter(t, '不能改投');
    state([
      member(1),
      member(2, {'paused': true}),
      member(3)
    ]);
    await t.pumpAndSettle();
    expect(disabled(t, 'send'), isTrue);
    await t.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent, hasLength(2));
    state([]);
    await t.pumpAndSettle();
    expect(draft(t), '不能改投');
    await tap(t, 'room-address');
    await tap(t, 'room-private');
    expect(draft(t), '自己的草稿');
    await tap(t, 'send');
    expect(sent.last['cmd'], 'chat');
    expect(sent.last['text'], '自己的草稿');
  });

  testWidgets('排队可取消，纯文本不链接，重试换 serial，和私聊并存', (t) async {
    state([member(1), member(2)]);
    await mount(t);
    await enter(t, '私聊');
    await tap(t, 'send');
    emit('chatPending', {'requestId': sent.last['requestId'], 'serial': 1});
    await t.pumpAndSettle();
    await tap(t, 'room-address');
    await tap(t, 'room-reply-2');
    await enter(t, '讨论');
    await tap(t, 'send');
    expect(sent.last['op'], 'send');
    ack(sent.last);
    post(1, 2, 'send', '讨论');
    reply(1, 2, 'queued', '');
    await t.pumpAndSettle();
    await tap(t, 'room-cancel-1');
    expect(sent.last['op'], 'cancel');
    expect(sent.last['serial'], 1);
    ack(sent.last);
    post(2, 1, 'send', '请核对');
    reply(2, 1, 'failed', '');
    await t.pumpAndSettle();
    await tap(t, 'room-retry-2');
    expect(sent.last['serial'], 2);
    ack(sent.last);
    const raw = '**原文** [点击](https://example.invalid)';
    post(3, 1, 'retry');
    reply(3, 1, 'done', raw);
    await t.pumpAndSettle();
    expect(find.byType(ResponseText), findsNothing);
    expect(key('room-read-3'), findsNothing);
    await tap(t, 'room-copy-3');
    expect(sent.last, containsPair('text', raw));
    expect(s.chat, isNotNull);
  });
  testWidgets('练习口述、长停顿、私下求助、补充、退回改稿和显式提交', (t) async {
    await mount(t);
    start();
    expect(sent.single['cmd'], 'compact');
    sent.clear();
    speech(1);
    state([host(0)]);
    await t.pumpAndSettle();
    expect(key('ask'), findsNothing);
    await tap(t, 'practice-begin');
    expect(sent.single['op'], 'begin');
    expect(sent.last['step'], 0);
    ack(sent.last);
    post(11, 3, 'begin');
    reply(11, 3, 'done', '第1题的原文');
    state([host(1)]);
    await t.pumpAndSettle();
    await tap(t, 'practice-answer');
    await enter(t, '自己的答题稿');
    await t.sendKeyEvent(LogicalKeyboardKey.enter);
    await t.pump(const Duration(minutes: 1));
    expect(sent, hasLength(1));
    await enter(t, '自己的答题稿');
    speech(2, channel: 'system');
    speech(3, echo: true);
    speech(4);
    speech(5);
    await t.pumpAndSettle();
    await tap(t, 'practice-mic');
    expect(find.textContaining('迟到'), findsOneWidget);
    for (final id in [1, 2, 3]) {
      expect(key('practice-turn-1-$id'), findsNothing);
    }
    await tap(t, 'practice-turn-1-5');
    await tap(t, 'practice-turn-1-4');
    await tap(t, 'practice-insert');
    expect(draft(t), '自己的答题稿\n口述4\n口述5');
    expect(sent, hasLength(1));
    await tap(t, 'practice-help');
    expect(sent.last['op'], 'help');
    expect(sent.last.containsKey('text'), isFalse);
    state([
      host(1, {
        'helped': [1]
      })
    ]);
    ack(sent.last);
    await t.pumpAndSettle();
    expect(draft(t), isEmpty);
    expect(key('practice-submit'), findsNothing);
    speech(6);
    await t.pumpAndSettle();
    await tap(t, 'practice-quote');
    expect(draft(t), '第1题的原文');
    expect(sent, hasLength(2));
    await enter(t, '${draft(t)}\n请给提示');
    await tap(t, 'send');
    expect(sent.last['cmd'], 'chat');
    expect(sent.last['text'], '第1题的原文\n请给提示');
    emit('chatPending',
        {'requestId': sent.last['requestId'], 'serial': 13, 'live': true});
    await t.pumpAndSettle();
    await tap(t, 'practice-return');
    expect(draft(t), '自己的答题稿\n口述4\n口述5');
    expect(find.textContaining('已求助'), findsOneWidget);
    speech(7);
    await t.pumpAndSettle();
    await tap(t, 'practice-mic');
    expect(key('practice-turn-1-6'), findsNothing);
    await tap(t, 'practice-turn-1-7');
    await tap(t, 'practice-insert');
    await enter(t, '改稿');
    await tap(t, 'practice-submit');
    expect(sent.last['op'], 'submit');
    expect(sent.last['step'], 1);
    expect(sent.last['text'], '改稿');
    expect(disabled(t, 'practice-submit'), isTrue);
    ack(sent.last, ok: false);
    await t.pumpAndSettle();
    expect(draft(t), '改稿');
    await tap(t, 'practice-submit');
    await enter(t, '新输入留稿');
    ack(sent.last);
    post(12, 3, 'submit', '改稿');
    reply(12, 3, 'done', '第2题的原文');
    state([
      host(2, {
        'helped': [1]
      })
    ]);
    await t.pumpAndSettle();
    expect(draft(t), '新输入留稿');
    expect(disabled(t, 'practice-submit'), isTrue);
    await tap(t, 'practice-answer');
    expect(draft(t), isEmpty);
    expect(sent.where((p) => p['op'] == 'submit'), hasLength(2));
    expect(s.chat, isNotNull);
  });

  testWidgets('练习邀请清掉来源，跳过与复盘不带稿，已结束的主持不占下一场', (t) async {
    await mount(t, const Size(360, 316));
    await tap(t, 'add');
    await tap(t, 'room-invite');
    await enter(t, '主持', 'room-name');
    await enter(t, '围绕口播逐题练习', 'room-role');
    await tap(t, 'room-options');
    await tap(t, 'room-mic');
    await tap(t, 'room-practice');
    expect(key('room-mic'), findsNothing);
    await tap(t, 'room-preview');
    expect(find.textContaining('清除其旧转写'), findsOneWidget);
    await tap(t, 'room-join');
    expect(sent.last['channels'], isEmpty);
    expect(sent.last['practice'], isTrue);
    ack(sent.last);
    state([host(1)]);
    await t.pumpAndSettle();
    await tap(t, 'practice-answer');
    await enter(t, '不要发出去');
    await tap(t, 'practice-details');
    await tap(t, 'practice-skip');
    expect(sent.last['op'], 'skip');
    expect(sent.last.containsKey('text'), isFalse);
    ack(sent.last);
    state([
      host(2, {
        'helped': [1]
      })
    ]);
    await t.pumpAndSettle();
    await tap(t, 'practice-details');
    expect(find.textContaining('不计作独立作答'), findsOneWidget);
    await tap(t, 'practice-review');
    expect(sent.last['op'], 'review');
    expect(sent.last.containsKey('text'), isFalse);
    ack(sent.last);
    const note = '个人记录 · 第 1 题曾求助，不能算作独立作答。';
    post(7, 3, 'review');
    reply(7, 3, 'done', note);
    final ended = host(2, {
      'phase': 'ended',
      'helped': [1]
    });
    state([ended]);
    await t.pumpAndSettle();
    expect(key('room-read-7'), findsNothing);
    expect(key('practice-begin'), findsNothing);
    expect(key('practice-answer'), findsNothing);
    expect(find.textContaining('个人记录'), findsOneWidget);
    await tap(t, 'room-address');
    state([
      ended,
      host(0, {'id': 4})
    ]);
    await t.pumpAndSettle();
    await tap(t, 'practice-begin');
    expect(sent.last['id'], 4);
    ack(sent.last);
    await t.pumpAndSettle();
    await tap(t, 'room-address');
    await tap(t, 'room-detail-3');
    await tap(t, 'room-leave-3');
    expect(sent.last['id'], 3);
    ack(sent.last);
    await t.pumpAndSettle();
  });

  testWidgets('朗读只认最后名册确认的主持终稿，切题、暂停、收音和复盘及时撤销', (t) async {
    state([host(0)]);
    await mount(t);
    post(8, 3, 'begin');
    reply(8, 3, 'writing', '第1题');
    await t.pumpAndSettle();
    expect(key('room-read-8'), findsNothing);
    reply(8, 3, 'done', '第1题的原文');
    await t.pumpAndSettle();
    expect(key('room-read-8'), findsNothing);
    state([host(1)]);
    await t.pumpAndSettle();
    expect(sent, isEmpty);
    await tap(t, 'room-read-8');
    expect(sent.single['cmd'], 'readAloud');
    expect(sent.single['text'], '第1题的原文');
    await tap(t, 'room-stop-reading');
    expect(sent.last['cmd'], 'stopReading');
    await tap(t, 'room-read-8');
    state([
      host(1, {'paused': true})
    ]);
    await t.pumpAndSettle();
    expect(sent.last['cmd'], 'stopReading');
    expect(key('room-read-8'), findsNothing);
    state([
      host(1, {'busy': 9})
    ]);
    post(9, 3, 'skip');
    reply(9, 3, 'failed', '部分内容');
    state([host(1)]);
    await t.pumpAndSettle();
    expect(key('room-read-9'), findsNothing);
    await tap(t, 'room-retry-9');
    ack(sent.last);
    post(10, 3, 'retry');
    state([
      host(1, {'busy': 10})
    ]);
    reply(10, 3, 'done', '第2题的原文');
    await t.pumpAndSettle();
    expect(key('room-read-10'), findsNothing);
    state([host(2)]);
    await t.pumpAndSettle();
    expect(key('room-read-10'), findsOneWidget);
    expect(key('room-read-8'), findsNothing);
    start();
    await t.pumpAndSettle();
    expect(key('room-read-10'), findsNothing);
    emit('stopped', {'paused': true});
    await t.pumpAndSettle();
    expect(key('room-read-10'), findsNothing);
    state([
      host(2, {'phase': 'ended'})
    ]);
    await t.pumpAndSettle();
    expect(key('room-read-10'), findsNothing);
  });

  testWidgets('暂停保持作答，撤权后同名同题重开不复用旧稿，不误收更正前文字', (t) async {
    state([host(1)]);
    await mount(t);
    start();
    await tap(t, 'practice-answer');
    await enter(t, '保留');
    state([
      host(1, {'paused': true})
    ]);
    await t.pumpAndSettle();
    expect(disabled(t, 'practice-submit'), isTrue);
    await tap(t, 'practice-resume');
    ack(sent.last);
    state([host(1)]);
    await t.pumpAndSettle();
    expect(draft(t), '保留');
    expect(disabled(t, 'practice-submit'), isFalse);
    speech(1);
    await t.pumpAndSettle();
    await tap(t, 'practice-mic');
    await tap(t, 'practice-turn-1-1');
    emit('corrected', {
      'channel': 'mic',
      'revision': 1,
      'turn': {'id': 1, 'text': '已修订', 'speaker': 'me'}
    });
    await t.pumpAndSettle();
    expect(disabled(t, 'practice-insert'), isTrue);
    await tap(t, 'practice-turn-1-1');
    await tap(t, 'practice-insert');
    expect(draft(t), '保留\n已修订');
    state([
      host(0, {'paused': true})
    ]);
    state([host(1)]);
    await t.pumpAndSettle();
    expect(disabled(t, 'practice-submit'), isTrue);
    await tap(t, 'practice-answer');
    expect(draft(t), isEmpty);
    expect(sent.where((p) => p['op'] == 'submit'), isEmpty);
  });
  for (final (size, scale) in [
    (const Size(320, 275), 1.3),
    (const Size(360, 316), 1.0),
    (const Size(418, 355), 1.0),
    (const Size(788, 850), 1.0),
  ]) {
    testWidgets('双路同时生成与练习，字号 $scale 窗口 $size 可见录音和停止', (t) async {
      start();
      state([
        member(1),
        member(2),
        host(1, {'name': '长名称' * 13})
      ]);
      speech(1);
      s.submit('私聊问题');
      emit('chatPending',
          {'requestId': sent.last['requestId'], 'serial': 1, 'live': true});
      emit('pending', {
        'serial': 1,
        'focus': 1,
        'operationId': 2,
        'sourceIds': [1]
      });
      await mount(t, size, scale);
      expect(key('stop').hitTestable(), findsOneWidget);
      await tap(t, 'practice-answer');
      await enter(t, '合成草稿\n第二行');
      expect(key('practice-submit').hitTestable(), findsOneWidget);
      expect(key('practice-help').hitTestable(), findsOneWidget);
      expect(find.byTooltip('停止私聊').hitTestable(), findsOneWidget);
      expect(key('stop').hitTestable(), findsOneWidget);
      emit('notice', {'message': '提示' * 20});
      emit('importPending', {'count': 1});
      await t.pumpAndSettle();
      expect(draft(t), '合成草稿\n第二行');
      expect(key('stop').hitTestable(), findsOneWidget);
      expect(t.takeException(), isNull);
    });
  }

  testWidgets('求助、私聊和每题的编辑上下文隔离，迟到回执不能跨 reset', (t) async {
    state([host(1), member(2)]);
    await mount(t);
    await enter(t, '未发的私人底线');
    await tap(t, 'practice-answer');
    await enter(t, '答题草稿');
    await tap(t, 'practice-help');
    ack(sent.last);
    await t.pumpAndSettle();
    expect(disabled(t, 'room-address'), isTrue);
    expect(draft(t), isEmpty);
    await enter(t, '只要提示');
    await tap(t, 'practice-return');
    expect(draft(t), '答题草稿');
    await tap(t, 'room-address');
    expect(draft(t), '未发的私人底线');
    await tap(t, 'practice-answer');
    await tap(t, 'practice-help');
    ack(sent.last);
    await t.pumpAndSettle();
    expect(draft(t), '只要提示');
    await tap(t, 'practice-return');
    await tap(t, 'practice-submit');
    final old = sent.last;
    emit('reset', {'sid': 2, 'conversation_id': 'next'});
    await t.pumpAndSettle();
    state([host(1)]);
    await t.pumpAndSettle();
    await tap(t, 'practice-answer');
    expect(draft(t), isEmpty);
    await enter(t, '同名新题');
    ack(old);
    await t.pumpAndSettle();
    expect(draft(t), '同名新题');
    expect(sent.where((p) => p['cmd'] == 'chat'), isEmpty);
  });

  testWidgets('按已知采集下界排除跨题迟到的转写，保留本人逐句选择', (t) async {
    await mount(t);
    start();
    void mic(int id, double start, double end) => emit('turn', {
          'channel': 'mic',
          'groupStartId': id,
          'start': start,
          'end': end,
          'turn': {'id': id, 'speaker': 'me', 'text': '片段$id'}
        });
    mic(1, 10, 11);
    state([host(1)]);
    await t.pumpAndSettle();
    await tap(t, 'practice-answer');
    mic(2, 9, 9.8);
    mic(3, 10.5, 11.5);
    mic(4, 12, 12.5);
    await t.pumpAndSettle();
    await tap(t, 'practice-mic');
    for (final id in [1, 2, 3]) {
      expect(key('practice-turn-1-$id'), findsNothing);
    }
    expect(disabled(t, 'practice-insert'), isTrue);
    await tap(t, 'practice-turn-1-4');
    await tap(t, 'practice-insert');
    expect(draft(t), '片段4');
    expect(sent.where((p) => p['cmd'] == 'room'), isEmpty);
  });

  testWidgets('转写授权在接收者中可查，暂停后须重选，未确认附件不能随点名发送', (t) async {
    final sharing = member(1, {
      'channels': ['system']
    });
    state([sharing]);
    await mount(t);
    expect(find.textContaining('转写有授权'), findsOneWidget);
    await tap(t, 'room-address');
    expect(find.textContaining('点名可见 · 系统声音'), findsOneWidget);
    await tap(t, 'room-reply-1');
    await enter(t, '未发');
    await tap(t, 'room-address');
    await tap(t, 'room-detail-1');
    await tap(t, 'room-pause-1');
    expect(sent.single['op'], 'pause');
    state([
      {...sharing, 'paused': true}
    ]);
    ack(sent.last);
    await t.pumpAndSettle();
    await tap(t, 'room-detail-1');
    await tap(t, 'room-resume-1');
    expect(sent.last['op'], 'resume');
    state([sharing]);
    ack(sent.last);
    await t.pumpAndSettle();
    expect(s.addressValid, isFalse);
    await tap(t, 'room-reply-1');
    expect(s.addressValid, isTrue);
    expect(draft(t), '未发');
    emit('importPending', {'count': 1});
    await t.pumpAndSettle();
    expect(disabled(t, 'send'), isTrue);
    await t.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent.where((p) => p['op'] == 'send'), isEmpty);
  });

  for (final op in ['cancel', 'pause', 'leave']) {
    testWidgets('A03 收尾小窗可操作 $op，仍禁恢复接收', (t) async {
      start();
      state([
        member(1, {'busy': 21}),
        member(2, {'paused': true})
      ]);
      post(21, 1, 'send', '排队中的问题');
      reply(21, 1, 'queued', '');
      s.command('stop');
      emit('draining');
      sent.clear();
      await mount(t, const Size(418, 355));
      if (op == 'cancel') {
        await tap(t, 'room-cancel-21');
      } else {
        await tap(t, 'room-address');
        await tap(t, 'room-detail-2');
        expect(disabled(t, 'room-resume-2'), isTrue);
        await t.sendKeyEvent(LogicalKeyboardKey.escape);
        await t.pumpAndSettle();
        await tap(t, 'room-detail-1');
        expect(disabled(t, 'room-$op-1'), isFalse);
        await tap(t, 'room-$op-1');
      }
      expect(sent, hasLength(1));
      expect(sent.single['op'], op);
      expect(sent.single['sid'], 2);
      expect(sent.single['id'], 1);
      if (op == 'cancel') expect(sent.single['serial'], 21);
      ack(sent.single);
      await t.pumpAndSettle();
    });
  }

  Future<void> submitFirst(WidgetTester t,
      {String privateDraft = '', Size size = const Size(788, 850)}) async {
    state([host(1)]);
    await mount(t, size);
    if (privateDraft.isNotEmpty) await enter(t, privateDraft);
    await tap(t, 'practice-answer');
    await enter(t, '原稿');
    await tap(t, 'practice-submit');
    final request = sent.single;
    expect(request['op'], 'submit');
    post(31, 3, 'submit', '原稿', request);
    state([
      host(1, {'busy': 31})
    ]);
    ack(request);
    await t.pumpAndSettle();
  }

  for (final outcome in ['failed', 'cancelled', 'done']) {
    testWidgets('A04 交卷 ACK 后 $outcome 只在成功后清对应原稿', (t) async {
      await submitFirst(t);
      reply(31, 3, outcome, outcome == 'done' ? '第2题的原文' : '');
      state([host(outcome == 'done' ? 2 : 1)]);
      await t.pumpAndSettle();
      if (outcome == 'done') {
        expect(draft(t), isEmpty);
        await tap(t, 'practice-answer');
        expect(draft(t), isEmpty);
      } else {
        expect(draft(t), '原稿');
        expect(disabled(t, 'practice-submit'), isFalse);
        await enter(t, '改稿');
        await tap(t, 'practice-submit');
        expect(sent.last['step'], 1);
        expect(sent.last['text'], '改稿');
        ack(sent.last, ok: false);
        await t.pumpAndSettle();
      }
    });
  }

  testWidgets('A04 新编辑优先，删掉后重输相同文字也属于新版本', (t) async {
    await submitFirst(t);
    await enter(t, '');
    await enter(t, '原稿');
    reply(31, 3, 'done', '第2题的原文');
    state([host(2)]);
    await t.pumpAndSettle();
    expect(draft(t), '原稿');
    expect(disabled(t, 'practice-submit'), isTrue);
    await tap(t, 'practice-answer');
    expect(draft(t), isEmpty);
  });
  for (final changed in [false, true]) {
    testWidgets('A04 失败后重试换序号，同题改稿优先 changed=$changed', (t) async {
      await submitFirst(t);
      reply(31, 3, 'failed', '');
      state([host(1)]);
      await t.pumpAndSettle();
      expect(draft(t), '原稿');
      if (changed) await enter(t, '新稿');
      await tap(t, 'room-retry-31');
      final retry = sent.last;
      expect(retry['serial'], 31);
      ack(retry);
      post(32, 3, 'retry', '', retry);
      state([
        host(1, {'busy': 32})
      ]);
      reply(31, 3, 'done', '迟到的终态');
      await t.pumpAndSettle();
      expect(draft(t), changed ? '新稿' : '原稿');
      reply(32, 3, 'done', '第2题的原文');
      state([host(2)]);
      await t.pumpAndSettle();
      expect(draft(t), changed ? '新稿' : '');
      expect(sent.where((p) => p['op'] == 'submit'), hasLength(1));
    });
  }

  for (final (edit, size) in [
    ('新的补充', const Size(788, 850)),
    ('原稿', const Size(418, 355)),
    ('', const Size(788, 850)),
  ]) {
    testWidgets('RC3 A04 交卷后改稿「$edit」切回私聊，旧提交成功只清已交版本', (t) async {
      await submitFirst(t, privateDraft: '原私人草稿', size: size);
      if (edit.isNotEmpty) {
        await enter(t, '');
        await enter(t, edit);
      }
      await tap(t, 'room-address');
      expect(draft(t), '原私人草稿');
      await enter(t, '更新后的私人草稿');
      reply(31, 3, 'done', '第2题的原文');
      state([host(2), member(4)]);
      await t.pumpAndSettle();
      expect(draft(t), '更新后的私人草稿');
      await tap(t, 'practice-answer');
      expect(draft(t), isEmpty);
      await enter(t, '第二题草稿');
      await tap(t, 'practice-details');
      final saved = key('practice-draft-3-1');
      if (edit.isEmpty) {
        expect(saved, findsNothing);
      } else {
        if (edit != '原稿') expect(find.text(edit), findsOneWidget);
        expect(saved, findsOneWidget, reason: '必须能从练习详情取回第 1 题未交的新版本');
        expect(t.widget<SelectableText>(saved).data, edit);
      }
      await t.sendKeyEvent(LogicalKeyboardKey.escape);
      await t.pumpAndSettle();
      expect(draft(t), '第二题草稿');
      await tap(t, 'room-address');
      expect(draft(t), '更新后的私人草稿');
      await tap(t, 'room-address');
      await tap(t, 'room-reply-4');
      expect(draft(t), isEmpty);
      expect(sent.single['text'], '原稿');
    });
  }

  testWidgets('RC3 A04 切回私聊后暂停、恢复保留同题改稿，撤权重开不混稿', (t) async {
    await submitFirst(t, privateDraft: '私聊');
    await enter(t, '暂停稿');
    await tap(t, 'room-address');
    reply(31, 3, 'cancelled', '');
    state([
      host(1, {'paused': true})
    ]);
    await t.pumpAndSettle();
    expect(draft(t), '私聊');
    state([host(1)]);
    await t.pumpAndSettle();
    await tap(t, 'practice-answer');
    expect(draft(t), '暂停稿');
    await tap(t, 'room-address');
    state([
      host(0, {'paused': true})
    ]);
    state([host(1)]);
    await t.pumpAndSettle();
    expect(draft(t), '私聊');
    await tap(t, 'practice-answer');
    expect(draft(t), isEmpty);
    await tap(t, 'practice-details');
    expect(key('practice-draft-3-1'), findsNothing);
    expect(sent.single['text'], '原稿');
  });

  testWidgets('RC3 A04 私聊中重试成功，保留原题改稿和私人草稿', (t) async {
    await submitFirst(t, privateDraft: '私聊');
    await enter(t, '新版本');
    await tap(t, 'room-address');
    reply(31, 3, 'failed', '');
    state([host(1)]);
    await t.pumpAndSettle();
    await tap(t, 'room-retry-31');
    final retry = sent.last;
    post(32, 3, 'retry', '', retry);
    ack(retry);
    reply(32, 3, 'done', '第2题的原文');
    state([host(2)]);
    await t.pumpAndSettle();
    expect(draft(t), '私聊');
    expect(sent.map((p) => p['op']), ['submit', 'retry']);
    await tap(t, 'practice-details');
    expect(find.text('新版本'), findsOneWidget);
    expect(t.widget<SelectableText>(key('practice-draft-3-1')).data, '新版本');
  });

  for (final outcome in ['failed', 'cancelled']) {
    for (final action in [
      'reject',
      'local',
      'skip',
      'resubmit',
      'retryTwice'
    ]) {
      testWidgets('RC4 A04 $outcome 后改稿，$action 只清推进本题的版本', (t) async {
        await submitFirst(t, privateDraft: '私聊');
        void stop(int serial) {
          emit('roomReply', {
            'serial': serial,
            'id': 3,
            'status': outcome,
            'retryable': true,
          });
          state([host(1)]);
        }

        stop(31);
        await t.pumpAndSettle();
        final edit = action == 'local' ? '改' * 12001 : '改稿';
        await enter(t, edit);
        if (action == 'reject' || action == 'local') {
          await tap(t, 'practice-submit');
          if (action == 'reject') {
            expect(sent.last['text'], edit);
            ack(sent.last, ok: false);
          } else {
            expect(sent, hasLength(1));
          }
          await t.pumpAndSettle();
          expect(draft(t), edit);
        }
        final cached = action != 'local';
        if (action == 'resubmit') await tap(t, 'practice-submit');
        if (cached) await tap(t, 'room-address');
        if (action == 'skip') {
          await tap(t, 'practice-details');
          await tap(t, 'practice-skip');
        } else if (action != 'resubmit') {
          await tap(t, 'room-retry-31');
        }
        final op = switch (action) {
          'skip' => 'skip',
          'resubmit' => 'submit',
          _ => 'retry',
        };
        expect(sent.last['op'], op);
        if (op != 'submit') expect(sent.last.containsKey('text'), isFalse);
        post(32, 3, op, op == 'submit' ? edit : '', sent.last);
        ack(sent.last);
        var serial = 32;
        if (action == 'retryTwice') {
          stop(32);
          await t.pumpAndSettle();
          await tap(t, 'room-retry-32');
          ack(sent.last);
          post(++serial, 3, 'retry', '', sent.last);
        }
        reply(serial, 3, 'done', '第2题的原文');
        state([host(2)]);
        await t.pumpAndSettle();
        expect(draft(t) == (cached ? '私聊' : edit), isTrue);
        await tap(t, 'practice-answer');
        expect(draft(t), isEmpty);
        await tap(t, 'practice-details');
        final saved = key('practice-draft-3-1');
        if (op == 'submit') {
          expect(saved, findsNothing);
        } else {
          expect(saved, findsOneWidget);
          expect(t.widget<SelectableText>(saved).data == edit, isTrue);
        }
      });
    }
  }

  for (final toPrivate in [false, true]) {
    testWidgets('RC4 A04 未交卷就跳题，原稿可复制且不进入主持请求 private=$toPrivate', (t) async {
      state([host(1)]);
      await mount(t);
      await enter(t, '独立私聊');
      await tap(t, 'practice-answer');
      await enter(t, '留作复习');
      if (toPrivate) await tap(t, 'room-address');
      await tap(t, 'practice-details');
      await tap(t, 'practice-skip');
      final skip = sent.single;
      expect(skip['op'], 'skip');
      expect(skip.containsKey('text'), isFalse);
      post(1, 3, 'skip', '', skip);
      ack(skip);
      reply(1, 3, 'done', '第2题的原文');
      state([host(2)]);
      await t.pumpAndSettle();
      expect(draft(t), toPrivate ? '独立私聊' : '留作复习');
      await tap(t, 'practice-answer');
      expect(draft(t), isEmpty);
      await tap(t, 'practice-details');
      expect(t.widget<SelectableText>(key('practice-draft-3-1')).data, '留作复习');
      await t.sendKeyEvent(LogicalKeyboardKey.escape);
      await t.pumpAndSettle();
      await tap(t, 'room-address');
      expect(draft(t), '独立私聊');
      state([
        host(2, {'phase': 'ended'})
      ]);
      state([host(1)]);
      await t.pumpAndSettle();
      await tap(t, 'practice-details');
      expect(key('practice-draft-3-1'), findsNothing);
    });
  }
}
