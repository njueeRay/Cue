part of 'desk.dart';

// Main 集成测试入口（主窗、小窗共用）
// add → room-invite → room-role / room-name → room-join 或 room-options → room-topic / room-history /
// room-doc-ID / room-mic / room-system / room-practice → room-preview → room-join
// room-address → room-reply-ID 或 room-more → room-target-ID / room-reply-ID / room-record → room-apply
// room-private / room-detail-ID → room-pause-ID / room-resume-ID / room-leave-ID
// room-reinvite-INDEX → 重新邀请；room-cancel-SERIAL / room-retry-SERIAL
// room-read-SERIAL / room-stop-reading；原 composer / send / options 不变。
// practice-begin → practice-answer → composer → practice-submit
// practice-mic → practice-turn-SEGMENT-ID → practice-insert
// practice-help → practice-quote / composer / send → practice-return
// practice-details → practice-skip / practice-review / practice-draft-ID-STEP

const _sources = {'mic': '麦克风', 'system': '系统声音'};
const _practiceNotice = '加入后到复盘结束或请离，暂停其他成员的转写共享，清除其旧转写衍生内容。恢复后只共享新的转写。';
const _sourceNotice = '只在点名回答时发送最近获准的转写，不补发入场前或暂停期间的内容。';

// 即使撤权后主持以相同编号、相同题干重新出题，也不复用旧稿。
class _Question {
  _Question(Packet m)
      : id = m.number('id'),
        step = m.number('step'),
        text = m.str('question');
  final int id, step;
  final String text;
  TextEditingValue? submitted;
  bool matches(Packet m) =>
      m['id'] == id && m['step'] == step && m['question'] == text;
}

Packet? _host(CueSession s) => s.members
    .where((m) => m['practice'] == true && m['phase'] != 'ended')
    .firstOrNull;

// 题目和求助事件没有采集时钟。用切换前已知的最后一段麦克风
// 结束时间排除可证实的跨界片段。其余仍需本人逐句核对。
class _MicWindow {
  _MicWindow(CueSession s)
      : after = s.entries.reversed
            .where((e) =>
                e.role == Role.speech && e.channel == 'mic' && e.end != null)
            .firstOrNull
            ?.end;
  final double? after;
  final DateTime from = DateTime.now();
  DateTime? until;

  bool contains(Entry e) =>
      !e.received.isBefore(from) &&
      (until == null || e.received.isBefore(until!)) &&
      (after == null || e.start == null || e.start! >= after!);
}

// 只保管本场本地编辑状态。成员身份、授权和投递回执由 CueSession 裁决。
class _RoomEditor {
  final drafts = <Object, TextEditingValue>{};
  // 换题留稿只在本次练习详情中供复制，不参与接收者或作答切换。
  final savedDrafts = <int, String>{};
  _Question? answer, help, current;
  // 一个题目的私人求助也不能覆盖用户原先未发的普通私聊。
  Object? helpDraft;
  // 只用于筛选用户可亲自勾选的定稿，不作为转写授权依据。
  final intervals = <_MicWindow>[];

  void observe(CueSession s, TextEditingController input) {
    final host = _host(s);
    final active = host != null && host['phase'] == 'answering';
    // 撤资料后同一位主持退回准备中，保留可见的只读文本供复制。
    // 退出或复盘结束则连同练习详情中的留稿一起清除。
    if (answer != null && host?['id'] != answer!.id && input.text.isNotEmpty) {
      input.clear();
    }
    if (active ? current?.matches(host) != true : current != null) {
      final prior = current;
      final cached = drafts.remove(prior);
      final editing = prior != null && answer == prior;
      final value = editing ? input.value : cached;
      if (prior == null ||
          !active ||
          host['id'] != prior.id ||
          host.number('step') <= prior.step) {
        savedDrafts.clear();
      } else if (value != null && value.text.isNotEmpty) {
        // 重试只认原来接纳的版本。跳过、未接纳或有新编辑都按原题留稿。
        final submitted = host['step'] == prior.step + 1 &&
            s.submissionCompleted &&
            identical(value, prior.submitted);
        if (!submitted) {
          savedDrafts[prior.step] = value.text;
        } else if (editing) {
          input.clear();
        }
      }
      prior?.submitted = null;
      if (current != null) drafts.remove((current!, 'help'));
      current = active ? _Question(host) : null;
      intervals.clear();
      help = null;
    }
    final collecting = active &&
        host['paused'] == false &&
        host['busy'] == 0 &&
        help == null &&
        !s.roomPending('help', host.number('id'));
    final open = intervals.isNotEmpty && intervals.last.until == null;
    if (collecting && !open) {
      intervals.add(_MicWindow(s));
    } else if (!collecting && open) {
      intervals.last.until = DateTime.now();
    }
  }

