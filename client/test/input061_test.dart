import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart' as app;
import 'package:cue_client/session.dart';
import 'package:flutter/gestures.dart' show PointerDeviceKind;
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final mac = TargetPlatformVariant.only(TargetPlatform.macOS);
  late CueSession session;
  late List<Packet> sent;
  final composer = find.byKey(const Key('composer'));
  final editable =
      find.descendant(of: composer, matching: find.byType(EditableText));

  void event(String name, [Packet data = const {}]) =>
      session.receive({'event': name, ...data});
  void pdf() => event('import', {'name': '履历.pdf', 'text': '合成材料'});
  setUp(() {
    sent = [];
    session = CueSession((command) async => sent.add(command));
    event('hello', {'sid': 1, 'conversation_id': 'input-test'});
  });
  tearDown(() => session.dispose());

  Future<void> load(WidgetTester tester,
      [Size size = const Size(788, 850)]) async {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(app.CueApp(session: session));
    await tester.pumpAndSettle();
  }

  Future<void> click(WidgetTester tester, Finder target) async {
    await tester.tap(target, kind: PointerDeviceKind.mouse);
    await tester.pumpAndSettle();
  }

  EditableText editor(WidgetTester tester) =>
      tester.widget<EditableText>(editable);
  TextEditingValue draft(WidgetTester tester) =>
      editor(tester).controller.value;
  void connected(WidgetTester tester) {
    expect(editor(tester).focusNode.hasPrimaryFocus, isTrue,
        reason: '输入框应持有主焦点');
    expect(tester.testTextInput.hasAnyClients, isTrue,
        reason: '不能只保留 FocusNode 而断开输入法');
  }

  // 不用 enterText / showKeyboard 重新抢焦点。通过现有平台连接交付完整编辑帧。
  Future<void> ime(WidgetTester tester, String text,
      {TextSelection? selection, TextRange composing = TextRange.empty}) async {
    connected(tester);
    final value = TextEditingValue(
        text: text,
        selection: selection ?? TextSelection.collapsed(offset: text.length),
        composing: composing);
    tester.testTextInput.updateEditingValue(value);
    await tester.pump();
    expect(draft(tester), value);
  }

  for (final size in [const Size(360, 316), const Size(788, 850)]) {
    testWidgets('加号选择 PDF 后直接听写、预览后接着输入、确认附件后保留新草稿 $size', (tester) async {
      await load(tester, size);
      final state = tester.state<EditableTextState>(editable);
      await click(tester, find.byTooltip('添加'));
      await click(tester, find.text('添加附件'));
      expect(sent.single['cmd'], 'import');
      pdf();
      await tester.pumpAndSettle();
      connected(tester);
      expect(tester.state<EditableTextState>(editable), same(state));
      await ime(tester, '请核对履历',
          selection: const TextSelection.collapsed(offset: 3));
      await click(tester, find.text('履历.pdf'));
      await click(tester, find.text('关闭'));
      connected(tester);
      expect(draft(tester).selection.extentOffset, 3);
      await ime(tester, '请核对这份履历');
      await click(tester, find.byKey(const Key('send')));
      expect(sent.last['cmd'], 'context');
      await ime(tester, '第二条要问的内容',
          selection: const TextSelection.collapsed(offset: 3));
      final next = draft(tester);
      event('context', {
        'requestId': sent.last['requestId'],
        'documents': sent.last['documents'],
        'rev': 1
      });
      await tester.pumpAndSettle();
      expect(sent.last['cmd'], 'chat');
      expect(sent.last['text'], '请核对这份履历');
      event('chatPending', {'serial': 1, 'requestId': sent.last['requestId']});
      await tester.pumpAndSettle();
      connected(tester);
      expect(tester.state<EditableTextState>(editable), same(state));
      expect(draft(tester), next);
      expect(tester.takeException(), isNull);
    }, variant: mac);
  }

  testWidgets('导入到达时保留正在组词的编辑器与选区，不重连输入法', (tester) async {
    await load(tester);
    await ime(tester, '请核dui时间',
        selection: const TextSelection.collapsed(offset: 5),
        composing: const TextRange(start: 2, end: 5));
    final value = draft(tester);
    tester.testTextInput.log.clear();
    pdf();
    await tester.pumpAndSettle();
    connected(tester);
    expect(draft(tester), value);
    expect(tester.testTextInput.log.map((e) => e.method),
        isNot(contains('TextInput.clearClient')));
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent, isEmpty);
    await ime(tester, '请核对时间');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent.single['cmd'], 'context');
  }, variant: mac);

  testWidgets('语音替换所选文字、确认后继续插入和追加，流式帧不抢选区', (tester) async {
    await load(tester, const Size(418, 355));
    event('chatPending', {'serial': 4, 'text': '帮我查'});
    await tester.pumpAndSettle();
    await ime(tester, '请查甲公司营收',
        selection: const TextSelection(baseOffset: 2, extentOffset: 5));
    await ime(tester, '请查联发科营收',
        selection: const TextSelection.collapsed(offset: 5),
        composing: const TextRange(start: 2, end: 5));
    final interim = draft(tester);
    for (var i = 0; i < 6; ++i) {
      event('chatPreview', {'serial': 4, 'delta': '回复$i'});
      event('chatActivity',
          {'serial': 4, 'kind': 'search', 'itemId': 'q$i', 'text': '检索$i'});
      await tester.pump();
      expect(draft(tester), interim);
    }
    await tester.testTextInput.receiveAction(TextInputAction.done);
    await tester.pumpAndSettle();
    connected(tester);
    expect(draft(tester).selection, interim.selection);
    expect(draft(tester).composing, TextRange.empty);
    await ime(tester, '请查联发科去年营收');
    await ime(tester, '请查联发科去年营收和利润。');
    expect(sent, isEmpty);
  }, variant: mac);

  testWidgets('粘贴式听写只替换对应选区，定稿后在光标处继续插入并可追加', (tester) async {
    var fragment = '';
    final messenger = tester.binding.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.getData') return {'text': fragment};
      if (call.method == 'Clipboard.hasStrings') return {'value': true};
      return null;
    });
    addTearDown(() =>
        messenger.setMockMethodCallHandler(SystemChannels.platform, null));
    await load(tester);
    await ime(tester, '请查甲公司营收',
        selection: const TextSelection(baseOffset: 5, extentOffset: 2));
    event('importPending', {'count': 1});
    await tester.pump();
    pdf();
    await tester.pumpAndSettle();
    Future<void> paste(String text) async {
      connected(tester);
      fragment = text;
      await tester
          .state<EditableTextState>(editable)
          .pasteText(SelectionChangedCause.keyboard);
      await tester.pump();
    }

    await paste('联发科');
    expect(draft(tester).text, '请查联发科营收');
    expect(draft(tester).selection.extentOffset, 5);
    await tester.testTextInput.receiveAction(TextInputAction.done);
    await tester.pump();
    await paste('去年');
    expect(draft(tester).text, '请查联发科去年营收');
    editor(tester).controller.selection =
        TextSelection.collapsed(offset: draft(tester).text.length);
    await paste('和利润。');
    expect(draft(tester).text, '请查联发科去年营收和利润。');
    expect(sent, isEmpty);
  }, variant: mac);

  testWidgets('仅附 PDF 不发送，先读示例只填入可修改的草稿', (tester) async {
    await load(tester, const Size(360, 316));
    pdf();
    await tester.pumpAndSettle();
    await click(tester, find.byKey(const Key('send')));
    expect(sent, isEmpty);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent, isEmpty);
    await click(tester, find.text('先读材料'));
    expect(sent, isEmpty);
    expect(draft(tester).text, contains('先阅读'));
    connected(tester);
    expect(draft(tester).selection.extentOffset, draft(tester).text.length);
    await ime(tester, '只列出第二页中的数据。');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent.single['cmd'], 'context');
    event('context', {
      'requestId': sent.single['requestId'],
      'documents': sent.single['documents']
    });
    expect(sent.last['text'], '只列出第二页中的数据。');
  }, variant: mac);

  test('只有空白和附件时会话层不得隐式发送指令', () {
    pdf();
    session.submit(' \n ');
    expect(sent, isEmpty);
    expect(session.publication, isNull);
    expect(session.files.staged, hasLength(1));
  });

  testWidgets('回执到达时即使删掉又重输同一句也属于新草稿', (tester) async {
    await load(tester);
    await ime(tester, '核实');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    final request = sent.single['requestId'];
    await ime(tester, '');
    await ime(tester, '核实');
    event('chatPending', {'serial': 3, 'requestId': request});
    await tester.pump();
    expect(draft(tester).text, '核实');
  }, variant: mac);

  testWidgets('组词时鼠标点击发送不能提交未定稿文字', (tester) async {
    await load(tester);
    await ime(tester, 'pin', composing: const TextRange(start: 0, end: 3));
    await click(tester, find.byKey(const Key('send')));
    expect(sent, isEmpty);
    connected(tester);
    expect(draft(tester).composing, const TextRange(start: 0, end: 3));
    await ime(tester, '拼');
    await click(tester, find.byKey(const Key('send')));
    expect(sent.single['text'], '拼');
  }, variant: mac);

  testWidgets('音源弹窗转补录，关闭后从资料预览返回，焦点不滞留也不穿透', (tester) async {
    await load(tester);
    await ime(tester, '原有草稿',
        selection: const TextSelection.collapsed(offset: 2));
    event('started', {'sid': 2, 'segment': 1, 'source': 'text'});
    await tester.pumpAndSettle();
    await click(tester, find.text('仅文字'));
    await click(tester, find.text('补录原话'));
    final manual = find.descendant(
        of: find.byType(Dialog), matching: find.byType(EditableText));
    final active = tester.widget<EditableText>(manual);
    expect(active.focusNode.hasPrimaryFocus, isTrue);
    pdf();
    await tester.pumpAndSettle();
    expect(active.focusNode.hasPrimaryFocus, isTrue);
    tester.testTextInput.enterText('弹窗里的话');
    await tester.pump();
    expect(active.controller.text, '弹窗里的话');
    expect(draft(tester).text, '原有草稿');
    await click(tester, find.text('关闭'));
    connected(tester);
    await click(tester, find.text('履历.pdf'));
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    connected(tester);
    expect(draft(tester).selection.extentOffset, 2);
    await ime(tester, '原有新草稿');
    expect(tester.takeException(), isNull);
  }, variant: mac);

  testWidgets('检索中补充只提交一次，匹配回执才重做，保留等待期间的下一段听写', (tester) async {
    await load(tester, const Size(360, 316));
    await ime(tester, '查甲公司的招聘岗位');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    event('chatPending', {'serial': 7, 'requestId': sent.single['requestId']});
    const old = {'serial': 7, 'itemId': 'q', 'kind': 'search', 'text': '甲公司岗位'};
    event('chatActivity', old);
    event('chatPreview', {'serial': 7, 'text': '旧预览', 'warning': '旧警告'});
    await tester.pumpAndSettle();
    final row = session.chat!;
    await ime(tester, '  我指的是联发科  ');
    await click(tester, find.text('补充'));
    final request = sent.last['requestId'];
    expect(sent.last, {
      'cmd': 'steer',
      'sid': 1,
      'serial': 7,
      'requestId': request,
      'text': '我指的是联发科'
    });
    expect(find.text('确认补充中'), findsOneWidget);
    await click(tester, find.byKey(const Key('send')));
    await tester.sendKeyDownEvent(LogicalKeyboardKey.metaLeft);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.metaLeft);
    expect(sent, hasLength(2));
    expect(draft(tester).text, '  我指的是联发科  ');
    final ack = <String, Object?>{
      'serial': 7,
      'requestId': request,
      'text': '我指的是联发科',
      'resetActivity': true
    };
    for (final mismatch in <Packet>[
      {'serial': 8},
      {'sid': 0},
      {'requestId': null},
      {'requestId': '过期'},
      {'text': '别的补充'}
    ]) {
      event('steered', {...ack, ...mismatch});
    }
    expect(session.steering, isTrue);
    expect(row.text, '旧预览');
    expect(row.steps.single['text'], '甲公司岗位');
    expect(row.additions, isEmpty);
    await ime(tester, '还有xing资',
        selection: const TextSelection.collapsed(offset: 6),
        composing: const TextRange(start: 2, end: 6));
    final next = draft(tester);
    event('steered', ack);
    expect(session.chat, same(row));
    expect(session.steering, isFalse);
    expect(row.text, isEmpty);
    expect(row.warning, isEmpty);
    expect(row.steps, isEmpty);
    event('chatPreview', {'serial': 7, 'text': ''});
    event('chatActivity', {...old, 'text': '联发科岗位'});
    event('chatPreview', {'serial': 7, 'delta': '新回答'});
    event('steered', ack);
    await tester.pumpAndSettle();
    expect(row.additions, ['我指的是联发科']);
    expect(row.steps.single['text'], '联发科岗位');
    expect(row.text, '新回答');
    expect(draft(tester), next);
    connected(tester);
    await ime(tester, '还有薪资');
    await click(tester, find.text('补充'));
    final again = sent.last['requestId'];
    expect(again, isNot(request));
    event('steered', {'serial': 7, 'requestId': again, 'text': '还有薪资'});
    await tester.pumpAndSettle();
    expect(row.text, '新回答');
    expect(find.text('正在按补充调整…'), findsOneWidget);
    event('chatPreview', {'serial': 7, 'text': '改'});
    await tester.pumpAndSettle();
    expect(find.text('正在按补充调整…'), findsNothing);
    expect(row.text, '改');
    expect(row.steps.single['text'], '联发科岗位');
    expect(row.additions, ['我指的是联发科', '还有薪资']);
    expect(draft(tester).text, isEmpty);
  }, variant: mac);

  testWidgets('拒绝、重发后取消、迟到的补充回执都保留草稿', (tester) async {
    await load(tester);
    event('chatPending', {'serial': 5, 'text': '搜索'});
    await ime(tester, '换一个关键词');
    await click(tester, find.text('补充'));
    final first = sent.single['requestId'];
    event('notice', {'serial': 4, 'requestId': first, 'message': '错轮次'});
    expect(session.steering, isTrue);
    event('notice', {'serial': 5, 'requestId': first, 'message': '未送达'});
    await tester.pumpAndSettle();
    expect(session.steering, isFalse);
    expect(session.notice, '未送达');
    expect(draft(tester).text, '换一个关键词');
    await click(tester, find.text('补充'));
    final second = sent.last['requestId'];
    expect(second, isNot(first));
    await click(tester, find.byTooltip('停止私聊'));
    expect(sent.last, {'cmd': 'cancel', 'serial': 5, 'lane': 'chat', 'sid': 1});
    event('chatCancelled', {'serial': 5});
    event('chatPending', {'serial': 6, 'text': '下一轮'});
    event('steered', {
      'serial': 5,
      'requestId': second,
      'text': '换一个关键词',
      'resetActivity': true
    });
    await tester.pumpAndSettle();
    expect(session.chat!.additions, isEmpty);
    expect(session.steering, isFalse);
    expect(draft(tester).text, '换一个关键词');
    expect(sent, hasLength(3));
  }, variant: mac);

  for (final end in ['chatCancelled', 'chatFailed']) {
    test('同一轮重做后 $end 不复活上次的正文和引用，不影响同时代答', () {
      event('started', {'sid': 2, 'segment': 1, 'source': 'text'});
      event('pending', {'serial': 9, 'focus': 3});
      event('preview', {'serial': 9, 'focus': 3, 'text': '现场代答'});
      event('chatPending', {'serial': 9, 'text': '查证', 'model': '示例配置'});
      final row = session.chat!;
      event('chatPreview', {'serial': 9, 'text': '旧证据'});
      event('chatPreview', {'serial': 9, 'text': ''});
      session.submit('请修订');
      final req = sent.last['requestId'];
      if (end == 'chatCancelled') session.cancel('chat');
      event('steered', {
        'serial': 9,
        'requestId': req,
        'text': '请修订',
        'resetActivity': true
      });
      expect(row.stopping, end == 'chatCancelled');
      event('chatPreview', {'serial': 9, 'text': ''});
      event(end, {'serial': 9});
      expect(session.chat, isNull);
      expect(session.cue!.text, '现场代答');
      expect(row.config, '示例配置');
      expect(row.additions, ['请修订']);
      expect(row.text, isEmpty);
    });
  }

  test('资料、首条消息和提前停止须等对应请求确认后才继续', () {
    pdf();
    session.submit('核对');
    final context = sent.single;
    event('context', {'documents': context['documents']});
    expect(sent, hasLength(1));
    event('context',
        {'requestId': context['requestId'], 'documents': context['documents']});
    final chat = sent.last;
    expect(chat['cmd'], 'chat');
    session.cancel('chat');
    event('chatPending', {'serial': 1});
    event('chatPending', {'serial': 1, 'requestId': '其他请求'});
    expect(session.waiting, isTrue);
    expect(sent, hasLength(2));
    event('chatPending', {'serial': 2, 'requestId': chat['requestId']});
    expect(sent.last, {'cmd': 'cancel', 'sid': 1, 'lane': 'chat', 'serial': 2});
    expect(session.chat!.stopping, isTrue);
    event('chatCancelled', {'serial': 2});
    expect(session.stoppingChat, isFalse);
  });

  testWidgets('首问按已确认的修订改标题，其他补充不改题，撤回修订恢复原题', (tester) async {
    await load(tester);
    const original = '请查库迪咖啡的招聘官网，说明入口。';
    event('chatPending', {'serial': 1, 'text': original});
    await tester.pumpAndSettle();
    expect(find.text('请查库迪咖啡的招聘官网'), findsOneWidget);
    expect(tester.widget<TextField>(composer).decoration!.hintText,
        '补充当前轮，⌘ 回车发送…');
    void confirm(String text, {bool restart = true}) {
      session.submit(text);
      event('steered', {
        'serial': sent.last['serial'],
        'requestId': sent.last['requestId'],
        'text': text,
        'resetActivity': restart
      });
    }

    confirm('只写一句话', restart: false);
    expect(session.conversationTitle, '请查库迪咖啡的招聘官网');
    confirm('我指的是联发科。请重查。');
    await tester.pumpAndSettle();
    expect(find.text('我指的是联发科'), findsOneWidget);
    expect(session.entries.first.text, original);
    confirm('换个说法', restart: false);
    expect(session.conversationTitle, '我指的是联发科');
    confirm('改查乙公司，仍然只看官网');
    expect(session.conversationTitle, '改查乙公司');
    event('chatResult', {'serial': 1, 'text': '首轮完成'});
    event('chatPending', {'serial': 2, 'text': '新问题'});
    confirm('换成丙公司');
    expect(session.conversationTitle, '改查乙公司');
    event('invalidated', {
      'chatSerials': [1]
    });
    expect(session.conversationTitle, '请查库迪咖啡的招聘官网');
    event('reset', {'sid': 2});
    await tester.pumpAndSettle();
    expect(session.conversationTitle, isEmpty);
  }, variant: mac);

  testWidgets('首页添加资料保留选区，移除后不必再点输入框就能接着写', (tester) async {
    await load(tester, const Size(495, 510));
    await ime(tester, '核对这一页',
        selection: const TextSelection(baseOffset: 2, extentOffset: 4));
    final before = draft(tester);
    await click(tester, find.text('添加资料'));
    expect(sent.single['cmd'], 'import');
    pdf();
    await tester.pumpAndSettle();
    connected(tester);
    expect(draft(tester), before);
    await click(tester, find.byTooltip('移除 履历.pdf'));
    connected(tester);
    expect(session.files.staged, isEmpty);
    expect(draft(tester), before);
    await ime(tester, '核对第三页');
    expect(sent, hasLength(1));
  }, variant: mac);

  testWidgets('macOS 组字时 Esc 留给输入法，弹窗和私聊都不受影响', (tester) async {
    await load(tester);
    event('chatPending', {'serial': 7, 'text': '私聊'});
    await ime(tester, 'pin', composing: const TextRange(start: 0, end: 3));
    expect(await tester.sendKeyDownEvent(LogicalKeyboardKey.escape), isFalse);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.escape);
    await ime(tester, '拼');
    await click(tester, find.byKey(const Key('options')));
    final preference = find.byType(TextFormField);
    await click(tester, preference);
    tester.testTextInput.updateEditingValue(const TextEditingValue(
        text: 'pin',
        selection: TextSelection.collapsed(offset: 3),
        composing: TextRange(start: 0, end: 3)));
    await tester.pump();
    expect(await tester.sendKeyDownEvent(LogicalKeyboardKey.escape), isFalse);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    expect(preference, findsOneWidget);
    expect(sent, isEmpty);
    await tester.testTextInput.receiveAction(TextInputAction.done);
    await tester.pump();
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    await tester.pumpAndSettle();
    expect(preference, findsNothing);
    connected(tester);
    expect(draft(tester).text, '拼');
    expect(sent, isEmpty);
  }, variant: mac);

  testWidgets('多份文件读取中允许接着打字，按钮和回车都不能发送空材料或半批材料', (tester) async {
    await load(tester, const Size(360, 316));
    await click(tester, find.byTooltip('添加'));
    await click(tester, find.text('添加附件'));
    event('importPending', {'count': 2});
    await tester.pumpAndSettle();
    expect(find.text('正在读取 2 份附件…'), findsOneWidget);
    await ime(tester, '对比');
    await click(tester, find.byKey(const Key('send')));
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    session.submit('直接调用也不能发送');
    expect(sent.single['cmd'], 'import');
    pdf();
    await tester.pumpAndSettle();
    expect(find.text('正在读取 1 份附件…'), findsOneWidget);
    expect(find.text('先读材料'), findsNothing);
    await ime(tester, '对比履历和岗位说明');
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    await click(tester, find.byKey(const Key('send')));
    expect(sent, hasLength(1));
    event('import', {'name': '职位说明.pdf', 'text': '合成职位说明'});
    await tester.pumpAndSettle();
    expect(session.files.pendingImports, 0);
    expect(find.textContaining('正在读取'), findsNothing);
    expect(sent, hasLength(1));
    connected(tester);
    await tester.sendKeyEvent(LogicalKeyboardKey.enter);
    expect(sent.last['cmd'], 'context');
    expect(sent.last.rows('documents').map((d) => d['name']),
        ['履历.pdf', '职位说明.pdf']);
    event('context', {
      'requestId': sent.last['requestId'],
      'documents': sent.last['documents']
    });
    expect(sent.last['text'], '对比履历和岗位说明');
  }, variant: mac);

  for (final first in ['文件', '回复']) {
    testWidgets('回复中添加附件时不拆发文字，$first先完成，仍等用户主动发送', (tester) async {
      await load(tester, const Size(418, 355));
      event('chatPending', {'serial': 7, 'text': '正在核查'});
      await tester.pumpAndSettle();
      await ime(tester, '根据');
      event('importPending', {'count': 1});
      await tester.pumpAndSettle();
      expect(find.textContaining('回复结束后连同附件发送'), findsOneWidget);
      await ime(tester, '根据新附件检查遗漏');
      void finish() => event('chatResult', {'serial': 7, 'text': '上一轮完成'});
      if (first == '文件') {
        pdf();
      } else {
        finish();
      }
      await tester.pumpAndSettle();
      expect(find.text('补充'), findsNothing);
      await click(tester, find.byKey(const Key('send')));
      await tester.sendKeyDownEvent(LogicalKeyboardKey.metaLeft);
      await tester.sendKeyEvent(LogicalKeyboardKey.enter);
      await tester.sendKeyUpEvent(LogicalKeyboardKey.metaLeft);
      session.submit('不得拆发');
      expect(sent, isEmpty);
      if (first == '文件') {
        finish();
      } else {
        pdf();
      }
      await tester.pumpAndSettle();
      expect(sent, isEmpty);
      expect(draft(tester).text, '根据新附件检查遗漏');
      expect(find.text('履历.pdf'), findsOneWidget);
      await click(tester, find.byKey(const Key('send')));
      expect(sent.single['cmd'], 'context');
      expect(sent.single.rows('documents').single['name'], '履历.pdf');
      event('context', {
        'requestId': sent.single['requestId'],
        'documents': sent.single['documents']
      });
      expect(sent.last['cmd'], 'chat');
      expect(sent.last['text'], '根据新附件检查遗漏');
      expect(sent.where((m) => m['cmd'] == 'steer'), isEmpty);
    }, variant: mac);
  }

  test('并行导入按份计数，失败不漏发，移除后恢复纯文字补充，新对话清空计数', () {
    event('chatPending', {'serial': 7, 'text': '上一轮'});
    event('importPending', {'count': 2});
    event('importPending', {'count': 1});
    event('importPending', {'count': -1});
    event('importPending', {'count': 1, 'sid': 0});
    expect(session.files.pendingImports, 3);
    event('importError', {'name': '失败.pdf', 'message': ''});
    expect(session.files.staged.single.error, isNotEmpty);
    expect(session.files.pendingImports, 2);
    pdf();
    pdf();
    expect(session.files.pendingImports, 0);
    session.submit('补充');
    expect(sent, isEmpty);
    for (final doc in session.files.staged.toList()) {
      session.changeDocument(doc);
    }
    session.submit('补充');
    expect(sent.single['cmd'], 'steer');
    expect(sent.single['serial'], 7);
    event('importError', {'name': '旧宿主.pdf'});
    expect(session.files.pendingImports, 0);
    event('importPending', {'count': 4});
    event('reset', {'sid': 2});
    expect(session.files.pendingImports, 0);
    expect(session.files.hasDraft, isFalse);
  });

  test('尾句等待只匹配 code 和当前待识别的代答序号，不覆盖通知或重置切换状态', () {
    event('started', {'sid': 2, 'segment': 1, 'source': 'text'});
    event('pending', {'serial': 8, 'focus': 0, 'waiting': true});
    event('notice', {'message': '没有听清的普通提示'});
    expect(session.notice, '没有听清的普通提示');
    final before = session.cue!.progress;
    session.command('pause');
    void tail(int serial) => event('notice',
        {'code': 'tailWaiting', 'serial': serial, 'message': '仍在识别 $serial'});
    tail(7);
    expect(session.cue!.progress, before);
    tail(8);
    expect(session.cue!.progress, '仍在识别 8');
    expect(session.notice, '没有听清的普通提示');
    expect(session.transition, 'pause');
    event('pending', {'serial': 9, 'focus': 2});
    final active = session.cue!.progress;
    tail(8);
    tail(9);
    expect(session.cue!.progress, active);
    expect(session.notice, '没有听清的普通提示');
    expect(session.transition, 'pause');
  });
}
