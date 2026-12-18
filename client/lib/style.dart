import 'package:flutter/material.dart';

const ink = Color(0xff262521),
    soft = Color(0xff67645d),
    highlight = Color(0xfffcf1e9),
    paper = Color(0xfffffefa),
    wash = Color(0xfff2f1ec),
    line = Color(0xffe9e7e1),
    edge = Color(0xffdcd7cc),
    rust = Color(0xffab4427),
    green = Color(0xff2b705b),
    link = Color(0xff2b6383);
// 两种窗口共用正文列，输入框向两侧略微延伸。
const conversationWidth = 758.0;
const wordmark = TextStyle(
    fontFamily: 'Georgia',
    fontSize: 26,
    letterSpacing: -1,
    fontWeight: FontWeight.w700,
    color: ink);
const spoken = TextStyle(color: ink, fontSize: 16, height: 1.7);
const chosen = TextStyle(
    backgroundColor: highlight,
    decoration: TextDecoration.underline,
    decorationColor: rust);
const note = TextStyle(fontSize: 12, color: soft, height: 1.45);
const label = TextStyle(fontSize: 13, color: ink, fontWeight: FontWeight.w600);

class Wave extends StatelessWidget {
  const Wave({super.key, this.size = 18, this.color = rust});
  final double size;
  final Color color;
  @override
  Widget build(BuildContext context) => ExcludeSemantics(
          child: SizedBox.square(
        dimension: size,
        child:
            Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
          for (final h in [.22, .60, 1.0, .52, .26])
            Container(
                width: 1.8,
                height: size * h,
                decoration: BoxDecoration(
                    color: color, borderRadius: BorderRadius.circular(2)))
        ]),
      ));
}

class Tap extends StatelessWidget {
  const Tap(this.name, this.run,
      {super.key,
      this.icon,
      this.hint,
      this.color = soft,
      this.filled = false,
      this.small = false,
      this.shorter = const [],
      this.trailing,
      this.leading});
  final String name;
  final List<String> shorter;
  final VoidCallback? run;
  final IconData? icon;
  final Color color;
  final bool filled, small;
  final String? hint;
  final Widget? trailing, leading;

  Widget _label(Color fg) {
    final style = TextStyle(
        color: fg,
        fontSize: small ? 12 : 13,
        fontWeight:
            filled || color != soft ? FontWeight.w600 : FontWeight.w400);
    Widget text(String value) =>
        Text(value, overflow: TextOverflow.ellipsis, maxLines: 1, style: style);
    if (shorter.isEmpty) return text(name);
    // 父行先排好固定操作与图标，再按真实字号逐级省去次要信息。
    return LayoutBuilder(builder: (context, space) {
      final painter = TextPainter(
          maxLines: 1,
          textDirection: Directionality.of(context),
          textScaler: MediaQuery.textScalerOf(context));
      final font = DefaultTextStyle.of(context).style.merge(style);
      try {
        for (final value in [name, ...shorter]) {
          painter.text = TextSpan(text: value, style: font);
          painter.layout();
          if (painter.width.ceil() <= space.maxWidth) return text(value);
        }
        return const SizedBox.shrink();
      } finally {
        painter.dispose();
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final fg = run == null
        ? soft
        : filled
            ? Colors.white
            : color;
    final radius = BorderRadius.circular(filled ? 12 : 8);
    Widget body = Material(
        color: filled ? (run == null ? line : rust) : Colors.transparent,
        borderRadius: radius,
        child: InkWell(
            onTap: run,
            borderRadius: radius,
            hoverColor: ink.withValues(alpha: .06),
            child: Container(
                constraints: BoxConstraints(
                    minHeight: small
                        ? 24
                        : filled
                            ? 34
                            : 30,
                    minWidth: name.isEmpty ? 28 : 0),
                padding: EdgeInsets.symmetric(
                    horizontal: filled
                        ? 12
                        : small
                            ? 4
                            : 6,
                    vertical: 2),
                child: Row(
                    mainAxisSize: MainAxisSize.min,
                    mainAxisAlignment: MainAxisAlignment.center,
                    children: [
                      if (leading != null)
                        leading!
                      else if (icon != null)
                        Icon(icon,
                            color: fg,
                            size: name.isEmpty
                                ? 18
                                : small
                                    ? 14
                                    : 16),
                      if ((leading != null || icon != null) && name.isNotEmpty)
                        const SizedBox(width: 5),
                      if (name.isNotEmpty) Flexible(child: _label(fg)),
                      if (trailing != null) ...[
                        const SizedBox(width: 4),
                        trailing!
                      ],
                    ]))));
    if (hint != null) {
      body = Tooltip(message: hint!, child: body);
    }
    return body;
  }
}

class Choice extends StatelessWidget {
  const Choice(this.title, this.value, this.options, this.change, {super.key});
  final String title, value;
  final Map<String, String> options;
  final ValueChanged<String>? change;
  @override
  Widget build(BuildContext context) =>
      Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(title, style: label),
        const SizedBox(height: 5),
        Container(
            height: 38,
            decoration: BoxDecoration(
                border: Border.all(color: edge),
                color: change == null ? wash : Colors.white,
                borderRadius: BorderRadius.circular(9)),
            padding: const EdgeInsets.symmetric(horizontal: 10),
            child: DropdownButtonHideUnderline(
                child: DropdownButton<String>(
              isExpanded: true,
              value: options.containsKey(value) ? value : null,
              borderRadius: BorderRadius.circular(12),
              style: const TextStyle(fontSize: 14, color: ink),
              dropdownColor: paper,
              icon: const Icon(Icons.keyboard_arrow_down_rounded, size: 16),
              items: [
                for (final e in options.entries)
                  DropdownMenuItem(
                      value: e.key,
                      child: Text(e.value,
                          maxLines: 1, overflow: TextOverflow.ellipsis))
              ],
              onChanged: change == null
                  ? null
                  : (v) {
                      if (v != null) change!(v);
                    },
            ))),
        const SizedBox(height: 12),
      ]);
}

InputDecoration field(String hint) => InputDecoration(
      hintText: hint,
      hintStyle: note.copyWith(fontSize: 13),
      filled: true,
      fillColor: Colors.white,
      contentPadding: const EdgeInsets.all(10),
      isDense: true,
      enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(9),
          borderSide: const BorderSide(color: edge)),
      focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(9),
          borderSide: const BorderSide(color: rust)),
    );
