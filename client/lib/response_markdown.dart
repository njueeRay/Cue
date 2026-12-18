part of 'response.dart';

final _inlineMarker = RegExp(r'[\x60\\*_~\[<]|https?://');
// 仅用于检索引用的标题投影。目标本身仍按工具记录精确比较。
final _addressInTitle =
    RegExp(r'https?://|[a-z0-9]\.[a-z]{2,}(?![a-z0-9-])', caseSensitive: false);
final _heading = RegExp(r'^#{1,6}\s+');
final _bullet = RegExp(r'^(\s*)[-*+]\s+');
final _dividerPrefix = RegExp(r'^[ \t:|-]*$');
final _openLink = RegExp(r'\[([^\[\]\n]+)\]\([^\s)]*$');
final _pendingStrong = RegExp(r'(^|[^\d\\])\*\*(?=\S|$)');
final _fenced = const md.FencedCodeBlockSyntax().pattern;
final _indented = const md.CodeBlockSyntax().pattern;
final _code = md.CodeSyntax().pattern;
final _pipe = RegExp(r'\\.|\|');

/// 保留原目标，在 URL 编码、转义等可能改变安全判断的转换之前校验。
class _LinkSyntax extends md.LinkSyntax {
  @override
  md.Node createNode(String destination, String? title,
          {required List<md.Node> Function() getChildren}) =>
      md.Element('a', getChildren(), {'href': destination});
}

/// 沿用 Cue 的网页和中文标点边界。不把残缺链接的目标另识别为裸网址。
class _WebSyntax extends md.InlineSyntax {
  _WebSyntax()
      : super(
            r'(?<!\]\()(?<![\w:/@=\\])https?://[^\s<>\]，。；！？、（）【】「」“”‘’"*\x60]+',
            startCharacter: 0x68);
  static final _trailing = RegExp(r'[.,;:!?]+$');

  @override
  bool onMatch(md.InlineParser parser, Match match) {
    final raw = match[0]!;
    var depth = 0;
    var stop = raw.length;
    for (var i = 0; i < raw.length; i++) {
      if (raw[i] == '(') depth++;
      if (raw[i] == ')') {
        if (depth == 0) {
          stop = i;
          break;
        }
        depth--;
      }
    }
    if (depth > 0) {
      parser.addNode(md.Text(raw));
      return true;
    }
    final url = raw.substring(0, stop).replaceFirst(_trailing, '');
    parser.addNode(md.Element.text('web', url));
    if (url.length != raw.length)
      parser.addNode(md.Text(raw.substring(url.length)));
    return true;
  }
}

// 只启用可投影成文本的行内语法。HTML 标签和图片没有资源加载路径。
final _markdown = md.Document(
    encodeHtml: false,
    withDefaultInlineSyntaxes: false,
    inlineSyntaxes: [
      md.CodeSyntax(),
      md.EscapeSyntax(),
      md.InlineHtmlSyntax(),
      _LinkSyntax(),
      md.ImageSyntax(),
      _WebSyntax(),
      md.TextSyntax(r'(?<=\d)\*\*(?=\d)'),
      md.EmphasisSyntax.asterisk(),
      md.EmphasisSyntax.underscore(),
      md.StrikethroughSyntax(),
    ]);

/// 代码片段内的管道符不能改变列数。GFM 对已转义的竖线会先解转义。
String _protectCode(String line) => line.contains('`')
    ? line.replaceAllMapped(
        _code,
        (m) =>
            m[0]!.replaceAllMapped(_pipe, (p) => p[0] == '|' ? r'\|' : p[0]!))
    : line;

bool _hasPipe(String line) => _pipe.allMatches(line).any((m) => m[0] == '|');

/// 每行单独与同一分隔行匹配。用 GFM 的表头校验，避免正文列超宽时
/// 标准解析器静默丢掉多出的单元格。错列退回原行，不截字。
List<md.Element>? _cells(String line, md.Line divider) {
  const syntax = md.TableSyntax();
  final parser = md.BlockParser([md.Line(line), divider], _markdown);
  if (!syntax.canParse(parser)) return null;
  final table = syntax.parse(parser) as md.Element?;
  if (table == null) return null;
  final head = table.children!.single as md.Element;
  final row = head.children!.single as md.Element;
  return row.children!.cast<md.Element>();
}

class _Row {
  _Row(this.cells, {this.header = false, this.alignment});
  final List<TextSpan> cells;
  final bool header;
  final List<TextAlign>? alignment;
  late final TableRow tableRow = _buildRow(this);
}

/// 一条回复的解析游标。只提交换行已到、类型已确定的行。末行预览和
/// 待确认的表头从 cursor 再读，替换快照时由组件销毁整个旧游标。
class _Reply {
  _Reply({this.open, this.live = false, this.copy = false, this.citationUrls});
  final Set<String>? citationUrls;
  final ValueChanged<String>? open;
  final bool live, copy;
  final rows = <_Row>[];
  final _links = <TapGestureRecognizer>[];
  int _cursor = 0, _stableRows = 0, _stableLinks = 0;
  String? _fence;
  md.Line? _divider;
  bool hasLink = false;

  void _release(int keep) {
    while (_links.length > keep) {
      _links.removeLast().dispose();
    }
  }

  void dispose() => _release(0);

  void update(String text, {required bool streaming}) {
    rows.length = _stableRows;
    _release(_stableLinks);
    while (_cursor <= text.length) {
      final end = text.indexOf('\n', _cursor);
      final tail = end == -1 && streaming;
      final next = _consume(text, end, streaming: streaming, tail: tail);
      if (tail || next == null) break;
      _cursor = next;
      _stableRows = rows.length;
      _stableLinks = _links.length;
    }
  }

