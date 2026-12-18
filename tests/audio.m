// 在仓库根目录编译，和 native/MCAudio.m 一起链接。测试不访问任何采集设备。
#import "../native/MCAudio.h"
#import <AVFoundation/AVFoundation.h>
#import <assert.h>
#import <CoreAudio/CoreAudio.h>
#import <time.h>

@interface MCTapPipe : NSObject
- (instancetype)initWithFormat:(AVAudioFormat *)format queue:(dispatch_queue_t)queue
                         event:(dispatch_block_t)event;
- (AudioDeviceIOBlock)ioBlock;
- (OSStatus)inputError;
- (void)invalidate;
- (BOOL)drain:(BOOL (^)(AVAudioPCMBuffer *))consume;
@end

@interface MCTapResources : NSObject
- (void)onClose:(NSString *)step action:(OSStatus (^)(void))action;
- (NSString *)close;
@end

@interface MCPCMConverter : NSObject
- (BOOL)appendPCM:(AVAudioPCMBuffer *)input emit:(void (^)(NSData *))emit;
- (BOOL)appendSample:(CMSampleBufferRef)sample emit:(void (^)(NSData *))emit;
@end

static void feedTap(AudioDeviceIOBlock write, const AudioBufferList *buffers) {
    AudioTimeStamp stamp = {0};
    AudioBufferList output = {0};
    write(&stamp, buffers, &stamp, &output, &stamp);
}

// 单声道 Int16 模拟麦克风。双声道 Float32 左静音、右 440 Hz，检查是否正确下混。
static void testTone(int rate, BOOL interleaved, BOOL mono) {
    AVAudioCommonFormat type = mono ? AVAudioPCMFormatInt16 : AVAudioPCMFormatFloat32;
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:type sampleRate:rate
                                                             channels:(mono ? 1 : 2) interleaved:interleaved];
    MCPCMConverter *converter = [MCPCMConverter new];
    NSMutableData *pcm = [NSMutableData data];
    NSMutableData *tapPCM = [NSMutableData data];
    MCPCMConverter *tapConverter = [MCPCMConverter new];
    MCTapPipe *pipe = [[MCTapPipe alloc] initWithFormat:format queue:dispatch_get_main_queue() event:^{}];
    AudioDeviceIOBlock write = [pipe ioBlock];
    int sizes[] = {127, 480, 1024, 63, 11021, 255};
    // 额外的 50 ms 避开重采样器尾部延迟，仍应恰好交付 20 个完整块。
    int offset = 0, total = rate * 2 + rate / 20;
    for (int i = 0; offset < total; i++) {
        @autoreleasepool {
            int frames = MIN(sizes[i % 6], total - offset);
            AVAudioPCMBuffer *audio = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:frames];
            audio.frameLength = frames;
            for (int j = 0; j < frames; j++) {
                double tone = sin(2 * M_PI * 440 * (offset + j) / rate);
                if (mono) {
                    audio.int16ChannelData[0][j] = (int16_t)lrint(8192 * tone);
                } else {
                    audio.floatChannelData[0][j * audio.stride] = 0;
                    audio.floatChannelData[1][j * audio.stride] = 0.5 * tone;
                }
            }
            CMSampleBufferRef sample = NULL;
            CMSampleTimingInfo timing = {CMTimeMake(1, rate), CMTimeMake(offset, rate), kCMTimeInvalid};
            OSStatus result = CMSampleBufferCreate(NULL, NULL, false, NULL, NULL, format.formatDescription,
                                                   frames, 1, &timing, 0, NULL, &sample);
            assert(result == noErr);
            result = CMSampleBufferSetDataBufferFromAudioBufferList(sample, NULL, NULL, 0, audio.audioBufferList);
            assert(result == noErr);
            result = CMSampleBufferSetDataReady(sample);
            assert(result == noErr);
            BOOL ok = [converter appendSample:sample emit:^(NSData *data) {
                assert(data.length == 3200);
                [pcm appendData:data];
            }];
            CFRelease(sample);
            assert(ok);
            feedTap(write, audio.audioBufferList);
            // HAL 的源地址仅在回调期有效，立即覆盖，验证队列持有完整副本。
            for (unsigned j = 0; j < audio.audioBufferList->mNumberBuffers; ++j) {
                AudioBuffer b = audio.audioBufferList->mBuffers[j];
                memset(b.mData, 0, b.mDataByteSize);
            }
            BOOL consumed = [pipe drain:^BOOL(AVAudioPCMBuffer *buffer) {
                assert(buffer.frameLength == (unsigned)frames);
                return [tapConverter appendPCM:buffer emit:^(NSData *data) {
                    assert(data.length == 3200);
                    [tapPCM appendData:data];
                }];
            }];
            assert(consumed && ![pipe inputError]);
            offset += frames;
        }
    }
    const uint8_t *bytes = pcm.bytes;
    int n = (int)pcm.length / 2;
    assert(n == 32000 && tapPCM.length == pcm.length);
    const int16_t *tapSamples = tapPCM.bytes, *reference = pcm.bytes;
    for (int i = 0; i < n; ++i) assert(abs(tapSamples[i] - reference[i]) <= 4);
    double energy = 0, real = 0, imag = 0;
    for (int i = 0; i < n; i++) {
        int16_t value = (int16_t)(bytes[i * 2] | (bytes[i * 2 + 1] << 8));
        double phase = 2 * M_PI * 440 * i / 16000;
        real += value * cos(phase);
        imag += value * sin(phase);
        energy += (double)value * value;
    }
    double rms = sqrt(energy / n);
    double fraction = 2 * (real * real + imag * imag) / (n * energy);
    fprintf(stderr, "%d Hz %s -> %d frames, 440 Hz energy %.4f, RMS %.1f\n",
            rate, mono ? "mono" : "stereo", n, fraction, rms);
    assert(fraction > 0.99);
    assert(rms > 5400 && rms < 6100);
}

