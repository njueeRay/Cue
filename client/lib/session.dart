import 'dart:async';

import 'package:flutter/foundation.dart';

import 'bridge.dart';
import 'materials.dart';
import 'timeline.dart';

part 'room_session.dart';

const speakers = {'me': '我', 'other': '对方', 'room': '混合声'};
const effortNames = {
  '': '默认',
  'none': '关闭',
  'minimal': '极低',
  'low': '低',
  'medium': '中',
  'high': '高',
  'xhigh': '超高',
  'max': '最高'
};
const shortcuts = {
  'ctrlOptionSpace': '⌃⌥空格',
  'ctrlOptionReturn': '⌃⌥回车',
  'off': '关闭快捷键'
};

class CueSession extends ChangeNotifier {
  CueSession(this._send);
  final Sender _send;
  bool _disposed = false;
  _Room _room = _Room();
  void _roomChanged() {
    if (!_disposed) notifyListeners();
  }

  int _draftAddress = 0;
  void _acceptDraft(String text) {
    if (_draftAddress == _room.addressVersion) accepted?.call(text);
  }

  String phase = 'connecting', conversation = '', transition = '';
  String _noticeText = '';
  bool _transitionNotice = false;
  String get notice => _noticeText;
  set notice(String text) {
    _noticeText = text;
    _transitionNotice = false;
  }

  int sid = 0, segment = 0, _sequence = 0;
  String get _request => 'flutter-${++_sequence}';
  bool get connected => phase != 'connecting';
  bool get live => phase == 'live';
  bool get idle => phase == 'setup' || phase == 'stopped';
  bool get inSession => live || phase == 'paused' || phase == 'draining';
  bool get blocked =>
      transition.isNotEmpty || !(idle || live || phase == 'paused') || testing;
  bool get starting => transition == 'start' || transition == 'resume';
  bool get canSubmit => !blocked || starting;
  bool get awaitingAcceptance =>
      publication != null || waiting || steering || roomPending('send');
  // steer 只支持文字，禁止把仍在读取或准备留给下一轮的附件与提问拆开。
  bool get attachmentsOnHold =>
      files.reading || (chat != null && files.staged.isNotEmpty);
  final _afterStart = <(String, Packet)>[];
  bool get canAsk => !blocked && inSession && publication == null;
  final _timeline = Timeline();
  List<Entry> get entries => _timeline.entries;
  List<List<Entry>> get paragraphs => _timeline.paragraphs;
  Entry headOf(Entry row) => _timeline.headOf(row);
  Duration? elapsedFor(Entry row) => _timeline.elapsedFor(row);
  Entry? turn(int part, int id) => _timeline.turn(part, id);
  ({Entry row, String title})? _titleRevision;
  static String _firstLine(String text) =>
      text.split(RegExp(r'[，。？！!?\r\n]')).first.trim();
  String get conversationTitle =>
      _titleRevision?.title ??
      _firstLine(
          entries.where((e) => e.role == Role.user).firstOrNull?.text ?? '');
  Entry? chat, cue, retry, latestAnswer;
  int _chatSerial = -1, _cueSerial = -1, focus = 0, queued = 0;
  String _chatRequest = '';
  int? _chatRevision;
  // 同一 serial 的更正可以替换执行。只记已见 ID，不保存已结束的检索内容。
  final _seenSearchPlans = <String>{};
  ({int serial, String request, String text})? _steer;
  Job? _job;
  bool get waiting => _job != null;
  bool get steering => _steer != null;
  bool compact = false, pinned = true, stoppingChat = false;
  bool saving = false, saveFailed = false, disclosed = false;
  String source = 'text',
      remote = 'tencent',
      language = 'zh',
      hotkey = 'ctrlOptionSpace';
  bool mic = true, testing = false, closing = false;
  bool? meeting, hotkeyOK;
  String micAccess = '';
  final audio = <String, Packet>{};
  final meters = ValueNotifier<Map<String, double>>({});
  String get selection =>
      remote == 'off' ? (mic ? 'mic' : 'text') : (mic ? 'both' : 'system');
  String get scope => remote == 'tencent' ? 'tencent' : 'system';
  Packet get sound =>
      {'source': selection, 'scope': scope, 'language': language};
  String get sourceLabel => source == 'text'
      ? '仅文字'
      : source == 'mic'
          ? '麦克风'
          : '${scope == 'tencent' ? '腾讯会议' : '系统声'}${source == 'both' ? '与麦克风' : ''}';
  bool get soundBlocked =>
      (remote == 'tencent' && meeting == false) ||
      (mic && micAccess == 'denied');
  String get soundStatus {
    if (phase == 'draining') return '收尾中';
    if (phase == 'paused') return '已暂停';
    if (source == 'text') return '仅文字';
    if (audio.values
        .any((a) => ['error', 'ended', 'stall'].contains(a['state'])))
      return '音源异常';
    if (audio.isEmpty || audio.values.any((a) => a['state'] != 'running'))
      return '连接中';
    return '正在听';
  }

