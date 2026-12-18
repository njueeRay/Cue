#import "MCAudio.h"
#import <AVFoundation/AVFoundation.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <CoreAudio/CATapDescription.h>
#import <CoreGraphics/CoreGraphics.h>
#import <stdatomic.h>
#import <unistd.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <AppKit/NSRunningApplication.h>
#import <libproc.h>

typedef void (^MCPCMHandler)(NSString *, NSData *);
typedef void (^MCStatusHandler)(NSString *, NSString *);

// Tap 始终保留一个空槽以区分满和空。溢出按原策略报错，不阻塞实时线程。
enum {
    MCSlotCount = 32, MCMaxFrames = 16384,
    MCSystemChannels = 2, MCLegacyRate = 48000, MCInputWatchSeconds = 8
};

// 本机 TencentMeeting.app 的 CFBundleIdentifier。只认运行中的主程序和同一包内的子进程。
// 不按前台应用、进程显示名或 com.tencent.* 猜测，也不把 PID 当作 AudioObjectID。
static NSArray<NSNumber *> *MCMeetingProcesses(void) {
    NSArray<NSRunningApplication *> *apps =
        [NSRunningApplication runningApplicationsWithBundleIdentifier:@"com.tencent.meeting"];
    if (!apps.count) return @[];
    AudioObjectPropertyAddress address = {kAudioHardwarePropertyProcessObjectList,
        kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &address, 0, NULL, &size) ||
        !size || size % sizeof(AudioObjectID)) return @[];
    NSMutableData *data = [NSMutableData dataWithLength:size];
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, 0, NULL, &size, data.mutableBytes) ||
        size > data.length) return @[];
    const AudioObjectID *objects = data.bytes;
    NSMutableArray<NSNumber *> *result = [NSMutableArray array];
    address.mSelector = kAudioProcessPropertyPID;
    for (NSUInteger i = 0; i < size / sizeof(AudioObjectID); i++) {
        pid_t pid = 0;
        UInt32 bytes = sizeof(pid);
        if (!objects[i] || AudioObjectGetPropertyData(objects[i], &address, 0, NULL, &bytes, &pid) ||
            bytes != sizeof(pid) || pid <= 0 || pid == getpid()) continue;
        char executable[PROC_PIDPATHINFO_MAXSIZE] = {0};
        if (proc_pidpath(pid, executable, sizeof(executable)) <= 0) continue;
        NSString *path = [[NSString stringWithUTF8String:executable] stringByResolvingSymlinksInPath];
        for (NSRunningApplication *app in apps) {
            NSString *root = app.bundleURL.URLByResolvingSymlinksInPath.path;
            if (!app.terminated && root.length && [path hasPrefix:[root stringByAppendingString:@"/Contents/"]]) {
                [result addObject:@(objects[i])];
                break;
            }
        }
    }
    return result;
}

// 每个会话、每个音源各持有一个转换器。任意长度的输入都只交给转换器一次。
@interface MCPCMConverter : NSObject
@property (nonatomic, readonly) MCPCMTime blockTime;
- (void)beginPacketAt:(CMTime)start duration:(NSTimeInterval)duration;
- (BOOL)appendPCM:(AVAudioPCMBuffer *)input emit:(void (^)(NSData *))emit;
- (BOOL)appendSample:(CMSampleBufferRef)sample emit:(void (^)(NSData *))emit;
- (BOOL)appendSample:(CMSampleBufferRef)sample clock:(CMClockRef)clock emit:(void (^)(NSData *))emit;
@end

@implementation MCPCMConverter {
    AVAudioConverter *_converter;
    AVAudioPCMBuffer *_input;
    AudioStreamBasicDescription _inputDescription;
    AVAudioPCMBuffer *_output;
    uint8_t _partial[MCPCMBlockBytes];
    NSUInteger _used;
    NSTimeInterval _packetEnd, _expectedEnd, _pendingSeconds, _unverifiedSeconds;
}

- (instancetype)init {
    if ((self = [super init])) {
        AVAudioFormat *format = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16
                                                               sampleRate:MCPCMRate channels:MCPCMChannels interleaved:YES];
        _output = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:MCPCMBlockFrames];
        if (!_output) return nil;
    }
    return self;
}

// 同一输入包可产生零到多个 100 ms 块。未交付时长还包括重采样器内部的
// 样本，不能只数 _partial。每包用首帧时钟重新对齐，保留真实停顿。
- (void)beginPacketAt:(CMTime)start duration:(NSTimeInterval)duration {
    NSTimeInterval now = NSProcessInfo.processInfo.systemUptime;
    NSTimeInterval first = CMTIME_IS_NUMERIC(start) && !start.epoch ? CMTimeGetSeconds(start) : 0;
    BOOL valid = first > 0 && first + duration <= now;
    // 与采集端的 1 ms 容差一致。既检查相邻包，也检查未交付块内的累计偏移。
    // 上包缺时钟时 _expectedEnd 为零，恢复时也要隔离滤波器中的旧采样。
    const double jitter = .001;
    if (valid && _packetEnd && (fabs(first - _packetEnd) > jitter ||
                                fabs(first - _expectedEnd) > jitter)) {
        [_converter reset];
        // 保留已转出的残帧供本地转写。只有拼入这些残帧的块降级，后续整块恢复。
        _pendingSeconds = (double)_used / (MCPCMRate * MCPCMChannels * sizeof(int16_t));
        _unverifiedSeconds = _pendingSeconds;
        _expectedEnd = 0;
    }
    _expectedEnd = valid ? (_expectedEnd ?: first) + duration : 0;
    _packetEnd = valid ? first + duration : now;
    _pendingSeconds += duration;
    if (!valid) _unverifiedSeconds = _pendingSeconds;
}

