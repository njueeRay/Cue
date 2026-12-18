// 仅链接 MCAudio.m。设备、权限、SCK 均为替身，不启动应用或访问设备。
#import "../native/MCAudio.h"
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <assert.h>
#import <sys/resource.h>

@interface MCTapPipe : NSObject
- (instancetype)initWithFormat:(AVAudioFormat *)format queue:(dispatch_queue_t)queue event:(dispatch_block_t)event;
- (AudioDeviceIOBlock)ioBlock;
- (OSStatus)inputError;
- (BOOL)drain:(BOOL (^)(AVAudioPCMBuffer *))consume;
- (void)invalidate;
@end

@interface MCPCMConverter : NSObject
- (BOOL)appendPCM:(AVAudioPCMBuffer *)input emit:(void (^)(NSData *))emit;
- (BOOL)appendSample:(CMSampleBufferRef)sample emit:(void (^)(NSData *))emit;
@end

@interface MCAudioCapture : NSObject
@property (weak) MCAudio *owner;
@property (strong) dispatch_queue_t queue;
@property (copy) void (^status)(NSString *, NSString *);
- (void)prepareTapFormat:(AVAudioFormat *)format;
- (void)drainTap;
- (void)process:(CMSampleBufferRef)sample converter:(MCPCMConverter *)converter channel:(NSString *)channel;
- (void)startAttachedStream:(id)stream;
- (void)stream:(id)stream didStopWithError:(NSError *)error;
@end

static AVAudioFormat *mono(void) {
    return [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16 sampleRate:16000
                                             channels:1 interleaved:YES];
}

static AVAudioPCMBuffer *block(AVAudioFormat *format) {
    AVAudioPCMBuffer *b = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:MCPCMBlockFrames];
    b.frameLength = MCPCMBlockFrames;
    memset(b.int16ChannelData[0], 0, MCPCMBlockBytes);
    return b;
}

static CMSampleBufferRef sampleOf(AVAudioPCMBuffer *b) CF_RETURNS_RETAINED {
    CMSampleBufferRef sample = NULL;
    CMSampleTimingInfo timing = {CMTimeMake(1, 16000), kCMTimeZero, kCMTimeInvalid};
    assert(!CMSampleBufferCreate(NULL, NULL, false, NULL, NULL, b.format.formatDescription,
                                 b.frameLength, 1, &timing, 0, NULL, &sample));
    assert(!CMSampleBufferSetDataBufferFromAudioBufferList(sample, NULL, NULL, 0, b.audioBufferList));
    assert(!CMSampleBufferSetDataReady(sample));
    return sample;
}

@interface SyntheticCapture : MCAudioCapture
@end
@implementation SyntheticCapture
- (AVAuthorizationStatus)microphoneAuthorization { return AVAuthorizationStatusAuthorized; }
- (BOOL)openMicrophone { return YES; }
- (OSStatus)openTap { [self prepareTapFormat:mono()]; return noErr; }
@end

@interface SyntheticAudio : MCAudio
@property (strong) SyntheticCapture *session;
@property (strong) NSMutableArray<NSString *> *events;
@property int count;
- (void)begin:(NSString *)lane;
- (void)pump;
@end
@implementation SyntheticAudio
- (MCAudioCapture *)newCapture { self.session = [SyntheticCapture new]; return self.session; }
- (void)pump {
    dispatch_sync(self.session.queue, ^{});
    [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:.015]];
}
- (void)begin:(NSString *)lane {
    self.events = [NSMutableArray array];
    __weak typeof(self) weak = self;
    [self startWithSource:lane pcm:^(NSString *ch, NSData *data) {
        assert([lane isEqual:ch] && data.length == MCPCMBlockBytes);
        // system 每包带序号，mic 只有零值。
        int n = weak.count;
        assert(((const int16_t *)data.bytes)[0] == ([lane isEqual:@"system"] ? n + 1 : 0));
        weak.count = n + 1;
    } status:^(NSString *state, NSString *message) {
        assert(NSThread.isMainThread && message.length);
        [weak.events addObject:state];
    }];
    [self pump];
    assert([self.events isEqual:@[@"running"]]);
}
@end