  String model = '',
      effort = '',
      preference = '',
      auth = '',
      skill = '',
      skillStatus = '',
      catalogError = '';
  int _optionsPending = 0;
  bool keep = false;
  List<Packet> models = [], skills = [], history = [];
  String preferred = '';
  Packet? get defaultModel => models
      .where((m) =>
          preferred.isNotEmpty ? m['id'] == preferred : m['default'] == true)
      .firstOrNull;
  Packet? record;
  Materials files = Materials();
  Publication? publication;
  // 只约束确认资料后附带的那次提问。停听不阻止回执更新已确认资料。
  bool? _publicationLive;
  bool invalidContext = false;
  Packet get options => {
        'model': model,
        'effort': effort,
        'preference': preference,
        'keep': keep
      };
  String description([Packet frame = const {}]) {
    final id = frame.str('model', model);
    final selected = id.isEmpty
        ? defaultModel
        : models.where((m) => m['id'] == id).firstOrNull;
    final name = selected?.str('name') ?? '';
    final label = name.isNotEmpty ? name : selected?.str('id') ?? id;
    // 选择器读目录，已发出的回答只读自己的回执。不能把默认值写成显式偏好。
    var depth = frame.str('effort', effort);
    if (frame.isEmpty && depth.isEmpty && selected != null) {
      depth = selected.str('defaultEffort');
      if (inSession && id.isEmpty) {
        final liveDepth = selected.str('liveEffort', depth);
        if (liveDepth != depth && liveDepth.isNotEmpty) {
          return '$label · 默认 · 私聊 ${effortNames[depth] ?? depth} / 回答 ${effortNames[liveDepth] ?? liveDepth}';
        }
      }
    }
    return [
      label.isEmpty ? 'Codex 默认' : label,
      if (id.isEmpty && label.isNotEmpty) '默认',
      if (depth.isNotEmpty) effortNames[depth] ?? depth
    ].join(' · ');
  }

  void Function(String)? shortcut;
  void Function(String)? accepted;
  void Function(Entry)? reveal;

  void alert(String message) {
    notice = message;
    notifyListeners();
  }

  Future<void> send(String cmd, [Packet args = const {}]) async {
    // 原生和引擎都丢弃旧 sid。同一对话的操作等换代完成后再绑定 sid。
    if (starting && cmd == 'history') {
      alert('请在暂停或停听后查看本机记录。');
      return;
    }
    if (starting &&
        cmd != transition &&
        cmd != 'stop' &&
        cmd != 'stopReading') {
      _afterStart.add((cmd, args));
      return;
    }
    if (transition == 'reset' && cmd != 'reset' && cmd != 'stopReading') {
      alert('正在新建对话，请稍后重试。');
      return;
    }
    final generation = sid;
    try {
      await _send({...args, 'cmd': cmd, 'sid': generation});
    } on Exception {
      if (_disposed || generation != sid) return;
      if (cmd == 'readAloud') {
        receive(
            {'event': 'reading', 'token': args['token'], 'state': 'failed'});
        return;
      }
      if (cmd == 'testSound') testing = false;
      if (cmd == 'options') _optionsPending = 0;
      if (cmd == 'compact') compact = !compact;
      if (cmd == 'cancel') {
        final row = args['lane'] == 'chat' ? chat : cue;
        if (row == null ||
            (args['operationId'] != null
                ? !row.matchesOperation(args)
                : row.serial != args['serial'])) return;
        row.stopping = false;
        if (args['lane'] == 'chat') stoppingChat = false;
      }
      receive({
        'event': 'notice',
        'requestId': args['requestId'],
        'message': '发送失败，请检查桌面连接。'
      });
    }
  }

  void _flushAfterStart() {
    if (starting || _afterStart.isEmpty) return;
    final pending = _afterStart.toList();
    _afterStart.clear();
    for (final (cmd, args) in pending) {
      if (cmd == 'chat') {
        // 开听期间的提交原本就要等 started。不能在开听失败后改走准备阶段。
        if (args['requestId'] != _chatRequest) continue;
        if (!live) {
          _chatRequest = '';
          _job = null;
          stoppingChat = false;
          notice = '草稿未发送，开听未完成。请核对后再发送。';
          continue;
        }
        send(cmd, {...args, 'expectedLive': inSession});
        continue;
      }
      if (cmd == 'steer' && args['requestId'] != _steer?.request) continue;
      if (cmd == 'cancel' && args['lane'] == 'chat' && !stoppingChat) continue;
      send(cmd, args);
    }
  }

  void setCompact(bool enabled) {
    if (starting || transition == 'reset') return alert('正在切换状态，请稍后再切换窗口。');
    compact = enabled;
    send('compact', {'enabled': enabled, 'value': enabled, 'pinned': pinned});
    notifyListeners();
  }

  void command(String cmd, [Packet args = const {}]) {
    if (blocked && !(cmd == 'stop' && transition == 'pause')) {
      return alert('正在切换状态，请稍后重试。');
    }
    // 先在原模式下接收准备任务，避免仅限准备的资料在换代后被排除。
    if ((cmd == 'start' || cmd == 'resume') &&
        (awaitingAcceptance || _room.requests.isNotEmpty)) {
      return alert('正在确认资料或消息，请在确认后再开听或继续。');
    }
    if (cmd == 'start' || cmd == 'resume' || cmd == 'reset') _stopReading();
    if (cmd == 'start') send('setHotkey', {'shortcut': hotkey});
    if (cmd == 'stop') _publicationLive = null;
    transition = cmd;
    send(cmd, args);
    notifyListeners();
  }

