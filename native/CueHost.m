#import "CueHost.h"
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import "CueBridge.h"
#import "Demo.h"

@interface CueHost () <AVSpeechSynthesizerDelegate>
@property NSDictionary *readingQuestion;
@property AVSpeechSynthesizer *reader;
@property NSString *readingToken;
@property BOOL readingStarted, readingStopPending;
@property (copy) AudioObjectPropertyListenerBlock routeListener;
@end

@implementation CueHost
- (BOOL)isBenchmark { return NO; }
- (BOOL)usesProjectEnvironment { return NO; }
- (void)render:(__unused NSDictionary *)payload { [self doesNotRecognizeSelector:_cmd]; }
- (NSURL *)pythonURL { return [self.root URLByAppendingPathComponent:@"bin/python3"]; }
- (void)rendererReady {
    [self display:[self permissionSnapshot]];
    if (self.liveCheck) [self display:@{@"event":@"checkIntro", @"playbackOnly":@(self.playbackOnly)}];
}
- (instancetype)init {
    if ((self = [super init])) {
        _channels = [NSMutableDictionary dictionary];
        _restarting = [NSMutableSet set];
        _droppedChannels = [NSMutableSet set];
        _shortcut = @"ctrlOptionSpace";
        _scope = @"system";
        _imports = dispatch_queue_create("cue.import", DISPATCH_QUEUE_SERIAL);
        // Flutter 覆盖了隐藏和最小化委托。两个渲染器都通过通知在动画前停读。
        NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
        [center addObserver:self selector:@selector(readingHidden:) name:NSApplicationWillHideNotification object:nil];
        [center addObserver:self selector:@selector(readingHidden:) name:NSWindowWillMiniaturizeNotification object:nil];
    }
    return self;
}

// 只信引擎当前练习快照。question 在出题完成后生效，跨停听保留，换题即失效。
// 不缓存名册、草稿、私聊、流式片段或历史，也不从问号等文本特征推断题目。
- (void)updateReadingQuestion:(NSArray *)members {
    NSDictionary *question = nil;
    if (![members isKindOfClass:NSArray.class]) members = nil;
    for (NSDictionary *member in members) {
        if (![member isKindOfClass:NSDictionary.class] || ![member[@"practice"] isEqual:@YES] ||
            ![member[@"phase"] isEqual:@"answering"] || ![member[@"paused"] isEqual:@NO] ||
            ![member[@"busy"] isEqual:@0] || ![member[@"id"] isKindOfClass:NSNumber.class] ||
            ![member[@"step"] isKindOfClass:NSNumber.class] || ![member[@"question"] isKindOfClass:NSString.class] ||
            ![member[@"question"] stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet].length) continue;
        question = [member dictionaryWithValuesForKeys:@[@"id", @"step", @"question"]];
        break;
    }
    if (self.readingQuestion != question && ![self.readingQuestion isEqual:question]) {
        self.readingQuestion = question;
        [self stopReading];
    }
}

- (BOOL)readingVisible {
    return self.window.visible && !self.window.miniaturized && !NSApp.hidden &&
           (self.window.occlusionState & NSWindowOcclusionStateVisible);
}

- (void)readingHidden:(NSNotification *)note {
    if (![note.name isEqual:NSWindowWillMiniaturizeNotification] || note.object == self.window) [self stopReading];
}

- (void)windowDidChangeOcclusionState:(NSNotification *)note {
    // 包括菜单和红色关闭按钮走的 orderOut:。主窗和小窗切换时忽略旧窗。
    if (self.reader && note.object == self.window && !self.readingVisible) [self stopReading];
}

- (AVSpeechSynthesizer *)newReader { return [AVSpeechSynthesizer new]; }

- (AVSpeechSynthesisVoice *)readingVoice:(NSString *)text {
    NSString *language = CFBridgingRelease(CFStringTokenizerCopyBestStringLanguage(
        (__bridge CFStringRef)text, CFRangeMake(0, text.length)));
    AVSpeechSynthesisVoice *voice = [AVSpeechSynthesisVoice voiceWithLanguage:language];
    // 系统也可能装有第三方或个人声音。只接受本机已提供的 Apple 普通声音。
    if (![voice.identifier hasPrefix:@"com.apple."] || voice.voiceTraits != AVSpeechSynthesisVoiceTraitNone) return nil;
    return voice;
}

- (void)readingEvent:(NSString *)state token:(NSString *)token message:(NSString *)message {
    if (!token || self.exiting) return;
    NSMutableDictionary *event = [@{@"event":@"reading", @"token":token, @"state":state, @"sid":self.sessionID} mutableCopy];
    if (message) event[@"message"] = message;
    [self display:event];
}

static const AudioObjectPropertyAddress readingOutput = {
    kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
};

- (BOOL)watchReadingOutput:(AudioObjectPropertyListenerBlock)listener {
    if (AudioObjectAddPropertyListenerBlock(kAudioObjectSystemObject, &readingOutput,
                                           dispatch_get_main_queue(), listener) != noErr) return NO;
    self.routeListener = listener;
    NSNotificationCenter *center = NSWorkspace.sharedWorkspace.notificationCenter;
    [center addObserver:self selector:@selector(readingHidden:) name:NSWorkspaceWillSleepNotification object:nil];
    [center addObserver:self selector:@selector(readingHidden:) name:NSWorkspaceScreensDidSleepNotification object:nil];
    return YES;
}

- (void)finishReading {
    self.reader.delegate = nil;
    self.reader = nil;
    self.readingStopPending = self.readingStarted = NO;
    if (self.routeListener) {
        NSNotificationCenter *center = NSWorkspace.sharedWorkspace.notificationCenter;
        [center removeObserver:self name:NSWorkspaceWillSleepNotification object:nil];
        [center removeObserver:self name:NSWorkspaceScreensDidSleepNotification object:nil];
        AudioObjectRemovePropertyListenerBlock(kAudioObjectSystemObject, &readingOutput,
                                              dispatch_get_main_queue(), self.routeListener);
        self.routeListener = nil;
    }
    NSString *token = self.readingToken;
    self.readingToken = nil;
    [self readingEvent:@"stopped" token:token message:nil];
}