- (void)emitBlock:(NSData *)data emit:(void (^)(NSData *))emit {
    if (!_packetEnd) { emit(data); return; } // 兼容直接调用转换器的无时钟 PCM 回放
    if (_expectedEnd) _expectedEnd = _packetEnd; // 新块以当前包的真实时间为锚点
    const double block = (double)MCPCMBlockFrames / MCPCMRate;
    _pendingSeconds -= block;
    double end = _packetEnd - MAX(0., _pendingSeconds);
    // 部分样本仍留在转换器时，下一个包即使有时钟也不能证明整块可靠。
    BOOL reliable = _unverifiedSeconds < .5 / MCPCMRate && end > _blockTime.end;
    _unverifiedSeconds = MAX(0., _unverifiedSeconds - block);
    // 无时钟的包之后可能再次收到有效但迟到的采集时间。同一路不能回退。
    _blockTime = (MCPCMTime){MAX(_blockTime.end, end), reliable};
    emit(data);
}

- (BOOL)appendSample:(CMSampleBufferRef)sample emit:(void (^)(NSData *))emit {
    return [self appendSample:sample clock:NULL emit:emit];
}

- (BOOL)appendSample:(CMSampleBufferRef)sample clock:(CMClockRef)clock emit:(void (^)(NSData *))emit {
    if (!sample || !CMSampleBufferIsValid(sample) || !CMSampleBufferDataIsReady(sample)) return NO;
    CMItemCount count = CMSampleBufferGetNumSamples(sample);
    if (count == 0) return YES;
    CMFormatDescriptionRef desc = CMSampleBufferGetFormatDescription(sample);
    if (count < 0 || count > INT32_MAX || !desc ||
        CMFormatDescriptionGetMediaType(desc) != kCMMediaType_Audio) return NO;
    const AudioStreamBasicDescription *asbd = CMAudioFormatDescriptionGetStreamBasicDescription(desc);
    if (!asbd || asbd->mFormatID != kAudioFormatLinearPCM || !asbd->mChannelsPerFrame ||
        !isfinite(asbd->mSampleRate) || asbd->mSampleRate <= 0) return NO;
    // AVCaptureSession 和 SCStream 有各自的同步时钟。先将首帧 PTS 转到
    // 主机单调钟，不能直接当作 uptime。大包分块前只计一次总时长。
    CMTime pts = CMSampleBufferGetPresentationTimeStamp(sample);
    CMTime start = clock && CMTIME_IS_NUMERIC(pts)
        ? CMSyncConvertTime(pts, clock, CMClockGetHostTimeClock()) : kCMTimeInvalid;
    [self beginPacketAt:start duration:count / asbd->mSampleRate];
    // 仅当前串行队列使用，转换器返回 InputRanDry 后才能覆写输入。
    AVAudioFrameCount capacity = (AVAudioFrameCount)MIN(count, MCMaxFrames);
    if (!_input || _input.frameCapacity < capacity || memcmp(&_inputDescription, asbd, sizeof(*asbd))) {
        AVAudioFormat *format = [[AVAudioFormat alloc] initWithStreamDescription:asbd];
        if (!format) return NO;
        _input = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:capacity];
        if (!_input) return NO;
        _inputDescription = *asbd;
    }
    for (int32_t offset = 0; offset < count;) {
        int32_t frames = (int32_t)MIN(count - offset, MCMaxFrames);
        _input.frameLength = (AVAudioFrameCount)frames;
        if (CMSampleBufferCopyPCMDataIntoAudioBufferList(sample, offset, frames,
                                                        _input.mutableAudioBufferList) != noErr ||
            ![self appendPCM:_input emit:emit]) return NO;
        offset += frames;
    }
    return YES;
}

- (void)emitBytes:(const uint8_t *)bytes length:(NSUInteger)length emit:(void (^)(NSData *))emit {
    if (!length) return;
    if (!_used && length == MCPCMBlockBytes) {
        [self emitBlock:[NSData dataWithBytes:bytes length:length] emit:emit];
        return;
    }
    NSUInteger take = MIN(length, MCPCMBlockBytes - _used);
    memcpy(_partial + _used, bytes, take);
    _used += take;
    if (_used == MCPCMBlockBytes) {
        NSData *block = [NSData dataWithBytes:_partial length:MCPCMBlockBytes];
        _used = length - take;
        if (_used) memcpy(_partial, bytes + take, _used);
        [self emitBlock:block emit:emit];
    }
}

