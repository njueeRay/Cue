import 'bridge.dart';

enum Role { marker, user, speech, chat, cue, member }

enum Status { writing, done, cancelled, failed, withdrawn }

/// 仅合并显示。一次检索即使包含多行查询，也只累计一次工具调用。
class ActivityGroup {
  ActivityGroup(this.kind, this.text, this.url);
  final String kind, text, url;
  int completed = 0, pending = 0, failed = 0;
  int get count => completed + pending + failed;
  bool get web => const {'search', 'openPage', 'findInPage'}.contains(kind);

  static List<ActivityGroup> from(List<Packet> steps) {
    final groups = <ActivityGroup>[];
    final web = <(String, String, String), ActivityGroup>{};
    for (final step in steps) {
      final kind = step.str('kind'), url = step.str('url').trim();
      var text = step.str('text').trim();
      if (kind == 'search') {
        text = text.split('\n').map((s) => s.trim()).join('\n');
      }
      var group = ActivityGroup(kind, text, url);
      if (!group.web) {
        groups.add(group);
        continue;
      }
      group = web.putIfAbsent((kind, text, url), () {
        groups.add(group);
        return group;
      });
      switch (step['status']) {
        case 'completed':
        case null: // 旧版只发完成项。
          group.completed++;
        case 'failed':
          group.failed++;
        default:
          group.pending++;
      }
    }
    if (web.isNotEmpty) groups.removeWhere((g) => g.kind == 'progress');
    return groups;
  }
}

/// 一次生成只更新自己的行。serial 分通道递增，原话按段号与 id 寻址。
class Entry {
  Entry(
    this.role,
    this.segment,
    this.text, {
    this.id = 0,
    this.serial = 0,
    this.operationId,
    this.sourceIds = const [],
    this.sourceRevisions = const [],
    this.sourceSerial = 0,
    this.live = false,
    this.action = '',
    this.channel = '',
    this.speaker = '',
    this.start,
    this.end,
    this.groupStartId,
    this.captureId = 0,
    this.revision = 0,
    this.suspectedEcho = false,
    this.manualOnly = false,
    this.speakerConfirmed = false,
    this.config = '',
    this.status = Status.done,
    this.documents = const {},
    this.skill = '',
    this.memberId = 0,
    this.memberName = '',
    this.recipients = const [],
    this.roomOp = '',
    this.queued = false,
  });

  final Role role;
  final int segment, sourceSerial;
  final int? operationId;
  // 等尾音和锁题是同一次操作。行身份、停止意图和阅读锚点不变。
  int id, serial;
  List<int> sourceIds, sourceRevisions;
  final bool live;
  final String skill;
  final int memberId;
  final String memberName, roomOp;
  final List<String> recipients;
  bool queued;
  String action, config;
  double? start, end;
  int captureId, revision;
  int? groupStartId;
  bool suspectedEcho, speakerConfirmed, manualOnly;
  final DateTime received = DateTime.now();
  final Set<String> documents;
  final List<Packet> steps = [];
  final Map<String, int> _positions = {};
  List<ActivityGroup>? _groups;
  List<ActivityGroup> get activityGroups =>
      _groups ??= ActivityGroup.from(steps);
  String _partial = '';

  // itemId 在当前通道的一次尝试内唯一。网页事件更新状态，摘要是累计快照。
  void _activity(Packet event) {
    if (!const {'search', 'openPage', 'findInPage', 'summary'}
        .contains(event['kind'])) return;
    final key = event.str('itemId');
    final index = _positions[key];
    final old = index == null ? null : steps[index];
    if (old != null &&
        (old['status'] == 'completed' || old['status'] == 'failed') &&
        event['status'] == 'started') return;
    final row = <String, Object?>{
      if (old != null && old['kind'] == event['kind']) ...old,
      if (key.isNotEmpty) 'itemId': key,
      'kind': event.str('kind'),
      if (event.str('text').trim().isNotEmpty) 'text': event.str('text'),
      if (event.str('url').isNotEmpty) 'url': event.str('url'),
      if (event['status'] != null) 'status': event.str('status'),
    };
    if (row.str('text').trim().isEmpty && row.str('url').isEmpty) return;
    _groups = null;
    if (index == null) {
      if (key.isNotEmpty) _positions[key] = steps.length;
      steps.add(row);
    } else {
      steps[index] = row;
    }
  }

