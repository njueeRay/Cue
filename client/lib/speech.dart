part of 'desk.dart';

// 现场与本机记录共用可信来源规则。旧记录缺少确认信息时不能用声道推断身份。
String _speechSource(String channel, String speaker,
    {required bool confirmed, required bool suspectedEcho}) {
  final source = const {
        'system': '系统声音',
        'mic': '麦克风',
        'typed': '补录',
      }[channel] ??
      '现场';
  if (suspectedEcho) return '$source · 可能是回声';
  return confirmed ? speakers[speaker] ?? source : source;
}

// 原话、阅读段落与提问范围分别由会话维护。展开只影响排版，选中不发命令。
extension _Speech on _FeedState {
  String _source(Entry e) => _speechSource(e.channel, e.speaker,
      confirmed: e.speakerConfirmed, suspectedEcho: e.suspectedEcho);

  String _clock(Duration elapsed) {
    String two(int n) => n.toString().padLeft(2, '0');
    return '${two(elapsed.inMinutes)}:${two(elapsed.inSeconds.remainder(60))}';
  }

  bool _marked(Entry e) {
    if (s.selectedSpeech.isNotEmpty) return s.selectedSpeech.contains(e);
    final answer = s.cue ?? s.latestAnswer;
    return answer != null &&
        answer.segment == e.segment &&
        answer.status != Status.withdrawn &&
        answer.sourceIds.contains(e.id);
  }