- (BOOL)stopReading {
    if (!self.reader) return YES;
    // 不等 didCancel 才切断。若系统未接受停止，保持互斥，不能让开听穿过。
    if (![self.reader stopSpeakingAtBoundary:AVSpeechBoundaryImmediate] && self.reader.isSpeaking) {
        if (!self.readingStopPending) {
            // 启动与停止交错时下一轮主队列再尝试一次。失败后仍拒绝采集。
            __weak AVSpeechSynthesizer *reader = self.reader;
            dispatch_async(dispatch_get_main_queue(), ^{
                if (reader && reader == self.reader) [self stopReading];
            });
        }
        self.readingStopPending = YES;
        [self readingEvent:@"failed" token:self.readingToken message:@"朗读尚未停止，请重试。"];
        self.readingToken = nil;
        return NO;
    }
    [self finishReading];
    return YES;
}

- (void)readAloud:(NSDictionary *)command {
    NSString *token = command[@"token"];
    if (![token isKindOfClass:NSString.class] || !token.length || [self.readingToken isEqual:token]) return;
    NSString *text = self.readingQuestion[@"question"];
    if (![text isEqual:command[@"text"]] || !self.ready || !self.readingVisible ||
        self.smoke || self.liveCheck || self.demo || !self.canCapture || self.active || self.paused ||
        self.startPending || self.listen || self.testing || self.releasing || self.channels.count || self.endEvent) {
        [self readingEvent:@"failed" token:token message:@"请在准备或停听后朗读当前题目。"];
        return;
    }
    if (![self stopReading]) {
        [self readingEvent:@"failed" token:token message:@"请先停止上一次朗读。"];
        return;
    }
    AVSpeechSynthesisVoice *voice = [self readingVoice:text];
    if (!voice) {
        [self readingEvent:@"failed" token:token message:@"本机没有可用的朗读声音，请看文字题目。"];
        return;
    }
    AVSpeechUtterance *utterance = [AVSpeechUtterance speechUtteranceWithString:text];
    utterance.voice = voice;
    self.reader = [self newReader];
    self.reader.delegate = self;
    self.readingToken = token;
    __weak CueHost *host = self;
    __weak AVSpeechSynthesizer *reader = self.reader;
    if (![self watchReadingOutput:^(__unused UInt32 count, __unused const AudioObjectPropertyAddress *addresses) {
        if (reader && reader == host.reader) [host stopReading];
    }]) {
        self.readingToken = nil;
        [self finishReading];
        [self readingEvent:@"failed" token:token message:@"无法确认声音输出，请看文字题目。"];
        return;
    }
    [self.reader speakUtterance:utterance];
    // 合成器无启动错误回调。限制无响应等待，禁止后台迟到开播。
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 8*NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        if (!reader || reader != host.reader || host.readingStarted || host.readingStopPending) return;
        host.readingToken = nil;
        [host stopReading];
        [host readingEvent:@"failed" token:token message:@"朗读启动超时，请看文字题目。"];
    });
}

// 每次点击使用独立合成器。按实例隔离迟到的开始、完成和取消，不依赖取消回调必达。
- (void)speechSynthesizer:(AVSpeechSynthesizer *)reader didStartSpeechUtterance:(__unused AVSpeechUtterance *)u {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (reader != self.reader || self.readingStarted) return;
        if (self.readingStopPending || !self.readingVisible) { [self stopReading]; return; }
        self.readingStarted = YES;
        [self readingEvent:@"speaking" token:self.readingToken message:nil];
    });
}
- (void)speechSynthesizer:(AVSpeechSynthesizer *)reader didFinishSpeechUtterance:(__unused AVSpeechUtterance *)u {
    dispatch_async(dispatch_get_main_queue(), ^{ if (reader == self.reader) [self finishReading]; });
}
- (void)speechSynthesizer:(AVSpeechSynthesizer *)reader didCancelSpeechUtterance:(AVSpeechUtterance *)u {
    [self speechSynthesizer:reader didFinishSpeechUtterance:u];
}

- (void)display:(NSDictionary *)payload {
    if (self.rendererLost) return;
    if ([payload[@"event"] isEqual:@"fatal"]) {
        self.protectSave = self.finishing = self.quitAfterSave = NO;
    }
    if (self.liveCheck && [payload[@"event"] isEqual:@"audio"]) {
        [self send:@{@"cmd":@"meter",@"channel":payload[@"channel"],@"state":payload[@"state"],
                     @"sid":payload[@"sid"],@"reason":payload[@"message"] ?: @""}];
    }
    [self render:payload];
}

- (void)send:(NSDictionary *)obj {
    NSFileHandle *input = self.input;
    if (!input) return;
    BOOL audio = [obj[@"cmd"] isEqual:@"pcm"];
    if (audio || [obj[@"cmd"] isEqual:@"gap"]) {
        // 音频及中断共用宿主单调时钟，避免将写队列的延迟计为有效音频。
        NSMutableDictionary *frame = [obj mutableCopy];
        frame[@"receivedAt"] = obj[@"receivedAt"] ?: @(NSProcessInfo.processInfo.systemUptime);
        obj = frame;
    }
    if (audio) {
        NSString *lane = obj[@"channel"];
        @synchronized (self.channels) {
            if (dispatch_semaphore_wait(self.pcmSlots, DISPATCH_TIME_NOW)) {
                if (![self.droppedChannels containsObject:lane]) {
                    [self.droppedChannels addObject:lane];
                    [self send:@{@"cmd":@"gap",@"channel":lane,@"sid":obj[@"sid"],
                                 @"dropped":@YES,@"receivedAt":obj[@"receivedAt"]}];
                    dispatch_async(dispatch_get_main_queue(), ^{
                        if ([self.listen isEqual:obj[@"sid"]])
                            [self display:@{@"event":@"notice",@"sid":obj[@"sid"],@"message":@"识别积压，部分声音已跳过"}];
                    });
                }
                return;
            }
            [self.droppedChannels removeObject:lane];
        }
    }
    dispatch_async(self.writer, ^{
        NSMutableData *line = [[NSJSONSerialization dataWithJSONObject:obj options:0 error:nil] mutableCopy];
        [line appendBytes:"\n" length:1];
        BOOL ok = [input writeData:line error:nil];
        if (audio) dispatch_semaphore_signal(self.pcmSlots);
        if (!ok) dispatch_async(dispatch_get_main_queue(), ^{ [self disconnected]; });
    });
}

- (BOOL)canCapture {
    return !self.exiting && !self.rendererLost && !self.disconnectedEngine && !self.revoked &&
        !self.stopping && !self.finishing && !self.quitAfterSave && !self.releaseWarning;
}

