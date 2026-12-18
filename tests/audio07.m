// F08。与 CueHost.m、CueHotkey.m、MCAudio.m 链接。只走合成输入和内存写入。
#import "../native/CueHost.h"
#import <AVFoundation/AVFoundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <assert.h>

@interface MCTapPipe : NSObject
- (AudioDeviceIOBlock)ioBlock;
@end

@interface MCAudioCapture : NSObject
@property (strong) dispatch_queue_t queue;
- (void)prepareTapFormat:(AVAudioFormat *)format;
- (void)drainTap;
- (void)captureOutput:(id)output didOutputSampleBuffer:(CMSampleBufferRef)sample fromConnection:(id)connection;
- (void)stream:(id)stream didOutputSampleBuffer:(CMSampleBufferRef)sample ofType:(SCStreamOutputType)type;
@end

// 不创建 AVCaptureSession 或 SCStream。测试时用带偏移量的 Core Media 时基，
// 让直接复制 PTS 的错误也能复现。CMSyncConvertTime 同时支持 clock 与 timebase。
@interface SampleSource : NSObject
@property (nonatomic) CMClockOrTimebaseRef synchronizationClock;
@end
@implementation SampleSource
- (BOOL)isRunning { return NO; }
- (void)stopRunning {}
- (BOOL)removeStreamOutput:(id)output type:(NSInteger)type error:(NSError **)error {
    (void)output; (void)type; (void)error;
    return YES;
}
- (void)stopCaptureWithCompletionHandler:(void (^)(NSError *))handler { handler(nil); }
@end

@interface ClockCapture : MCAudioCapture
@property AVAudioFormat *format;
@property SampleSource *source;
@property BOOL legacy;
@end
@implementation ClockCapture
- (AVAuthorizationStatus)microphoneAuthorization { return AVAuthorizationStatusAuthorized; }
- (BOOL)openMicrophone { [self setValue:self.source forKey:@"mic"]; return YES; }
- (OSStatus)openTap {
    if (self.legacy) [self setValue:self.source forKey:@"stream"];
    else [self prepareTapFormat:self.format];
    return noErr;
}
@end

@interface ClockAudio : MCAudio
@property ClockCapture *session;
@end
@implementation ClockAudio
- (MCAudioCapture *)newCapture { return self.session; }
@end

@interface ClockHost : CueHost
@property ClockAudio *audio;
@property NSMutableArray<NSNumber *> *ends;
@property NSMutableIndexSet *unverified;
@end
@implementation ClockHost
- (MCAudio *)newCapture { return self.audio; }
- (void)display:(__unused NSDictionary *)event {}
// 保留 CueHost.send 的序列化、时间回退和异步 writer，只读取时间。
- (BOOL)writeData:(NSData *)data error:(NSError **)error {
    NSDictionary *packet = [NSJSONSerialization JSONObjectWithData:data options:0 error:error];
    assert([packet[@"cmd"] isEqual:@"pcm"] && [packet[@"channel"] isEqual:self.source]);
    assert([packet[@"sid"] isEqual:self.listen]);
    if ([packet[@"clockReliable"] isEqual:@NO]) [self.unverified addIndex:self.ends.count];
    [self.ends addObject:packet[@"receivedAt"]];
    return YES;
}
@end

static void push(ClockCapture *capture, CMTimebaseRef clock, double at, int ms) {
    CMTime start = CMTimeMakeWithSeconds(at, NSEC_PER_SEC);
    AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:capture.format
                                      frameCapacity:lrint(capture.format.sampleRate * ms / 1000.)];
    buffer.frameLength = buffer.frameCapacity;
    memset(buffer.int16ChannelData[0], 0, buffer.frameLength * sizeof(int16_t));
    MCTapPipe *pipe = [capture valueForKey:@"pipe"];
    if (pipe) {
        AudioTimeStamp now = { .mHostTime = mach_absolute_time(), .mFlags = kAudioTimeStampHostTimeValid };
        AudioTimeStamp stamp = { .mHostTime = CMClockConvertHostTimeToSystemUnits(start),
                                 .mFlags = clock ? kAudioTimeStampHostTimeValid : 0 };
        AudioBufferList output = {0};
        pipe.ioBlock(&now, buffer.audioBufferList, &stamp, &output, &now);
        return;
    }
    capture.source.synchronizationClock = clock;
    if (clock) start = CMSyncConvertTime(start, CMClockGetHostTimeClock(), clock);
    CMSampleTimingInfo timing = {CMTimeMake(1, (int)buffer.format.sampleRate), start, kCMTimeInvalid};
    CMSampleBufferRef sample = NULL;
    assert(!CMSampleBufferCreate(NULL, NULL, false, NULL, NULL, buffer.format.formatDescription,
                                 buffer.frameLength, 1, &timing, 0, NULL, &sample));
    assert(!CMSampleBufferSetDataBufferFromAudioBufferList(sample, NULL, NULL, 0, buffer.audioBufferList));
    assert(!CMSampleBufferSetDataReady(sample));
    if (capture.legacy)
        [capture stream:capture.source didOutputSampleBuffer:sample ofType:SCStreamOutputTypeAudio];
    else
        [capture captureOutput:nil didOutputSampleBuffer:sample fromConnection:nil];
    CFRelease(sample);
}

