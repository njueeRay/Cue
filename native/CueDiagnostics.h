#pragma once
#import <Cocoa/Cocoa.h>

/// Main-thread, per-conversation metadata only. No payload snapshots or external identifiers.
@interface CueDiagnostics : NSObject
- (void)observe:(NSDictionary *)event;
- (NSData *)snapshot;
- (void)presentIn:(NSWindow *)parent;
@end
