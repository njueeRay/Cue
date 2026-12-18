#import <Cocoa/Cocoa.h>
#import "MCAudio.h"
#import "CueHotkey.h"

static inline BOOL CueSmokeArguments(NSArray<NSString *> *arguments) {
    return [arguments containsObject:@"--smoke"] || [arguments containsObject:@"--smoke-codex"];
}

// One owner of capture, hotkeys, attachment import and the Python process for both renderers.
@interface CueHost : NSObject <NSApplicationDelegate, NSWindowDelegate>
@property NSWindow *window;
@property NSWindow *normalWindow;
@property NSPanel *panel;
@property CueHotkey *hotkey;
@property NSString *shortcut, *scope, *pendingScope;
@property BOOL startPending, revoked, slowSave, retryingSave, waitingDialog, disconnectedEngine;
@property NSUInteger captureGeneration, availabilityGeneration;
@property dispatch_queue_t imports;
@property NSTask *task, *tone;
@property BOOL playbackOnly;
@property BOOL protectSave, quitAfterSave, saveFailed, finishing;
@property NSFileHandle *input, *output;
@property NSMutableData *buffer;
@property NSUInteger scanned;
@property dispatch_queue_t writer;
@property dispatch_semaphore_t pcmSlots;
@property BOOL active, paused, stopping, releasing;
@property BOOL pausing, stopAfterPause;
@property NSUInteger releaseGeneration, stopGeneration;
@property NSMutableSet<NSString *> *droppedChannels;
@property NSMutableDictionary<NSString *, MCAudio *> *channels;
@property NSMutableSet<NSString *> *restarting;
@property BOOL asrReady, testing, demo, rendererLost;
@property NSUInteger testGeneration, conversationGeneration;
@property NSURL *root;
@property NSNumber *sessionID, *listen;
@property NSDictionary *endEvent;
@property NSString *releaseWarning;
@property NSString *source;
@property NSRect largeFrame;
@property BOOL compact, exiting, smoke, ready, liveCheck, checkStarted;

- (void)display:(NSDictionary *)payload;
- (void)render:(NSDictionary *)payload;
- (void)rendererReady;
- (BOOL)isBenchmark;
- (NSURL *)fixtureDirectory;
- (void)handleCommand:(NSDictionary *)command;
- (void)keyPressed:(NSTimeInterval)time;
- (void)engineEvent:(NSDictionary *)message;
- (void)abortedStart:(NSDictionary *)message;
- (void)send:(NSDictionary *)command;
- (void)silence;
- (void)capture:(NSString *)channel;
- (void)consume:(NSData *)data;
- (void)sizeWindow:(BOOL)compact;
- (void)endSoundTest;
- (BOOL)canLeave;
- (BOOL)canCapture;
- (void)refreshMeeting;
- (NSDictionary *)permissionSnapshot;
- (NSURL *)pythonURL;
- (BOOL)usesProjectEnvironment;
- (void)watchSave;
- (void)offerRecovery;
- (void)enqueueDocument:(NSURL *)url drop:(NSDictionary *)drop conversation:(NSUInteger)conversation;
@end
