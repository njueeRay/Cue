// Separate release-mode QA entry. The QA host disables device capture and global shortcuts.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/response.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';

final output = Directory(Platform.environment['CUE_QA_OUT']!)
  ..createSync(recursive: true);
const bridge = CueBridge();
final s = CueSession(bridge.send);
final key = GlobalKey();
final events = <Packet>[];
final log = File('${output.path}/events.jsonl');
final wall = Stopwatch()..start();
int get now => wall.elapsedMilliseconds;
void note(Object m) =>
    log.writeAsStringSync('${jsonEncode([now, m])}\n', mode: FileMode.append);
void check(bool result, String name) {
  if (!result) throw StateError('$name (${s.phase}, ${s.notice})');
  note('PASS $name');
}

Future<void> waitFor(bool Function() test, String label,
    [int seconds = 35]) async {
  final end = now + seconds * 1000;
  while (!test()) {
    if (now > end || s.phase == 'error')
      throw StateError('$label timed out, ${s.phase}, ${s.notice}');
    await Future<void>.delayed(const Duration(milliseconds: 22));
  }
}

Future<Packet> event(int start, String names, [int seconds = 35]) async {
  final types = names.split('|').toSet();
  Packet? found;
  await waitFor(() {
    found =
        events.skip(start).where((e) => types.contains(e['event'])).firstOrNull;
    return found != null;
  }, names, seconds);
  return found!;
}

Future<void> shot(String name) async {
  await Future<void>.delayed(const Duration(milliseconds: 520));
  await WidgetsBinding.instance.endOfFrame.timeout(const Duration(seconds: 6));
  final boundary =
      key.currentContext!.findRenderObject()! as RenderRepaintBoundary;
  final img = await boundary.toImage(pixelRatio: 1.5);
  final bytes = (await img.toByteData(format: ui.ImageByteFormat.png))!;
  await File('${output.path}/$name.png')
      .writeAsBytes(bytes.buffer.asUint8List(), flush: true);
  img.dispose();
  note('shot $name');
}

Packet? row;
// Require the specific answer row to intersect the actual viewport after paint.
// Poll on frame boundaries while the list is revealing the target, never use an
// arbitrary next-frame timestamp as proof that feedback was visible.
bool rendered(BuildContext? context) {
  final box = context?.findRenderObject();
  if (box is! RenderBox || !box.attached || !box.hasSize || box.size.isEmpty) {
    return false;
  }
  final bounds = box.localToGlobal(Offset.zero) & box.size;
  final RenderObject? viewport = RenderAbstractViewport.maybeOf(box);
  if (viewport is! RenderBox || !viewport.hasSize) return false;
  final clip = viewport.localToGlobal(Offset.zero) & viewport.size;
  return bounds.overlaps(clip) &&
      bounds.overlaps(Offset.zero & MediaQuery.sizeOf(context!));
}

// Measure only painted answer glyphs in the visible lines. A generated text
// snapshot can be ahead of the line on screen, especially with Markdown.
String visibleProse(BuildContext row) {
  final buffer = StringBuffer();
  void extract(RenderObject object) {
    if (object is RenderEditable || object is RenderParagraph) {
      final box = object as RenderBox;
      final viewport = RenderAbstractViewport.maybeOf(box) as RenderBox?;
      if (viewport == null || !box.hasSize || !viewport.hasSize) return;
      final clip = viewport.localToGlobal(Offset.zero) & viewport.size;
      final span = object is RenderEditable
          ? object.text
          : (object as RenderParagraph).text;
      final str = span?.toPlainText() ?? '';
      var offset = 0;
      for (final rune in str.runes) {
        final end = offset + (rune > 0xffff ? 2 : 1);
        final selection = TextSelection(baseOffset: offset, extentOffset: end);
        final rects = object is RenderEditable
            ? object.getBoxesForSelection(selection)
            : (object as RenderParagraph).getBoxesForSelection(selection);
        if (rects.any((r) =>
            r.toRect().shift(box.localToGlobal(Offset.zero)).overlaps(clip))) {
          buffer.writeCharCode(rune);
        }
        offset = end;
        if (buffer.length >= 128) return;
      }
      return;
    }
    object.visitChildren(extract);
  }

  void visit(Element e) {
    if (e.widget is ResponseText) {
      final render = e.findRenderObject();
      if (render != null) extract(render);
      return;
    }
    e.visitChildren(visit);
  }

  row.visitChildElements(visit);
  return buffer.toString().trim();
}

Future<void> frame(Packet sample) async {
  if (sample['checking'] == true) return;
  sample['checking'] = true;
  try {
    final deadline = now + 3000;
    while (row == sample && now < deadline) {
      await WidgetsBinding.instance.endOfFrame;
      if (row != sample) return;
      final entry = s.entries.where((x) => x.role == Role.cue).lastOrNull;
      if (entry == null || entry.serial != sample['serial']) continue;
      final context = GlobalObjectKey(entry).currentContext;
      if (context == null || !context.mounted || !rendered(context)) continue;
      sample['feedback'] ??= now;
      final painted = now;
      final text = visibleProse(context);
      if (entry.text.trim().isNotEmpty && text.isEmpty) continue;
      final frames = sample['frames']! as List<List<Object>>;
      if (text.isNotEmpty && (frames.isEmpty || frames.last.last != text)) {
        frames.add([painted, text]);
      }
      if (entry.status == Status.done) sample['done'] = painted;
      return;
    }
    if (row == sample) sample['failure'] = 'answer row not visible';
  } finally {
    sample.remove('checking');
  }
}

