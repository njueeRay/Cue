part of 'desk.dart';

class _Feed extends StatefulWidget {
  const _Feed({super.key, required this.desk});
  final _Desk desk;
  @override
  State<_Feed> createState() => _FeedState();
}

class _FeedState extends State<_Feed> {
  _Desk get desk => widget.desk;
  CueSession get s => desk.s;
  final scroll = ScrollController();
  final viewport = GlobalKey();
  bool follow = true, scheduled = false;
  Entry? previous, target, expandedAt, followLongAnswer;
  int attempts = 0;
  double? anchorY;
  double priorHeight = 0;
  Entry? anchor;
  // 一次布局只取一次投影。回答直接以 Entry 作 key，等尾音切到定稿也不换行。
  List<List<Entry>> rows = const [];
  Entry? followingDuring, lastCue;
  bool browsing = false;
  Entry? get active => s.cue ?? s.chat;
  // 停听/重开写入的分隔行和新原话一样，不能推动仍在阅读的回答。
  bool get keepAnswer =>
      active != null &&
      followingDuring != active &&
      (s.entries.lastOrNull?.role == Role.speech ||
          s.cue != null && s.entries.lastOrNull?.role == Role.marker);
  Entry? get incomingSpeech =>
      keepAnswer && s.entries.lastOrNull?.role == Role.speech
          ? s.entries.last
          : null;
  int indexOf(Entry e) => rows.indexWhere((row) => row.first == e);
  double targetOffset = 0;
  @override
  void dispose() {
    scroll.dispose();
    super.dispose();
  }

  RenderBox? box(Entry e) {
    final render = GlobalObjectKey(e).currentContext?.findRenderObject();
    return render is RenderBox && render.attached && render.hasSize
        ? render
        : null;
  }

  double? top(Entry e) {
    final parent = viewport.currentContext?.findRenderObject();
    final child = box(e);
    if (parent == null || child == null) return null;
    return child.localToGlobal(Offset.zero, ancestor: parent).dy;
  }

  void bottom() {
    browsing = false;
    follow = true;
    followLongAnswer = s.entries.lastOrNull;
    followingDuring = active;
    expandedAt = target = anchor = null;
    if (scroll.hasClients) scroll.jumpTo(scroll.position.maxScrollExtent);
    schedule();
  }

  void go(Entry e, {bool activity = false, double? offset}) {
    browsing = true;
    expandedAt = activity ? e : null;
    follow = false;
    anchor = null;
    target = s.headOf(e);
    targetOffset = offset ?? (desk.short ? 3 : 9);
    attempts = 0;
    schedule();
  }

