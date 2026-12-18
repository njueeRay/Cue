#import "CueHost.h"
#import <WebKit/WebKit.h>
#import <AVFoundation/AVFoundation.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import "Smoke.h"

@interface Cue : CueHost <WKScriptMessageHandler, WKNavigationDelegate>
@property WKWebView *web;
@end

@implementation Cue
- (BOOL)usesProjectEnvironment { return YES; }
- (NSURL *)pythonURL { return [self.root URLByAppendingPathComponent:@".venv/bin/python"]; }
- (void)render:(NSDictionary *)payload {
    [self.web callAsyncJavaScript:@"window.receive(payload)" arguments:@{@"payload":payload}
                          inFrame:nil inContentWorld:WKContentWorld.pageWorld
                completionHandler:^(__unused id result, NSError *error) {
        if (error) NSLog(@"Cue UI error %ld", (long)error.code);
    }];
}

- (void)rendererReady {
    if ([self isBenchmark]) {
        NSString *script = [NSString stringWithContentsOfURL:[self.root URLByAppendingPathComponent:@"native/Benchmark.js"] encoding:NSUTF8StringEncoding error:nil];
        NSData *spec = [NSData dataWithContentsOfURL:[self.root URLByAppendingPathComponent:@"output/v052/acoustic-prompts.json"]];
        NSArray *items = spec ? [NSJSONSerialization JSONObjectWithData:spec options:0 error:nil] : nil;
        if (items.count != 40 || !script.length) exit(8);
        // Pass only the synthetic context, deliberately omit expected speech & recognition.
        NSMutableArray *safe = [NSMutableArray array];
        for (NSDictionary *x in items) [safe addObject:@{@"id":x[@"id"],@"group":x[@"group"],@"context":x[@"context"]}];
        NSString *list = [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:safe options:0 error:nil] encoding:NSUTF8StringEncoding];
        [self.web evaluateJavaScript:[script stringByAppendingFormat:@"\nmeasure(%@);void 0",list] completionHandler:^(__unused id obj,NSError *e) {
            if (e) {NSLog(@"Benchmark %@",e);exit(8);}
        }];
    } else if (self.smoke) runSmoke(self.web, self.root);
    else [super rendererReady];
}

- (void)sizeWindow:(BOOL)compact {
    if (self.panel) { [super sizeWindow:compact]; return; }
    if (compact == self.compact) return;
    self.compact = compact;
    // 独立诊断窗口沿用原有尺寸。
    NSRect frame = self.window.frame;
    if (compact) {
        self.largeFrame = frame;
        self.window.minSize = NSMakeSize(420,345);
        frame.origin.y += frame.size.height - 398;
        frame.size = NSMakeSize(520,398);
    } else {
        self.window.minSize = NSMakeSize(460,585);
        frame.origin.y += frame.size.height - self.largeFrame.size.height;
        frame.size = self.largeFrame.size;
    }
    [self.window setFrame:[self.window constrainFrameRect:frame toScreen:self.window.screen]
                  display:YES animate:NO];
}
- (void)userContentController:(__unused WKUserContentController *)controller
      didReceiveScriptMessage:(WKScriptMessage *)message {
    if (!message.frameInfo.mainFrame || ![message.body isKindOfClass:NSDictionary.class]) return;
    [self handleCommand:message.body];
}

- (BOOL)isBenchmark {
    NSArray *args = NSProcessInfo.processInfo.arguments;
    return self.smoke && [args containsObject:@"--smoke-codex"] && [args containsObject:@"--bench"];
}

- (NSURL *)entryPage {
    return [NSBundle.mainBundle URLForResource:@"index" withExtension:@"html"
                                  subdirectory:self.liveCheck ? @"diagnostics" : @"ui"];
}

