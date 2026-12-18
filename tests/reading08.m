// 只用内存。模拟器替代输出和输入，Apple 合成另走 writeUtterance，无扬声器路径。
#import "../native/CueHost.h"
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import <assert.h>

static NSString *const question = @"请说明如何验证一次变更？";

@interface CueHost (ReadingTest) <AVSpeechSynthesizerDelegate>
- (AVSpeechSynthesisVoice *)readingVoice:(NSString *)text;
- (void)disconnected;
@end

static void drain(void) {
    __block BOOL done = NO;
    dispatch_async(dispatch_get_main_queue(), ^{ done = YES; });
    while (!done) [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.001]];
}

@interface MockReader : NSObject
@property (weak) id<AVSpeechSynthesizerDelegate> delegate;
@property AVSpeechUtterance *utterance;
@property BOOL isSpeaking, refuseStop;
@property NSInteger stops;
@end
@implementation MockReader
- (void)speakUtterance:(AVSpeechUtterance *)u {
    assert(!self.isSpeaking && [u.speechString isEqual:question] && u.voice);
    self.isSpeaking = YES;
    self.utterance = u;
    [self.delegate speechSynthesizer:(id)self didStartSpeechUtterance:u];
}
- (BOOL)stopSpeakingAtBoundary:(AVSpeechBoundary)boundary {
    assert(boundary == AVSpeechBoundaryImmediate);
    self.stops++;
    if (self.refuseStop) return NO;
    self.isSpeaking = NO;
    return YES; // 故意不发 didCancel，另测重复、迟到回调
}
@end

@interface MockWindow : NSObject
@property BOOL isVisible, isMiniaturized;
@property NSWindowOcclusionState occlusionState;
@end
@implementation MockWindow
@end

@interface ReadingHost : CueHost
@property MockReader *outputDevice;
@property NSMutableArray<NSDictionary *> *sent, *events;
@property (copy) AudioObjectPropertyListenerBlock changeRoute;
@property BOOL headphones, noVoice, noRoute;
@property NSUInteger starts, captures, feedback;
@end
@implementation ReadingHost
- (instancetype)init {
    if ((self = [super init])) {
        self.sessionID = @1;
        self.ready = YES;
        self.sent = [NSMutableArray new];
        self.events = [NSMutableArray new];
        MockWindow *w = [MockWindow new];
        w.isVisible = YES;
        w.occlusionState = NSWindowOcclusionStateVisible;
        self.window = (id)w;
    }
    return self;
}
- (void)render:(NSDictionary *)event {
    if (![event[@"event"] isEqual:@"reading"]) return;
    assert(!event[@"text"] && [event[@"sid"] isEqual:self.sessionID]);
    [self.events addObject:event];
}
- (void)send:(NSDictionary *)packet {
    assert(([@[@"room",@"start",@"stop",@"reset"] containsObject:packet[@"cmd"]]));
    assert(!self.outputDevice.isSpeaking);
    [self.sent addObject:packet];
}
- (AVSpeechSynthesizer *)newReader {
    assert(!self.outputDevice.isSpeaking && !self.listen && !self.active && !self.testing);
    self.starts++;
    self.outputDevice = [MockReader new];
    return (id)self.outputDevice;
}
- (BOOL)watchReadingOutput:(AudioObjectPropertyListenerBlock)listener {
    self.changeRoute = listener;
    return !self.noRoute;
}
- (AVSpeechSynthesisVoice *)readingVoice:(NSString *)text {
    return self.noVoice ? nil : [super readingVoice:text];
}
- (void)capture:(NSString *)channel {
    // 模拟扬声器→麦克风串音，耳机→系统环回。保守假设每次重叠都漏进输入。
    if (![channel isEqual:self.headphones ? @"system" : @"mic"]) return;
    self.captures++;
    if (self.outputDevice.isSpeaking) self.feedback++;
}
- (NSDictionary *)permissionSnapshot { return @{@"event":@"permissions"}; }
- (void)state:(NSDictionary *)changes {
    NSMutableDictionary *member = [@{@"id":@7,@"step":@1,@"practice":@YES,@"phase":@"answering",
                                     @"paused":@NO,@"busy":@0,@"question":question} mutableCopy];
    [member addEntriesFromDictionary:changes];
    [self engineEvent:@{@"event":@"roomState",@"sid":self.sessionID,@"members":@[member]}];
}
- (void)click:(NSString *)token text:(NSString *)text {
    [self handleCommand:@{@"cmd":@"readAloud",@"sid":self.sessionID,@"token":token,@"text":text}];
    drain();
}
- (void)expect:(NSString *)state token:(NSString *)token {
    assert([self.events.lastObject[@"state"] isEqual:state] && [self.events.lastObject[@"token"] isEqual:token]);
}
- (void)startInput {
    NSString *source = self.headphones ? @"system" : @"mic";
    [self handleCommand:@{@"cmd":@"start",@"sid":self.sessionID,@"source":source}];
    assert(self.startPending && !self.outputDevice.isSpeaking);
    [self click:@"pending" text:question];
    [self expect:@"failed" token:@"pending"];
    [self engineEvent:@{@"event":@"started",@"sid":@2,@"source":source}];
    [self engineEvent:@{@"event":@"asr",@"sid":@2,@"state":@"ready"}];
    assert(self.listen && self.active);
    [self click:@"live" text:question];
    [self expect:@"failed" token:@"live"];
}
@end

