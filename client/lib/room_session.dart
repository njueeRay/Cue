part of 'session.dart';

class _RoomRequest {
  _RoomRequest(this.op, this.id, this.serial, this.draft, this.addressVersion);
  final String op;
  final int id, serial, addressVersion;
  final String? draft;
  final result = Completer<bool>();
  late final Timer timeout;

  void finish(bool ok) {
    timeout.cancel();
    result.complete(ok);
  }
}

/// 仅在本次对话中有效。开听改变 sid，只有 reset 更换本对象。
class _Room {
  List<Packet> members = const [];
  final former = <Packet>[];
  final requests = <String, _RoomRequest>{};
  final replies = <int, Entry>{};
  final posts = <String>{};
  List<int> targets = const [];
  int replyTo = 0, addressVersion = 0;
  bool invalid = false;
  // ACK 先到而名册还未更新时，暂停/请离也应立即阻止重新选择。
  final suspended = <int>{};
  Entry? reading, question;
  // 同场只有一名练习主持。显式重试沿用原作答，响应序号则随 roomPost 更新。
  ({String key, int id, String op, VoidCallback? onPost})? submissionRequest;
  Entry? submissionReply;
  String token = '';
}

extension RoomSession on CueSession {
  List<Packet> get members => _room.members;
  List<Packet> get formerMembers => List.unmodifiable(_room.former);
  Packet? member(int id) => members.where((m) => m['id'] == id).firstOrNull;
  String memberLabel(int id) {
    final m = member(id);
    return m == null ? '已离开 · $id' : '${m.str('name')} · $id';
  }

  bool get practiceOpen =>
      members.any((m) => m['practice'] == true && m['phase'] != 'ended');
  List<int> get targets => _room.targets;
  int get replyTo => _room.replyTo;
  bool roomPending(String op, [int? id]) => _room.requests.values
      .any((r) => r.op == op && (id == null || id == r.id));

  bool _available(int id) {
    final m = member(id);
    return m != null &&
        m['paused'] != true &&
        !_room.suspended.contains(id) &&
        !roomPending('leave', id) &&
        !roomPending('pause', id);
  }

  bool canAddressMember(int id) =>
      id > 0 && _available(id) && member(id)!['practice'] != true;

  bool _validTargets(List<int> ids, int reply) =>
      (reply == 0 || ids.contains(reply)) &&
      ids.toSet().length == ids.length &&
      ids.every(canAddressMember);
  bool get addressValid => !_room.invalid && _validTargets(targets, replyTo);

  void address(List<int> ids, int replyTo) {
    if (_disposed || transition == 'reset') return;
    _room.targets = List.unmodifiable(ids);
    _room.replyTo = replyTo;
    _room.addressVersion++;
    _room.invalid = !_validTargets(ids, replyTo);
    if (_room.invalid) notice = '接收者已变更，请重新选择。';
    _roomChanged();
  }

  Future<bool> room(String op, [Packet data = const {}]) =>
      _requestRoom(op, data);

  void _submitRoom(String text) {
    if (!addressValid) return alert('接收者已变更，请重新选择。');
    if (skill.isNotEmpty) return alert('成员只接收文字，请先移除本轮技能。');
    _requestRoom('send', {'targets': targets, 'replyTo': replyTo, 'text': text},
        draft: text);
  }

  // 仅 UI 保有编辑值。这里只跟踪临时请求与实际接纳该版本的回复。
  Future<bool> submitPractice(
          int id, int step, String text, VoidCallback onPost) =>
      _requestRoom('submit', {'id': id, 'step': step, 'text': text},
          onPost: onPost);

  Future<bool> _requestRoom(String op, Packet data,
      {String? draft, VoidCallback? onPost}) {
    if (_disposed) return Future.value(false);
    final error = _checkRoom(op, data);
    if (error != null) {
      alert(error);
      return Future.value(false);
    }
    final key = _request;
    final args = _roomData(op, data);
    final id = op == 'send' ? args.number('replyTo') : args.number('id');
    final pending = _RoomRequest(
        op, id, args.number('serial'), draft, _room.addressVersion);
    _room.requests[key] = pending;
    if (op == 'submit' ||
        op == 'retry' && _room.submissionReply?.serial == pending.serial) {
      // 校验失败或请求被拒时，仍允许从上一次已接纳的作答重试。
      _room.submissionRequest = (key: key, id: id, op: op, onPost: onPost);
    }
    // 回执确认的是本机接纳，不等待模型生成，超时绝不自动重发。
    pending.timeout = Timer(const Duration(seconds: 15), () {
      _finishRoom(key, false, '未收到成员操作回执，请核对对话后再试。');
      _roomChanged();
    });
    notice = '';
    if (op == 'cancel') _room.replies[pending.serial]?.stopping = true;
    if (_room.reading?.memberId == id && op != 'help') {
      _stopReading();
    }
    send('room', {...args, 'op': op, 'requestId': key});
    _roomChanged();
    return pending.result.future;
  }

