// 只测原生协议和状态机。替换所有实际音频、快捷键与引擎入口。
#define main cue_application_entry
#import "../native/main.m"
#undef main
#import "../native/CueBridge.h"
#import <CoreAudio/CATapDescription.h>
#import <assert.h>

@interface CueMockAudio : MCAudio
@property (copy) void (^status)(NSString *, NSString *);
@property (copy) void (^pcm)(NSString *, NSData *);
@property BOOL stopped;
@end
@implementation CueMockAudio
- (void)startWithSource:(__unused NSString *)source pcm:(void (^)(NSString *, NSData *))pcm
                 status:(void (^)(NSString *, NSString *))status {
    self.pcm = pcm;
    self.status = status;
}
- (void)stop { self.stopped = YES; }
@end

@interface CueMockKeys : CueHotkey
@property NSString *boundName;
@end
@implementation CueMockKeys
- (BOOL)bind:(NSString *)shortcut {
    self.boundName = shortcut;
    return ![shortcut isEqual:@"ctrlOptionReturn"];
}
- (void)unbind { self.boundName = nil; }
@end

@interface CueProbe : Cue
@property NSDictionary *lastEvent, *lastCommand;
@property NSUInteger sends, opened, dialogs;
@end
@implementation CueProbe
- (BOOL)playFixture:(void (^)(NSString *, NSData *, double))deliver {
    for (NSString *channel in @[@"system", @"mic"]) {
        deliver(channel, nil, 0);
        deliver(channel, [NSMutableData dataWithLength:3200], 0);
    }
    return YES;
}
- (MCAudio *)newCapture { self.opened++; return [CueMockAudio new]; }
- (void)send:(NSDictionary *)obj { self.lastCommand = obj; self.sends++; }
- (void)display:(NSDictionary *)msg { self.lastEvent = msg; }
- (void)offerRecovery { self.dialogs++; }
- (NSDictionary *)permissionSnapshot { return @{@"event":@"permissions"}; }
@end

static CueProbe *fixture(void) {
    CueProbe *cue = [CueProbe new];
    cue.hotkey = [CueMockKeys new];
    [cue engineEvent:@{@"event":@"hello", @"sid":@1}];
    return cue;
}

static void testResumeCrash(void) {
    CueProbe *cue = fixture();
    [cue handleCommand:@{@"cmd":@"start",@"source":@"both",@"scope":@"tencent",@"sid":@1}];
    [cue engineEvent:@{@"event":@"started",@"source":@"both",@"sid":@2,@"keep":@YES}];
    [cue engineEvent:@{@"event":@"asr",@"state":@"ready",@"sid":@2}];
    CueMockAudio *system = (id)cue.channels[@"system"], *mic = (id)cue.channels[@"mic"];
    assert(system.tencentOnly && mic && !mic.tencentOnly && cue.opened == 2);
    CueMockKeys *keys = (id)cue.hotkey;
    assert([keys.boundName isEqual:@"ctrlOptionSpace"]);
    NSUInteger count = cue.sends;
    [cue keyPressed:12.25];
    assert([cue.lastEvent[@"event"] isEqual:@"hotkey"] && cue.sends == count);
    [cue handleCommand:@{@"cmd":@"setHotkey",@"sid":@2,@"shortcut":@"ctrlOptionReturn"}];
    assert([cue.lastEvent[@"event"] isEqual:@"hotkeyState"] && ![cue.lastEvent[@"available"] boolValue]);
    [cue handleCommand:@{@"cmd":@"pause",@"sid":@2}];
    assert(system.stopped && mic.stopped && !keys.boundName);
    [cue engineEvent:@{@"event":@"draining",@"sid":@2}];
    mic.status(@"ended",@"");
    system.status(@"ended",@"");
    [cue engineEvent:@{@"event":@"stopped",@"sid":@2,@"paused":@YES}];
    [cue handleCommand:@{@"cmd":@"resume",@"sid":@2}];
    [cue webViewWebContentProcessDidTerminate:cue.web];
    assert([cue.lastCommand[@"cmd"] isEqual:@"stop"] && [cue.lastCommand[@"sid"] isEqual:@2]);
    [cue engineEvent:@{@"event":@"started",@"source":@"both",@"sid":@3,@"keep":@YES,@"resumed":@YES}];
    assert([cue.lastCommand[@"cmd"] isEqual:@"stop"] && [cue.lastCommand[@"sid"] isEqual:@3]);
    [cue engineEvent:@{@"event":@"asr",@"state":@"ready",@"sid":@3}];
    [cue handleCommand:@{@"cmd":@"retry",@"channel":@"mic",@"sid":@3}];
    [cue handleCommand:@{@"cmd":@"testSound",@"source":@"mic",@"sid":@3}];
    [cue capture:@"mic"];
    assert(!cue.listen && !cue.channels.count && !keys.boundName && cue.opened == 2);
    [cue engineEvent:@{@"event":@"draining",@"sid":@3}];
    cue.slowSave = YES;
    assert(![cue canLeave] && cue.dialogs == 1 && cue.protectSave);
    [cue engineEvent:@{@"event":@"stopped",@"sid":@3,@"save_failed":@YES}];
    count = cue.sends;
    [cue handleCommand:@{@"cmd":@"retrySave",@"sid":@3}];
    assert([cue.lastCommand[@"cmd"] isEqual:@"retrySave"] && cue.sends == count);
    cue.exiting = YES;
}