void receive(Packet m) {
  s.receive(m);
  final type = m.str('event');
  if (type == 'level') return;
  events.add(m);
  if (!['models', 'history', 'auth', 'record', 'skills', 'context']
      .contains(type)) {
    note(m);
  }
  final r = row;
  if (r == null) return;
  if (type == 'turn' && m['channel'] == 'system') {
    r['heard'] = packet(m['turn'])['text'];
    r['focus'] = packet(m['turn'])['id'];
    r['finalASR'] = now;
  }
  if (type == 'benchTail' && m['sid'] == s.sid && r['press'] == null) {
    // 宿主尾音与引擎接收按键用系统 uptime。渲染时间只用 Dart Stopwatch。
    // 不跨时钟相减，避免网络校时让后续题目跳过实际触发。
    r['tailUptime'] = m['tailUptime'];
    final time = (m['tailUptime']! as num).toDouble();
    r['press'] = now;
    if (r['trigger'] == 'hotkey') {
      // Same message as CueHost.keyPressed, no system-wide events in QA.
      receive({'event': 'hotkey', 'pressedAt': time, 'sid': s.sid});
    } else {
      final target = locate((w) => w.key == const Key('ask'));
      final box = target.findRenderObject()! as RenderBox;
      final at = box.localToGlobal(box.size.center(Offset.zero));
      final stamp = Duration(microseconds: (time * 1e6).floor());
      final id = pointer++;
      GestureBinding.instance.handlePointerEvent(
          PointerDownEvent(position: at, pointer: id, timeStamp: stamp));
      GestureBinding.instance.handlePointerEvent(
          PointerUpEvent(position: at, pointer: id, timeStamp: stamp));
    }
  }
  if (type == 'pending') {
    final tail = r['tailUptime'], pressed = m['pressed'];
    if (tail is num && pressed is num) {
      r['deliveryMs'] = ((pressed - tail) * 1000).round();
    }
    r['selected'] = m['focus'];
    r['request'] = now;
    r['firstPending'] ??= now;
    r['serial'] = m['serial'];
    r['model'] = m['model'];
    r['effort'] = m['effort'];
    unawaited(frame(r));
  }
  if (type == 'preview' || type == 'result') unawaited(frame(r));
  if (type == 'notice' && m['code'] == 'tailWaiting') {
    r['waitingHint'] = now;
    return;
  }
  if (['failed', 'cancelled', 'notice'].contains(type))
    r['failure'] = m['message'] ?? type;
}

Future<void> stop() async {
  s.command('stop');
  await waitFor(() => s.phase == 'stopped', 'stop');
}

Future<void> benchmark() async {
  final cases =
      jsonDecode(File(Platform.environment['CUE_QA_CASES']!).readAsStringSync())
          as List;
  final results = File('${output.path}/bench.jsonl');
  if (results.existsSync()) throw StateError('Refuse to mix benchmark runs');
  var failures = 0;
  for (var i = 0; i < cases.length; i++) {
    final x = packet(cases[i]);
    if (i.isEven) {
      if (i > 0) {
        await stop();
        s.command('reset');
        await waitFor(() => s.phase == 'setup', 'reset');
      }
      final p = events.length;
      s.applyOptions('', '', '', false);
      await event(p, 'options');
      s.remote = 'system';
      s.mic = false;
      s.start();
      await waitFor(
          () =>
              s.live &&
              events
                  .skip(p)
                  .any((e) => e['event'] == 'asr' && e['state'] == 'ready'),
          'asr');
      await WidgetsBinding.instance.endOfFrame;
      await WidgetsBinding.instance.endOfFrame;
    }
    final r = <String, Object?>{
      'id': x['id'],
      'group': x['group'],
      'mode': i.isEven ? 'first' : 'warm',
      'trigger': ((i ~/ 2) + i).isEven ? 'button' : 'hotkey',
      'frames': <List<Object>>[],
      'start': now
    };
    row = r;
    await s.send('turn', {'speaker': 'me', 'text': '接下来谈新的问题。${x['context']}'});
    await s.send('benchPlay', {'index': i});
    await waitFor(
        () => r['failure'] != null || r['done'] != null, 'bench $i', 65);
    results.writeAsStringSync('${jsonEncode(r)}\n',
        mode: FileMode.append, flush: true);
    row = null;
    if (r['failure'] != null) {
      await shot('failed-$i');
      failures++;
      if (s.cue != null) s.cancel('cue');
      continue;
    }
    check(
        r['failure'] == null &&
            r['done'] != null &&
            r['focus'] != null &&
            r['focus'] == r['selected'] &&
            r['deliveryMs'] != null &&
            r['feedback'] is int &&
            (r['feedback'] as int) >= (r['firstPending'] as int) &&
            (r['frames']! as List).isNotEmpty,
        'timed answer ${x['id']}');
  }
  await stop();
  check(failures == 0, '$failures failed of ${cases.length}');
}