  String get readingToken => _room.token;
  bool isReading(Entry row) => identical(_room.reading, row);
  bool canReadAloud(Entry row) =>
      !_disposed &&
      !blocked &&
      !closing &&
      idle &&
      identical(row, _room.question) &&
      row.status == Status.done &&
      _available(row.memberId) &&
      !_room.requests.values.any((r) => r.id == row.memberId && r.op != 'help');

  // 宿主只认 roomState 中的当前题。终稿会先到，不能提前推断题号。
  void _syncQuestion() {
    final host = members
        .where((m) =>
            m['practice'] == true &&
            m['paused'] == false &&
            m['id'] is int &&
            m['step'] is int &&
            m['busy'] == 0 &&
            m['phase'] == 'answering' &&
            m.str('question').trim().isNotEmpty)
        .firstOrNull;
    _room.question = null;
    if (host != null) {
      final last = _room.replies.values
          .where(
              (row) => row.memberId == host['id'] && row.status == Status.done)
          .lastOrNull;
      if (last != null &&
          last.roomOp != 'review' &&
          last.text == host['question']) {
        _room.question = last;
      }
    }
    if (_room.reading != null && _room.reading != _room.question)
      _stopReading();
  }

  void readAloud(Entry row) {
    if (!canReadAloud(row)) return;
    _stopReading();
    _room.reading = row;
    _room.token = _request;
    send('readAloud', {'token': readingToken, 'text': row.text});
    _roomChanged();
  }

  void stopReading() {
    if (_room.reading == null) return;
    _stopReading();
    _roomChanged();
  }

  void _stopReading() {
    if (_room.reading == null) return;
    final token = readingToken;
    _room.reading = null;
    _room.token = '';
    send('stopReading', {'token': token});
  }

  void _readingEvent(Packet m) {
    if (readingToken.isEmpty ||
        m['token'] != readingToken ||
        !const {'failed', 'stopped'}.contains(m['state'])) return;
    _room.reading = null;
    _room.token = '';
    if (m['state'] == 'failed') notice = m.str('message', '无法朗读，请看文字题目。');
  }

  // 每类操作按协议取字段，避免把名册、求助内容、附件或技能透传给其它角色。
  Packet _roomData(String op, Packet d) => switch (op) {
        'join' => {
            'name': d.str('name').trim(),
            'role': d.str('role').trim(),
            'topic': d.str('topic').trim(),
            'history': d.str('history').trim(),
            'docs': d.strings('docs'),
            // 首次 context 前客户端以 -1 表示未发布，引擎初始版本为 0。
            'revision': files.revision < 0 ? 0 : files.revision,
            'channels': d.strings('channels'),
            'practice': d['practice'] == true,
          },
        'send' => {
            'targets': d.integers('targets'),
            'replyTo': d['replyTo'],
            'text': d.str('text').trim()
          },
        'cancel' || 'retry' => {'id': d['id'], 'serial': d['serial']},
        'pause' || 'resume' || 'leave' => {'id': d['id']},
        _ => {
            'id': d['id'],
            'step': d['step'],
            if (op == 'submit') 'text': d.str('text').trim()
          },
      };

