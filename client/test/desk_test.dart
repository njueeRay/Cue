import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart' as app;
import 'package:cue_client/session.dart';
import 'package:flutter/gestures.dart' show PointerScrollEvent;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  late List<Packet> sent;
  setUp(() {
    sent = [];
    s = CueSession((command) async {
      sent.add(command);
    });
    s.receive({'event': 'hello', 'sid': 1, 'conversation_id': 'test'});
  });
  tearDown(() {
    s.dispose();
  });
  Future<void> load(WidgetTester tester,
      [Size size = const Size(788, 850)]) async {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(app.CueApp(session: s));
    await tester.pumpAndSettle();
  }

  Future<void> click(WidgetTester tester, String key) async {
    final target = find.byKey(Key(key));
    await tester.ensureVisible(target);
    await tester.tap(target);
    await tester.pumpAndSettle();
  }

  void live() {
    s.receive({
      'event': 'started',
      'sid': 2,
      'segment': 1,
      'source': 'both',
      'scope': 'system'
    });
    for (final lane in ['mic', 'system']) {
      s.receive({'event': 'audio', 'channel': lane, 'state': 'running'});
    }
    s.receive({
      'event': 'hotkeyState',
      'available': true,
      'shortcut': 'ctrlOptionSpace'
    });
  }

  testWidgets('ready 前装好接收端，随后按约定发送 hello', (tester) async {
    const channel = CueBridge.channel;
    final messenger = tester.binding.defaultBinaryMessenger;
    final calls = <MethodCall>[];
    Future<void> receive(Packet m) async {
      await messenger.handlePlatformMessage(channel.name,
          channel.codec.encodeMethodCall(MethodCall('receive', m)), (_) {});
    }

    messenger.setMockMethodCallHandler(channel, (call) async {
      calls.add(call);
      if (call.method == 'ready')
        await receive({'event': 'permissions', 'mic': 'denied'});
      return null;
    });
    addTearDown(() => messenger.setMockMethodCallHandler(channel, null));
    app.main();
    await tester.pumpAndSettle();
    expect(calls.map((e) => e.method), ['ready', 'send']);
    expect(calls.last.arguments, {'cmd': 'hello', 'sid': 0});
    await receive({'event': 'hello', 'sid': 5});
    await tester.pumpAndSettle();
    await click(tester, 'listen');
    expect(find.textContaining('麦克风未授权'), findsOneWidget);
    expect(calls.last.arguments, {'cmd': 'permissions', 'sid': 5});
    await tester.pumpWidget(const SizedBox());
  });

  testWidgets('私聊草稿、原生按键、增量、检索和复盘共用一条记录', (tester) async {
    await load(tester);
    final field = find.byKey(const Key('composer'));
    await tester.enterText(field, '原文在哪？');
    await tester.pump();
    await click(tester, 'send');
    final req = sent.single;
    expect(req['cmd'], 'chat');
    s.receive({
      'event': 'chatPending',
      'serial': 1,
      'text': '原文在哪？',
      'requestId': req['requestId']
    });
    s.receive({
      'event': 'chatActivity',
      'serial': 1,
      'kind': 'search',
      'text': '公开文档'
    });
    s.receive({'event': 'chatPreview', 'serial': 1, 'text': '第一段'});
    await tester.pumpAndSettle();
    await tester.enterText(field, '草稿');
    live();
    s.receive({
      'event': 'turn',
      'turn': {'id': 1, 'speaker': 'other', 'text': '谁做的？'},
      'channel': 'system'
    });
    s.receive({'event': 'hotkey', 'sid': 2, 'pressedAt': 34.122537});
    expect(sent.last,
        {'cmd': 'ask', 'sid': 2, 'action': 'latest', 'pressedAt': 34.122537});
    s.receive({'event': 'pending', 'serial': 2, 'action': 'cue', 'focus': 1});
    s.receive({
      'event': 'preview',
      'serial': 2,
      'focus': 1,
      'result': {'headline': '我负责'}
    });
    s.receive({'event': 'chatPreview', 'serial': 1, 'delta': '继续'});
    s.receive({
      'event': 'result',
      'serial': 2,
      'focus': 1,
      'result': {'headline': '我负责验证。'}
    });
    s.receive({
      'event': 'chatResult',
      'serial': 1,
      'text': '[文档](https://example.com) · **已找到**'
    });
    await tester.pumpAndSettle();
    expect(find.text('草稿'), findsOneWidget);
    expect(find.textContaining('我负责验证', findRichText: true), findsWidgets);
    expect(find.text('公开文档'), findsNothing);
    await tester.tap(find.text('已搜索 1 次'));
    await tester.pumpAndSettle();
    expect(find.text('公开文档'), findsOneWidget);
    await tester.tap(find.text('说短点'));
    expect(sent.last, {
      'cmd': 'ask',
      'action': 'shorten',
      'id': 1,
      'sourceSerial': 2,
      'sid': 2
    });
    await click(tester, 'stop');
    expect(sent.last['cmd'], 'stop');
    s.receive({'event': 'draining'});
    s.receive({'event': 'stopped', 'count': 1});
    await tester.pumpAndSettle();
    expect(find.textContaining('已停听'), findsOneWidget);
    expect(find.text('草稿'), findsOneWidget);
    expect(find.textContaining('我负责验证', findRichText: true), findsWidgets);
    expect(tester.takeException(), isNull);
  });

  for (final size in [
    const Size(360, 316),
    const Size(418, 355),
    const Size(495, 510),
    const Size(788, 850)
  ]) {
    testWidgets('窄窗、现场、设置和撤回 · $size', (tester) async {
      await load(tester, size);
      await click(tester, 'listen');
      await click(tester, 'confirmListen');
      expect(sent.last['cmd'], 'start');
      live();
      await tester.pumpAndSettle();
      await click(tester, 'ask');
      expect(sent.last['cmd'], 'ask');
      s.receive({
        'event': 'turn',
        'turn': {'id': 1, 'speaker': 'other', 'text': '问题'},
        'channel': 'system'
      });
      s.receive({'event': 'pending', 'serial': 12, 'focus': 1});
      s.receive({
        'event': 'result',
        'serial': 12,
        'focus': 1,
        'result': {'headline': '建议内容。' * 15}
      });
      for (var i = 2; i < 9; i++) {
        s.receive({
          'event': 'turn',
          'turn': {
            'id': i,
            'speaker': i.isEven ? 'me' : 'other',
            'text': '第 $i 句'
          },
          'channel': i.isEven ? 'mic' : 'system'
        });
      }
      await tester.pumpAndSettle();
      if (size.width < 500) {
        expect(find.text('上一条建议'), findsOneWidget);
        await tester.tap(find.text('上一条建议'));
        await tester.pumpAndSettle();
        await tester.tap(find.byTooltip('回到最新'));
        await tester.pumpAndSettle();
      }
      s.receive({'event': 'shortcut', 'action': 'settings'});
      await tester.pumpAndSettle();
      expect(find.text('本场对话'), findsOneWidget);
      await click(tester, 'applyOptions');
      expect(sent.last['cmd'], 'options');
      s.receive({
        'event': 'invalidated',
        'chatSerials': [],
        'cueSerials': [12]
      });
      await tester.pumpAndSettle();
      expect(find.text('上一条建议'), findsNothing);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('真实 itemId 下只显示一次搜索，摘要以最新快照为准，撤回后清除', (tester) async {
    await load(tester);
    s.receive({'event': 'chatPending', 'serial': 7, 'text': '查证'});
    for (final status in ['started', 'completed']) {
      s.receive({
        'event': 'chatActivity',
        'serial': 7,
        'itemId': 'public:0:webSearch:w',
        'kind': 'search',
        'text': '关键词',
        'status': status
      });
      s.receive({
        'event': 'chatActivity',
        'serial': 7,
        'itemId': 'public:0:summary:s:0',
        'kind': 'summary',
        'text': status == 'started' ? '核对' : '核对完毕'
      });
    }
    s.receive({'event': 'chatResult', 'serial': 7, 'text': '结果'});
    await tester.pumpAndSettle();
    await tester.tap(find.text('已搜索 1 次'));
    await tester.pumpAndSettle();
    expect(find.text('关键词'), findsOneWidget);
    expect(find.text('核对完毕'), findsOneWidget);
    expect(find.text('核对'), findsNothing);
    s.receive({
      'event': 'invalidated',
      'chatSerials': [7],
      'cueSerials': []
    });
    await tester.pumpAndSettle();
    expect(find.text('核对完毕'), findsNothing);
    expect(find.text('关键词'), findsNothing);
  });

  testWidgets('输入法组词不提交，回车发送，补充确认前保留草稿', (tester) async {
    await load(tester);
    final field = find.byKey(const Key('composer'));
    await tester.tap(field);
    await tester.showKeyboard(field);
    tester.testTextInput.updateEditingValue(const TextEditingValue(
        text: '输入', composing: TextRange(start: 0, end: 2)));
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent, isEmpty);
    await tester.enterText(field, '提问');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent.single['cmd'], 'chat');
    s.receive({
      'event': 'chatPending',
      'requestId': sent.single['requestId'],
      'serial': 9,
      'text': '提问'
    });
    await tester.pumpAndSettle();
    await tester.enterText(field, '补充文字');
    await tester.sendKeyDownEvent(LogicalKeyboardKey.metaLeft);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.metaLeft);
    await tester.pumpAndSettle();
    expect(sent.last['cmd'], 'steer');
    expect(find.text('补充文字'), findsOneWidget);
    s.receive({
      'event': 'steered',
      'requestId': sent.last['requestId'],
      'text': '补充文字',
      'serial': 9
    });
    await tester.pumpAndSettle();
    expect(find.text('补充文字'), findsNothing);
    expect(find.textContaining('你补充了'), findsOneWidget);
  });

  testWidgets('按宿主快捷键暂停、恢复、切小窗和取消，保留私聊输入', (tester) async {
    await load(tester);
    await tester.enterText(find.byKey(const Key('composer')), '没有发送的草稿');
    live();
    void command(String action) =>
        s.receive({'event': 'shortcut', 'action': action});
    command('compact');
    expect(sent.last['enabled'], false);
    command('listen');
    expect(sent.last['cmd'], 'pause');
    s.receive({'event': 'stopped', 'paused': true});
    command('listen');
    expect(sent.last['cmd'], 'resume');
    s.receive(
        {'event': 'started', 'resumed': true, 'sid': 3, 'source': 'text'});
    s.receive({'event': 'pending', 'serial': 20, 'focus': 1});
    s.receive({'event': 'chatPending', 'serial': 20, 'text': '原有请求'});
    command('cancel');
    expect(sent.last['lane'], 'cue');
    s.receive({'event': 'cancelled', 'serial': 20});
    command('cancel');
    expect(sent.last['lane'], 'chat');
    await tester.pumpAndSettle();
    expect(find.text('没有发送的草稿'), findsOneWidget);
    expect(sent.any((row) => row['cmd'] == 'stop'), false);
  });

  testWidgets('更正来源和文字，等待 corrected 后刷新原话', (tester) async {
    await load(tester);
    live();
    s.receive({
      'event': 'turn',
      'channel': 'system',
      'turn': {'id': 4, 'speaker': 'other', 'text': '原文'}
    });
    await tester.pumpAndSettle();
    await tester.tap(find.byTooltip('更正文字和来源'));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('混合声').last);
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextFormField), '修订后');
    await tester.tap(find.text('保存更正'));
    await tester.pumpAndSettle();
    expect(sent.last, {
      'cmd': 'correct',
      'sid': 2,
      'id': 4,
      'speaker': 'room',
      'text': '修订后'
    });
    expect(s.turn(1, 4)!.text, '原文');
    s.receive({
      'event': 'corrected',
      'turn': {'id': 4, 'speaker': 'room', 'text': '修订后'}
    });
    await tester.pumpAndSettle();
    expect(find.text('混合声'), findsOneWidget);
    expect(find.text('修订后'), findsOneWidget);
  });

  testWidgets('历史按真实 id 只读回看，二次确认前不删除', (tester) async {
    await load(tester);
    s.receive({'event': 'shortcut', 'action': 'history'});
    expect(sent.single['cmd'], 'history');
    s.receive({
      'event': 'history',
      'items': [
        {'created': '12月16日', 'id': 'record', 'count': 1}
      ]
    });
    await tester.pumpAndSettle();
    await tester.tap(find.text('12月16日 · 1 条原话'));
    expect(sent.last, {'cmd': 'read', 'id': 'record', 'sid': 1});
    s.receive({
      'event': 'record',
      'record': {
        'created': '12月16日',
        'turns': [
          {'id': 1, 'text': '历史原话', 'speaker': 'other'}
        ]
      }
    });
    await tester.pumpAndSettle();
    expect(find.text('历史原话'), findsOneWidget);
    expect(s.entries, isEmpty);
    await tester.tap(find.text('返回记录'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('删除'));
    await tester.pumpAndSettle();
    expect(find.text('确认删除'), findsOneWidget);
    expect(sent.last['cmd'], 'read');
  });

  testWidgets('模型目录限定推理选项，应用下一轮偏好', (tester) async {
    s.receive({
      'event': 'models',
      'items': [
        {
          'name': '目录模型',
          'id': 'model-1',
          'efforts': ['low', 'high']
        }
      ]
    });
    await load(tester);
    await click(tester, 'options');
    await tester.tap(find.byType(DropdownButton<String>).first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('目录模型').last);
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>).at(1));
    await tester.pumpAndSettle();
    expect(find.text('中 · medium'), findsNothing);
    await tester.tap(find.text('高 · high').last);
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextFormField), '先给结论');
    await click(tester, 'applyOptions');
    expect(sent.last, {
      'cmd': 'options',
      'model': 'model-1',
      'effort': 'high',
      'preference': '先给结论',
      'keep': false,
      'sid': 1
    });
  });

  testWidgets('桌面滚轮回看时不追随新原话或回答增量，点击回到最新后恢复跟随', (tester) async {
    await load(tester, const Size(418, 355));
    live();
    void turn(int id) => s.receive({
          'event': 'turn',
          'channel': 'system',
          'turn': {'id': id, 'speaker': 'other', 'text': '现场原话 $id'}
        });
    for (var i = 1; i <= 35; i++) {
      turn(i);
    }
    s.receive({'event': 'pending', 'focus': 35, 'serial': 12});
    await tester.pumpAndSettle();
    final list = find.byType(ListView).first;
    final controller = tester.widget<ListView>(list).controller!;
    expect(controller.position.extentAfter, lessThan(2));
    await tester.sendEventToBinding(PointerScrollEvent(
        position: tester.getCenter(list), scrollDelta: const Offset(0, -330)));
    await tester.pumpAndSettle();
    expect(find.byTooltip('回到最新'), findsOneWidget);
    final old = controller.offset;
    turn(36);
    s.receive({
      'event': 'preview',
      'serial': 12,
      'focus': 35,
      'result': {'headline': '还在生成的长回答。' * 40}
    });
    await tester.pumpAndSettle();
    expect(controller.offset, closeTo(old, 1));
    await tester.tap(find.byTooltip('回到最新'));
    await tester.pumpAndSettle();
    expect(controller.position.extentAfter, lessThan(2));
    turn(37);
    await tester.pumpAndSettle();
    expect(controller.position.extentAfter, lessThan(2));
  });

  testWidgets('导入、草稿用途、确认后发问和撤回，均通过宿主命令', (tester) async {
    await load(tester);
    s.receive({'event': 'shortcut', 'action': 'import'});
    expect(sent.last['cmd'], 'import');
    s.receive({'event': 'import', 'name': '说明.txt', 'text': '附件正文'});
    await tester.pumpAndSettle();
    await tester.tap(find.text('说明.txt'));
    await tester.pumpAndSettle();
    await tester.tap(find.byType(DropdownButton<String>));
    await tester.pumpAndSettle();
    await tester.tap(find.text('仅用于准备').last);
    await tester.pumpAndSettle();
    await tester.tap(find.text('关闭'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('composer')), '阅读');
    await tester.pump();
    await click(tester, 'send');
    final snapshot = sent.last;
    expect(snapshot['cmd'], 'context');
    expect(snapshot.rows('documents').single['kind'], 'prep');
    expect(find.text('阅读'), findsOneWidget);
    s.receive({
      'event': 'context',
      'requestId': snapshot['requestId'],
      'documents': snapshot['documents'],
      'rev': 1
    });
    expect(sent.last['cmd'], 'chat');
    s.receive({
      'event': 'chatPending',
      'serial': 1,
      'requestId': sent.last['requestId'],
      'text': '阅读'
    });
    s.receive({'event': 'chatResult', 'serial': 1, 'text': '阅读结果'});
    await tester.pumpAndSettle();
    await tester.tap(find.text('说明.txt'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('移除'));
    await tester.pumpAndSettle();
    expect(sent.last['cmd'], 'context');
    expect(sent.last['documents'], isEmpty);
    s.receive({
      'event': 'invalidated',
      'chatSerials': [1]
    });
    s.receive({
      'event': 'context',
      'requestId': sent.last['requestId'],
      'documents': [],
      'rev': 2
    });
    await tester.pumpAndSettle();
    await tester.tap(find.text('关闭'));
    await tester.pumpAndSettle();
    expect(find.textContaining('阅读结果', findRichText: true), findsNothing);
    expect(find.textContaining('说明.txt'), findsNothing);
    expect(find.text('资料已移除'), findsOneWidget);
  });

  testWidgets('Esc 先关闭对话框，再中断私聊，保留草稿且长按不重复取消', (tester) async {
    await load(tester);
    s.receive({'event': 'chatPending', 'serial': 4, 'text': '正在回答的问题'});
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('composer')), '未发送的草稿');
    await click(tester, 'options');
    expect(find.text('本场对话'), findsOneWidget);
    await tester.sendKeyDownEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    expect(find.text('本场对话'), findsNothing);
    await tester.sendKeyRepeatEvent(LogicalKeyboardKey.escape);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.escape);
    expect(sent, isEmpty);
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    expect(
        sent.single, {'cmd': 'cancel', 'lane': 'chat', 'sid': 1, 'serial': 4});
    expect(find.text('未发送的草稿'), findsOneWidget);
    s.receive({'event': 'chatCancelled', 'serial': 4});
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    expect(sent.length, 1);
  });

  testWidgets('Esc 组字时交给输入法，编辑偏好时同样不关闭弹窗或中断生成', (tester) async {
    await load(tester);
    s.receive({'event': 'chatPending', 'serial': 4, 'text': '私聊'});
    await tester.pumpAndSettle();
    Future<void> compose(Finder field) async {
      await tester.showKeyboard(field);
      tester.testTextInput.updateEditingValue(const TextEditingValue(
          text: 'pin',
          selection: TextSelection.collapsed(offset: 3),
          composing: TextRange(start: 0, end: 3)));
      await tester.pump();
      final editing = tester
          .widgetList<EditableText>(find.byType(EditableText))
          .singleWhere((e) => e.focusNode.hasPrimaryFocus);
      expect(editing.controller.value.composing,
          const TextRange(start: 0, end: 3));
      await tester.sendKeyEvent(LogicalKeyboardKey.escape);
      await tester.pumpAndSettle();
      expect(sent, isEmpty);
    }

    await compose(find.byKey(const Key('composer')));
    await tester.enterText(find.byKey(const Key('composer')), '拼');
    await click(tester, 'options');
    await compose(find.descendant(
        of: find.byType(TextFormField), matching: find.byType(EditableText)));
    expect(find.text('本场对话'), findsOneWidget);
    await tester.enterText(find.byType(TextFormField), '拼');
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    expect(find.text('本场对话'), findsNothing);
    expect(sent, isEmpty);
  });

  testWidgets('Esc 同时生成时优先停止代答，下一次才停止私聊，全程不停止采集', (tester) async {
    await load(tester);
    live();
    s.receive({'event': 'chatPending', 'serial': 2, 'text': '私聊'});
    s.receive({'event': 'pending', 'serial': 2, 'focus': 1});
    await tester.pumpAndSettle();
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    expect(sent.last, {'cmd': 'cancel', 'sid': 2, 'lane': 'cue', 'serial': 2});
    s.receive({'event': 'cancelled', 'serial': 2});
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    expect(sent.last, {'cmd': 'cancel', 'sid': 2, 'lane': 'chat', 'serial': 2});
    expect(sent.where((m) => m['cmd'] == 'stop'), isEmpty);
    expect(s.live, isTrue);
  });

  testWidgets('展开有网页的过程隐藏通用进度，保留异常、摘要与首项阅读位置', (tester) async {
    await load(tester, const Size(418, 355));
    s.receive({'event': 'chatPending', 'serial': 8, 'text': '核实'});
    void step(String kind, String id, String text, {String? status}) =>
        s.receive({
          'event': 'chatActivity',
          'serial': 8,
          'kind': kind,
          'itemId': id,
          'text': text,
          if (status != null) 'status': status,
        });
    step('search', '1', '首条公开查询', status: 'completed');
    for (var i = 0; i < 12; i++) {
      s.receive({'event': 'chatProgress', 'serial': 8, 'message': '普通进度 $i'});
      step('summary', 's$i', '摘要 $i');
    }
    step('openPage', '2', '原文链接', status: 'failed');
    s.receive({'event': 'chatProgress', 'serial': 8, 'message': '网页访问失败，正在重试'});
    await tester.pumpAndSettle();
    await tester.tap(find.textContaining('已搜索 1 次'));
    await tester.pumpAndSettle();
    expect(find.text('进度'), findsNothing);
    expect(find.textContaining('普通进度'), findsNothing);
    expect(find.text('摘要 0'), findsOneWidget);
    expect(find.text('尝试打开页面 · 失败'), findsOneWidget);
    expect(find.textContaining('网页访问失败'), findsWidgets);
    final first = find.text('首条公开查询');
    final y = tester.getTopLeft(first).dy;
    final viewport = tester.getRect(find.byType(ListView).first);
    expect(y, inInclusiveRange(viewport.top, viewport.bottom - 20));
    s.receive({'event': 'chatResult', 'serial': 8, 'text': '长回复' * 100});
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(first).dy, closeTo(y, 1));
    expect(find.text('网页访问失败，正在重试'), findsOneWidget);
    expect(find.byTooltip('回到最新'), findsOneWidget);
  });
}