- (BOOL)appendPCM:(AVAudioPCMBuffer *)input emit:(void (^)(NSData *))emit {
    if (!input.frameLength) return NO;
    AVAudioFormat *format = input.format;
    if (![_converter.inputFormat isEqual:format]) {
        _converter = [[AVAudioConverter alloc] initFromFormat:format toFormat:_output.format];
        if (!_converter) return NO;
        _converter.downmix = YES;
        _converter.primeMethod = AVAudioConverterPrimeMethod_None;
    }
    __block BOOL supplied = NO;
    AVAudioConverterInputBlock feed = ^AVAudioBuffer *(__unused AVAudioPacketCount packets,
                                                       AVAudioConverterInputStatus *status) {
        if (supplied) {
            *status = AVAudioConverterInputStatus_NoDataNow;
            return nil;
        }
        supplied = YES;
        *status = AVAudioConverterInputStatus_HaveData;
        return input;
    };
    for (;;) {
        _output.frameLength = 0;
        AVAudioConverterOutputStatus result = [_converter convertToBuffer:_output error:nil
                                                       withInputFromBlock:feed];
        if (result == AVAudioConverterOutputStatus_Error) return NO;
        // InputRanDry 也可能携带部分输出。macOS 的原生 Int16 为小端。
        const AudioBuffer *buffer = &_output.audioBufferList->mBuffers[0];
        if (buffer->mDataByteSize > MCPCMBlockBytes || (buffer->mDataByteSize && !buffer->mData)) return NO;
        [self emitBytes:buffer->mData length:buffer->mDataByteSize emit:emit];
        if (result == AVAudioConverterOutputStatus_InputRanDry) return supplied;
        if (result != AVAudioConverterOutputStatus_HaveData || !_output.frameLength) return NO;
    }
}
@end

@class MCAudioCapture;
@interface MCAudio ()
@property (nonatomic, strong) MCAudioCapture *current; // 在 @synchronized(owner) 内读写
@property (nonatomic, readwrite) MCPCMTime pcmTime;
@end

static NSString *const MCMicHelp =
    @"请在「系统设置 → 隐私与安全性 → 麦克风」中允许本应用，然后重新打开应用。";
static NSString *const MCSystemHelp =
    @"请检查原有 SCK 授权和显示器状态，或使用「仅系统音频录制」重新启动采集。";

static NSString *MCError(NSString *step, NSError *error) {
    if (!error) return [step stringByAppendingString:@"失败，请检查设备及相应权限。"];
    return [NSString stringWithFormat:@"%@失败（%@ %ld）%@", step, error.domain, (long)error.code,
            error.localizedDescription];
}

// 实时回调只向预分配的单生产者、单消费者队列复制，不能同步等待执行 stop 的会话队列。
@interface MCTapPipe : NSObject {
@public
    dispatch_source_t ready;
    AudioBufferList *slots[MCSlotCount];
    UInt32 lengths[MCSlotCount], bytesPerFrame;
    UInt64 inputTimes[MCSlotCount];
    atomic_uint head, tail;
    atomic_int fault;
    atomic_bool closed;
}
- (instancetype)initWithFormat:(AVAudioFormat *)format queue:(dispatch_queue_t)queue
                         event:(dispatch_block_t)event;
- (AudioDeviceIOBlock)ioBlock;
- (CMTime)inputTime;
- (OSStatus)inputError;
- (void)invalidate;
- (BOOL)drain:(BOOL (^)(AVAudioPCMBuffer *))consume;
@end

@implementation MCTapPipe {
    AVAudioPCMBuffer *_storage[MCSlotCount];
}
- (instancetype)initWithFormat:(AVAudioFormat *)format queue:(dispatch_queue_t)queue
                         event:(dispatch_block_t)event {
    if ((self = [super init])) {
        bytesPerFrame = format.streamDescription->mBytesPerFrame;
        if (!bytesPerFrame) return nil;
        for (unsigned i = 0; i < MCSlotCount; ++i) {
            _storage[i] = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:MCMaxFrames];
            if (!_storage[i]) return nil;
            slots[i] = _storage[i].mutableAudioBufferList;
        }
        ready = dispatch_source_create(DISPATCH_SOURCE_TYPE_DATA_ADD, 0, 0, queue);
        dispatch_source_set_event_handler(ready, event);
        dispatch_resume(ready);
    }
    return self;
}

- (OSStatus)inputError {
    return atomic_load(&fault);
}

- (void)invalidate {
    if (!atomic_exchange(&closed, true) && ready) dispatch_source_cancel(ready);
}

- (void)dealloc { [self invalidate]; }

- (AudioDeviceIOBlock)ioBlock {
    return ^(const AudioTimeStamp *now, const AudioBufferList *input, const AudioTimeStamp *time,
             AudioBufferList *output, const AudioTimeStamp *future) {
        (void)now; (void)output; (void)future;
        if (atomic_load(&self->closed) || atomic_load(&self->fault) || !input || !input->mNumberBuffers) return;
        unsigned index = atomic_load(&self->head);
        unsigned next = (index + 1) % MCSlotCount;
        AudioBufferList *dest = self->slots[index];
        UInt32 bytes = input->mBuffers[0].mDataByteSize;
        if (!bytes) return;
        if (next == atomic_load(&self->tail)) {
            atomic_store(&self->fault, kAudioHardwareNotReadyError);
        } else if (input->mNumberBuffers != dest->mNumberBuffers ||
                   bytes % self->bytesPerFrame || bytes / self->bytesPerFrame > MCMaxFrames) {
            atomic_store(&self->fault, kAudioHardwareBadPropertySizeError);
        } else {
            for (UInt32 i = 0; i < input->mNumberBuffers; ++i) {
                const AudioBuffer *src = &input->mBuffers[i];
                if (!src->mData || src->mDataByteSize != bytes ||
                    src->mNumberChannels != dest->mBuffers[i].mNumberChannels) {
                    atomic_store(&self->fault, kAudioDeviceUnsupportedFormatError);
                    break;
                }
                memcpy(dest->mBuffers[i].mData, src->mData, bytes);
            }
            if (!atomic_load(&self->fault)) {
                self->lengths[index] = bytes / self->bytesPerFrame;
                // inInputTime 是首帧时间。与样本一同发布，实时线程不做时钟转换。
                self->inputTimes[index] = time && (time->mFlags & kAudioTimeStampHostTimeValid)
                    ? time->mHostTime : 0;
                atomic_store(&self->head, next);
            }
        }
        dispatch_source_merge_data(self->ready, 1);
    };
}