  String? _checkJoin(Packet data) {
    final name = data.str('name'), role = data.str('role').trim();
    if (name.trim().isEmpty ||
        name.runes.length > 40 ||
        name.contains(RegExp(r'[\r\n]'))) {
      return '名称须为 1 至 40 字且不能换行。';
    }
    if (role.isEmpty || role.runes.length > 2000) return '职责须为 1 至 2000 字。';
    if (data.str('topic').runes.length > 2000 ||
        data.str('history').runes.length > 12000)
      return '主题最多 2000 字，历史摘录最多 12000 字。';
    for (final key in ['docs', 'channels']) {
      final values = data[key] ?? const <String>[];
      if (values is! List ||
          values.any((v) => v is! String) ||
          values.length != values.toSet().length) return '请核对授权范围。';
    }
    if (data.containsKey('practice') && data['practice'] is! bool) {
      return '请核对练习选项。';
    }
    final docs = data.strings('docs'), channels = data.strings('channels');
    if (channels.any((c) => c != 'mic' && c != 'system')) return '请核对转写来源。';
    if (data['practice'] == true && (practiceOpen || channels.isNotEmpty)) {
      return '本场只允许一位练习主持，且不能共享转写。';
    }
    final revision = data['revision'];
    final stale = (docs.isNotEmpty || data.containsKey('revision')) &&
        (revision is! int || revision != files.revision);
    if (stale ||
        docs.any((id) => !files.confirmed.any((d) =>
            d.id == id &&
            d.kind != 'prep' &&
            d.kind != 'private' &&
            d.error.isEmpty))) {
      return '资料或可见范围已变化，请重新选择。';
    }
    return null;
  }

  // 停听和暂停只排空采集，不换 sid。禁止撤权进入开听/恢复的延后队列。
  bool roomAllowed(String op) {
    if (_disposed) return false;
    if (const {'cancel', 'pause', 'leave'}.contains(op)) {
      return (idle || inSession) &&
          const {'', 'pause', 'stop'}.contains(transition);
    }
    return !blocked && !closing;
  }

  // 只认已成功生成、且最终名册确认为当前题的那条回复。
  bool get submissionCompleted =>
      _room.submissionReply != null &&
      identical(_room.submissionReply, _room.question);

  String? _checkRoom(String op, Packet data) {
    if (!roomAllowed(op)) return '正在切换状态，请稍后重试。';
    if (const {'join', 'send', 'submit', 'begin', 'skip', 'review', 'retry'}
            .contains(op) &&
        (publication != null || invalidContext || files.hasDraft)) {
      return '资料尚未确认，请先处理附件。';
    }
    if (op == 'submit' || op == 'send') {
      final text = data.str('text').trim();
      if (text.isEmpty || text.runes.length > 12000) return '请输入 1 至 12000 字。';
    }
    const pending = '正在确认，请勿重复操作。';
    if (op == 'join') return roomPending(op) ? pending : _checkJoin(data);
    if (op == 'send') {
      final ids = data.integers('targets');
      if (roomPending(op)) return pending;
      if (ids.isEmpty ||
          data['replyTo'] is! int ||
          !_validTargets(ids, data.number('replyTo'))) return '接收者已变更，请重新选择。';
      if (_busy(data.number('replyTo'))) return '该成员仍在回答，请稍后再点名。';
      return null;
    }
    if (data['id'] is! int) return '请重新选择成员。';
    final id = data.number('id'), m = member(id);
    if (m == null) return '成员已离开。';
    if (roomPending(op, id) || roomPending('leave', id)) return pending;
    if (op == 'leave') return null;
    if (op == 'resume') return m['paused'] == true ? null : '成员已恢复。';
    if (!_available(id)) return '成员已暂停。';
    if (op == 'pause') return null;
    if (op == 'cancel' || op == 'retry') {
      if (data['serial'] is! int) return '请重新选择回答。';
      final row = _room.replies[data['serial']];
      if (row == null ||
          row.memberId != id ||
          (op == 'cancel'
              ? !row.active || row.stopping
              : !row.retryable || _busy(id))) {
        return '回答状态已变化，请重新核对。';
      }
      return null;
    }
    if (!const {'begin', 'submit', 'skip', 'review', 'help'}.contains(op) ||
        m['practice'] != true ||
        data['step'] is! int ||
        data['step'] != m['step'] ||
        m['phase'] != (op == 'begin' ? 'ready' : 'answering')) {
      return '练习题目已变化，请核对当前题目。';
    }
    if (_busy(id) || _room.requests.values.any((r) => r.id == id))
      return pending;
    return null;
  }

  bool _busy(int id) =>
      id > 0 &&
      ((member(id)?.number('busy') ?? 0) > 0 ||
          _room.replies.values.any((r) => r.memberId == id && r.active));

  void _finishRoom(String key, bool ok, String message) {
    final request = _room.requests.remove(key);
    if (request == null) return;
    final id = request.id;
    if (!ok) {
      if (_room.submissionRequest?.key == key) _room.submissionRequest = null;
      notice = message.isEmpty ? '成员操作未确认，请核对后再试。' : message;
      if (request.op == 'cancel')
        _room.replies[request.serial]?.stopping = false;
    } else if (request.op == 'leave' || request.op == 'pause') {
      if (member(id) != null && member(id)!['paused'] != true) {
        _room.suspended.add(id);
        _suspendMember(id);
      }
    } else if (request.op == 'retry') {
      _room.replies[request.serial]?.retryable = false;
    } else if (request.draft != null &&
        request.addressVersion == _room.addressVersion &&
        addressValid) {
      accepted?.call(request.draft!);
    }
    request.finish(ok);
  }