Future<Entry> chat(String text, {String? publicTarget}) async {
  final p = events.length;
  s.submit(text);
  if (publicTarget != null) await approvePlan(publicTarget);
  final result =
      await event(p, 'chatResult|chatFailed|chatCancelled|notice', 245);
  check(result['event'] == 'chatResult', 'chat complete');
  final e = s.entries.lastWhere((x) => x.role == Role.chat);
  check(e.status == Status.done && e.text.isNotEmpty, 'chat text');
  return e;
}

Future<void> journey() async {
  await shot('01-home');
  final model = s.models
      .firstWhere((e) => e['default'] == true, orElse: () => s.models.first);
  final low = model.strings('efforts').contains('low') ? 'low' : '';
  var p = events.length;
  s.applyOptions(model.str('id'), low, '用中文自然回答。技术问题先讲结论，再说验证步骤。', false);
  await event(p, 'options');
  check(s.model == model['id'] && s.preference.isNotEmpty,
      'model and preference');
  s.shortcut?.call('settings');
  await shot('02-settings');
  s.shortcut?.call('cancel');
  await Future<void>.delayed(const Duration(milliseconds: 450));
  p = events.length;
  await s.send('importData', {
    'name': '项目分工.md',
    'data': base64Encode(utf8.encode('项目是端侧语音识别。模型量化由同事负责。我只负责在开发板上部署模型和复测。'))
  });
  await event(p, 'import|importError');
  check(s.files.staged.single.error.isEmpty, 'Markdown import');
  final prep = await chat('这是我的面试材料。请用一句话核实我和同事的具体分工。');
  check(
      prep.text.contains('量化') &&
          prep.text.contains('同事') &&
          !prep.steps.any((x) => x['kind'] == 'search'),
      'answer from document without unnecessary web clarification');
  check(
      s.files.confirmed.isNotEmpty &&
          events.any((e) => e['event'] == 'chatPreview'),
      'context and prep stream');
  await shot('03-prep');
  p = events.length;
  s.remote = 'system';
  s.mic = true;
  s.start();
  await event(p, 'demoEnded', 50);
  await waitFor(() => s.entries.where((e) => e.role == Role.speech).length >= 3,
      'three utterances', 6);
  final speech = s.entries.where((e) => e.role == Role.speech).toList();
  check(
      speech.any((e) => e.channel == 'mic') && speech.last.channel == 'system',
      'two ASR channels');
  p = events.length;
  s.ask();
  final a = await event(p, 'result|notice|failed', 85);
  check(a['event'] == 'result', 'first live answer');
  final old = s.entries.lastWhere((e) => e.role == Role.cue);
  check(
      old.id == speech.last.id &&
          old.status == Status.done &&
          old.text.contains('同事'),
      'last question and evidence');
  await shot('04-live');
  p = events.length;
  await s.send('turn', {'speaker': 'other', 'text': '好了，然后现在我们来开始去处理新的问题。'});
  await event(p, 'turn');
  s.ask();
  final n = await event(p, 'notice|result|failed|cancelled', 55);
  note({'transition': n['event']});
  await shot('05-transition');
  p = events.length;
  await s.send(
      'turn', {'speaker': 'other', 'text': '如果开发板只剩 8 MB 可用内存，你怎么定位和验证内存峰值？'});
  await event(p, 'turn');
  s.ask();
  await event(p, 'pending');
  s.applyOptions('', '', s.preference, false);
  await event(p, 'options');
  final b = await event(p, 'result|notice|failed', 90);
  check(
      b['event'] == 'result' && s.entries.contains(old) && old.text.isNotEmpty,
      'old answer retained and current turn survives model change');
  check(events.skip(p).any((e) => e['event'] == 'preview'), 'live stream');
  check(s.notice.isEmpty, 'transition notice cleared');
  await shot('06-followup');
  await stop();
  await shot('07-timeline');
  final review = await chat('请只复述刚才麦克风中我自己实际说过的那一句话。');
  check(
      review.text.contains("部署模型") &&
          !review.text.contains("量化") &&
          !review.text.contains("8 MB"),
      "review isolates the microphone");
  await shot('08-review');
  check(n['event'] == 'notice', 'transition ignored');
}

Future<String> approvePlan(String target,
    {String? previous, String? forbidden}) async {
  await waitFor(() => s.chat?.searchPlan != null, 'search scope ready', 100);
  final plan = s.chat!.searchPlan!;
  check(
      plan.id.isNotEmpty &&
          plan.id != previous &&
          plan.query.contains(target) &&
          (forbidden == null || !plan.query.contains(forbidden)),
      'preview contains intended public target');
  check(s.chat!.steps.every((x) => x['kind'] != 'search'),
      'no search before confirmation');
  if (previous != null) await shot('01-scope');
  await tapWidget((w) => w.key == const Key('allow-search'));
  return plan.id;
}