  // 返回下一行的原文偏移。null 表示还要等下一帧才能确认这一行。
  int? _consume(String text, int end,
      {required bool streaming, required bool tail}) {
    final line = _line(text, _cursor, end);
    final next = end < 0 ? text.length + 1 : end + 1;
    final fence = _fenced.firstMatch(line);
    final marker = fence?.namedGroup('backtick') ?? fence?.namedGroup('tilde');
    if (_fence != null) {
      if (marker != null &&
          marker.startsWith(_fence!) &&
          line.trim() == marker) {
        if (!tail) _fence = null;
      } else {
        _literal(line);
      }
      return next;
    }
    if (marker != null) {
      if (tail) return null;
      _divider = null;
      if (end < 0) {
        _literal(line);
      } else {
        _fence = marker;
      }
      return next;
    }
    if (_indented.hasMatch(line)) {
      if (!tail) _divider = null;
      _literal(line);
      return next;
    }

    final protected = line.contains('|') ? _protectCode(line) : line;
    final candidate = protected.contains('|') && _hasPipe(protected);
    if (candidate &&
        _divider != null &&
        (!tail || line.trimRight().endsWith('|'))) {
      final cells = _cells(protected, _divider!);
      if (cells != null) {
        _tableRow(cells, header: false);
        return next;
      }
    }
    // 不把半行数据（包括最初一个竖线）或待定表头作为普通文字闪现。
    if (tail && (candidate || (_divider != null && line.isEmpty))) return null;
    if (candidate && end >= 0) {
      final nextEnd = text.indexOf('\n', next);
      final separator = _line(text, next, nextEnd);
      if (streaming && nextEnd < 0 && _dividerPrefix.hasMatch(separator)) {
        return null;
      }
      final divider = md.Line(separator);
      final head = _cells(protected, divider);
      if (head != null) {
        _divider = divider;
        _tableRow(head, header: true);
        return nextEnd < 0 ? text.length + 1 : nextEnd + 1;
      }
    }
    if (!tail) _divider = null;
    _paragraph(line, tail);
    return next;
  }

  static String _line(String text, int start, int end) {
    final stop = end < 0 ? text.length : end;
    return text.substring(
        start, stop > start && text[stop - 1] == '\r' ? stop - 1 : stop);
  }

  void _literal(String line) =>
      rows.add(_Row([TextSpan(text: line, style: _codeStyle)]));

  void _tableRow(List<md.Element> cells, {required bool header}) {
    rows.add(_Row([for (final cell in cells) _inline(cell.textContent)],
        header: header,
        alignment: [
          for (final cell in cells)
            switch (cell.attributes['align']) {
              'right' => TextAlign.right,
              'center' => TextAlign.center,
              _ => TextAlign.left,
            }
        ]));
  }

  void _paragraph(String line, bool tail) {
    final heading = _heading.hasMatch(line);
    var value = line
        .trimRight()
        .replaceFirst(_heading, '')
        .replaceFirstMapped(_bullet, (m) => '${m[1]}•  ');
    if (tail) {
      value = value.replaceFirstMapped(_openLink, (m) => m[1]!);
      if (value.endsWith('*') &&
          !value.endsWith('**') &&
          !value.endsWith(r'\*')) {
        value = value.substring(0, value.length - 1);
      }
      if (_pendingStrong.allMatches(value).length.isOdd) {
        value = value.replaceFirstMapped(_pendingStrong, (m) => m[1]!);
      }
    }
    final style = heading
        ? const TextStyle(fontWeight: FontWeight.w700, fontSize: 17)
        : rows.isEmpty && live && line.length <= 100
            ? const TextStyle(fontWeight: FontWeight.w600)
            : null;
    rows.add(_Row([_inline(value, style: style, tail: tail)]));
  }

  TextSpan _inline(String value, {TextStyle? style, bool tail = false}) {
    if (!_inlineMarker.hasMatch(value))
      return TextSpan(text: value, style: style);

    TextSpan span(md.Node node) {
      if (node is! md.Element) return TextSpan(text: node.textContent);
      final tag = node.tag;
      if (tag == 'code')
        return TextSpan(text: node.textContent, style: _codeStyle);
      if (tag == 'img') {
        return TextSpan(
            text: '![${node.attributes['alt']}](${node.attributes['src']})');
      }
      if (tag == 'a' || tag == 'web') {
        final label = node.textContent;
        final url = node.attributes['href'] ?? label;
        // GFM 的最终解析结果才是真实点击目标。引用与复制共用此处的核对结果。
        final addressTitle =
            citationUrls != null && _addressInTitle.hasMatch(label);
        if (citationUrls != null && !citationUrls!.contains(url)) {
          return TextSpan(text: addressTitle ? '来源待核' : '$label（来源待核）');
        }
        final name = addressTitle ? url : label;
        if (!isWeb(url) ||
            name.isEmpty ||
            (tail && tag == 'web' && value.endsWith(url))) {
          return TextSpan(text: tag == 'web' ? name : '[$name]($url)');
        }
        hasLink = true;
        TapGestureRecognizer? tap;
        if (open != null) {
          tap = TapGestureRecognizer()..onTap = () => open!(url);
          _links.add(tap);
        }
        return TextSpan(
            text: copy && name != url ? '$name（$url）' : name,
            style: _linkStyle,
            recognizer: tap,
            mouseCursor: SystemMouseCursors.click);
      }
      return TextSpan(
          style: switch (tag) {
            'strong' => const TextStyle(fontWeight: FontWeight.w700),
            'em' => const TextStyle(fontStyle: FontStyle.italic),
            'del' => const TextStyle(decoration: TextDecoration.lineThrough),
            _ => null,
          },
          children: node.children?.map(span).toList());
    }

    return TextSpan(
        style: style,
        children: _markdown.parseInline(value).map(span).toList());
  }
}
