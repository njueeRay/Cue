// Real application hotkey registrations, fake key events in this process only.
// No device capture, Flutter engine, global event posting or user defaults changes.
#define main cue_application_entry
#import "../native/FlutterMain.m"
#undef main
#import <assert.h>

@interface HostTest : CueFlutter
@property NSDictionary *last, *command;
@property NSMutableArray *sent, *rendered;
@end
@implementation HostTest
- (void)render:(NSDictionary *)packet { self.last = packet; [self.rendered addObject:packet]; }
- (void)send:(NSDictionary *)packet { self.command = packet; [self.sent addObject:packet[@"cmd"]]; }
- (void)capture:(__unused NSString *)source { abort(); }
- (void)refreshMeeting {}
- (NSDictionary *)permissionSnapshot { return @{@"event":@"permissions"}; }
@end

static void snapshots(void) {
    HostTest *h = [HostTest new];
    h.sessionID = @1;
    h.buffer = [NSMutableData data];
    h.rendered = [NSMutableArray array];
    NSMutableData *data = [NSMutableData data];
    void (^append)(NSDictionary *) = ^(NSDictionary *msg) {
        [data appendData:[NSJSONSerialization dataWithJSONObject:msg options:0 error:nil]];
        [data appendBytes:"\n" length:1];
    };
    NSMutableString *text = [NSMutableString string];
    for (int i=0;i<500;++i) {
        [text appendString:@"文"];
        append(@{@"event":@"preview", @"sid":@1, @"serial":@1, @"focus":@1, @"result":@{@"headline":text}});
    }
    append(@{@"event":@"preview", @"sid":@1, @"serial":@1, @"focus":@1, @"result":@{@"headline":@"改"}});
    append(@{@"event":@"preview", @"sid":@1, @"serial":@2, @"focus":@1, @"result":@{@"headline":@"改写"}});
    append(@{@"event":@"chatPreview",@"sid":@1,@"serial":@2,@"delta":@"私"});
    append(@{@"event":@"chatPreview",@"sid":@1,@"serial":@2,@"delta":@"聊"});
    append(@{@"event":@"result",@"sid":@1,@"serial":@2,@"result":@{@"headline":@"终稿"}});
    [h consume:[data subdataWithRange:NSMakeRange(0,data.length-3)]];
    assert(h.rendered.count==5 && [h.rendered[0][@"result"][@"headline"] isEqual:text]);
    assert([h.rendered[1][@"result"][@"headline"] isEqual:@"改"]);
    assert([h.rendered[2][@"result"][@"headline"] isEqual:@"改写"]);
    assert([h.rendered[3][@"delta"] isEqual:@"私"] && [h.last[@"delta"] isEqual:@"聊"]);
    [h consume:[data subdataWithRange:NSMakeRange(data.length-3,3)]];
    assert([h.last[@"result"][@"headline"] isEqual:@"终稿"] && h.rendered.count==6);
    puts("PASS 500 adjacent live snapshots, revision, serial change, both private deltas, split terminal");
}
static void deliver(UInt32 token, UInt32 kind) {
    EventRef e;
    assert(CreateEvent(NULL, kEventClassKeyboard, kind, GetCurrentEventTime(), 0, &e)==noErr);
    EventHotKeyID key = {'Cue5', token};
    assert(SetEventParameter(e, kEventParamDirectObject, typeEventHotKeyID, sizeof(key), &key)==noErr);
    assert(SendEventToEventTarget(e, GetApplicationEventTarget())==noErr);
    ReleaseEvent(e);
}