  void applyOptions(String next, String depth, String style, bool save) {
    if (transition == 'reset') return alert('正在新建对话，请稍后再应用设置。');
    if (style.runes.length > 2000) return alert('回答偏好最多 2000 字。');
    model = next;
    effort = depth;
    preference = style;
    if (idle && !starting && !saveFailed && !saving) keep = save;
    retry = null;
    _optionsPending++;
    send('options', options);
    notifyListeners();
  }

  void _initAudio(String input) {
    meters.value = {};
    audio.clear();
    if (input == 'text') return;
    for (final c in input == 'both' ? ['system', 'mic'] : [input]) {
      audio[c] = {'state': 'loading'};
    }
  }

  void start({bool test = false}) {
    if (!idle || blocked || soundBlocked || saving || saveFailed) return;
    if (test) {
      if (selection == 'text') return;
      _stopReading();
      testing = true;
      _initAudio(selection);
      send('testSound', sound);
      notifyListeners();
      return;
    }
    command('start', {...sound, ...options});
  }

  Entry? get candidate {
    final answer = cue ?? latestAnswer;
    final row = turn(segment, queued);
    if (!canReceiveCue ||
        answer == null ||
        answer.id == 0 ||
        row == null ||
        answer.segment == segment && answer.sourceIds.contains(row.id) ||
        row.manualOnly ||
        row.suspectedEcho ||
        row.speaker == 'me' && source != 'mic') return null;
    return row;
  }

  String quoteFor(Entry answer) {
    if (answer.status == Status.withdrawn || answer.id == 0) return '';
    final parts = <String>[];
    for (final (index, id) in answer.sourceIds.indexed) {
      final row = turn(answer.segment, id);
      if (row == null) return '';
      if (index < answer.sourceRevisions.length &&
          row.revision != answer.sourceRevisions[index]) return '原话已更正';
      parts.add(row.text);
    }
    return parts.join(' ');
  }

  bool _currentSpeech(Entry row) =>
      row.segment == segment && identical(row, turn(segment, row.id));

  bool canMerge(Entry row) =>
      canAsk &&
      _currentSpeech(row) &&
      row.groupStartId != null &&
      _timeline.canMerge(row);

  void splitBefore(Entry row) {
    if (canAsk && _currentSpeech(row) && headOf(row) != row) {
      send('correct', {'id': row.id, 'splitBefore': true});
    }
  }

  void mergeBefore(Entry row) {
    if (canMerge(row)) send('correct', {'id': row.id, 'splitBefore': false});
  }

  // 选中只是本地阅读动作，不能调用会清除当前回答的引擎 select。
  Entry? _anchor;
  bool _selectionSent = false;
  List<Entry> _selected = const [];
  List<int> _selectedRevisions = const [];
  List<Entry> get selectedSpeech => _selected;
  void selectSpeech(Entry row, {bool extend = false}) {
    if (!canAsk || !_currentSpeech(row)) return;
    final anchor = extend ? _anchor ?? row : row;
    final range = _timeline.range(anchor, row);
    if (range.isEmpty) return alert('请选择同一来源、同一采集段的连续原话。');
    _anchor = anchor;
    _selectionSent = false;
    _selected = List.unmodifiable(range);
    _selectedRevisions = [for (final e in range) e.revision];
    notifyListeners();
  }

  void _deselect() {
    _selectionSent = false;
    _anchor = null;
    _selected = const [];
    _selectedRevisions = const [];
  }

  void clearSelection() {
    _deselect();
    notifyListeners();
  }

  void askRange(Entry first, Entry last, {List<Entry>? visible}) {
    if (!_currentSpeech(first) || !_currentSpeech(last)) return;
    if (visible != null && !listEquals(visible, _timeline.range(first, last))) {
      return alert('原话范围已变化，请重新选择。');
    }
    ask('cue', last.id, null, 0, false, first.id);
  }

  void retryCue(Entry row) {
    if (row.role != Role.cue ||
        row.active ||
        row.status != Status.done && !row.retryable ||
        row.status == Status.withdrawn ||
        row.segment != segment ||
        !entries.contains(row)) return;
    if (row.id == 0) return ask('latest', null, null, 0, true);
    final first = turn(segment, row.sourceIds.firstOrNull ?? row.id);
    final last = turn(segment, row.id);
    if (first == null ||
        last == null ||
        !_matches(
            _timeline.range(first, last), row.sourceIds, row.sourceRevisions)) {
      return alert('原话已变化，请重新选择。');
    }
    ask(row.action, row.id, null, row.sourceSerial, true, first.id);
  }

  static bool _matches(List<Entry> rows, List<int> ids, List<int> revisions) =>
      listEquals(ids, [for (final row in rows) row.id]) &&
      (revisions.isEmpty ||
          listEquals(revisions, [for (final row in rows) row.revision]));