static void testSavingAndSmoke(void) {
    CueProbe *cue = fixture();
    [cue engineEvent:@{@"event":@"started",@"source":@"text",@"sid":@2,@"keep":@YES}];
    [cue handleCommand:@{@"cmd":@"stop",@"sid":@2}];
    [cue engineEvent:@{@"event":@"draining",@"sid":@2}];
    [cue engineEvent:@{@"event":@"stopped",@"sid":@2,@"saving":@YES,@"save_failed":@YES}];
    NSUInteger before = cue.sends;
    [cue handleCommand:@{@"cmd":@"retrySave",@"sid":@2}];
    assert(cue.sends == before && cue.protectSave && ![cue canLeave] && cue.dialogs == 1);
    [cue engineEvent:@{@"event":@"saveResult",@"sid":@2,@"saving":@NO,@"saved":@"ok"}];
    assert(!cue.retryingSave && [cue canLeave]);
    assert(CueSmokeArguments(@[@"--smoke"]) && CueSmokeArguments(@[@"--smoke-codex"]));
    assert(!CueSmokeArguments(@[@"--live-check"]));
    cue.smoke = YES;
    [cue handleCommand:@{@"cmd":@"testSound",@"sid":@2,@"source":@"both"}];
    assert(!cue.opened && !cue.channels.count);
}

static void testStopDuringPause(void) {
    CueProbe *cue = fixture();
    [cue engineEvent:@{@"event":@"started",@"source":@"text",@"sid":@2}];
    [cue handleCommand:@{@"cmd":@"pause",@"sid":@2}];
    [cue engineEvent:@{@"event":@"draining",@"sid":@2}];
    [cue handleCommand:@{@"cmd":@"stop",@"sid":@2}];
    [cue engineEvent:@{@"event":@"stopped",@"paused":@YES,@"sid":@2}];
    assert([cue.lastCommand[@"cmd"] isEqual:@"stop"] && cue.stopping && !cue.opened);
    [cue engineEvent:@{@"event":@"stopped",@"paused":@NO,@"sid":@2}];
    assert(!cue.active && !cue.paused && !cue.stopping);
}

static void testSyntheticRoutes(void) {
    NSArray *args = NSProcessInfo.processInfo.arguments;
    if (!CueSmokeArguments(args)) return;
    for (NSString *source in @[@"both", @"system"]) {
        CueProbe *cue = fixture();
        cue.smoke = YES;
        [cue engineEvent:@{@"event":@"started",@"source":source,@"sid":@2}];
        [cue engineEvent:@{@"event":@"asr",@"state":@"ready",@"sid":@2}];
        assert(!cue.opened && !cue.channels.count);
        if ([source isEqual:@"both"]) {
            assert(cue.sends == 2 && [cue.lastCommand[@"channel"] isEqual:@"mic"]);
        } else if ([args containsObject:@"--smoke-codex"]) {
            assert(cue.sends == 1 && [cue.lastCommand[@"channel"] isEqual:@"system"]);
        } else assert(cue.sends == 0);
    }
}

static void testMeter(void) {
    CueProbe *cue = fixture();
    [cue handleCommand:@{@"cmd":@"testSound",@"source":@"both",@"scope":@"tencent",@"sid":@1}];
    CueMockAudio *system = (id)cue.channels[@"system"], *mic = (id)cue.channels[@"mic"];
    assert(system.tencentOnly && !mic.tencentOnly);
    mic.pcm(@"mic",[NSData data]);
    system.status(@"error",@"未找到会议");
    assert([cue.lastEvent[@"state"] isEqual:@"error"] && !mic.stopped && !cue.sends);
    [cue handleCommand:@{@"cmd":@"retry",@"sid":@1,@"channel":@"system"}];
    assert(cue.channels[@"system"].tencentOnly);
    [cue handleCommand:@{@"cmd":@"tone",@"sid":@1}];
    assert(!cue.tone && [cue.lastEvent[@"event"] isEqual:@"notice"]);
    system = (id)cue.channels[@"system"];
    [cue handleCommand:@{@"cmd":@"retry",@"sid":@1,@"channel":@"system",@"scope":@"system"}];
    system.status(@"ended",@"");
    assert(cue.channels[@"system"] && !cue.channels[@"system"].tencentOnly);
    [cue handleCommand:@{@"cmd":@"endTest",@"sid":@1}];
    assert(!cue.sends && !cue.listen && mic.stopped);
}