  void schedule() {
    if (scheduled) return;
    scheduled = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      scheduled = false;
      if (!mounted || !scroll.hasClients) return;
      final p = scroll.position;
      final lastRow = rows.lastOrNull?.first;
      if (target != null && !s.entries.contains(target)) target = null;
      if (keepAnswer && follow) follow = false;
      final hasContent = lastRow != null &&
          (lastRow.text.isNotEmpty || lastRow.searchPlan != null);
      if (lastRow != followLongAnswer || !hasContent) {
        followLongAnswer = null;
      }
      // 第一次超出一屏时停在答案开头。主动回到底部后，本条继续跟随。
      if (follow &&
          hasContent &&
          lastRow.answer &&
          followLongAnswer != lastRow &&
          !lastRow.expanded &&
          p.viewportDimension > 0 &&
          (box(lastRow)?.size.height ?? 0) > p.viewportDimension + 2) {
        go(lastRow);
        browsing = false;
      }
      final desired = target;
      if (desired != null) {
        final y = top(desired);
        if (y != null) {
          final destination =
              (p.pixels + y - targetOffset).clamp(0.0, p.maxScrollExtent);
          if ((destination - p.pixels).abs() > .5 && attempts++ < 15) {
            p.jumpTo(destination);
            schedule();
            return;
          }
          target = null;
          follow = expandedAt == null && p.extentAfter <= 2;
        } else if (attempts++ < 15) {
          // 未构建的长记录先估算，再用已渲染行与目标的距离收敛。
          final index = indexOf(desired);
          final mounted = rows.indexWhere((row) => box(row.first) != null);
          final estimate = mounted < 0
              ? index * p.maxScrollExtent / rows.length
              : p.pixels +
                  (index - mounted) * p.maxScrollExtent / rows.length +
                  (top(rows[mounted].first) ?? 0);
          p.jumpTo(estimate.clamp(0.0, p.maxScrollExtent));
          schedule();
          return;
        } else {
          target = null;
        }
      } else if (follow && p.extentAfter > .5) {
        p.jumpTo(p.maxScrollExtent);
        schedule();
        return;
      } else if (!follow && anchor != null && anchorY != null) {
        final entry = s.headOf(anchor!);
        final y = top(entry);
        if (y == null && s.entries.contains(entry)) {
          // 大幅重排使锚点离开懒加载区时，复用回跳定位。
          go(entry, offset: anchorY);
          return;
        }
        // 宽窗中的回答可能始于半屏以下。缩窗后优先显示其开头，
        // 已经滚入正文时仍按原来相对段首的像素偏移恢复。
        if (entry.answer &&
            p.viewportDimension < priorHeight &&
            anchorY! > 0 &&
            y != null &&
            anchorY! + box(entry)!.size.height > p.viewportDimension) {
          anchorY = 0;
        }
        final dy = (y ?? anchorY!) - anchorY!;
        if (dy.abs() > .5) {
          p.jumpTo((p.pixels + dy).clamp(0.0, p.maxScrollExtent));
        }
      }
      if (expandedAt != null &&
          (!expandedAt!.expanded || expandedAt!.status == Status.withdrawn))
        expandedAt = null;
      if (rows.isEmpty) follow = true;
      if (!follow &&
          !keepAnswer &&
          expandedAt == null &&
          s.selectedSpeech.isEmpty &&
          p.extentAfter <= 2) follow = true;
      if (desk.reading == follow) {
        desk.reading = !follow;
        desk._changed();
      }
      Entry? last;
      if (s.compact || desk.narrow) {
        for (final row in s.entries.reversed) {
          if (row.role != Role.cue ||
              row.text.isEmpty ||
              row.status == Status.withdrawn) continue;
          final y = top(row);
          if (y == null && follow ||
              y != null && y + box(row)!.size.height < 1) {
            last = row;
            break;
          }
          if (y != null && y < p.viewportDimension) break;
        }
      }
      if (previous != last) setState(() => previous = last);
    });
    WidgetsBinding.instance.ensureVisualUpdate();
  }

  @override
  void didUpdateWidget(_Feed oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (active != followingDuring) followingDuring = null;
    if (!browsing && s.cue != null && s.cue != lastCue) {
      follow = true;
      anchor = target = null;
    }
    // 明确停下当前回答时保留已读正文；改答另一题仍默认折叠旧稿。
    if (s.cue == null &&
        lastCue?.status == Status.cancelled &&
        lastCue!.text.isNotEmpty) {
      _opened.add(lastCue!);
    }
    lastCue = s.cue;
    if (keepAnswer || s.selectedSpeech.isNotEmpty) follow = false;
    if (!follow && target == null && scroll.hasClients) {
      // 在旧布局卸载前记录可见行，迟到片段可以插到此行之前。
      final reading = active ?? s.latestAnswer;
      final y = reading == null ? null : top(reading);
      if (!browsing &&
          reading != null &&
          y != null &&
          y < scroll.position.viewportDimension &&
          y + box(reading)!.size.height > 0) {
        anchor = reading;
      } else {
        anchor = rows.map((group) => group.first).where((e) {
          final dy = top(e);
          return dy != null && dy <= 1 && dy + box(e)!.size.height > 0;
        }).firstOrNull;
      }
      priorHeight = scroll.position.viewportDimension;
      anchorY = anchor == null ? null : top(anchor!);
    }
  }

  @override
  Widget build(BuildContext context) {
    rows = s.paragraphs;
    if (rows.isEmpty) {
      follow = true;
      expandedAt = previous =
          target = anchor = followLongAnswer = followingDuring = null;
      return Center(
          child: SingleChildScrollView(
              child: Column(mainAxisSize: MainAxisSize.min, children: [
        const Wave(size: 29),
        const SizedBox(height: 14),
        const Text('想一起准备什么？',
            style: TextStyle(
                color: ink, fontSize: 21, fontWeight: FontWeight.w600)),
        const SizedBox(height: 8),
        const Text('从一个问题、一份资料或一段对话开始。', style: note),
        const SizedBox(height: 12),
        Wrap(alignment: WrapAlignment.center, children: [
          Tap('添加资料', s.blocked ? null : () => desk.handle('import'),
              icon: Icons.attach_file),
          Tap('本机记录', s.blocked ? null : () => desk.handle('history'),
              icon: Icons.history),
        ]),
      ])));
    }
    schedule();
    return Column(children: [
      Expanded(
          child: Stack(key: viewport, children: [
        NotificationListener<ScrollMetricsNotification>(
            onNotification: (n) {
              if (n.depth == 0) schedule();
              return false;
            },
            child: NotificationListener<ScrollNotification>(
                onNotification: (n) {
                  if (n.depth != 0) return false;
                  if (n is UserScrollNotification &&
                          n.direction != ScrollDirection.idle ||
                      n is ScrollUpdateNotification && n.dragDetails != null) {
                    browsing = true;
                    expandedAt = anchor = target = null;
                    follow = false;
                  }
                  if (expandedAt == null &&
                      target == null &&
                      n is ScrollEndNotification &&
                      !keepAnswer &&
                      s.selectedSpeech.isEmpty &&
                      n.metrics.extentAfter <= 3 &&
                      !follow) {
                    browsing = false;
                    follow = true;
                    followLongAnswer = s.entries.lastOrNull;
                  }
                  schedule();
                  return false;
                },
                child: Scrollbar(
                    controller: scroll,
                    child: ListView.builder(
                      controller: scroll,
                      primary: false,
                      padding: const EdgeInsets.only(top: 1, bottom: 9),
                      itemCount: rows.length,
                      findChildIndexCallback: (key) {
                        final i = key is GlobalObjectKey
                            ? indexOf(key.value as Entry)
                            : -1;
                        return i < 0 ? null : i;
                      },
                      itemBuilder: (context, i) {
                        final group = rows[i];
                        final row = group.first;
                        return Center(
                            key: GlobalObjectKey(row),
                            child: ConstrainedBox(
                                constraints: const BoxConstraints.tightFor(
                                    width: conversationWidth - 20),
                                child: Padding(
                                    padding: EdgeInsets.fromLTRB(
                                        desk.narrow ? 16 : 22,
                                        desk.short ? 7 : 20,
                                        desk.narrow ? 16 : 22,
                                        1),
                                    child: switch (row.role) {
                                      Role.marker => divider(row),
                                      Role.speech => speech(group),
                                      Role.user => message(row),
                                      Role.member => desk.memberAnswer(row),
                                      Role.cue || Role.chat => answer(row),
                                    })));
                      },
                    )))),
      ])),
      if (s.cue != null ||
          s.candidate != null ||
          s.selectedSpeech.isNotEmpty ||
          previous != null &&
              previous!.status != Status.withdrawn &&
              s.entries.contains(previous) ||
          incomingSpeech != null)
        liveBar(),
    ]);
  }

  Widget divider(Entry row) => LayoutBuilder(builder: (_, space) {
        return Row(children: [
          const Expanded(child: Divider(color: line)),
          ConstrainedBox(
              constraints: BoxConstraints(maxWidth: space.maxWidth * .8),
              child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 9),
                  child: Text(row.text,
                      style: note, textAlign: TextAlign.center))),
          const Expanded(child: Divider(color: line)),
        ]);
      });

  Widget message(Entry e) => Padding(
      padding: const EdgeInsets.only(left: 42),
      child: Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
        if (e.recipients.isNotEmpty)
          Padding(
              padding: const EdgeInsets.only(bottom: 4),
              child: Text(
                  '发给 ${e.recipients.join('、')}${e.roomOp == 'send' && e.memberId == 0 ? ' · 仅记录' : ''}',
                  textAlign: TextAlign.end,
                  style: note.copyWith(color: green)))
        else if (s.segment > 0 || s.members.isNotEmpty)
          const Padding(
              padding: EdgeInsets.only(bottom: 4),
              child: Text('私聊 · 仅自己', style: note)),
        for (final id in e.documents)
          if (s.files.find(id) != null)
            Tap(s.files.find(id)!.label, () => desk.documents(open: id),
                icon: Icons.attach_file, small: true)
          else
            const Text('资料已移除', style: note),
        if (e.skill.isNotEmpty) Text(e.skill, style: note),
        Container(
            decoration: const BoxDecoration(
                color: wash,
                borderRadius: BorderRadius.only(
                    topLeft: Radius.circular(17),
                    topRight: Radius.circular(17),
                    bottomLeft: Radius.circular(17),
                    bottomRight: Radius.circular(5))),
            padding: const EdgeInsets.symmetric(vertical: 9, horizontal: 14),
            child: SelectableText(e.text,
                style:
                    const TextStyle(fontSize: 15, color: ink, height: 1.55))),
      ]));

  void open(String url) {
    if (isWeb(url)) s.send('openURL', {'url': url});
  }

  Widget activity(Entry row) {
    final steps = row.activityGroups;
    int completed(String kind) =>
        steps.where((g) => g.kind == kind).fold(0, (n, g) => n + g.completed);
    final searches = completed('search'),
        pages = completed('openPage'),
        finds = completed('findInPage');
    final pending = steps.fold<int>(0, (n, g) => n + g.pending);
    final failed = steps.fold<int>(0, (n, g) => n + g.failed);
    final running = pending > 0 && row.active;
    final status = [
      if (running) pending == 1 ? '检索中' : '检索中 $pending 项',
      if (searches > 0) '已搜索 $searches 次',
      if (pages > 0) '尝试打开 $pages 次',
      if (finds > 0) '页内查找 $finds 次',
      if (failed > 0) '失败 $failed 次',
      if (!row.active && pending > 0) '未确认完成 $pending 次',
    ];

    String caption(ActivityGroup step) {
      final title = const {
            'search': '搜索网页',
            'openPage': '尝试打开页面',
            'findInPage': '页内查找',
            'warning': '提示',
            'summary': '摘要'
          }[step.kind] ??
          '进度';
      if (!step.web) return title;
      String count(String name, int n) => step.count == 1 ? name : '$name $n 次';
      return [
        title,
        if (step.completed > 0)
          count(step.kind == 'openPage' ? '请求完成' : '已完成', step.completed),
        if (step.pending > 0) count(row.active ? '进行中' : '未确认完成', step.pending),
        if (step.failed > 0) count('失败', step.failed),
      ].join(' · ');
    }

    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Tap(status.isEmpty ? '查看处理过程' : status.join(' · '), () {
        setState(() => row.expanded = !row.expanded);
        go(row, activity: row.expanded);
      },
          icon: status.isEmpty ? Icons.notes_rounded : Icons.language_rounded,
          hint: status.length > 1 && desk.narrow ? status.join(' · ') : null,
          color: running ? link : soft,
          small: true,
          trailing: Row(mainAxisSize: MainAxisSize.min, children: [
            if (row.expanded && row.text.isNotEmpty)
              const Text('看正文', style: note),
            Icon(
                row.expanded
                    ? Icons.keyboard_arrow_up
                    : Icons.keyboard_arrow_down,
                size: 15,
                color: soft),
          ])),
      if (row.expanded)
        Container(
          decoration: const BoxDecoration(
              border: Border(left: BorderSide(color: edge))),
          margin: const EdgeInsets.only(left: 10, top: 5, bottom: 8),
          padding: const EdgeInsets.only(left: 14),
          child:
              Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            for (final step in steps)
              Padding(
                  padding: const EdgeInsets.only(bottom: 9),
                  child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(caption(step),
                            style: label.copyWith(
                                fontSize: 12,
                                color: step.failed > 0 || step.kind == 'warning'
                                    ? rust
                                    : step.pending > 0 && row.active
                                        ? link
                                        : ink)),
                        if (step.text.isNotEmpty &&
                            (step.text != step.url || !isWeb(step.url)))
                          SelectableText(step.text, style: note),
                        if (isWeb(step.url))
                          Tap(step.url, () => open(step.url),
                              small: true,
                              icon: Icons.open_in_new,
                              color: link),
                      ])),
            if (pages > 0) const Text('打开请求完成不代表已获取网页正文。', style: note),
          ]),
        ),
    ]);
  }

  Widget copyAnswer(Entry e) => Tap('', () {
        final text = responsePlainText(e.text,
            streaming: e.active, citationUrls: e.citationUrls);
        if (text.isNotEmpty) s.send('copy', {'text': text});
      }, icon: Icons.copy_rounded, small: true, hint: '复制回答');

  // 同一条回答可能重新规划。手势和回调只绑定用户看到的那份计划。
  Widget searchApproval(Entry row, ({String id, String query}) plan) {
    Widget decision(bool allow) => Semantics(
        button: true,
        child: Tap(allow ? '允许本次检索' : '仅用已有资料',
            () => s.decideSearch(row, plan.id, allow),
            key: Key(allow ? 'allow-search' : 'skip-search'),
            color: ink,
            filled: allow));

    return TextFieldTapRegion(
        key: ValueKey(plan.id),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Semantics(
              container: true,
              liveRegion: true,
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Row(children: [
                      Icon(Icons.language_rounded, color: link, size: 15),
                      SizedBox(width: 5),
                      Expanded(child: Text('交给公开检索线程的范围', style: label)),
                    ]),
                    Padding(
                        padding: const EdgeInsets.symmetric(vertical: 3),
                        child: Text(plan.query,
                            style: const TextStyle(
                                color: ink, fontSize: 16, height: 1.4))),
                    const Text('不附带文件或转写。实际搜索词可能不同。', style: note),
                  ])),
          const SizedBox(height: 6),
          Wrap(
              spacing: 8,
              runSpacing: 4,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [decision(true), decision(false)]),
        ]));
  }

  final _opened = <Entry>{};

  Widget answer(Entry e) {
    final cue = e.role == Role.cue;
    final quote = cue ? s.quoteFor(e) : '';
    final ref = quote.isEmpty
        ? null
        : s.turn(e.segment, e.sourceIds.firstOrNull ?? e.id);
    final stopped = cue && e.status == Status.cancelled && e.text.isNotEmpty;
    final collapsed = stopped && !_opened.contains(e);
    final steps = e.activityGroups;
    final plan = e == s.chat && e.active ? e.searchPlan : null;
    final showProgress = plan == null &&
        e.progress.isNotEmpty &&
        !(e.active && e.expanded && steps.any((g) => g.text == e.progress)) &&
        !(e.active &&
            steps.any((g) => g.pending > 0) &&
            const {'正在搜索公开资料…', '正在尝试打开公开页面…', '正在页内查找…', '正在回复…'}
                .contains(e.progress));
    final missingLink = e.status == Status.done &&
        steps.any((g) => g.web) &&
        e.document.isEmpty &&
        e.warning.isEmpty &&
        !e.text.contains('没有可与本轮检索记录对应的引用链接') &&
        !e.text.contains('来源待核') &&
        !hasResponseLink(e.text, citationUrls: e.citationUrls);
    final canAsk = cue &&
        e.segment == s.segment &&
        s.canAsk &&
        !e.active &&
        e.status != Status.withdrawn;
    final heading = cue
        ? const {
              'shorten': '短版',
              'translate': '翻译',
              'followup': '追问'
            }[e.action] ??
            '建议'
        : '';
    final original = e.sourceSerial == 0 || e.status == Status.withdrawn
        ? null
        : s.entries
            .where((r) =>
                r.role == Role.cue &&
                r.serial == e.sourceSerial &&
                r.segment == e.segment &&
                r.status != Status.withdrawn)
            .firstOrNull;
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      if (cue && !desk.short) const Divider(color: line, height: 16),
      ConstrainedBox(
          constraints: const BoxConstraints(minHeight: 26),
          child: Row(children: [
            const Wave(size: 16),
            const SizedBox(width: 6),
            Text('Cue',
                style: wordmark.copyWith(fontSize: desk.short ? 18 : 21),
                textScaler: TextScaler.noScaling),
            const SizedBox(width: 7),
            const Icon(Icons.lock_outline_rounded, color: soft, size: 13),
            const SizedBox(width: 4),
            Text(desk.preparing && e == s.chat ? '准备阶段' : '仅自己', style: note),
            if (ref != null)
              Expanded(
                  child: Align(
                      alignment: Alignment.centerLeft,
                      child: Tap('${e.active ? '在答' : heading} · $quote',
                          () => go(ref),
                          small: true, hint: '回到原话')))
            else
              const Spacer(),
            if (missingLink)
              Flexible(
                  flex: 2,
                  child: Text('本轮回答未附来源链接。',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: note.copyWith(color: rust))),
            if (e.active && e.text.isNotEmpty) copyAnswer(e),
          ])),
      if (collapsed)
        Tap('已停止，查看原答', () => setState(() => _opened.add(e)),
            icon: Icons.chevron_right, small: true),
      if (!collapsed) ...[
        if (plan != null) searchApproval(e, plan),
        if (original != null)
          Tap('基于「${original.text}」', () => go(original), small: true),
        for (final text in e.additions) Text('你补充了 · $text', style: note),
        if (steps.any((g) => g.kind != 'progress')) activity(e),
        if (e.text.isNotEmpty)
          Padding(
              padding: const EdgeInsets.only(top: 5),
              child: ResponseText(e.text, open,
                  live: cue,
                  streaming: e.active,
                  citationUrls: e.citationUrls)),
        if (showProgress && !stopped)
          Padding(
              padding: const EdgeInsets.only(top: 5),
              child: Text(e.progress,
                  style: note.copyWith(
                      color: e.status == Status.failed ? rust : soft))),
        if (e.warning.isNotEmpty)
          Text(e.warning, style: note.copyWith(color: rust)),
        if (e.document.isNotEmpty || e.quote.isNotEmpty)
          Tap([e.document, e.quote].where((e) => e.isNotEmpty).join(' · '),
              () => desk.reference(e),
              color: link, icon: Icons.article_outlined, small: true),
        if (e.active && e.config.isNotEmpty) Text(e.config, style: note),
        if (e.status != Status.withdrawn && !e.active)
          Wrap(
              spacing: 3,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                if (stopped)
                  Tap('已停止，收起原答', () => setState(() => _opened.remove(e)),
                      icon: Icons.expand_less, small: true),
                if (e.text.isNotEmpty) copyAnswer(e),
                if (canAsk && e.status == Status.done) ...[
                  Tap('追问', () => s.ask('followup', e.id, null, e.serial),
                      icon: Icons.reply, small: true),
                  Tap('说短点', () => s.ask('shorten', e.id, null, e.serial),
                      small: true),
                  Tap('翻译', () => s.ask('translate', e.id, null, e.serial),
                      small: true),
                  Tap('', () => s.retryCue(e),
                      hint: '重新生成', small: true, icon: Icons.refresh_rounded),
                ],
                if (canAsk && e.status != Status.done && e.retryable)
                  Tap('重试', () => s.retryCue(e), small: true, color: rust),
                if (e == s.retry)
                  Tap('重试', s.waiting ? null : () => s.retryChat(e),
                      small: true, color: rust),
                Text(e.config, style: note),
              ]),
      ],
    ]);
  }
}