Future<void> search() async {
  final e = await chat(
      '请联网检索 TensorFlow Lite Micro 官方文档，告诉我怎么查看 Tensor Arena 内存分配。给一个原文链接，简洁回答。',
      publicTarget: 'Tensor');
  await shot('09-search');
  note({'activity': e.steps.map((x) => x['kind']).toList()});
  check(e.steps.any((x) => x['kind'] == 'search'), 'real search event');
  e.expanded = true;
  s.reveal?.call(e);
  s.alert('');
  await shot('10-sources');
}

Future<void> abortStart() async {
  final p = events.length;
  final firstSid = s.sid;
  s.remote = 'off';
  s.mic = false;
  s.start();
  await event(p, 'stopped');
  check(
      events
              .skip(p)
              .any((e) => e['event'] == 'started' && e['aborted'] == true) &&
          s.sid > firstSid &&
          s.idle &&
          !s.compact &&
          !s.blocked,
      'start immediately followed by close');
  await s.send('qaReopen');
  s.start();
  await waitFor(() => s.live && s.compact, 'restart after interrupted launch');
  await s.send('turn', {'text': '这条新消息应该出现在新一段里。', 'speaker': 'other'});
  await waitFor(
      () =>
          s.entries.any((e) => e.role == Role.speech && e.segment == s.segment),
      'new session responds');
  await stop();
  check(!s.blocked && s.idle && !s.compact, 'reopened, restarted and stopped');
}

Element locate(bool Function(Widget w) matches) {
  Element? match;
  void visit(Element e) {
    if (matches(e.widget)) match = e;
    e.visitChildren(visit);
  }

  visit(key.currentContext! as Element);
  return match ?? (throw StateError('widget unavailable'));
}

TextField get composer =>
    locate((w) => w.key == const Key('composer')).widget as TextField;
TextEditingController get draft => composer.controller!;

int pointer = 19;
Future<void> tapWidget(bool Function(Widget w) matches) async {
  await WidgetsBinding.instance.endOfFrame;
  final box = locate(matches).findRenderObject()! as RenderBox;
  final at = box.localToGlobal(box.size.center(Offset.zero));
  final id = pointer++;
  GestureBinding.instance
      .handlePointerEvent(PointerDownEvent(position: at, pointer: id));
  GestureBinding.instance
      .handlePointerEvent(PointerUpEvent(position: at, pointer: id));
  await Future<void>.delayed(const Duration(milliseconds: 370));
}

Future<void> insert(String text, {bool marked = false}) async {
  final p = events.length;
  await s.send('qaInsert', {'text': text, 'marked': marked});
  await event(p, 'qaInput', 4);
  await Future<void>.delayed(const Duration(milliseconds: 110));
  note({
    'draft': draft.text,
    'range': [draft.selection.start, draft.selection.end],
    'preedit': [draft.value.composing.start, draft.value.composing.end],
    'focused': composer.focusNode?.hasFocus
  });
}

Future<void> inputTest(bool prefix) async {
  await Future<void>.delayed(const Duration(milliseconds: 520));
  if (prefix) await insert('请结合这份材料，');
  final p = events.length;
  await tapWidget((w) => w is Icon && w.icon == Icons.add_rounded);
  // At high CPU load the popup may exist but still be moving. Wait for the
  // actual route animation before computing a hit position.
  bool attachment(Widget w) => w is Text && w.data == '添加附件';
  final route = ModalRoute.of(locate(attachment));
  await waitFor(() => route?.animation?.isCompleted == true, 'popup ready', 5);
  await tapWidget(attachment);
  await event(p, 'import|importError', 10);
  await WidgetsBinding.instance.endOfFrame;
  check(
      events
              .skip(p)
              .any((e) => e['event'] == 'importPending' && e['count'] == 1) &&
          !s.files.reading,
      'native import batch resolved');
  check(s.files.staged.single.text.contains('7319'), 'PDF last page imported');
  await shot('01-file');
  check(draft.text == (prefix ? '请结合这份材料，' : ''),
      'draft before attachment retained');
  await insert('zhong', marked: true);
  check(draft.value.composing.isValid && !draft.value.composing.isCollapsed,
      'marked text after sheet');
  await insert('终面');
  await insert('验证板的代号是什么？');
  final expected = "${prefix ? '请结合这份材料，' : ''}终面验证板的代号是什么？";
  check(draft.text == expected && composer.focusNode!.hasFocus,
      'native commit and append after PDF');
  draft.selection = TextSelection.collapsed(offset: draft.text.indexOf('终面'));
  await WidgetsBinding.instance.endOfFrame;
  await insert('请告诉我');
  check(draft.text == expected.replaceFirst('终面', '请告诉我终面'),
      'dictated text at caret');
  draft.selection = TextSelection.collapsed(offset: draft.text.length);
  await WidgetsBinding.instance.endOfFrame;
  await insert('只根据最后一页回答。');
  final question = draft.text;
  check(question.endsWith('只根据最后一页回答。') && s.entries.isEmpty,
      'append and no implicit submission');
  await shot('02-composed');
  if (prefix) return;
  final q = events.length;
  await tapWidget((w) => w.key == const Key('send'));
  await event(q, 'chatPending', 12);
  check(
      s.entries.singleWhere((e) => e.role == Role.user).text == question &&
          draft.text.isEmpty,
      'one user message');
  await insert('再补一个细节');
  check(draft.text == '再补一个细节', 'next draft while streaming');
  final result = await event(q, 'chatResult|chatFailed|notice', 130);
  check(
      result['event'] == 'chatResult' &&
          s.entries.lastWhere((e) => e.role == Role.chat).text.contains('7319'),
      'model read last page');
  check(draft.text == '再补一个细节', 'unsent input survives result');
  await shot('03-answer');
}