@interface MCAudioCapture : NSObject
@property BOOL tencentOnly;
@property (copy) void (^status)(NSString *, NSString *);
@property (weak) MCAudio *owner;
@property dispatch_queue_t queue;
- (CATapDescription *)tapForMeeting;
- (void)begin:(NSString *)source;
@end
@interface MockMeeting : MCAudioCapture
@property NSArray *ids;
@end
@implementation MockMeeting
- (NSArray *)meetingProcesses { return self.ids; }
- (OSStatus)openTap { return kAudioHardwareUnsupportedOperationError; }
- (BOOL)hasLegacyAccess { abort(); }
- (void)startLegacyStream { abort(); }
@end

static void testScope(void) {
    MockMeeting *mock = [MockMeeting new];
    mock.tencentOnly = YES;
    mock.ids = @[];
    assert(![mock tapForMeeting]);
    mock.ids = @[@42, @79];
    CATapDescription *tap = [mock tapForMeeting];
    assert(tap && !tap.exclusive && [tap.processes isEqual:mock.ids]);
    MCAudio *owner = [MCAudio new];
    [owner setValue:mock forKey:@"current"];
    mock.owner = owner;
    mock.queue = dispatch_queue_create("cue05.fake", DISPATCH_QUEUE_SERIAL);
    __block BOOL failed = NO;
    mock.status = ^(NSString *state, NSString *message) {
        failed = [state isEqual:@"error"] && [message containsString:@"腾讯会议"];
    };
    dispatch_sync(mock.queue, ^{ [mock begin:@"system"]; });
    [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
    assert(failed);
}

static void testBridge(void) {
    assert(CueWebURL(@"https://example.com/岗位?q=AI") && CueWebURL(@"http://example.com"));
    for (id invalid in @[@"file:///etc/passwd",@"javascript:alert(1)",@"http:///a",@"x-apple.systempreferences:foo",
                          @"https://user:pass@host",@"https://host\nx",@"https://host\\x",NSNull.null])
        assert(!CueWebURL(invalid));
    NSURL *scratch = [[NSURL fileURLWithPath:@"build" isDirectory:YES] URLByAppendingPathComponent:NSUUID.UUID.UUIDString];
    NSFileManager *manager = NSFileManager.defaultManager;
    assert([manager createDirectoryAtURL:scratch withIntermediateDirectories:NO attributes:nil error:nil]);
    NSString *encoded = [[@"位置" dataUsingEncoding:NSUTF8StringEncoding] base64EncodedStringWithOptions:0];
    for (int i = 0; i < 2; i++) {
        NSDictionary *item = CueReadDrop(@"演示.MD", encoded, scratch);
        assert([item[@"name"] isEqual:@"演示.MD"] && [item[@"text"] isEqual:@"位置"]);
    }
    NSMutableString *limitName = [NSMutableString string];
    for (NSUInteger i=0; i<CUE_MAX_NAME_CHARS-3; ++i) [limitName appendString:@"𠀀"];
    [limitName appendString:@".md"];
    assert([CueReadDrop(limitName, encoded, scratch)[@"text"] isEqual:@"位置"]);
    [limitName insertString:@"𠀀" atIndex:0];
    assert([CueReadDrop(limitName, encoded, scratch)[@"event"] isEqual:@"importError"]);
    assert([CueReadDrop(@"a.txt",@"!invalid!",scratch)[@"event"] isEqual:@"importError"]);
    assert([CueReadDrop(@"../a.exe",encoded,scratch)[@"event"] isEqual:@"importError"]);
    assert([CueReadDrop(@"坏文件.pdf",encoded,scratch)[@"event"] isEqual:@"importError"]);
    NSString *big = [[NSMutableData dataWithLength:CueDropLimit+1] base64EncodedStringWithOptions:0];
    assert([CueReadDrop(@"过大.md",big,scratch)[@"message"] containsString:@"16 MB"]);
    assert(![manager contentsOfDirectoryAtPath:scratch.path error:nil].count);
    assert([manager removeItemAtURL:scratch error:nil]);
}

int main(void) {
    @autoreleasepool {
        CueProbe *wire = fixture();
        wire.buffer = [NSMutableData data];
        NSData *packets = [@"{\"event\":\"notice\",\"message\":\"甲\"}\n{}\n{\"event\":\"notice\",\"message\":\"𠀀乙\"}\n" dataUsingEncoding:NSUTF8StringEncoding];
        for (NSUInteger split=1; split<packets.length; ++split) {
            [wire consume:[packets subdataWithRange:NSMakeRange(0,split)]];
            [wire consume:[packets subdataWithRange:NSMakeRange(split,packets.length-split)]];
            assert(!wire.scanned && wire.buffer.length==0 && [wire.lastEvent[@"message"] isEqual:@"𠀀乙"]);
            wire.lastEvent = nil;
        }
        testResumeCrash();
        testSavingAndSmoke();
        testStopDuringPause();
        testSyntheticRoutes();
        testMeter();
        testScope();
        testBridge();
        puts("Cue 0.5 native tests passed (crash, slow save, hotkey, scope, meter, URL, drop)");
    }
    return 0;
}
