import 'package:cue_client/bridge.dart';
import 'package:cue_client/main.dart';
import 'package:cue_client/session.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  for (final width in [760, 412]) {
    testWidgets('成员离场与同名重邀：原稿可找回，私聊和新成员不继承 $width', (t) async {
      final sent = <Packet>[];
      final s = CueSession((p) async => sent.add(p));
      addTearDown(s.dispose);
      s.receive({'event': 'hello', 'sid': 1, 'conversation_id': 'demo'});
      void roster(List<int> ids, {int? paused}) => s.receive({
            'event': 'roomState',
            'members': [
              for (final id in ids)
                {
                  'id': id,
                  'name': '场务',
                  'role': '检查布展计划',
                  'phase': 'chat',
                  'practice': false,
                  'paused': id == paused,
                  'busy': 0,
                  'docs': <String>[],
                  'channels': <String>[]
                }
            ]
          });
      t.view.devicePixelRatio = 1;
      t.view.physicalSize = Size(width.toDouble(), width == 412 ? 380 : 660);
      addTearDown(t.view.resetPhysicalSize);
      addTearDown(t.view.resetDevicePixelRatio);
      s.compact = width == 412;
      roster([1]);
      await t.pumpWidget(CueApp(session: s));
      await t.pumpAndSettle();
      Finder by(String k) => find.byKey(Key(k));
      Future<void> tap(String k) async {
        await t.ensureVisible(by(k));
        await t.pumpAndSettle();
        await t.tap(by(k));
        await t.pumpAndSettle();
      }

      String draft() => t.widget<TextField>(by('composer')).controller!.text;
      await t.showKeyboard(by('composer'));
      t.testTextInput.updateEditingValue(const TextEditingValue(
          text: '私人',
          selection: TextSelection.collapsed(offset: 2),
          composing: TextRange(start: 0, end: 2)));
      await t.pump();
      await t.sendKeyEvent(LogicalKeyboardKey.enter);
      expect(sent, isEmpty);
      expect(s.targets, isEmpty);
      if (width == 760) {
        await tap('direct-1');
        expect(s.targets, isEmpty);
      }
      expect(draft(), '私人');
      await t.enterText(by('composer'), '私人备忘');
      if (width == 760) {
        await tap('direct-1');
      } else {
        await tap('room-address');
        await tap('room-reply-1');
      }
      expect(draft(), isEmpty);
      await t.enterText(by('composer'), '灯架晚一天到，工期怎么调整？');
      roster([]);
      await t.pumpAndSettle();
      expect(s.addressValid, isFalse);
      await t.sendKeyEvent(LogicalKeyboardKey.enter);
      expect(sent, isEmpty);
      if (width == 760) {
        await tap('direct-0');
      } else {
        await tap('room-address');
        await tap('room-private');
      }
      expect(draft(), '私人备忘');
      roster([2]);
      await t.pumpAndSettle();
      await tap('room-address');
      await tap('room-reply-2');
      expect(draft(), isEmpty);
      await tap('add');
      await t.tap(find.text('未发送的成员草稿'));
      await t.pumpAndSettle();
      expect(find.text('灯架晚一天到，工期怎么调整？'), findsOneWidget);
      await t.ensureVisible(find.text('删除草稿'));
      await t.pumpAndSettle();
      await t.tap(find.text('删除草稿'));
      await t.pumpAndSettle();
      await tap('add');
      expect(find.text('未发送的成员草稿'), findsNothing);
      expect(sent, isEmpty);
      await t.sendKeyEvent(LogicalKeyboardKey.escape);
      await t.pumpAndSettle();
      roster([2, 3]);
      await t.pumpAndSettle();
      await tap('room-address');
      await tap('room-more');
      await tap('room-target-3');
      await tap('room-apply');
      expect(s.targets, [2, 3]);
      await t.enterText(by('composer'), '待确认的计划');
      expect(find.descendant(of: by('send'), matching: find.text('发送')),
          findsOneWidget);
      await tap('send');
      final first = sent.single;
      await t.pump(const Duration(seconds: 16));
      expect(draft(), '待确认的计划');
      expect(sent, hasLength(1));
      await t.enterText(by('composer'), '修订后的计划');
      await tap('send');
      void accept(Packet p) => s.receive({
            'event': 'roomAck',
            'requestId': p['requestId'],
            'op': 'send',
            'ok': true
          });
      accept(first);
      await t.pumpAndSettle();
      expect(draft(), '修订后的计划');
      accept(sent.last);
      await t.pumpAndSettle();
      expect(draft(), isEmpty);
      await t.enterText(by('composer'), '两人共同检查');
      roster([2, 3], paused: 3);
      await t.pumpAndSettle();
      await t.sendKeyEvent(LogicalKeyboardKey.enter);
      expect(sent, hasLength(2));
      expect(s.addressValid, isFalse);
      expect(draft(), '两人共同检查');
      expect(s.targets, [2, 3]);
      await tap('room-address');
      await tap('room-private');
      await tap('add');
      await t.tap(find.text('未发送的成员草稿'));
      await t.pumpAndSettle();
      expect(find.text('两人共同检查'), findsOneWidget);
      String? copied;
      final messenger = t.binding.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
        if (call.method == 'Clipboard.setData')
          copied = (call.arguments as Map)['text'] as String;
        return null;
      });
      addTearDown(() =>
          messenger.setMockMethodCallHandler(SystemChannels.platform, null));
      await t.ensureVisible(find.text('复制原稿'));
      await t.pumpAndSettle();
      await t.tap(find.text('复制原稿'));
      await t.pumpAndSettle();
      expect(copied, '两人共同检查');
      roster([2, 3]);
      await t.pumpAndSettle();
      expect(sent, hasLength(2));
      expect(s.targets, isEmpty);
    });
  }
}