- (CMTime)inputTime {
    UInt64 ticks = inputTimes[atomic_load(&tail)];
    return ticks ? CMClockMakeHostTimeFromSystemUnits(ticks) : kCMTimeInvalid;
}

- (BOOL)drain:(BOOL (^)(AVAudioPCMBuffer *))consume {
    unsigned end = atomic_load(&head);
    for (unsigned i = atomic_load(&tail); i != end; i = (i + 1) % MCSlotCount) {
        if (atomic_load(&closed)) break;
        _storage[i].frameLength = lengths[i];
        if (!consume(_storage[i])) return NO;
        atomic_store(&tail, (i + 1) % MCSlotCount);
    }
    return YES;
}
@end

// 每次成功获取资源即登记其逆操作，部分启动失败也沿同一路径撤销。
typedef OSStatus (^MCTapUndo)(void);
@interface MCTapResources : NSObject
- (void)onClose:(NSString *)step action:(MCTapUndo)action;
- (NSString *)close;
@end
@implementation MCTapResources {
    NSMutableArray<NSString *(^)(void)> *_steps;
}
- (void)onClose:(NSString *)step action:(MCTapUndo)action {
    if (!_steps) _steps = [NSMutableArray array];
    [_steps addObject:^NSString *{
        OSStatus code = action();
        return code ? [NSString stringWithFormat:@"Core Audio %@失败（OSStatus %d）", step, (int)code] : nil;
    }];
}
- (NSString *)close {
    NSMutableArray *errors = [NSMutableArray array];
    while (_steps.count) {
        NSString *(^action)(void) = _steps.lastObject;
        [_steps removeLastObject];
        NSString *error = action();
        if (error) [errors addObject:error];
    }
    return errors.count ? [errors componentsJoinedByString:@"；"] : nil;
}
- (void)dealloc { [self close]; }
@end

@interface MCAudioCapture : NSObject <SCStreamDelegate, SCStreamOutput,
                                      AVCaptureAudioDataOutputSampleBufferDelegate>
@property (nonatomic, weak) MCAudio *owner;
@property (nonatomic, strong) dispatch_queue_t queue;
@property (nonatomic, copy) MCPCMHandler pcm;
@property (nonatomic, copy) MCStatusHandler status;
@property (atomic) BOOL cancelled;
@property (nonatomic) BOOL tencentOnly;
@property (nonatomic, copy) NSArray<NSNumber *> *meetingObjects;
- (void)begin:(NSString *)source;
- (void)cancel;
- (void)finish:(NSString *)error;
@end

@implementation MCAudioCapture {
    AVCaptureSession *_mic;
    AVCaptureAudioDataOutput *_micOutput;
    SCStream *_stream;
    MCTapResources *_resources;
    MCTapPipe *_pipe;
    NSString *_tapStep;
    NSString *_fallbackReason;
    NSUInteger _tapPackets, _micPackets;
    BOOL _attemptedDeviceStart;
    MCPCMConverter *_micPCM;
    MCPCMConverter *_systemPCM;
    BOOL _startingStream;
    BOOL _running;
    BOOL _finished;
    NSString *_finishError;
}

- (void)report:(NSString *)state message:(NSString *)message {
    dispatch_async(dispatch_get_main_queue(), ^{
        MCAudio *owner = self.owner;
        BOOL running = [state isEqualToString:@"running"];
        MCStatusHandler callback = self.status;
        if (!running) self.status = nil;
        @synchronized (owner) {
            if (owner.current != self) return;
            if (!running) owner.current = nil;
        }
        if (!callback || (running && self.cancelled)) return;
        callback(state, message);
    });
}

- (void)cancel {
    if (self.cancelled) return;
    self.cancelled = YES;
    dispatch_async(_queue, ^{ [self finish:nil]; });
}

// 除 cancelled 和主线程的状态通知外，采集生命周期及 PCM 回调共用一个串行队列。
- (void)finish:(NSString *)error {
    if (_finished) return;
    _finished = YES;
    [self addFailure:error];
    _running = NO;
    [NSNotificationCenter.defaultCenter removeObserver:self];
    [_micOutput setSampleBufferDelegate:nil queue:NULL];
    [_mic stopRunning];
    if (_mic.running) [self addFailure:@"麦克风未能停止，请退出应用。"];
    _micOutput = nil;
    _mic = nil;
    _pcm = nil;
    _micPCM = _systemPCM = nil;
    [self addFailure:[self closeTap]];
    // 启动中的流必须等启动结果，成功后再请求停止。
    if (!_startingStream) [self stopStream];
}