static void testRestart(void) {
    MCAudio *audio = [MCAudio new];
    __block int events = 0;
    void (^unexpectedPCM)(NSString *, NSData *) = ^(__unused NSString *channel, __unused NSData *data) { abort(); };
    [audio startWithSource:@"invalid" pcm:unexpectedPCM status:^(__unused NSString *state, __unused NSString *message) {
        abort(); // 会话被替换，其延迟通知必须失效。
    }];
    [audio startWithSource:@"invalid" pcm:unexpectedPCM status:^(NSString *state, NSString *message) {
        assert(NSThread.isMainThread && [state isEqual:@"error"] && message.length);
        events++;
    }];
    NSDate *limit = [NSDate dateWithTimeIntervalSinceNow:2];
    while (!events && limit.timeIntervalSinceNow > 0)
        [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.01]];
    assert(events == 1);
}

// 仅模拟 SCStream 的三个选择器，不创建真实流或访问设备。
typedef void (^Completion)(NSError *);
@interface FakeStream : NSObject
@property (copy) Completion started, stopped;
@property int stops, removals;
@end
@implementation FakeStream
- (void)startCaptureWithCompletionHandler:(Completion)block { self.started = block; }
- (void)stopCaptureWithCompletionHandler:(Completion)block { self.stops++; self.stopped = block; }
- (BOOL)removeStreamOutput:(id)output type:(NSInteger)type error:(NSError **)error {
    self.removals++;
    return YES;
}
@end

@interface MCAudioCapture : NSObject
@property (weak) MCAudio *owner;
@property (strong) dispatch_queue_t queue;
@property (copy) void (^status)(NSString *, NSString *);
- (void)startAttachedStream:(id)stream;
- (void)prepareTapFormat:(AVAudioFormat *)format;
- (void)finish:(NSString *)error;
- (void)drainTap;
- (void)microphoneStopped:(NSNotification *)notification;
- (void)process:(CMSampleBufferRef)sample converter:(MCPCMConverter *)converter channel:(NSString *)channel;
@end