  void ask(
      [String action = 'latest',
      int? id,
      Object? pressed,
      int sourceSerial = 0,
      bool regenerate = false,
      int? startId]) {
    if (!canAsk) return;
    if (invalidContext) return alert('请先修正本场资料。');
    final selected = action == 'latest' && !regenerate && _selected.isNotEmpty;
    if (selected) {
      action = 'cue';
      id = _selected.last.id;
      startId = _selected.first.id;
    }
    List<Entry>? range;
    if (startId != null) {
      final first = turn(segment, startId);
      final last = id == null ? null : turn(segment, id);
      if (first == null || last == null) return alert('请重新选择本段原话。');
      range = _timeline.range(first, last);
      if (range.isEmpty ||
          selected &&
              (!listEquals(range, _selected) ||
                  !listEquals(_selectedRevisions,
                      [for (final e in range) e.revision]))) {
        return alert('原话范围或文字已变化，请重新选择。');
      }
      startId = range.first.id;
      id = range.last.id;
    }
    final prior = cue ?? latestAnswer;
    if (!regenerate &&
        prior != null &&
        !prior.stopping &&
        prior.sourceSerial == sourceSerial &&
        prior.segment == segment &&
        prior.action == action &&
        prior.id == id &&
        (range != null
            ? _matches(range, prior.sourceIds, prior.sourceRevisions)
            : sourceSerial > 0)) {
      if (selected) clearSelection();
      reveal?.call(prior);
      return;
    }
    // 最新题由引擎按原生时间锁定，客户端不能拿上一个 focus 猜测尾音。
    if (selected) _selectionSent = true;
    send('ask', {
      'action': action,
      if (id != null) 'id': id,
      if (range != null) ...{
        'startId': startId,
        'sourceIds': [for (final row in range) row.id],
        'sourceRevisions': [for (final row in range) row.revision],
      },
      if (pressed != null && action == 'latest') 'pressedAt': pressed,
      if (sourceSerial > 0) 'sourceSerial': sourceSerial,
      if (regenerate) 'regenerate': true
    });
  }

  // 首次确认空资料时，客户端的未知版本 -1 对应引擎的初始版本 0。
  bool _sameSearchRevision(int revision) =>
      _chatRevision == revision || _chatRevision == -1 && revision == 0;

  bool _searchInScope(Entry row) =>
      !_disposed &&
      identical(row, chat) &&
      row.active &&
      !row.stopping &&
      !steering &&
      idle &&
      !row.live &&
      !closing &&
      row.segment == segment &&
      _sameSearchRevision(files.revision) &&
      !invalidContext;

  void _offerSearch(Packet m) {
    final row = chat;
    if (row == null || m['serial'] is! int || m['serial'] != row.serial) return;
    final id = m.str('planId'), query = m.str('query');
    if (id.trim().isEmpty || query.trim().isEmpty) return;
    if (!_seenSearchPlans.add(id) || !_searchInScope(row)) return;
    row.searchPlan = (id: id, query: query);
  }

  void decideSearch(Entry row, String id, bool allow) {
    if (!_searchInScope(row) || row.searchPlan?.id != id) return;
    // 不随开听换代排队。开听失败或相同资料确认后原计划仍可决定。
    if (transition.isNotEmpty || publication != null) {
      return alert('正在切换状态或确认资料，请稍后再决定。');
    }
    // 发送之前消费，双击、切窗后的旧回调和发送失败都不重放决定。
    row.searchPlan = null;
    send(
        'searchDecision', {'serial': row.serial, 'planId': id, 'allow': allow});
    notifyListeners();
  }

  void cancel(String lane, [Entry? expected]) {
    final row = lane == 'chat' ? chat : cue;
    // 按钮持有绘制时的对象，快捷键作用于当前请求。
    if (expected != null && !identical(row, expected)) return;
    if (row == null && !(lane == 'chat' && waiting)) return;
    if (row?.stopping == true || (lane == 'chat' && stoppingChat)) return;
    row?.stopping = true;
    if (lane == 'chat') {
      stoppingChat = true;
      row?.searchPlan = null;
    }
    // chatPending 之前不知道 serial，先记下停止意图，不能误停另一条请求。
    if (row != null) {
      send('cancel', {
        'lane': lane,
        'serial': row.serial,
        if (row.operationId != null) 'operationId': row.operationId,
      });
    }
    notifyListeners();
  }

  void submit(String value) {
    if (!canSubmit) return alert('正在切换状态，请稍后再发送。');
    if (awaitingAcceptance) return alert('上一条仍在确认，请稍后再发送。');
    final text = value.trim();
    if (text.isEmpty) return;
    if (targets.isNotEmpty || !addressValid) return _submitRoom(text);
    if (attachmentsOnHold) return;
    _draftAddress = _room.addressVersion;
    if (text.runes.length > 6000) return alert('内容超过 6000 字，请分段发送。');
    if (chat != null) {
      if (stoppingChat) return;
      chat!.searchPlan = null;
      final pending = (serial: chat!.serial, request: _request, text: text);
      _steer = pending;
      notice = '';
      send('steer', {
        'serial': pending.serial,
        'requestId': pending.request,
        'text': pending.text
      });
      notifyListeners();
      return;
    }
    if (files.staged.any((d) => d.error.isNotEmpty))
      return alert('请先移除或重选导入失败的资料。');
    final job = Job(text, skill, files.staged.map((d) => d.id).toSet());
    if (files.staged.isNotEmpty || invalidContext) {
      publish(files.all.toList(), job);
    } else {
      _submit(job);
    }
  }

