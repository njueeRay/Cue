import 'dart:ui' show SemanticsRole;

import 'package:flutter/foundation.dart' show setEquals;
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:markdown/markdown.dart' as md;

import 'style.dart';

part 'response_markdown.dart';

bool isWeb(String value) {
  if (_unsafeUrl.hasMatch(value)) return false;
  final uri = Uri.tryParse(value);
  return uri != null &&
      {'http', 'https'}.contains(uri.scheme) &&
      uri.host.isNotEmpty &&
      uri.userInfo.isEmpty;
}

final _unsafeUrl = RegExp(r'[\s\\<>\x00-\x1f]');
const _bodyStyle = TextStyle(color: ink, fontSize: 16, height: 1.6);
const _codeStyle =
    TextStyle(fontFamily: 'monospace', backgroundColor: wash, fontSize: 14);
const _linkStyle = TextStyle(
    color: link, decoration: TextDecoration.underline, decorationColor: link);

bool hasResponseLink(String text, {Set<String>? citationUrls}) =>
    text.contains(RegExp('https?://', caseSensitive: false)) &&
    (_Reply(citationUrls: citationUrls)..update(text, streaming: false))
        .hasLink;

/// 整段复制沿用正文排版，附上链接目标，表格按行、制表符分列。
String responsePlainText(String text,
    {bool streaming = false, Set<String>? citationUrls}) {
  final reply = _Reply(copy: true, citationUrls: citationUrls)
    ..update(text, streaming: streaming);
  return reply.rows
      .map((row) => row.cells.map((cell) => cell.toPlainText()).join('\t'))
      .join('\n');
}

/// text 是会话持有的完整快照。完成、取消或失败时传 streaming: false。
class ResponseText extends StatefulWidget {
  const ResponseText(this.text, this.open,
      {super.key,
      required this.live,
      this.streaming = false,
      this.citationUrls});
  final String text;
  final Set<String>? citationUrls;
  final ValueChanged<String> open;
  final bool live, streaming;

  @override
  State<ResponseText> createState() => _ResponseTextState();
}

class _ResponseTextState extends State<ResponseText> {
  late _Reply _reply;
  late Widget _body;
  // 4096 行调试基线整段排版的追加 P95 超过 200ms。流式每块 128 行，
  // 限制每次重排；终态合回连续文本，已有选区在失焦后才合并。
  static const _linesPerBlock = 128;
  final _completed = <Widget>[];
  int _nextRow = 0;
  final _reading = FocusNode(canRequestFocus: false, skipTraversal: true);

  @override
  void initState() {
    super.initState();
    _reset();
  }

  void _reset() {
    _completed.clear();
    _nextRow = 0;
    _reply = _Reply(
        live: widget.live,
        citationUrls: widget.citationUrls,
        open: (url) => widget.open(url));
    _update(reset: true);
  }