static void pump(MCAudioCapture *capture) {
    dispatch_sync(capture.queue, ^{});
    [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}

static void testStop(BOOL duringStart, BOOL fail) {
    MCAudio *audio = [MCAudio new];
    MCAudioCapture *capture = [MCAudioCapture new];
    capture.owner = audio;
    capture.queue = dispatch_queue_create("test.audio", DISPATCH_QUEUE_SERIAL);
    [audio setValue:capture forKey:@"current"];
    FakeStream *stream = [FakeStream new];
    NSMutableArray *events = [NSMutableArray array];
    capture.status = ^(NSString *state, NSString *message) {
        assert(NSThread.isMainThread && message.length);
        [events addObject:state];
    };
    dispatch_sync(capture.queue, ^{ [capture startAttachedStream:stream]; });
    if (!duringStart) {
        stream.started(nil);
        pump(capture);
        assert([events isEqual:@[@"running"]]);
        [events removeAllObjects];
    }
    [audio stop];
    [audio stop];
    pump(capture);
    if (duringStart) {
        assert(!events.count && !stream.stops);
        stream.started(nil);
        pump(capture);
    }
    stream.started = nil;
    assert(!events.count && stream.stops == 1 && stream.stopped);
    stream.stopped(fail ? [NSError errorWithDomain:@"test" code:42 userInfo:nil] : nil);
    stream.stopped = nil;
    pump(capture);
    assert(stream.removals == 1 && events.count == 1);
    assert([events.firstObject isEqual:(fail ? @"error" : @"ended")]);
    assert(!capture.status);
}

// 所有设备、权限和 SCK 入口均由替身接管。保留真实的会话、队列、PCM 和状态分发。
@interface FakeCapture : MCAudioCapture
@property OSStatus result;
@property BOOL legacy, attemptedStart, denyMic;
@property int checks, taps, streams, micChecks, mics;
@end
@implementation FakeCapture
- (AVAuthorizationStatus)microphoneAuthorization {
    self.micChecks++;
    return self.denyMic ? AVAuthorizationStatusDenied : AVAuthorizationStatusAuthorized;
}
- (BOOL)openMicrophone { self.mics++; return YES; }
- (OSStatus)openTap {
    self.taps++;
    [self setValue:@"模拟 Tap" forKey:@"tapStep"];
    [self setValue:@(self.attemptedStart) forKey:@"attemptedDeviceStart"];
    if (!self.result) {
        [self prepareTapFormat:[[AVAudioFormat alloc] initStandardFormatWithSampleRate:48000 channels:2]];
    }
    return self.result;
}
- (BOOL)hasLegacyAccess { self.checks++; return self.legacy; }
- (void)startLegacyStream { self.streams++; [self finish:@"模拟 SCK 故障"]; }
@end

@interface FakeAudio : MCAudio
@property (strong) FakeCapture *session;
@property (strong) NSMutableArray *events;
@property (copy) NSString *lastMessage;
@property int blocks;
- (void)run:(NSString *)source;
@end
@implementation FakeAudio
- (instancetype)init {
    if ((self = [super init])) {
        _session = [FakeCapture new];
        _events = [NSMutableArray array];
    }
    return self;
}
- (MCAudioCapture *)newCapture { return self.session; }
- (void)run:(NSString *)source {
    __weak typeof(self) weakSelf = self;
    [self startWithSource:source pcm:^(NSString *channel, NSData *pcm) {
        assert([channel isEqual:source] && pcm.length == 3200);
        weakSelf.blocks++;
    } status:^(NSString *state, NSString *message) {
        assert(NSThread.isMainThread && message.length);
        weakSelf.lastMessage = message;
        [weakSelf.events addObject:state];
    }];
    pump(self.session);
}
@end

static void testRoutes(OSStatus code, BOOL legacy, BOOL attempted, int checks, int streams) {
    FakeAudio *audio = [FakeAudio new];
    FakeCapture *capture = audio.session;
    capture.result = code;
    capture.legacy = legacy;
    capture.attemptedStart = attempted;
    [audio run:@"system"];
    assert(capture.taps == 1 && !capture.micChecks && !capture.mics);
    assert(capture.checks == checks && capture.streams == streams);
    assert([audio.events isEqual:@[@"error"]]);
    assert(([audio.lastMessage containsString:[NSString stringWithFormat:@"%d", (int)code]]));
    assert([audio.lastMessage containsString:@"模拟 SCK"] == (streams != 0));
    [audio stop];
    pump(capture);
    assert(audio.events.count == 1);
}

static void testIndependent(BOOL micFails) {
    FakeAudio *mic = [FakeAudio new], *system = [FakeAudio new];
    mic.session.denyMic = micFails;
    system.session.result = micFails ? noErr : kAudioDevicePermissionsError;
    [mic run:@"mic"];
    [system run:@"system"];
    assert(mic.session.micChecks == 1 && mic.session.mics == !micFails && !mic.session.taps);
    assert(system.session.taps == 1 && !system.session.micChecks && !system.session.checks);
    FakeAudio *failed = micFails ? mic : system;
    FakeAudio *live = micFails ? system : mic;
    assert([failed.events isEqual:@[@"error"]]);
    [failed stop];
    pump(live.session);
    assert([live.events isEqual:@[@"running"]]);
    if (micFails) {
        MCTapPipe *pipe = [system.session valueForKey:@"pipe"];
        AudioDeviceIOBlock write = [pipe ioBlock];
        AVAudioFormat *format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:48000 channels:2];
        AVAudioPCMBuffer *buf = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:7200];
        buf.frameLength = 7200;
        for (unsigned i = 0; i < 2; ++i) memset(buf.floatChannelData[i], 0, 7200 * sizeof(float));
        feedTap(write, buf.audioBufferList);
        dispatch_sync(system.session.queue, ^{ [system.session drainTap]; });
        assert(system.blocks == 1 && !system.session.streams);
        [system stop];
        pump(system.session);
        feedTap(write, buf.audioBufferList);
        pump(system.session);
        assert(system.blocks == 1);
    }
    [live stop];
    pump(live.session);
    assert(([live.events isEqual:@[@"running", @"ended"]]));
    assert(failed.events.count == 1);
}