static void interruptions(BOOL headphones) {
    // 反例校准：故意让模拟输出带电，确认只有所模拟的泄漏通道被计入。
    ReadingHost *control = [ReadingHost new];
    control.headphones = headphones;
    control.outputDevice = [MockReader new];
    control.outputDevice.isSpeaking = YES;
    [control capture:headphones ? @"mic" : @"system"];
    assert(!control.feedback);
    [control capture:headphones ? @"system" : @"mic"];
    assert(control.feedback == 1);
    control.outputDevice.isSpeaking = NO;
    NSArray *names = @[@"start",@"testSound",@"stopReading",@"hide",@"minimize",@"orderOut",
                       @"reset",@"leave",@"routeChange",@"terminate"];
    for (NSUInteger i=0; i<names.count; ++i) {
        ReadingHost *h = [ReadingHost new];
        h.headphones = headphones;
        [h state:@{}];
        assert(!h.starts && !h.sent.count);
        [h click:@"one" text:question];
        [h expect:@"speaking" token:@"one"];
        assert(h.outputDevice.isSpeaking);
        NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
        switch (i) {
            case 0: [h startInput]; break;
            case 1:
                [h handleCommand:@{@"cmd":@"testSound",@"sid":@1,@"source":@"both"}];
                [h click:@"test" text:question];
                [h expect:@"failed" token:@"test"];
                [h endSoundTest];
                break;
            case 2: [h handleCommand:@{@"cmd":@"stopReading",@"sid":@1}]; break;
            case 3: [center postNotificationName:NSApplicationWillHideNotification object:nil]; break;
            case 4: [center postNotificationName:NSWindowWillMiniaturizeNotification object:h.window]; break;
            case 5:
                ((MockWindow *)(id)h.window).isVisible = NO;
                [h windowDidChangeOcclusionState:[NSNotification notificationWithName:NSWindowDidChangeOcclusionStateNotification object:h.window]];
                break;
            case 6: [h handleCommand:@{@"cmd":@"reset",@"sid":@1}]; break;
            case 7: [h handleCommand:@{@"cmd":@"room",@"sid":@1,@"op":@"leave",@"id":@7,@"requestId":@"r"}]; break;
            case 8: h.changeRoute(1,&(AudioObjectPropertyAddress){0}); break;
            case 9: [h applicationWillTerminate:[NSNotification notificationWithName:NSApplicationWillTerminateNotification object:nil]]; break;
        }
        assert(h.starts == 1 && !h.outputDevice.isSpeaking && h.outputDevice.stops == 1);
        if (!h.exiting) assert([h.events[1][@"state"] isEqual:@"stopped"]);
        assert(h.sent.count == (i==0 || i==6 || i==7 ? 1u : 0u));
        if (i > 1 && !h.exiting) [h startInput];
        assert(h.captures == (h.exiting ? 0u : 1u) && !h.feedback && h.starts == 1);
        printf("PASS simulated %s %s cuts=1 overlap=0 self-ask=0\n",
               headphones ? "headphones" : "speaker", [names[i] UTF8String]);
    }
}

