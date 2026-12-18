// 仅执行离线解析。先运行 scripts/fixtures05.py --cases，再编译本文件。
#import "../native/CueImport.h"

static int checks, failures;
static NSURL *root;

static void check(BOOL ok, NSString *test) {
    checks++;
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", test.UTF8String);
        failures++;
    }
}

static NSDictionary *readFixture(NSString *file) {
    NSURL *url = [root URLByAppendingPathComponent:file];
    NSDictionary *item = CueReadDocument(url);
    check([item[@"name"] isEqual:url.lastPathComponent] && [NSJSONSerialization isValidJSONObject:item], file);
    return item;
}

static NSString *success(NSString *file, NSString *warning) {
    NSDictionary *item = readFixture(file);
    BOOL ok = [item[@"event"] isEqual:@"import"] && [item[@"text"] length] &&
        (warning ? [item[@"warning"] containsString:warning] : !item[@"warning"]);
    check(ok, [NSString stringWithFormat:@"%@ %@ %@", file, item[@"message"], item[@"warning"]]);
    return item[@"text"] ?: @"";
}

static void failure(NSString *file, NSString *expected) {
    NSDictionary *item = readFixture([@"cases/" stringByAppendingString:file]);
    check([item[@"event"] isEqual:@"importError"] && !item[@"text"] &&
          [item[@"message"] containsString:expected],
          [NSString stringWithFormat:@"%@ expected %@, got %@", file, expected, item[@"message"]]);
}

static BOOL inOrder(NSString *text, NSArray<NSString *> *tokens) {
    NSUInteger offset = 0;
    for (NSString *token in tokens) {
        NSRange r = [text rangeOfString:token options:0 range:NSMakeRange(offset, text.length - offset)];
        if (r.location == NSNotFound) return NO;
        offset = NSMaxRange(r);
    }
    return YES;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        root = [NSURL fileURLWithPath:argc > 1 ? @(argv[1]) : @"build/fixtures05" isDirectory:YES];
        NSString *word = success(@"项目经历.docx", nil);
        check(inOrder(word, @[@"【第 2 段】【章节】板端部署", @"【第 3 段】", @"分段计时定位瓶颈", @"预处理",
                             @"复测方法", @"【第 6 段】【表格 1 第 2 行】固定输入 | 复用同一组样本", @"复测时"]), @"Word 段落、表格和分段格式");
        check(![word containsString:@"量化"], @"不预置分工");
        NSString *revision = success(@"cases/revision.docx", nil);
        check(![revision containsString:@"REMOVED"] && ![revision containsString:@"HIDDEN"] &&
              [revision containsString:@"VISIBLE"], @"Word 排除删除和隐藏文字");
        NSString *ppt = success(@"面试.pptx", nil);
        check(inOrder(ppt, @[@"【幻灯片 1】", @"部署路径", @"【表格 1 第 2 行】预处理 | 输入尺寸与通道顺序",
                            @"【备注】请候选人说明如何固定输入。", @"【幻灯片 2】", @"回归检查",
                            @"对比板端与参考输出。", @"【备注】追问冷启动与稳态的差异。"]), @"PPT 表格和备注");
        NSString *pdf = success(@"岗位说明.pdf", nil);
        check(inOrder(pdf, @[@"【第 1 页】", @"AI SoC", @"【第 35 页】", @"【第 36 页】", @"TULIP-7319"]), @"末页事实");
        check([pdf componentsSeparatedByString:@"TULIP-7319"].count == 2 && pdf.length > 16000, @"长文末页唯一事实");
        check([pdf containsString:@"终面验证板的代号是"] && [pdf componentsSeparatedByString:@"页】"].count == 37, @"中文 PDF 全部 36 页");
        check([success(@"补充.md", nil) isEqual:@"# 练习目标\n\n先说明如何定位耗时，再练习复测步骤。\n"], @"保留 Markdown 原文");
        check([success(@"cases/bom.TXT", nil) isEqual:@"保留原文\n末段"], @"UTF-16 BOM");
        NSString *edge = success(@"cases/edge.txt", nil);
        check(CueCharacterCount(edge) == 60000 && [edge hasSuffix:@"𠀀"], @"补充平面字符边界");
        NSString *reverse = success(@"cases/reverse.pptx", nil);
        check(inOrder(reverse, @[@"幻灯片 1", @"回归检查", @"冷启动", @"幻灯片 2", @"部署路径", @"如何固定输入"]), @"按放映顺序读取备注");
        NSString *swapped = success(@"cases/swapped.pptx", nil);
        check(inOrder(swapped, @[@"部署路径", @"冷启动", @"回归检查", @"如何固定输入"]), @"按关系定位备注");
        NSString *external = success(@"cases/external.pptx", @"幻灯片 1 的备注");
        check(![external containsString:@"如何固定输入"] && [external containsString:@"冷启动"], @"拒绝外部备注");
        check([success(@"cases/missing.pptx", @"幻灯片 1 的备注缺失") containsString:@"冷启动"], @"丢失备注");
        check([success(@"cases/badslide.pptx", @"幻灯片 1 正文") containsString:@"回归检查"], @"部分幻灯片损坏");
        NSString *mixed = success(@"cases/mixed.pdf", @"第 2 页");
        check(inOrder(mixed, @[@"FIRST PAGE", @"第 2 页", @"扫描图", @"第 3 页", @"LAST PAGE"]), @"PDF 部分可读");
        failure(@"scan.pdf", @"扫描");
        failure(@"blank.pdf", @"未读到文字");
        failure(@"locked.pdf", @"加密");
        failure(@"restricted.pdf", @"限制复制");
        failure(@"invalid.doc", @"DOCX");
        failure(@"invalid.ppt", @"PPTX");
        for (NSString *legacy in @[@"legacy.doc", @"面试.ppt"]) {
            NSURL *url = [root URLByAppendingPathComponent:[@"cases/" stringByAppendingString:legacy]];
            if ([url checkResourceIsReachableAndReturnError:nil]) failure(legacy, @"另存为");
        }
        failure(@"invalid.docx", @"损坏");
        failure(@"invalid.pptx", @"损坏");
        failure(@"invalid.pdf", @"损坏");
        failure(@"invalid.xls", @"支持");
        failure(@"entity.docx", @"XML");
        failure(@"path.docx", @"损坏");
        failure(@"ole.docx", @"加密");
        failure(@"broken.docx", @"损坏");
        failure(@"huge.docx", @"超限");
        failure(@"long.docx", @"60000");
        failure(@"oversize.pdf", @"16 MB");
        failure(@"over.txt", @"60000");
        failure(@"blank.md", @"没有");
        failure(@"bad.txt", @"UTF-8");
        failure(@"binary.txt", @"UTF-8");
        failure(@"absent.md", @"存在");
        for (NSString *raw in @[@"https://example.invalid/nofile.pdf", @"file://example.invalid/nofile.docx"]) {
            NSDictionary *remote = CueReadDocument([NSURL URLWithString:raw]);
            check([remote[@"event"] isEqual:@"importError"] && [remote[@"message"] containsString:@"本地"],
                  @"拒绝非本地 URL");
        }
        printf("Cue import05: %d checks, %d failures. DOCX %lu, PPTX %lu, PDF %lu characters.\n",
               checks, failures, (unsigned long)word.length, (unsigned long)ppt.length, (unsigned long)pdf.length);
        return failures ? 1 : 0;
    }
}