static void testInterrupted(BOOL micFails) {
    FakeAudio *mic = [FakeAudio new], *system = [FakeAudio new];
    [mic run:@"mic"];
    [system run:@"system"];
    assert([mic.events isEqual:@[@"running"]] && [system.events isEqual:@[@"running"]]);
    FakeAudio *failed = micFails ? mic : system;
    FakeAudio *live = micFails ? system : mic;
    MCTapPipe *pipe = [system.session valueForKey:@"pipe"];
    AudioDeviceIOBlock write = [pipe ioBlock];
    if (micFails) {
        NSError *error = [NSError errorWithDomain:@"Synthetic" code:-73 userInfo:nil];
        [mic.session microphoneStopped:[NSNotification notificationWithName:AVCaptureSessionRuntimeErrorNotification
            object:nil userInfo:@{AVCaptureSessionErrorKey:error}]];
    } else {
        AudioBufferList bad = { .mNumberBuffers = 1, .mBuffers = {{1, 3, NULL}} };
        feedTap(write, &bad);
        dispatch_sync(system.session.queue, ^{ [system.session drainTap]; });
    }
    pump(failed.session);
    assert(([failed.events isEqual:@[@"running", @"error"]]));
    assert([failed.lastMessage containsString:(micFails ? @"-73" : @"OSStatus")]);
    assert([live.events isEqual:@[@"running"]]);
    AVAudioFormat *format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:48000 channels:2];
    AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:7200];
    buffer.frameLength = 7200;
    for (unsigned i = 0; i < 2; ++i) memset(buffer.floatChannelData[i], 0, 7200 * sizeof(float));
    if (micFails) {
        feedTap(write, buffer.audioBufferList);
        dispatch_sync(system.session.queue, ^{ [system.session drainTap]; });
    } else {
        CMSampleBufferRef sample = NULL;
        CMSampleTimingInfo timing = {CMTimeMake(1, 48000), kCMTimeZero, kCMTimeInvalid};
        OSStatus code = CMSampleBufferCreate(NULL, NULL, false, NULL, NULL, format.formatDescription,
                                             7200, 1, &timing, 0, NULL, &sample);
        assert(!code);
        code = CMSampleBufferSetDataBufferFromAudioBufferList(sample, NULL, NULL, 0, buffer.audioBufferList);
        assert(!code);
        code = CMSampleBufferSetDataReady(sample);
        assert(!code);
        dispatch_sync(mic.session.queue, ^{
            [mic.session process:sample converter:[mic.session valueForKey:@"micPCM"] channel:@"mic"];
        });
        CFRelease(sample);
    }
    assert(live.blocks == 1 && !failed.blocks);
    [live stop];
    pump(live.session);
    assert(([live.events isEqual:@[@"running", @"ended"]]));
}

static void testResources(void) {
    for (int acquired = 0; acquired <= 4; acquired++) {
        MCTapResources *resources = [MCTapResources new];
        __block int remaining = acquired;
        for (int i = 0; i < acquired; i++) {
            [resources onClose:@(i).stringValue action:^OSStatus{
                --remaining;
                assert(i == remaining);
                return i == 2 ? -42 : noErr;
            }];
        }
        NSString *result = [resources close];
        assert(!remaining && [result containsString:@"-42"] == (acquired >= 3));
        assert(![resources close]);
    }
}