  final List<String> additions = [];
  ({String id, String query})? searchPlan;
  // null 表示普通回答。检索回答只允许打开当前快照实际引用过的地址。
  Set<String>? citationUrls;
  String text, channel, speaker;
  Status status;
  String original = '', progress = '', warning = '', document = '', quote = '';
  bool stopping = false, retryable = false, expanded = false;
  bool get active => status == Status.writing;
  bool get answer =>
      role == Role.chat || role == Role.cue || role == Role.member;

  bool sameSource(Entry other) =>
      role == Role.speech &&
      other.role == Role.speech &&
      segment == other.segment &&
      captureId == other.captureId &&
      channel == other.channel &&
      speaker == other.speaker &&
      speakerConfirmed == other.speakerConfirmed &&
      !suspectedEcho &&
      !other.suspectedEcho;

  bool matchesOperation(Packet frame) =>
      frame['operationId'] == null || frame['operationId'] == operationId;

  void stop([String message = '已停止']) {
    searchPlan = null;
    if (text.isEmpty) text = _partial;
    _partial = '';
    queued = false;
    status = Status.cancelled;
    progress = message;
    stopping = false;
  }

  void _clearAttempt() {
    searchPlan = null;
    citationUrls = null;
    _partial = text = progress = document = quote = warning = '';
    _positions.clear();
    steps.clear();
    _groups = null;
    queued = expanded = retryable = false;
  }

  /// 仅在收到本轮补充已触发重启的回执后调用，保留补充和停止请求。
  void resetActivity() {
    if (!active) return;
    _clearAttempt();
  }

  void withdraw(String reason) {
    status = Status.withdrawn;
    _clearAttempt();
    progress = reason;
    additions.clear();
    stopping = false;
  }

  // 增量只用于正在生成的正文。修订与终稿使用完整快照。
  void updateMember(Packet frame) {
    if (role != Role.member ||
        !active ||
        frame['serial'] != serial ||
        frame['id'] != memberId) return;
    final state = frame.str('status');
    switch (state) {
      case 'queued':
        if (text.isNotEmpty) return;
        queued = true;
        progress = frame.str('message', '排队中');
        return;
      case 'writing':
        progress = frame.str('message');
      case 'done':
        status = Status.done;
        progress = '';
      case 'failed':
        status = Status.failed;
        progress = frame.str('message', '生成失败');
      case 'cancelled':
        stop(frame.str('message', '已停止'));
      default:
        return;
    }
    queued = false;
    if (frame.str('text').isNotEmpty) {
      text = frame.str('text');
    } else if (state == 'writing' && !frame.containsKey('text')) {
      text += frame.str('delta');
    }
    if (status == Status.done && frame.str('text').trim().isEmpty) {
      status = Status.failed;
      progress = '没有收到正文';
    }
    if (!active) {
      stopping = false;
      retryable = status != Status.done && frame['retryable'] == true;
    }
  }