Future<void> windows() async {
  await Future<void>.delayed(const Duration(milliseconds: 380));
  await insert('现场笔记');
  check(draft.text == '现场笔记', 'native text in normal window');
  for (final compact in [true, false, true, false]) {
    final before = draft.text;
    s.setCompact(compact);
    await Future<void>.delayed(const Duration(milliseconds: 420));
    await tapWidget((w) => w.key == const Key('composer'));
    draft.selection = TextSelection.collapsed(offset: before.length);
    await WidgetsBinding.instance.endOfFrame;
    await insert('。');
    check(draft.text == '$before。', 'typing survives window switch $compact');
  }
  s.remote = 'off';
  s.mic = false;
  s.start();
  await waitFor(() => s.live && s.compact, 'text rehearsal');
  await s.send('turn', {'speaker': 'other', 'text': '该怎样核对数据？'});
  await waitFor(() => s.entries.any((x) => x.role == Role.speech),
      'turn in floating panel');
  await tapWidget((w) => w.key == const Key('composer'));
  draft.selection = TextSelection.collapsed(offset: draft.text.length);
  await WidgetsBinding.instance.endOfFrame;
  await insert('只讨论依据');
  check(draft.text.endsWith('只讨论依据'), 'dictation in live panel');
  s.command('pause');
  await waitFor(() => s.phase == 'paused', 'pause');
  s.command('resume');
  await waitFor(() => s.live, 'resume');
  await stop();
  await tapWidget((w) => w.key == const Key('composer'));
  draft.selection = TextSelection.collapsed(offset: draft.text.length);
  await WidgetsBinding.instance.endOfFrame;
  await insert('保留结论');
  check(draft.text.endsWith('只讨论依据保留结论'), 'draft after pause resume and stop');
  await shot('01-return');
}

Future<void> supplement() async {
  final p = events.length;
  await insert('不用联网，给我一份完整的面试练习方案，分十个步骤，分别解释用意并举例。');
  await tapWidget((w) => w.key == const Key('send'));
  final start = await event(p, 'chatPending');
  final preview = await event(p, 'chatPreview|chatFailed|chatResult', 90);
  check(preview['event'] == 'chatPreview' && s.chat != null,
      'ordinary chat streamed');
  await insert('现在只给第一步的示例，结尾标记为 X7。');
  final q = events.length;
  await tapWidget((w) => w.key == const Key('send'));
  final receipt = await event(q, 'steered|notice|chatFailed|chatResult', 26);
  check(
      receipt['event'] == 'steered' &&
          receipt['serial'] == start['serial'] &&
          draft.text.isEmpty,
      'supplement accepted');
  final result =
      await event(q, 'chatResult|notice|chatFailed|chatCancelled', 125);
  check(
      result['event'] == 'chatResult' &&
          result['serial'] == start['serial'] &&
          result.str('text').contains('X7'),
      'model obeyed live instruction');
  check(
      events.skip(p).where((x) => x['event'] == 'steered').length == 1 &&
          !s.entries
              .lastWhere((x) => x.role == Role.chat)
              .steps
              .any((x) => x['kind'] == 'search'),
      'no repeated receipt or public search');
  await shot('01-private');
}