- (void)updateHotkey {
    if (!self.hotkey) return;
    if (!self.active || !self.canCapture || self.demo || self.smoke || self.liveCheck) {
        [self.hotkey unbind];
        return;
    }
    BOOL available = [self.hotkey bind:self.shortcut];
    [self display:@{@"event":@"hotkeyState", @"available":@(available),
                   @"shortcut":self.shortcut, @"sid":self.sessionID}];
}

- (void)keyPressed:(NSTimeInterval)when {
    if (!self.active || !self.canCapture || self.testing || self.demo || self.smoke ||
        self.liveCheck || [self.shortcut isEqual:@"off"]) return;
    [self display:@{@"event":@"hotkey", @"sid":self.sessionID, @"pressedAt":@(when)}];
}

- (void)refreshMeeting {
    if (!self.window || self.liveCheck || self.rendererLost || self.exiting) return;
    NSUInteger generation = ++self.availabilityGeneration;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        BOOL available = !self.smoke && [MCAudio meetingAppAvailable];
        dispatch_async(dispatch_get_main_queue(), ^{
            if (generation == self.availabilityGeneration && self.ready && !self.exiting)
                [self display:@{@"event":@"meetingApp", @"available":@(available)}];
        });
    });
}

- (void)silence {
    [self stopReading];
    [self.hotkey unbind];
    ++self.captureGeneration;
    if (self.tone.running) [self.tone terminate];
    self.tone = nil;
    // No PCM can be queued behind pause/stop, even on a concurrent audio callback.
    @synchronized (self.channels) {
        self.listen = nil;
        [self.droppedChannels removeAllObjects];
    }
    [self.restarting removeAllObjects];
    self.testing = self.asrReady = NO;
    if (!self.channels.count || self.releasing) return;
    self.releasing = YES;
    for (MCAudio *capture in self.channels.allValues) [capture stop];
    NSUInteger generation = ++self.releaseGeneration;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 6*NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        if (!self.releasing || self.releaseGeneration != generation || self.exiting) return;
        // A permission prompt can outlive the short diagnostic. Never claim release.
        self.endEvent = nil;
        self.listen = nil;
        self.asrReady = NO;
        self.releaseWarning = @"音频设备未确认释放，请退出 Cue 并检查系统采集状态。";
        if (self.playbackOnly) { [NSApp terminate:nil]; return; }
        [self display:@{@"event":@"fatal",@"message":self.releaseWarning}];
    });
}

// Query only. A CoreAudio tap may be allowed even if screen recording is not.
- (NSDictionary *)permissionSnapshot {
    if (self.smoke) return @{@"event":@"permissions", @"mic":@"unknown", @"system":@"unknown"};
    AVAuthorizationStatus value = [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio];
    NSString *mic = value == AVAuthorizationStatusAuthorized ? @"granted" :
                    value == AVAuthorizationStatusNotDetermined ? @"unknown" : @"denied";
    return @{@"event":@"permissions", @"mic":mic, @"system":@"unknown"};
}

- (MCAudio *)newCapture { return [MCAudio new]; }

- (void)capture:(NSString *)channel {
    if (self.reader || !self.canCapture || (!self.testing && !self.asrReady) || !self.listen || self.channels[channel] ||
        self.smoke || self.demo || self.releasing || self.releaseWarning) return;
    if (![channel isEqual:@"mic"] && ![channel isEqual:@"system"]) return;
    if (![self.source isEqual:@"both"] && ![self.source isEqual:channel]) return;
    NSNumber *sid = self.listen;
    BOOL meterOnly = self.testing;
    MCAudio *capture = [self newCapture];
    capture.tencentOnly = [channel isEqual:@"system"] && [self.scope isEqual:@"tencent"];
    NSUInteger generation = self.captureGeneration;
    @synchronized (self.channels) { self.channels[channel] = capture; }
    __weak CueHost *weakSelf = self;
    __weak MCAudio *weakCapture = capture;
    [self display:@{@"event":@"audio", @"sid":sid, @"channel":channel, @"state":@"connecting"}];
    [capture startWithSource:channel pcm:^(NSString *key, NSData *pcm) {
        CueHost *app = weakSelf;
        @synchronized (app.channels) {
            // A single-lane retry replaces the device without changing sid.
            if (![app.listen isEqual:sid] || !weakCapture || app.channels[key] != weakCapture) return;
            if (!meterOnly) {
                MCPCMTime time = weakCapture.pcmTime;
                NSMutableDictionary *packet = [@{@"cmd":@"pcm", @"sid":sid, @"channel":key,
                                                 @"data":[pcm base64EncodedStringWithOptions:0]} mutableCopy];
                if (time.end > 0) packet[@"receivedAt"] = @(time.end);
                if (!time.reliable) packet[@"clockReliable"] = @NO;
                [app send:packet];
            }
        }
        // Pass only a scalar level to the UI. No audio enters WebKit.
        const int16_t *samples = pcm.bytes;
        double sum = 0;
        NSUInteger n = pcm.length / sizeof(int16_t);
        for (NSUInteger i=0; i<n; i++) sum += (double)samples[i]*samples[i];
        double rms = sqrt(sum / MAX(n,1));
        dispatch_async(dispatch_get_main_queue(), ^{
            if ([app.listen isEqual:sid] && weakCapture && app.channels[key] == weakCapture)
                [app display:@{@"event":@"level",@"sid":sid,@"channel":key,@"value":@(MIN(1.,rms/3600.))}];
        });
    } status:^(NSString *state, NSString *message) {
        CueHost *app = weakSelf;
        if (!weakCapture || app.channels[channel] != weakCapture) return;
        if (![state isEqual:@"running"]) {
            @synchronized (app.channels) { [app.channels removeObjectForKey:channel]; }
            if (!meterOnly && [app.listen isEqual:sid]) {
                [app send:@{@"cmd":@"gap",@"sid":sid,@"channel":channel,@"dropped":@([state isEqual:@"error"])}];
            }
            if (generation == app.captureGeneration && [app.restarting containsObject:channel] && [app.listen isEqual:sid]) {
                [app.restarting removeObject:channel];
                if ([state isEqual:@"ended"]) { [app capture:channel]; return; }
            }
            if (![app.listen isEqual:sid] && [state isEqual:@"error"])
                app.releaseWarning = message.length ? message : @"音频设备未确认释放，请退出 Cue。";
            if (app.releasing && !app.channels.count) {
                app.releasing = NO;
                NSDictionary *end = app.endEvent;
                app.endEvent = nil;
                if (app.releaseWarning) {
                    [app silence];
                    [app display:@{@"event":@"fatal", @"message":app.releaseWarning}];
                } else if (end) {
                    [app engineEvent:end];
                } else if (app.asrReady && app.canCapture) {
                    // The next sid became ready while the previous devices were stopping.
                    [app capture:@"mic"];
                    [app capture:@"system"];
                }
                return;
            }
        }
        if (generation != app.captureGeneration || ![app.listen isEqual:sid]) return;
        if (weakCapture.tencentOnly && [state isEqual:@"error"]) [app refreshMeeting];
        [app display:@{@"event":@"audio", @"sid":sid, @"channel":channel, @"state":state, @"message":message ?: @""}];
    }];
}