static void registration(void) {
    CueHotkey *launcher = [CueHotkey new], *answer = [CueHotkey new], *other = [CueHotkey new];
    __block int shows = 0, asks = 0;
    launcher.pressed = ^(NSTimeInterval t) { assert(t>0); ++shows; };
    answer.pressed = ^(NSTimeInterval t) { assert(t>0); ++asks; };
    BOOL a = [launcher bind:@"optionSpace"], b = [answer bind:@"ctrlOptionSpace"];
    printf("Carbon optionSpace=%d ctrlOptionSpace=%d\n",a,b);
    if (a) {
        assert(![other bind:@"optionSpace"]);
        deliver(1,kEventHotKeyPressed);
        deliver(1,kEventHotKeyPressed);
        deliver(1,kEventHotKeyReleased);
        assert(shows==1 && asks==0);
    }
    if (b) {
        deliver(2,kEventHotKeyPressed);
        deliver(2,kEventHotKeyReleased);
        assert(shows==a && asks==1);
        [answer unbind];
        assert([other bind:@"ctrlOptionSpace"]);
    }
    [other unbind];
    [launcher unbind];
    if (a) assert([other bind:@"optionSpace"]);
    [other unbind];
    assert([answer bind:@"off"]);
    puts("PASS independent press, repeat suppression, conflict and unbind on available keys");
}
static void lifecycle(void) {
    HostTest *h = [HostTest new];
    h.sent = [NSMutableArray array];
    h.sessionID = @1;
    h.ready = YES;
    h.normalWindow = [NSWindow new];
    h.panel = [NSPanel new];
    h.window = h.normalWindow;
    NSViewController *controller = [NSViewController new];
    controller.view = [[NSView alloc] initWithFrame:NSMakeRect(0,0,490,490)];
    h.window.contentViewController = controller;
    [h handleCommand:@{@"cmd":@"start",@"sid":@1,@"source":@"text"}];
    [h engineEvent:@{@"event":@"started",@"sid":@2,@"source":@"text"}];
    assert([h windowShouldClose:h.window]);
    [h sizeWindow:YES];
    assert([h windowShouldClose:h.window]);
    assert(h.panel.contentViewController==controller && h.window==h.panel && h.active);
    [h keyPressed:1234];
    assert([h.last[@"event"] isEqual:@"hotkey"] && [h.last[@"pressedAt"] intValue]==1234);
    assert(![h hideWindow:h.window] && h.stopping && [h.sent.lastObject isEqual:@"stop"]);
    [h engineEvent:@{@"event":@"draining",@"sid":@2}];
    [h engineEvent:@{@"event":@"stopped",@"sid":@2}];
    assert(!h.window.visible && !h.compact && !h.active && !h.hideAfterStop);
    assert(h.normalWindow.contentViewController==controller);
    [h keyPressed:4567];
    assert([h.last[@"event"] isEqual:@"stopped"]);
    [h showCue:nil];
    assert(h.window.visible && !h.active && h.sent.count==2);
    [h handleCommand:@{@"cmd":@"start",@"sid":@2,@"source":@"both"}];
    assert(![h hideWindow:h.window]);
    [h engineEvent:@{@"event":@"started",@"sid":@3,@"source":@"both"}];
    assert(!h.listen && [h.sent.lastObject isEqual:@"stop"]);
    assert([h.last[@"event"] isEqual:@"started"] && [h.last[@"aborted"] boolValue] && [h.last[@"sid"] intValue]==3);
    [h engineEvent:@{@"event":@"stopped",@"sid":@3}];
    assert(!h.active && !h.window.visible);
    [h showCue:nil];
    [h engineEvent:@{@"event":@"started",@"sid":@4,@"source":@"text",@"keep":@YES}];
    [h hideWindow:h.window];
    [h engineEvent:@{@"event":@"stopped",@"sid":@4,@"saving":@YES}];
    assert(h.window.visible && h.protectSave);
    [h engineEvent:@{@"event":@"saveResult",@"sid":@4,@"saved":@""}];
    assert(h.window.visible && h.saveFailed && !h.hideAfterStop);
    [h.window orderOut:nil];
    puts("PASS controller transfer, close exits, hide-stop, reopen, startup race, failed save recovery");
}
static void systemHiding(void) {
    HostTest *h = [HostTest new];
    h.sent = [NSMutableArray array];
    h.window = [NSWindow new];
    h.ready = YES;
    [h engineEvent:@{@"event":@"started",@"sid":@5,@"source":@"both"}];
    assert(h.listen);
    [h applicationWillHide:[NSNotification notificationWithName:NSApplicationWillHideNotification object:NSApp]];
    assert(h.stopping && !h.listen && [h.sent.lastObject isEqual:@"stop"]);
    [h engineEvent:@{@"event":@"stopped",@"sid":@5}];
    [h handleCommand:@{@"cmd":@"start",@"sid":@5,@"source":@"both"}];
    assert(!h.startPending && [h.last[@"event"] isEqual:@"notice"]);
    [h applicationDidUnhide:[NSNotification notificationWithName:NSApplicationDidUnhideNotification object:NSApp]];
    assert(!h.listen && !h.active);
    [h engineEvent:@{@"event":@"started",@"sid":@6,@"source":@"mic"}];
    [h windowWillMiniaturize:[NSNotification notificationWithName:NSWindowWillMiniaturizeNotification object:h.window]];
    assert(h.stopping && !h.listen && [h.sent.lastObject isEqual:@"stop"]);
    [h engineEvent:@{@"event":@"stopped",@"sid":@6}];
    h.testing=YES; h.listen=@6;
    [h applicationWillHide:[NSNotification notificationWithName:NSApplicationWillHideNotification object:NSApp]];
    assert(!h.testing && !h.listen);
    puts("PASS Dock hide, minimize, sound-test release, no hidden restart, session generation");
}
// A full writer queue must mark the first dropped packet, not the time at which
// the gap eventually makes it through the pipe. Track both channels independently.
static void gapClock(void) {
    CueFlutter *h = [CueFlutter new];
    h.writer = dispatch_queue_create("cue.test.gap", DISPATCH_QUEUE_SERIAL);
    h.pcmSlots = dispatch_semaphore_create(1);
    NSPipe *pipe = [NSPipe pipe];
    h.input = pipe.fileHandleForWriting;
    dispatch_suspend(h.writer);
    for (NSUInteger i=0; i<4; ++i)
        [h send:@{@"cmd":@"pcm", @"sid":@1, @"channel":i==3 ? @"mic" : @"system",
                  @"receivedAt":@(101+i), @"data":@"AAA="}];
    dispatch_resume(h.writer);
    dispatch_sync(h.writer, ^{});
    [h send:@{@"cmd":@"pcm", @"sid":@1, @"channel":@"system", @"receivedAt":@105, @"data":@"AAA="}];
    [h send:@{@"cmd":@"gap", @"sid":@1, @"channel":@"system"}];
    dispatch_sync(h.writer, ^{});
    [h.input closeFile];
    NSData *data = pipe.fileHandleForReading.readDataToEndOfFile;
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    NSMutableArray *events = [NSMutableArray array];
    for (NSString *line in [text componentsSeparatedByString:@"\n"]) {
        if (!line.length) continue;
        [events addObject:[NSJSONSerialization JSONObjectWithData:[line dataUsingEncoding:NSUTF8StringEncoding]
                                                          options:0 error:nil]];
    }
    assert(events.count == 5);
    assert([events[0][@"cmd"] isEqual:@"pcm"]);
    assert([events[1][@"cmd"] isEqual:@"gap"] && [events[1][@"receivedAt"] intValue] == 102);
    assert([events[2][@"channel"] isEqual:@"mic"] && [events[2][@"receivedAt"] intValue] == 104);
    assert([events[3][@"cmd"] isEqual:@"pcm"] && ![h.droppedChannels containsObject:@"system"]);
    assert([events[4][@"receivedAt"] doubleValue] > 0);
    puts("PASS full writer, distinct lanes, first dropped time, gap clock and resumption");
}

