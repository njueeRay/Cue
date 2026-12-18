// Create a Finder alias without automation permissions or Finder scripting.
#import <Foundation/Foundation.h>
int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc!=3) return 2;
        NSURL *app = [NSURL fileURLWithPath:@(argv[1]) isDirectory:YES];
        NSURL *alias = [NSURL fileURLWithPath:@(argv[2]) isDirectory:NO];
        if (![[NSBundle bundleWithURL:app].bundleIdentifier isEqual:@"local.meetingcue.desktop.flutter"]) return 3;
        NSError *error = nil;
        NSFileManager *fm = NSFileManager.defaultManager;
        if (![fm fileExistsAtPath:alias.path]) {
            NSURL *tmp = [fm URLForDirectory:NSItemReplacementDirectory inDomain:NSUserDomainMask
                           appropriateForURL:alias create:YES error:&error];
            NSURL *file = [tmp URLByAppendingPathComponent:@"Cue"];
            NSData *bookmark = [app bookmarkDataWithOptions:NSURLBookmarkCreationSuitableForBookmarkFile
                              includingResourceValuesForKeys:nil relativeToURL:nil error:&error];
            BOOL ok = file && bookmark && [NSURL writeBookmarkData:bookmark toURL:file options:0 error:&error]
                        && [fm moveItemAtURL:file toURL:alias error:&error];
            if (tmp) [fm removeItemAtURL:tmp error:nil];
            if (!ok) { NSLog(@"Cannot create alias: %@",error); return 4; }
        }
        NSURL *resolved = [NSURL URLByResolvingAliasFileAtURL:alias
                           options:NSURLBookmarkResolutionWithoutUI|NSURLBookmarkResolutionWithoutMounting error:&error];
        if (![resolved.URLByStandardizingPath.path isEqual:app.URLByStandardizingPath.path]) {
            NSLog(@"Alias is absent or has a different target: %@",error);
            return 5;
        }
        printf("%s -> %s\n",alias.path.fileSystemRepresentation,resolved.path.fileSystemRepresentation);
    }
    return 0;
}
