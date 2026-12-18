// A01。合成带 PTS 的输入包，经过正式 AVAudioConverter 和 100 ms 拼块。
/* 在仓库根目录单独运行
   out=$(mktemp -d)
   xcrun clang -O2 -fobjc-arc -fmodules -mmacosx-version-min=15.0 tests/audio08.m native/MCAudio.m \
     -framework Cocoa -framework AVFoundation -framework ScreenCaptureKit -framework CoreMedia \
     -framework CoreAudio -framework CoreGraphics -o "$out/a01" && "$out/a01"
*/
#import "../native/MCAudio.h"
#import <AVFoundation/AVFoundation.h>
#import <assert.h>

@interface MCPCMConverter : NSObject
@property (nonatomic, readonly) MCPCMTime blockTime;
- (BOOL)appendSample:(CMSampleBufferRef)sample clock:(CMClockRef)clock emit:(void (^)(NSData *))emit;
@end

static void push(MCPCMConverter *converter, AVAudioFormat *format, double at, int ms, int16_t marker,
                 void (^emit)(NSData *)) {
    int rate = (int)format.sampleRate, frames = rate * ms / 1000;
    AVAudioPCMBuffer *input = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:frames];
    input.frameLength = frames;
    for (int i = 0; i < frames; ++i) input.int16ChannelData[0][i] = marker;
    CMSampleTimingInfo timing = {CMTimeMake(1, rate), CMTimeMakeWithSeconds(at, NSEC_PER_SEC), kCMTimeInvalid};
    CMSampleBufferRef sample = NULL;
    assert(!CMSampleBufferCreate(NULL, NULL, false, NULL, NULL, format.formatDescription,
                                 frames, 1, &timing, 0, NULL, &sample));
    assert(!CMSampleBufferSetDataBufferFromAudioBufferList(sample, NULL, NULL, 0, input.audioBufferList));
    assert(!CMSampleBufferSetDataReady(sample));
    assert([converter appendSample:sample clock:CMClockGetHostTimeClock() emit:emit]);
    CFRelease(sample);
}

static int replay(int rate, double jump, BOOL expectReliable) {
    MCPCMConverter *converter = [MCPCMConverter new];
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                           sampleRate:rate channels:1 interleaved:YES];
    __block int blocks = 0, oldFrames = 0;
    __block MCPCMTime first = {0}, next = {0};
    void (^emit)(NSData *) = ^(NSData *data) {
        assert(data.length == MCPCMBlockBytes);
        const int16_t *pcm = data.bytes;
        if (!blocks++) {
            first = converter.blockTime;
            for (int i = 0; i < MCPCMBlockFrames; ++i) oldFrames += pcm[i] > 0;
            assert(pcm[MCPCMBlockFrames / 2] > 0 && pcm[MCPCMBlockFrames - 1] < 0);
        } else {
            next = converter.blockTime;
            assert(pcm[MCPCMBlockFrames - 1] < 0);
        }
    };
    push(converter, format, 101., 80, 4000, emit);
    assert(blocks == 0);
    push(converter, format, 101.08 + jump, 20, -4000, emit);
    // 多送 20 ms 让重采样器排出缓存，核对混合块之后的干净整块能恢复。
    push(converter, format, 101.10 + jump, 120, -4000, emit);
    // 转采样时滤波边缘可略有变化，16 kHz 直通则精确检查 80 ms。
    BOOL pass = blocks == 2 && (rate != MCPCMRate || oldFrames == 1280)
        && first.reliable == expectReliable && fabs(first.end - (101.1 + jump)) < 1e-6
        && next.reliable && fabs(next.end - (101.2 + jump)) < 1e-6;
    printf("%s rate=%d jump_ms=%+.3f old_frames=%d/1600 first_start=%.6f join=101.270 "
           "reliable=%d expected=%d next_reliable=%d\n", pass ? "PASS" : "FAIL", rate,
           jump * 1000, oldFrames, first.end - .1, first.reliable, expectReliable, next.reliable);
    return !pass;
}

// 即使上包恰好填满一块，重采样滤波器仍可能持有旧信号。断点后只送零。
static int alignedBreak(int rate) {
    MCPCMConverter *converter = [MCPCMConverter new];
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                           sampleRate:rate channels:1 interleaved:YES];
    __block int blocks = 0, leaked = 0;
    void (^emit)(NSData *) = ^(NSData *data) {
        assert(data.length == MCPCMBlockBytes);
        const int16_t *pcm = data.bytes;
        if (!blocks++) {
            assert(converter.blockTime.reliable && pcm[MCPCMBlockFrames - 1] > 0);
            return;
        }
        if (converter.blockTime.reliable) {
            for (int i = 0; i < MCPCMBlockFrames; ++i) leaked += abs(pcm[i]) > 1;
        }
    };
    push(converter, format, 101., 100, 4000, emit);
    push(converter, format, 101.5, 220, 0, emit);
    BOOL pass = blocks == 3 && converter.blockTime.reliable && !leaked;
    printf("%s rate=%d aligned_break trusted_old_samples=%d\n", pass ? "PASS" : "FAIL", rate, leaked);
    return !pass;
}

// 单次只偏移 0.5 ms。交替抖动仍在容差内，同向累积不能把整块往后挪。
static int packetDrift(BOOL accumulates) {
    MCPCMConverter *converter = [MCPCMConverter new];
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                           sampleRate:MCPCMRate channels:1 interleaved:YES];
    __block int blocks = 0;
    __block BOOL first = NO;
    void (^emit)(NSData *) = ^(NSData *data) {
        assert(data.length == MCPCMBlockBytes);
        if (!blocks++) first = converter.blockTime.reliable;
    };
    for (int i = 0; i < 10; ++i) {
        double offset = .0005 * (accumulates ? i : i % 2);
        push(converter, format, 101. + .01 * i + offset, 10, 4000, emit);
    }
    push(converter, format, 101.1 + (accumulates ? .0045 : .0005), 100, -4000, emit);
    BOOL pass = blocks == 2 && first == !accumulates && converter.blockTime.reliable;
    printf("%s cumulative_drift=%d first_reliable=%d next_reliable=%d\n",
           pass ? "PASS" : "FAIL", accumulates, first, converter.blockTime.reliable);
    return !pass;
}

int main(void) {
    @autoreleasepool {
        int failures = 0;
        for (NSNumber *rate in @[@16000, @44100, @48000]) {
            failures += replay(rate.intValue, 0, YES);
            failures += replay(rate.intValue, .400, NO);
            failures += replay(rate.intValue, -.400, NO);
            failures += replay(rate.intValue, .000015, YES);
            failures += replay(rate.intValue, -.000015, YES);
            failures += alignedBreak(rate.intValue);
        }
        failures += packetDrift(NO);
        failures += packetDrift(YES);
        printf("A01 failures=%d\n", failures);
        return failures != 0;
    }
}
