part of 'desk.dart';

// 仅用稳定成员 ID 和回答者区分投递目标。同名重邀不能取回旧身份的草稿。
class _AudienceKey {
  _AudienceKey(List<int> targets, this.reply)
      : ids = List<int>.unmodifiable(targets.toList()..sort());
  final List<int> ids;
  final int reply;
  @override
  bool operator ==(Object other) =>
      other is _AudienceKey &&
      reply == other.reply &&
      listEquals(ids, other.ids);
  @override
  int get hashCode => Object.hash(reply, Object.hashAll(ids));
}

extension _Composer on _Desk {
  Iterable<_AudienceKey> get _unavailableDrafts => _room.drafts.keys
      .whereType<_AudienceKey>()
      .where((key) => key.ids.any((id) => !s.canAddressMember(id)));

  void _showUnavailableDrafts() {
    sheet(
        'former-drafts',
        '未发送的成员草稿',
        (refresh, close) => [
              if (_unavailableDrafts.isEmpty)
                const Text('成员已恢复，可切回原收件人继续编辑。', style: note),
              for (final key in _unavailableDrafts) ...[
                Text(_recipient(key.ids, key.reply), style: label),
                SelectableText(_room.drafts[key]!.text),
                Wrap(alignment: WrapAlignment.end, children: [
                  Tap('删除草稿', () {
                    _room.drafts.remove(key);
                    if (_unavailableDrafts.isEmpty) {
                      close();
                    } else {
                      refresh(() {});
                    }
                  }, small: true),
                  Tap('复制原稿', () {
                    final value = _room.drafts[key];
                    if (value != null)
                      Clipboard.setData(ClipboardData(text: value.text));
                  }, small: true, color: green),
                ]),
              ],
            ]);
  }

  Widget additions() => PopupMenuButton<String>(
        key: const Key('add'),
        tooltip: '添加',
        color: paper,
        iconSize: 20,
        padding: EdgeInsets.zero,
        style: IconButton.styleFrom(
            minimumSize: const Size(28, 28), fixedSize: const Size(28, 28)),
        icon: const Icon(Icons.add_rounded, color: soft),
        onCanceled: restoreComposer,
        onSelected: (action) {
          switch (action) {
            case 'former-drafts':
              _showUnavailableDrafts();
            case 'invite':
              invite();
            case 'files':
              documents();
            case 'manual':
              manual();
            case 'skills':
              chooseSkill();
            default:
              handle(action);
          }
        },
        itemBuilder: (_) => [
          for (final e in {
            'import': '添加附件',
            'invite': '邀请成员',
            if (_unavailableDrafts.isNotEmpty) 'former-drafts': '未发送的成员草稿',
            'files': '本场资料',
            'skills': '选择技能',
            if (s.live) 'manual': '补录原话'
          }.entries)
            PopupMenuItem(
                key: e.key == 'invite' ? const Key('room-invite') : null,
                value: e.key,
                height: 36,
                child: Text(e.value, style: const TextStyle(fontSize: 14))),
        ],
      );