Future<void> correct() async {
  await Future<void>.delayed(const Duration(milliseconds: 460));
  final p = events.length;
  await insert('请查库迪咖啡的招聘官网，给出一个官方招聘入口，用一句话说明如何查岗位。');
  await tapWidget((w) => w.key == const Key('send'));
  final started = await event(p, 'chatPending', 15);
  final firstPlan = await approvePlan('库迪');
  await waitFor(
      () =>
          s.chat == null ||
          s.chat!.steps.any((x) =>
              const {'search', 'openPage', 'findInPage'}.contains(x['kind'])),
      'initial company search',
      110);
  check(s.chat != null, 'still searching');
  final q = events.length;
  const correction = '我指的是联发科';
  await insert(correction);
  check(draft.text == correction, 'native correction while searching');
  final sent = now;
  await tapWidget((w) => w.key == const Key('send'));
  final ack = await event(q, 'steered|notice|chatFailed|chatResult', 25);
  check(
      ack['event'] == 'steered' &&
          ack['serial'] == started['serial'] &&
          ack['resetActivity'] == true &&
          draft.text.isEmpty,
      'same turn correction acknowledged');
  note({'ackWithinMs': now - sent});
  check(
      !s.chat!.steps.any((x) => x.str('text').contains('库迪')) &&
          s.chat!.additions.single == correction,
      'old search removed');
  check(s.conversationTitle.contains('联发科'), 'conversation title updated');
  await shot('01-correction');
  await approvePlan('联发科', previous: firstPlan, forbidden: '库迪');
  final r = await event(q, 'chatFailed|notice|chatCancelled|chatResult', 260);
  check(r['event'] == 'chatResult' && r['serial'] == started['serial'],
      'corrected search answered');
  final entry = s.entries.lastWhere((e) => e.role == Role.chat);
  final scope = events
      .skip(q)
      .where((e) =>
          e['event'] == 'chatProgress' && e.str('message').contains('公开检索范围'))
      .map((e) => e.str('message'))
      .join(' ');
  check(
      scope.contains('联发科') && !scope.contains('库迪') && !scope.contains('我指的是'),
      'scope uses corrected name');
  check(
      entry.steps.any((x) => x['kind'] == 'search') &&
          !entry.steps.any((x) => x.str('text').contains('库迪')),
      'new web activity');
  check(
      entry.text.contains('联发科') &&
          !entry.text.toLowerCase().contains('luckin') &&
          entry.text.contains('https://') &&
          events.skip(p).where((e) => e['event'] == 'chatResult').length == 1,
      'one final answer with source');
  final copy = responsePlainText(entry.text, citationUrls: entry.citationUrls);
  check(entry.citationUrls != null && entry.citationUrls!.any(copy.contains),
      'copy contains a tool-recorded target');
  check(
      !RegExp(r'\[https?://[^\]\n]+\]\(').hasMatch(copy) &&
          hasResponseLink(entry.text, citationUrls: entry.citationUrls),
      'rendered citation without Markdown delimiters');
  await shot('02-result');
  entry.expanded = true;
  s.reveal?.call(entry);
  s.alert('');
  await shot('03-sources');
}

Future<void> rangeJourney() async {
  final p = events.length;
  s.remote = 'system';
  s.mic = false;
  s.start();
  await waitFor(
      () =>
          s.live &&
          events
              .skip(p)
              .any((e) => e['event'] == 'asr' && e['state'] == 'ready'),
      'system ASR');
  for (var i = 0; i < 4; i++) {
    final k = events.length;
    await s.send('benchPlay', {'index': i});
    await event(k, 'benchTail', 12);
    await Future<void>.delayed(const Duration(seconds: 1));
  }
  List<Entry> pieces() =>
      s.entries.where((e) => e.role == Role.speech).toList();
  await waitFor(() => pieces().length >= 4, 'four utterances', 5);
  final group = pieces();
  check(
      group.length == 4 &&
          group.every((x) => x.groupStartId == group.first.id) &&
          group.map((x) => x.id).toSet().length == 4,
      'one paragraph retains four ids');
  await shot('01-paragraph');
  await tapWidget((w) => w is Text && w.data == '查看 4 段原话');
  check(group.first.expanded, 'expanded all four');
  await shot('02-originals');
  await tapWidget((w) => w is Text && w.data == '收起原话');
  final q = events.length;
  await tapWidget((w) => w is Text && w.data == '回答这段');
  final a = await event(q, 'pending|notice|failed');
  check(
      a['event'] == 'pending' &&
          a['focus'] == group.last.id &&
          a.integers('sourceIds').join(',') == group.map((x) => x.id).join(','),
      'all four in request');
  final started = await event(q, 'preview|result|failed', 60);
  check(started['event'] == 'preview', 'live stream before interruption');
  final b = events.length;
  await s.send('turn', {'speaker': 'me', 'text': '我想先从计算图讲起。'});
  await s.send('turn', {'speaker': 'other', 'text': '那换到端侧设备，怎么验证内存峰值？'});
  await waitFor(() => pieces().length == 6, 'two insertions');
  final reply = await event(q, 'result|cancelled|failed', 75);
  final first = s.entries.lastWhere((x) => x.role == Role.cue);
  check(
      reply['event'] == 'result' &&
          first.status == Status.done &&
          first.id == group.last.id &&
          first.sourceIds.length == 4 &&
          first.text.contains('编译') &&
          events.skip(b).every((m) => m['event'] != 'pending'),
      'read the original answer after both insertions');
  await shot('03-interruption');
  s.setCompact(false);
  await shot('04-live');
  final t = events.length;
  s.askRange(pieces().last, pieces().last);
  final stream = await event(t, 'preview|result|cancelled|failed|notice', 70);
  check(stream['event'] == 'preview', 'next answer streaming before stop');
  await stop();
  final next = await event(t, 'result|cancelled|failed|notice', 70);
  check(
      next['event'] == 'result' &&
          s.entries.contains(first) &&
          s.entries.lastWhere((x) => x.role == Role.cue).id ==
              pieces().last.id &&
          first.status == Status.done,
      'retarget and stop listening retain both replies');
  await shot('05-follow');
}