  bool _canRetry(Entry row) =>
      row.retryable &&
      row.live == inSession &&
      row.segment == segment &&
      _chatRevision == files.revision &&
      !invalidContext;

  void retryChat(Entry row) {
    if (chat != null ||
        waiting ||
        publication != null ||
        blocked ||
        !identical(row, retry) ||
        !_canRetry(row)) return;
    // 只有后端掌握原任务、已确认补充及其投递许可。不可把首问当作新任务重发。
    _submit(Job('', '', const {}, retry: row.serial, repeat: true));
  }

  void _submit(Job job) {
    _job = job;
    _chatRevision = files.revision;
    _chatRequest = _request;
    disclosed = true;
    notice = '';
    send('chat', {
      'requestId': _chatRequest,
      'expectedLive': inSession,
      if (files.revision >= 0) 'expectedRevision': files.revision,
      if (job.retry != null)
        'retry': job.retry
      else ...{'text': job.text, if (job.skill.isNotEmpty) 'skill': job.skill}
    });
    notifyListeners();
  }

  void changeDocument(Document d, [String? kind]) {
    if (publication != null) return;
    final index = files.staged.indexOf(d);
    if (index >= 0) {
      if (kind == null) {
        files.staged.removeAt(index);
      } else {
        files.staged[index] = d.classify(kind);
      }
      notifyListeners();
    } else if (files.confirmed.contains(d)) {
      publish([
        for (final old in files.confirmed)
          if (old != d) old else if (kind != null) old.classify(kind)
      ]);
    }
  }

  void publish(List<Document> docs, [Job? job]) {
    if (transition == 'reset') return alert('正在新建对话，请稍后再修改资料。');
    if (publication != null) return;
    final request = _request;
    publication = Publication(request, docs, job);
    _publicationLive = inSession || starting;
    send('context', {
      'goal': files.goal,
      'policy': files.policy,
      'requestId': request,
      'documents': docs.map((d) => d.data).toList()
    });
    notifyListeners();
  }

  void _context(Packet m) {
    final pending = publication;
    if (pending?.request != m['requestId'] &&
        (pending != null || m.str('requestId').startsWith('flutter-'))) return;
    final rev = m.number('rev', files.revision);
    if (rev < files.revision || m['documents'] is! List) return;
    final docs = m
        .rows('documents')
        .map((d) => Document.read(d, files.find(d.str('id'))))
        .toList();
    if (pending != null && !pending.matches(docs)) {
      publication = null;
      invalidContext = true;
      chat?.searchPlan = null;
      notice = '资料未全部确认，请核对用途后重新发送。';
      return;
    }
    for (final row in entries.where((e) => e.answer)) {
      if (files.confirmed.any((old) =>
          row.documents.contains(old.id) &&
          !docs.any((d) =>
              d.id == old.id &&
              d.name == old.name &&
              d.text == old.text &&
              d.kind != 'private' &&
              (!(row.live || row.role == Role.member) || d.kind != 'prep')))) {
        row.withdraw('资料已撤回或更改用途，相关内容已隐藏。');
      }
    }
    _dropWithdrawn();
    if (_room.reading?.status == Status.withdrawn) _stopReading();
    if (!_sameSearchRevision(rev)) chat?.searchPlan = null;
    if (files.revision != rev || pending != null) {
      retry = null;
      latestAnswer = null;
    }
    files.revision = rev;
    files.confirmed = docs;
    files.goal = m.str('goal', files.goal);
    files.policy = m.str('policy', files.policy);
    files.staged.removeWhere((e) => docs.any((d) => e.id == d.id));
    publication = null;
    invalidContext = false;
    final job = pending?.job;
    if (job != null) {
      if (_draftAddress != _room.addressVersion) {
        notice = '接收者已更改，草稿未发送。';
        return;
      }
      if (_publicationLive != inSession || blocked || closing) {
        notice = '草稿未发送，收音状态已变化。请核对资料用途后再发送。';
        return;
      }
      _submit(job);
    }
  }

  void _dropWithdrawn() {
    if (_titleRevision?.row.status == Status.withdrawn) _titleRevision = null;
    if (chat?.status == Status.withdrawn) {
      chat = null;
      stoppingChat = false;
      _steer = null;
    }
    if (cue?.status == Status.withdrawn) cue = null;
    if (retry?.status == Status.withdrawn) retry = null;
    if (latestAnswer?.status == Status.withdrawn) latestAnswer = null;
  }

  void _invalidated(Packet m) {
    final chats = (m['chatSerials'] as List?)?.toSet() ?? <int>{};
    final cues = (m['cueSerials'] as List?)?.toSet() ?? <int>{};
    for (final row in entries) {
      if ((row.role == Role.chat && chats.contains(row.serial)) ||
          (row.role == Role.cue && cues.contains(row.serial))) {
        row.withdraw(m.str('reason').startsWith('资料')
            ? '资料已变更，相关内容已隐藏。'
            : '原话已更正，相关内容已隐藏。');
      }
    }
    _dropWithdrawn();
  }