static void guards(void) {
    ReadingHost *h = [ReadingHost new];
    NSDictionary *room = @{@"cmd":@"room",@"op":@"join",@"requestId":@"one",@"sid":@1,@"name":@"测试"};
    [h handleCommand:room];
    [h handleCommand:@{@"cmd":@"room",@"sid":@0}];
    [h handleCommand:@{@"cmd":@"roomOther",@"sid":@1}];
    assert(h.sent.count==1 && [h.sent.firstObject isEqual:room]);
    [h.sent removeAllObjects];
    for (NSString *status in @[@"writing",@"done",@"failed",@"cancelled"]) {
        [h engineEvent:@{@"sid":@1,@"event":@"roomReply",@"id":@7,@"serial":@1,@"status":status,@"text":question}];
        [h click:@"wrong" text:question];
        [h expect:@"failed" token:@"wrong"];
    }
    for (NSDictionary *override in @[@{@"phase":@"ended"},@{@"busy":@1},@{@"paused":@YES},
                                     @{@"practice":@NO},@{@"question":@" "},@{@"question":NSNull.null}]) {
        [h state:override];
        [h click:@"bad" text:question];
        [h expect:@"failed" token:@"bad"];
    }
    [h state:@{}];
    [h click:@"private" text:@"不相关的草稿"];
    [h expect:@"failed" token:@"private"];
    for (NSString *key in @[@"paused",@"releasing",@"testing",@"stopping",@"finishing",@"smoke",@"liveCheck",@"noVoice"]) {
        [h setValue:@YES forKey:key];
        [h click:key text:question];
        [h expect:@"failed" token:key];
        [h setValue:@NO forKey:key];
    }
    assert(!h.starts && !h.sent.count);
    [h startInput];
    [h handleCommand:@{@"cmd":@"stop",@"sid":@2}];
    [h engineEvent:@{@"event":@"stopped",@"sid":@2}];
    assert(!h.starts);
    [h click:@"after" text:question];
    [h expect:@"speaking" token:@"after"];
    [h handleCommand:@{@"cmd":@"room",@"op":@"submit",@"id":@7,@"sid":@2,@"requestId":@"denied"}];
    [h expect:@"stopped" token:@"after"];
    [h engineEvent:@{@"event":@"roomAck",@"sid":@2,@"requestId":@"denied",@"ok":@NO}];
    [h click:@"replay" text:question];
    [h expect:@"speaking" token:@"replay"];
    [h state:@{@"step":@2}];
    [h expect:@"stopped" token:@"replay"];
    [h click:@"next" text:question];
    [h engineEvent:@{@"event":@"roomState",@"sid":@2,@"members":@[]}];
    [h expect:@"stopped" token:@"next"];
    [h click:@"left" text:question];
    [h expect:@"failed" token:@"left"];
    [h state:@{}];
    [h click:@"new" text:question];
    [h handleCommand:@{@"cmd":@"reset",@"sid":@2}];
    [h expect:@"stopped" token:@"new"];
    [h engineEvent:@{@"event":@"reset",@"sid":@3}];
    [h engineEvent:@{@"event":@"roomState",@"sid":@2,@"members":@[]}];
    [h click:@"expired" text:question];
    [h expect:@"failed" token:@"expired"];
    puts("PASS room whitelist, no autoplay, exact question, text fallback, stopped replay, rejected submit, revocation, reset");
}