static int checkPrefix(BOOL overflow) {
    SyntheticAudio *audio = [SyntheticAudio new];
    [audio begin:@"system"];
    MCTapPipe *pipe = [audio.session valueForKey:@"pipe"];
    AudioDeviceIOBlock push = pipe.ioBlock;
    AVAudioPCMBuffer *b = block(mono());
    int accepted = overflow ? 31 : 5;
    dispatch_sync(audio.session.queue, ^{
        AudioTimeStamp ts = {0};
        AudioBufferList output = {0};
        for (int i = 1; i <= accepted; ++i) {
            b.int16ChannelData[0][0] = i;
            push(&ts, b.audioBufferList, &ts, &output, &ts);
            assert(!pipe.inputError);
        }
        AudioBufferList invalid = {.mNumberBuffers = 1, .mBuffers = {{1, 3, NULL}}};
        push(&ts, overflow ? b.audioBufferList : &invalid, &ts, &output, &ts);
        assert(pipe.inputError == (overflow ? kAudioHardwareNotReadyError : kAudioHardwareBadPropertySizeError));
        [audio.session drainTap];
        push(&ts, b.audioBufferList, &ts, &output, &ts);
    });
    [audio stop];
    [audio pump];
    printf("tap_%s accepted=%d emitted=%d terminal=%s\n", overflow ? "overflow" : "bad_layout",
           accepted, audio.count, audio.events.lastObject.UTF8String);
    return audio.count != accepted || ![audio.events isEqual:@[@"running", @"error"]];
}

@interface SyntheticStream : NSObject
@property (copy) void (^started)(NSError *);
@property int stops, removals;
@end
@implementation SyntheticStream
- (void)startCaptureWithCompletionHandler:(void (^)(NSError *))completion { self.started = completion; }
- (void)stopCaptureWithCompletionHandler:(void (^)(NSError *))completion {
    self.stops++;
    completion([NSError errorWithDomain:@"already stopped" code:-1 userInfo:nil]);
}
- (BOOL)removeStreamOutput:(id)output type:(NSInteger)type error:(NSError **)error {
    (void)output; (void)type; (void)error;
    self.removals++;
    return YES;
}
@end

static int checkStopWhileStarting(void) {
    SyntheticAudio *audio = [SyntheticAudio new];
    SyntheticCapture *capture = [SyntheticCapture new];
    audio.session = capture;
    capture.owner = audio;
    capture.queue = dispatch_queue_create("test.sck.stop", DISPATCH_QUEUE_SERIAL);
    [audio setValue:capture forKey:@"current"];
    NSMutableArray<NSString *> *events = [NSMutableArray array];
    capture.status = ^(NSString *state, __unused NSString *message) { [events addObject:state]; };
    SyntheticStream *stream = [SyntheticStream new];
    dispatch_sync(capture.queue, ^{ [capture startAttachedStream:stream]; });
    [audio stop];
    [audio stop];
    NSError *userStop = [NSError errorWithDomain:SCStreamErrorDomain code:SCStreamErrorUserStopped userInfo:nil];
    [capture stream:stream didStopWithError:userStop];
    [audio pump];
    NSUInteger terminalBeforeLateStart = events.count;
    stream.started(nil);
    stream.started = nil;
    [audio pump];
    [audio pump];
    printf("sck_stop_while_starting early_terminal=%lu redundant_stop=%d detached=%d final=%s\n",
           (unsigned long)terminalBeforeLateStart, stream.stops, stream.removals, events.lastObject.UTF8String);
    return terminalBeforeLateStart != 1 || stream.stops || stream.removals != 1 || ![events isEqual:@[@"ended"]];
}

static int checkSilentVsStalled(void) {
    SyntheticAudio *silent = [SyntheticAudio new], *stalled = [SyntheticAudio new];
    [silent begin:@"mic"];
    [stalled begin:@"mic"];
    CMSampleBufferRef sample = sampleOf(block(mono()));
    for (int i = 0; i < 90; ++i) {
        dispatch_sync(silent.session.queue, ^{
            [silent.session process:sample converter:[silent.session valueForKey:@"micPCM"] channel:@"mic"];
        });
        [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:.1]];
    }
    CFRelease(sample);
    printf("mic_stall state=%s silent_state=%s silent_blocks=%d\n",
           stalled.events.lastObject.UTF8String, silent.events.lastObject.UTF8String, silent.count);
    int failed = ![stalled.events isEqual:@[@"running", @"error"]] || ![silent.events isEqual:@[@"running"]];
    [silent stop];
    [stalled stop];
    [silent pump];
    [stalled pump];
    return failed || silent.count != 90 || ![silent.events isEqual:@[@"running", @"ended"]] || stalled.events.count != 2;
}