- (void)addFailure:(NSString *)failure {
    if (!failure.length) return;
    _finishError = _finishError ? [NSString stringWithFormat:@"%@；%@", _finishError, failure] : failure;
}

- (void)completeFinish {
    if (_finishError && _fallbackReason) [self addFailure:_fallbackReason];
    if (_finishError) [self report:@"error" message:_finishError];
    else [self report:@"ended" message:@"音频采集已结束"];
}

- (void)detachStream {
    NSError *error = nil;
    if (![_stream removeStreamOutput:self type:SCStreamOutputTypeAudio error:&error])
        [self addFailure:MCError(@"SCK 移除音频输出", error)];
    _stream = nil;
}

- (void)stopStream {
    SCStream *stream = _stream;
    if (!stream) {
        [self completeFinish];
        return;
    }
    [stream stopCaptureWithCompletionHandler:^(NSError *error) {
        dispatch_async(self.queue, ^{
            if (self->_stream != stream) return;
            [self detachStream];
            if (error) {
                [self addFailure:MCError(@"SCK 停止系统音频", error)];
            }
            [self completeFinish];
        });
    }];
}

- (AVAuthorizationStatus)microphoneAuthorization {
    return [AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio];
}

- (void)begin:(NSString *)source {
    if (self.cancelled || _finished) return;
    BOOL both = [source isEqualToString:@"both"];
    if (both || [source isEqualToString:@"mic"]) _micPCM = [MCPCMConverter new];
    if (both || [source isEqualToString:@"system"]) _systemPCM = [MCPCMConverter new];
    if (!_micPCM && !_systemPCM) {
        [self finish:@"音源无效，请选择 mic、system 或 both。"];
        return;
    }
    if (_micPCM) {
        AVAuthorizationStatus auth = [self microphoneAuthorization];
        if (auth == AVAuthorizationStatusNotDetermined) {
            if (![NSBundle.mainBundle objectForInfoDictionaryKey:@"NSMicrophoneUsageDescription"]) {
                [self finish:@"应用缺少麦克风用途说明，请在 Info.plist 中配置 NSMicrophoneUsageDescription。"];
                return;
            }
            __weak typeof(self) weakSelf = self;
            dispatch_queue_t queue = _queue;
            [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL granted) {
                dispatch_async(queue, ^{
                    if (granted) [weakSelf startSources];
                    else [weakSelf finish:MCMicHelp];
                });
            }];
            return;
        }
        if (auth != AVAuthorizationStatusAuthorized) {
            [self finish:[NSString stringWithFormat:@"麦克风访问受限（授权状态 %ld）。%@", (long)auth, MCMicHelp]];
            return;
        }
    }
    [self startSources];
}

- (void)startSources {
    if (self.cancelled || _finished) return;
    if (!_systemPCM) {
        [self startMicrophoneIfNeeded];
        return;
    }
    OSStatus code = [self openTap];
    if (self.cancelled) {
        [self finish:nil];
        return;
    }
    if (code == noErr) {
        [self startMicrophoneIfNeeded];
        return;
    }
    NSString *cleanup = [self closeTap];
    NSString *reason = [NSString stringWithFormat:@"Core Audio %@失败（OSStatus %d）", _tapStep, (int)code];
    // 未知错误、拒绝、设备忙、拆除异常均不得切换权限路径。预检只用于已有授权。
    BOOL incompatible = code == kAudioHardwareUnsupportedOperationError ||
                        code == kAudioDeviceUnsupportedFormatError ||
                        code == kAudioHardwareUnknownPropertyError;
    if (self.tencentOnly) {
        [self addFailure:cleanup];
        if (self.meetingObjects.count) [self addFailure:reason];
        [self finish:self.meetingObjects.count ?
            @"无法连接腾讯会议。请检查「仅系统音频录制」授权，重试或重新选择声音来源。" :
            @"未找到腾讯会议音频进程。请先加入会议并连接音频，然后重试或重新选择声音来源。"];
        return;
    }
    if (!_attemptedDeviceStart && !cleanup && incompatible && [self hasLegacyAccess]) {
        _fallbackReason = reason;
        [self startLegacyStream];
        return;
    }
    [self addFailure:reason];
    [self addFailure:cleanup];
    [self finish:code == kAudioDevicePermissionsError ?
        @"系统音频设备访问受限，请检查「仅系统音频录制」授权及设备占用情况。" :
        @"请检查「屏幕与系统音频录制」中的「仅系统音频录制」授权及输出设备。"];
}

- (NSString *)closeTap {
    [_pipe invalidate];
    NSString *error = [_resources close];
    _resources = nil;
    _pipe = nil;
    return error;
}

- (NSArray<NSNumber *> *)meetingProcesses { return MCMeetingProcesses(); }

- (CATapDescription *)tapForMeeting {
    self.meetingObjects = [self meetingProcesses];
    if (!self.meetingObjects.count) return nil;
    CATapDescription *tap = [[CATapDescription alloc] initStereoMixdownOfProcesses:self.meetingObjects];
    return !tap.exclusive && tap.processes.count ? tap : nil;
}