  Widget speech(List<Entry> group) {
    final first = group.first;
    final editable = s.canAsk && first.segment == s.segment;
    final many = group.length > 1;
    final elapsed = s.elapsedFor(first);
    final selected = s.selectedSpeech;
    final stamp = [
      if (elapsed != null) _clock(elapsed),
      if (group.any((e) => e.original.isNotEmpty)) '已更正',
    ].join(' · ');
    final source = _source(first);
    final icon = switch (first.channel) {
      'mic' => Icons.mic_none_rounded,
      'typed' => Icons.keyboard_outlined,
      _ => Icons.volume_up_outlined,
    };
    void toggle() {
      first.expanded = !first.expanded;
      desk._changed();
    }

    Widget edit(Entry part) => Tap('', () => desk.manual(part),
        hint: '更正文字和来源', icon: Icons.edit_outlined, small: true);
    Widget pick(Entry part) {
      final extend = selected.isNotEmpty && !selected.contains(part);
      final picked = selected.contains(part);
      return Tap(
          picked
              ? '已选'
              : extend
                  ? '选到此句'
                  : '选取',
          picked
              ? s.clearSelection
              : () => s.selectSpeech(part, extend: extend),
          hint: picked
              ? '取消选择'
              : extend
                  ? '扩选连续原话'
                  : '选择这句原话',
          color: picked ? rust : soft,
          small: true);
    }

    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(icon, size: 15, color: soft),
        const SizedBox(width: 6),
        Expanded(
            child: Row(children: [
          Flexible(
              child: Text(source,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style:
                      label.copyWith(color: first.suspectedEcho ? rust : ink))),
          if (stamp.isNotEmpty) ...[
            const SizedBox(width: 9),
            Flexible(
                child: Text(stamp,
                    style: note, maxLines: 1, overflow: TextOverflow.ellipsis)),
          ],
        ])),
        if (editable) ...[
          if (!many) pick(first),
          if (selected.isEmpty)
            Tap(many ? '回答这段' : '回答',
                () => s.askRange(first, group.last, visible: group),
                small: true, hint: many ? '回答整段原话' : '回答这句原话'),
          if (!many) edit(first),
        ],
      ]),
      const SizedBox(height: 3),
      if (many && first.expanded)
        for (final part in group)
          Container(
              key: ObjectKey(part),
              padding: const EdgeInsets.only(left: 12, top: 6),
              decoration: BoxDecoration(
                  border: Border(
                      left: BorderSide(
                          color: _marked(part) ? rust : edge, width: 2))),
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    SelectableText(part.text,
                        style: _marked(part) ? spoken.merge(chosen) : spoken),
                    if (editable)
                      Wrap(
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            pick(part),
                            if (selected.isEmpty)
                              Tap('只答这句', () => s.askRange(part, part),
                                  small: true),
                            if (part != first)
                              Tap('从这里分段', () => s.splitBefore(part),
                                  small: true),
                            edit(part),
                          ]),
                  ]))
      else if (many)
        SelectableText.rich(
            TextSpan(children: [
              for (final part in group) ...[
                if (part != first) const TextSpan(text: ' '),
                TextSpan(text: part.text, style: _marked(part) ? chosen : null),
              ]
            ]),
            style: spoken)
      else
        SelectableText(first.text,
            style: _marked(first) ? spoken.merge(chosen) : spoken),
      if (many || s.canMerge(first))
        Wrap(children: [
          if (many)
            Tap(first.expanded ? '收起原话' : '查看 ${group.length} 段原话', toggle,
                small: true,
                icon: first.expanded
                    ? Icons.keyboard_arrow_down
                    : Icons.keyboard_arrow_right),
          if (s.canMerge(first))
            Tap('并入上段', () => s.mergeBefore(first), small: true),
        ]),
    ]);
  }

  // 固定在正文与编辑器之间。短窗也不把停止操作放入滚动区域。
  Widget liveBar() {
    final cue = s.cue;
    final candidate = s.candidate;
    final selection = s.selectedSpeech;
    final preview = candidate ?? incomingSpeech;
    Widget summary;
    if (selection.isNotEmpty) {
      summary = Tap('已选 ${selection.length} 句 · ${selection.first.text}',
          () => go(selection.first),
          small: true, hint: '查看所选原话');
    } else if (preview != null) {
      summary = Tap('${_source(preview)} · ${preview.text}', () => go(preview),
          small: true, color: ink, hint: '查看原话');
    } else if (cue != null) {
      final quote = s.quoteFor(cue);
      summary = Tap(quote.isEmpty ? '查看当前回答' : '在答 · $quote', () => go(cue),
          small: true, hint: '回到当前回答');
    } else {
      final old = previous;
      if (old == null || old.text.isEmpty || old.status == Status.withdrawn) {
        return const SizedBox.shrink();
      }
      summary = InkWell(
          onTap: () => go(old),
          child: Row(children: [
            Text('上一条建议',
                style: note.copyWith(color: rust, fontWeight: FontWeight.w600)),
            const SizedBox(width: 7),
            Expanded(
                child: Text(
                    responsePlainText(old.text.split('\n').first,
                        streaming: old.active),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: note)),
            const Icon(Icons.keyboard_arrow_up, size: 15, color: soft),
          ]));
    }
    return TextFieldTapRegion(
        child: Container(
            constraints: const BoxConstraints(
                maxWidth: conversationWidth - 30, minHeight: 30),
            padding: EdgeInsets.symmetric(
                horizontal: desk.narrow ? 10 : 14,
                vertical: desk.short ? 1 : 6),
            decoration: const BoxDecoration(
                border: Border(top: BorderSide(color: line))),
            child: Row(children: [
              Expanded(
                  child:
                      Align(alignment: Alignment.centerLeft, child: summary)),
              if (selection.isNotEmpty) ...[
                Tap('', s.clearSelection,
                    hint: '取消选择原话', icon: Icons.close, small: true),
                Tap(cue == null ? '回答所选' : '改答所选',
                    s.canAsk ? () => s.ask() : null,
                    small: true, color: rust),
              ] else if (candidate != null)
                Tap(cue == null ? '回答这题' : '改答这题',
                    s.canAsk ? () => s.ask('cue', candidate.id) : null,
                    small: true, color: rust),
              if (cue != null)
                Tap(cue.stopping ? '停止中' : '停止回答',
                    cue.stopping ? null : () => s.cancel('cue', cue),
                    icon: desk.tight ? null : Icons.stop_rounded,
                    small: true,
                    color: rust),
            ])));
  }
}