- (BOOL)playFixture:(void (^)(NSString *, NSData *, double))deliver {
    return replayFixture(deliver);
}

- (void)abortedStart:(__unused NSDictionary *)message {}

- (void)engineEvent:(NSDictionary *)msg {
    if (self.exiting || self.disconnectedEngine) return;
    NSString *event = msg[@"event"];
    NSNumber *sid = msg[@"sid"];
    if ([event isEqual:@"models"]) NSLog(@"Cue available models %lu", (unsigned long)[msg[@"items"] count]);
    BOOL started = [event isEqual:@"started"], reset = [event isEqual:@"reset"];
    if (sid && ![sid isKindOfClass:NSNumber.class]) return;
    if (started || reset) {
        // Only an acknowledged change of sid replaces the current devices.
        if (!sid || (self.sessionID && [sid compare:self.sessionID] != NSOrderedDescending)) return;
        BOOL cancelled = self.rendererLost || self.quitAfterSave || self.stopping || self.finishing ||
                         self.revoked || (self.task && !self.startPending && !self.liveCheck);
        self.startPending = NO;
        if (started) {
            if (self.pendingScope) self.scope = self.pendingScope;
            else if ([msg[@"scope"] isEqual:@"tencent"]) self.scope = @"tencent";
            // 重新选择声音来源后恢复同一段时，以用户最后明确选择的范围为准。
            if (![msg[@"scope"] isEqual:self.scope]) {
                NSMutableDictionary *actual = [msg mutableCopy];
                actual[@"scope"] = self.scope;
                msg = actual;
            }
        }
        self.pendingScope = nil;
        [self silence];
        self.endEvent = nil;
        self.sessionID = sid;
        self.active = started;
        self.demo = started && [msg[@"demo"] boolValue];
        self.paused = self.stopping = self.finishing = self.saveFailed = NO;
        self.pausing = self.stopAfterPause = NO;
        self.protectSave = started && [msg[@"keep"] boolValue];
        self.slowSave = self.retryingSave = NO;
        self.stopGeneration++;
        if (started && cancelled) {
            // 恢复可能已在引擎侧换代。旧 sid 的 stop 无效，必须对新 sid 补停。
            [self abortedStart:msg];
            self.revoked = YES;
            [self handleCommand:@{@"cmd":@"stop", @"sid":sid}];
            return;
        }
        if (reset) {
            self.revoked = NO;
            self.conversationGeneration++;
            self.quitAfterSave = NO;
        }
        if (started) {
            self.source = msg[@"source"];
            if (![self.source isEqual:@"text"]) self.listen = sid;
        }
    } else if (sid && self.sessionID && ![sid isEqual:self.sessionID]) {
        return;
    }
    if ([event isEqual:@"roomState"] && sid) [self updateReadingQuestion:msg[@"members"]];
    if (reset || [event isEqual:@"hello"] || [event isEqual:@"fatal"]) [self updateReadingQuestion:nil];
    if ([event isEqual:@"draining"]) {
        self.revoked = YES;
        [self silence];
        self.stopping = NO;
        self.finishing = YES;
        [self watchSave];
    }
    if ([event isEqual:@"stopped"] || [event isEqual:@"testEnded"]) {
        if (self.listen) [self silence];
        if (self.releasing) {
            self.endEvent = msg;
            return;
        }
        if (self.releaseWarning) {
            [self display:@{@"event":@"fatal",@"message":self.releaseWarning}];
            return;
        }
    }
    if ([event isEqual:@"saveResult"] && self.endEvent && [self.endEvent[@"event"] isEqual:@"stopped"]) {
        // 设备还在释放时，迟到的保存结果不能越过 stopped，也不能被旧的 saving 覆盖。
        NSMutableDictionary *end = [self.endEvent mutableCopy];
        end[@"saved"] = msg[@"saved"] ?: @"";
        end[@"save_failed"] = @(![end[@"saved"] length]);
        end[@"saving"] = msg[@"saving"] ?: @NO;
        self.endEvent = end;
        return;
    }
    if ([event isEqual:@"stopped"] || [event isEqual:@"saveResult"]) {
        self.stopGeneration++;
        self.retryingSave = self.slowSave = self.startPending = NO;
        self.revoked = NO;
        self.stopping = self.finishing = self.active = NO;
        self.paused = [msg[@"paused"] boolValue];
        self.saveFailed = [event isEqual:@"stopped"] ? [msg[@"save_failed"] boolValue] : ![msg[@"saved"] length];
        if ([msg[@"saving"] boolValue]) {
            // Workspace 的保存超时是中间态，原写入仍在进行。必须等同一笔 saveResult。
            self.protectSave = self.retryingSave = YES;
            [self watchSave];
            self.slowSave = YES;
            if (self.quitAfterSave || self.rendererLost) [self offerRecovery];
            [self display:msg];
            return;
        }
        // Pause drains recognition but does not commit the opted-in history.
        self.protectSave = self.saveFailed || (self.paused && self.protectSave);
        BOOL finishPause = self.stopAfterPause;
        self.pausing = self.stopAfterPause = NO;
        if (self.paused && (self.rendererLost || self.quitAfterSave || finishPause)) {
            [self handleCommand:@{@"cmd":@"stop", @"sid":sid}];
            return;
        }
        if (self.rendererLost) {
            if (self.saveFailed && self.quitAfterSave) {
                self.quitAfterSave = NO;
                [self handleCommand:@{@"cmd":@"retrySave", @"sid":sid}];
                return;
            }
            if (self.saveFailed) { [self offerRecovery]; return; }
            [NSApp terminate:nil];
            return;
        }
        BOOL quit = self.quitAfterSave;
        self.quitAfterSave = NO;
        if (quit && !self.protectSave) { [NSApp terminate:nil]; return; }
    }
    if ([event isEqual:@"hello"]) {
        self.sessionID = sid;
        self.ready = YES;
        NSLog(@"Cue ready");
        [self display:msg];
        [self refreshMeeting];
        [self rendererReady];
        return;
    } else if ([event isEqual:@"asr"] && [self.listen isEqual:sid] && !self.testing && self.canCapture) {
        if ([msg[@"state"] isEqual:@"error"]) {
            [self silence];
            self.source = @"text";
            [self updateHotkey];
        }
        if ([msg[@"state"] isEqual:@"ready"]) {
            self.asrReady = YES;
            [self display:msg];
            if ([self isBenchmark]) return;
            BOOL onlineFixture = self.smoke && [NSProcessInfo.processInfo.arguments containsObject:@"--smoke-codex"]
                                  && ([self.source isEqual:@"system"] || [self.source isEqual:@"mic"]);
            // --smoke 与 --smoke-codex 的 both 共用包内双轨。线上与否只影响模型。
            BOOL offlineFixture = self.smoke && CueSmokeArguments(NSProcessInfo.processInfo.arguments)
                                   && [self.source isEqual:@"both"];
            if (self.demo || offlineFixture || onlineFixture) {
                BOOL loaded = [self playFixture:^(NSString *ch, NSData *pcm, double level) {
                    if (![self.listen isEqual:sid] || !self.asrReady) return;
                    if (onlineFixture && ch && ![ch isEqual:self.source]) return;
                    if (!ch) {
                        [self display:@{@"event":@"demoEnded", @"sid":sid}];
                        return;
                    }
                    if (!pcm) {
                        [self display:@{@"event":@"audio", @"sid":sid, @"channel":ch, @"state":@"running"}];
                        return;
                    }
                    [self send:@{@"cmd":@"pcm", @"sid":sid, @"channel":ch,
                                 @"data":[pcm base64EncodedStringWithOptions:0]}];
                    [self display:@{@"event":@"level", @"sid":sid, @"channel":ch, @"value":@(level)}];
                }];
                if (!loaded) {
                    [self display:@{@"event":@"notice", @"sid":sid, @"message":@"未找到完整的合成语音。"}];
                    if (self.smoke) exit(7);
                    [self handleCommand:@{@"cmd":@"stop", @"sid":sid}];
                }
                return;
            }
            [self capture:@"mic"];
            [self capture:@"system"];
            return;
        }
    }
    if ([event isEqual:@"fatal"]) {
        self.revoked = YES;
        [self silence];
    }
    [self display:msg];
    if (started) [self updateHotkey];
    if (self.playbackOnly && [event isEqual:@"stopped"]) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            [NSApp terminate:nil];
        });
    }
}