  void _beginChat(Packet m) {
    final serial = m.number('serial', -1);
    if (serial <= _chatSerial ||
        (_chatRequest != m['requestId'] &&
            (waiting || m.str('requestId').startsWith('flutter-')))) return;
    _chatSerial = serial;
    _seenSearchPlans.clear();
    // 旧协议也可能从宿主直接发起。客户端请求始终沿用提交时的资料版本。
    if (!waiting) _chatRevision = files.revision;
    chat?.stop();
    _steer = null;
    if (!waiting) stoppingChat = false;
    retry = null;
    final job = _job;
    final text = m.str('text', job?.text ?? '');
    if (job?.repeat != true) {
      entries.add(Entry(Role.user, segment, text,
          skill: m.str('skill', job?.skill ?? ''), documents: job?.ids ?? {}));
      if (job != null) {
        _acceptDraft(job.text);
        if (job.skill == skill) skill = '';
      }
    }
    final liveChat = m['live'] is bool ? m['live'] == true : inSession;
    chat = Entry(Role.chat, segment, '',
        live: liveChat,
        serial: serial,
        status: Status.writing,
        config: description(m),
        documents: files.dependencies(liveChat))
      ..progress = job?.repeat == true ? '正在重试…' : '正在回复…'
      ..stopping = stoppingChat;
    entries.add(chat!);
    _chatRequest = '';
    _job = null;
    if (stoppingChat) send('cancel', {'lane': 'chat', 'serial': serial});
  }

  void _acceptSteer(Packet m) {
    final row = chat, pending = _steer;
    if (row == null ||
        pending == null ||
        row.serial != pending.serial ||
        m['serial'] != pending.serial ||
        m['requestId'] != pending.request ||
        m['text'] != pending.text) return;
    _steer = null;
    // 重做检索仍使用同一条消息，普通原生补充则保留此前的活动和正文。
    if (m['resetActivity'] == true) {
      row.resetActivity();
      // 只有第一问（含重试）的更正会改变窗口标题，保留时间线里的原始提问。
      if (entries.where((e) => e.role == Role.user).take(2).length == 1) {
        final title = _firstLine(pending.text);
        _titleRevision = title.isEmpty ? null : (row: row, title: title);
      }
    } else {
      row.progress = '正在按补充调整…';
    }
    row.additions.add(pending.text);
    _acceptDraft(pending.text);
  }

  void _beginCue(Packet m) {
    final serial = m.number('serial', -1);
    if (!canReceiveCue || serial <= _cueSerial) return;
    final operation = m['operationId'];
    if (operation != null && operation is! int) return;
    final previous = cue;
    final target = m.number('focus');
    final locking = previous != null &&
        previous.id == 0 &&
        target > 0 &&
        previous.operationId == operation;
    // 已经取消或完成的操作，即使迟到的锁题帧带更高执行序号也不能重开。
    if (operation != null &&
        !locking &&
        entries.reversed.any((e) => e.operationId == operation)) return;
    var ids = m.integers('sourceIds');
    if (m['sourceIds'] == null && target > 0) ids = [target];
    final revisions = m.integers('sourceRevisions');
    if ((ids.lastOrNull ?? 0) != target ||
        m['sourceRevisions'] != null && revisions.length != ids.length) return;
    if (_transitionNotice) notice = '';
    _cueSerial = serial;
    focus = target;
    latestAnswer = null;
    if (_selectionSent && _matches(_selected, ids, revisions)) _deselect();
    final Entry row;
    if (locking) {
      row = previous;
      // 先显示等待，再让回答紧随刚定稿的原话。复用同一行作为滚动锚。
      final source = turn(segment, target);
      if (source != null && entries.indexOf(source) > entries.indexOf(row)) {
        entries.remove(row);
        entries.insert(entries.indexOf(source) + 1, row);
      }
    } else {
      previous?.stop();
      row = Entry(Role.cue, segment, '',
          live: true,
          operationId: operation as int?,
          sourceSerial: m.number('sourceSerial'),
          status: Status.writing,
          documents: files.dependencies(true));
      entries.add(row);
    }
    cue = row
      ..serial = serial
      ..id = target
      ..config = description(m)
      ..action = m.str('action', 'cue')
      ..sourceIds = ids
      ..sourceRevisions = revisions
      ..progress = target == 0 ? '正在识别最后一句…' : '正在回答…';
    // 旧协议只认 serial。等待时的停止先于定稿执行，锁题后须重绑一次。
    if (locking && row.stopping && operation == null) {
      send('cancel', {'lane': 'cue', 'serial': serial});
    }
  }

  bool get canReceiveCue => live || phase == 'paused';