- (OSStatus)openTap {
    _tapStep = @"检查 NSAudioCaptureUsageDescription";
    if (![[NSBundle.mainBundle objectForInfoDictionaryKey:@"NSAudioCaptureUsageDescription"] length])
        return kAudioHardwareIllegalOperationError;

    _resources = [MCTapResources new];
    UInt32 size = 0;
    AudioObjectPropertyAddress address = {kAudioHardwarePropertyTranslatePIDToProcessObject,
                                          kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
    OSStatus code = noErr;
    CATapDescription *description;
    if (self.tencentOnly) {
        _tapStep = @"选择腾讯会议";
        description = [self tapForMeeting];
        if (!description) return kAudioHardwareBadObjectError;
    } else {
        pid_t pid = getpid();
        AudioObjectID process = kAudioObjectUnknown;
        size = sizeof(process);
        _tapStep = @"查询本进程音频对象";
        code = AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, sizeof(pid), &pid, &size, &process);
        if (code) return code;
        description = [[CATapDescription alloc] initStereoGlobalTapButExcludeProcesses:process ? @[@(process)] : @[]];
    }
    description.UUID = NSUUID.UUID;
    description.name = @"Meeting Cue Audio";
    description.privateTap = YES;
    description.muteBehavior = CATapUnmuted;
    AudioObjectID tap = kAudioObjectUnknown;
    _tapStep = @"创建系统音频 Tap";
    code = AudioHardwareCreateProcessTap(description, &tap);
    if (code || !tap) return code ?: kAudioHardwareBadObjectError;
    [_resources onClose:@"销毁 Tap" action:^{ return AudioHardwareDestroyProcessTap(tap); }];
    if (self.cancelled) return noErr;

    // 仅包含本次 Tap，不挂载真实输入设备，不更改系统默认设备，不等待其他应用播放。
    NSDictionary *spec = @{
        @kAudioAggregateDeviceNameKey: @"Meeting Cue System Audio",
        @kAudioAggregateDeviceUIDKey: NSUUID.UUID.UUIDString,
        @kAudioAggregateDeviceIsPrivateKey: @YES,
        @kAudioAggregateDeviceTapAutoStartKey: @NO,
        @kAudioAggregateDeviceTapListKey: @[@{ @kAudioSubTapUIDKey: description.UUID.UUIDString,
                                               @kAudioSubTapDriftCompensationKey: @YES }]
    };
    AudioDeviceID device = kAudioObjectUnknown;
    _tapStep = @"创建私有聚合设备";
    code = AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)spec, &device);
    if (code || !device) return code ?: kAudioHardwareBadDeviceError;
    [_resources onClose:@"销毁私有聚合设备" action:^{ return AudioHardwareDestroyAggregateDevice(device); }];

    AudioStreamBasicDescription asbd = {0};
    size = sizeof(asbd);
    address.mSelector = kAudioTapPropertyFormat;
    _tapStep = @"读取 Tap PCM 格式";
    code = AudioObjectGetPropertyData(tap, &address, 0, NULL, &size, &asbd);
    if (code) return code;
    if (size != sizeof(asbd) || asbd.mFormatID != kAudioFormatLinearPCM ||
        !isfinite(asbd.mSampleRate) || asbd.mSampleRate <= 0 || asbd.mChannelsPerFrame != MCSystemChannels ||
        !asbd.mBytesPerFrame || asbd.mBytesPerFrame > 16) return kAudioDeviceUnsupportedFormatError;
    AVAudioFormat *format = [[AVAudioFormat alloc] initWithStreamDescription:&asbd];
    if (!format) return kAudioDeviceUnsupportedFormatError;
    _tapStep = @"初始化 Tap 音频缓冲";
    [self prepareTapFormat:format];
    if (!_pipe) return kAudioHardwareUnspecifiedError;
    AudioDeviceIOProcID proc = NULL;
    _tapStep = @"注册私有设备 IOProc";
    code = AudioDeviceCreateIOProcIDWithBlock(&proc, device, NULL, [_pipe ioBlock]);
    if (code || !proc) return code ?: kAudioHardwareBadObjectError;
    [_resources onClose:@"注销 IOProc" action:^{ return AudioDeviceDestroyIOProcID(device, proc); }];
    if (self.cancelled) return noErr;
    _tapStep = @"启动系统音频设备";
    // 开始从含 Tap 的设备读取时系统可能提示授权，此后禁止重试另一套权限。
    _attemptedDeviceStart = YES;
    code = AudioDeviceStart(device, proc);
    if (!code) [_resources onClose:@"停止系统音频设备" action:^{ return AudioDeviceStop(device, proc); }];
    return code;
}

- (void)prepareTapFormat:(AVAudioFormat *)format {
    __weak typeof(self) weakSelf = self;
    _pipe = [[MCTapPipe alloc] initWithFormat:format queue:_queue event:^{ [weakSelf drainTap]; }];
}

- (void)deliver:(NSData *)data channel:(NSString *)channel converter:(MCPCMConverter *)converter {
    if (self.cancelled) return;
    MCAudio *owner = self.owner;
    owner.pcmTime = converter.blockTime;
    self.pcm(channel, data);
    owner.pcmTime = (MCPCMTime){0};
}

