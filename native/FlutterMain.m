#import <FlutterMacOS/FlutterMacOS.h>
#import "CueHost.h"
#import "CueLimits.h"
#import "CueDiagnostics.h"

// Only the shell changes. Session IDs, PCM, permissions and imports live in CueHost.
@interface CueFlutter : CueHost
@property FlutterViewController *surface;
@property FlutterMethodChannel *bridge;
@property CueHotkey *launcher;
@property NSStatusItem *statusItem;
@property NSMenuItem *toggleKey;
@property BOOL bridgeReady, hideAfterStop, hiding, batching;
@property NSDictionary *queuedPreview;
@property CueDiagnostics *diagnostics;
@end

@implementation CueFlutter

- (void)render:(NSDictionary *)event {
    [self.diagnostics observe:event];
    if (!self.exiting && self.bridgeReady) [self.bridge invokeMethod:@"receive" arguments:event];
}

// Consecutive live previews are complete snapshots. Only the last snapshot of
// a single pipe read can be drawn in this frame. Never delay the first read or
// coalesce deltas, corrections, other turns or terminal events.
- (void)consume:(NSData *)fragment {
    self.batching = YES;
    [super consume:fragment];
    self.batching = NO;
    [self flushPreview];
}

- (void)flushPreview {
    NSDictionary *preview = self.queuedPreview;
    if (preview) {
        self.queuedPreview = nil;
        [super engineEvent:preview];
    }
}

- (void)connect {
    self.surface = [[FlutterViewController alloc] initWithProject:nil];
    self.surface.mouseTrackingMode = kFlutterMouseTrackingModeAlways;
    self.bridge = [FlutterMethodChannel methodChannelWithName:@"cue/bridge"
                                  binaryMessenger:self.surface.engine.binaryMessenger];
    __weak CueFlutter *weakSelf = self;
    [self.bridge setMethodCallHandler:^(FlutterMethodCall *call, FlutterResult result) {
        CueFlutter *host = weakSelf;
        if ([call.method isEqual:@"ready"]) {
            host.bridgeReady = YES;
            result(nil);
            return;
        }
        if (![call.method isEqual:@"send"]) { result(FlutterMethodNotImplemented); return; }
        NSDictionary *packet = call.arguments;
        if (!host.bridgeReady || ![packet isKindOfClass:NSDictionary.class] ||
            ![NSJSONSerialization isValidJSONObject:packet] || ![packet[@"cmd"] isKindOfClass:NSString.class]) {
            result([FlutterError errorWithCode:@"invalid_command" message:@"桌面消息格式无效" details:nil]);
            return;
        }
        // AppKit can wait for a Flutter frame while reparenting a visible view.
        // Finish the channel call before moving it on the merged UI/platform thread.
        if ([packet[@"cmd"] isEqual:@"compact"]) {
            result(nil);
            dispatch_async(dispatch_get_main_queue(), ^{
                CueFlutter *current = weakSelf;
                if (!current || current.exiting || current.hideAfterStop ||
                    ![packet[@"sid"] isEqual:current.sessionID]) return;
                [current handleCommand:packet];
            });
            return;
        }
        [host handleCommand:packet];
        result(nil);
    }];
    NSRect frame = self.window.frame;
    self.window.contentViewController = self.surface;
    [self.window setFrame:frame display:YES];
    [self.window makeFirstResponder:self.surface.view];
}

#ifdef CUE_QA
- (BOOL)isBenchmark { return [NSProcessInfo.processInfo.arguments containsObject:@"--bench"]; }
- (NSURL *)fixtureDirectory {
    BOOL range = [NSProcessInfo.processInfo.environment[@"CUE_QA_MODE"] isEqual:@"range"];
    return [NSBundle.mainBundle.resourceURL URLByAppendingPathComponent:range ? @"Range" : @"Bench" isDirectory:YES];
}
#endif

- (void)rendererReady {
    [super rendererReady];
    if (!self.smoke && self.toggleKey.state == NSControlStateValueMixed)
        [self display:@{@"event":@"notice", @"message":@"⌥空格已被占用，可从菜单栏打开 Cue。"}];
}

