#import <Carbon/Carbon.h>

// Carbon 只注册这一组按键，无需输入监控或辅助功能权限。
@interface CueHotkey : NSObject
@property (copy) void (^pressed)(NSTimeInterval);
- (BOOL)bind:(NSString *)shortcut;
- (void)unbind;
@end

