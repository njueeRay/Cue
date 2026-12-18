#import <Foundation/Foundation.h>
#import <PDFKit/PDFKit.h>
#import <sys/stat.h>
#import <fcntl.h>
#import <unistd.h>

// macOS SDK 提供 libarchive.tbd，部分版本未附带公开头文件。只用只读 ZIP API。
#if __has_include(<archive.h>) && __has_include(<archive_entry.h>)
#include <archive.h>
#include <archive_entry.h>
#else
struct archive;
struct archive_entry;
extern struct archive *archive_read_new(void);
extern int archive_read_support_format_zip_seekable(struct archive *);
extern int archive_read_open_memory(struct archive *, const void *, size_t);
extern int archive_read_next_header(struct archive *, struct archive_entry **);
extern const char *archive_entry_pathname_utf8(struct archive_entry *);
extern int64_t archive_entry_size(struct archive_entry *);
extern int archive_entry_is_encrypted(struct archive_entry *);
extern ssize_t archive_read_data(struct archive *, void *, size_t);
extern int archive_read_free(struct archive *);
#define ARCHIVE_EOF 1
#endif

#import "CueLimits.h"
#define CUE_STR_INNER(x) #x
#define CUE_STR(x) CUE_STR_INNER(x)
static const NSUInteger CueImportLimit = CUE_MAX_DOCUMENT_CHARS;
static NSString *const CueTooLong = @"单份资料不能超过 " CUE_STR(CUE_MAX_DOCUMENT_CHARS) " 字（含位置标记），请拆分后再试。";

static NSDictionary *CueImportNotice(NSString *name, NSString *reason) {
    return @{@"event":@"importError", @"name":name ?: @"", @"message":reason};
}

// 与 Python len 一致，补充平面字符只计一次。
static NSUInteger CueCharacterCount(NSString *text) {
    return [text lengthOfBytesUsingEncoding:NSUTF32LittleEndianStringEncoding] / 4;
}