  void reset() {
    drafts.clear();
    savedDrafts.clear();
    answer = help = current = null;
    helpDraft = null;
    intervals.clear();
  }
}

Widget _check(
        String key, String title, bool checked, ValueChanged<bool>? change,
        {String? subtitle}) =>
    CheckboxListTile(
      key: Key(key),
      value: checked,
      controlAffinity: ListTileControlAffinity.leading,
      dense: true,
      contentPadding: EdgeInsets.zero,
      title: Text(title, style: label),
      subtitle: subtitle == null ? null : Text(subtitle, style: note),
      onChanged: change == null ? null : (v) => change(v == true),
    );

extension _RoomPanels on _Desk {
  Packet? get host => _host(s);

  List<Widget> _scope(Packet m, {bool expanded = true}) {
    final practice = m['practice'] == true;
    final channels = m.strings('channels');
    final docs = m.strings('docs');
    return [
      Text(m.str('role'), style: label),
      const SizedBox(height: 6),
      if (expanded)
        Text(practice ? '练习主持 · 手动开始，提交或跳过才追问。' : '只在点名时回答。仅记录时不调用模型。',
            style: note),
      Text(practice ? '可见 · 已提交的回答' : '可见 · 发给它的消息', style: note),
      if (m.str('topic').isNotEmpty) Text('主题 · ${m.str('topic')}'),
      if (m.str('history').isNotEmpty) Text('摘录 · ${m.str('history')}'),
      for (final id in docs)
        Text(
            '资料 · ${s.files.confirmed.where((d) => d.id == id).firstOrNull?.label ?? '已撤回'}'),
      if (channels.isNotEmpty) ...[
        Text('后续转写 · ${channels.map((c) => _sources[c]).join('、')}'),
        if (expanded) const Text(_sourceNotice, style: note),
        if (s.practiceOpen)
          Text('练习期间暂停共享。', style: note.copyWith(color: rust)),
      ],
      const SizedBox(height: 8),
      if (expanded) const Text('暂停或请离会停止当次输出和朗读。已发送的内容无法收回。', style: note),
      if (expanded)
        const Text('私聊、求助和草稿不共享。成员使用独立线程，沿用 Codex 账号级指令，计入用量。', style: note),
      if (practice && m['phase'] != 'ended')
        Text(_practiceNotice, style: note.copyWith(color: rust)),
      const SizedBox(height: 12),
    ];
  }

