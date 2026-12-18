import 'package:flutter/services.dart';

typedef Packet = Map<String, Object?>;
typedef Sender = Future<void> Function(Packet);

Packet packet(Object? value) =>
    value is Map ? Map<String, Object?>.from(value) : {};

extension Fields on Packet {
  String str(String key, [String fallback = '']) =>
      this[key] is String ? this[key]! as String : fallback;
  int number(String key, [int fallback = 0]) =>
      (this[key] as num?)?.toInt() ?? fallback;
  double? seconds(String key) {
    final value = this[key];
    return value is num && value.isFinite ? value.toDouble() : null;
  }

  List<int> integers(String key) {
    final value = this[key];
    return value is List && value.every((v) => v is int)
        ? List<int>.unmodifiable(value)
        : const [];
  }

  List<Packet> rows(String key) =>
      (this[key] as List?)?.map(packet).toList() ?? [];
  List<String> strings(String key) =>
      (this[key] as List?)?.whereType<String>().toList() ?? [];
}

class CueBridge {
  const CueBridge();
  static const channel = MethodChannel('cue/bridge');

  Future<void> connect(void Function(Packet) receive) async {
    // ready 可以同步触发缓存回放。先装处理器，避免首帧丢失。
    channel.setMethodCallHandler((call) async {
      if (call.method != 'receive') throw MissingPluginException();
      if (call.arguments is Map) receive(packet(call.arguments));
    });
    await channel.invokeMethod<void>('ready');
  }

  Future<void> send(Packet command) =>
      channel.invokeMethod<void>('send', command);

  void close() => channel.setMethodCallHandler(null);
}