- (void)showCue:(id)sender {
    self.hideAfterStop = NO;
    if (NSApp.hidden) [NSApp unhide:sender];
    if (self.window.miniaturized) [self.window deminiaturize:sender];
    [NSApp activate];
    [self.window makeKeyAndOrderFront:sender];
}

- (BOOL)applicationShouldHandleReopen:(__unused NSApplication *)app hasVisibleWindows:(__unused BOOL)visible {
    [self showCue:nil];
    return YES;
}

- (void)toggleWindow {
    if (self.window.isVisible && (self.window.keyWindow || self.compact)) {
        [self hideWindow:self.window];
    } else [self showCue:nil];
}

- (void)abortedStart:(NSDictionary *)message {
    // Advance the client session before the forced stop, without showing a new panel.
    NSMutableDictionary *cancelled = [message mutableCopy];
    cancelled[@"aborted"] = @YES;
    [self display:cancelled];
}

- (void)stopBeforeHiding {
    if (self.testing) [self endSoundTest];
    if (self.startPending || self.active || self.paused || self.pausing)
        [self handleCommand:@{@"cmd":@"stop", @"sid":self.sessionID ?: @0}];
}

- (void)applicationWillHide:(__unused NSNotification *)note {
    self.hiding = YES;
    [self stopBeforeHiding];
}
- (void)applicationDidUnhide:(__unused NSNotification *)note { self.hiding = NO; }
- (void)windowWillMiniaturize:(NSNotification *)note {
    if (note.object == self.window) [self stopBeforeHiding];
}
- (void)handleCommand:(NSDictionary *)packet {
    NSString *cmd = packet[@"cmd"];
    if ([cmd isEqual:@"exportDiagnostics"]) {
        if ([packet[@"sid"] isEqual:self.sessionID]) [self.diagnostics presentIn:self.window];
        return;
    }
    // Stamp before enqueuing on the engine writer. Preserve the actual Carbon event time.
    if ([cmd isEqual:@"ask"] && [packet[@"action"] isEqual:@"latest"] && !packet[@"pressedAt"]) {
        NSMutableDictionary *timed = [packet mutableCopy];
        timed[@"pressedAt"] = @(NSProcessInfo.processInfo.systemUptime);
        packet = timed;
    }
    if ((self.hiding || self.window.miniaturized || self.hideAfterStop) &&
        [@[@"start", @"resume", @"testSound", @"retry"] containsObject:cmd]) {
        if ([cmd isEqual:@"testSound"]) [self display:@{@"event":@"testEnded"}];
        [self display:@{@"event":@"notice", @"message":@"请回到 Cue 窗口后重新开始收音。"}];
        return;
    }
#ifdef CUE_QA
    if ([cmd isEqual:@"qaInsert"]) {
        NSResponder *first = self.window.firstResponder;
        id<NSTextInputClient> input = [first isKindOfClass:NSView.class] ?
            [(NSView *)first inputContext].client : nil;
        if (!input && [first conformsToProtocol:@protocol(NSTextInputClient)]) input = (id)first;
        NSString *text = packet[@"text"];
        NSRange replacement = NSMakeRange(NSNotFound, 0);
        if ([packet[@"marked"] boolValue])
            [input setMarkedText:text selectedRange:NSMakeRange(text.length,0) replacementRange:replacement];
        else [input insertText:text replacementRange:replacement];
        [self display:@{@"event":@"qaInput", @"responder":NSStringFromClass(first.class) ?: @"none",
                        @"client":input ? NSStringFromClass([(id)input class]) : @"none",
                        @"key":@(self.window.keyWindow)}];
        return;
    }
#endif
    [super handleCommand:packet];
#ifdef CUE_QA
    // Exercise the real start/hide race before Python can reply on the main queue.
    if (self.startPending && [cmd isEqual:@"start"] && self.sessionID.integerValue==1 &&
        [NSProcessInfo.processInfo.environment[@"CUE_QA_MODE"] isEqual:@"abort"]) {
        [self hideWindow:self.window];
    }
    if ([cmd isEqual:@"qaReopen"] && !self.active && !self.startPending) [self showCue:nil];
#endif
}