- (void)drainTap {
    if (!_running || self.cancelled || !_pipe) return;
    // 首个故障会封住生产端，已发布的槽仍然有效。只排空故障前的完整块，
    // 主动取消时仍立即停止交付。排空期间出现的新故障由下一次事件处理。
    OSStatus fault = [_pipe inputError];
    BOOL ok = [_pipe drain:^BOOL(AVAudioPCMBuffer *buffer) {
        if (self.cancelled) return NO;
        self->_tapPackets++;
        [self->_systemPCM beginPacketAt:self->_pipe.inputTime
                               duration:buffer.frameLength / buffer.format.sampleRate];
        return [self->_systemPCM appendPCM:buffer emit:^(NSData *data) {
            [self deliver:data channel:@"system" converter:self->_systemPCM];
        }];
    }];
    if (self.cancelled) return;
    if (!ok) {
        [self finish:@"Core Audio Tap PCM 转换失败，请检查输出设备格式。"];
    } else if (fault) {
        NSString *step = fault == kAudioHardwareNotReadyError ? @"缓冲队列已满" : @"输入布局或长度异常";
        [self finish:[NSString stringWithFormat:@"Core Audio Tap %@（OSStatus %d），请重新启动系统音频。", step, (int)fault]];
    }
}

- (void)watchInputs {
    NSUInteger tap = _tapPackets, mic = _micPackets;
    __weak typeof(self) weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, MCInputWatchSeconds * NSEC_PER_SEC), _queue, ^{
        MCAudioCapture *capture = weakSelf;
        if (!capture || !capture->_running || capture.cancelled) return;
        if (capture->_micPCM && capture->_micPackets == mic)
            [capture finish:[NSString stringWithFormat:@"麦克风连续 %d 秒没有输入回调，请检查输入设备后重试。", MCInputWatchSeconds]];
        else if (capture->_pipe && capture.tencentOnly && ![[NSSet setWithArray:capture.meetingObjects]
                                      intersectsSet:[NSSet setWithArray:[capture meetingProcesses]]])
            [capture finish:@"腾讯会议音频已断开。请重新连接会议后重试，或重新选择声音来源。"];
        else if (capture->_pipe && capture->_tapPackets == tap)
            [capture finish:[NSString stringWithFormat:@"Core Audio Tap 连续 %d 秒没有输入回调，请检查仅系统音频录制授权和输出设备。", MCInputWatchSeconds]];
        else [capture watchInputs];
    });
}

- (BOOL)hasLegacyAccess {
    return CGPreflightScreenCaptureAccess();
}

- (void)startLegacyStream {
    if (self.cancelled || _finished) return;
    __weak typeof(self) weakSelf = self;
    dispatch_queue_t queue = _queue;
    [SCShareableContent getShareableContentExcludingDesktopWindows:YES onScreenWindowsOnly:YES
        completionHandler:^(SCShareableContent *content, NSError *error) {
            dispatch_async(queue, ^{
                if (error) [weakSelf systemFailure:error];
                else [weakSelf startStream:content.displays.firstObject];
            });
        }];
}

- (void)systemFailure:(NSError *)error {
    if (error.code == SCStreamErrorUserStopped) [self finish:nil];
    else [self finish:[MCError(@"SCK 系统音频采集", error) stringByAppendingString:MCSystemHelp]];
}

- (void)startStream:(SCDisplay *)display {
    if (self.cancelled || _finished) return;
    if (!display) {
        [self finish:@"系统音频采集找不到可用显示器，请连接显示器后重试。"];
        return;
    }
    SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:display excludingWindows:@[]];
    SCStreamConfiguration *config = [SCStreamConfiguration new];
    config.capturesAudio = YES;
    config.excludesCurrentProcessAudio = YES;
    config.sampleRate = MCLegacyRate;
    config.channelCount = MCSystemChannels;
    // 仅注册音频输出，不订阅或读取视频帧。
    SCStream *stream = [[SCStream alloc] initWithFilter:filter configuration:config delegate:self];
    NSError *error = nil;
    if (![stream addStreamOutput:self type:SCStreamOutputTypeAudio sampleHandlerQueue:_queue error:&error]) {
        [self finish:MCError(@"SCK 连接系统音频输出", error)];
        return;
    }
    [self startAttachedStream:stream];
}

- (void)startAttachedStream:(SCStream *)stream {
    _stream = stream;
    _startingStream = YES;
    // 持有会话直到启动完成，即使 owner 已切换到另一会话也要关闭原流。
    [stream startCaptureWithCompletionHandler:^(NSError *error) {
        dispatch_async(self.queue, ^{
            if (self->_stream != stream) return;
            self->_startingStream = NO;
            if (error) {
                [self detachStream];
                if (self->_finished) {
                    [self addFailure:MCError(@"SCK 启动系统音频", error)];
                    [self completeFinish];
                } else {
                    [self systemFailure:error];
                }
            } else if (self->_finished) {
                [self stopStream];
            } else {
                [self startMicrophoneIfNeeded];
            }
        });
    }];
}