Future<void> tableJourney() async {
  final reply = await chat(
      '不用联网，只用一个 Markdown 两列表格，表头为「技术方向」和「面试中值得追问的问题」。按顺序列出编译器、推理引擎、算子优化、设备调度、性能分析、芯片设计共六行，每行提一个不超过二十字的具体问题。');
  await WidgetsBinding.instance.endOfFrame;
  bool valid(Widget w) =>
      w is Table &&
      w.children.length == 7 &&
      w.children.every((r) => r.children.length == 2);
  check(
      reply.text.contains('编译器') &&
          reply.text.contains('芯片设计') &&
          valid(locate(valid).widget),
      '2 columns, header and six data rows');
  await shot('01-table');
  s.setCompact(true);
  await shot('02-compact');
  check(valid(locate(valid).widget), 'compact table');
}

// Walk the production widgets, including real pointer routing through modal menus.
Future<void> tapKey(String name) async {
  note('tap $name');
  await WidgetsBinding.instance.endOfFrame;
  final element = locate((w) => w.key == Key(name));
  await Scrollable.ensureVisible(element, alignment: .5);
  await WidgetsBinding.instance.endOfFrame;
  await tapWidget((w) => w.key == Key(name));
}

Future<void> fillField(String name, String value) async {
  final field = locate((w) => w.key == Key(name)).widget as TextField;
  field.controller!.value = TextEditingValue(
      text: value, selection: TextSelection.collapsed(offset: value.length));
  field.onChanged?.call(value);
  await WidgetsBinding.instance.endOfFrame;
}

Future<void> inviteMember({required bool practice}) async {
  await Future<void>.delayed(const Duration(milliseconds: 500));
  await tapKey('add');
  await tapKey('room-invite');
  await tapKey('room-options');
  await fillField('room-name', practice ? '面试官' : '技术评审');
  await fillField('room-role',
      practice ? '模拟端侧部署面试，每次只问一句，复盘给两条具体建议。' : '从发布负责人的角度评估上线风险，简洁回答。');
  await fillField(
      'room-topic', practice ? '设备端语音识别。首题请我描述工作分工。' : '端侧识别服务灰度上线');
  if (practice) await tapKey('room-practice');
  await tapKey('room-preview');
  await shot('01-invite');
  await tapKey('room-join');
  await waitFor(() => s.members.length == 1, 'member joins', 5);
  check(
      s.members.first['practice'] == practice &&
          s.targets.isEmpty &&
          !events.any((m) => m['event'] == 'roomPost'),
      'join is private and silent');
}

Future<Entry> memberResult(int index) async {
  await waitFor(
      () =>
          s.entries.where((e) => e.role == Role.member && !e.active).length >=
          index,
      'member response $index',
      105);
  final e = s.entries.where((e) => e.role == Role.member).elementAt(index - 1);
  check(e.status == Status.done && e.text.isNotEmpty, 'member $index complete');
  await WidgetsBinding.instance.endOfFrame;
  return e;
}

Future<void> rooms() async {
  await inviteMember(practice: false);
  for (final spec in [('记录员', '只核对明确交付的决定。'), ('译员', '将指定内容译为自然的英文。')]) {
    check(await s.room('join', {'name': spec.$1, 'role': spec.$2}),
        'add ${spec.$1}');
  }
  await fillField('composer', '仅我可见的底线');
  await tapKey('room-address');
  await tapKey('room-more');
  await tapKey('room-target-1');
  await tapKey('room-target-2');
  await shot('02-recipients');
  await tapKey('room-apply');
  check(s.replyTo == 1 && s.targets.length == 2 && draft.text.isEmpty,
      'private draft isolated');
  await fillField('composer', '周五先放量 5%，错误率超过 1% 就回滚。上线前最容易遗漏什么？请只说两点。');
  await tapKey('send');
  final first = await memberResult(1);
  check(
      first.memberId == 1 &&
          first.recipients.length == 2 &&
          events.where((m) => m['event'] == 'roomPost').length == 1,
      'two recipients one speaker');
  await shot('03-review');
  await tapKey('room-address');
  await tapKey('room-private');
  check(draft.text == '仅我可见的底线', 'private draft returns');
  await tapKey('room-address');
  await tapKey('room-reply-3');
  await fillField('composer', '翻译成英文，只给译文。我们会在周五先向 5% 的用户开放新版本。');
  await tapKey('send');
  final last = await memberResult(2);
  check(
      last.memberId == 3 &&
          last.text.toLowerCase().contains('friday') &&
          last.recipients.length == 1 &&
          !last.text.contains('底线'),
      'translation, no private content');
  await shot('04-language');
  for (final op in ['pause', 'resume', 'leave']) {
    check(await s.room(op, {'id': 3}), '$op done');
  }
  check(!s.addressValid && s.member(3) == null && first.status == Status.done,
      'no retarget after leave');
  check(
      await s.room('join', s.formerMembers.last) &&
          s.member(4) != null &&
          s.member(4)!.strings('channels').isEmpty,
      'rejoin new identity without grants');
}