// Red close and Cmd-W inherit CueHost’s save-aware termination. Only toggle hides.
- (BOOL)hideWindow:(NSWindow *)sender {
    if (sender != self.window || self.exiting) return YES;
    if (self.testing) [self endSoundTest];
    if (self.saveFailed || self.retryingSave || (self.protectSave && self.slowSave)) {
        [self offerRecovery];
        return NO;
    }
    // Do not leave a hidden capture running. Allow save recovery before hiding.
    if (self.startPending || self.active || self.paused || self.finishing || self.stopping) {
        self.hideAfterStop = YES;
        [self stopBeforeHiding];
    } else [sender orderOut:nil];
    return NO;
}

- (void)engineEvent:(NSDictionary *)event {
    if (self.batching && [event[@"event"] isEqual:@"preview"] &&
        [event[@"result"] isKindOfClass:NSDictionary.class] &&
        [event[@"result"][@"headline"] isKindOfClass:NSString.class] &&
        [event[@"result"][@"headline"] length] > 0) {
        NSDictionary *last = self.queuedPreview;
        if (last && (![last[@"sid"] isEqual:event[@"sid"]] ||
                     ![last[@"serial"] isEqual:event[@"serial"]] ||
                     ![last[@"focus"] isEqual:event[@"focus"]] ||
                     ![event[@"result"][@"headline"] hasPrefix:last[@"result"][@"headline"]])) [self flushPreview];
        self.queuedPreview = event;
        return;
    }
    [self flushPreview];
    [super engineEvent:event];
    if (!self.hideAfterStop || self.exiting || self.endEvent) return;
    if (self.saveFailed || [event[@"event"] isEqual:@"fatal"] || [event[@"event"] isEqual:@"notice"]) {
        self.hideAfterStop = NO;
        return;
    }
    if (!self.active && !self.startPending && !self.finishing && !self.stopping && !self.protectSave &&
        !self.paused && !self.retryingSave &&
        [@[@"stopped",@"saveResult"] containsObject:event[@"event"]]) {
        // The controller may be returning from the compact panel in the next Dart frame.
        if (self.compact) [self sizeWindow:NO];
        self.hideAfterStop = NO;
        [self.window orderOut:nil];
    }
}

- (void)toggleLauncher:(id)sender {
    BOOL enable = sender ? self.toggleKey.state != NSControlStateValueOn :
        ![NSUserDefaults.standardUserDefaults boolForKey:@"DisableCueLauncher"];
    if (sender) [NSUserDefaults.standardUserDefaults setBool:!enable forKey:@"DisableCueLauncher"];
    [self.launcher unbind];
    BOOL bound = enable && [self.launcher bind:@"optionSpace"];
    self.toggleKey.state = bound ? NSControlStateValueOn : enable ? NSControlStateValueMixed : NSControlStateValueOff;
    self.toggleKey.title = enable && !bound ? @"⌥空格已占用 · 重新尝试" : @"用 ⌥空格唤起 Cue";
    if (bound) NSLog(@"Cue launcher registered");
    if (!enable || bound) return;
    NSLog(@"Cue launcher unavailable");
    if (sender) [self display:@{@"event":@"notice",@"message":@"⌥空格已被其他应用占用。"}];
}

- (void)shortcut:(NSMenuItem *)item {
    if (![item.representedObject isEqual:@"cancel"]) [self showCue:nil];
    [self display:@{@"event":@"shortcut", @"action":item.representedObject}];
}

- (void)addActions:(NSMenu *)menu {
    for (NSArray *spec in @[@[@"新建对话",@"new",@"n"],@[@"添加资料…",@"import",@"o"],
                             @[@"本机记录",@"history",@"y"],@[@"模型与设置…",@"settings",@","],
                             @[@"切换浮窗",@"compact",@"l"],@[@"收音或暂停",@"listen",@"r"]]) {
        NSMenuItem *item = [menu addItemWithTitle:spec[0] action:@selector(shortcut:) keyEquivalent:spec[2]];
        item.target = self;
        item.representedObject = spec[1];
        if ([@[@"compact",@"listen"] containsObject:spec[1]])
            item.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagShift;
    }
}

