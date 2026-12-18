import 'dart:math';
import 'dart:ui' show SemanticsRole;

import 'package:cue_client/response.dart';
import 'package:cue_client/timeline.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

Future<void> showAnswer(WidgetTester tester, String source,
    {bool streaming = false,
    double width = 360,
    double scale = 1,
    ValueChanged<String>? open,
    Set<String>? citationUrls,
    Key? key}) async {
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      body: MediaQuery(
        data: MediaQueryData(textScaler: TextScaler.linear(scale)),
        child: SizedBox(
          width: width,
          child: SingleChildScrollView(
            child: ResponseText(source, open ?? (_) {},
                key: key,
                citationUrls: citationUrls,
                live: width <= 418,
                streaming: streaming),
          ),
        ),
      ),
    ),
  ));
}

const _jobs = [
  '你最感兴趣的问题\t对应岗位',
  '如何把模型高效编译成 NPU 指令？\tAI 编译器工程师、NPU 研发工程师',
  '如何让大模型在有限资源下高效运行？\tNPU 研发工程师',
  '如何设计端侧推理框架和执行调度系统？\tNPU 研发工程师',
  '如何将模型拆分到多个计算设备？\t机器学习平台开发工程师',
  '如何榨干硬件的计算和带宽性能？\tNPU 算子开发工程师，NPU 研发工程师',
  '如何设计下一代 AI 计算硬件？\t数字 IC 设计工程师中的 AI 硬件方向',
];
const _url = 'https://example.org/read?a=1&b=2';
const _plain =
    '命令 cat a | sort | uniq\n普通正文继续。\nA | B\n---|---|---\n金额 2**10，不能遗漏。';
const _unfinished =
    '开头\n**粗体未闭合\n[未完](https://example.org/pa\n| 甲 | 乙 |\n|---|:';
const _code = 'A|B\n---|---\n1|2\n```\n**原样**  \n`https://example.org`';
const _interrupted = '| 编号 | 结论 |\n|---|---|\n| 甲 | 不通过 |\n| 乙 | 部分保留';
final _samples = [
  (
    name: '表格',
    source: [
      for (final (i, row) in _jobs.indexed) ...[
        '| ${row.replaceAll('\t', ' | ')} |',
        if (i == 0) '|---|---|'
      ]
    ].join('\n'),
    copy: _jobs.join('\n'),
    columns: 2,
    rows: 7
  ),
  (name: '普通文本', source: _plain, copy: _plain, columns: 0, rows: 0),
  (
    name: '转义',
    source: '甲 | 乙 | 丙 | 丁\r\n:--|:--:|--:|---\r\n'
        r'a\|b | `a\|b` | `x|y` | **[来源]('
        '$_url)**',
    copy: '甲\t乙\t丙\t丁\na|b\ta|b\tx|y\t来源（$_url）',
    columns: 4,
    rows: 2
  ),
  (
    name: '代码',
    source: '````txt\n$_code\n````\n~~~\n|---|---|\n~~~',
    copy: '$_code\n|---|---|',
    columns: 0,
    rows: 0
  ),
  (name: '未闭合', source: _unfinished, copy: _unfinished, columns: 0, rows: 0),
  (
    name: '中断',
    source: _interrupted,
    copy: '编号\t结论\n甲\t不通过\n乙\t部分保留',
    columns: 2,
    rows: 3
  ),
];

Iterable<String> _frames(String source, String mode) sync* {
  final random = Random(7);
  var offset = 0;
  while (offset < source.length) {
    final n = switch (mode) {
      '逐字' => 1,
      '随机' => 1 + random.nextInt(13),
      _ => source.length
    };
    offset = min(offset + n, source.length);
    yield source.substring(0, offset);
  }
}

Finder _under(Type type) =>
    find.descendant(of: find.byType(ResponseText), matching: find.byType(type));