  void _reset() {
    _endRoom();
    _room = _Room();
    _afterStart.clear();
    chat?.searchPlan = null;
    _seenSearchPlans.clear();
    _timeline.clear();
    _deselect();
    _titleRevision = null;
    chat = cue = retry = latestAnswer = null;
    _chatSerial = _cueSerial = -1;
    segment = focus = queued = _optionsPending = 0;
    phase = 'setup';
    source = 'text';
    language = 'zh';
    notice =
        transition = model = effort = preference = skill = _chatRequest = '';
    _steer = null;
    testing = saving = saveFailed =
        keep = disclosed = stoppingChat = invalidContext = closing = false;
    _job = null;
    publication = null;
    _publicationLive = null;
    _chatRevision = null;
    files = Materials();
    record = null;
    history = [];
    if (compact) setCompact(false);
    shortcut?.call('reset');
  }

  void _beginSegment(Packet m) {
    if (live) return;
    _stopReading();
    chat?.searchPlan = null;
    transition = '';
    if (m['aborted'] == true) {
      // 宿主已补发 stop，只接管新代次的收尾。
      segment = m.number('segment', segment);
      phase = 'draining';
      source = 'text';
      _initAudio('text');
      return;
    }
    notice = '';
    phase = 'live';
    source = m.str('source', selection);
    remote =
        source == 'text' || source == 'mic' ? 'off' : m.str('scope', scope);
    mic = source == 'both' || source == 'mic';
    _initAudio(source);
    retry = null;
    hotkeyOK = null;
    if (m['resumed'] != true) {
      latestAnswer = null;
      _deselect();
      segment = m.number('segment', segment + 1);
      focus = queued = 0;
      entries.add(Entry(Role.marker, segment, '开始听 · $sourceLabel'));
      if (!compact) setCompact(true);
    }
    if (closing) command('stop');
  }

  void _stopped(Packet m) {
    if (!inSession) return;
    transition = '';
    phase = m['paused'] == true ? 'paused' : 'stopped';
    // 停采不终结已锁题的回答。未定稿由引擎发 cancelled，明确停止仍绑定原操作。
    retry = null;
    _initAudio('text');
    if (!idle) {
      if (closing) command('stop');
      return;
    }
    closing = false;
    _publicationLive = null;
    queued = 0;
    _deselect();
    saving = m['saving'] == true;
    saveFailed = m['save_failed'] == true;
    final count = m.number('count', -1);
    entries.add(Entry(
        Role.marker,
        segment,
        [
          '已停听',
          if (count >= 0) '$count 条原话',
          if (m.str('saved').isNotEmpty) '已保存到本机'
        ].join(' · ')));
    if (m['timeout'] == true || m.number('asr_issues') > 0) {
      notice = '${notice}声音或识别曾中断，尾句可能不完整。';
    }
    if (compact) setCompact(false);
    shortcut?.call('stopped');
  }

  void _speech(Packet m) {
    if (!inSession) return;
    final t = packet(m['turn']);
    final id = t.number('id'),
        part = t.number('segment', m.number('segment', segment));
    if (id <= 0 || part != segment) return;
    if (m['event'] == 'turn' && _transitionNotice) notice = '';
    _timeline.speech(m, part, sid);
  }

  void _notice(Packet m) {
    if (m['code'] == 'tailWaiting') {
      final row = cue;
      if (row != null &&
          row.id == 0 &&
          !row.stopping &&
          row.matchesOperation(m) &&
          m['serial'] == row.serial) {
        row.progress = m.str('message', row.progress);
      }
      return;
    }
    final request = m['requestId'];
    if (request != null) {
      if (request is String && _room.requests.containsKey(request)) {
        _finishRoom(request, false, m.str('message'));
        return;
      }
      if (request == publication?.request) {
        publication = null;
        invalidContext = true;
        chat?.searchPlan = null;
      } else if (request == _chatRequest) {
        if (_job?.retry != null) retry = null;
        _chatRequest = '';
        _job = null;
        stoppingChat = false;
      } else if (request == _steer?.request) {
        if (m['serial'] != null && m['serial'] != _steer?.serial) return;
        _steer = null;
      } else {
        return;
      }
    } else if (phase != 'draining' &&
        m['name'] == null &&
        m['code'] != 'transition') {
      transition = '';
    }
    if (m['name'] != null) {
      files.add(m);
      shortcut?.call('attachments');
      return;
    }
    notice = m.str('message');
    _transitionNotice = m['code'] == 'transition';
  }