- (void)webView:(__unused WKWebView *)view decidePolicyForNavigationAction:(WKNavigationAction *)action
 decisionHandler:(void (^)(WKNavigationActionPolicy))done {
    done([action.request.URL isEqual:self.entryPage] && action.targetFrame.mainFrame && !self.task
         ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
}

- (void)webViewWebContentProcessDidTerminate:(__unused WKWebView *)view {
    if (self.rendererLost || self.exiting) return;
    if (self.smoke) NSLog(@"Cue smoke renderer terminated");
    self.rendererLost = self.revoked = YES;
    [self silence];
    if ((self.protectSave || self.startPending) && self.ready && self.sessionID) {
        self.quitAfterSave = YES;
        if (self.retryingSave) {
            if (self.slowSave) [self offerRecovery];
        } else if (self.saveFailed) {
            self.quitAfterSave = NO;
            [self handleCommand:@{@"cmd":@"retrySave", @"sid":self.sessionID}];
        } else if (!self.stopping && !self.finishing) {
            [self handleCommand:@{@"cmd":@"stop", @"sid":self.sessionID}];
        }
        [self watchSave];
        return;
    }
    self.protectSave = NO;
    [NSApp terminate:nil];
}

- (void)applicationDidFinishLaunching:(__unused NSNotification *)n {
    signal(SIGPIPE, SIG_IGN);
    self.smoke = CueSmokeArguments(NSProcessInfo.processInfo.arguments);
    self.playbackOnly = !self.smoke && [NSProcessInfo.processInfo.arguments containsObject:@"--playback-check"];
    self.liveCheck = self.playbackOnly || (!self.smoke && [NSProcessInfo.processInfo.arguments containsObject:@"--live-check"]);
    self.root = NSBundle.mainBundle.bundleURL.URLByDeletingLastPathComponent.URLByDeletingLastPathComponent;
    if (!self.smoke && [NSProcessInfo.processInfo.arguments containsObject:@"--check-audio"]) {
        NSDictionary *check = [self permissionSnapshot];
        NSLog(@"Cue permission preflight mic=%@ screen=%@ (not a CoreAudio tap test)", check[@"mic"], @(CGPreflightScreenCaptureAccess()));
        [NSApp terminate:nil];
        return;
    }
    NSMenu *menu = [NSMenu new];
    NSMenu *app = [[NSMenu alloc] initWithTitle:@"Cue"];
    [app addItemWithTitle:@"退出 Cue" action:@selector(terminate:) keyEquivalent:@"q"];
    [menu addItemWithTitle:@"Cue" action:nil keyEquivalent:@""].submenu = app;
    NSMenu *edit = [[NSMenu alloc] initWithTitle:@"编辑"];
    [edit addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:@"复制" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];
    [menu addItemWithTitle:@"编辑" action:nil keyEquivalent:@""].submenu = edit;
    NSApp.mainMenu = menu;
    NSWindowStyleMask style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
                            | NSWindowStyleMaskResizable | NSWindowStyleMaskFullSizeContentView;
    NSRect initial = self.liveCheck ? NSMakeRect(0,0,650,760) : NSMakeRect(0,0,760,800);
    initial.size.height = MIN(initial.size.height, NSHeight(NSScreen.mainScreen.visibleFrame));
    self.window = [[NSWindow alloc] initWithContentRect:initial styleMask:style
                                                backing:NSBackingStoreBuffered defer:NO];
    self.window.delegate = self;
    self.window.title = @"Cue";
    self.window.titleVisibility = NSWindowTitleHidden;
    self.window.titlebarAppearsTransparent = YES;
    self.window.releasedWhenClosed = NO;
    self.window.minSize = NSMakeSize(460,585);
    self.window.level = NSNormalWindowLevel;
    if (!self.liveCheck) {
        self.normalWindow = self.window;
        NSWindowStyleMask panelStyle = (style & ~NSWindowStyleMaskMiniaturizable) | NSWindowStyleMaskNonactivatingPanel;
        self.panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(0,0,412,355) styleMask:panelStyle
                                                backing:NSBackingStoreBuffered defer:NO];
        self.panel.delegate = self;
        self.panel.title = @"Cue";
        self.panel.titleVisibility = NSWindowTitleHidden;
        self.panel.titlebarAppearsTransparent = YES;
        self.panel.releasedWhenClosed = NO;
        self.panel.hidesOnDeactivate = NO;
        self.panel.floatingPanel = YES;
        self.panel.level = NSFloatingWindowLevel;
        self.panel.minSize = NSMakeSize(360,345);
        self.panel.movableByWindowBackground = YES;
        self.panel.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary;
        self.hotkey = [CueHotkey new];
        __weak Cue *weakSelf = self;
        self.hotkey.pressed = ^(NSTimeInterval time) { [weakSelf keyPressed:time]; };
    }
    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
    [config.userContentController addScriptMessageHandler:self name:@"cue"];
    self.web = [[WKWebView alloc] initWithFrame:self.window.contentView.bounds configuration:config];
    self.web.navigationDelegate = self;
    self.window.contentView = self.web;
    NSURL *index = self.entryPage;
    [self.web loadFileURL:index allowingReadAccessToURL:index.URLByDeletingLastPathComponent];
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activate];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20*NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        if (!self.ready && self.smoke) { NSLog(@"No engine handshake"); exit(2); }
    });
}
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        __attribute__((objc_precise_lifetime)) Cue *delegate = [Cue new];
        app.delegate = delegate;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app run];
    }
    return 0;
}