static NSString *CueTrim(NSString *s) {
    return [s stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
}

static NSDictionary *CueImported(NSString *name, NSString *text, NSArray<NSString *> *warnings) {
    if (!CueTrim(name).length || CueCharacterCount(name) > CUE_MAX_NAME_CHARS) return CueImportNotice(name, @"文件名无效。");
    if (!CueTrim(text).length) return CueImportNotice(name, @"没有可提取的文字。");
    if (CueCharacterCount(text) > CueImportLimit) return CueImportNotice(name, CueTooLong);
    NSMutableDictionary *result = [@{@"event":@"import", @"name":name, @"text":text} mutableCopy];
    if (warnings.count) result[@"warning"] = [warnings componentsJoinedByString:@"；"];
    return result;
}

static NSDictionary *CuePDF(NSString *name, NSData *data) {
    if ([data rangeOfData:[@"%PDF-" dataUsingEncoding:NSASCIIStringEncoding] options:0
                    range:NSMakeRange(0, MIN(data.length, 1024UL))].location == NSNotFound)
        return CueImportNotice(name, @"PDF 文件头损坏或格式不符。");
    PDFDocument *doc = [[PDFDocument alloc] initWithData:data];
    if (doc.isLocked) return CueImportNotice(name, @"PDF 已加密，请解锁后重新导入。");
    if (!doc.pageCount) return CueImportNotice(name, @"PDF 损坏或没有页面，请重新导出。");
    if (!doc.allowsCopying) return CueImportNotice(name, @"PDF 限制复制，无法提取文字。");
    if (doc.pageCount > CUE_MAX_PDF_PAGES) return CueImportNotice(name, @"PDF 超过 " CUE_STR(CUE_MAX_PDF_PAGES) " 页，请拆分后导入。");
    NSMutableString *output = [NSMutableString string];
    NSMutableArray *warnings = [NSMutableArray array];
    BOOL readable = NO;
    NSUInteger length = 0;
    for (NSUInteger i = 0; i < doc.pageCount; ++i) @autoreleasepool {
        NSString *label = [NSString stringWithFormat:@"第 %lu 页", (unsigned long)i + 1];
        PDFPage *page = [doc pageAtIndex:i];
        NSString *part = CueTrim(page.string);
        if (part.length) {
            readable = YES;
        } else {
            part = page ? @"未读到文字，可能为扫描图或空白页" : @"页面损坏，未能读取";
            [warnings addObject:[NSString stringWithFormat:@"%@%@", label, part]];
        }
        NSString *block = [NSString stringWithFormat:@"%@【%@】\n%@", i ? @"\n\n" : @"", label, part];
        length += CueCharacterCount(block);
        if (length > CueImportLimit) return CueImportNotice(name, CueTooLong);
        [output appendString:block];
    }
    if (!readable) return CueImportNotice(name, @"PDF 各页均未读到文字。扫描件请先进行文字识别，空白页请检查原文件。");
    return CueImported(name, output, warnings);
}

typedef NSDictionary<NSString *, NSData *> CueParts;

// 不解包到磁盘，不运行外部转换器，不加载链接、嵌入对象或宏。
// 仅缓存文档正文、演示文稿、幻灯片、备注及它们的内部关系。
static CueParts *CueZip(struct archive *zip, NSData *data, BOOL word, NSString **failure) {
    *failure = @"Office 文件损坏或格式不符，请重新另存。";
    if (!zip || archive_read_support_format_zip_seekable(zip) != 0 ||
        archive_read_open_memory(zip, data.bytes, data.length) != 0) return nil;
    NSMutableDictionary *parts = [NSMutableDictionary dictionary];
    NSUInteger entries = 0, total = 0;
    struct archive_entry *entry;
    int status;
    while ((status = archive_read_next_header(zip, &entry)) == 0) @autoreleasepool {
        if (++entries > CUE_MAX_ARCHIVE_ENTRIES) {
            *failure = @"Office 文件内部条目超过 " CUE_STR(CUE_MAX_ARCHIVE_ENTRIES) " 个，请拆分。";
            return nil;
        }
        if (archive_entry_is_encrypted(entry)) {
            *failure = @"Office 文件已加密，请解锁后重新导入。";
            return nil;
        }
        const char *raw = archive_entry_pathname_utf8(entry);
        NSString *key = raw ? [NSString stringWithUTF8String:raw] : nil;
        if (!key.length || [key hasPrefix:@"/"] || [key containsString:@"\\"] ||
            [key.pathComponents containsObject:@".."] || parts[key]) return nil;
        BOOL wanted = word ? [key isEqual:@"word/document.xml"] :
            ([key isEqual:@"ppt/presentation.xml"] || [key isEqual:@"ppt/_rels/presentation.xml.rels"] ||
             (([key hasPrefix:@"ppt/slides/"] || [key hasPrefix:@"ppt/notesSlides/"]) &&
              ([key hasSuffix:@".xml"] || [key hasSuffix:@".rels"])));
        if (!wanted) continue;
        int64_t size = archive_entry_size(entry);
        if (size < 0 || size > CUE_MAX_ENTRY_BYTES || (total += size) > CUE_MAX_EXPANDED_BYTES) {
            *failure = @"Office 文本部件解压后超限，请拆分后导入。";
            return nil;
        }
        NSMutableData *payload = [NSMutableData dataWithLength:(NSUInteger)size];
        unsigned char extra;
        if (archive_read_data(zip, payload.mutableBytes, payload.length) != size ||
            archive_read_data(zip, &extra, 1) != 0) return nil;
        parts[key] = payload;
    }
    return status == ARCHIVE_EOF ? parts : nil;
}

static NSString *CueDecodeText(NSData *data) {
    if (!data.length) return nil;
    const uint8_t *b = data.bytes;
    BOOL wide = data.length >= 2 && ((b[0] == 255 && b[1] == 254) || (b[0] == 254 && b[1] == 255));
    NSString *s = [[NSString alloc] initWithData:data encoding:wide ? NSUTF16StringEncoding : NSUTF8StringEncoding];
    return [s containsString:@"\0"] ? nil : s;
}

static NSXMLElement *CueXML(NSData *data, NSString *root) {
    // 拒绝 DTD，包括内部实体。先限制标记数，防止小标签构造过大的 DOM。
    NSString *xml = CueDecodeText(data);
    if (!xml || [xml containsString:@"<!DOCTYPE"] || [xml containsString:@"<!ENTITY"]) return nil;
    const uint8_t *bytes = data.bytes;
    NSUInteger tags = 0;
    for (NSUInteger i = 0; i < data.length; ++i)
        if (bytes[i] == '<' && ++tags > CUE_MAX_XML_TAGS) return nil;
    NSError *error = nil;
    NSXMLDocument *doc = [[NSXMLDocument alloc] initWithData:data
        options:NSXMLNodeLoadExternalEntitiesNever | NSXMLNodePreserveWhitespace error:&error];
    return (!error && [doc.rootElement.localName isEqual:root]) ? doc.rootElement : nil;
}

static NSXMLElement *CueChild(NSXMLElement *element, NSString *tag) {
    for (NSXMLNode *n in element.children)
        if (n.kind == NSXMLElementKind && [n.localName isEqual:tag]) return (NSXMLElement *)n;
    return nil;
}

static NSString *CueAttribute(NSXMLElement *element, NSString *key) {
    for (NSXMLNode *attr in element.attributes)
        if ([attr.localName isEqual:key]) return attr.stringValue;
    return nil;
}

static BOOL CueOmit(NSXMLElement *node) {
    NSString *tag = node.localName;
    if ([tag isEqual:@"del"] || [tag isEqual:@"moveFrom"] || [tag isEqual:@"Fallback"]) return YES;
    if ([tag isEqual:@"r"]) {
        NSXMLElement *hidden = CueChild(CueChild(node, @"rPr"), @"vanish");
        NSString *value = CueAttribute(hidden, @"val");
        if (hidden && (!value || [value boolValue] || [value isEqual:@"on"])) return YES;
    }
    if ([tag isEqual:@"sp"]) {
        NSXMLElement *props = CueChild(node, @"nvSpPr");
        NSString *type = CueAttribute(CueChild(CueChild(props, @"nvPr"), @"ph"), @"type");
        if ([CueAttribute(CueChild(props, @"cNvPr"), @"hidden") boolValue]) return YES;
        if (type && [@[@"dt", @"sldNum", @"ftr", @"hdr", @"sldImg"] containsObject:type]) return YES;
    }
    return NO;
}

// 只读文本节点，不把域指令、形状名和 XML 样式当成正文。
static void CueInline(NSXMLElement *node, NSMutableString *out) {
    if (CueOmit(node)) return;
    NSString *tag = node.localName;
    if ([tag isEqual:@"t"]) {
        [out appendString:node.stringValue ?: @""];
    } else if ([tag isEqual:@"br"] || [tag isEqual:@"cr"]) {
        [out appendString:@"\n"];
    } else if ([tag isEqual:@"tab"]) {
        [out appendString:@"\t"];
    } else {
        for (NSXMLElement *child in node.children) {
            if (child.kind != NSXMLElementKind) continue;
            if ([child.localName isEqual:@"p"] && out.length) [out appendString:@"\n"];
            CueInline(child, out);
        }
    }
}

static void CueBlocks(NSXMLElement *node, NSMutableString *out, BOOL word,
                      NSUInteger *paragraph, NSUInteger *table) {
    if (out.length > 2 * CueImportLimit || CueOmit(node)) return;
    if ([node.localName isEqual:@"tbl"]) {
        ++*table;
        NSUInteger row = 0;
        for (NSXMLElement *tr in node.children) {
            if (tr.kind != NSXMLElementKind || ![tr.localName isEqual:@"tr"]) continue;
            ++row;
            NSMutableArray *cells = [NSMutableArray array];
            BOOL filled = NO;
            for (NSXMLElement *tc in tr.children) {
                if (tc.kind != NSXMLElementKind || ![tc.localName isEqual:@"tc"]) continue;
                NSMutableString *s = [NSMutableString string];
                CueInline(tc, s);
                NSString *cell = CueTrim(s);
                if (cell.length) filled = YES;
                [cells addObject:cell];
            }
            if (filled) {
                if (word) [out appendFormat:@"【第 %lu 段】", (unsigned long)++*paragraph];
                [out appendFormat:@"【表格 %lu 第 %lu 行】%@\n", (unsigned long)*table,
                 (unsigned long)row, [cells componentsJoinedByString:@" | "]];
            }
        }
    } else if ([node.localName isEqual:@"p"]) {
        NSMutableString *s = [NSMutableString string];
        CueInline(node, s);
        NSString *value = CueTrim(s);
        if (!value.length) return;
        if (word) {
            NSXMLElement *props = CueChild(node, @"pPr");
            NSString *style = CueAttribute(CueChild(props, @"pStyle"), @"val").lowercaseString;
            BOOL heading = [style hasPrefix:@"heading"] || [style hasPrefix:@"标题"] ||
                           [style isEqual:@"title"] || CueChild(props, @"outlineLvl");
            [out appendFormat:@"【第 %lu 段】%@", (unsigned long)++*paragraph, heading ? @"【章节】" : @""];
        }
        [out appendFormat:@"%@\n", value];
    } else {
        for (NSXMLElement *child in node.children)
            if (child.kind == NSXMLElementKind) CueBlocks(child, out, word, paragraph, table);
    }
}

static NSString *CueBody(NSXMLElement *root, BOOL word) {
    NSMutableString *out = [NSMutableString string];
    NSUInteger paragraph = 0, table = 0;
    CueBlocks(root, out, word, &paragraph, &table);
    return CueTrim(out);
}

// 关系的 Target 是包内相对 URI。只允许解析为预期目录中的内部部件。
static NSDictionary *CueRelationships(CueParts *parts, NSString *path, BOOL notes) {
    NSString *folder = path.stringByDeletingLastPathComponent;
    NSString *rel = [NSString stringWithFormat:@"%@/_rels/%@.rels", folder, path.lastPathComponent];
    if (!parts[rel] && notes) return @{};
    NSXMLElement *root = CueXML(parts[rel], @"Relationships");
    if (!root) return nil;
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    for (NSXMLElement *link in root.children) {
        if (link.kind != NSXMLElementKind || ![link.localName isEqual:@"Relationship"]) continue;
        if (![CueAttribute(link, @"Type") hasSuffix:notes ? @"/notesSlide" : @"/slide"]) continue;
        NSString *key = CueAttribute(link, @"Id");
        NSString *target = CueAttribute(link, @"Target").stringByRemovingPercentEncoding;
        if (!key.length || result[key] || !target.length || [target containsString:@":"] ||
            [target containsString:@"\\"] || [target hasPrefix:@"//"] ||
            [CueAttribute(link, @"TargetMode").lowercaseString isEqual:@"external"]) return nil;
        NSMutableArray *segments = [NSMutableArray array];
        if (![target hasPrefix:@"/"]) [segments addObjectsFromArray:folder.pathComponents];
        for (NSString *segment in [target componentsSeparatedByString:@"/"]) {
            if (!segment.length || [segment isEqual:@"."]) continue;
            if ([segment isEqual:@".."]) {
                if (!segments.count) return nil;
                [segments removeLastObject];
            } else {
                [segments addObject:segment];
            }
        }
        NSString *resolved = [segments componentsJoinedByString:@"/"];
        if (![resolved hasSuffix:@".xml"] || ![resolved.stringByDeletingLastPathComponent
            isEqual:notes ? @"ppt/notesSlides" : @"ppt/slides"]) return nil;
        result[key] = resolved;
    }
    return result;
}

static NSDictionary *CueSlides(NSString *name, CueParts *parts) {
    NSString *path = @"ppt/presentation.xml";
    NSXMLElement *deck = CueXML(parts[path], @"presentation");
    NSXMLElement *list = CueChild(deck, @"sldIdLst");
    NSDictionary *links = CueRelationships(parts, path, NO);
    if (!list || !links) return CueImportNotice(name, @"PPTX 幻灯片目录损坏，请重新另存。");
    NSMutableArray *warnings = [NSMutableArray array];
    NSMutableString *out = [NSMutableString string];
    NSMutableSet *seen = [NSMutableSet set];
    BOOL readable = NO;
    NSUInteger index = 0;
    for (NSXMLElement *item in list.children) @autoreleasepool {
        if (item.kind != NSXMLElementKind || ![item.localName isEqual:@"sldId"]) continue;
        if (++index > CUE_MAX_SLIDES) return CueImportNotice(name, @"幻灯片超过 " CUE_STR(CUE_MAX_SLIDES) " 张，请拆分。");
        NSString *slide = nil;
        for (NSXMLNode *attr in item.attributes) {
            if ([attr.localName isEqual:@"id"] && attr.prefix.length) slide = links[attr.stringValue];
        }
        NSString *label = [NSString stringWithFormat:@"幻灯片 %lu", (unsigned long)index];
        [out appendFormat:@"%@【%@】\n", index > 1 ? @"\n\n" : @"", label];
        if (!slide || [seen containsObject:slide]) {
            [warnings addObject:[label stringByAppendingString:@" 的引用无效，未读取"]];
            [out appendString:@"引用无效，未读取"];
            continue;
        }
        [seen addObject:slide];
        NSXMLElement *root = CueXML(parts[slide], @"sld");
        NSString *text = CueBody(CueChild(root, @"cSld"), NO);
        if (text.length) {
            readable = YES;
            [out appendString:text];
        } else {
            NSString *reason = root ? @"未读到正文，可能仅含图片或空白" : @"正文缺失或损坏";
            [warnings addObject:[NSString stringWithFormat:@"%@ %@", label, reason]];
            [out appendString:reason];
        }
        NSDictionary *refs = CueRelationships(parts, slide, YES);
        NSString *notePath = refs.count == 1 ? refs.allValues.firstObject : nil;
        NSXMLElement *notes = nil;
        if (notePath && ![seen containsObject:notePath]) {
            [seen addObject:notePath];
            notes = CueXML(parts[notePath], @"notes");
        }
        if (!refs || (refs.count && !CueChild(notes, @"cSld"))) {
            [warnings addObject:[label stringByAppendingString:@" 的备注缺失或损坏"]];
            [out appendString:@"\n【备注】未能读取"];
        } else if (notes) {
            NSString *body = CueBody(CueChild(notes, @"cSld"), NO);
            if (body.length) {
                readable = YES;
                [out appendFormat:@"\n【备注】%@", body];
            }
        }
        if (out.length > 2 * CueImportLimit) return CueImportNotice(name, CueTooLong);
    }
    if (!readable) return CueImportNotice(name, warnings.firstObject ?: @"PPTX 中没有可读取的幻灯片。");
    return CueImported(name, out, warnings);
}

static NSDictionary *CueOffice(NSString *name, NSData *data, BOOL word) {
    const uint8_t ole[] = {0xd0,0xcf,0x11,0xe0,0xa1,0xb1,0x1a,0xe1};
    if (data.length >= sizeof(ole) && !memcmp(data.bytes, ole, sizeof(ole)))
        return CueImportNotice(name, @"可能为加密文件或旧版 Office 格式，请解锁并另存为 DOCX 或 PPTX。");
    NSString *failure;
    CueParts *parts;
    struct archive *zip = archive_read_new();
    @try {
        parts = CueZip(zip, data, word, &failure);
    } @finally {
        if (zip) archive_read_free(zip);
    }
    if (!parts) return CueImportNotice(name, failure);
    if (!word) return CueSlides(name, parts);
    NSXMLElement *body = CueChild(CueXML(parts[@"word/document.xml"], @"document"), @"body");
    if (!body) return CueImportNotice(name, @"DOCX 正文损坏或含不支持的 XML，无法读取。");
    NSString *text = CueBody(body, YES);
    if (!text.length) return CueImportNotice(name, @"DOCX 没有可提取的正文，扫描图片请先进行文字识别。");
    return CueImported(name, text, nil);
}

static NSDictionary *CueReadDocument(NSURL *url) {
    NSString *name = url.lastPathComponent ?: @"", *ext = url.pathExtension.lowercaseString;
    if ([ext isEqual:@"doc"]) return CueImportNotice(name, @"无法可靠读取旧版 DOC，请另存为 DOCX 后重试。");
    if ([ext isEqual:@"ppt"]) return CueImportNotice(name, @"无法可靠读取旧版 PPT，请另存为 PPTX 后重试。");
    BOOL plain = [@[@"txt", @"md", @"markdown"] containsObject:ext];
    if (!plain && ![@[@"pdf", @"docx", @"pptx"] containsObject:ext])
        return CueImportNotice(name, @"支持 MD、TXT、PDF、DOCX 和 PPTX。");

    // 同一描述符校验并限量读取，避免路径替换和特殊文件阻塞后台队列。
    NSString *badFile = @"请确认文件存在且为可读取的本地普通文件。";
    if (!url.isFileURL || !url.fileSystemRepresentation ||
        (url.host.length && ![url.host.lowercaseString isEqual:@"localhost"]))
        return CueImportNotice(name, badFile);
    struct stat original;
    if (lstat(url.fileSystemRepresentation, &original) || !S_ISREG(original.st_mode))
        return CueImportNotice(name, badFile);
    int fd = open(url.fileSystemRepresentation, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return CueImportNotice(name, badFile);
    NSMutableData *data;
    @try {
        struct stat st;
        if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 0 ||
            st.st_dev != original.st_dev || st.st_ino != original.st_ino) return CueImportNotice(name, badFile);
        if (st.st_size > CUE_MAX_FILE_BYTES) return CueImportNotice(name, [NSString stringWithFormat:@"文件超过 %g MB，请拆分后导入。", CUE_MAX_FILE_BYTES / 1048576.]);
        if (plain && st.st_size > (off_t)(4 * CueImportLimit + 3)) return CueImportNotice(name, CueTooLong);
        if (!st.st_size) return CueImportNotice(name, @"文件为空。");
        data = [NSMutableData dataWithLength:(NSUInteger)st.st_size];
        NSUInteger offset = 0;
        while (offset < data.length) {
            ssize_t n = read(fd, (uint8_t *)data.mutableBytes + offset, data.length - offset);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) return CueImportNotice(name, badFile);
            offset += n;
        }
        uint8_t extra;
        if (read(fd, &extra, 1) != 0) return CueImportNotice(name, @"读取期间文件发生变化，请重试。");
    } @finally {
        close(fd);
    }
    if ([ext isEqual:@"pdf"]) return CuePDF(name, data);
    if (!plain) return CueOffice(name, data, [ext isEqual:@"docx"]);
    NSString *text = CueDecodeText(data);
    if (!text) return CueImportNotice(name, @"请使用 UTF-8 或带 BOM 的 UTF-16 纯文本。");
    return CueImported(name, text, nil);
}