- (void)consume:(NSData *)fragment {
    [self.buffer appendData:fragment];
    NSData *newline = [NSData dataWithBytes:"\n" length:1];
    NSUInteger start = 0, scan = self.scanned, length = self.buffer.length;
    while (scan < length) {
        NSUInteger pos = [self.buffer rangeOfData:newline options:0 range:NSMakeRange(scan,length-scan)].location;
        if (pos == NSNotFound) break;
        NSData *raw = [self.buffer subdataWithRange:NSMakeRange(start,pos-start)];
        start = scan = pos+1;
        id msg = [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil];
        if ([msg isKindOfClass:NSDictionary.class]) [self engineEvent:msg];
    }
    if (start) [self.buffer replaceBytesInRange:NSMakeRange(0,start) withBytes:NULL length:0];
    self.scanned = self.buffer.length;
}

- (void)disconnected {
    if (self.exiting || self.disconnectedEngine) return;
    self.disconnectedEngine = YES;
    [self silence];
    self.endEvent = nil;
    self.stopping = self.active = self.paused = self.ready = NO;
    self.protectSave = self.quitAfterSave = self.finishing = NO;
    self.input = nil;
    [self display:@{@"event":@"fatal", @"message":@"本地引擎未连接。请检查依赖后重新打开 Cue。"}];
    if (self.rendererLost) [NSApp terminate:nil];
}

- (void)startEngine {
    self.buffer = [NSMutableData data];
    self.scanned = 0;
    self.pcmSlots = dispatch_semaphore_create(20);
    self.writer = dispatch_queue_create("cue.stdin", DISPATCH_QUEUE_SERIAL);
    self.task = [NSTask new];
    self.task.currentDirectoryURL = self.root;
    self.task.executableURL = self.pythonURL;
    self.task.arguments = self.liveCheck ? @[@"-u",@"-m",@"engine.session", self.playbackOnly ? @"--playback-check" : @"--live-check"]
                                         : @[@"-B", @"-s", @"-u", @"-m", @"engine.session", @"--preview-deltas"];
    NSDictionary *env = NSProcessInfo.processInfo.environment;
    NSMutableDictionary *safe = [@{@"HF_HUB_OFFLINE":@"1", @"PYTHONUTF8":@"1", @"TOKENIZERS_PARALLELISM":@"false"} mutableCopy];
    for (NSString *key in @[@"HOME",@"PATH",@"TMPDIR",@"HTTPS_PROXY",@"https_proxy",@"NO_PROXY",
                             @"CODEX_HOME",@"SSL_CERT_FILE"]) {
        if (env[key]) safe[key] = env[key];
    }
    if (env[@"CUE_MODEL_DIR"] && self.usesProjectEnvironment)
        safe[@"CUE_MODEL_DIR"] = env[@"CUE_MODEL_DIR"];
    self.task.environment = safe;
    NSPipe *to = [NSPipe pipe], *from = [NSPipe pipe];
    self.task.standardInput = to;
    self.task.standardOutput = from;
    self.input = to.fileHandleForWriting;
    self.output = from.fileHandleForReading;
    __weak CueHost *weakSelf = self;
    self.output.readabilityHandler = ^(NSFileHandle *file) {
        NSData *data = file.availableData;
        if (!data.length) { file.readabilityHandler = nil; return; }
        dispatch_async(dispatch_get_main_queue(), ^{ [weakSelf consume:data]; });
    };
    self.task.terminationHandler = ^(__unused NSTask *task) {
        dispatch_async(dispatch_get_main_queue(), ^{ [weakSelf disconnected]; });
    };
    if (![self.task launchAndReturnError:nil]) [self disconnected];
}

