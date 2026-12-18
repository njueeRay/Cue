import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/response.dart';
import 'package:cue_client/session.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter/gestures.dart' show PointerScrollEvent;
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late CueSession s;
  late List<Packet> sent;
  const query = '甲公司 "AI SOC" 招聘\n甲公司 岗位 职责\n甲公司 招聘官网';
  const url = 'https://example.org/jobs/1';
  void emit(String type, [Packet data = const {}]) =>
      s.receive({'event': type, 'serial': 7, ...data});
  void action(String id, String text,
          {String kind = 'search',
          String status = 'completed',
          String? link}) =>
      emit('chatActivity', {
        'itemId': id,
        'kind': kind,
        'status': status,
        'text': text,
        if (link != null) 'url': link
      });

  setUp(() {
    sent = [];
    s = CueSession((command) async {
      sent.add(command);
    });
    emit('hello', {'sid': 1});
    emit('chatPending', {'text': '核对招聘原文'});
  });
  tearDown(() => s.dispose());

  Future<void> load(WidgetTester tester,
      [Size size = const Size(788, 850)]) async {
    tester.view.devicePixelRatio = 1;
    tester.view.physicalSize = size;
    addTearDown(tester.view.resetDevicePixelRatio);
    addTearDown(tester.view.resetPhysicalSize);
    await tester.pumpWidget(CueApp(session: s));
    await tester.pumpAndSettle();
  }

  String visible(WidgetTester tester) => tester
      .widget<SelectableText>(find.descendant(
          of: find.byType(ResponseText), matching: find.byType(SelectableText)))
      .textSpan!
      .toPlainText();

  test('按操作和目标聚合，不把一次多行查询当多次，也不把跨页匹配合并', () {
    final row = s.chat!;
    action('a', query, status: 'started');
    action('b', '  $query  ', status: 'started');
    expect(row.activityGroups.single.pending, 2);
    action('a', '');
    action('a', '迟到', status: 'started');
    action('c', '另一组查询');
    action('d', query, status: 'failed');
    action('e', url, kind: 'openPage', link: url);
    action('f', url, kind: 'openPage', link: url);
    action('g', '岗位', kind: 'findInPage', link: url);
    action('h', '岗位', kind: 'findInPage', link: '$url/next');
    action('i', '旧摘要', kind: 'summary');
    action('i', '新摘要', kind: 'summary');
    expect(row.steps, hasLength(9));
    final groups = row.activityGroups;
    expect(groups.map((g) => g.text), [query, '另一组查询', url, '岗位', '岗位', '新摘要']);
    expect(groups[0].completed, 1);
    expect(groups[0].pending, 1);
    expect(groups[0].failed, 1);
    expect(groups[2].count, 2);
    action('b', '另一组查询');
    expect(row.activityGroups[0].count, 2);
    expect(row.activityGroups[1].completed, 2);
  });

  for (final terminal in ['chatFailed', 'chatCancelled']) {
    test('重做后遇到 $terminal，空快照和旧稿都不能恢复上次回答', () {
      final row = s.chat!;
      action('same', '旧任务');
      emit('chatPreview', {'text': '旧稿'});
      emit('chatPreview', {'text': ''});
      row
        ..expanded = true
        ..document = '旧来源'
        ..quote = '旧引用'
        ..warning = '旧警告'
        ..stopping = true
        ..additions.add('更正目标');
      expect(row.activityGroups, isNotEmpty);
      row.resetActivity();
      expect(row.steps, isEmpty);
      expect(row.activityGroups, isEmpty);
      expect(row.expanded, isFalse);
      expect(row.active && row.stopping, isTrue);
      expect(row.additions, ['更正目标']);
      expect([row.text, row.progress, row.warning, row.document, row.quote],
          everyElement(isEmpty));
      emit('chatPreview', {'text': ''});
      action('same', '新任务', status: 'started');
      emit(terminal);
      emit('chatPreview', {'text': '迟到'});
      expect(row.status,
          terminal == 'chatFailed' ? Status.failed : Status.cancelled);
      expect(row.text, isEmpty);
      expect(row.activityGroups.single.text, '新任务');
      expect(row.activityGroups.single.pending, 1);
      row.withdraw('原话已更正');
      expect(row.activityGroups, isEmpty);
      expect(row.additions, isEmpty);
    });
  }

  testWidgets('截图路径，六次查询含重复组，打开同页两次，失败和未确认单列', (tester) async {
    for (var i = 0; i < 6; i++) {
      final text = i < 2 ? query : '检索词 $i';
      action('item$i', text, status: 'started');
      action('item$i', text);
    }
    action('page', url, kind: 'openPage', link: url);
    action('page2', url, kind: 'openPage', link: url);
    action('err', query, status: 'failed');
    action('wait', query, status: 'started');
    emit('chatProgress', {'message': '正在搜索公开资料…'});
    await load(tester);
    expect(find.text(query), findsNothing);
    expect(find.text('正在搜索公开资料…'), findsNothing);
    final header = find.textContaining('已搜索 6 次');
    expect(find.textContaining('检索中 · 已搜索 6 次 · 尝试打开 2 次 · 失败 1 次'),
        findsOneWidget);
    await tester.tap(header);
    await tester.pumpAndSettle();
    expect(find.text(query), findsOneWidget);
    expect(find.text('搜索网页 · 已完成 2 次 · 进行中 1 次 · 失败 1 次'), findsOneWidget);
    expect(find.text(url), findsOneWidget);
    expect(find.text('尝试打开页面 · 请求完成 2 次'), findsOneWidget);
    await tester.tap(find.text(url));
    expect(sent.last, {'cmd': 'openURL', 'sid': 1, 'url': url});
    emit('chatResult', {'text': '仅供参考。'});
    await tester.pumpAndSettle();
    expect(find.textContaining('进行中'), findsNothing);
    expect(find.textContaining('搜索网页 · 已完成 2 次 · 未确认完成 1 次'), findsOneWidget);
    expect(find.text('本轮回答未附来源链接。'), findsOneWidget);
  });

  testWidgets('只有匹配回执能重做，同一行清除展开过程和正文，不动现场的同序号回答', (tester) async {
    emit('started', {'source': 'text', 'sid': 2, 'segment': 1});
    emit('pending', {'focus': 2});
    emit('preview', {
      'focus': 2,
      'result': {'headline': '保留现场建议'}
    });
    final row = s.chat!;
    action('reuse', '甲公司');
    emit('chatPreview', {'text': '旧稿', 'warning': '旧警告'});
    await load(tester);
    await tester.tap(find.text('已搜索 1 次'));
    await tester.pumpAndSettle();
    expect(find.text('甲公司'), findsOneWidget);
    s.submit('换成乙公司');
    final ack = {...sent.last, 'resetActivity': true};
    emit('steered', {...ack, 'requestId': '过期'});
    expect(row.text, '旧稿');
    emit('steered', ack);
    emit('chatPreview', {'text': ''});
    action('reuse', '乙公司', status: 'started');
    await tester.pumpAndSettle();
    expect(s.chat, same(row));
    expect(row.additions, ['换成乙公司']);
    expect(find.text('甲公司'), findsNothing);
    expect(find.text('旧警告'), findsNothing);
    expect(find.textContaining('旧稿', findRichText: true), findsNothing);
    expect(find.text('检索中'), findsOneWidget);
    expect(row.expanded, isFalse);
    await tester.tap(find.text('检索中'));
    await tester.pumpAndSettle();
    expect(find.text('乙公司'), findsOneWidget);
    expect(s.cue!.text, '保留现场建议');
    emit('invalidated', {
      'chatSerials': [7]
    });
    await tester.pumpAndSettle();
    expect(find.text('乙公司'), findsNothing);
    expect(find.textContaining('你补充了'), findsNothing);
    expect(s.cue!.text, '保留现场建议');
  });

  test('代码、转义、乘法和幂运算符保留，来源地址只取有效网页', () {
    expect(responsePlainText('2**10 = 1024'), '2**10 = 1024');
    const code = '2 * 3；2 ** 3；`a**b`；\\*\\*\n```txt\n**原样输出**\n```';
    expect(responsePlainText(code), '2 * 3；2 ** 3；a**b；**\n**原样输出**');
    expect(responsePlainText('**`PrintAllocations()`**'), 'PrintAllocations()');
    for (final text in [
      '[文件](file:///tmp/a)',
      '`$url`',
      'https://me@example.org',
      '```\n$url\n```'
    ]) {
      expect(hasResponseLink(text), isFalse);
    }
    expect(hasResponseLink('[详情]($url)'), isTrue);
    expect(responsePlainText('**[详情]($url)**'), '详情（$url）');
    expect(responsePlainText('[详情](https://exa', streaming: true), '详情');
  });

  testWidgets('逐帧渲染不露半截加粗，保留可选文字，复制正文带链接', (tester) async {
    await load(tester);
    const title = '## 一、岗位检索结果\n\n';
    emit('chatPreview', {'text': title});
    var text = title;
    for (final part in ['*', '*', '目前未取得', '招聘原文', '*', '*']) {
      emit('chatPreview', {'delta': part});
      text += part;
      await tester.pump();
      expect(visible(tester), text.replaceFirst('## ', '').replaceAll('*', ''));
    }
    await tester.tap(find.byTooltip('复制回答'));
    expect(sent.last['text'], '一、岗位检索结果\n\n目前未取得招聘原文');
    action('web', query);
    emit('chatResult', {'text': '$text\n- [官网]($url)'});
    await tester.pumpAndSettle();
    expect(visible(tester), '一、岗位检索结果\n\n目前未取得招聘原文\n•  官网');
    expect(find.text('本轮回答未附来源链接。'), findsNothing);
    await tester.tap(find.byTooltip('复制回答'));
    expect(sent.last, {
      'cmd': 'copy',
      'sid': 1,
      'text': '一、岗位检索结果\n\n目前未取得招聘原文\n•  官网（$url）'
    });
    expect(s.entries.last.text, '$text\n- [官网]($url)');
  });

  testWidgets('正文链接完整后才可点击，修订后只打开新地址', (tester) async {
    emit('chatPreview', {'text': '**[招聘入口](https://exam'});
    await load(tester);
    Future<void> tapFirstWord() async {
      final origin = tester.getTopLeft(find.byType(ResponseText));
      await tester.tapAt(origin + const Offset(8, 12));
      await tester.pumpAndSettle();
    }

    expect(visible(tester), '招聘入口');
    await tapFirstWord();
    expect(sent, isEmpty);
    emit('chatPreview', {'text': '**[招聘入口]($url)**'});
    await tester.pumpAndSettle();
    await tapFirstWord();
    expect(sent.single, {'cmd': 'openURL', 'url': url, 'sid': 1});
    emit('chatResult', {'text': '**[招聘入口]($url/new)**'});
    await tester.pumpAndSettle();
    await tapFirstWord();
    expect(sent.last['url'], '$url/new');
  });

  testWidgets('检索过程保持展开，点看正文后直接读第一段，下一帧不跳到结尾', (tester) async {
    for (var i = 0; i < 10; i++) {
      action('q$i', '公开查询 $i');
    }
    await load(tester, const Size(418, 355));
    await tester.tap(find.text('已搜索 10 次'));
    await tester.pumpAndSettle();
    final first = find.text('公开查询 0');
    final y = tester.getTopLeft(first).dy;
    emit('chatPreview', {'text': '第一段\n' + '多行内容\n' * 50});
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(first).dy, closeTo(y, 1));
    await tester.tap(find.text('看正文'));
    await tester.pumpAndSettle();
    expect(first, findsNothing);
    final body = find.byType(ResponseText);
    final start = tester.getTopLeft(body).dy;
    final viewport = tester.getRect(find.byType(ListView).first);
    expect(start, inInclusiveRange(viewport.top, viewport.bottom - 24));
    emit('chatPreview', {'delta': '尾段\n' * 30});
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(body).dy, closeTo(start, 1));
    emit('chatResult', {'text': s.chat!.text});
    await tester.pumpAndSettle();
    expect(find.text('本轮回答未附来源链接。'), findsOneWidget);
    expect(tester.getTopLeft(body).dy, closeTo(start, 1));
  });

  for (final size in [const Size(360, 316), const Size(788, 850)]) {
    testWidgets('长答停在开头，滚轮回看不跳，主动回到底部后恢复跟随 · $size', (tester) async {
      await load(tester, size);
      final list = find.byType(ListView).first;
      final controller = tester.widget<ListView>(list).controller!;
      final long = List.generate(55, (i) => '第 $i 行，保留否定。').join('\n');
      emit('chatPreview', {'text': long});
      await tester.pumpAndSettle();
      final viewport = tester.getRect(list);
      final first = tester.getTopLeft(find.byType(ResponseText)).dy;
      expect(first, inInclusiveRange(viewport.top, viewport.bottom - 24));
      expect(controller.position.extentAfter, greaterThan(100));
      emit('chatPreview', {'delta': '\n$long'});
      await tester.pumpAndSettle();
      expect(
          tester.getTopLeft(find.byType(ResponseText)).dy, closeTo(first, 1));
      await tester.sendEventToBinding(PointerScrollEvent(
          position: viewport.center, scrollDelta: const Offset(0, 145)));
      await tester.pumpAndSettle();
      final offset = controller.offset;
      expect(offset, greaterThan(120));
      emit('chatPreview', {'delta': '\n$long'});
      await tester.pumpAndSettle();
      expect(controller.offset, closeTo(offset, 1));
      await tester.tap(find.byTooltip('回到最新'));
      await tester.pumpAndSettle();
      expect(controller.position.extentAfter, lessThan(2));
      emit('chatResult', {'text': ('\n$long' * 4).trim()});
      await tester.pumpAndSettle();
      expect(controller.position.extentAfter, lessThan(2));
      await tester.tap(find.byTooltip('复制回答'));
      expect(sent.last['text'], ('\n$long' * 4).trim());
      expect(tester.takeException(), isNull);
    });
  }
}
