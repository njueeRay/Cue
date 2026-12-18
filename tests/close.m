// Run only the native delegate paths, no web view, recording, or real exit dialog.
#define main cue_application_entry
#import "../native/main.m"
#undef main
#import "../native/CueBridge.h"
#import <assert.h>

@interface FakeAudio : MCAudio
@property (copy) void (^pcm)(NSString *, NSData *);
@property (copy) void (^status)(NSString *, NSString *);
@property BOOL stopped;
@end

@implementation FakeAudio
- (void)startWithSource:(__unused NSString *)source pcm:(void (^)(NSString *, NSData *))pcm
                 status:(void (^)(NSString *, NSString *))status {
    self.pcm = pcm;
    self.status = status;
}
- (void)stop { self.stopped = YES; }
@end

@interface TestCue : Cue
@property NSModalResponse answer;
@property NSUInteger dialogs, sent;
@property NSString *lastEvent;
@property NSDictionary *lastCommand;
@end

@implementation TestCue
- (MCAudio *)newCapture { assert(!self.smoke); return [FakeAudio new]; }
- (NSDictionary *)permissionSnapshot { return @{@"event":@"permissions"}; }
- (void)send:(NSDictionary *)msg {
    if ([@[@"pause", @"stop"] containsObject:msg[@"cmd"]]) {
        assert(!self.listen && !self.asrReady);
        for (FakeAudio *channel in self.channels.allValues) assert(channel.stopped);
    }
    self.lastCommand = msg;
    self.sent++;
}
- (NSModalResponse)confirmLeave:(NSAlert *)alert {
    assert(alert.buttons.count == 3);
    assert([alert.buttons[1].keyEquivalent isEqual:@"\033"]);
    assert([alert.informativeText containsString:@"私聊和回答不会保存"]);
    self.dialogs++;
    return self.answer;
}
- (void)display:(NSDictionary *)msg { self.lastEvent = msg[@"event"]; }
@end