  void invite() {
    var name = '', role = '', topic = '', history = '';
    var practice = false, options = false;
    var version = 0;
    final channels = <String>{}, docs = <String>{};
    int? docsRevision;
    Packet? preview;
    sheet('invite', '邀请成员', (refresh, close) {
      final pending = s.roomPending('join');
      final request = preview;
      final available = s.files.confirmed.where(
          (d) => d.error.isEmpty && d.kind != 'private' && d.kind != 'prep');
      final stale = docs.isNotEmpty && docsRevision != s.files.revision ||
          request != null && request['revision'] != s.files.revision ||
          !docs.every((id) => available.any((d) => d.id == id));
      final conflict = practice && host != null;
      final canJoin = !pending &&
          !s.blocked &&
          !stale &&
          !conflict &&
          s.publication == null &&
          !s.invalidContext &&
          !s.files.hasDraft;
      final warnings = [
        if (conflict) '请先请离本场练习主持。',
        if (stale) '资料已变化，请重新选择并核对。',
        if (s.publication != null || s.invalidContext || s.files.hasDraft)
          '请先确认本场资料。',
      ];
      Future<void> join(Packet data) async {
        if (!canJoin ||
            s.roomPending('join') ||
            data['revision'] != s.files.revision) return;
        if (await s.room('join', data) && mounted) close();
      }

      if (request != null) {
        return [
          Text(request.str('name'), style: label.copyWith(fontSize: 18)),
          ..._scope(request),
          for (final w in warnings) Text(w, style: note.copyWith(color: rust)),
          Wrap(alignment: WrapAlignment.end, spacing: 8, children: [
            Tap(
                '返回修改',
                pending
                    ? null
                    : () => refresh(() {
                          if (stale) docs.clear();
                          preview = null;
                        }),
                key: const Key('room-edit')),
            Tap(pending ? '正在加入…' : '确认加入',
                canJoin ? () => join(request) : null,
                key: const Key('room-join'), filled: true),
          ]),
        ];
      }

      Widget edit(
              String id, String hint, String value, ValueChanged<String> set,
              {int lines = 1}) =>
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: _PanelInput(
                this,
                value,
                (node, editor) => TextField(
                      key: Key('room-$id'),
                      readOnly: pending,
                      focusNode: node,
                      controller: editor,
                      minLines: 1,
                      maxLines: lines,
                      decoration: field(hint),
                      onEditingComplete: editor.clearComposing,
                      style: const TextStyle(fontSize: 14, height: 1.45),
                      onChanged: (v) => refresh(() => set(v)),
                    ),
                key: ValueKey((version, id))),
          );
      final tooLong = name.trim().runes.length > 40 ||
          role.trim().runes.length > 2000 ||
          topic.trim().runes.length > 2000 ||
          history.trim().runes.length > 12000;
      final expanded = practice ||
          topic.trim().isNotEmpty ||
          history.trim().isNotEmpty ||
          docs.isNotEmpty ||
          channels.isNotEmpty;
      return [
        if (s.formerMembers.isNotEmpty) ...[
          const Text('再次邀请 · 重新选择权限', style: note),
          Wrap(children: [
            for (final (i, m) in s.formerMembers.indexed)
              Tap(
                  m.str('name'),
                  pending
                      ? null
                      : () => refresh(() {
                            version++;
                            name = m.str('name');
                            role = m.str('role');
                            practice = m['practice'] == true;
                            options = practice;
                            topic = history = '';
                            docs.clear();
                            channels.clear();
                          }),
                  key: Key('room-reinvite-$i'),
                  hint: m.str('role'),
                  icon: Icons.person_add_alt_1_outlined,
                  small: true),
          ]),
        ],
        edit('role', '职责（必填）例如，检查工期风险', role, (v) => role = v, lines: 5),
        edit('name', '名字（选填，默认「成员」）', name, (v) => name = v),
        if (!options)
          Tap('共享与练习', pending ? null : () => refresh(() => options = true),
              key: const Key('room-options'),
              small: true,
              icon: Icons.expand_more)
        else ...[
          _check(
              'room-practice',
              '轮流练习',
              practice,
              (v) => refresh(() {
                    practice = v;
                    if (v) channels.clear();
                  }),
              subtitle: '由它提问，你决定何时交卷。'),
          const Divider(height: 20, color: line),
          const Text('额外共享 · 可选', style: label),
          const SizedBox(height: 6),
          edit('topic', '主题（最多 2000 字）', topic, (v) => topic = v, lines: 3),
          edit(
              'history', '粘贴允许分享的历史摘录（最多 12000 字）', history, (v) => history = v,
              lines: 4),
          for (final d in available)
            _check(
                'room-doc-${d.id}',
                d.label,
                docs.contains(d.id),
                stale
                    ? null
                    : (v) => refresh(() {
                          if (docs.isEmpty) docsRevision = s.files.revision;
                          if (v) {
                            docs.add(d.id);
                          } else {
                            docs.remove(d.id);
                          }
                        }),
                subtitle: '本场资料 · ${uses[d.kind] ?? d.kind}'),
          if (!practice) ...[
            for (final c in _sources.entries)
              _check(
                  'room-${c.key}',
                  '加入后的${c.value}转写',
                  channels.contains(c.key),
                  (v) => refresh(
                      () => v ? channels.add(c.key) : channels.remove(c.key))),
            const Text(_sourceNotice, style: note),
          ] else
            Text(_practiceNotice, style: note.copyWith(color: rust)),
        ],
        if (!expanded) const Text('只看发给它的消息，不共享历史、资料或转写。', style: note),
        for (final w in warnings) Text(w, style: note.copyWith(color: rust)),
        if (stale)
          Tap('清空资料选择', () => refresh(docs.clear),
              key: const Key('room-clear-docs')),
        if (tooLong)
          Text('名字最多 40 字，职责和主题各 2000 字，摘录 12000 字。',
              style: note.copyWith(color: rust)),
        const SizedBox(height: 10),
        Tap(
            pending
                ? '正在加入…'
                : expanded
                    ? '预览邀请'
                    : '加入',
            !canJoin ||
                    role.trim().isEmpty ||
                    tooLong ||
                    name.contains(RegExp(r'[\r\n]')) ||
                    stale
                ? null
                : () {
                    if (_dialogInputs.values.any((e) =>
                        e.value.isComposingRangeValid &&
                        !e.value.composing.isCollapsed)) return;
                    final Packet data = {
                      'name': name.trim().isEmpty ? '成员' : name.trim(),
                      'role': role.trim(),
                      'practice': practice,
                      'topic': topic.trim(),
                      'history': history.trim(),
                      'channels': channels.toList(),
                      'docs': docs.toList(),
                      'revision': s.files.revision,
                    };
                    if (expanded) {
                      refresh(() => preview = data);
                    } else {
                      join(data);
                    }
                  },
            key: Key(expanded ? 'room-preview' : 'room-join'),
            filled: true),
      ];
    }, width: 450);
  }
}