  void receive(Packet m) {
    if (_disposed || phase == 'error') return;
    final event = m.str('event');
    final next = m.number('sid', sid);
    final cid = m.str('conversation_id');
    if (next < sid ||
        (next > sid && !['hello', 'started', 'reset'].contains(event))) return;
    if (conversation.isNotEmpty &&
        cid.isNotEmpty &&
        cid != conversation &&
        event != 'reset') return;
    if (next != sid && _room.requests.isNotEmpty) _cancelRoomRequests();
    sid = next;
    if (cid.isNotEmpty) conversation = cid;
    switch (event) {
      case 'roomAck':
      case 'roomState':
      case 'roomPost':
      case 'roomReply':
      case 'reading':
        _roomEvent(m);
      case 'reset':
        _reset();
      case 'hello':
        if (!connected) phase = 'setup';
      case 'auth':
        auth = m.str('message');
        if (auth.isEmpty && m['available'] == false) auth = '请检查本机 Codex 登录。';
      case 'models':
        models = m.rows('items');
        preferred = m.str('preferred');
        skills = m.rows('skills');
        skillStatus = m.str('skillStatus');
        catalogError = m.str('message');
      case 'options':
        if (_optionsPending > 0 && --_optionsPending > 0) return;
        model = m.str('model', model);
        effort = m.str('effort', effort);
        preference = m.str('preference', preference);
        if (m['keep'] != null) keep = m['keep'] == true;
      case 'importPending':
        final count = m['count'];
        if (count is! int || count <= 0) return;
        files.pendingImports += count;
        shortcut?.call('attachments');
      case 'import':
      case 'importError':
        files.add(m);
        shortcut?.call('attachments');
      case 'context':
        _context(m);
      case 'chatPending':
        _beginChat(m);
      case 'chatSearch':
        _offerSearch(m);
      case 'chatPreview':
      case 'chatActivity':
      case 'chatProgress':
      case 'chatResult':
      case 'chatCancelled':
      case 'chatFailed':
        chat?.update(m);
        if (chat?.active == false) {
          if (steering && !stoppingChat) notice = '本轮已结束，补充未确认，可单独发送。';
          retry = _canRetry(chat!) ? chat : null;
          chat = null;
          stoppingChat = false;
          _steer = null;
        }
      case 'steered':
        _acceptSteer(m);
      case 'permissions':
        micAccess = m.str('mic');
      case 'meetingApp':
        meeting = m['available'] == true;
      case 'started':
        _beginSegment(m);
        _flushAfterStart();
      case 'draining':
        if (!inSession) return;
        phase = 'draining';
      case 'stopped':
        _stopped(m);
      case 'saveResult':
        saving = m['saving'] == true;
        saveFailed = m['save_failed'] == true ||
            !saving &&
                (m['saved'] == null || m['saved'] == false || m['saved'] == '');
        if (!saveFailed && !saving && notice.isEmpty) notice = '已保存到本机。';
      case 'audio':
        final channel = m.str('channel');
        if (audio.containsKey(channel)) {
          audio[channel] = m;
          if (m['state'] != 'running')
            meters.value = {...meters.value, channel: 0};
        }
      case 'level':
        final channel = m.str('channel');
        if (audio[channel]?['state'] == 'running' && m['value'] is num) {
          meters.value = {
            ...meters.value,
            channel: (m['value']! as num).clamp(0, 1).toDouble()
          };
        }
        return;
      case 'asr':
        if (live && ['error', 'warning'].contains(m['state'])) {
          notice = m.str('message');
          if (m['state'] == 'error') {
            source = 'text';
            _initAudio(source);
          }
        }
      case 'testEnded':
        testing = false;
        _initAudio('text');
      case 'turn':
      case 'corrected':
        _speech(m);
      case 'focus':
        if (!inSession) return;
        focus = m.number('focus');
        queued = m.number('queued');
      case 'invalidated':
        _invalidated(m);
      case 'cleared':
        if (!inSession) return;
        if (m['serial'] != null && m.number('serial') != _cueSerial) return;
        if (m['operationId'] != null &&
            m['operationId'] != (cue ?? latestAnswer)?.operationId) return;
        if (cue?.operationId != null &&
            m['serial'] == null &&
            m['operationId'] == null) return;
        cue?.stop();
        cue = latestAnswer = null;
        focus = m.number('focus');
      case 'pending':
        _beginCue(m);
      case 'cueActivity':
      case 'cueProgress':
      case 'preview':
      case 'draft':
      case 'failed':
      case 'cancelled':
      case 'result':
        cue?.update(m);
        if (cue?.active == false) {
          latestAnswer = cue!.status == Status.done && cue!.segment == segment
              ? cue
              : null;
          cue = null;
        }
      case 'history':
        history = m.rows('items');
        record = null;
        shortcut?.call('historyReady');
      case 'record':
        record = packet(m['record']);
      case 'shortcut':
        shortcut?.call(m.str('action'));
      case 'hotkeyState':
        hotkey = m.str('shortcut', hotkey);
        hotkeyOK = m['available'] == true;
      case 'hotkey':
        if (live && hotkey != 'off' && m['sid'] == sid)
          ask('latest', null, m['pressedAt']);
      case 'closeRequest':
        _stopReading();
        chat?.searchPlan = null;
        if (testing) {
          send('endTest');
        } else if (inSession) {
          closing = true;
          command('stop');
        } else if (saveFailed) {
          send('retrySave');
        }
      case 'notice':
        _notice(m);
        _flushAfterStart();
      case 'fatal':
        _endRoom();
        _afterStart.clear();
        phase = 'error';
        chat?.stop('生成中断');
        cue?.stop('生成中断');
        chat = cue = retry = null;
        publication = null;
        _job = null;
        _steer = null;
        stoppingChat = false;
        testing = false;
        notice = m.str('message', '与 Cue 的连接已中断。');
        shortcut?.call('fatal');
      default:
        return;
    }
    notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    _endRoom();
    chat?.searchPlan = null;
    meters.dispose();
    super.dispose();
  }
}