  void update(Packet event) {
    if (!active || serial != event.number('serial', -1)) return;
    final type = event.str('event');
    if (role == Role.cue) {
      if (!matchesOperation(event) || event.number('focus', id) != id) return;
      if (id == 0 && type != 'failed' && type != 'cancelled') return;
      if (stopping && type != 'cancelled') {
        // 停止已在本机生效。即便完成回调抢先到达，也不替换已读部分。
        if (type == 'result' || type == 'failed') stop();
        return;
      }
    }
    switch (type) {
      case 'chatActivity':
      case 'cueActivity':
        _activity(event);
      case 'chatProgress':
      case 'cueProgress':
        // 同轮进度表示等待已结束。即使文案未变化，也不能保留旧按钮。
        searchPlan = null;
        final message = event.str('message');
        if (message.isEmpty || message == progress) return;
        progress = message;
        _groups = null;
        final isWarning = event['error'] != null ||
            event['warning'] != null ||
            event['status'] == 'failed' ||
            RegExp(r'失败|错误|中断|异常|超时|重试|未能|无法|受限|未核实|警告|不完整|断开|不可用')
                .hasMatch(message);
        steps
            .add({'kind': isWarning ? 'warning' : 'progress', 'text': message});
      case 'chatPreview':
      case 'preview':
      case 'draft':
      case 'chatResult':
      case 'result':
        final before = text;
        if (event.containsKey('citationUrls')) {
          citationUrls = Set.unmodifiable(event.strings('citationUrls'));
        }
        final result = packet(event['result']);
        final finalFrame = type == 'result' || type == 'chatResult';
        if (result.isNotEmpty) {
          text = [
            result.str('headline'),
            ...result.strings('points'),
          ].where((line) => line.isNotEmpty).join('\n\n');
          document = result.str('document');
          quote = result.str('source');
        } else if (event['text'] is String) {
          text = event.str('text');
        } else if (!finalFrame) {
          text += event.str('delta');
        }
        if (text.isEmpty && before.isNotEmpty) _partial = before;
        warning = result.str('warning', event.str('warning'));
        progress = text.isEmpty ? '正在重新生成…' : '';
        if (finalFrame) {
          searchPlan = null;
          status = text.trim().isEmpty ? Status.failed : Status.done;
          if (status == Status.failed) text = _partial;
          _partial = '';
          progress = status == Status.failed ? '没有收到正文' : '';
        }
      case 'failed':
      case 'chatFailed':
        searchPlan = null;
        if (text.isEmpty) text = _partial;
        _partial = '';
        status = Status.failed;
        progress = event.str('message', '生成失败');
        retryable = event['retryable'] != false;
      case 'cancelled':
      case 'chatCancelled':
        stop(event.str('message', '已停止'));
        // 取消不代表服务端仍持有可安全重试的任务与补充。
        retryable = event['retryable'] == true;
    }
  }
}

/// 原话和问答只有一份。阅读段落只引用原行，不能代替用户选区或锁题范围。
class Timeline {
  final entries = <Entry>[];
  final _turns = <(int, int), Entry>{};
  Entry? turn(int segment, int id) => _turns[(segment, id)];

  void clear() {
    entries.clear();
    _turns.clear();
  }

  void speech(Packet event, int segment, int sid) {
    final t = packet(event['turn']);
    final id = t.number('id');
    final old = turn(segment, id);
    final corrected = event['event'] == 'corrected';
    final revision = event.number('revision',
        t.number('revision', corrected && old != null ? old.revision + 1 : 0));
    if (old != null &&
        (revision < old.revision ||
            !corrected &&
                old.original.isNotEmpty &&
                revision == old.revision)) {
      return;
    }
    final row = old ?? Entry(Role.speech, segment, '', id: id, captureId: sid);
    final previousStart = row.start ?? row.end;
    final text = t.str('text', row.text);
    final speaker = t.str('speaker', row.speaker);
    final changedSpeaker = corrected && old != null && speaker != old.speaker;
    if (corrected && row.original.isEmpty) {
      // 拆并也会回传 corrected，不能把纯排版变化标为文字更正。
      row.original = t.str('original',
          text != row.text || speaker != row.speaker ? row.text : '');
    }
    row
      ..text = text
      ..speaker = speaker
      ..revision = revision
      ..captureId = event.number('captureId', row.captureId)
      ..channel = event.str('channel', t.str('channel', row.channel))
      ..start = event.seconds('start') ?? t.seconds('start') ?? row.start
      ..end = event.seconds('end') ?? t.seconds('end') ?? row.end;
    if (event['groupStartId'] is int)
      row.groupStartId = event.number('groupStartId');
    if (event['suspectedEcho'] is bool)
      row.suspectedEcho = event['suspectedEcho'] == true;
    if (event['manualOnly'] is bool)
      row.manualOnly = event['manualOnly'] == true;
    row.speakerConfirmed = row.channel == 'typed' ||
        (event['speakerConfirmed'] is bool
            ? event['speakerConfirmed'] == true
            : changedSpeaker || row.speakerConfirmed);

    final at = row.start ?? row.end;
    var position = entries.length;
    if (old == null) {
      _turns[(segment, id)] = row;
    } else {
      if (previousStart == at) return;
      position = entries.indexOf(row);
      entries.removeAt(position);
    }
    // 仅在同一收音段内按 (start, id) 插入，聊天/回答互相不换位。
    // 旧包只有 end 时沿用它；无时钟的旧包不猜测停顿。
    // 修订时钟不应把仍位于相邻两句话之间的原话挪到回复之后。
    if (at != null) {
      for (var i = entries.length - 1; i >= 0; i--) {
        final other = entries[i];
        if (other.segment != segment || other.role == Role.marker) break;
        if (other.role != Role.speech) continue;
        final time = other.start ?? other.end;
        if (time == null) continue;
        if (time < at || time == at && other.id < id) {
          if (position <= i) position = i + 1;
          break;
        }
        if (position > i) position = i;
      }
    }
    entries.insert(position, row);
  }