extension _Audience on _Desk {
  bool get writingAnswer => _room.answer != null;
  bool get addressed => !writingAnswer && s.targets.isNotEmpty;
  bool get hasRoom =>
      s.members.isNotEmpty ||
      addressed ||
      writingAnswer ||
      _room.helpDraft != null;
  bool get previousDraft => writingAnswer && _room.answer != _room.current;

  String _recipient(List<int> ids, int reply) {
    if (ids.isEmpty) return '仅自己 · Cue';
    final names = ids.map(s.memberLabel).join('、');
    if (reply == 0) return '$names · 仅记录';
    if (ids.length == 1) return names;
    return ids
        .map((id) => '${s.memberLabel(id)}${id == reply ? '（回答）' : ''}')
        .join('、');
  }

  Object _destination(List<int> ids, int reply, _Question? draft) =>
      draft ?? _AudienceKey(ids, reply);

  // 只在用户明确换接收者或切题时换编辑上下文，防止撤销/听写把私聊带给成员。
  void _switch(List<int> ids, int reply, {_Question? draft, _Question? help}) {
    if (composing || s.awaitingAcceptance || s.transition == 'reset') return;
    final old =
        _room.helpDraft ?? _destination(s.targets, s.replyTo, _room.answer);
    _room.helpDraft = help == null ? null : (help, 'help');
    final next = _room.helpDraft ?? _destination(ids, reply, draft);
    if (next != old) {
      if (input.text.isNotEmpty && (old is! _Question || old == _room.current))
        _room.drafts[old] = input.value;
      _replaceEditor(_room.drafts.remove(next) ?? TextEditingValue.empty);
    }
    _submittedDraft = null;
    _room.answer = draft;
    _room.help = help;
    s.address(ids, reply);
    restoreComposer();
  }