static void testInvalidInput(void) {
    AVAudioFormat *format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:48000 channels:2];
    MCTapPipe *pipe = [[MCTapPipe alloc] initWithFormat:format queue:dispatch_get_main_queue() event:^{}];
    AudioDeviceIOBlock write = [pipe ioBlock];
    AudioBufferList bad = { .mNumberBuffers = 1, .mBuffers = {{1, 3, NULL}} };
    feedTap(write, &bad);
    assert([pipe inputError] == kAudioHardwareBadPropertySizeError);
    pipe = [[MCTapPipe alloc] initWithFormat:format queue:dispatch_get_main_queue() event:^{}];
    write = [pipe ioBlock];
    AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:128];
    buffer.frameLength = 128;
    for (int i = 0; i < 31; ++i) feedTap(write, buffer.audioBufferList);
    assert(!pipe.inputError);
    feedTap(write, buffer.audioBufferList);
    assert([pipe inputError] == kAudioHardwareNotReadyError);
    pipe = [[MCTapPipe alloc] initWithFormat:format queue:dispatch_get_main_queue() event:^{}];
    write = [pipe ioBlock];
    feedTap(write, buffer.audioBufferList);
    [pipe invalidate];
    [pipe invalidate];
    feedTap(write, &bad);
    assert(!pipe.inputError);
    assert([pipe drain:^BOOL(__unused AVAudioPCMBuffer *b) { abort(); }]);
}

static CMSampleBufferRef syntheticSample(AVAudioFormat *format, int frames) CF_RETURNS_RETAINED {
    AVAudioPCMBuffer *input = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:frames];
    input.frameLength = frames;
    for (int i = 0; i < frames; ++i) input.int16ChannelData[0][i] = (int16_t)(i % 15001 - 7500);
    CMSampleTimingInfo timing = {CMTimeMake(1, (int32_t)format.sampleRate), kCMTimeZero, kCMTimeInvalid};
    CMSampleBufferRef sample = NULL;
    assert(!CMSampleBufferCreate(NULL, NULL, false, NULL, NULL, format.formatDescription,
                                 frames, 1, &timing, 0, NULL, &sample));
    assert(!CMSampleBufferSetDataBufferFromAudioBufferList(sample, NULL, NULL, 0, input.audioBufferList));
    assert(!CMSampleBufferSetDataReady(sample));
    return sample;
}

static void testLargeSample(void) {
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                           sampleRate:16000 channels:1 interleaved:YES];
    MCPCMConverter *converter = [MCPCMConverter new];
    NSMutableArray<NSData *> *blocks = [NSMutableArray array];
    // 跨越内部分片边界，同时核验复用缓冲后，早先交付的块仍独立。
    for (NSNumber *size in @[@32123, @1477]) {
        CMSampleBufferRef sample = syntheticSample(format, size.intValue);
        assert([converter appendSample:sample emit:^(NSData *block) { [blocks addObject:block]; }]);
        CFRelease(sample);
    }
    assert(blocks.count == 21);
    int offset = 0;
    for (NSData *block in blocks) {
        assert(block.length == MCPCMBlockBytes);
        const int16_t *values = block.bytes;
        for (int i = 0; i < MCPCMBlockFrames; i++, offset++) {
            int source = offset < 32123 ? offset : offset - 32123;
            assert(values[i] == source % 15001 - 7500);
        }
    }
}

// 预生成 10 ms、48 kHz 单声道样本。只计 60 秒输入的复制、转换及交付。
static int benchSample(void) {
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                           sampleRate:48000 channels:1 interleaved:YES];
    CMSampleBufferRef sample = syntheticSample(format, 480);
    MCPCMConverter *converter = [MCPCMConverter new];
    __block NSUInteger bytes = 0;
    void (^emit)(NSData *) = ^(NSData *block) { bytes += block.length; };
    for (int i = 0; i < 100; i++) assert([converter appendSample:sample emit:emit]);
    bytes = 0;
    uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    for (int i = 0; i < 6000; i++) {
        @autoreleasepool { assert([converter appendSample:sample emit:emit]); }
    }
    uint64_t elapsed = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - start;
    CFRelease(sample);
    assert(bytes == 600 * MCPCMBlockBytes);
    printf("%.6f\n", elapsed / 1e6);
    return 0;
}