String _visible(WidgetTester tester) => [
      for (final w in tester.widgetList<SelectableText>(_under(SelectableText)))
        w.textSpan!.toPlainText(),
      for (final w in tester.widgetList<Text>(_under(Text)))
        w.textSpan?.toPlainText() ?? w.data!,
    ].join('\n');

List<Object> _layout(WidgetTester tester) => [
      _visible(tester),
      tester.getRect(find.byType(ResponseText)),
      for (final type in [Table, Text, SelectableText])
        for (final item in _under(type).evaluate())
          tester.getRect(find.byWidget(item.widget)),
    ];

void main() {
  testWidgets('网址标题与实际目标一致，空白、样式、替换及复制共用结果', (tester) async {
    const target = 'https://target.example/jobs';
    final allow = {_url, target};
    for (final label in [
      ' $_url ',
      ' $_url',
      '$_url ',
      '**$_url**',
      '官网 $_url',
      '　$_url　',
      '官网 example.org',
      'example.org/read',
      '「$_url」',
      '\u200b$_url\u200b'
    ]) {
      final source = '[$label]($target)';
      for (final stream in [true, false]) {
        final opened = <String>[];
        await showAnswer(tester, source,
            open: opened.add, streaming: stream, citationUrls: allow);
        expect(_visible(tester), target, reason: source);
        expect(
            responsePlainText(source, citationUrls: allow, streaming: stream),
            target);
        final at = tester.getTopLeft(find.byType(ResponseText));
        await tester.tapAt(at + const Offset(12, 12));
        expect(opened, [target]);
        expect(responsePlainText(source, citationUrls: {_url}), '来源待核');
      }
    }
    for (final title in ['招聘入口', 'v1.2.0', '会议.记录', '第 1.2 节']) {
      final source = '[$title]($target)';
      final opened = <String>[];
      await showAnswer(tester, source, open: opened.add, citationUrls: allow);
      expect(_visible(tester), title);
      expect(responsePlainText(source, citationUrls: allow), '$title（$target）');
      await tester.tapAt(
          tester.getTopLeft(find.byType(ResponseText)) + const Offset(12, 12));
      expect(opened, [target]);
    }
  });
  testWidgets('检索引用必须核对真实点击目标，追加、替换或撤权后均无遗留', (tester) async {
    const url = 'https://miss.example/a';
    final opened = <String>[];
    Future<void> check(String source, String target,
        {bool stream = false}) async {
      final allow = {target};
      await showAnswer(tester, source,
          open: opened.add, citationUrls: allow, streaming: stream);
      final box = tester.getTopLeft(find.byType(ResponseText));
      opened.clear();
      await tester.tapAt(box + const Offset(13, 12));
      expect(opened, [target], reason: source);
      expect(responsePlainText(source, citationUrls: allow), contains(target));
      await showAnswer(tester, source,
          open: opened.add, citationUrls: const {});
      await tester.tapAt(box + const Offset(13, 12));
      expect(opened, [target], reason: '撤权后仍打开 $source');
      expect(responsePlainText(source, citationUrls: const {}),
          isNot(contains(target)));
    }

    for (final source in ['[原](<$url)b>)', '[原]( $url! )']) {
      expect(hasResponseLink(source, citationUrls: {url}), isFalse);
      expect(responsePlainText(source, citationUrls: {url}), '原（来源待核）');
    }
    await check('[原](<$url)b>)', '$url)b', stream: true);
    await check('[原]( $url! )', '$url!');
    await check('[$_url](<$url>)', url);
    await check('$url」查看岗位。', url);
    expect(
        responsePlainText('[$_url](<$url>)', citationUrls: {url, _url}), url);
    expect(hasResponseLink('「$url」查看岗位。', citationUrls: {url}), isTrue);
  });

  test('更正清除旧来源，空集合不降级为普通链接', () {
    final row = Entry(Role.chat, 1, '', status: Status.writing, serial: 4);
    row.update({
      'event': 'chatPreview',
      'serial': 4,
      'text': _url,
      'citationUrls': [_url]
    });
    expect(row.citationUrls, {_url});
    row.resetActivity();
    expect(row.citationUrls, isNull);
    row.update({
      'event': 'chatResult',
      'serial': 4,
      'text': _url,
      'citationUrls': <String>[]
    });
    expect(hasResponseLink(row.text, citationUrls: row.citationUrls), isFalse);
  });
  for (final url in [
    'https://example.org/',
    'https://example.org/a(b)',
    'https://example.org/a(b(c)d)e',
    'https://example.org/a%28b%29c',
    _url
  ]) {
    testWidgets('网址本身作为标题只显示一次并准确打开 $url', (tester) async {
      final source = '[$url]($url)';
      final opened = <String>[];
      await showAnswer(tester, source, open: opened.add, streaming: true);
      await showAnswer(tester, source, open: opened.add);
      expect(responsePlainText(source), url);
      expect(responsePlainText('[原文]($url)。'), '原文（$url）。');
      expect(responsePlainText('**原文：**$source'), '原文：$url');
      final link = find.text(url, findRichText: true);
      expect(link, findsOneWidget);
      await tester.tapAt(tester.getTopLeft(link) + const Offset(8, 10));
      expect(opened, [url]);
      await showAnswer(tester, '[来源]($url)。',
          open: opened.add, streaming: true);
      final title = find.text('来源。', findRichText: true);
      expect(title, findsOneWidget);
      await tester.tapAt(tester.getTopLeft(title) + const Offset(8, 10));
      expect(opened, [url, url]);
    });
  }
  test('裸网址遇到残缺括号不能打开前缀', () {
    expect(hasResponseLink('https://example.org/a(b'), isFalse);
    expect(hasResponseLink('https://example.org/a(b(c)d)e。'), isTrue);
  });
  for (final size in [
    const Size(1020, 844),
    const Size(788, 870),
    const Size(360, 844),
    const Size(418, 356)
  ]) {
    for (final sample in _samples) {
      for (final mode in ['逐字', '随机', '整块']) {
        testWidgets('A5 ${sample.name} · ${size.width} · $mode',
            (tester) async {
          tester.view.devicePixelRatio = 1;
          tester.view.physicalSize = size;
          addTearDown(tester.view.resetDevicePixelRatio);
          addTearDown(tester.view.resetPhysicalSize);
          for (final frame in _frames(sample.source, mode)) {
            await showAnswer(tester, frame, width: size.width, streaming: true);
            expect(tester.takeException(), isNull,
                reason: 'offset=${frame.length}');
            if (sample.columns > 0) {
              expect(_visible(tester), isNot(contains('---')),
                  reason: 'offset=${frame.length}');
            }
            expect(tester.getSize(find.byType(ResponseText)).width,
                lessThanOrEqualTo(size.width));
          }
          await showAnswer(tester, sample.source, width: size.width);
          final layout = _layout(tester);
          expect(responsePlainText(sample.source), sample.copy);
          expect(_visible(tester),
              sample.copy.replaceAll('（$_url）', '').replaceAll('\t', '\n'));
          if (sample.columns == 0) {
            expect(find.byType(Table), findsNothing);
          } else {
            final table = tester.widget<Table>(find.byType(Table));
            expect(table.children, hasLength(sample.rows));
            expect(table.children.map((r) => r.children.length),
                everyElement(sample.columns));
            final semantics = tester.getSemantics(find.byType(Table));
            expect(semantics.getSemanticsData().role, SemanticsRole.table);
            expect(
                _under(Semantics).evaluate().where((e) =>
                    (e.widget as Semantics).properties.role ==
                    SemanticsRole.columnHeader),
                hasLength(sample.columns));
            expect(_under(SelectionArea), findsOneWidget);
            final horizontal = tester
                .widgetList<SingleChildScrollView>(
                    _under(SingleChildScrollView))
                .where((w) => w.scrollDirection == Axis.horizontal);
            expect(horizontal.length,
                sample.columns > 2 && size.width <= 418 ? 1 : 0);
            if (horizontal.isEmpty) {
              expect(tester.getSize(find.byType(Table)).width,
                  lessThanOrEqualTo(size.width));
            }
          }
          // 同一正文直接首帧载入，不能借用当前流的游标或组件状态。
          await showAnswer(tester, sample.source,
              width: size.width, key: UniqueKey());
          expect(_layout(tester), layout);
          expect(tester.takeException(), isNull);
        });
      }
    }
  }

  testWidgets('流式中分隔行不可见，完整行先于终态出现，非表立即释放', (tester) async {
    const head = '| 名称 | 说明 |\n';
    const table = '${head}|---|---|\n| 甲 | 乙 |\n';
    await showAnswer(tester, '${head}|---|', streaming: true);
    expect(_visible(tester), isEmpty);
    await showAnswer(tester, '${table}| 丙', streaming: true);
    expect(tester.widget<Table>(find.byType(Table)).children, hasLength(2));
    expect(_visible(tester), '名称\n说明\n甲\n乙');
    await showAnswer(tester, '${table}| 丙');
    expect(_visible(tester), contains('丙'));
    expect(responsePlainText('${table}| 丙'), contains('丙'));
    await showAnswer(tester, '${head}普通', streaming: true);
    expect(_visible(tester), '${head}普通');
  });

  testWidgets('已有文字选区跨追加与结束保留，修订不能指向新内容', (tester) async {
    await showAnswer(tester, 'Alpha beta', streaming: true);
    TextEditingController controller() =>
        tester.widget<EditableText>(_under(EditableText)).controller;
    await tester.tap(_under(SelectableText));
    await tester.pump();
    const range = TextSelection(baseOffset: 1, extentOffset: 5);
    controller().selection = range;
    await tester.pump();
    await showAnswer(tester, 'Alpha beta gamma', streaming: true);
    expect(controller().selection, range);
    await showAnswer(tester, 'Alpha beta gamma\n第二行');
    expect(controller().selection, range);
    await showAnswer(tester, '另一题');
    expect(controller().selection.isCollapsed, isTrue);
  });

  testWidgets('表格链接只在完整后打开，旧地址和图片不得复活', (tester) async {
    const head = 'a|b\n---|---\n';
    final opened = <String>[];
    await showAnswer(tester, '${head}点击 | [来源]($_url)', open: opened.add);
    await tester.tapAt(tester.getTopLeft(find.text('来源', findRichText: true)) +
        const Offset(8, 12));
    expect(opened, [_url]);
    await showAnswer(tester, '${head}点击 | [来源](file:///a)', open: opened.add);
    expect(_visible(tester), contains('file:///a'));
    await tester.tap(find.textContaining('来源', findRichText: true).first);
    expect(opened, [_url]);
    await showAnswer(tester, '![网络]($_url)\n<img src="$_url">',
        open: opened.add);
    expect(find.byType(Image), findsNothing);
    expect(hasResponseLink('![网络]($_url)\n<img src="$_url">'), isFalse);
  });

  test('网页校验、失效标记、代码和表外多余列均不丢内容', () {
    for (final bad in [
      'javascript:alert(1)',
      'file:///etc/passwd',
      'data:text/html,1',
      'https://me@host.invalid',
      'https://example.org\\@host.invalid',
      '//example.org',
      'https://exa mple.org',
      'https://',
      'https://a\u0000b'
    ]) {
      expect(isWeb(bad), isFalse, reason: bad);
      expect(hasResponseLink('[来源]($bad)'), isFalse, reason: bad);
    }
    expect(hasResponseLink('受限\n~~~\n$_url\n~~~'), isFalse);
    expect(hasResponseLink('来源 $_url。'), isTrue);
    expect(responsePlainText('**[入口](https://exa', streaming: true), '入口');
    expect(responsePlainText('2**10 = 1024'), '2**10 = 1024');
    expect(responsePlainText('A|B\n-|-\nx|y|不能丢\n后文'), contains('x|y|不能丢\n后文'));
    expect(responsePlainText('前文\n```\n*未关闭\n尾部'), '前文\n*未关闭\n尾部');
  });

  for (final event in ['chatCancelled', 'chatFailed', 'chatResult']) {
    testWidgets('Entry 增量、空快照和修订后 $event 释放最后半行', (tester) async {
      final entry = Entry(Role.chat, 0, '', serial: 9, status: Status.writing);
      Future<void> send(Map<String, Object?> data) async {
        entry.update({'serial': 9, 'event': 'chatPreview', ...data});
        await showAnswer(tester, entry.text, streaming: entry.active);
      }

      await send({'text': '|原文|来源|\n|---|---|\n|甲|[原链接]($_url)|'});
      await send({'text': ''});
      expect(_visible(tester), isEmpty);
      for (final delta in ['|新文|结论|\n|---', '|---|\n', '|乙|不', '能删除']) {
        await send({'delta': delta});
      }
      expect(_visible(tester), isNot(contains('原文')));
      expect(_visible(tester), isNot(contains('---')));
      final source = entry.text;
      await send({'event': event, if (event == 'chatResult') 'text': source});
      await send({'delta': '迟到'});
      expect(entry.text, source);
      expect(_visible(tester), '新文\n结论\n乙\n不能删除');
      expect(responsePlainText(entry.text, streaming: entry.active),
          '新文\t结论\n乙\t不能删除');
    });
  }

  testWidgets('放大与回看中追加表格，既有行和已选内容不变', (tester) async {
    String? copied;
    final messenger = tester.binding.defaultBinaryMessenger;
    messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData')
        copied = (call.arguments as Map)['text'] as String;
      return null;
    });
    addTearDown(() =>
        messenger.setMockMethodCallHandler(SystemChannels.platform, null));
    const table = '名|值\n---|---\nAlice|12345\n';
    await showAnswer(tester, table, streaming: true, scale: 2);
    final region = tester
        .state<SelectionAreaState>(_under(SelectionArea))
        .selectableRegion;
    final row = tester.widget<Table>(find.byType(Table)).children.last;
    region.selectAll();
    await tester.pump();
    await showAnswer(tester, '${table}Bob|新值\n', streaming: true, scale: 2);
    expect(tester.widget<Table>(find.byType(Table)).children[1], same(row));
    expect(tester.getSize(find.byType(Table)).width, 360);
    region.contextMenuButtonItems
        .firstWhere((item) => item.type == ContextMenuButtonType.copy)
        .onPressed!();
    await tester.pump();
    expect(copied, contains('Alice'));
    expect(copied, isNot(contains('Bob')));
    await showAnswer(tester, _samples.first.source, scale: 2);
    final view = find.byType(SingleChildScrollView);
    await tester.drag(view, const Offset(0, -300));
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(find.byType(Table)).dy, lessThan(0));
    expect(tester.takeException(), isNull);
  });

  testWidgets('长答 4096 行稳定内容复用，追加和回看保留首尾', (tester) async {
    final prefix = List.generate(4096, (i) => '记录 $i 内容未变。\n').join();
    final clock = Stopwatch()..start();
    await showAnswer(tester, prefix, streaming: true);
    final initial = clock.elapsedMilliseconds;
    TextSpan firstSpan() => tester
        .widgetList<SelectableText>(_under(SelectableText))
        .first
        .textSpan!
        .children!
        .first as TextSpan;
    final first = firstSpan();
    final times = <int>[];
    var source = prefix;
    for (var i = 0; i < 20; i++) {
      source += '${i % 10}';
      clock.reset();
      await showAnswer(tester, source, streaming: true);
      times.add(clock.elapsedMicroseconds);
      expect(firstSpan(), same(first));
    }
    times.sort();
    debugPrint(
        'A5 4096 行 debug pump，首次 ${initial}ms，追加 n=20 p50=${times[9]}μs p95=${times[18]}μs');
    expect(_visible(tester), source);
    expect(tester.takeException(), isNull);
  });
}