static void replay(NSString *path, int rate) {
    ClockCapture *capture = [ClockCapture new];
    capture.legacy = [path isEqual:@"sck"];
    capture.source = [SampleSource new];
    CMTimebaseRef clock;
    assert(!CMTimebaseCreateWithSourceClock(NULL, CMClockGetHostTimeClock(), &clock));
    assert(!CMTimebaseSetRateAndAnchorTime(clock, 1, CMTimeMake(1, 1), CMTimeMake(3, 1)));
    capture.format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                    sampleRate:rate channels:1 interleaved:YES];
    ClockHost *host = [ClockHost new];
    host.audio = [ClockAudio new];
    host.audio.session = capture;
    host.writer = dispatch_queue_create("test.pcm.writer", DISPATCH_QUEUE_SERIAL);
    host.pcmSlots = dispatch_semaphore_create(8);
    host.input = (id)host;
    host.ends = [NSMutableArray array];
    host.unverified = [NSMutableIndexSet indexSet];
    host.asrReady = YES;
    host.listen = @1;
    host.source = [path isEqual:@"mic"] ? @"mic" : @"system";
    [host capture:host.source];
    // 首包的两个整块分别在按键前、按键后结束，排队后才处理。其余跨包拼接。
    // 主队列不泵事件，Tap 多个环形槽一次排空，不能拿最新槽的时刻替代每一槽。
    double base = NSProcessInfo.processInfo.systemUptime - 1.;
    double pressed = base + .15;
    dispatch_sync(capture.queue, ^{
        push(capture, clock, base, 220);
        push(capture, clock, base+.22, 60);
        push(capture, clock, base+.28, 40);
        // 缺同步钟或无效 hostTime 标志。第四块混有无时钟的样本，第五块恢复。
        push(capture, NULL, base+.32, 40);
        push(capture, clock, base+.36, 160);
        // 转换器可能在下一包才吐出上个输入包的余量，不能把该延迟计入时间。
        push(capture, clock, base+.52, 40);
        // 未来时间降级。后到的旧时刻不能把当前声道的时间倒推。
        push(capture, clock, base+100, 100);
        push(capture, clock, base+.42, 100);
        [capture drainTap];
    });
    dispatch_sync(host.writer, ^{});
    assert(host.ends.count == 7);
    double first = host.ends[0].doubleValue, second = host.ends[1].doubleValue;
    printf("%s %dHz capture_error_ms=%.3f,%.3f before_press=%d,%d\n", path.UTF8String,
           rate, 1000*(first-base-.1), 1000*(second-base-.2), first <= pressed, second <= pressed);
    assert(first <= pressed && second > pressed);
    for (NSUInteger i = 0; i < host.ends.count; ++i) {
        double end = host.ends[i].doubleValue;
        assert(isfinite(end) && end > 0 && end <= NSProcessInfo.processInfo.systemUptime);
        if (i) assert(end >= host.ends[i-1].doubleValue);
        if (i < 5) assert(fabs(end - (base + .1*(i+1))) < 1e-6);
        assert([host.unverified containsIndex:i] == (i == 3 || i >= 5));
    }
    assert(!host.audio.pcmTime.end);
    host.input = nil;
    [host.audio stop];
    dispatch_sync(capture.queue, ^{});
    CFRelease(clock);
}

int main(void) {
    @autoreleasepool {
        for (NSString *path in @[@"tap", @"mic", @"sck"]) {
            replay(path, 16000);
            replay(path, 44100);
            replay(path, 48000);
        }
        return 0;
    }
}