static void actionTime(void) {
    HostTest *app = [HostTest new];
    app.sessionID = @42;
    double before = NSProcessInfo.processInfo.systemUptime;
    [app handleCommand:@{@"cmd":@"ask",@"sid":@42,@"action":@"latest"}];
    double when = [app.command[@"pressedAt"] doubleValue];
    assert(when>=before && when<=NSProcessInfo.processInfo.systemUptime);
    [app handleCommand:@{@"cmd":@"ask",@"sid":@42,@"action":@"latest",@"pressedAt":@12}];
    assert([app.command[@"pressedAt"] doubleValue]==12);
    [app handleCommand:@{@"cmd":@"ask",@"sid":@42,@"action":@"cue",@"id":@1}];
    assert(!app.command[@"pressedAt"]);
    puts("PASS stamped answer, preserved hotkey, explicit selection independent");
}

static void diagnostics(void) {
    CueDiagnostics *trace = [CueDiagnostics new];
    for (NSUInteger i=0;i<700;i++) {
        [trace observe:@{@"event":@"turn",@"channel":@"mic",@"serial":@(i), @"text":@"NEVER",
                         @"turn":@{@"id":@(i),@"text":@"NEVER"},@"start":@1,@"end":@1.5}];
    }
    [trace observe:@{@"event":@"chatPreview",@"text":@"NEVER"}];
    [trace observe:@{@"event":@"notice",@"code":@"NEVER",@"message":@"NEVER",@"channel":@"NEVER",
                     @"serial":@"NEVER",@"state":@"NEVER"}];
    NSData *data = trace.snapshot;
    assert(![[[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] containsString:@"NEVER"]);
    NSArray *rows = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil][@"events"];
    assert(rows.count==512 && [rows.firstObject[@"durationMs"] intValue]==500);
    [trace observe:@{@"event":@"reset"}];
    assert([NSJSONSerialization JSONObjectWithData:trace.snapshot options:0 error:nil][@"events"]!=nil);
    NSArray *after = [NSJSONSerialization JSONObjectWithData:trace.snapshot options:0 error:nil][@"events"];
    assert(after.count==0);
    puts("PASS bounded diagnostics, no text, no preview, anonymous event metadata, reset");
}

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        diagnostics();
        actionTime();
        snapshots();
        gapClock();
        registration();
        lifecycle();
        systemHiding();
    }
    return 0;
}