- (void)sizeWindow:(BOOL)compact {
    if (compact == self.compact || !self.panel) return;
    NSWindow *previous = self.window;
    NSWindow *next = compact ? self.panel : self.normalWindow;
    if (compact && !self.largeFrame.size.width) {
        self.largeFrame = previous.frame;
        NSRect small = next.frame;
        small.origin.x = NSMaxX(previous.frame) - NSWidth(small);
        small.origin.y = NSMaxY(previous.frame) - NSHeight(small);
        [next setFrame:[next constrainFrameRect:small toScreen:previous.screen] display:NO];
    }
    self.compact = compact;
    NSViewController *controller = previous.contentViewController;
    NSView *view = previous.contentView;
    if (controller) previous.contentViewController = nil;
    else previous.contentView = nil;
    self.window = next;
    NSRect target = next.frame;
    if (controller) next.contentViewController = controller;
    else next.contentView = view;
    [next setFrame:target display:YES];
    if (!NSApp.hidden && !previous.miniaturized) {
        if (compact || !NSApp.active) [next orderFrontRegardless];
        else [next makeKeyAndOrderFront:nil];
    }
    [previous orderOut:nil];
}

- (void)endSoundTest {
    if (!self.testing) return;
    [self silence];
    [self engineEvent:@{@"event":@"testEnded"}];
    [self display:[self permissionSnapshot]];
}

- (void)enqueueDocument:(NSURL *)url drop:(NSDictionary *)drop conversation:(NSUInteger)conversation {
    dispatch_async(self.imports, ^{
        @autoreleasepool {
            NSDictionary *result = url ? (self.liveCheck ? CueReadDocument(url) : CueParseFile(url, url.lastPathComponent)) :
                CueReadDrop(drop[@"name"], drop[@"data"], NSFileManager.defaultManager.temporaryDirectory);
            dispatch_async(dispatch_get_main_queue(), ^{
                if (self.exiting || self.rendererLost) return;
                // A reset already discarded the old batch. It cannot complete a new import.
                if (self.conversationGeneration == conversation) [self display:result];
            });
        }
    });
}

- (void)importDocuments {
    NSUInteger conversation = self.conversationGeneration;
    NSOpenPanel *panel = NSOpenPanel.openPanel;
    NSMutableArray *allowed = [NSMutableArray array];
    for (NSString *ext in CueExtensions()) {
        UTType *type = [UTType typeWithFilenameExtension:ext];
        if (type) [allowed addObject:type];
    }
    panel.allowedContentTypes = allowed;
    panel.allowsMultipleSelection = YES;
    panel.canChooseDirectories = NO;
#ifdef CUE_QA
    // Exercise the native sheet lifecycle. Never ingest a user selection in the input test.
    BOOL fixture = [NSProcessInfo.processInfo.environment[@"CUE_QA_MODE"] hasPrefix:@"input"];
    if (fixture) {
        panel.directoryURL = NSBundle.mainBundle.resourceURL;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 950*NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            [panel cancel:nil];
        });
    }
#endif
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        if (conversation != self.conversationGeneration) return;
        NSArray<NSURL *> *urls = response == NSModalResponseOK ? panel.URLs : @[];
#ifdef CUE_QA
        if (fixture) urls = @[[NSBundle.mainBundle.resourceURL URLByAppendingPathComponent:@"岗位说明.pdf"]];
#endif
        if (urls.count > CUE_MAX_DOCUMENTS) {
            [self display:@{@"event":@"importPending", @"count":@1}];
            [self display:CueImportFailure(@"附件", [NSString stringWithFormat:@"一次最多选择 %d 份资料。", CUE_MAX_DOCUMENTS])];
            return;
        }
        if (urls.count) [self display:@{@"event":@"importPending", @"count":@(urls.count)}];
        for (NSURL *url in urls)
            [self enqueueDocument:url drop:nil conversation:conversation];
    }];
}

- (NSURL *)fixtureDirectory { return [self.root URLByAppendingPathComponent:@"build/acoustic052" isDirectory:YES]; }

// Isolated regression harness. No arbitrary path or audio is accepted from the page.
- (void)benchPlay:(NSUInteger)index {
    if (index >= 40 || !self.active || !self.asrReady || !self.listen) exit(7);
    NSString *name = [NSString stringWithFormat:@"%@-%02lu.pcm",
                      index<20 ? @"meeting" : @"interview", (unsigned long)(index%20+1)];
    NSData *pcm = [NSData dataWithContentsOfURL:[self.fixtureDirectory URLByAppendingPathComponent:name]];
    if (pcm.length<=32000 || pcm.length>320000 || pcm.length%3200) exit(7);
    [self display:@{@"event":@"audio", @"sid":self.listen, @"channel":@"system", @"state":@"running"}];
    NSNumber *sid = self.listen;
    for (NSUInteger at=0; at<pcm.length; at+=3200) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(at/3200+1)*100*NSEC_PER_MSEC),dispatch_get_main_queue(), ^{
            if (![self.listen isEqual:sid] || !self.asrReady) return;
            NSData *data = [pcm subdataWithRange:NSMakeRange(at,3200)];
            [self send:@{@"cmd":@"pcm",@"channel":@"system",@"sid":sid,@"data":[data base64EncodedStringWithOptions:0]}];
            if (at+3200+32000==pcm.length)
                [self display:@{@"event":@"benchTail", @"sid":sid,
                                @"tailUptime":@(NSProcessInfo.processInfo.systemUptime),
                                @"tailWallMs":@(NSDate.date.timeIntervalSince1970 * 1000.)}];
        });
    }
}

