import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'bridge.dart';
import 'desk.dart';
import 'session.dart';

void main() => runApp(const CueApp());

class CueApp extends StatefulWidget {
  const CueApp({super.key, this.session});
  final CueSession? session;

  @override
  State<CueApp> createState() => _CueAppState();
}

class _CueAppState extends State<CueApp> {
  final bridge = const CueBridge();
  late final session = widget.session ?? CueSession(bridge.send);

  @override
  void initState() {
    super.initState();
    if (widget.session == null) {
      WidgetsBinding.instance.addPostFrameCallback((_) async {
        if (!mounted) return;
        try {
          await bridge.connect(session.receive);
          if (mounted) await session.send('hello');
        } on Exception {
          if (mounted) session.alert('无法连接 Cue 桌面端，请重新打开应用。');
        }
      });
    }
  }

  @override
  void dispose() {
    if (widget.session == null) {
      bridge.close();
      session.dispose();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => MaterialApp(
        title: 'Cue',
        locale: const Locale('zh', 'CN'),
        supportedLocales: const [Locale('zh', 'CN')],
        localizationsDelegates: GlobalMaterialLocalizations.delegates,
        debugShowCheckedModeBanner: false,
        theme: ThemeData(
          useMaterial3: true,
          visualDensity: VisualDensity.compact,
          scaffoldBackgroundColor: const Color(0xfffffefa),
          colorScheme: ColorScheme.fromSeed(
            seedColor: const Color(0xffab4427),
            primary: const Color(0xffab4427),
            surface: const Color(0xfffffefa),
            onSurface: const Color(0xff262521),
          ),
          fontFamilyFallback: const [
            'PingFang SC',
            'Microsoft YaHei',
            'Noto Sans CJK SC',
          ],
          splashFactory: NoSplash.splashFactory,
        ),
        home: CueDesk(session: session),
      );
}
