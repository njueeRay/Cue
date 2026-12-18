#import "CueHotkey.h"

@implementation CueHotkey {
    EventHandlerRef _handler;
    EventHotKeyRef _binding;
    UInt32 _generation;
    BOOL _down;
}
- (OSStatus)receive:(EventRef)event {
    EventHotKeyID key = {0};
    if (!_binding || GetEventParameter(event, kEventParamDirectObject, typeEventHotKeyID,
                                       NULL, sizeof(key), NULL, &key) != noErr ||
        key.signature != 'Cue5' || key.id != _generation) return eventNotHandledErr;
    BOOL down = GetEventKind(event) == kEventHotKeyPressed;
    BOOL trigger = down && !_down;
    _down = down;
    if (trigger && self.pressed) self.pressed(GetEventTime(event));
    return noErr;
}

static OSStatus CueKeyHandler(__unused EventHandlerCallRef next, EventRef event, void *context) {
    return [(__bridge CueHotkey *)context receive:event];
}

- (BOOL)bind:(NSString *)shortcut {
    [self unbind];
    if ([shortcut isEqual:@"off"]) return YES;
    UInt32 key, modifiers = controlKey | optionKey;
    if ([shortcut isEqual:@"ctrlOptionSpace"]) key = kVK_Space;
    else if ([shortcut isEqual:@"ctrlOptionReturn"]) key = kVK_Return;
    else if ([shortcut isEqual:@"optionSpace"]) { key = kVK_Space; modifiers = optionKey; }
    else return NO;
    EventTypeSpec types[] = {{kEventClassKeyboard,kEventHotKeyPressed},
                             {kEventClassKeyboard,kEventHotKeyReleased}};
    if (InstallApplicationEventHandler(CueKeyHandler, 2, types, (__bridge void *)self, &_handler)) return NO;
    // An instance can coexist with the launcher. Never dispatch one binding to another.
    static UInt32 nextIdentifier;
    _generation = ++nextIdentifier;
    EventHotKeyID hotkey = {'Cue5', _generation};
    if (RegisterEventHotKey(key, modifiers, hotkey, GetApplicationEventTarget(),
                            kEventHotKeyExclusive, &_binding)) {
        [self unbind];
        return NO;
    }
    return YES;
}
- (void)unbind {
    if (_binding) UnregisterEventHotKey(_binding);
    if (_handler) RemoveEventHandler(_handler);
    _binding = NULL;
    _handler = NULL;
    _down = NO;
}
- (void)dealloc { [self unbind]; }
@end
