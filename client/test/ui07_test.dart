import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/response.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final mac = TargetPlatformVariant.only(TargetPlatform.macOS);
  final editor = find.byKey(const Key('composer'));
  final feed = find.byType(ListView).first;
  final sent = <Packet>[];
  late CueSession s;
  void emit(String name, [Packet data = const {}]) =>
      s.receive({'event': name, ...data});
  setUp(() {
    sent.clear();
    s = CueSession((command) async => sent.add(command));
    emit('hello', {'sid': 1, 'conversation_id': 'A'});
  });
  tearDown(() => s.dispose());

  Future<void> mount(WidgetTester t,
      [Size size = const Size(810, 860), double scale = 1]) async {
    t.view.physicalSize = size;
    t.view.devicePixelRatio = 1;
    t.platformDispatcher.textScaleFactorTestValue = scale;
    addTearDown(t.view.resetPhysicalSize);
    addTearDown(t.view.resetDevicePixelRatio);
    addTearDown(t.platformDispatcher.clearTextScaleFactorTestValue);
    await t.pumpWidget(CueApp(session: s));
    await t.pumpAndSettle();
  }

  void start() {
    emit('started', {'sid': 2, 'segment': 1, 'source': 'both'});
    for (final channel in ['system', 'mic']) {
      emit('audio', {'channel': channel, 'state': 'running'});
    }
    sent.clear();
  }

  void say(int id,
      {int? head,
      String? text,
      bool mic = false,
      bool echo = false,
      double? at}) {
    final time = at ?? id.toDouble();
    emit('turn', {
      'channel': mic ? 'mic' : 'system',
      'start': time,
      'end': time + 0.6,
      'groupStartId': head ?? id,
      'captureId': 1,
      'suspectedEcho': echo,
      'turn': {
        'id': id,
        'text': text ?? '原话$id',
        'speaker': mic ? 'me' : 'other'
      }
    });
  }

  void pending(int serial, int id, {int? op, List<int>? ids}) =>
      emit('pending', {
        'serial': serial,
        'operationId': op ?? serial,
        'focus': id,
        'sourceIds': ids ?? [if (id != 0) id],
        'model': 'unit',
        'effort': 'medium',
      });
  Future<void> tap(WidgetTester t, Finder target) async {
    await t.ensureVisible(target);
    await t.tap(target);
    await t.pumpAndSettle();
  }

  TextEditingController input(WidgetTester t) =>
      t.widget<TextField>(editor).controller!;
  Future<void> undo(WidgetTester t, {bool redo = false}) async {
    await t.sendKeyDownEvent(LogicalKeyboardKey.metaLeft, platform: 'macos');
    if (redo)
      await t.sendKeyDownEvent(LogicalKeyboardKey.shiftLeft, platform: 'macos');
    await t.sendKeyEvent(LogicalKeyboardKey.keyZ, platform: 'macos');
    if (redo)
      await t.sendKeyUpEvent(LogicalKeyboardKey.shiftLeft, platform: 'macos');
    await t.sendKeyUpEvent(LogicalKeyboardKey.metaLeft, platform: 'macos');
    await t.pumpAndSettle();
  }

  testWidgets('开听和切窗保留编辑上下文，reset 后撤销与重做均无法跨会话', (t) async {
    await mount(t);
    await t.enterText(editor, '合成旧稿');
    await t.pump(const Duration(seconds: 1));
    final old = input(t);
    old.selection = const TextSelection(baseOffset: 1, extentOffset: 3);
    final draft = old.value;
    start();
    t.view.physicalSize = const Size(360, 316);
    await t.pumpAndSettle();
    expect(input(t), same(old));
    expect(input(t).value, draft);
    emit('stopped');
    await t.pumpAndSettle();
    await t.enterText(editor, '合成修改稿');
    await t.pump(const Duration(seconds: 1));
    await undo(t);
    expect(input(t).text, '合成旧稿');
    emit('reset', {'sid': 3, 'conversation_id': 'B'});
    await t.pumpAndSettle();
    expect(input(t), isNot(same(old)));
    await t.showKeyboard(editor);
    for (final redo in [true, false, true]) {
      await undo(t, redo: redo);
      expect(input(t).text, isEmpty);
    }
    await t.enterText(editor, '本轮');
    await t.pump(const Duration(seconds: 1));
    await undo(t);
    expect(input(t).text, isEmpty);
    await undo(t, redo: true);
    expect(input(t).text, '本轮');
  }, variant: mac);

  for (final ext in ['pdf', 'docx', 'pptx', 'md']) {
    testWidgets('附件 $ext 在读、组词、定稿、切窗和补充失败均保稿，不代发', (t) async {
      await mount(t);
      emit('chatPending', {'serial': 1, 'text': '本轮问题'});
      emit('importPending', {'count': 1});
      await t.pump();
      const value = TextEditingValue(
          text: '核dui',
          selection: TextSelection.collapsed(offset: 3),
          composing: TextRange(start: 1, end: 3));
      t.testTextInput.updateEditingValue(value);
      await t.pump();
      await t.sendKeyEvent(LogicalKeyboardKey.enter);
      emit('import', {'name': '样本.$ext', 'text': '合成材料'});
      await t.pumpAndSettle();
      final old = input(t);
      expect(old.value, value);
      s.setCompact(true);
      t.view.physicalSize = const Size(360, 316);
      await t.pumpAndSettle();
      expect(input(t), same(old));
      expect(input(t).value, value);
      await t.testTextInput.receiveAction(TextInputAction.done);
      await t.enterText(editor, '核对材料');
      await t.pump();
      await tap(t, find.byKey(const Key('send')));
      expect(sent.map((p) => p['cmd']), ['compact']);
      await tap(t, find.byTooltip('移除 样本.$ext'));
      await tap(t, find.text('补充'));
      expect(sent.last['cmd'], 'steer');
      emit('notice', {
        'requestId': sent.last['requestId'],
        'serial': 1,
        'message': '拒绝补充'
      });
      await t.pumpAndSettle();
      expect(input(t).text, '核对材料');
      expect(sent.where((m) => m['cmd'] == 'steer'), hasLength(1));
    }, variant: mac);
  }

  testWidgets('准备中开听标明旧答，草稿可写但不可补充给准备阶段', (t) async {
    await mount(t);
    emit('chatPending', {'serial': 3, 'text': '准备问题'});
    start();
    await t.pumpAndSettle();
    await t.enterText(editor, '现场草稿');
    await t.pumpAndSettle();
    expect(find.text('准备阶段'), findsOneWidget);
    await tap(t, find.byKey(const Key('send')));
    await t.sendKeyDownEvent(LogicalKeyboardKey.metaLeft);
    await t.sendKeyEvent(LogicalKeyboardKey.enter);
    await t.sendKeyUpEvent(LogicalKeyboardKey.metaLeft);
    expect(sent, isEmpty);
    emit('chatResult', {'serial': 3, 'text': '准备答复'});
    await t.pumpAndSettle();
    expect(input(t).text, '现场草稿');
    await tap(t, find.byKey(const Key('send')));
    expect(sent.single['cmd'], 'chat');
  }, variant: mac);

  testWidgets('四片合段，展开选取不打断在途回答，只有明确请求才投递选区', (t) async {
    start();
    for (var i = 1; i <= 4; i++) {
      say(i, head: 1);
    }
    pending(5, 2, ids: [1, 2]);
    await mount(t);
    expect(find.text('系统声音'), findsOneWidget);
    expect(find.text('00:00'), findsOneWidget);
    expect(find.byKey(GlobalObjectKey(s.cue!)), findsOneWidget);
    await tap(t, find.text('查看 4 段原话'));
    expect(find.text('原话4'), findsOneWidget);
    await tap(t, find.text('选取').at(2));
    await tap(t, find.text('选到此句').last);
    expect(s.selectedSpeech.map((e) => e.id), [3, 4]);
    expect(sent, isEmpty);
    await tap(t, find.text('改答所选'));
    expect(sent.single, containsPair('sourceIds', [3, 4]));
    expect(sent.single['startId'], 3);
    expect(sent.single['id'], 4);
    pending(6, 4, ids: [3, 4]);
    await t.pumpAndSettle();
    expect(s.selectedSpeech, isEmpty);
    expect(find.textContaining('原话3 原话4'), findsWidgets);
    await tap(t, find.text('只答这句').last);
    expect(sent.last['startId'], 4);
    expect(sent.last['sourceIds'], [4]);
    await tap(t, find.text('从这里分段').last);
    expect(sent.last, containsPair('splitBefore', true));
    expect(sent.last['id'], 4);
    expect(sent.map((e) => e['cmd']), ['ask', 'ask', 'correct']);
  });

  testWidgets('尾音、锁题、生成与完成使用同一个可见回答锚点', (t) async {
    start();
    pending(1, 0);
    await mount(t, const Size(418, 275));
    final key = GlobalObjectKey(s.cue!);
    void visible() {
      final reply = find.byKey(key);
      expect(reply, findsOneWidget);
      expect(t.getRect(feed).overlaps(t.getRect(reply)), isTrue);
    }

    visible();
    say(1);
    pending(2, 1, op: 1);
    await t.pumpAndSettle();
    visible();
    for (final type in ['preview', 'result']) {
      emit(type, {'serial': 2, 'operationId': 1, 'focus': 1, 'text': '回答'});
      await t.pumpAndSettle();
      visible();
      expect(find.text('unit · 中'), findsOneWidget);
    }
  });

  for (final (size, scale) in [
    (const Size(320, 275), 1.3),
    (const Size(360, 316), 1.0),
    (const Size(418, 275), 1.0),
    (const Size(788, 850), 1.0),
  ]) {
    testWidgets('插话不推走正文，停止回答、停听和改答各自可用 $size ×$scale', (t) async {
      start();
      for (var i = 1; i <= 16; i++) {
        say(i);
      }
      pending(10, 16);
      emit('preview', {'serial': 10, 'focus': 16, 'text': '先读这里。'});
      await mount(t, size, scale);
      final answer = s.cue!;
      final body = find.byType(ResponseText);
      final y = t.getTopLeft(body).dy;
      expect(y,
          inInclusiveRange(t.getRect(feed).top, t.getRect(feed).bottom - 10));
      say(17, mic: true);
      await t.pumpAndSettle();
      expect(t.getTopLeft(body).dy, closeTo(y, 1));
      expect(find.text('改答这题'), findsNothing);
      say(18);
      emit('focus', {'focus': 16, 'queued': 18});
      emit('preview',
          {'serial': 10, 'focus': 16, 'text': '先读这里。\n${'更多内容。\n' * 36}'});
      await t.pumpAndSettle();
      expect(t.getTopLeft(body).dy, closeTo(y, 1));
      for (final label in ['停止回答', '停听', '改答这题']) {
        expect(find.text(label).hitTestable(), findsOneWidget);
      }
      await t.drag(feed, const Offset(0, -95));
      await t.pumpAndSettle();
      expect(find.byTooltip('回到最新'), findsOneWidget);
      await t.tap(find.text('改答这题'));
      expect(sent.single, {'cmd': 'ask', 'sid': 2, 'id': 18, 'action': 'cue'});
      pending(11, 18);
      await t.pumpAndSettle();
      expect(answer.status, Status.cancelled);
      expect(answer.text, contains('先读这里'));
      await t.tap(find.text('停止回答'));
      await t.pumpAndSettle();
      expect(sent.last, {
        'cmd': 'cancel',
        'sid': 2,
        'serial': 11,
        'operationId': 11,
        'lane': 'cue'
      });
      await t.tap(find.text('停听'));
      expect(sent.last['cmd'], 'stop');
    });
  }

  testWidgets('仅从更多菜单导出诊断，命令不携带草稿或会话正文', (t) async {
    await mount(t);
    await t.enterText(editor, '本地草稿');
    expect(find.text('导出诊断…'), findsNothing);
    await tap(t, find.byTooltip('更多'));
    await tap(t, find.text('导出诊断…'));
    expect(sent.single, {'cmd': 'exportDiagnostics', 'sid': 1});
    expect(input(t).text, '本地草稿');
  });
  testWidgets('宽窗切小窗保留可见答复，模型先折叠强度，完整选项仍可查', (t) async {
    start();
    emit('models', {
      'items': [
        {
          'id': 'unit',
          'name': '目录模型',
          'default': true,
          'defaultEffort': 'medium',
          'liveEffort': 'low'
        }
      ]
    });
    for (var i = 1; i <= 5; ++i) {
      say(i);
    }
    pending(1, 5);
    emit('preview', {'serial': 1, 'focus': 5, 'text': '这句在大窗和小窗都应该看得到。'});
    await mount(t);
    say(6);
    emit('focus', {'focus': 5, 'queued': 6});
    await t.pumpAndSettle();
    final answer = find.byType(ResponseText);
    expect(t.getRect(feed).overlaps(t.getRect(answer)), isTrue);
    t.view.physicalSize = const Size(360, 316);
    await t.pumpAndSettle();
    expect(t.getRect(feed).overlaps(t.getRect(answer)), isTrue);
    final options = find.byKey(const Key('options'));
    expect(find.descendant(of: options, matching: find.textContaining('目录模型')),
        findsOneWidget);
    expect(
        find.descendant(
            of: options, matching: find.byIcon(Icons.lock_outline_rounded)),
        findsOneWidget);
    expect(
        find.byTooltip('仅自己 · ${s.description()} · 模型、推理与偏好'), findsOneWidget);
    expect(find.text('改答这题').hitTestable(), findsOneWidget);
    expect(find.text('停止回答').hitTestable(), findsOneWidget);
  });

  testWidgets('G1 A4 停听后保持回答锚点与正文，可以单独停止这一轮', (t) async {
    start();
    for (var i = 1; i <= 6; i++) {
      say(i);
    }
    pending(7, 6, op: 32);
    emit('preview', {'serial': 7, 'focus': 6, 'text': '仍在回答。'});
    await mount(t, const Size(418, 355));
    final row = s.cue!;
    final target = find.byKey(GlobalObjectKey(row));
    final y = t.getTopLeft(target).dy;
    await tap(t, find.byKey(const Key('stop')));
    emit('draining');
    await t.pumpAndSettle();
    emit('stopped', {'count': 6});
    await t.pumpAndSettle();
    expect(find.text('停止回答').hitTestable(), findsOneWidget);
    expect(find.byKey(const Key('ask')), findsNothing);
    expect(s.cue, same(row));
    expect(t.getTopLeft(target).dy, closeTo(y, 1));
    emit('preview', {'serial': 7, 'focus': 6, 'text': '仍在回答。第二句。'});
    await t.pumpAndSettle();
    expect(row.text, contains('第二句'));
    expect(t.getTopLeft(target).dy, closeTo(y, 1));
    await tap(t, find.text('停止回答'));
    expect(sent.where((m) => m['cmd'] == 'cancel').single, {
      'cmd': 'cancel',
      'lane': 'cue',
      'operationId': 32,
      'serial': 7,
      'sid': 2
    });
    emit('cancelled', {'serial': 7, 'operationId': 32, 'focus': 6});
    await t.pumpAndSettle();
    expect(find.text('停止回答'), findsNothing);
    expect(row.status, Status.cancelled);
    expect(row.text, contains('第二句'));
    expect(target, findsOneWidget);
    expect(find.byType(ResponseText), findsOneWidget);
  });

  testWidgets('G1 A4 先生成完成再停听，旧答可读且无多余停止入口', (t) async {
    start();
    say(1);
    pending(2, 1);
    emit('result', {'serial': 2, 'focus': 1, 'text': '完成的回答'});
    await mount(t);
    await tap(t, find.byKey(const Key('stop')));
    emit('stopped');
    await t.pumpAndSettle();
    expect(find.text('停止回答'), findsNothing);
    expect(find.byType(ResponseText), findsOneWidget);
    expect(sent.where((m) => m['cmd'] == 'cancel'), isEmpty);
  });

  Future<void> archive(WidgetTester t, List<Packet> turns) async {
    await mount(t);
    emit('history', {
      'items': [
        {'created': '合成记录', 'id': 'row', 'count': turns.length}
      ]
    });
    await t.pumpAndSettle();
    await tap(t, find.text('合成记录 · ${turns.length} 条原话'));
    emit('record', {
      'record': {'created': '合成记录', 'turns': turns}
    });
    await t.pumpAndSettle();
  }

  testWidgets('G1 F03 历史里自动麦克风、系统声、疑似回声和旧记录均不能冒认身份', (t) async {
    await archive(t, [
      {
        'id': 1,
        'speaker': 'me',
        'text': '甲',
        'channel': 'mic',
        'speakerConfirmed': false
      },
      {'id': 2, 'speaker': 'other', 'text': '乙', 'channel': 'system'},
      {
        'id': 3,
        'speaker': 'me',
        'text': '丙',
        'channel': 'mic',
        'suspectedEcho': true,
        'speakerConfirmed': true
      },
      {'id': 4, 'speaker': 'other', 'text': '旧格式'},
    ]);
    expect(find.text('我'), findsNothing);
    expect(find.text('对方'), findsNothing);
    expect(find.text('麦克风'), findsOneWidget);
    expect(find.text('系统声音'), findsOneWidget);
    expect(find.text('麦克风 · 可能是回声'), findsOneWidget);
    expect(find.text('现场'), findsOneWidget);
    expect(s.entries, isEmpty);
  });

  testWidgets('G1 F03 历史保留已确认的说话人和补录原话', (t) async {
    await archive(t, [
      {
        'id': 1,
        'speaker': 'me',
        'text': '已确认甲',
        'channel': 'mic',
        'speakerConfirmed': true
      },
      {
        'id': 2,
        'speaker': 'other',
        'text': '已确认乙',
        'channel': 'typed',
        'speakerConfirmed': true
      },
    ]);
    expect(find.text('我'), findsOneWidget);
    expect(find.text('对方'), findsOneWidget);
    expect(find.text('已确认乙'), findsOneWidget);
  });

  testWidgets('G1 A4 回到最新、暂停和继续均不取消长答，停听后正常收尾', (t) async {
    start();
    say(1);
    pending(4, 1);
    emit('preview', {'serial': 4, 'focus': 1, 'text': '第一句。\n' * 25});
    await mount(t, const Size(788, 850));
    final row = s.cue!;
    say(2);
    emit('focus', {'focus': 1, 'queued': 2});
    await t.pumpAndSettle();
    await tap(t, find.byTooltip('回到最新'));
    expect(sent, isEmpty);
    await tap(t, find.byTooltip('暂停收音'));
    emit('draining');
    await t.pumpAndSettle();
    expect(find.text('停止回答').hitTestable(), findsOneWidget);
    emit('stopped', {'paused': true});
    await t.pumpAndSettle();
    expect(s.cue, same(row));
    expect(find.text('停止回答').hitTestable(), findsOneWidget);
    await tap(t, find.byTooltip('继续收音'));
    emit(
        'started', {'sid': 3, 'resumed': true, 'segment': 1, 'source': 'both'});
    await t.pumpAndSettle();
    expect(s.cue, same(row));
    await tap(t, find.byKey(const Key('stop')));
    emit('stopped');
    await t.pumpAndSettle();
    expect(find.text('停止回答').hitTestable(), findsOneWidget);
    expect(find.text('改答这题'), findsNothing);
    emit('result', {'serial': 4, 'focus': 1, 'text': '原题完成'});
    await t.pumpAndSettle();
    expect(row.status, Status.done);
    expect(row.text, '原题完成');
    expect(find.text('停止回答'), findsNothing);
    expect(sent.where((m) => m['cmd'] == 'cancel'), isEmpty);
  });

  testWidgets('G1 A4 等待尾音取消且不可重试时不改问新题，可重试的原题仍可重试', (t) async {
    start();
    pending(1, 0);
    await mount(t);
    emit('cancelled',
        {'serial': 1, 'operationId': 1, 'focus': 0, 'retryable': false});
    say(1);
    await t.pumpAndSettle();
    expect(find.text('重试'), findsNothing);
    pending(2, 1);
    emit('failed',
        {'serial': 2, 'operationId': 2, 'focus': 1, 'retryable': true});
    await t.pumpAndSettle();
    await tap(t, find.text('重试'));
    expect(sent.single['cmd'], 'ask');
    expect(sent.single['id'], 1);
    expect(sent.single['regenerate'], true);
  });

  for (final entry in ['更多', '现场音源']) {
    testWidgets('G1 A4 $entry 的跟随只滚动，不重锁生成目标', (t) async {
      start();
      say(1);
      pending(1, 1);
      emit('preview', {'serial': 1, 'focus': 1, 'text': '正在读的回答'});
      await mount(t, const Size(418, 355));
      final answer = s.cue!;
      for (var i = 2; i <= 10; i++) {
        say(i);
      }
      emit('focus', {'focus': 1, 'queued': 10});
      await t.pumpAndSettle();
      final controller = t.widget<ListView>(feed).controller!;
      expect(controller.position.extentAfter, greaterThan(0));
      await tap(t, entry == '更多' ? find.byTooltip('更多') : find.text('正在听'));
      await tap(t, find.text('跟随最新原话'));
      expect(sent, isEmpty);
      expect(controller.position.extentAfter, lessThan(2));
      expect(s.cue, same(answer));
      expect(s.cue!.id, 1);
      expect(find.text('停止回答').hitTestable(), findsOneWidget);
    });
  }

  testWidgets('G1 A4 停听后附件回执不代发，重开后停止仍指向原题', (t) async {
    start();
    say(1);
    pending(3, 1, op: 11);
    emit('preview', {'serial': 3, 'focus': 1, 'text': '旧段回答'});
    await mount(t, const Size(360, 316));
    final answer = s.cue!;
    emit('import', {'name': '样本.md', 'text': '合成内容'});
    await t.enterText(editor, '待核对的草稿');
    await t.pumpAndSettle();
    await tap(t, find.byKey(const Key('send')));
    final request = sent.single;
    expect(request['cmd'], 'context');
    await tap(t, find.byKey(const Key('stop')));
    emit('stopped');
    emit('context', {
      'requestId': request['requestId'],
      'documents': request['documents'],
      'rev': 1
    });
    await t.pumpAndSettle();
    expect(find.textContaining('未发送').hitTestable(), findsOneWidget);
    expect(find.text('停止回答').hitTestable(), findsOneWidget);
    expect(input(t).text, '待核对的草稿');
    expect(sent.where((m) => m['cmd'] == 'chat'), isEmpty);
    emit('started', {'sid': 3, 'segment': 2, 'source': 'mic'});
    say(1, mic: true, text: '另一段同编号发言');
    await t.pumpAndSettle();
    expect(s.cue, same(answer));
    expect(s.cue!.segment, 1);
    await tap(t, find.text('停止回答'));
    expect(sent.last, {
      'cmd': 'cancel',
      'lane': 'cue',
      'serial': 3,
      'operationId': 11,
      'sid': 3
    });
    expect(input(t).text, '待核对的草稿');
  });
}