static void testImports(void) {
    NSURL *build = [NSURL fileURLWithPath:@"build" isDirectory:YES];
    NSURL *base = [build URLByAppendingPathComponent:NSUUID.UUID.UUIDString];
    NSURL *md = [base URLByAppendingPathExtension:@"MD"];
    NSURL *txt = [base URLByAppendingPathExtension:@"txt"];
    NSURL *pdf = [base URLByAppendingPathExtension:@"pdf"];
    NSString *body = [@"" stringByPaddingToLength:59999 withString:@"字" startingAtIndex:0];
    body = [body stringByAppendingString:@"𠀀"];
    assert([body writeToURL:md atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    NSDictionary *item = CueReadDocument(md);
    assert([item[@"event"] isEqual:@"import"] && [item[@"name"] isEqual:md.lastPathComponent]);
    assert([item[@"text"] isEqual:body]);
    assert([[body stringByAppendingString:@"超"] writeToURL:txt atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    item = CueReadDocument(txt);
    assert([item[@"event"] isEqual:@"notice"] && [item[@"message"] containsString:@"60000"] && !item[@"text"]);
    assert([[NSData dataWithBytes:"\xff" length:1] writeToURL:txt atomically:NO]);
    assert([CueReadDocument(txt)[@"event"] isEqual:@"notice"]);
    assert([@"\n " writeToURL:txt atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    assert([CueReadDocument(txt)[@"event"] isEqual:@"notice"]);
    assert([@"完整正文" writeToURL:txt atomically:NO encoding:NSUTF8StringEncoding error:nil]);
    assert([CueReadDocument(txt)[@"text"] isEqual:@"完整正文"]);

    NSTextField *view = [NSTextField labelWithString:@"Cue fixture"];
    view.frame = NSMakeRect(0,0,220,40);
    assert([[view dataWithPDFInsideRect:view.bounds] writeToURL:pdf atomically:NO]);
    item = CueReadDocument(pdf);
    assert([item[@"event"] isEqual:@"import"] && [item[@"text"] containsString:@"Cue"]);
    view.stringValue = @"";
    assert([[view dataWithPDFInsideRect:view.bounds] writeToURL:pdf atomically:NO]);
    assert([CueReadDocument(pdf)[@"event"] isEqual:@"notice"]);
    for (NSURL *url in @[md,txt,pdf]) assert([NSFileManager.defaultManager removeItemAtURL:url error:nil]);
}

static void testCaptures(void) {
    TestCue *app = [TestCue new];
    [app engineEvent:@{@"event":@"hello", @"sid":@1}];
    for (NSString *cmd in @[@"chat",@"context",@"select",@"unpin",@"start"]) {
        NSDictionary *request = @{@"cmd":cmd, @"sid":@1, @"text":@"测试"};
        [app handleCommand:request];
        assert([app.lastCommand isEqual:request]);
    }
    [app engineEvent:@{@"event":@"started", @"sid":@2, @"source":@"both", @"keep":@YES}];
    assert(!app.channels.count);
    [app engineEvent:@{@"event":@"asr", @"sid":@2, @"state":@"ready"}];
    FakeAudio *mic = (id)app.channels[@"mic"], *system = (id)app.channels[@"system"];
    assert(mic && system);
    [app handleCommand:@{@"cmd":@"retry", @"sid":@2, @"channel":@"mic"}];
    assert(mic.stopped && !system.stopped);
    mic.status(@"ended", @"");
    assert(mic != app.channels[@"mic"] && system == app.channels[@"system"]);
    NSUInteger beforeRetryFrame = app.sent;
    mic.pcm(@"mic", [NSData data]);
    assert(app.sent == beforeRetryFrame);
    mic = (id)app.channels[@"mic"];
    mic.pcm(@"mic", [NSData data]);
    assert([app.lastCommand[@"cmd"] isEqual:@"pcm"]);

    [app handleCommand:@{@"cmd":@"pause", @"sid":@2}];
    assert(app.stopping && [app.lastCommand[@"cmd"] isEqual:@"pause"]);
    [app engineEvent:@{@"event":@"draining", @"sid":@2}];
    [app engineEvent:@{@"event":@"stopped", @"sid":@2, @"paused":@YES, @"save_failed":@NO}];
    assert(app.finishing && app.endEvent && ![app canLeave]);
    system.status(@"ended", @"");
    assert([app.lastEvent isEqual:@"draining"]);
    mic.status(@"ended", @"");
    assert([app.lastEvent isEqual:@"stopped"] && app.paused && !app.saveFailed && app.protectSave);
    app.answer = NSAlertSecondButtonReturn;
    assert(![app canLeave] && app.dialogs == 1);
    [app handleCommand:@{@"cmd":@"resume", @"sid":@2}];
    assert([app.lastCommand[@"cmd"] isEqual:@"resume"] && !app.listen);
    [app engineEvent:@{@"event":@"started", @"sid":@3, @"source":@"system", @"keep":@YES}];
    [app engineEvent:@{@"event":@"asr", @"sid":@3, @"state":@"ready"}];
    FakeAudio *current = (id)app.channels[@"system"];
    assert(current && app.channels.count == 1 && current != system);
    NSUInteger sent = app.sent;
    for (NSString *cmd in @[@"start",@"resume",@"reset",@"pause",@"stop",@"retry"])
        [app handleCommand:@{@"cmd":cmd, @"sid":@2, @"channel":@"system"}];
    [app engineEvent:@{@"event":@"draining", @"sid":@2}];
    [app engineEvent:@{@"event":@"reset", @"sid":@2}];
    [app engineEvent:@{@"event":@"asr", @"sid":@2, @"state":@"error"}];
    system.pcm(@"system", [NSData data]);
    assert(app.sent == sent && !current.stopped && [app.listen isEqual:@3] && !app.stopping);

    // New ASR is ready before the old capture confirms release.
    [app engineEvent:@{@"event":@"started", @"sid":@4, @"source":@"mic"}];
    [app engineEvent:@{@"event":@"asr", @"sid":@4, @"state":@"ready"}];
    assert(current.stopped && !app.channels[@"mic"]);
    current.status(@"ended", @"");
    mic = (id)app.channels[@"mic"];
    assert(mic && app.channels.count == 1);
    [app engineEvent:@{@"event":@"reset", @"sid":@5}];
    assert(mic.stopped && !app.listen && !app.asrReady);
    mic.status(@"ended", @"");
    assert(!app.channels.count);

    [app handleCommand:@{@"cmd":@"testSound", @"sid":@5, @"source":@"mic"}];
    mic = (id)app.channels[@"mic"];
    mic.pcm(@"mic", [NSData data]);
    assert(app.testing && app.sent == sent);
    [app handleCommand:@{@"cmd":@"endTest", @"sid":@5}];
    mic.status(@"ended", @"");
    assert(!app.testing && [app.lastEvent isEqual:@"testEnded"]);
    app.smoke = YES;
    [app handleCommand:@{@"cmd":@"testSound", @"sid":@5, @"source":@"both"}];
    assert(app.testing && !app.channels.count);
    [app handleCommand:@{@"cmd":@"endTest", @"sid":@5}];
    [app engineEvent:@{@"event":@"started", @"sid":@6, @"source":@"both"}];
    [app engineEvent:@{@"event":@"asr", @"sid":@6, @"state":@"ready"}];
    assert(app.asrReady && !app.channels.count);
    [app handleCommand:@{@"cmd":@"stop", @"sid":@6}];
    assert([app.lastCommand[@"cmd"] isEqual:@"stop"]);
}

static void testLostRenderer(void) {
    TestCue *app = [TestCue new];
    app.ready = YES;
    [app engineEvent:@{@"event":@"started", @"sid":@9, @"source":@"mic", @"keep":@YES}];
    [app engineEvent:@{@"event":@"asr", @"sid":@9, @"state":@"ready"}];
    FakeAudio *mic = (id)app.channels[@"mic"];
    [app webViewWebContentProcessDidTerminate:[[WKWebView alloc] initWithFrame:NSZeroRect]];
    assert(app.rendererLost && mic.stopped && !app.listen && app.stopping && app.protectSave);
    assert([app.lastCommand[@"cmd"] isEqual:@"stop"]);
    [app engineEvent:@{@"event":@"draining", @"sid":@9}];
    mic.status(@"ended", @"");
    [app engineEvent:@{@"event":@"stopped", @"sid":@9, @"save_failed":@YES}];
    assert([app.lastCommand[@"cmd"] isEqual:@"retrySave"]);
    app.exiting = YES;
}

static void testDemoIsolation(void) {
    TestCue *app = [TestCue new];
    [app engineEvent:@{@"event":@"started", @"sid":@2, @"source":@"both", @"demo":@YES}];
    app.asrReady = YES;
    [app capture:@"mic"];
    [app capture:@"system"];
    [app handleCommand:@{@"cmd":@"retry", @"sid":@2, @"channel":@"mic"}];
    assert(app.demo && !app.smoke && !app.channels.count);
    [app handleCommand:@{@"cmd":@"stop", @"sid":@2}];
    assert(!app.listen);
    [app engineEvent:@{@"event":@"stopped", @"sid":@2}];
    [app engineEvent:@{@"event":@"reset", @"sid":@3}];
    assert(!app.demo);
}

static void testPausedCloseAndFailures(void) {
    TestCue *app = [TestCue new];
    app.ready = YES;
    [app engineEvent:@{@"event":@"started", @"sid":@8, @"source":@"mic", @"keep":@YES}];
    [app engineEvent:@{@"event":@"asr", @"sid":@8, @"state":@"ready"}];
    FakeAudio *mic = (id)app.channels[@"mic"];
    [app engineEvent:@{@"event":@"asr", @"sid":@8, @"state":@"error"}];
    assert(mic.stopped && !app.listen && app.active);
    mic.status(@"ended", @"");
    [app handleCommand:@{@"cmd":@"pause", @"sid":@8}];
    [app engineEvent:@{@"event":@"draining", @"sid":@8}];
    [app engineEvent:@{@"event":@"stopped", @"sid":@8, @"paused":@YES, @"save_failed":@NO}];
    app.answer = NSAlertFirstButtonReturn;
    assert(![app canLeave] && [app.lastEvent isEqual:@"closeRequest"]);
    [app handleCommand:@{@"cmd":@"stop", @"sid":@8}];
    assert(app.stopping && [app.lastCommand[@"cmd"] isEqual:@"stop"]);
    [app engineEvent:@{@"event":@"draining", @"sid":@8}];
    [app engineEvent:@{@"event":@"stopped", @"sid":@8, @"paused":@NO, @"save_failed":@YES}];
    assert(!app.paused && app.saveFailed && app.protectSave && !app.quitAfterSave);
    [app handleCommand:@{@"cmd":@"retrySave", @"sid":@8}];
    [app engineEvent:@{@"event":@"saveResult", @"sid":@8, @"saved":@"fixture"}];
    assert([app canLeave]);

    [app engineEvent:@{@"event":@"started", @"sid":@9, @"source":@"mic"}];
    [app engineEvent:@{@"event":@"asr", @"sid":@9, @"state":@"ready"}];
    mic = (id)app.channels[@"mic"];
    [app handleCommand:@{@"cmd":@"stop", @"sid":@9}];
    [app engineEvent:@{@"event":@"draining", @"sid":@9}];
    [app engineEvent:@{@"event":@"stopped", @"sid":@9, @"save_failed":@NO}];
    mic.status(@"error", @"模拟释放失败");
    assert(app.releaseWarning && [app.lastEvent isEqual:@"fatal"] && !app.listen);
}

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        testImports();
        testCaptures();
        testLostRenderer();
        testDemoIsolation();
        testPausedCloseAndFailures();
        NSWindow *window = [NSWindow new];
        TestCue *app = [TestCue new];
        app.window = window;
        [window setFrame:NSMakeRect(100,100,650,760) display:NO];
        [app sizeWindow:YES];
        assert(NSEqualSizes(window.frame.size, NSMakeSize(520,398)));
        assert(NSEqualSizes(window.minSize, NSMakeSize(420,345)));
        [app sizeWindow:NO];
        assert(NSEqualSizes(window.frame.size, NSMakeSize(650,760)));
        assert(NSEqualSizes(window.minSize, NSMakeSize(460,585)));
        app.ready = YES;
        assert([app windowShouldClose:window]);
        assert([app applicationShouldTerminate:NSApp] == NSTerminateNow);
        assert(!app.dialogs);
        [app engineEvent:@{@"event":@"started", @"sid":@1, @"source":@"text", @"keep":@YES}];
        app.answer = NSAlertSecondButtonReturn;
        assert(![app windowShouldClose:window]);
        assert([app applicationShouldTerminate:NSApp] == NSTerminateCancel);
        assert(app.dialogs == 2 && !app.quitAfterSave && app.protectSave);

        app.answer = NSAlertFirstButtonReturn;
        assert(![app windowShouldClose:window]);
        assert([app.lastEvent isEqual:@"closeRequest"]);
        assert([app applicationShouldTerminate:NSApp] == NSTerminateCancel);
        assert(app.dialogs == 3 && app.quitAfterSave);
        [app engineEvent:@{@"event":@"draining", @"sid":@1}];
        assert(![app windowShouldClose:window]);
        [app engineEvent:@{@"event":@"stopped", @"sid":@1, @"save_failed":@YES}];
        assert(!app.quitAfterSave && app.saveFailed && app.protectSave && !app.finishing);
        app.answer = NSAlertSecondButtonReturn;
        assert([app applicationShouldTerminate:NSApp] == NSTerminateCancel);
        [app engineEvent:@{@"event":@"saveResult", @"sid":@1, @"saved":@"fixture"}];
        assert([app applicationShouldTerminate:NSApp] == NSTerminateNow);
        [app engineEvent:@{@"event":@"started", @"sid":@2, @"source":@"text", @"keep":@YES}];
        app.answer = NSAlertThirdButtonReturn;
        assert([app windowShouldClose:window]);
        assert(!app.protectSave);
        Cue *fatal = [Cue new];
        fatal.ready = fatal.protectSave = fatal.finishing = fatal.quitAfterSave = YES;
        [fatal display:@{@"event":@"fatal"}];
        assert([fatal windowShouldClose:window]);
        puts("native close delegate tests passed (capture lifecycle, commands, TXT/MD/PDF)");
    }
    return 0;
}
