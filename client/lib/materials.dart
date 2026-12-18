import 'bridge.dart';
import 'limits.dart' as limits;

const uses = {
  'unknown': '随对话使用',
  'prep': '仅用于准备',
  'private': '私密 · 不发给模型',
  'personal': '本人经历',
  'job': '岗位要求',
  'project': '项目资料',
};

class Document {
  const Document(this.id, this.name, this.text, this.kind,
      {this.warning = '', this.error = '', this.version = 1});
  final String id, name, text, kind, warning, error;
  final int version;
  String get label => version == 1 ? name : '$name · 版本 $version';
  Packet get data => {'id': id, 'name': name, 'text': text, 'kind': kind};
  Document classify(String kind) =>
      Document(id, name, text, kind, warning: warning, version: version);

  factory Document.read(Packet m, [Document? previous]) => Document(
      m.str('id'),
      m.str('name', previous?.name ?? ''),
      m.str('text', previous?.text ?? ''),
      m.str('kind', previous?.kind ?? 'unknown'),
      warning: previous?.warning ?? '',
      version: previous?.version ?? 1);
}

class Materials {
  int revision = -1, _counter = 0;
  int pendingImports = 0;
  bool get reading => pendingImports > 0;
  bool get hasDraft => reading || staged.isNotEmpty;
  String get readingLabel => '正在读取 $pendingImports 份附件…';
  String goal = '', policy = 'auto';
  final staged = <Document>[];
  List<Document> confirmed = [];
  Iterable<Document> get all => [...confirmed, ...staged];
  Document? find(String id) => all.where((e) => e.id == id).firstOrNull;
  final _versions = <String, int>{};

  // 与 engine/limits.py 一致，按 Unicode 码点计数。
  void add(Packet m) {
    if (reading && (m['event'] == 'import' || m['event'] == 'importError')) {
      pendingImports--;
    }
    final name = m.str('name', '未命名资料'), text = m.str('text');
    String error = '';
    final valid = all.where((d) => d.error.isEmpty);
    if (m['event'] == 'importError' || m['event'] == 'notice') {
      error = m.str('message').trim();
      if (error.isEmpty) error = '无法读取文件。';
    } else if (name.trim().isEmpty || name.runes.length > limits.maxNameChars) {
      error = '文件名为空或超过 ${limits.maxNameChars} 字。';
    } else if (text.trim().isEmpty) {
      error = '没有可用文字。';
    } else if (valid.length >= limits.maxDocuments ||
        text.runes.length > limits.maxDocumentChars ||
        valid.fold(text.runes.length, (n, d) => n + d.text.runes.length) >
            limits.maxTotalChars) {
      error = limits.summary;
    }
    final version = (_versions[name] ?? 0) + 1;
    if (error.isEmpty) _versions[name] = version;
    while (find('doc-${++_counter}') != null) {}
    staged.add(Document('doc-$_counter', name.trim(),
        error.isEmpty ? text.trim() : '', 'unknown',
        error: error, warning: m.str('warning'), version: version));
  }

  Set<String> dependencies(bool live) => {
        for (final d in confirmed)
          if (d.kind != 'private' && (!live || d.kind != 'prep')) d.id
      };
}

class Job {
  Job(this.text, this.skill, this.ids, {this.retry, this.repeat = false});
  final String text, skill;
  final Set<String> ids;
  final int? retry;
  final bool repeat;
}

class Publication {
  Publication(this.request, this.docs, this.job);
  final String request;
  final List<Document> docs;
  final Job? job;
  bool matches(List<Document> received) =>
      received.length == docs.length &&
      docs.every((d) => received.any((x) =>
          d.id == x.id &&
          d.kind == x.kind &&
          d.text == x.text &&
          d.name == x.name));
}
