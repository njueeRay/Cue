import 'dart:math' as math;

import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart' show ScrollDirection;
import 'package:flutter/services.dart';

import 'bridge.dart';
import 'materials.dart';
import 'response.dart';
import 'session.dart';
import 'style.dart';
import 'timeline.dart';

part 'composer.dart';
part 'feed.dart';
part 'panels.dart';
part 'speech.dart';
part 'room_ui.dart';

class CueDesk extends StatefulWidget {
  const CueDesk({super.key, required this.session});
  final CueSession session;
  @override
  State<CueDesk> createState() => _Desk();
}

class _Desk extends State<CueDesk> {
  CueSession get s => widget.session;
  Duration? _answerTime;
  void _released(PointerUpEvent event) {
    // Flutter macOS 的指针时间与 Carbon 都来自系统单调时钟。
    // 仅供本次同步手势分派使用，取消或键盘激活不能借用旧点击。
    _answerTime = event.timeStamp;
    Future.microtask(() => _answerTime = null);
  }

  void _answerLatest() {
    final time = _answerTime;
    s.ask(
        'latest',
        null,
        time == null || time == Duration.zero
            ? null
            : time.inMicroseconds / Duration.microsecondsPerSecond);
  }

  TextEditingController input = TextEditingController();
  final _dialogInputs = <FocusNode, TextEditingController>{};
  FocusNode focus = FocusNode();
  String? _submittedDraft;
  final _room = _RoomEditor();
  bool get composing =>
      input.value.isComposingRangeValid && !input.value.composing.isCollapsed;
  GlobalKey<_FeedState> _feed = GlobalKey<_FeedState>();
  bool reading = false, narrow = false, short = false, tight = false;
  bool get preparing => s.inSession && s.chat != null && !s.chat!.live;
  final _panels = <Object, String>{};
  String get panel => _panels.values.lastOrNull ?? '';
  late int _length;
  @override
  void initState() {
    super.initState();
    _length = s.entries.length;
    _room.observe(s, input);
    s.shortcut = handle;
    // 发送后只要有新的输入（包括删掉又重输同一句、重新组字），旧回执就不再清空草稿。
    input.addListener(_draftChanged);
    s.accepted = (text) {
      if (_submittedDraft?.trim() == text) input.clear();
      _submittedDraft = null;
    };
    s.reveal = (row) => _feed.currentState?.go(row);
    s.addListener(_changed);
    FocusManager.instance.addEarlyKeyEventHandler(_escape);
  }

  void _draftChanged() {
    if (input.text != _submittedDraft || composing) _submittedDraft = null;
  }

  // 只有 reset 成功回执才换编辑上下文。sid 还会随开听、恢复而改变。
  // 旧平台连接和可能在途的粘贴只能写入旧 controller，撤销栈随旧子树卸载。
  void _resetConversation() {
    _room.reset();
    _replaceEditor(TextEditingValue.empty);
    _feed = GlobalKey<_FeedState>();
    reading = false;
  }

