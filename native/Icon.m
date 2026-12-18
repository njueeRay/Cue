#import <AppKit/AppKit.h>

// Render the Cue waveform at native iconset scales. The mark matches the window.
int main(int argc, const char *argv[]) {
    if (argc != 2) return 1;
    @autoreleasepool {
        NSString *dir = [NSString stringWithUTF8String:argv[1]];
        for (NSNumber *side in @[@16, @32, @128, @256, @512]) {
            for (int scale = 1; scale <= 2; scale++) {
                NSInteger px = side.integerValue * scale;
                NSBitmapImageRep *bitmap = [[NSBitmapImageRep alloc] initWithBitmapDataPlanes:NULL
                    pixelsWide:px pixelsHigh:px bitsPerSample:8 samplesPerPixel:4 hasAlpha:YES
                    isPlanar:NO colorSpaceName:NSCalibratedRGBColorSpace bytesPerRow:0 bitsPerPixel:0];
                [NSGraphicsContext saveGraphicsState];
                NSGraphicsContext.currentContext = [NSGraphicsContext graphicsContextWithBitmapImageRep:bitmap];
                NSAffineTransform *transform = [NSAffineTransform transform];
                [transform scaleBy:px/36.0];
                [transform concat];
                NSBezierPath *base = [NSBezierPath bezierPathWithRoundedRect:NSMakeRect(3,3,30,30)
                                                                   xRadius:7.2 yRadius:7.2];
                NSColor *light = [NSColor colorWithSRGBRed:.87 green:.48 blue:.34 alpha:1];
                NSColor *dark = [NSColor colorWithSRGBRed:.70 green:.30 blue:.20 alpha:1];
                [[[NSGradient alloc] initWithStartingColor:dark endingColor:light] drawInBezierPath:base angle:90];
                [NSColor.whiteColor setStroke];
                const CGFloat tops[] = {19,23,27,23,19}, bottoms[] = {16,12,9,15,17};
                for (int i = 0; i < 5; ++i) {
                    NSBezierPath *bar = [NSBezierPath bezierPath];
                    bar.lineWidth = px <= 32 ? 2.65 : 2.35;
                    bar.lineCapStyle = NSLineCapStyleRound;
                    [bar moveToPoint:NSMakePoint(10+4*i,bottoms[i])];
                    [bar lineToPoint:NSMakePoint(10+4*i,tops[i])];
                    [bar stroke];
                }
                [NSGraphicsContext restoreGraphicsState];
                NSString *name = [NSString stringWithFormat:@"icon_%@x%@%@.png",side,side,scale==2?@"@2x":@""];
                NSData *png = [bitmap representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
                if (![png writeToFile:[dir stringByAppendingPathComponent:name] atomically:YES]) return 2;
            }
        }
    }
    return 0;
}