Future<void> practiceJourney() async {
  await inviteMember(practice: true);
  await tapKey('practice-begin');
  await memberResult(1);
  await waitFor(() => s.member(1)?['step'] == 1, 'first question');
  await tapKey('practice-answer');
  final p = events.length;
  s.remote = 'system';
  s.mic = true;
  s.start();
  await event(p, 'demoEnded', 50);
  await waitFor(
      () => s.entries.any((e) => e.role == Role.speech && e.channel == 'mic'),
      'mic draft');
  check(
      s.member(1)?['step'] == 1 &&
          events.skip(p).every((m) => m['event'] != 'roomPost'),
      'spoken answer, interruption and silence do not submit');
  await shot('02-live');
  await stop();
  await Future<void>.delayed(const Duration(milliseconds: 540));
  final speech =
      s.entries.firstWhere((e) => e.role == Role.speech && e.channel == 'mic');
  await tapKey('practice-mic');
  await tapKey('practice-turn-${speech.segment}-${speech.id}');
  await tapKey('practice-insert');
  check(draft.text.contains(speech.text), 'picked completed mic draft');
  final answer = '${draft.text}\n我还负责开发板上的延迟复测。';
  await fillField('composer', answer);
  await shot('03-answer');
  await tapKey('practice-help');
  check(draft.text.isEmpty && s.targets.isEmpty, 'private help isolated');
  await tapKey('practice-quote');
  check(draft.text.contains(s.member(1)!.str('question')), 'explicit quote');
  await fillField('composer', '${draft.text}\n只给我一个回答思路，用一句话，不要替我回答。');
  final q = events.length;
  await tapKey('send');
  check(
      (await event(q, 'chatResult|chatFailed|notice', 130))['event'] ==
          'chatResult',
      'private help complete');
  await shot('04-help');
  await tapKey('practice-return');
  check(draft.text == answer && s.member(1)!.integers('helped').contains(1),
      'edited draft restored');
  await tapKey('practice-submit');
  await memberResult(2);
  await waitFor(() => s.member(1)?['step'] == 2, 'one followup');
  await shot('05-followup');
  await tapKey('practice-details');
  await tapKey('practice-review');
  final review = await memberResult(3);
  await waitFor(() => s.member(1)?['phase'] == 'ended', 'review done');
  check(
      review.text.contains('曾求助') &&
          events.where((e) => e['event'] == 'roomPost').length == 3,
      'personal note and exactly three turns');
  await shot('06-summary');
}

Future<void> soloSpeech() async {
  s.remote = 'off';
  s.mic = true;
  final p = events.length;
  s.start();
  await event(p, 'demoEnded', 55);
  await waitFor(
      () => s.entries.any((e) => e.role == Role.speech && e.channel == 'mic'),
      'mic monologue');
  final spoken = s.entries.firstWhere((e) => e.role == Role.speech);
  check(
      events.skip(p).every((e) => e['event'] != 'pending') &&
          s.members.isEmpty &&
          s.entries
              .where((e) => e.role == Role.speech)
              .every((e) => e.channel == 'mic'),
      'solo speaker, no automatic prompt or system transcript');
  await stop();
  final follow =
      await chat('我要录口播。根据这句话，只给一句能帮助观众理解的追问，结尾用问号。\n${spoken.text}');
  check(follow.text.contains(RegExp('[?？]')), 'followup for recording');
  await shot('01-monologue');
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final errors = <String>[];
  FlutterError.onError = (d) {
    errors.add(d.exceptionAsString());
    note(d.toString());
  };
  try {
    runApp(RepaintBoundary(key: key, child: CueApp(session: s)));
    await WidgetsBinding.instance.endOfFrame;
    await bridge.connect(receive);
    await s.send('hello');
    await waitFor(() => s.models.isNotEmpty, 'model catalog', 65);
    note({'modelCount': s.models.length});
    switch (Platform.environment['CUE_QA_MODE']) {
      case 'rooms':
        await rooms();
      case 'practice':
        await practiceJourney();
      case 'solo':
        await soloSpeech();
      case 'range':
        await rangeJourney();
      case 'table':
        await tableJourney();
      case 'windows':
        await windows();
      case 'supplement':
        await supplement();
      case 'correct':
        await correct();
      case 'inputPrefix':
        await inputTest(true);
      case 'input':
        await inputTest(false);
      case 'bench':
        await benchmark();
      case 'abort':
        await abortStart();
      case 'search':
        await search();
      default:
        await journey();
    }
    check(errors.isEmpty, 'no Flutter errors');
    note('PASS');
    exit(0);
  } catch (e, st) {
    note('FAIL $e\n$st');
    try {
      await shot('failed');
    } catch (_) {}
    exit(1);
  }
}
