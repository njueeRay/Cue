import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/session.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('点击取鼠标抬起时刻，后续快捷键不会借用上次点击', (tester) async {
    final sent = <Packet>[];
    final s = CueSession((command) async => sent.add(command));
    addTearDown(s.dispose);
    s.receive({'event': 'hello', 'sid': 1, 'conversation_id': 'x'});
    s.receive({'event': 'started', 'sid': 2, 'segment': 1, 'source': 'system'});
    await tester.pumpWidget(CueApp(session: s));
    await tester.pumpAndSettle();
    final point = tester.getCenter(find.byKey(const Key('ask')));
    final pointer = TestPointer(11);
    await tester.sendEventToBinding(
        pointer.down(point, timeStamp: const Duration(seconds: 32)));
    await tester.sendEventToBinding(
        pointer.up(timeStamp: const Duration(milliseconds: 32190)));
    await tester.pump();
    expect(sent.last['pressedAt'], 32.19);
    s.receive({'event': 'hotkey', 'sid': 2, 'pressedAt': 32.19});
    expect(sent.last['pressedAt'], 32.19);
    expect(sent.where((r) => r['cmd'] == 'ask').length, 2);
    await tester.tap(find.byKey(const Key('ask')));
    expect(sent.last.containsKey('pressedAt'), isFalse);
  });
}