- (BOOL)openMicrophone {
    AVCaptureDevice *device = [AVCaptureDevice defaultDeviceWithMediaType:AVMediaTypeAudio];
    NSError *error = nil;
    AVCaptureDeviceInput *input = device ? [AVCaptureDeviceInput deviceInputWithDevice:device error:&error] : nil;
    _mic = [AVCaptureSession new];
    _micOutput = [AVCaptureAudioDataOutput new];
    if (!input || ![_mic canAddInput:input]) {
        [self finish:error ? MCError(@"打开麦克风", error) : @"没有可连接的默认麦克风输入，请检查设备和权限。"];
        return NO;
    }
    [_mic addInput:input];
    if (![_mic canAddOutput:_micOutput]) {
        [self finish:@"无法连接麦克风输出，请更换输入设备后重试。"];
        return NO;
    }
    [_micOutput setSampleBufferDelegate:self queue:_queue];
    [_mic addOutput:_micOutput];
    NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
    for (NSString *name in @[AVCaptureSessionRuntimeErrorNotification,
                             AVCaptureSessionWasInterruptedNotification,
                             AVCaptureSessionDidStopRunningNotification]) {
        [center addObserver:self selector:@selector(microphoneStopped:) name:name object:_mic];
    }
    [center addObserver:self selector:@selector(microphoneStopped:)
                   name:AVCaptureDeviceWasDisconnectedNotification object:device];
    [_mic startRunning];
    if (!_mic.running) {
        [self finish:@"麦克风启动失败，请检查输入设备和麦克风权限。"];
        return NO;
    }
    return YES;
}

- (void)startMicrophoneIfNeeded {
    if (self.cancelled || _finished) return;
    if (_micPCM && ![self openMicrophone]) return;
    if (self.cancelled) return;
    _running = YES;
    // 两路分别检查有无数据。有效的全零采样算作正常输入。
    if (_pipe || _micPCM) [self watchInputs];
    NSString *message = self.tencentOnly && _pipe ? @"正在采集腾讯会议声音" :
        _pipe ? @"正在采集系统声音，可能包含其他应用（Core Audio Tap）" :
        (_stream ? @"正在采集系统音频（SCK）" : @"正在采集麦克风");
    if (_micPCM && _systemPCM) message = [message stringByAppendingString:@"及麦克风"];
    [self report:@"running" message:message];
}

- (void)microphoneStopped:(NSNotification *)notification {
    dispatch_async(_queue, ^{
        NSError *error = notification.userInfo[AVCaptureSessionErrorKey];
        [self finish:MCError([@"麦克风采集中断 " stringByAppendingString:notification.name], error)];
    });
}

- (void)stream:(SCStream *)stream didStopWithError:(NSError *)error {
    dispatch_async(_queue, ^{
        // 已发出 stop 时以 completion 为准。若取消仍在等 start 回执，
        // 此处的系统停流通知已确认结束，解绑后忽略迟到的启动回调。
        if (self->_stream != stream || (self->_finished && !self->_startingStream)) return;
        self->_startingStream = NO;
        [self detachStream];
        if (self->_finished) {
            if (error.code != SCStreamErrorUserStopped)
                [self addFailure:MCError(@"SCK 系统音频采集", error)];
            [self completeFinish];
        } else {
            [self systemFailure:error];
        }
    });
}

- (void)process:(CMSampleBufferRef)sample converter:(MCPCMConverter *)converter channel:(NSString *)channel {
    if (!_running || self.cancelled) return;
    CMClockRef clock = converter == _micPCM ? _mic.synchronizationClock : _stream.synchronizationClock;
    BOOL ok = [converter appendSample:sample clock:clock emit:^(NSData *data) {
        [self deliver:data channel:channel converter:converter];
    }];
    if (ok && converter == _micPCM && CMSampleBufferGetNumSamples(sample) > 0) _micPackets++;
    if (!ok) {
        _running = NO;
        dispatch_async(_queue, ^{
            [self finish:[channel stringByAppendingString:@" PCM 格式转换失败，请检查音频设备后重试。"]];
        });
    }
}

- (void)captureOutput:(AVCaptureOutput *)output didOutputSampleBuffer:(CMSampleBufferRef)sample
       fromConnection:(AVCaptureConnection *)connection {
    if (output == _micOutput) [self process:sample converter:_micPCM channel:@"mic"];
}

- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sample
        ofType:(SCStreamOutputType)type {
    if (stream == _stream && type == SCStreamOutputTypeAudio)
        [self process:sample converter:_systemPCM channel:@"system"];
}
@end

@implementation MCAudio {
    dispatch_queue_t _queue;
}

+ (BOOL)meetingAppAvailable { return MCMeetingProcesses().count > 0; }

- (instancetype)init {
    if ((self = [super init])) {
        dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_autorelease_frequency(
            DISPATCH_QUEUE_SERIAL, DISPATCH_AUTORELEASE_FREQUENCY_WORK_ITEM);
        _queue = dispatch_queue_create("meeting-cue.audio", attr);
    }
    return self;
}

- (MCAudioCapture *)newCapture {
    return [MCAudioCapture new];
}

- (void)startWithSource:(NSString *)source pcm:(MCPCMHandler)pcm status:(MCStatusHandler)status {
    source = [source copy];
    MCAudioCapture *capture = [self newCapture];
    capture.queue = _queue;
    capture.owner = self;
    capture.tencentOnly = self.tencentOnly;
    capture.pcm = pcm;
    capture.status = status;
    @synchronized (self) {
        [_current cancel];
        _current = capture;
        dispatch_async(_queue, ^{ [capture begin:source]; });
    }
}

- (void)stop {
    @synchronized (self) {
        [_current cancel];
    }
}

- (void)dealloc {
    [_current cancel];
}
@end