- (void)handleCommand:(NSDictionary *)obj {
    NSString *cmd = obj[@"cmd"];
    if (![cmd isKindOfClass:NSString.class]) return;
    if (self.exiting || self.disconnectedEngine ||
        (self.rendererLost && ![cmd isEqual:@"stop"] && ![cmd isEqual:@"retrySave"])) return;
    if (([cmd isEqual:@"testSound"] || [cmd isEqual:@"start"] || [cmd isEqual:@"retry"]) &&
        obj[@"scope"] && ![@[@"system",@"tencent"] containsObject:obj[@"scope"]]) {
        [self display:@{@"event":@"notice",@"message":@"请重新选择声音来源。"}];
        return;
    }
    if (![cmd isEqual:@"hello"] && ![self.sessionID isEqual:obj[@"sid"]]) return;
    if ([cmd isEqual:@"readAloud"]) { [self readAloud:obj]; return; }
    if ([cmd isEqual:@"stopReading"]) {
        if (!obj[@"token"] || [self.readingToken isEqual:obj[@"token"]]) [self stopReading];
        return;
    }
    if ([cmd isEqual:@"reset"]) [self updateReadingQuestion:nil];
    if ([cmd isEqual:@"room"] && [self.readingQuestion[@"id"] isEqual:obj[@"id"]]) {
        if ([@[@"pause",@"leave"] containsObject:obj[@"op"]]) [self updateReadingQuestion:nil];
        // 提交可能被拒绝且无新名册。先停声，保留当前题，直到引擎确认变更。
        else if ([@[@"submit",@"skip",@"review",@"retry"] containsObject:obj[@"op"]]) [self stopReading];
    }
    if (([cmd isEqual:@"start"] || [cmd isEqual:@"resume"] || [cmd isEqual:@"testSound"]) && ![self stopReading]) {
        if ([cmd isEqual:@"testSound"]) [self display:@{@"event":@"testEnded"}];
        [self display:@{@"event":@"notice", @"message":@"朗读尚未停止，暂不开启收音。"}];
        return;
    }
    if ([self isBenchmark] && [cmd hasPrefix:@"bench"]) {
        if ([cmd isEqual:@"benchPlay"]) [self benchPlay:[obj[@"index"] unsignedIntegerValue]];
        if ([cmd isEqual:@"benchRow"]) {
            NSString *line = [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:obj[@"row"] options:0 error:nil] encoding:NSUTF8StringEncoding];
            fprintf(stdout,"%s\n",line.UTF8String);
            fflush(stdout);
        }
        if ([cmd isEqual:@"benchEnd"]) { NSLog(@"Benchmark finished"); [NSApp terminate:nil]; }
        if ([cmd isEqual:@"benchAbort"]) { NSLog(@"Benchmark failed %@",obj[@"message"]); exit(9); }
        return;
    }
    if (self.demo && [@[@"retry",@"testSound",@"pause",@"resume",@"import",@"importData",@"start"] containsObject:cmd]) return;
    if (self.liveCheck) {
        if ([cmd isEqual:@"finishCheck"]) { [NSApp terminate:nil]; return; }
        if ([cmd isEqual:@"play"] || [cmd isEqual:@"marker"]) { [self send:obj]; return; }
        if ([cmd isEqual:@"start"]) {
            if (self.checkStarted) return;
            self.checkStarted = YES;
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (self.playbackOnly ? 22 : 100)*NSEC_PER_SEC), dispatch_get_main_queue(), ^{
                if (!self.listen) return;
                NSNumber *sid = self.listen;
                [self silence];
                [self send:@{@"cmd":@"marker",@"sid":sid,@"name":@"deadline"}];
                [self send:@{@"cmd":@"stop",@"sid":sid}];
            });
        }
    }
    if ([cmd isEqual:@"compact"]) {
        id enabled = obj[@"enabled"] ?: obj[@"value"];
        if ([obj[@"pinned"] isKindOfClass:NSNumber.class])
            self.panel.level = [obj[@"pinned"] boolValue] ? NSFloatingWindowLevel : NSNormalWindowLevel;
        if ([enabled isKindOfClass:NSNumber.class]) [self sizeWindow:[enabled boolValue]];
        return;
    }
    if ([cmd isEqual:@"setHotkey"]) {
        if ([@[@"ctrlOptionSpace",@"ctrlOptionReturn",@"off"] containsObject:obj[@"shortcut"]]) {
            self.shortcut = obj[@"shortcut"];
            [self updateHotkey];
        }
        return;
    }
    if ([cmd isEqual:@"openURL"]) {
        NSURL *url = CueWebURL(obj[@"url"]);
        if (!url || (!self.smoke && ![NSWorkspace.sharedWorkspace openURL:url]))
            [self display:@{@"event":@"notice", @"message":@"无法打开链接，请检查网页地址。"}];
        return;
    }
    if ([cmd isEqual:@"importData"]) {
        [self display:@{@"event":@"importPending", @"count":@1}];
        [self enqueueDocument:nil drop:obj conversation:self.conversationGeneration];
        return;
    }
    if ([cmd isEqual:@"copy"] && [obj[@"text"] isKindOfClass:NSString.class]) {
        [NSPasteboard.generalPasteboard clearContents];
        [NSPasteboard.generalPasteboard setString:obj[@"text"] forType:NSPasteboardTypeString];
        return;
    }
    if ([cmd isEqual:@"import"]) { [self importDocuments]; return; }
    if ([cmd isEqual:@"testSound"]) {
        if (!self.ready || !self.canCapture || self.startPending || self.active || self.paused || self.listen ||
            self.endEvent || self.channels.count || self.releaseWarning ||
            ![@[@"both",@"mic",@"system"] containsObject:obj[@"source"]]) return;
        NSUInteger generation = ++self.testGeneration;
        self.source = obj[@"source"];
        self.scope = obj[@"scope"] ?: @"system";
        self.listen = obj[@"sid"];
        self.testing = YES;
        [self capture:@"mic"];
        [self capture:@"system"];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 30*NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            if (self.testGeneration == generation) [self endSoundTest];
        });
        return;
    }
    if ([cmd isEqual:@"tone"]) {
        if (self.testing && [self.scope isEqual:@"tencent"]) {
            [self display:@{@"event":@"notice",@"message":@"仅收腾讯会议声音，请在腾讯会议中播放测试音。"}];
            return;
        }
        if (!self.testing || !self.channels[@"system"] || self.tone.running || self.smoke) return;
        // Cue itself is excluded by the tap. Play a reference from a separate process.
        NSTask *tone = [NSTask new];
        tone.executableURL = [NSURL fileURLWithPath:@"/usr/bin/afplay"];
        tone.arguments = @[@"/System/Library/Sounds/Glass.aiff"];
        tone.standardInput = tone.standardOutput = tone.standardError = NSFileHandle.fileHandleWithNullDevice;
        if (![tone launchAndReturnError:nil])
            [self display:@{@"event":@"notice",@"message":@"测试音播放失败，请用其他应用播放一段声音。"}];
        else self.tone = tone;
        return;
    }
    if ([cmd isEqual:@"endTest"]) { [self endSoundTest]; return; }
    if ([cmd isEqual:@"permissions"]) {
        [self display:[self permissionSnapshot]];
        [self refreshMeeting];
        return;
    }
    if ([cmd isEqual:@"settings"]) {
        if (self.smoke) return;
        NSString *pane = [obj[@"channel"] isEqual:@"mic"] ? @"Privacy_Microphone" : @"Privacy_ScreenCapture";
        NSURL *url = [NSURL URLWithString:[@"x-apple.systempreferences:com.apple.preference.security?" stringByAppendingString:pane]];
        [NSWorkspace.sharedWorkspace openURL:url];
        return;
    }
    if ([cmd isEqual:@"retry"]) {
        NSString *channel = obj[@"channel"];
        if (self.canCapture && !self.releasing && self.listen && [@[@"mic",@"system"] containsObject:channel]) {
            if ([channel isEqual:@"system"] && obj[@"scope"]) self.scope = obj[@"scope"];
            if (self.channels[channel]) {
                [self.restarting addObject:channel];
                [self.channels[channel] stop];
            } else [self capture:channel];
        }
        return;
    }
    if (self.pausing && [cmd isEqual:@"stop"]) {
        self.stopAfterPause = YES;
        return;
    }
    if ((self.testing || self.endEvent) && [@[@"start",@"resume",@"reset",@"stop",@"pause"] containsObject:cmd]) return;
    if (![@[@"hello",@"start",@"resume",@"reset",@"turn",@"stop",@"pause",@"ask",@"flush",
            @"chat",@"steer",@"searchDecision",@"correct",@"context",@"select",@"unpin",@"options",@"enableCodex",@"history",
            @"read",@"delete",@"cancel",@"models",@"retrySave",@"room"] containsObject:cmd]) return;
    if ([cmd isEqual:@"hello"]) {
        if (self.task) return;
        [self startEngine];
    }
    if ([cmd isEqual:@"start"] || [cmd isEqual:@"resume"]) {
        if (self.startPending || self.finishing || self.stopping || self.quitAfterSave ||
            self.saveFailed || self.active || self.releaseWarning || self.paused != [cmd isEqual:@"resume"]) return;
        self.pendingScope = [cmd isEqual:@"resume"] ? self.scope : (obj[@"scope"] ?: @"system");
        self.startPending = YES;
        self.revoked = NO;
    }
    if ([cmd isEqual:@"stop"] || [cmd isEqual:@"pause"]) {
        if (self.stopping || self.finishing || (!self.startPending && !self.active &&
            !(self.paused && [cmd isEqual:@"stop"]))) return;
        self.revoked = YES;
        [self silence];
        self.pausing = [cmd isEqual:@"pause"];
        self.stopping = YES;
        [self watchSave];
    }
    if ([cmd isEqual:@"retrySave"]) {
        if (!self.saveFailed || self.retryingSave || self.stopping || self.finishing) return;
        self.retryingSave = YES;
        [self watchSave];
    }
    [self send:obj];
}