// 信号量仅用于测试驱动限速。不在 IOBlock 内等待，保留真实的串行消费和事件合并。
static void concurrentTap(void) {
    enum { packets = 50000 };
    dispatch_semaphore_t credit = dispatch_semaphore_create(24);
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_queue_t queue = dispatch_queue_create("test.tap.consumer", DISPATCH_QUEUE_SERIAL);
    __block __weak MCTapPipe *weakTap;
    __block int consumed = 0;
    AVAudioFormat *format = mono();
    MCTapPipe *pipe = [[MCTapPipe alloc] initWithFormat:format queue:queue event:^{
        assert([weakTap drain:^BOOL(AVAudioPCMBuffer *buf) {
            assert(buf.frameLength == (unsigned)(64 + consumed % 512));
            int tag = consumed % 30000 + 1;
            assert(buf.int16ChannelData[0][0] == tag);
            assert(buf.int16ChannelData[0][buf.frameLength-1] == -tag);
            dispatch_semaphore_signal(credit);
            if (++consumed == packets) dispatch_semaphore_signal(done);
            return YES;
        }]);
    }];
    weakTap = pipe;
    AudioDeviceIOBlock push = pipe.ioBlock;
    AVAudioPCMBuffer *src = block(format);
    AudioTimeStamp ts = {0};
    AudioBufferList output = {0};
    for (int i = 0; i < packets; ++i) {
        assert(!dispatch_semaphore_wait(credit, dispatch_time(DISPATCH_TIME_NOW, 3*NSEC_PER_SEC)));
        src.frameLength = 64 + i % 512;
        int tag = i % 30000 + 1;
        src.int16ChannelData[0][0] = tag;
        src.int16ChannelData[0][src.frameLength-1] = -tag;
        push(&ts, src.audioBufferList, &ts, &output, &ts);
        assert(!pipe.inputError);
    }
    assert(!dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 3*NSEC_PER_SEC)));
    dispatch_sync(queue, ^{ [pipe invalidate]; });
    assert(consumed == packets);
    printf("tap_concurrent sent=%d consumed=%d fault=%d\n", packets, consumed, (int)pipe.inputError);
}

// 每批复用输入并覆盖源缓冲，逐块检查复制、顺序、双路隔离和环形队列回绕。
static int longRun(void) {
    AVAudioFormat *format = mono();
    MCTapPipe *tap = [[MCTapPipe alloc] initWithFormat:format queue:dispatch_get_main_queue() event:^{}];
    MCPCMConverter *mic = [MCPCMConverter new], *system = [MCPCMConverter new];
    AVAudioPCMBuffer *src = block(format);
    CMSampleBufferRef silent = sampleOf(src);
    AudioDeviceIOBlock push = tap.ioBlock;
    AudioTimeStamp ts = {0};
    AudioBufferList output = {0};
    __block int micCount = 0, systemCount = 0;
    struct rusage usage;
    for (int batch = 0; batch < 14400; ++batch) {
        @autoreleasepool {
            for (int j = 0; j < 10; ++j) {
                int i = batch * 10 + j;
                src.int16ChannelData[0][0] = i % 30000 + 1;
                push(&ts, src.audioBufferList, &ts, &output, &ts);
                assert([mic appendSample:silent emit:^(NSData *data) {
                    assert(data.length == MCPCMBlockBytes && ((const int16_t *)data.bytes)[0] == 0);
                    micCount++;
                }]);
            }
            assert(!tap.inputError);
            assert([tap drain:^BOOL(AVAudioPCMBuffer *buf) {
                return [system appendPCM:buf emit:^(NSData *data) {
                    assert(data.length == MCPCMBlockBytes);
                    assert(((const int16_t *)data.bytes)[0] == systemCount % 30000 + 1);
                    systemCount++;
                }];
            }]);
        }
        if ((batch+1) % 3600 == 0) {
            assert(!getrusage(RUSAGE_SELF, &usage));
            printf("native_hours=%d mic=%d system=%d peak_rss_bytes=%ld\n",
                   (batch+1)/3600, micCount, systemCount, usage.ru_maxrss);
        }
    }
    CFRelease(silent);
    [tap invalidate];
    return micCount != 144000 || systemCount != 144000;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc == 2 && !strcmp(argv[1], "--long")) return longRun();
        concurrentTap();
        int failures = checkPrefix(YES);
        failures += checkPrefix(NO);
        failures += checkStopWhileStarting();
        failures += checkSilentVsStalled();
        printf("native_fault_failures=%d\n", failures);
        return failures != 0;
    }
}
