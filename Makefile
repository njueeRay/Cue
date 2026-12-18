APP := build/Cue.app
BIN := $(APP)/Contents/MacOS/Cue
FLAGS := -O2 -Wall -Wextra -Werror -fmodules -fobjc-arc -mmacosx-version-min=15.0
LIBS := -framework Cocoa -framework WebKit -framework AVFoundation -framework ScreenCaptureKit -framework CoreMedia -framework AudioToolbox -framework CoreAudio -framework CoreGraphics -framework UniformTypeIdentifiers -framework PDFKit -framework Carbon -larchive
HOST := native/MCAudio.m native/CueHost.m native/CueHotkey.m
NATIVE := native/main.m $(HOST) native/MCAudio.h native/Smoke.h native/Demo.h native/CueImport.h native/CueLimits.h native/CueBridge.h native/CueHotkey.h native/CueHost.h

.PHONY: all run test replay smoke smoke-codex test-import smoke-research
all: $(BIN)

.PHONY: flutter-mac flutter-qa test-flutter-host
flutter-mac: check-limits
	bash scripts/build_flutter06.sh app

flutter-qa: check-limits
	bash scripts/build_flutter06.sh qa

FLUTTER_DIR := $(abspath build/FlutterMac-app)
test-flutter-host:
	test -d "$(FLUTTER_DIR)/FlutterMacOS.framework" || { echo 'Run make flutter-mac first'; exit 1; }
	xcrun clang $(FLAGS) -F "$(FLUTTER_DIR)" -Wl,-rpath,"$(FLUTTER_DIR)" tests/flutter_host06.m native/CueDiagnostics.m $(HOST) -framework FlutterMacOS $(LIBS) -o build/flutter-host-test
	build/flutter-host-test

.PHONY: limits check-limits
limits:
	.venv/bin/python -B -m scripts.render_limits

check-limits:
	.venv/bin/python -B -m scripts.render_limits --check

$(BIN) build/close-test build/native05-test build/import05-test: | check-limits

build/Cue.icns: native/Icon.m
	mkdir -p build/Cue.iconset
	xcrun clang $(FLAGS) native/Icon.m -framework AppKit -o build/icon-render
	build/icon-render build/Cue.iconset
	/usr/bin/iconutil -c icns -o $@ build/Cue.iconset

build/demo/ready: scripts/smoke_audio.py scripts/verify_continuity.py build/audio-test
	.venv/bin/python -B -m scripts.smoke_audio
	touch $@

$(BIN): ui/limits.js build/demo/ready build/Cue.icns $(NATIVE) native/Info.plist $(wildcard ui/* diagnostics/ui/*)
	mkdir -p $(@D) $(APP)/Contents/Resources/ui $(APP)/Contents/Resources/diagnostics
	cp native/Info.plist $(APP)/Contents/
	cp build/Cue.icns build/demo/*.pcm $(APP)/Contents/Resources/
	cp ui/* $(APP)/Contents/Resources/ui/
	cp diagnostics/ui/* $(APP)/Contents/Resources/diagnostics/
	xcrun clang $(FLAGS) native/main.m $(HOST) $(LIBS) -o $@
	codesign --force --sign - $(APP)

run: all
	open $(APP)

build/audio-test: native/MCAudio.m native/MCAudio.h tests/audio.m
	mkdir -p build
	xcrun clang $(FLAGS) native/MCAudio.m tests/audio.m $(LIBS) -o $@

build/audio07-test: $(NATIVE) tests/audio07.m | check-limits
	xcrun clang $(FLAGS) tests/audio07.m $(HOST) $(LIBS) -o $@

build/audio08-test: native/MCAudio.m native/MCAudio.h tests/audio08.m
	mkdir -p build
	xcrun clang $(FLAGS) tests/audio08.m native/MCAudio.m $(LIBS) -o $@

build/close-test: $(NATIVE) tests/close.m
	mkdir -p build
	xcrun clang $(FLAGS) tests/close.m $(HOST) $(LIBS) -o $@

build/native05-test: $(NATIVE) tests/native05.m
	mkdir -p build
	xcrun clang $(FLAGS) tests/native05.m $(HOST) $(LIBS) -o $@

build/import05-test: native/CueImport.h native/CueLimits.h tests/import05.m
	mkdir -p build
	xcrun clang $(FLAGS) tests/import05.m $(LIBS) -o $@

test-import: build/import05-test
	build/import05-test

.PHONY: test-flutter test-release
test-flutter:
	cd client && export CI=true FLUTTER_SUPPRESS_ANALYTICS=true; \
	if test -x ../.cache/flutter-sdk/bin/flutter; then \
	  export PATH="$(CURDIR)/.cache/flutter-sdk/bin:$$PATH" PUB_CACHE="$(CURDIR)/.cache/flutter-pub"; \
	fi; flutter pub get --enforce-lockfile && flutter analyze --no-pub && flutter test --no-pub --reporter expanded

test-release: test flutter-mac
	$(MAKE) test-flutter-host
	$(MAKE) flutter-qa

test: test-flutter test-import all build/audio-test build/audio07-test build/audio08-test build/close-test build/native05-test
	build/audio-test
	build/audio07-test
	build/audio08-test
	build/close-test
	build/native05-test
	build/native05-test --smoke
	build/native05-test --smoke-codex
	.venv/bin/python -m unittest discover -s tests
	node --test tests/ui051-chat.js

replay: build/audio-test
	.venv/bin/python -B -m scripts.verify_replay

smoke: all
	mkdir -p output/v052
	$(BIN) --smoke

smoke-codex: all
	mkdir -p output/v052
	$(BIN) --smoke-codex

smoke-research: all
	mkdir -p output/v052
	$(BIN) --smoke-codex --research