  Widget staged() => SizedBox(
      height: math.max(30.0, MediaQuery.textScalerOf(context).scale(20) + 6),
      child: ListView(scrollDirection: Axis.horizontal, children: [
        if (hasRoom)
          Center(
              child: Text(
                  addressed || writingAnswer ? '仅私聊 · 请先处理  ' : '随私聊发送  ',
                  style: note)),
        if (s.files.reading)
          Center(child: Text(s.files.readingLabel, style: note)),
        for (final d in s.files.staged)
          Container(
              margin: const EdgeInsets.only(right: 6),
              constraints: const BoxConstraints(maxWidth: 240),
              decoration: BoxDecoration(
                  color: wash, borderRadius: BorderRadius.circular(9)),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                Flexible(
                    child: Tap(
                        '${d.label}${d.error.isNotEmpty ? ' · 导入失败' : d.kind == 'unknown' ? '' : ' · ${uses[d.kind]}'}',
                        () => documents(open: d.id),
                        small: true,
                        color: d.error.isNotEmpty ? rust : soft,
                        hint:
                            '${d.label} · ${d.error.isNotEmpty ? d.error : uses[d.kind]}',
                        icon: d.error.isNotEmpty
                            ? Icons.error_outline
                            : d.kind == 'private'
                                ? Icons.lock_outline
                                : Icons.attach_file)),
                Tap('',
                    s.publication == null ? () => s.changeDocument(d) : null,
                    icon: Icons.close, small: true, hint: '移除 ${d.name}'),
              ])),
        if (s.skill.isNotEmpty)
          Tap(s.skill, () {
            s.skill = '';
            _changed();
          }, small: true, icon: Icons.close, hint: '移除本轮技能'),
      ]));

  bool get canSendText =>
      !writingAnswer &&
      !composing &&
      s.canSubmit &&
      input.text.trim().isNotEmpty &&
      !s.awaitingAcceptance &&
      (addressed
          ? s.addressValid &&
              !s.blocked &&
              !s.files.hasDraft &&
              s.skill.isEmpty &&
              !s.invalidContext
          : !preparing && !s.attachmentsOnHold && !s.stoppingChat);

  void submit() {
    if (!canSendText) return;
    _submittedDraft = input.text;
    s.submit(input.text);
    focus.requestFocus();
  }

  void insertReadingExample() {
    if (composing || input.text.trim().isNotEmpty) return;
    const text = '请先阅读所附材料，概括要点。';
    input.value = TextEditingValue(
      text: text,
      selection: TextSelection.collapsed(offset: text.length),
    );
    focus.requestFocus();
  }

  KeyEventResult onInputKey(FocusNode node, KeyEvent e) {
    if (e.logicalKey != LogicalKeyboardKey.enter &&
        e.logicalKey != LogicalKeyboardKey.numpadEnter)
      return KeyEventResult.ignored;
    final keys = HardwareKeyboard.instance;
    if (writingAnswer || keys.isShiftPressed || keys.isAltPressed || composing)
      return KeyEventResult.ignored;
    if (e is KeyDownEvent &&
        (addressed ||
            s.chat == null ||
            keys.isMetaPressed ||
            keys.isControlPressed)) submit();
    return KeyEventResult.handled;
  }

  Widget composer() => ValueListenableBuilder<TextEditingValue>(
      valueListenable: input,
      builder: (context, value, child) {
        final hasText = value.text.trim().isNotEmpty;
        final stagedFiles = s.files.hasDraft;
        final chat = s.chat;
        final private = !addressed && !writingAnswer;
        final busy = chat != null || s.waiting;
        final model = s.model.isEmpty
            ? s.defaultModel
            : s.models.where((m) => m['id'] == s.model).firstOrNull;
        final name = model?.str('name') ?? '';
        final modelName = name.isNotEmpty ? name : model?.str('id') ?? s.model;
        final description = s.description();
        final stopOnly = private &&
            busy &&
            (s.stoppingChat ||
                !hasText && !stagedFiles && !s.steering && !s.waiting);
        final ask = private &&
            !s.practiceOpen &&
            s.inSession &&
            s.selectedSpeech.isEmpty &&
            !hasText &&
            !stagedFiles &&
            s.skill.isEmpty &&
            !s.steering;
        final canSend = canSendText;
        final showExample = private &&
            stagedFiles &&
            !s.files.reading &&
            !hasText &&
            !busy &&
            !composing &&
            s.publication == null &&
            s.files.staged.every((d) => d.error.isEmpty) &&
            s.files.staged.any((d) =>
                d.kind != 'private' && (!s.inSession || d.kind != 'prep'));
        final compact = short && narrow;
        final constrained = compact && MediaQuery.sizeOf(context).height < 320;
        final explanation = !private
            ? addressed && !s.addressValid
                ? hasText
                    ? '收件人不可用，原稿已保留。'
                    : ''
                : previousDraft && hasText
                    ? _room.savedDrafts.containsKey(_room.answer?.step)
                        ? '上一题草稿已留在练习详情中，仅自己可见。'
                        : '上一题草稿仅供复制，切换后不再保留。'
                    : ''
            : preparing
                ? '准备阶段的回复仍在继续，结束后可另发。'
                : busy && stagedFiles
                    ? '请在回复结束后连同附件发送。'
                    : busy && s.skill.isNotEmpty
                        ? '补充只发送文字，技能留给下一轮。'
                        : !s.disclosed && (hasText || stagedFiles)
                            ? '发送时，Codex 会收到相关对话、转写和获准资料，计入用量。'
                            : '';
        final shortcut = shortcuts[s.hotkey];
        final showKey = ask &&
            s.live &&
            s.hotkeyOK == true &&
            s.hotkey != 'off' &&
            !narrow &&
            !busy &&
            !reading;
        final prompt = switch (s.phase) {
          _ when previousDraft => host == null
              ? '练习已结束，可切回私聊。'
              : _room.current == null
                  ? '等待新题…'
                  : '点「作答」开始本题。',
          _ when writingAnswer => '本题草稿 · 点「答完了」才提交',
          _ when addressed && !s.addressValid => '请切换到私聊或其他成员',
          _ when addressed && s.targets.length > 1 && s.replyTo != 0 =>
            '仅根据本条消息回答…',
          _ when addressed => s.replyTo == 0 ? '仅记录，不请求回答…' : '发给所选成员…',
          _ when _room.help != null => '私下问 Cue，可先引用题干…',
          _ when stagedFiles => '想让 Cue 怎么处理材料？',
          _ when preparing => '起草下一条私聊…',
          _ when busy => '补充当前轮，⌘ 回车发送…',
          _ when s.inSession => '私下问 Cue…',
          'stopped' => '继续讨论，或请 Cue 复盘…',
          _ when s.entries.isEmpty => '说说你的目标，或添加资料…',
          _ => '继续讨论…',
        };
        final sendLabel = switch (s.chat) {
          _ when addressed => s.replyTo == 0 ? '记录' : '发送',
          _ when s.publication != null => '确认资料中',
          _ when s.steering => '确认补充中',
          _ when s.waiting => '确认发送中',
          _ when s.files.reading => '读取中',
          _ when stagedFiles || preparing => '发送',
          null => '发送',
          _ => '补充',
        };
        return Padding(
            padding: EdgeInsets.fromLTRB(narrow ? 9 : 16, short ? 2 : 7,
                narrow ? 9 : 16, short ? 6 : 14),
            child: DecoratedBox(
                decoration: BoxDecoration(
                    color: paper,
                    borderRadius: BorderRadius.circular(19),
                    border: Border.all(color: edge),
                    boxShadow: const [
                      BoxShadow(
                          color: Color(0x0a332111),
                          blurRadius: 7,
                          offset: Offset(0, 2))
                    ]),
                child: Padding(
                    padding:
                        EdgeInsets.fromLTRB(8, short ? 2 : 8, 8, short ? 3 : 8),
                    child: Column(mainAxisSize: MainAxisSize.min, children: [
                      practiceBar(),
                      // 附件增删时保持编辑器所在的子树不变，避免丢失平台输入连接。
                      if (stagedFiles || s.skill.isNotEmpty)
                        staged()
                      else
                        const SizedBox.shrink(),
                      Padding(
                          padding: const EdgeInsets.symmetric(horizontal: 6),
                          child: Focus(
                              onKeyEvent: onInputKey,
                              child: TextField(
                                key: const Key('composer'),
                                controller: input,
                                readOnly: previousDraft ||
                                    addressed && !s.addressValid && !composing,
                                focusNode: focus,
                                selectAllOnFocus: false,
                                // 听写的完成动作仅结束组词，保留连接和选区供下一次插入。
                                onEditingComplete: input.clearComposing,
                                autofocus: !s.compact,
                                minLines: 1,
                                // maxLines=1 会过滤粘贴的换行。只限制可见高度。
                                maxLines: short ? 2 : 5,
                                keyboardType: TextInputType.multiline,
                                style: TextStyle(
                                    fontSize: compact ? 14 : 15,
                                    height: compact ? 1.35 : 1.55,
                                    color: ink),
                                decoration: InputDecoration(
                                    constraints: constrained
                                        ? BoxConstraints(
                                            maxHeight:
                                                MediaQuery.textScalerOf(context)
                                                            .scale(14) *
                                                        1.35 +
                                                    9,
                                          )
                                        : null,
                                    isDense: true,
                                    border: InputBorder.none,
                                    contentPadding: EdgeInsets.symmetric(
                                        vertical: short ? 3 : 5),
                                    hintMaxLines: 1,
                                    hintText: prompt,
                                    hintStyle: const TextStyle(
                                        color: soft, fontSize: 14)),
                              ))),
                      if (explanation.isNotEmpty &&
                          !(hasRoom &&
                              constrained &&
                              (stagedFiles || s.skill.isNotEmpty)))
                        Padding(
                            padding: const EdgeInsets.only(left: 6, bottom: 2),
                            child: Align(
                                alignment: Alignment.centerLeft,
                                child: Tooltip(
                                    message: explanation,
                                    child: Text(explanation,
                                        maxLines: short ? 1 : null,
                                        overflow: short
                                            ? TextOverflow.ellipsis
                                            : null,
                                        style: note.copyWith(
                                            color: preparing ? rust : soft))))),
                      Row(children: [
                        additions(),
                        Expanded(
                            child: Align(
                                alignment: Alignment.centerLeft,
                                child: hasRoom
                                    ? audienceBar()
                                    : Tap('仅自己 · $description', settings,
                                        key: const Key('options'),
                                        hint: '仅自己 · $description · 模型、推理与偏好',
                                        shorter: [
                                          if (modelName.isNotEmpty) ...[
                                            '仅自己 · $modelName',
                                            modelName
                                          ],
                                          '仅自己 · 模型',
                                          '模型',
                                        ],
                                        icon: Icons.lock_outline_rounded,
                                        small: true,
                                        trailing: tight
                                            ? null
                                            : const Icon(Icons.expand_more,
                                                size: 14, color: soft)))),
                        if (hasRoom && !tight)
                          Tap('', settings,
                              key: const Key('options'),
                              icon: Icons.tune_rounded,
                              hint: '$description · 模型、推理与偏好',
                              small: true),
                        if (reading)
                          Tap(s.inSession && !narrow ? '回到现场' : '',
                              followLatest,
                              hint: '回到最新',
                              icon: Icons.arrow_downward_rounded,
                              small: true),
                        if (showExample)
                          Tap('先读材料', insertReadingExample,
                              hint: '插入示例，可编辑后发送', color: rust, small: true),
                        if (busy && (ask || !stopOnly))
                          Tap(
                              '',
                              s.stoppingChat
                                  ? null
                                  : () => s.cancel('chat', chat),
                              icon: Icons.stop_rounded,
                              hint: '停止私聊',
                              color: rust),
                        if (writingAnswer)
                          practiceSubmit(hasText)
                        else if (ask && s.candidate == null)
                          Listener(
                              onPointerUp: _released,
                              child: Tap(tight ? '回答最新' : '回答最新问题',
                                  s.canAsk ? _answerLatest : null,
                                  key: const Key('ask'),
                                  filled: true,
                                  trailing: showKey
                                      ? Text(shortcut ?? '',
                                          style: const TextStyle(
                                              color: Color(0xfff3dcd1),
                                              fontSize: 11))
                                      : null))
                        else if (!ask && stopOnly)
                          Tap(
                              s.stoppingChat ? '停止中' : '停止生成',
                              s.stoppingChat
                                  ? null
                                  : () => s.cancel('chat', chat),
                              icon: Icons.stop_rounded,
                              filled: true)
                        else if (!ask &&
                            (hasText ||
                                stagedFiles ||
                                s.selectedSpeech.isEmpty))
                          Tap(sendLabel, canSend ? submit : null,
                              key: const Key('send'),
                              filled: true,
                              icon: tight && hasRoom
                                  ? null
                                  : Icons.arrow_upward_rounded),
                      ]),
                    ]))));
      });
}