// 排空、保存和重试共用一个看门狗。慢盘不能推断为保存失败或重发写入。
- (void)watchSave {
    NSUInteger generation = ++self.stopGeneration;
    self.slowSave = NO;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 15*NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        if (self.exiting || self.stopGeneration != generation || self.disconnectedEngine) return;
        if (!(self.stopping || self.finishing || self.quitAfterSave || self.retryingSave)) return;
        self.slowSave = YES;
        if (self.protectSave && (self.rendererLost || self.quitAfterSave)) [self offerRecovery];
        else [self display:@{@"event":@"notice", @"message":@"已停止收音，转写仍在处理中。关闭窗口可选择继续等待或放弃退出。"}];
    });
}

- (void)offerRecovery {
    if (self.waitingDialog || !self.window || self.exiting || !self.protectSave) return;
    self.waitingDialog = YES;
    BOOL failed = self.saveFailed && !self.retryingSave;
    NSAlert *alert = [NSAlert new];
    alert.messageText = failed ? @"本段转写保存失败" : @"本段转写尚未确认保存";
    alert.informativeText = @"已停止收音。放弃并退出可能会丢失未保存的转写。";
    [alert addButtonWithTitle:failed ? @"重试保存" : @"继续等待"];
    [alert addButtonWithTitle:@"放弃并退出"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        self.waitingDialog = NO;
        if (self.exiting || !self.protectSave) return;
        if (response == NSAlertSecondButtonReturn) {
            self.protectSave = NO;
            [NSApp terminate:nil];
        } else if (self.saveFailed && !self.retryingSave) {
            [self handleCommand:@{@"cmd":@"retrySave", @"sid":self.sessionID}];
        } else [self watchSave];
    }];
}

// Red close button and ⌘Q must respect the same opt-in history contract.
- (NSModalResponse)confirmLeave:(NSAlert *)alert { return [alert runModal]; }
- (BOOL)canLeave {
    [self stopReading];
    if (!self.protectSave || self.exiting || !self.ready) return YES;
    if (self.stopping || self.finishing || self.quitAfterSave || self.retryingSave) {
        if (self.slowSave) [self offerRecovery];
        return NO;
    }
    NSAlert *alert = [NSAlert new];
    alert.messageText = self.saveFailed ? @"转写还未保存" : @"结束并保存本段转写？";
    alert.informativeText = @"仅在本机保存本段发言转写。资料、私聊和回答不会保存。放弃后无法恢复本段转写。";
    [alert addButtonWithTitle:self.saveFailed ? @"重试保存并退出" : @"保存并退出"];
    [alert addButtonWithTitle:@"取消"].keyEquivalent = @"\033";
    [alert addButtonWithTitle:@"放弃并退出"];
    NSModalResponse response = [self confirmLeave:alert];
    if (response == NSAlertThirdButtonReturn) { self.protectSave = NO; return YES; }
    if (response == NSAlertFirstButtonReturn) {
        if (!self.protectSave) return YES;
        self.quitAfterSave = self.revoked = YES;
        [self silence];
        [self display:@{@"event":@"closeRequest"}];
        // 兼容旧前端回发，原生也能独立完成关闭。stop 和 retrySave 均防重复。
        NSString *cmd = self.saveFailed ? @"retrySave" : @"stop";
        [self handleCommand:@{@"cmd":cmd, @"sid":self.sessionID}];
    }
    return NO;
}
- (BOOL)windowShouldClose:(__unused NSWindow *)sender { return [self canLeave]; }
- (void)windowWillClose:(NSNotification *)notification {
    if (notification.object != self.window || self.exiting) return;
    self.revoked = YES;
    [self silence];
    if (self.panel)
        dispatch_async(dispatch_get_main_queue(), ^{ if (!self.exiting) [NSApp terminate:nil]; });
}
- (NSApplicationTerminateReply)applicationShouldTerminate:(__unused NSApplication *)sender {
    return [self canLeave] ? NSTerminateNow : NSTerminateCancel;
}
// Switching from the normal window to a nonactivating panel can leave zero primary windows.
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(__unused NSApplication *)app { return !self.panel; }
- (void)applicationWillTerminate:(__unused NSNotification *)n {
    self.exiting = YES;
    [self silence];
    self.output.readabilityHandler = nil;
    if (self.task.running) [self.task terminate];
}
@end