  void recipients() {
    var more = false;
    final selected = <int>{};
    var reply = 0;
    sheet('recipients', '发给谁', (refresh, close) {
      final canSwitch =
          !s.awaitingAcceptance && !composing && s.transition != 'reset';
      final available = s.canAddressMember;
      final candidates = s.members.any((m) => available(m.number('id')));
      final stale = selected.any((id) => !available(id));
      final multi = more && !stale;
      final valid = selected.isNotEmpty &&
          selected.every(available) &&
          (reply == 0 || selected.contains(reply));
      return [
        Wrap(alignment: WrapAlignment.spaceBetween, children: [
          Tap(
              '私聊 Cue',
              !canSwitch
                  ? null
                  : () {
                      _switch([], 0);
                      close();
                    },
              key: const Key('room-private'),
              icon: Icons.lock_outline,
              color: ink),
          if (candidates)
            Tap(
                multi ? '返回单选' : '更多',
                () => refresh(() {
                      more = !multi;
                      selected.clear();
                      reply = 0;
                      if (more &&
                          s.addressValid &&
                          s.targets.every(available)) {
                        selected.addAll(s.targets);
                        reply = s.replyTo;
                      }
                    }),
                key: const Key('room-more'),
                small: true,
                hint: multi ? '返回单选' : '多人讨论或仅记录'),
        ]),
        if (multi) const Text('多人回答只用本条消息，不带资料、转写或历史。', style: note),
        if (stale) const Text('成员已变更，请重新选择。', style: note),
        for (final m in s.members)
          Builder(builder: (_) {
            final id = m.number('id');
            final practice = m['practice'] == true;
            final paused = m['paused'] == true;
            final sources =
                m.strings('channels').map((c) => _sources[c]).join('、');
            final status = paused
                ? '已暂停'
                : practice
                    ? (m['phase'] == 'ended' ? '练习已结束' : '练习主持')
                    : m.number('busy') > 0
                        ? '处理中'
                        : sources.isNotEmpty
                            ? '${s.practiceOpen ? '暂停共享' : '点名可见'} · $sources'
                            : m.str('role');
            final current =
                s.addressValid && s.targets.length == 1 && s.replyTo == id;
            return Row(children: [
              if (multi && !practice)
                Checkbox(
                    key: Key('room-target-$id'),
                    value: selected.contains(id),
                    onChanged: !available(id)
                        ? null
                        : (v) => refresh(() {
                              if (v == true) {
                                selected.add(id);
                                if (selected.length == 1) reply = id;
                              } else {
                                selected.remove(id);
                                if (reply == id) reply = 0;
                              }
                            })),
              Expanded(
                  child: InkWell(
                key: Key(multi ? 'room-row-$id' : 'room-reply-$id'),
                onTap: !available(id) || multi || !canSwitch
                    ? null
                    : () {
                        if (!available(id)) return;
                        _switch([id], id);
                        close();
                      },
                child: Padding(
                    padding: const EdgeInsets.symmetric(vertical: 6),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(s.memberLabel(id),
                            style: label.copyWith(
                                color: !multi && current ? green : ink)),
                        Text(status,
                            style: note,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis),
                      ],
                    )),
              )),
              if (multi && available(id))
                Tap(
                    reply == id ? '已点名' : '点名',
                    () => refresh(() {
                          selected.add(id);
                          reply = id;
                        }),
                    key: Key('room-reply-$id'),
                    small: true,
                    color: reply == id ? green : soft),
              Tap('', () => details(id),
                  key: Key('room-detail-$id'),
                  hint: '成员详情 · ${s.memberLabel(id)}',
                  icon: Icons.more_horiz),
            ]);
          }),
        if (multi) ...[
          _check(
              'room-record',
              '仅记录 · 不请求回答',
              reply == 0 && selected.isNotEmpty,
              selected.isEmpty
                  ? null
                  : (v) => refresh(() => reply = v ? 0 : selected.first)),
          if (selected.isNotEmpty)
            Text('发给 ${_recipient(selected.toList(), reply)}',
                style: label.copyWith(color: green)),
          const SizedBox(height: 10),
          Tap(
              '确认接收者',
              !canSwitch || !valid
                  ? null
                  : () {
                      if (!selected.every(available)) return;
                      _switch(selected.toList(), reply);
                      close();
                    },
              key: const Key('room-apply'),
              filled: true),
        ],
        if (!canSwitch) const Text('请先完成输入或等待上一条回执。', style: note),
      ];
    }, width: 430);
  }

  Widget audienceBar() {
    if (writingAnswer || _room.help != null) return addressButton();
    return LayoutBuilder(builder: (_, space) {
      // 优先给当前去向留出可读宽度，额外目标始终可从同一个入口找到。
      final unit = MediaQuery.textScalerOf(context).scale(12);
      final slots = ((space.maxWidth - 12 * unit) / (9 * unit)).floor();
      final contacts = s.members.map((m) => m.number('id')).where((id) =>
          s.canAddressMember(id) &&
          !(s.addressValid && s.targets.length == 1 && s.replyTo == id));
      final routes = [if (addressed) 0, ...contacts];
      if (routes.isEmpty || slots < 1) return addressButton();
      final enabled =
          !composing && !s.awaitingAcceptance && s.transition != 'reset';
      return Row(children: [
        Flexible(flex: 2, child: addressButton()),
        for (final id in routes.take(slots))
          Flexible(
              child: Tap(
                  id == 0 ? '私聊 Cue' : s.memberLabel(id),
                  !enabled
                      ? null
                      : () {
                          if (id == 0 || s.canAddressMember(id))
                            _switch(id == 0 ? [] : [id], id);
                        },
                  key: Key('direct-$id'),
                  small: true,
                  hint: id == 0 ? '切回私聊' : '切换到 ${s.memberLabel(id)}',
                  shorter: [id == 0 ? '私聊' : '$id 号'])),
      ]);
    });
  }

  Widget addressButton() {
    if (_room.help != null) {
      return const Tap('仅自己 · 私聊 Cue', null,
          key: Key('room-address'),
          hint: '求助仅发给私人 Cue，回到作答后可切换接收者',
          small: true,
          icon: Icons.lock_outline,
          shorter: ['仅自己']);
    }
    final invalid = addressed && !s.addressValid;
    final sharing = !s.practiceOpen &&
        s.members.any(
            (m) => m['paused'] == false && m.strings('channels').isNotEmpty);
    final title = writingAnswer
        ? '仅自己 · 切回私聊'
        : invalid
            ? '切换收件人'
            : _recipient(s.targets, s.replyTo);
    return Tap(
      writingAnswer
          ? '切回私聊'
          : addressed
              ? title
              : sharing
                  ? '仅自己 · 转写有授权'
                  : '私聊 Cue',
      writingAnswer
          ? (composing || s.awaitingAcceptance ? null : () => _switch([], 0))
          : recipients,
      key: const Key('room-address'),
      hint: writingAnswer ? title : '$title · 选择接收者与管理成员',
      small: true,
      icon: writingAnswer || !addressed
          ? Icons.lock_outline_rounded
          : Icons.alternate_email,
      color: invalid
          ? rust
          : addressed
              ? green
              : ink,
      shorter: !addressed
          ? [
              if (sharing && !writingAnswer) '仅自己 · 转写',
              writingAnswer ? '私聊' : '仅自己'
            ]
          : invalid
              ? ['切换']
              : [
                  '${s.targets.join('、')}${s.replyTo == 0 ? ' · 仅记录' : s.targets.length == 1 ? ' 号' : ' · ${s.replyTo} 回答'}',
                  if (s.targets.length > 1)
                    '${s.targets.length} 人 · ${s.replyTo == 0 ? '仅记录' : '${s.replyTo} 回答'}',
                  '${s.targets.length} 人',
                ],
      trailing: tight || writingAnswer
          ? null
          : const Icon(Icons.expand_more, size: 14, color: soft),
    );
  }

  void details(int id) {
    var expanded = false;
    sheet('member', s.memberLabel(id), (refresh, close) {
      final m = s.member(id);
      if (m == null) return [const Text('成员已离开。', style: note)];
      final paused = m['paused'] == true;
      final pending =
          ['pause', 'resume', 'leave'].any((op) => s.roomPending(op, id));
      final practice = m['practice'] == true;
      Widget action(String op, String name) => Tap(
          name,
          pending || !s.roomAllowed(op)
              ? null
              : () async {
                  if (await s.room(op, {'id': id}) && mounted) close();
                },
          key: Key('room-$op-$id'),
          color: op == 'leave' ? rust : ink);
      return [
        if (paused) Text('已暂停接收', style: label.copyWith(color: rust)),
        if (practice) ...practiceDetails(m, close),
        ..._scope(m, expanded: expanded),
        if (m.number('busy') > 0)
          Tap('停止当次输出',
              () => s.room('cancel', {'id': id, 'serial': m.number('busy')}),
              key: Key('room-stop-$id'), icon: Icons.stop_rounded, color: rust),
        Wrap(alignment: WrapAlignment.end, children: [
          action(paused ? 'resume' : 'pause', paused ? '恢复接收' : '暂停接收'),
          action('leave', practice && m['phase'] != 'ended' ? '结束并请离' : '请离'),
        ]),
        Tap(expanded ? '收起详情' : '共享与用量详情',
            () => refresh(() => expanded = !expanded),
            key: Key('room-scope-$id'),
            small: true,
            icon: expanded ? Icons.expand_less : Icons.expand_more),
        if (id == _room.current?.id)
          for (final draft in _room.savedDrafts.entries.toList().reversed) ...[
            const Divider(height: 20, color: line),
            Text('第 ${draft.key} 题 · 未提交的改稿（仅自己可见）', style: label),
            SelectableText(draft.value,
                key: Key('practice-draft-$id-${draft.key}'), style: spoken),
          ],
      ];
    }, width: 430);
  }

  Widget memberAnswer(Entry e) {
    final id = e.memberId, serial = e.serial;
    final member = s.member(id);
    final readingNow = s.isReading(e);
    final visible = e.status != Status.withdrawn;
    final progress = e.progress.isNotEmpty
        ? e.progress
        : e.queued
            ? '排队中'
            : e.active && e.text.isEmpty
                ? '正在回复…'
                : '';
    final op = {'id': id, 'serial': serial};
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        const Icon(Icons.person_outline_rounded, color: green, size: 17),
        const SizedBox(width: 5),
        Expanded(
            child: Text(e.memberName, style: label.copyWith(color: green))),
        if (e.active)
          Tap(
              e.stopping
                  ? '停止中'
                  : e.queued
                      ? '取消排队'
                      : '停止回答',
              e.stopping ? null : () => s.room('cancel', op),
              key: Key('room-cancel-$serial'),
              color: rust,
              small: true,
              icon: Icons.stop_rounded),
      ]),
      if (visible && e.text.isNotEmpty)
        Padding(
            padding: const EdgeInsets.only(top: 5),
            child: SelectableText(e.text,
                key: Key('room-text-$serial'), style: spoken)),
      if (progress.isNotEmpty)
        Text(progress,
            style:
                note.copyWith(color: e.status == Status.failed ? rust : soft)),
      if (visible && !e.active)
        Wrap(crossAxisAlignment: WrapCrossAlignment.center, children: [
          if (e.text.isNotEmpty)
            Tap('', () => s.send('copy', {'text': e.text}),
                key: Key('room-copy-$serial'),
                icon: Icons.copy_rounded,
                hint: '复制原文',
                small: true),
          if (readingNow || s.canReadAloud(e))
            Tap(readingNow ? '停止朗读' : '朗读当前题目',
                readingNow ? s.stopReading : () => s.readAloud(e),
                key: Key('room-read-$serial'),
                icon:
                    readingNow ? Icons.stop_rounded : Icons.volume_up_outlined,
                small: true,
                color: readingNow ? rust : soft),
          if (e.retryable && member != null && member['paused'] != true)
            Tap(
                '重试',
                !s.roomAllowed('retry') ||
                        member.number('busy') != 0 ||
                        s.roomPending('retry', id)
                    ? null
                    : () => s.room('retry', op),
                key: Key('room-retry-$serial'),
                color: rust,
                small: true),
        ]),
    ]);
  }
}

