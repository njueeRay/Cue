import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/style.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final mac = TargetPlatformVariant.only(TargetPlatform.macOS);
  final allow = find.byKey(const Key('allow-search'));
  final skip = find.byKey(const Key('skip-search'));
  final editor = find.byKey(const Key('composer'));
  final sent = <Packet>[];
  late CueSession s;

  void emit(String event, Packet data) => s.receive({'event': event, ...data});
  void offer(String id, String query) =>
      emit('chatSearch', {'serial': 7, 'planId': id, 'query': query});

  setUp(() {
    sent.clear();
    s = CueSession((command) async => sent.add(command));
    emit('hello', {'sid': 1, 'conversation_id': 'A'});
  });
  tearDown(() => s.dispose());

  Future<void> mount(WidgetTester t, {bool compact = false}) async {
    if (compact) {
      s.setCompact(true);
      t.view.devicePixelRatio = 1;
      t.view.physicalSize = const Size(320, 275);
      addTearDown(t.view.resetPhysicalSize);
      addTearDown(t.view.resetDevicePixelRatio);
    }
    await t.pumpWidget(CueApp(session: s));
    emit('chatPending', {'serial': 7, 'text': '先讨论已有资料'});
    await t.pumpAndSettle();
    sent.clear();
  }

  for (final approved in [true, false]) {
    testWidgets('${approved ? "允许本次检索" : "仅用已有资料"}只决定当前计划，保留草稿焦点和组词',
        (t) async {
      await mount(t);
      await t.showKeyboard(editor);
      const draft = TextEditingValue(
          text: '改成rui',
          selection: TextSelection.collapsed(offset: 5),
          composing: TextRange(start: 2, end: 5));
      t.testTextInput.updateEditingValue(draft);
      const query = '联发科  **AI SoC**\n招聘要求';
      offer('p1', query);
      await t.pumpAndSettle();
      final row = find.byKey(GlobalObjectKey(s.chat!));
      expect(
          find.descendant(of: row, matching: find.text(query)), findsOneWidget);
      expect(find.textContaining('公开检索线程'), findsOneWidget);
      expect(find.textContaining('实际搜索词可能不同'), findsOneWidget);
      expect(find.byType(Dialog), findsNothing);
      expect(find.byTooltip('停止私聊'), findsOneWidget);
      expect(t.getSemantics(allow),
          isSemantics(label: '允许本次检索', isButton: true, hasTapAction: true));
      expect(t.getSemantics(skip),
          isSemantics(label: '仅用已有资料', isButton: true, hasTapAction: true));
      expect(sent, isEmpty);

      final target = approved ? allow : skip;
      final repeat = t.widget<Tap>(target).run!;
      await t.tap(target, kind: PointerDeviceKind.mouse);
      repeat();
      await t.pumpAndSettle();
      expect(sent.single, {
        'cmd': 'searchDecision',
        'sid': 1,
        'serial': 7,
        'planId': 'p1',
        'allow': approved
      });
      expect(allow, findsNothing);
      expect(skip, findsNothing);
      expect(find.text(query), findsNothing);
      final field = t.widget<TextField>(editor);
      expect(field.focusNode!.hasFocus, isTrue);
      expect(field.controller!.value, draft);
      expect(t.testTextInput.isVisible, isTrue);
    }, variant: mac);
  }

  testWidgets('同一回答更换范围时，旧按钮和未完成的手势均不能批准新范围', (t) async {
    await mount(t);
    offer('old', '甲公司 招聘');
    await t.pumpAndSettle();
    final stale = t.widget<Tap>(allow).run!;
    final gesture = await t.startGesture(t.getCenter(allow));
    offer('new', '联发科 招聘');
    stale();
    await t.pumpAndSettle();
    await gesture.up();
    await t.pumpAndSettle();
    expect(sent, isEmpty);
    expect(find.text('甲公司 招聘'), findsNothing);
    expect(find.text('联发科 招聘'), findsOneWidget);
    await t.tap(skip);
    await t.pumpAndSettle();
    expect(sent.single['planId'], 'new');
    expect(sent.single['allow'], isFalse);
  }, variant: mac);

  testWidgets('确认期间可继续更正，重新规划后仍可用原停止按钮', (t) async {
    await mount(t);
    offer('old', '甲公司 招聘');
    await t.pumpAndSettle();
    await t.enterText(editor, '改为联发科');
    await t.pump();
    await t.tap(find.byKey(const Key('send')));
    await t.pumpAndSettle();
    expect(sent.single['cmd'], 'steer');
    expect(allow, findsNothing);
    emit('steered', {
      'serial': 7,
      'requestId': sent.single['requestId'],
      'text': '改为联发科',
      'resetActivity': true
    });
    offer('new', '联发科 招聘');
    await t.pumpAndSettle();
    expect(allow, findsOneWidget);
    await t.tap(find.text('停止生成'));
    await t.pumpAndSettle();
    expect(sent.map((m) => m['cmd']), ['steer', 'cancel']);
    expect(sent.last['lane'], 'chat');
    expect(allow, findsNothing);
    expect(skip, findsNothing);
  }, variant: mac);

  testWidgets('极窄窗短范围和两个操作首屏可见，回复完成即移除', (t) async {
    await mount(t, compact: true);
    offer('short', '联发科 AI SoC 招聘要求');
    await t.pumpAndSettle();
    expect(find.text('联发科 AI SoC 招聘要求').hitTestable(), findsOneWidget);
    expect(allow.hitTestable(), findsOneWidget);
    expect(skip.hitTestable(), findsOneWidget);
    emit('chatResult', {'serial': 7, 'text': '依据已有资料作答'});
    await t.pumpAndSettle();
    expect(allow, findsNothing);
    expect(skip, findsNothing);
    expect(sent, isEmpty);
  }, variant: mac);

  testWidgets('极窄窗长范围从开头可读，放大文字后按钮换行且可操作', (t) async {
    await mount(t, compact: true);
    t.platformDispatcher.textScaleFactorTestValue = 1.65;
    addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
    final query = '候选第一行\n${'合成公开检索范围 ' * 14}末行';
    offer('narrow', query);
    await t.pumpAndSettle();
    final content = find.text(query);
    final viewport = t.getRect(find.byType(ListView).first);
    expect(t.getTopLeft(content).dy,
        inInclusiveRange(viewport.top, viewport.bottom));
    expect(t.widget<Text>(content).maxLines, isNull);
    expect(
        t.getTopLeft(skip).dy, greaterThanOrEqualTo(t.getBottomLeft(allow).dy));
    for (final button in [allow, skip]) {
      await t.ensureVisible(button);
      await t.pumpAndSettle();
      expect(button.hitTestable(), findsOneWidget);
      expect(viewport.contains(t.getCenter(button)), isTrue);
    }
    await t.tap(skip);
    await t.pumpAndSettle();
    expect(sent.single['allow'], isFalse);
    expect(t.takeException(), isNull);
  }, variant: mac);
}