  void _replaceEditor(TextEditingValue value) {
    final oldInput = input..removeListener(_draftChanged);
    final oldFocus = focus;
    _submittedDraft = null;
    input = TextEditingController.fromValue(value)..addListener(_draftChanged);
    focus = FocusNode();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      oldInput.dispose();
      oldFocus.dispose();
    });
  }

  void _changed() {
    if (!mounted) return;
    _room.observe(s, input);
    if (!s.awaitingAcceptance) _submittedDraft = null;
    if (_length != s.entries.length) {
      _length = s.entries.length;
      if (s.entries.isEmpty) reading = false;
    }
    setState(() {});
  }

  @override
  void dispose() {
    FocusManager.instance.removeEarlyKeyEventHandler(_escape);
    s.removeListener(_changed);
    s.shortcut = null;
    s.accepted = null;
    s.reveal = null;
    focus.dispose();
    input.dispose();
    super.dispose();
  }

  // 要先于 Dialog 的默认 DismissIntent 处理，避免组字时连弹窗一起关掉。
  KeyEventResult _escape(KeyEvent event) {
    if (!mounted || event.logicalKey != LogicalKeyboardKey.escape)
      return KeyEventResult.ignored;
    final keys = HardwareKeyboard.instance;
    if (keys.isAltPressed ||
        keys.isMetaPressed ||
        keys.isShiftPressed ||
        keys.isControlPressed) {
      return KeyEventResult.ignored;
    }
    final active = FocusManager.instance.primaryFocus;
    final value = active == focus ? input.value : _dialogInputs[active]?.value;
    if (value != null &&
        value.isComposingRangeValid &&
        !value.composing.isCollapsed) {
      // macOS 的编辑快捷键会截断 Flutter 路由并把 Esc 交还系统输入法。
      return Theme.of(context).platform == TargetPlatform.macOS
          ? KeyEventResult.ignored
          : KeyEventResult.handled;
    }
    // 长按不能穿透已关闭的弹窗，也不能连续中断两路。
    if (event is! KeyDownEvent) return KeyEventResult.handled;
    if (Navigator.of(context).canPop()) {
      Navigator.of(context).maybePop();
      return KeyEventResult.handled;
    }
    if (s.readingToken.isNotEmpty) {
      s.stopReading();
      return KeyEventResult.handled;
    }
    if (s.selectedSpeech.isNotEmpty) {
      s.clearSelection();
      return KeyEventResult.handled;
    }
    if (s.cue == null && s.chat == null && !s.waiting)
      return KeyEventResult.ignored;
    handle('cancel');
    return KeyEventResult.handled;
  }

  // 回看和跟随只改变视口。不能通过 unpin 改写正在生成的目标。
  void followLatest() => _feed.currentState?.bottom();

  void dismissAll() => Navigator.of(context).popUntil((r) => r.isFirst);

  // 附件条和弹窗会在下一帧更新。在主路由恢复后再聚焦，避免截走弹窗输入。
  void restoreComposer() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted ||
          panel.isNotEmpty ||
          s.phase == 'error' ||
          ModalRoute.isCurrentOf(context) != true ||
          focus.hasPrimaryFocus) return;
      focus.requestFocus();
    });
    WidgetsBinding.instance.ensureVisualUpdate();
  }

  void handle(String action) {
    switch (action) {
      case 'reset':
        _resetConversation();
        dismissAll();
        restoreComposer();
      case 'fatal':
      case 'stopped':
        dismissAll();
      case 'settings':
        if (panel != 'settings') settings();
      case 'import':
        if (!s.canSubmit) return s.alert('正在切换状态，请稍后再导入。');
        s.send('import');
      case 'attachments':
        restoreComposer();
      case 'new':
        if (!s.idle || s.saving || s.testing) return s.alert('请先结束收音或等待保存完成。');
        if (panel != 'new') fresh();
      case 'history':
        if (!s.idle && s.phase != 'paused') return s.alert('暂停或停听后可查看本机记录。');
        s.send('history');
      case 'historyReady':
        if (panel != 'history') archive();
      case 'cancel':
        if (s.cue != null) {
          s.cancel('cue');
        } else if (s.chat != null || s.waiting) {
          s.cancel('chat');
        } else if (panel.isNotEmpty) {
          Navigator.of(context).maybePop();
        }
      case 'compact':
        if (s.connected && s.phase != 'error') s.setCompact(!s.compact);
      case 'listen':
        if (s.transition.isNotEmpty || s.phase == 'draining')
          return s.alert('正在切换状态，请稍后重试。');
        if (s.testing) {
          s.send('endTest');
        } else if (s.live) {
          s.command('pause');
        } else if (s.phase == 'paused') {
          s.command('resume');
        } else if (!s.blocked &&
            !s.saveFailed &&
            !s.saving &&
            panel != 'sound') {
          sound();
        }
    }
  }

  Widget menu() => PopupMenuButton<String>(
        tooltip: '更多',
        color: paper,
        iconSize: 20,
        padding: EdgeInsets.zero,
        constraints: const BoxConstraints(minWidth: 174),
        style: IconButton.styleFrom(
            minimumSize: const Size(30, 30), fixedSize: const Size(30, 30)),
        icon: const Icon(Icons.more_horiz_rounded, color: soft),
        onSelected: (action) {
          switch (action) {
            case 'pin':
              s.pinned = !s.pinned;
              s.setCompact(s.compact);
            case 'manual':
              manual();
            case 'files':
              documents();
            case 'sounds':
              sound();
            case 'exportDiagnostics':
              s.send('exportDiagnostics');
            case 'follow':
              followLatest();
            default:
              handle(action);
          }
        },
        itemBuilder: (_) => [
          for (final entry in <String, String>{
            'compact': s.compact ? '退出小窗' : '进入小窗',
            if (s.compact) 'pin': s.pinned ? '取消置顶' : '置顶小窗',
            if (s.live) 'manual': '补录原话',
            if (s.queued > 0 && s.canAsk) 'follow': '跟随最新原话',
            'files': '本场资料',
            'settings': '模型与设置',
            if (!s.inSession) 'sounds': '音源与试音',
            if (s.idle || s.phase == 'paused') 'history': '本机记录',
            'exportDiagnostics': '导出诊断…',
            if (s.idle) 'new': '新建对话',
          }.entries)
            PopupMenuItem(
                value: entry.key,
                height: 36,
                child: Text(entry.value, style: const TextStyle(fontSize: 14))),
        ],
      );

  Widget header() {
    final connected = s.connected && s.phase != 'error';
    final live = s.inSession;
    final paused = s.phase == 'paused';
    final statusColor = s.soundStatus == '音源异常' ? rust : green;
    final title = !s.connected
        ? '正在连接…'
        : !connected
            ? '连接已断开'
            : s.conversationTitle;
    return Container(
        constraints: BoxConstraints(minHeight: short ? 40 : 60),
        padding:
            EdgeInsets.only(left: narrow ? 12 : 22, right: narrow ? 6 : 14),
        decoration: const BoxDecoration(
            border: Border(bottom: BorderSide(color: line))),
        child: Row(children: [
          if (!tight || !live) ...[
            Wave(size: short ? 18 : 22),
            const SizedBox(width: 7),
          ],
          Text('Cue',
              textScaler: TextScaler.noScaling,
              style: wordmark.copyWith(fontSize: short ? 23 : 28)),
          SizedBox(width: narrow ? 5 : 16),
          if (!live || !narrow)
            Expanded(
                child: title.isEmpty
                    ? const SizedBox.shrink()
                    : Container(
                        decoration: const BoxDecoration(
                            border: Border(left: BorderSide(color: edge))),
                        padding: EdgeInsets.only(left: narrow ? 6 : 14),
                        child: Text(title,
                            style: note.copyWith(fontSize: 13),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis))),
          if (live) ...[
            Flexible(
                fit: FlexFit.tight,
                child: Align(
                    alignment: Alignment.centerRight,
                    child: Tap(s.soundStatus, metersPanel,
                        color: statusColor,
                        small: narrow,
                        hint: '现场音源 · ${s.soundStatus}',
                        leading:
                            Icon(Icons.circle, size: 7, color: statusColor)))),
            Tap(
                narrow
                    ? ''
                    : paused
                        ? '继续'
                        : '暂停',
                s.blocked ? null : () => s.command(paused ? 'resume' : 'pause'),
                hint: paused ? '继续收音' : '暂停收音',
                icon: paused ? Icons.play_arrow_rounded : Icons.pause_rounded,
                small: narrow),
            Tap(
                '停听',
                s.blocked && s.transition != 'pause'
                    ? null
                    : () => s.command('stop'),
                key: const Key('stop'),
                small: narrow,
                color: ink),
          ] else
            Tap(
                '开始听',
                s.blocked || s.saving || s.saveFailed
                    ? null
                    : () => handle('listen'),
                key: const Key('listen'),
                color: rust,
                leading: const Wave(size: 16)),
          if (s.readingToken.isNotEmpty)
            Tap(narrow ? '' : '停止朗读', s.stopReading,
                key: const Key('room-stop-reading'),
                hint: '停止朗读',
                icon: Icons.stop_circle_outlined,
                color: rust),
          if (connected) menu(),
        ]));
  }

  Widget banner() {
    final unavailable = s.hotkeyOK == false && s.live && s.hotkey != 'off';
    final missing = s.model.isNotEmpty &&
        s.models.isNotEmpty &&
        !s.models.any((m) => m['id'] == s.model);
    final msg = s.notice.isNotEmpty
        ? s.notice
        : s.saving
            ? '正在保存本机转写…'
            : s.saveFailed
                ? '未能保存本段转写。'
                : unavailable
                    ? '回答快捷键不可用，请更换组合。'
                    : missing
                        ? '所选模型已不在目录中，请刷新或重选。'
                        : s.auth;
    if (msg.isEmpty) return const SizedBox.shrink();
    return ColoredBox(
        color: wash,
        child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12),
            child: Row(children: [
              Expanded(
                  child: Tooltip(
                      message: msg,
                      child: Text(msg,
                          maxLines: short ? 1 : 2,
                          overflow: TextOverflow.ellipsis,
                          style: note.copyWith(color: rust)))),
              if (s.saveFailed && !s.saving)
                Tap('重试保存', () => s.send('retrySave'),
                    small: true, color: rust),
              if (unavailable || missing || s.auth.isNotEmpty)
                Tap('设置', settings, small: true),
              if (s.notice.isNotEmpty && s.phase != 'error')
                Tap('', () => s.alert(''), icon: Icons.close, hint: '关闭提示'),
            ])));
  }

  @override
  Widget build(BuildContext context) {
    final size = MediaQuery.sizeOf(context);
    // 字体放大后按剩余的文字列宽收起装饰，保留实时状态与操作。
    final scale =
        math.max(1.0, MediaQuery.textScalerOf(context).scale(13) / 13);
    narrow = size.width < 470 * scale;
    tight = size.width < 380 * scale;
    short = size.height < 470 * scale;
    return Scaffold(
        body: SafeArea(
            child: Column(children: [
      header(),
      banner(),
      Expanded(child: _Feed(key: _feed, desk: this)),
      if (s.phase != 'error')
        Align(
            alignment: Alignment.center,
            child: ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: conversationWidth),
                child: TextFieldTapRegion(
                    key: ObjectKey(input), child: composer()))),
    ])));
  }
}