extension _Practice on _Desk {
  bool _ready(Packet m) =>
      !s.blocked &&
      m['paused'] == false &&
      m.number('busy') == 0 &&
      !const [
        'begin',
        'submit',
        'skip',
        'review',
        'help',
        'retry',
        'pause',
        'leave'
      ].any((op) => s.roomPending(op, m.number('id')));

  bool get canAnswer {
    final m = host;
    return m != null &&
        _ready(m) &&
        writingAnswer &&
        _room.answer == _room.current &&
        !composing;
  }

  Future<bool> _practice(String op, Packet m) async {
    if (!_ready(m)) return false;
    return s.room(op, {
      'id': m.number('id'),
      'step': m.number('step'),
    });
  }

  // 交卷不走通用 send，也不由键盘、听写结束或切窗触发。
  Future<void> submitAnswer(_Question q) async {
    if (!canAnswer ||
        q != _room.current ||
        s.files.hasDraft ||
        s.skill.isNotEmpty ||
        input.text.trim().isEmpty) return;
    // ACK 只证明已接单。保留编辑器直到本题成功推进，失败时无需回填。
    // 绑定不可变编辑值的身份，删掉后重输同文也不能被旧结果清掉。
    final version = input.value;
    await s.submitPractice(q.id, q.step, version.text, () {
      if (q == _room.current) q.submitted = version;
    });
  }