  @override
  void didUpdateWidget(ResponseText oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!setEquals(widget.citationUrls, oldWidget.citationUrls)) {
      _reply.dispose();
      _reset();
      return;
    }
    if (widget.live == oldWidget.live &&
        widget.streaming == oldWidget.streaming &&
        widget.text == oldWidget.text) return;
    if (oldWidget.streaming &&
        widget.live == oldWidget.live &&
        widget.text.startsWith(oldWidget.text)) {
      _update();
    } else {
      _reply.dispose();
      _reset();
    }
  }

  @override
  void dispose() {
    _reply.dispose();
    _reading.dispose();
    super.dispose();
  }

  void _update({bool reset = false}) {
    final before = _reply.rows.lastOrNull;
    _reply.update(widget.text, streaming: widget.streaming);
    // 未收到完整的下一行，无需重建已显示的表格。
    if (!reset &&
        widget.streaming &&
        identical(before, _reply.rows.lastOrNull)) {
      return;
    }
    _layout();
  }

  void _layout() {
    final split =
        widget.streaming || (_completed.isNotEmpty && _reading.hasFocus);
    if (!split) {
      _completed.clear();
      _nextRow = 0;
    }
    final rows = _reply.rows;
    final children = [..._completed];
    for (var start = _nextRow; start < rows.length;) {
      var end = start + 1;
      final isTable = rows[start].alignment != null;
      while (end < rows.length &&
          !rows[end].header &&
          (rows[end].alignment != null) == isTable &&
          (isTable || !split || end - start < _linesPerBlock)) {
        end++;
      }
      if (isTable) {
        children.add(_ResponseTable([
          for (var i = start; i < end; i++) rows[i].tableRow,
        ]));
      } else {
        children.add(_Prose(TextSpan(children: [
          for (var i = start; i < end; i++) ...[
            if (i > start) const TextSpan(text: '\n'),
            rows[i].cells.single,
          ],
        ])));
      }
      if (split &&
          (end < _reply._stableRows ||
              (!isTable &&
                  end == _reply._stableRows &&
                  end - start == _linesPerBlock))) {
        _completed.add(children.last);
        _nextRow = end;
      }
      start = end;
    }
    _body = Column(
        crossAxisAlignment: CrossAxisAlignment.stretch, children: children);
  }

  @override
  Widget build(BuildContext context) => Focus(
        focusNode: _reading,
        onFocusChange: (focused) {
          if (!focused && !widget.streaming && _completed.isNotEmpty) {
            setState(_layout);
          }
        },
        child: _body,
      );
}

/// SelectableText 在 textSpan 变化时重建控制器。只在选区之前的文字
/// 完全没变、焦点仍在且未发生新选择时，恢复同一段的选区。
class _Prose extends StatefulWidget {
  const _Prose(this.span);
  final TextSpan span;
  @override
  State<_Prose> createState() => _ProseState();
}

class _ProseState extends State<_Prose> {
  final _focus = FocusNode();

  TextEditingController? get _controller => _focus.context
      ?.findAncestorStateOfType<EditableTextState>()
      ?.widget
      .controller;

  @override
  void didUpdateWidget(_Prose oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!_focus.hasFocus || oldWidget.span == widget.span) return;
    final selection = _controller?.selection;
    if (selection == null || !selection.isValid || selection.isCollapsed)
      return;
    final prefix = oldWidget.span.toPlainText().substring(0, selection.end);
    if (!widget.span.toPlainText().startsWith(prefix)) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_focus.hasFocus) return;
      final controller = _controller;
      if (controller != null &&
          !controller.selection.isValid &&
          controller.text.startsWith(prefix)) {
        controller.selection = selection;
      }
    });
  }

  @override
  void dispose() {
    _focus.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) =>
      SelectableText.rich(widget.span, focusNode: _focus, style: _bodyStyle);
}

TableRow _buildRow(_Row row) => TableRow(
        decoration: row.header ? const BoxDecoration(color: wash) : null,
        children: [
          for (final (i, cell) in row.cells.indexed)
            Semantics(
              role:
                  row.header ? SemanticsRole.columnHeader : SemanticsRole.cell,
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
                child: Text.rich(cell,
                    style: row.header
                        ? _bodyStyle.copyWith(fontWeight: FontWeight.w700)
                        : _bodyStyle,
                    textAlign: row.alignment![i]),
              ),
            ),
        ]);

class _ResponseTable extends StatelessWidget {
  const _ResponseTable(this.rows);
  final List<TableRow> rows;

  @override
  Widget build(BuildContext context) => SelectionArea(
        child: LayoutBuilder(builder: (context, constraints) {
          final table =
              Table(border: TableBorder.all(color: edge), children: rows);
          final columns = rows.first.children.length;
          // 两列在窄窗内自然折行。更多列每列至少容纳六个正文汉字和左右内边距。
          final minWidth = columns *
              (MediaQuery.textScalerOf(context).scale(_bodyStyle.fontSize!) *
                      6 +
                  16);
          if (columns <= 2 || minWidth <= constraints.maxWidth) return table;
          return SingleChildScrollView(
            primary: false,
            scrollDirection: Axis.horizontal,
            child: SizedBox(width: minWidth, child: table),
          );
        }),
      );
}
