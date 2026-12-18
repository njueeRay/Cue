// 诊断端仍使用 0.4 的直接读取接口，正式界面统一经 CueParseFile 返回 0.5 事件。
#define CueReadDocument CueReadDocument05
#import "CueImport.h"
#undef CueReadDocument

static inline NSDictionary *CueReadDocument(NSURL *url) {
    NSDictionary *item = CueReadDocument05(url);
    if (![item[@"event"] isEqual:@"importError"]) return item;
    NSMutableDictionary *legacy = [item mutableCopy];
    legacy[@"event"] = @"notice";
    return legacy;
}

static inline NSURL *CueWebURL(id raw) {
    if (![raw isKindOfClass:NSString.class] || ![raw length] || [raw length] > 8192 ||
        [raw rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location != NSNotFound ||
        [raw rangeOfCharacterFromSet:NSCharacterSet.whitespaceAndNewlineCharacterSet].location != NSNotFound ||
        [raw containsString:@"\\"]) return nil;
    NSURLComponents *parts = [NSURLComponents componentsWithString:raw];
    if (![@[@"https", @"http"] containsObject:parts.scheme.lowercaseString] ||
        !parts.host.length || parts.user != nil || parts.password != nil ||
        (parts.port && (parts.port.integerValue < 1 || parts.port.integerValue > 65535))) return nil;
    return parts.URL;
}

static NSArray<NSString *> *CueExtensions(void) {
    return @[@"md",@"markdown",@"txt",@"pdf",@"docx",@"pptx",@"doc",@"ppt"];
}

static inline NSDictionary *CueImportFailure(NSString *name, NSString *reason) {
    NSMutableDictionary *item = [CueImportNotice(name, reason) mutableCopy];
    item[@"event"] = @"importError";
    return item;
}

// 选取器和拖放共用解析和错误事件。临时文件的名称不能出现在 UI。
static inline NSDictionary *CueParseFile(NSURL *url, NSString *name) {
    @try {
        NSMutableDictionary *result = [CueReadDocument05(url) mutableCopy];
        if (!result) return CueImportFailure(name, @"文件内容无法解析。");
        if (![result[@"event"] isEqual:@"import"]) result[@"event"] = @"importError";
        result[@"name"] = name;
        for (NSString *key in @[@"message", @"warning"]) {
            if ([result[key] isKindOfClass:NSString.class] && ![url.lastPathComponent isEqual:name])
                result[key] = [result[key] stringByReplacingOccurrencesOfString:url.lastPathComponent withString:name];
        }
        return result;
    } @catch (__unused NSException *exception) {
        return CueImportFailure(name, @"文件内容无法解析。");
    }
}

static const NSUInteger CueDropLimit = CUE_MAX_FILE_BYTES;
static inline NSDictionary *CueReadDrop(NSString *name, NSString *base64, NSURL *scratch) {
    if (![name isKindOfClass:NSString.class] || !name.length || CueCharacterCount(name) > CUE_MAX_NAME_CHARS ||
        [name rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location != NSNotFound)
        return CueImportFailure(@"附件", @"文件名无效。");
    NSString *ext = name.pathExtension.lowercaseString;
    if (![CueExtensions() containsObject:ext]) return CueImportFailure(name, @"不支持该文件格式。");
    if (![base64 isKindOfClass:NSString.class] || !base64.length)
        return CueImportFailure(name, @"文件为空或传输失败。");
    NSString *limit = [NSString stringWithFormat:@"单份拖放文件不能超过 %g MB。", CueDropLimit / 1048576.];
    if (base64.length > ((CueDropLimit + 2) / 3) * 4) return CueImportFailure(name, limit);
    NSData *bytes = [[NSData alloc] initWithBase64EncodedString:base64 options:0];
    if (!bytes.length) return CueImportFailure(name, @"文件数据无效。");
    if (bytes.length > CueDropLimit) return CueImportFailure(name, limit);

    NSFileManager *manager = NSFileManager.defaultManager;
    NSURL *dir = [scratch URLByAppendingPathComponent:NSUUID.UUID.UUIDString isDirectory:YES];
    if (![manager createDirectoryAtURL:dir withIntermediateDirectories:NO
                            attributes:@{NSFilePosixPermissions:@0700} error:nil])
        return CueImportFailure(name, @"无法创建临时目录。");
    @try {
        NSURL *file = [[dir URLByAppendingPathComponent:@"attachment"] URLByAppendingPathExtension:ext];
        if (![bytes writeToURL:file options:NSDataWritingWithoutOverwriting error:nil])
            return CueImportFailure(name, @"无法写入临时文件。");
        return CueParseFile(file, name);
    } @finally {
        if (![manager removeItemAtURL:dir error:nil]) NSLog(@"Cue temporary attachment cleanup failed");
    }
}