  Future<void> askForHelp(_Question q) async {
    if (!canAnswer || q != _room.current || s.awaitingAcceptance) return;
    final ok = await _practice('help', host!);
    if (!mounted ||
        !ok ||
        !canAnswer ||
        q != _room.current ||
        s.awaitingAcceptance) return;
    _switch([], 0, help: q);
  }

  void _append(String text) {
    if (composing || text.trim().isEmpty) return;
    final value = input.text.isEmpty ? text : '${input.text}\n$text';
    input.value = TextEditingValue(
        text: value, selection: TextSelection.collapsed(offset: value.length));
    restoreComposer();
  }

  void chooseSpeech(_Question q) {
    final selected = <Entry, (int, String)>{};
    bool eligible(Entry e) =>
        e.role == Role.speech &&
        e.status == Status.done &&
        e.channel == 'mic' &&
        !e.suspectedEcho &&
        e.text.trim().isNotEmpty &&
        (!e.speakerConfirmed || e.speaker == 'me') &&
        _room.intervals.any((i) => i.contains(e));
    sheet('dictation', '选取麦克风口述', (refresh, close) {
      if (_room.current != q || _room.answer != q || !canAnswer) {
        return [const Text('题目或状态已变化，请返回核对。', style: note)];
      }
      final rows = s.entries.where(eligible).toList();
      bool valid() =>
          selected.isNotEmpty &&
          selected.keys.every((e) =>
              eligible(e) &&
              selected[e] == (e.revision, e.text) &&
              s.entries.contains(e));
      return [
        const Text('按收到定稿的时间列出，可能含迟到的口述。请本人核对说话人、题目和原文，勾选后加入草稿。', style: note),
        if (rows.isEmpty)
          Text(s.live ? '还没有可选的麦克风定稿。' : '开始听并启用麦克风后可选取口述。', style: label),
        for (final e in rows)
          _check(
              'practice-turn-${e.segment}-${e.id}',
              e.text,
              selected[e] == (e.revision, e.text),
              (v) => refresh(() {
                    if (v) {
                      selected[e] = (e.revision, e.text);
                    } else {
                      selected.remove(e);
                    }
                  })),
        if (selected.isNotEmpty && !valid())
          Tap('原话有变化，清空重选', () => refresh(selected.clear),
              key: const Key('practice-clear'), color: rust),
        const SizedBox(height: 10),
        Tap(
            '加入草稿',
            valid()
                ? () {
                    if (!canAnswer || q != _room.current || !valid()) return;
                    _append(rows
                        .where(selected.containsKey)
                        .map((e) => e.text)
                        .join('\n'));
                    close();
                  }
                : null,
            key: const Key('practice-insert'),
            filled: true),
      ];
    }, width: 460);
  }

  Widget _assistance(Packet m) {
    final steps = m.integers('helped');
    return Text(
        steps.isEmpty
            ? '本机尚无求助记录。'
            : '个人记录 · 第 ${steps.join('、')} 题曾求助，不计作独立作答。',
        style: note.copyWith(color: rust));
  }