  static bool _joins(Entry row, Entry previous) =>
      row.groupStartId != null &&
      row.groupStartId != row.id &&
      row.groupStartId == previous.groupStartId &&
      row.sameSource(previous);

  // 回声仍有独立行、时间和 ID。只在两段系统声之间跳过明确标记的
  // 麦克风疑似回声；普通插话、仅限手选和人工确认的片段不走这条路径。
  static bool _skipEcho(Entry target, Entry other) =>
      target.channel == 'system' &&
      other.role == Role.speech &&
      other.channel == 'mic' &&
      other.suspectedEcho &&
      !other.speakerConfirmed &&
      target.segment == other.segment &&
      target.captureId == other.captureId;

  List<List<Entry>> get paragraphs {
    final rows = <List<Entry>>[];
    for (final row in entries) {
      var i = rows.length - 1;
      while (i >= 0 && _skipEcho(row, rows[i].last)) {
        i--;
      }
      if (i >= 0 && _joins(row, rows[i].last)) {
        rows[i].add(row);
      } else {
        rows.add([row]);
      }
    }
    return rows;
  }

  int _previous(int index) {
    var i = index - 1;
    while (i >= 0 && _skipEcho(entries[index], entries[i])) {
      i--;
    }
    return i;
  }

  bool canMerge(Entry row) {
    final i = _previous(entries.indexOf(row));
    return i >= 0 &&
        entries[i].groupStartId != null &&
        row.sameSource(entries[i]) &&
        !_joins(row, entries[i]);
  }

  Entry headOf(Entry row) {
    if (row.role != Role.speech || row.groupStartId == null) return row;
    var index = entries.indexOf(row);
    while (index > 0) {
      index = _previous(index);
      if (index < 0 || !_joins(row, entries[index])) break;
      row = entries[index];
    }
    return row;
  }

  Duration? elapsedFor(Entry row) {
    final start = row.start;
    if (start == null) return null;
    final origin = entries
        .where((e) =>
            e.segment == row.segment &&
            e.role == Role.speech &&
            e.start != null)
        .firstOrNull
        ?.start;
    return origin == null
        ? null
        : Duration(
            microseconds:
                ((start - origin) * Duration.microsecondsPerSecond).round());
  }

  /// 用户可反向扩选，实际投递按采集顺序。编辑器和回复不会变成引文。
  List<Entry> range(Entry from, Entry to) {
    if (identical(from, to)) return [from];
    if (!from.sameSource(to)) return const [];
    var a = entries.indexOf(from), b = entries.indexOf(to);
    if (a < 0 || b < 0) return const [];
    if (a > b) (a, b) = (b, a);
    final rows = <Entry>[];
    for (var i = a; i <= b; i++) {
      final row = entries[i];
      if (row.role != Role.speech || _skipEcho(from, row)) continue;
      if (row.groupStartId == null || !row.sameSource(from)) return const [];
      rows.add(row);
    }
    return rows;
  }
}
