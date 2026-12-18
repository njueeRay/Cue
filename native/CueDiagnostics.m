#import "CueDiagnostics.h"
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>

// Bounded trace rather than a second chat archive. Even unexpected input is
// reduced to a small vocabulary and locally assigned numeric references.
static const NSUInteger kMaxEvents = 512;

@implementation CueDiagnostics {
    NSMutableArray<NSDictionary *> *_rows;
    NSTimeInterval _origin;
    NSUInteger _epoch;
}

- (instancetype)init {
    if ((self = [super init])) [self clear];
    return self;
}
- (void)clear {
    _rows = [NSMutableArray new];
    _origin = NSProcessInfo.processInfo.systemUptime;
    ++_epoch;
}
- (void)observe:(NSDictionary *)event {
    NSString *kind = event[@"event"];
    if ([kind isEqual:@"reset"] || [kind isEqual:@"hello"]) { [self clear]; return; }
    static NSSet *kinds;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        kinds = [NSSet setWithArray:@[@"started", @"stopped", @"turn", @"corrected", @"pending",
          @"result", @"cancelled", @"failed", @"steered", @"invalidated", @"chatPending", @"chatResult",
          @"chatFailed", @"chatCancelled", @"asr", @"audio", @"notice", @"fatal", @"cleared"]];
    });
    if (![kinds containsObject:kind]) return;
    NSTimeInterval now = NSProcessInfo.processInfo.systemUptime;
    NSMutableDictionary *row = [@{@"ms":@(llround((now-_origin)*1000)), @"event":kind} mutableCopy];
    for (NSString *key in @[@"serial",@"focus",@"operationId",@"segment",@"optionsVersion"]) {
        NSNumber *v = event[key];
        if ([v isKindOfClass:NSNumber.class]) row[key] = @(v.longLongValue);
    }
    if ([kind isEqual:@"turn"]) {
        NSDictionary *turn = event[@"turn"];
        if ([turn isKindOfClass:NSDictionary.class] && [turn[@"id"] isKindOfClass:NSNumber.class])
            row[@"turnId"] = @([turn[@"id"] longLongValue]);
        NSNumber *a = event[@"start"], *b = event[@"end"];
        if ([a isKindOfClass:NSNumber.class] && [b isKindOfClass:NSNumber.class] &&
            b.doubleValue >= a.doubleValue && b.doubleValue - a.doubleValue < 3600.)
            row[@"durationMs"] = @(llround((b.doubleValue-a.doubleValue)*1000));
    }
    if ([@[@"mic",@"system",@"typed"] containsObject:event[@"channel"]])
        row[@"channel"] = event[@"channel"];
    if ([@[@"loading",@"ready",@"running",@"stall",@"ended",@"error",@"finished"] containsObject:event[@"state"]])
        row[@"state"] = event[@"state"];
    if (_rows.count >= kMaxEvents) [_rows removeObjectAtIndex:0];
    [_rows addObject:row];
}
- (NSData *)snapshot {
    NSString *version = [NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleShortVersionString"];
    return [NSJSONSerialization dataWithJSONObject:@{@"version":version ?: @"dev", @"events":_rows}
                                           options:NSJSONWritingPrettyPrinted | NSJSONWritingSortedKeys error:nil];
}
- (void)presentIn:(NSWindow *)parent {
    if (!parent || parent.attachedSheet) return;
    NSUInteger epoch = _epoch;
    NSData *snapshot = self.snapshot;
    NSAlert *alert = [NSAlert new];
    alert.messageText = @"本场诊断";
    alert.informativeText = @"仅含版本、相对时间与最近的事件状态。无录音、正文、文件路径或搜索词。仅在确认后保存到本机。";
    NSScrollView *scroll = [[NSScrollView alloc] initWithFrame:NSMakeRect(0,0,320,162)];
    scroll.hasVerticalScroller = YES;
    NSTextView *view = [[NSTextView alloc] initWithFrame:scroll.contentView.bounds];
    view.editable = NO;
    view.verticallyResizable = YES;
    view.textContainer.widthTracksTextView = YES;
    view.font = [NSFont monospacedSystemFontOfSize:NSFont.smallSystemFontSize weight:NSFontWeightRegular];
    view.string = [[NSString alloc] initWithData:snapshot encoding:NSUTF8StringEncoding];
    scroll.documentView = view;
    alert.accessoryView = scroll;
    [alert addButtonWithTitle:@"另存为…"];
    [alert addButtonWithTitle:@"取消"];
    [alert addButtonWithTitle:@"清空诊断"];
    [alert beginSheetModalForWindow:parent completionHandler:^(NSModalResponse choice) {
        if (epoch != self->_epoch) return;
        if (choice == NSAlertThirdButtonReturn) { [self clear]; return; }
        if (choice != NSAlertFirstButtonReturn) return;
        NSSavePanel *save = [NSSavePanel savePanel];
        save.allowedContentTypes = @[UTTypeJSON];
        save.nameFieldStringValue = @"Cue-Diagnostics.json";
        [save beginSheetModalForWindow:parent completionHandler:^(NSModalResponse result) {
            if (result != NSModalResponseOK || epoch != self->_epoch) return;
            NSError *error = nil;
            if (![snapshot writeToURL:save.URL options:NSDataWritingAtomic error:&error])
                [parent presentError:error];
        }];
    }];
}
@end