  List<Widget> practiceDetails(Packet m, VoidCallback close) {
    final answering = m['phase'] == 'answering';
    final q = _room.current;
    Widget action(String op, String label) => Tap(
        label,
        !_ready(m) || q == null || _room.help != null
            ? null
            : () async {
                if (q != _room.current || !q.matches(m)) return;
                if (await _practice(op, m) && mounted) close();
              },
        key: Key('practice-$op'),
        color: rust);
    return [
      if (answering) ...[
        Text('第 ${m.number('step')} 题', style: label),
        SelectableText(m.str('question'), style: spoken),
      ] else if (m['phase'] == 'ended')
        const Text('练习已结束', style: label),
      if (answering) _assistance(m),
      if (answering) ...[
        const Text('跳过或复盘都不会提交本题草稿。复盘只依据已提交的回答。', style: note),
        if (m['id'] == q?.id && _room.savedDrafts.isNotEmpty)
          const Text('下方留稿仅供复制，结束或重置练习后清除。', style: note),
        if (_room.help != null) const Text('请先回到作答。', style: note),
        Wrap(children: [action('skip', '跳过本题'), action('review', '结束并复盘')]),
      ],
      const Divider(height: 20, color: line),
    ];
  }

  Widget practiceBar() {
    final m = host;
    if (m == null) return const SizedBox.shrink();
    final q = _room.current;
    final id = m.number('id');
    final paused = m['paused'] == true;
    final busy = m.number('busy') != 0;
    final helping = q != null && _room.help == q;
    final editing = q != null && _room.answer == q;
    final status = paused
        ? '练习暂停'
        : busy
            ? '生成中'
            : q == null
                ? '练习'
                : helping
                    ? '私下求助'
                    : '第 ${q.step} 题${m.integers('helped').contains(q.step) ? ' · 已求助' : ''}';
    final kept = _room.savedDrafts.isEmpty ? '' : ' · 有留稿';
    final label = '$status$kept · ${s.memberLabel(id)}';
    final available = _ready(m) && !s.awaitingAcceptance && !composing;
    return Row(children: [
      Expanded(
          child: Align(
              alignment: Alignment.centerLeft,
              child: Tap(label, () => details(id),
                  key: const Key('practice-details'),
                  hint: '$label · 查看题目、跳过或结束练习',
                  color: green,
                  small: true,
                  trailing:
                      const Icon(Icons.expand_more, color: green, size: 14)))),
      if (paused)
        Tap('恢复接收',
            s.roomAllowed('resume') ? () => s.room('resume', {'id': id}) : null,
            key: const Key('practice-resume'), small: true)
      else if (busy)
        Tap('停止',
            () => s.room('cancel', {'id': id, 'serial': m.number('busy')}),
            key: const Key('practice-stop'),
            small: true,
            color: rust,
            icon: Icons.stop_rounded)
      else if (q == null)
        Tap('开始练习', available ? () => _practice('begin', m) : null,
            key: const Key('practice-begin'), small: true, color: rust)
      else if (editing) ...[
        Tap('选口述', available ? () => chooseSpeech(q) : null,
            key: const Key('practice-mic'),
            icon: narrow ? null : Icons.mic_none_rounded,
            small: true),
        Tap('私下求助', available ? () => askForHelp(q) : null,
            key: const Key('practice-help'),
            icon: narrow ? null : Icons.lock_outline,
            small: true),
      ] else ...[
        if (helping && !addressed)
          Tap(
              '引用题干',
              available
                  ? () {
                      if (_room.help == q && !addressed && !writingAnswer)
                        _append(q.text);
                    }
                  : null,
              key: const Key('practice-quote'),
              small: true),
        Tap(
            helping ? '回到作答' : '作答',
            available
                ? () {
                    if (_room.current != q || composing || s.awaitingAcceptance)
                      return;
                    _switch([], 0, draft: q);
                  }
                : null,
            key: Key(helping ? 'practice-return' : 'practice-answer'),
            small: true,
            color: rust),
      ],
    ]);
  }

  Widget practiceSubmit(bool hasText) {
    final q = _room.answer;
    final pending = s.roomPending('submit', q?.id);
    if (previousDraft && !hasText) return const SizedBox.shrink();
    return Tap(
        previousDraft
            ? '已结束'
            : pending
                ? '确认中'
                : '答完了',
        canAnswer &&
                !s.files.hasDraft &&
                s.skill.isEmpty &&
                hasText &&
                q != null
            ? () => submitAnswer(q)
            : null,
        key: const Key('practice-submit'),
        filled: true,
        hint: '只提交本题作答给练习主持');
  }
}