static void races(void) {
    ReadingHost *h = [ReadingHost new];
    [h state:@{}];
    [h click:@"a" text:question];
    MockReader *old = h.outputDevice;
    AudioObjectPropertyListenerBlock oldRoute = h.changeRoute;
    [h click:@"a" text:question];
    [h click:@"b" text:question];
    assert(h.starts==2 && old.stops==1);
    [h handleCommand:@{@"cmd":@"stopReading",@"sid":@1,@"token":@"a"}];
    [h handleCommand:@{@"cmd":@"stopReading",@"sid":@0}];
    [h speechSynthesizer:(id)old didCancelSpeechUtterance:old.utterance];
    [h speechSynthesizer:(id)old didStartSpeechUtterance:old.utterance];
    oldRoute(1,&(AudioObjectPropertyAddress){0});
    drain();
    assert(h.events.count==3 && h.outputDevice.isSpeaking);
    [h expect:@"speaking" token:@"b"];
    h.outputDevice.isSpeaking = NO;
    [h speechSynthesizer:(id)h.outputDevice didFinishSpeechUtterance:h.outputDevice.utterance];
    drain();
    [h expect:@"stopped" token:@"b"];
    [h handleCommand:@{@"cmd":@"readAloud",@"sid":@1,@"text":question,@"token":@"early"}];
    [h handleCommand:@{@"cmd":@"stopReading",@"sid":@1}];
    drain();
    [h expect:@"stopped" token:@"early"];
    assert(h.events.count==5);
    h.noRoute = YES;
    [h click:@"route" text:question];
    [h expect:@"failed" token:@"route"];
    h.noRoute = NO;
    [h click:@"blocked" text:question];
    h.outputDevice.refuseStop = YES;
    [h handleCommand:@{@"cmd":@"start",@"sid":@1,@"source":@"mic"}];
    assert(!h.sent.count && !h.startPending && !h.captures);
    [h expect:@"failed" token:@"blocked"];
    h.outputDevice.refuseStop = NO;
    [h handleCommand:@{@"cmd":@"stopReading",@"sid":@1}];
    assert(!h.outputDevice.isSpeaking);
    [h click:@"lost" text:question];
    [h disconnected];
    assert(!h.outputDevice.isSpeaking);
    puts("PASS replacement, duplicate, stale token/sid/start/cancel/route, finish, pending stop, failed stop, disconnect");
}

static void silentApple(void) {
    AVSpeechSynthesisVoice *voice = [[CueHost new] readingVoice:question];
    assert(voice && [voice.language hasPrefix:@"zh"]);
    AVSpeechUtterance *u = [AVSpeechUtterance speechUtteranceWithString:question];
    u.voice = voice;
    AVSpeechSynthesizer *s = [AVSpeechSynthesizer new];
    __block NSUInteger frames = 0;
    __block BOOL finished = NO, signal = NO;
    [s writeUtterance:u toBufferCallback:^(AVAudioBuffer *buffer) {
        assert([buffer isKindOfClass:AVAudioPCMBuffer.class]);
        AVAudioPCMBuffer *pcm = (AVAudioPCMBuffer *)buffer;
        AVAudioFrameCount count = pcm.frameLength;
        AudioBuffer first = pcm.audioBufferList->mBuffers[0];
        const uint8_t *bytes = first.mData;
        BOOL nonzero = NO;
        for (UInt32 i = 0; count > 1 && bytes && i < first.mDataByteSize; ++i)
            if (bytes[i]) { nonzero = YES; break; }
        dispatch_async(dispatch_get_main_queue(), ^{
            if (nonzero) signal = YES;
            if (count <= 1) finished = YES;
            else frames += count;
        });
    }];
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:15];
    while (!finished && deadline.timeIntervalSinceNow > 0)
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    assert(finished && frames > 0 && signal);
    printf("PASS AVSpeechSynthesizer write only, voice=%s frames=%lu playback=0 capture=0\n",
           voice.identifier.UTF8String, (unsigned long)frames);

    // 另用长文本，在首批 PCM 生成后调用与产品相同的即时停止接口，仍只输出到内存。
    AVSpeechUtterance *longText = [AVSpeechUtterance speechUtteranceWithString:
        [@"" stringByPaddingToLength:question.length * 80 withString:question startingAtIndex:0]];
    longText.voice = voice;
    __block BOOL interrupted = NO, tried = NO;
    [s writeUtterance:longText toBufferCallback:^(AVAudioBuffer *buffer) {
        if (((AVAudioPCMBuffer *)buffer).frameLength <= 1) return;
        dispatch_async(dispatch_get_main_queue(), ^{
            if (tried) return;
            tried = YES;
            interrupted = [s stopSpeakingAtBoundary:AVSpeechBoundaryImmediate];
        });
    }];
    deadline = [NSDate dateWithTimeIntervalSinceNow:10];
    while ((!tried || s.isSpeaking) && deadline.timeIntervalSinceNow > 0)
        [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    assert(interrupted && !s.isSpeaking);
    puts("PASS native write-to-memory interrupted at immediate boundary; idle confirmed");
}

int main(void) {
    @autoreleasepool {
        guards();
        interruptions(NO);
        interruptions(YES);
        races();
        silentApple();
    }
    return 0;
}