// Read synthetic mono Float32/48k only. Exercise right-channel-only system input
// through the real tap ring, or pass microphone data through CMSampleBuffer.
static int replay(BOOL systemLane) {
    NSData *raw = [NSFileHandle.fileHandleWithStandardInput readDataToEndOfFile];
    if (!raw.length || raw.length % sizeof(float) || raw.length > 60*48000*sizeof(float)) return 2;
    AVAudioFormat *fmt = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:48000
                                                                      channels:systemLane ? 2 : 1];
    MCTapPipe *pipe = [[MCTapPipe alloc] initWithFormat:fmt queue:dispatch_get_main_queue() event:^{}];
    AudioDeviceIOBlock push = pipe.ioBlock;
    MCPCMConverter *converter = [MCPCMConverter new];
    NSMutableData *result = [NSMutableData data];
    void (^emit)(NSData *) = ^(NSData *block) {
        assert(block.length == 3200);
        [result appendData:block];
    };
    const float *samples = raw.bytes;
    const NSUInteger count = raw.length / sizeof(float);
    NSUInteger offset = 0;
    while (offset < count) {
        @autoreleasepool {
            AVAudioFrameCount n = (AVAudioFrameCount)MIN(512, count-offset);
            AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:fmt frameCapacity:n];
            buffer.frameLength = n;
            if (systemLane) memset(buffer.floatChannelData[0], 0, n*sizeof(float));
            memcpy(buffer.floatChannelData[systemLane ? 1 : 0], samples+offset, n*sizeof(float));
            if (systemLane) {
                feedTap(push, buffer.audioBufferList);
                if (pipe.inputError || ![pipe drain:^BOOL(AVAudioPCMBuffer *b) {
                    return [converter appendPCM:b emit:emit];
                }]) return 3;
            } else {
                CMSampleBufferRef sample = NULL;
                CMSampleTimingInfo timing = {CMTimeMake(1,48000), CMTimeMake(offset,48000), kCMTimeInvalid};
                if (CMSampleBufferCreate(NULL,NULL,false,NULL,NULL,fmt.formatDescription,n,1,&timing,
                                         0,NULL,&sample) != noErr) return 4;
                BOOL ok = CMSampleBufferSetDataBufferFromAudioBufferList(sample,NULL,NULL,0,buffer.audioBufferList) == noErr
                    && CMSampleBufferSetDataReady(sample) == noErr && [converter appendSample:sample emit:emit];
                CFRelease(sample);
                if (!ok) return 5;
            }
            offset += n;
        }
    }
    if (!result.length) return 6;
    return [NSFileHandle.fileHandleWithStandardOutput writeData:result error:nil] ? 0 : 7;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc == 2 && !strcmp(argv[1],"--system")) return replay(YES);
        if (argc == 2 && !strcmp(argv[1],"--mic")) return replay(NO);
        if (argc == 2 && !strcmp(argv[1],"--bench-sample")) return benchSample();
        if (argc != 1) return 2;
        testTone(48000, NO, NO);
        testTone(44100, YES, NO);
        testTone(16000, NO, NO);
        testTone(8000, YES, NO);
        testTone(48000, NO, YES);
        testTone(16000, YES, YES);
        testResources();
        testLargeSample();
        testInvalidInput();
        testRoutes(kAudioDevicePermissionsError, YES, NO, 0, 0);
        testRoutes(kAudioHardwareIllegalOperationError, YES, NO, 0, 0);
        testRoutes(-12345, YES, NO, 0, 0);
        testRoutes(kAudioHardwareUnsupportedOperationError, NO, NO, 1, 0);
        testRoutes(kAudioHardwareUnsupportedOperationError, YES, NO, 1, 1);
        testRoutes(kAudioHardwareUnsupportedOperationError, YES, YES, 0, 0);
        testIndependent(YES);
        testIndependent(NO);
        testInterrupted(YES);
        testInterrupted(NO);
        testRestart();
        testStop(NO, NO);
        testStop(NO, YES);
        testStop(YES, NO);
        testStop(YES, YES);
        puts("audio tests passed");
    }
    return 0;
}