  void _suspendMember(int id) {
    if (targets.contains(id)) _room.invalid = true;
    if (_room.reading?.memberId == id) _stopReading();
    for (final row in _room.replies.values.where((row) => row.memberId == id)) {
      if (row.active) row.stop();
      row.retryable = false;
    }
  }

  void _roster(Packet m) {
    if (m['members'] is! List) return;
    final next = m.rows('members');
    if (next.any((e) => e['id'] is! int || e.number('id') <= 0)) return;
    _room.suspended.clear();
    final present = next.map((e) => e.number('id')).toSet();
    final prior = members.map((e) => e.number('id')).toSet();
    for (final old in members) {
      final id = old.number('id');
      if (present.contains(id)) continue;
      _suspendMember(id);
      _room.former.add({
        'name': old.str('name'),
        'role': old.str('role'),
        'practice': old['practice'] == true,
      });
      entries.add(Entry(Role.marker, segment, '${memberLabel(id)} 已离开'));
    }
    for (final current in next) {
      final id = current.number('id');
      if (current['paused'] == true && member(id)?['paused'] != true)
        _suspendMember(id);
    }
    _room.members = List.unmodifiable(next);
    _syncQuestion();
    for (final id in present) {
      if (!prior.contains(id)) {
        entries.add(Entry(Role.marker, segment, '${memberLabel(id)} 已加入'));
      }
    }
  }

  void _roomPost(Packet m) {
    final serial = m['serial'], id = m['replyTo'], key = m.str('requestId');
    if (serial is! int ||
        id is! int ||
        id < 0 ||
        (id > 0 && _room.replies.containsKey(serial)) ||
        (key.isNotEmpty && !_room.posts.add(key))) return;
    final op = m.str('op'),
        recipients = List<String>.unmodifiable(m.strings('recipients'));
    final author = id > 0 ? m.str('author', memberLabel(id)) : '';
    if (op != 'retry') {
      final action = switch (op) {
        'begin' => '开始练习',
        'skip' => '跳过本题',
        'review' => '结束并复盘',
        _ => '',
      };
      entries.add(Entry(
          Role.user, segment, m.str('text').isEmpty ? action : m.str('text'),
          serial: serial,
          recipients: recipients,
          memberId: id,
          memberName: author,
          roomOp: op));
    }
    final receivers = m.integers('targets').toSet();
    for (final old in _room.replies.values) {
      if (old.retryable && receivers.contains(old.memberId)) {
        old.retryable = false;
      }
    }
    if (id == 0) return;
    if (id == _room.question?.memberId) {
      _room.question = null;
      _stopReading();
    }
    final row = Entry(Role.member, segment, '',
        serial: serial,
        memberId: id,
        memberName: author,
        recipients: recipients,
        roomOp: op,
        documents: member(id)?.strings('docs').toSet() ?? {},
        status: Status.writing);
    if (!_available(id)) row.stop();
    _room.replies[serial] = row;
    final pending = _room.submissionRequest;
    if (pending != null &&
        pending.key == key &&
        pending.id == id &&
        pending.op == op) {
      _room.submissionReply = row;
      _room.submissionRequest = null;
      pending.onPost?.call();
    }
    entries.add(row);
  }

  void _roomEvent(Packet m) {
    switch (m['event']) {
      case 'roomAck':
        final key = m.str('requestId');
        if (_room.requests[key]?.op != m['op']) return;
        _finishRoom(key, m['ok'] == true, m.str('message'));
      case 'roomState':
        _roster(m);
      case 'roomPost':
        _roomPost(m);
      case 'roomReply':
        _room.replies[m['serial']]?.updateMember(m);
      case 'reading':
        _readingEvent(m);
    }
  }

  void _cancelRoomRequests() {
    for (final r in _room.requests.values) {
      r.finish(false);
    }
    _room.requests.clear();
    _room.submissionRequest = null;
  }

  void _endRoom() {
    _stopReading();
    _cancelRoomRequests();
    for (final row in _room.replies.values) {
      if (row.active) row.stop('生成中断');
      row.retryable = false;
    }
  }
}
