part of 'desk.dart';

typedef _PanelBody = List<Widget> Function(
    StateSetter refresh, VoidCallback close);

extension _Panels on _Desk {
  Future<void> sheet(String id, String title, _PanelBody body,
      {double width = 390}) async {
    if (!mounted || s.testing && id != 'sound') return;
    // close 后可以马上打开另一张面板，两个路由的回调顺序不能决定当前面板。
    final token = Object();
    _panels[token] = id;
    await showDialog<void>(
        context: context,
        barrierDismissible: id != 'sound',
        barrierColor: const Color(0x3326211b),
        builder: (ctx) => ListenableBuilder(
            listenable: s,
            builder: (_, child) => StatefulBuilder(builder: (_, refresh) {
                  void close() {
                    if (s.testing) {
                      s.send('endTest');
                      return;
                    }
                    if (ctx.mounted && ModalRoute.isCurrentOf(ctx) == true) {
                      Navigator.of(ctx).pop();
                    }
                  }

                  return PopScope(
                      canPop: !s.testing,
                      onPopInvokedWithResult: (popped, _) {
                        if (!popped && s.testing) s.send('endTest');
                      },
                      child: Dialog(
                          backgroundColor: paper,
                          insetPadding: const EdgeInsets.all(12),
                          shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(18)),
                          child: ConstrainedBox(
                              constraints: BoxConstraints(maxWidth: width),
                              child: Padding(
                                  padding:
                                      const EdgeInsets.fromLTRB(18, 12, 18, 16),
                                  child: Column(
                                      mainAxisSize: MainAxisSize.min,
                                      crossAxisAlignment:
                                          CrossAxisAlignment.stretch,
                                      children: [
                                        Row(children: [
                                          Expanded(
                                              child: Text(title,
                                                  style: label.copyWith(
                                                      fontSize: 16))),
                                          Tap(s.testing ? '结束试音' : '关闭', close,
                                              color: ink),
                                        ]),
                                        const SizedBox(height: 10),
                                        Flexible(
                                            child: SingleChildScrollView(
                                                child: Column(
                                                    crossAxisAlignment:
                                                        CrossAxisAlignment
                                                            .stretch,
                                                    children: [
                                              if (s.notice.isNotEmpty)
                                                Row(children: [
                                                  Expanded(
                                                      child: Text(s.notice,
                                                          style: note.copyWith(
                                                              color: rust))),
                                                  Tap('', () => s.alert(''),
                                                      icon: Icons.close,
                                                      hint: '关闭提示'),
                                                ]),
                                              ...body(refresh, close),
                                            ]))),
                                      ])))));
                })));
    _panels.remove(token);
    if (mounted && panel.isEmpty) restoreComposer();
  }

  Widget hotkeys(StateSetter refresh) =>
      Choice('回答最新问题', s.hotkey, shortcuts, (v) {
        refresh(() => s.hotkey = v);
        s.hotkeyOK = null;
        s.send('setHotkey', {'shortcut': v});
        _changed();
      });

  void settings() {
    var model = s.model,
        effort = s.effort,
        preference = s.preference,
        keep = s.keep;
    int revision = 0;
    sheet('settings', '本场对话', (refresh, close) {
      final preferred = s.defaultModel;
      final defaultName = preferred?.str('name', preferred.str('id')) ?? '';
      final catalog = {
        '': defaultName.isEmpty ? 'Codex 默认' : 'Codex 默认 · $defaultName',
        for (final m in s.models)
          if (m.str('id').isNotEmpty)
            m.str('id'): m.str('name').isEmpty ? m.str('id') : m.str('name')
      };
      final missing = !catalog.containsKey(model);
      final selected = model.isEmpty
          ? preferred
          : s.models.where((m) => m['id'] == model).firstOrNull;
      final efforts = selected?.strings('efforts') ?? const <String>[];
      final missingEffort = effort.isNotEmpty && !efforts.contains(effort);
      String depthName(String value) => effortNames[value] ?? value;
      final normal = selected?.str('defaultEffort') ?? '';
      final live = model.isEmpty
          ? selected?.str('liveEffort', normal) ?? normal
          : normal;
      final depth = live == normal
          ? normal.isEmpty
              ? '默认'
              : '默认 · ${depthName(normal)}'
          : '默认 · 私聊 ${depthName(normal)} / 回答 ${depthName(live)}';
      final tooLong = preference.runes.length > 2000;
      return [
        Choice(
            '模型',
            model,
            {...catalog, if (missing) model: '$model · 不可用'},
            (v) => refresh(() {
                  model = v;
                  effort = '';
                })),
        if (missing)
          const Text('所选模型不在当前目录中，请刷新或重选。', style: TextStyle(color: rust)),
        Choice(
            '推理强度',
            effort,
            {
              '': depth,
              if (missingEffort) effort: '$effort · 不可用',
              for (final e in efforts)
                e: effortNames.containsKey(e) ? '${depthName(e)} · $e' : e,
            },
            efforts.isEmpty && !missingEffort
                ? null
                : (v) => refresh(() => effort = v)),
        if (missingEffort)
          const Text('所选强度已不可用，请重选或使用默认。', style: TextStyle(color: rust)),
        const Text('回答偏好', style: label),
        const SizedBox(height: 6),
        _PanelInput(
            this,
            preference,
            (node, editor) => TextFormField(
                controller: editor,
                focusNode: node,
                onEditingComplete: editor.clearComposing,
                onChanged: (v) => refresh(() => preference = v),
                minLines: 3,
                maxLines: 6,
                style: const TextStyle(fontSize: 14, height: 1.5),
                decoration: field('例如，先给结论，再按需要展开依据。')),
            key: ValueKey(revision)),
        const SizedBox(height: 6),
        Text(
            tooLong
                ? '已超过 2000 字，请精简。'
                : '只用于本场，从下一次提问生效。留空按需展开。  ${preference.runes.length}/2000',
            style: note.copyWith(color: tooLong ? rust : soft)),
        const SizedBox(height: 10),
        Row(children: [
          Tap(
              '恢复默认',
              () => refresh(() {
                    model = effort = preference = '';
                    revision++;
                  }),
              color: ink),
          const Spacer(),
          Tap(
              '应用',
              tooLong || missing || missingEffort || s.transition == 'reset'
                  ? null
                  : () {
                      s.applyOptions(model, effort, preference, keep);
                      close();
                    },
              filled: true,
              key: const Key('applyOptions')),
        ]),
        const Divider(height: 26, color: line),
        hotkeys(refresh),
        SwitchListTile(
            contentPadding: EdgeInsets.zero,
            dense: true,
            title: const Text('停听后保存本机转写', style: label),
            subtitle: const Text('开听前设置，默认不保存。', style: note),
            value: keep,
            onChanged: s.idle && !s.blocked && !s.saving && !s.saveFailed
                ? (v) => refresh(() => keep = v)
                : null),
        if (s.auth.isNotEmpty || s.catalogError.isNotEmpty)
          Text(s.auth.isEmpty ? s.catalogError : s.auth,
              style: note.copyWith(color: rust)),
        Align(
            alignment: Alignment.centerLeft,
            child: Tap('刷新模型与技能', () => s.send('models'), icon: Icons.refresh)),
      ];
    });
  }

  void manual([Entry? row]) {
    // 改字不能同时把自动推测的说话人升级为用户确认。
    var speaker = row == null
        ? 'other'
        : row.speakerConfirmed
            ? row.speaker
            : '';
    var value = row?.text ?? '';
    sheet(
        'manual',
        row == null ? '补录原话' : '更正原话',
        (refresh, close) => [
              Choice(
                  '说话人',
                  speaker,
                  {
                    if (row != null && !row.speakerConfirmed) '': '未确认 · 仅改文字',
                    ...speakers,
                  },
                  (v) => refresh(() => speaker = v)),
              _PanelInput(
                  this,
                  value,
                  (node, editor) => TextFormField(
                      autofocus: true,
                      focusNode: node,
                      controller: editor,
                      onEditingComplete: editor.clearComposing,
                      minLines: 3,
                      maxLines: 7,
                      decoration: field('输入实际说过的原话…'),
                      onChanged: (v) => refresh(() => value = v))),
              const SizedBox(height: 8),
              if (row != null && row.original.isNotEmpty)
                Text('最初识别 · ${row.original}', style: note),
              if (value.runes.length > 6000)
                const Text('原话最多 6000 字。', style: TextStyle(color: rust)),
              Align(
                  alignment: Alignment.centerRight,
                  child: Tap(
                      row == null ? '加入转写' : '保存更正',
                      !s.canAsk ||
                              row == null && !s.live ||
                              value.trim().isEmpty ||
                              value.runes.length > 6000
                          ? null
                          : () {
                              s.send(row == null ? 'turn' : 'correct', {
                                if (speaker.isNotEmpty) 'speaker': speaker,
                                'text': value.trim(),
                                if (row != null) 'id': row.id
                              });
                              close();
                            },
                      filled: true)),
            ]);
  }

  void fresh() => sheet(
      'new',
      '新建对话？',
      (_, close) => [
            Text(
                '${s.saveFailed ? '未保存的转写将丢失。' : ''}当前对话、原话、资料和草稿都会清空。本机已保存的记录不受影响。'),
            const SizedBox(height: 16),
            Row(mainAxisAlignment: MainAxisAlignment.end, children: [
              Tap('留在这里', close),
              Tap(
                  '新建对话',
                  s.idle && !s.saving
                      ? () {
                          s.command(
                              'reset', {if (s.saveFailed) 'discard': true});
                          close();
                        }
                      : null,
                  filled: true),
            ]),
          ]);

  void chooseSkill() {
    var query = '';
    sheet('skills', '选择本轮技能', (refresh, close) {
      final list = s.skills.where((e) =>
          '${e.str('name')} ${e.str('description')}'
              .toLowerCase()
              .contains(query));
      return [
        _PanelInput(
            this,
            '',
            (node, editor) => TextField(
                controller: editor,
                focusNode: node,
                onEditingComplete: editor.clearComposing,
                decoration: field('查找技能'),
                autofocus: true,
                onChanged: (v) =>
                    refresh(() => query = v.toLowerCase().trim()))),
        if (s.skillStatus.isNotEmpty) Text(s.skillStatus, style: note),
        if (list.isEmpty)
          Text(s.skills.isEmpty ? '暂无可用技能。' : '没有匹配的技能。', style: note),
        for (final item in list)
          ListTile(
              contentPadding: EdgeInsets.zero,
              title: Text(item.str('name'), style: label),
              subtitle: Text(item.str('description'),
                  style: note, maxLines: 3, overflow: TextOverflow.ellipsis),
              onTap: () {
                s.skill = item.str('name');
                _changed();
                close();
              }),
        Tap('刷新目录', () => s.send('models'), icon: Icons.refresh),
      ];
    }, width: 480);
  }

  void reference(Entry e) {
    final matches = s.files.confirmed.where(
        (d) => d.name == e.document && d.kind != 'private' && d.kind != 'prep');
    documents(
        open: matches.length == 1 ? matches.first.id : null, quote: e.quote);
  }

  void documents({String? open, String quote = ''}) {
    sheet('files', '本场资料', (refresh, close) {
      final detail = s.files.find(open ?? '');
      final all = detail == null ? s.files.all : [detail];
      final busy = s.publication != null;
      return [
        if (detail != null)
          Align(
              alignment: Alignment.centerLeft,
              child: Tap(
                  '全部资料',
                  () => refresh(() {
                        open = null;
                        quote = '';
                      }),
                  icon: Icons.arrow_back)),
        if (s.files.reading)
          Text(s.files.readingLabel, style: note)
        else if (all.isEmpty)
          const Text('还没有添加资料。', style: note),
        for (final d in all) ...[
          const Divider(color: line, height: 20),
          Text(s.files.staged.contains(d) ? '草稿 · 随下一条私聊发送' : '本场已添加',
              style: note),
          Align(
              alignment: Alignment.centerLeft,
              child: Tap(d.label, () => refresh(() => open = d.id),
                  icon: Icons.description_outlined, color: ink)),
          if (d.error.isNotEmpty || d.warning.isNotEmpty)
            Text(d.error.isEmpty ? d.warning : d.error,
                style: note.copyWith(color: rust)),
          if (d.error.isEmpty)
            Choice('用途', d.kind, uses,
                busy ? null : (v) => s.changeDocument(d, v)),
          Row(children: [
            Tap(
                '移除',
                busy
                    ? null
                    : () {
                        s.changeDocument(d);
                        refresh(() {
                          open = null;
                          quote = '';
                        });
                      },
                color: rust),
            if (d.error.isNotEmpty)
              Tap(
                  '重选',
                  busy
                      ? null
                      : () {
                          s.changeDocument(d);
                          close();
                          handle('import');
                        }),
          ]),
          if (detail != null && d.error.isEmpty) ...[
            if (quote.isNotEmpty)
              Text(d.text.contains(quote) ? '引用 · $quote' : '未精确匹配引用 · $quote',
                  style: note.copyWith(color: link)),
            SelectableText(d.text,
                style: const TextStyle(fontSize: 14, height: 1.55)),
          ],
        ],
        const Divider(color: line, height: 20),
        const Text('最多 10 份，单份 6 万字，共 16 万字。更改用途或撤回后，不再用于后续请求。', style: note),
        Align(
            alignment: Alignment.centerLeft,
            child: Tap(
                '添加附件',
                busy
                    ? null
                    : () {
                        close();
                        handle('import');
                      },
                icon: Icons.add,
                color: rust)),
      ];
    }, width: 560);
  }

  void archive() {
    String? confirm;
    sheet('history', '本机记录', (refresh, close) {
      final record = s.record;
      if (record == null)
        return [
          if (s.history.isEmpty)
            const Text('还没有记录。可在开听前选择保存本机转写。', style: note),
          for (final item in s.history)
            Row(children: [
              Expanded(
                  child: Align(
                      alignment: Alignment.centerLeft,
                      child: Tap(
                          '${item.str('created')} · ${item.number('count')} 条原话',
                          () => s.send('read', {'id': item['id']}),
                          color: ink))),
              if (confirm == item['id'])
                Tap('取消', () => refresh(() => confirm = null)),
              Tap(confirm == item['id'] ? '确认删除' : '删除', () {
                if (confirm == item['id']) {
                  s.send('delete', {'id': item['id']});
                  refresh(() => confirm = null);
                } else {
                  refresh(() => confirm = item.str('id'));
                }
              }, color: rust),
            ]),
        ];
      return [
        Align(
            alignment: Alignment.centerLeft,
            child: Tap(
                '返回记录',
                () => refresh(() {
                      s.record = null;
                      confirm = null;
                    }),
                icon: Icons.arrow_back)),
        Text(record.str('created'), style: note),
        for (final t in record.rows('turns')) ...[
          const SizedBox(height: 12),
          Text(
              _speechSource(t.str('channel'), t.str('speaker'),
                  confirmed: t['speakerConfirmed'] == true,
                  suspectedEcho: t['suspectedEcho'] == true),
              style: label),
          SelectableText(t.str('text')),
          for (final a
              in record.rows('answers').where((e) => e['focus'] == t['id']))
            SelectableText('Cue 建议 · ${packet(a['result']).str('headline')}',
                style: note.copyWith(color: rust)),
        ],
      ];
    }, width: 560);
  }

  void sound() {
    s.send('permissions');
    sheet('sound', '音源与收音', (refresh, close) {
      if (s.testing)
        return [
          const Text('请播放实际内容，查看各路电平。试音不做转写。', style: note),
          ...lanes(refresh),
          if (s.scope == 'system' && s.audio.containsKey('system'))
            Tap(
                '播放测试音',
                s.audio['system']?['state'] == 'running'
                    ? () => s.send('tone')
                    : null,
                icon: Icons.volume_up_outlined),
        ];
      final denied = s.mic && s.micAccess == 'denied';
      final missing = s.remote == 'tencent' && s.meeting == false;
      return [
        Choice(
            '对方声音',
            s.remote,
            const {'tencent': '腾讯会议', 'system': '系统声音（含其他应用）', 'off': '关闭'},
            (v) => refresh(() => s.remote = v)),
        Choice(
            '我的声音',
            s.mic ? 'mic' : 'off',
            const {'mic': '默认麦克风', 'off': '关闭'},
            (v) => refresh(() => s.mic = v == 'mic')),
        Choice('转写语言', s.language, const {'zh': '中文', 'en': '英文'},
            (v) => refresh(() => s.language = v)),
        hotkeys(refresh),
        if (denied) ...[
          const Text('麦克风未授权，请允许访问或关闭麦克风。', style: TextStyle(color: rust)),
          Tap('系统设置', () => s.send('settings', {'channel': 'mic'})),
        ],
        if (missing)
          const Text('未检测到腾讯会议。请打开后刷新，或选择其他音源。', style: TextStyle(color: rust)),
        if (missing || denied) Tap('刷新权限与音源', () => s.send('permissions')),
        if (s.selection == 'text') const Text('仅文字补录，不开启设备。', style: note),
        if (s.selection == 'mic') const Text('麦克风可能混入现场其他人的声音。', style: note),
        SwitchListTile(
            contentPadding: EdgeInsets.zero,
            dense: true,
            title: const Text('停听后保存本机转写', style: label),
            value: s.keep,
            onChanged: s.blocked || s.saving || s.saveFailed
                ? null
                : (v) => s.applyOptions(s.model, s.effort, s.preference, v)),
        const Text('向 Cue 提问时，相关转写和获准资料会发给 Codex。', style: note),
        const SizedBox(height: 12),
        Row(children: [
          Tap(
              '试音',
              s.soundBlocked || s.selection == 'text' || s.blocked
                  ? null
                  : () => s.start(test: true),
              icon: Icons.graphic_eq),
          const Spacer(),
          Tap(
              '开始听',
              s.soundBlocked || s.blocked || s.saveFailed || s.saving
                  ? null
                  : () {
                      close();
                      s.start();
                    },
              filled: true,
              key: const Key('confirmListen')),
        ]),
      ];
    });
  }

  List<Widget> lanes(StateSetter refresh) => [
        for (final entry in s.audio.entries) ...[
          const SizedBox(height: 12),
          Text(
              '${entry.key == 'mic' ? '麦克风' : s.scope == 'tencent' ? '腾讯会议' : '系统声'} · ${const {
                    'running': '已连接',
                    'connecting': '连接中',
                    'loading': '准备中',
                    'error': '未连接',
                    'stall': '没有数据',
                    'ended': '已断开'
                  }[entry.value['state']] ?? entry.value.str('state')}',
              style: label),
          const SizedBox(height: 7),
          ValueListenableBuilder<Map<String, double>>(
              valueListenable: s.meters,
              builder: (_, levels, child) => LinearProgressIndicator(
                  value: math.sqrt(levels[entry.key] ?? 0),
                  color: green,
                  backgroundColor: line,
                  minHeight: 5)),
          if (entry.value.str('message').isNotEmpty)
            Text(entry.value.str('message'), style: note),
          Wrap(children: [
            Tap('系统设置', () => s.send('settings', {'channel': entry.key}),
                small: true),
            Tap('重试', () => s.send('retry', {'channel': entry.key}),
                small: true),
            if (entry.key == 'system' && s.scope == 'tencent' && !s.testing)
              Tap('改用系统声音（含其他应用）', () {
                refresh(() => s.remote = 'system');
                s.send('retry', {'channel': 'system', 'scope': 'system'});
              }, small: true, color: rust),
          ]),
        ]
      ];

  void metersPanel() => sheet(
      'meters',
      '现场音源',
      (refresh, close) => [
            Text('${s.sourceLabel} · ${s.soundStatus}', style: label),
            ...lanes(refresh),
            if (s.live)
              Tap('补录原话', () {
                close();
                manual();
              }, icon: Icons.keyboard_outlined),
            if (s.queued > 0 && s.canAsk)
              Tap('跟随最新原话', () {
                close();
                followLatest();
              }),
          ]);
}

// 弹窗输入框自行管理编辑状态，将当前焦点对应的组字范围提供给 Esc。
class _PanelInput extends StatefulWidget {
  const _PanelInput(this.desk, this.initial, this.builder, {super.key});
  final _Desk desk;
  final String initial;
  final Widget Function(FocusNode, TextEditingController) builder;
  @override
  State<_PanelInput> createState() => _PanelInputState();
}

class _PanelInputState extends State<_PanelInput> {
  final node = FocusNode();
  late final editor = TextEditingController(text: widget.initial);
  @override
  void initState() {
    super.initState();
    widget.desk._dialogInputs[node] = editor;
  }

  @override
  void dispose() {
    widget.desk._dialogInputs.remove(node);
    node.dispose();
    editor.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Actions(actions: {
        // macOS 会把输入法未消费的 Esc 作为 cancelOperation: 回传。
        // 组词期间不能让这个选择器继续触发 Dialog 的 DismissIntent。
        DismissIntent: CallbackAction<DismissIntent>(onInvoke: (intent) {
          final value = editor.value;
          if (value.isComposingRangeValid && !value.composing.isCollapsed) {
            return null;
          }
          return Actions.maybeInvoke(context, intent);
        }),
      }, child: widget.builder(node, editor));
}
