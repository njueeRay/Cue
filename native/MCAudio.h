#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

// 与 engine/asr.py 对齐。桥接的每个完整块包含 5 个 20 ms 识别帧。
enum {
    MCPCMRate = 16000,
    MCPCMChannels = 1,
    MCPCMBlockMS = 100,
    MCPCMBlockFrames = MCPCMRate * MCPCMBlockMS / 1000,
    MCPCMBlockBytes = MCPCMBlockFrames * MCPCMChannels * sizeof(int16_t)
};

typedef struct {
    NSTimeInterval end; // 完整 PCM 块末端，单位为 systemUptime 秒。
    BOOL reliable;      // 任一输入缺失可校验的时钟时为 NO，end 仅用于本地估算。
} MCPCMTime;

@interface MCAudio : NSObject

/// 查询腾讯会议的音频进程，不创建 Tap 或启动设备。真正连接时重新核对。
+ (BOOL)meetingAppAvailable;

/// 仅影响下一次启动的 system 路。找不到指定进程时失败，不切换为全局。
@property (atomic) BOOL tencentOnly;

/// 仅在本实例串行队列的 pcm 回调内同步读取，旧适配器默认为零值。
@property (nonatomic, readonly) MCPCMTime pcmTime;

/// 每个实例独立启停、报告 mic 或 system，双路请使用两个实例。再次启动仅替换本实例会话。
/// pcm 在实例串行队列交付独立不可变的单声道 S16LE 块，每块 MCPCMBlockFrames 帧。
/// status 在主线程报告 running，error 和 ended 为终态。旧版 both 仍共用一个会话。
- (void)startWithSource:(NSString *)source
                    pcm:(void (^)(NSString *channel, NSData *data))pcm
                 status:(void (^)(NSString *state, NSString *message))status;

/// 异步停止，丢弃不足 100 ms 的尾块。重复调用不会重复通知。
- (void)stop;

@end

NS_ASSUME_NONNULL_END