- (void)menus {
    NSMenu *main = [NSMenu new];
    NSMenu *app = [[NSMenu alloc] initWithTitle:@"Cue"];
    [app addItemWithTitle:@"打开 Cue" action:@selector(showCue:) keyEquivalent:@""].target = self;
    [self addActions:app];
    [app addItem:NSMenuItem.separatorItem];
    [app addItemWithTitle:@"关闭并退出 Cue" action:@selector(performClose:) keyEquivalent:@"w"];
    [app addItemWithTitle:@"退出 Cue" action:@selector(terminate:) keyEquivalent:@"q"];
    [main addItemWithTitle:@"Cue" action:nil keyEquivalent:@""].submenu = app;
    NSMenu *edit = [[NSMenu alloc] initWithTitle:@"编辑"];
    [edit addItemWithTitle:@"撤销" action:@selector(undo:) keyEquivalent:@"z"];
    [edit addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:@"复制" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];
    [main addItemWithTitle:@"编辑" action:nil keyEquivalent:@""].submenu = edit;
    NSApp.mainMenu = main;
    if (self.smoke) return;
    self.statusItem = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
    self.statusItem.button.image = [NSImage imageWithSystemSymbolName:@"waveform" accessibilityDescription:@"Cue"];
    self.statusItem.button.toolTip = @"Cue";
    NSMenu *menu = [[NSMenu alloc] initWithTitle:@"Cue"];
    [menu addItemWithTitle:@"打开 Cue" action:@selector(showCue:) keyEquivalent:@""].target = self;
    [self addActions:menu];
    [menu addItem:NSMenuItem.separatorItem];
    self.toggleKey = [menu addItemWithTitle:@"用 ⌥空格唤起 Cue" action:@selector(toggleLauncher:) keyEquivalent:@""];
    self.toggleKey.target = self;
    [menu addItemWithTitle:@"退出 Cue" action:@selector(terminate:) keyEquivalent:@"q"];
    self.statusItem.menu = menu;
    self.launcher = [CueHotkey new];
    __weak CueFlutter *weakSelf = self;
    self.launcher.pressed = ^(__unused NSTimeInterval t) { [weakSelf toggleWindow]; };
    [self toggleLauncher:nil];
}

- (void)applicationDidFinishLaunching:(__unused NSNotification *)note {
    signal(SIGPIPE, SIG_IGN);
    self.root = [NSBundle.mainBundle.resourceURL URLByAppendingPathComponent:@"Core" isDirectory:YES];
#ifdef CUE_QA
    self.smoke = YES;
#endif
    self.diagnostics = [CueDiagnostics new];
    [self menus];
    NSWindowStyleMask style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable;
    NSRect screen = NSScreen.mainScreen.visibleFrame;
    self.normalWindow = [[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,MIN(788,NSWidth(screen)),MIN(850,NSHeight(screen)-36))
                        styleMask:style | NSWindowStyleMaskMiniaturizable backing:NSBackingStoreBuffered defer:NO];
    self.window = self.normalWindow;
    self.window.minSize = NSMakeSize(470,510);
    self.panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(0,0,495,510)
                 styleMask:style | NSWindowStyleMaskNonactivatingPanel backing:NSBackingStoreBuffered defer:NO];
    self.panel.minSize = NSMakeSize(360,345);
    self.panel.hidesOnDeactivate = NO;
    self.panel.floatingPanel = YES;
    self.panel.level = NSFloatingWindowLevel;
    self.panel.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary;
    for (NSWindow *w in @[self.window,self.panel]) {
        w.delegate = self;
        w.title = @"Cue";
        w.titleVisibility = NSWindowTitleHidden;
        w.titlebarAppearsTransparent = YES;
        w.releasedWhenClosed = NO;
        w.backgroundColor = [NSColor colorWithSRGBRed:1 green:.996 blue:.98 alpha:1];
    }
    self.hotkey = [CueHotkey new];
    __weak CueFlutter *weakSelf = self;
    self.hotkey.pressed = ^(NSTimeInterval time) { [weakSelf keyPressed:time]; };
    [self connect];
    [self.window center];
    [self showCue:nil];
}

- (void)applicationWillTerminate:(NSNotification *)notification {
    [self.launcher unbind];
    [super applicationWillTerminate:notification];
    [self.bridge setMethodCallHandler:nil];
    [self.surface.engine shutDownEngine];
}
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        __attribute__((objc_precise_lifetime)) CueFlutter *delegate = [CueFlutter new];
        app.delegate = delegate;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app run];
    }
    return 0;
}
