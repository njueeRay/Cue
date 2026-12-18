// Bundled synthetic speech only. Neither WebKit nor the disk outside the signed bundle supplies PCM.
static BOOL replayFixture(void (^deliver)(NSString *, NSData *, double)) {
    const NSUInteger frame = 3200;
    NSMutableDictionary *tracks = [NSMutableDictionary dictionary];
    NSUInteger length = 0;
    for (NSString *ch in @[@"system", @"mic"]) {
        NSURL *url = [NSBundle.mainBundle URLForResource:ch withExtension:@"pcm"];
        if (!url) return NO;
        NSData *raw = [NSData dataWithContentsOfURL:url];
        if (raw.length < frame || raw.length > 32000*30 || raw.length % frame || (length && raw.length != length)) return NO;
        tracks[ch] = raw;
        length = raw.length;
    }
    for (NSString *ch in @[@"system", @"mic"]) {
        NSData *raw = tracks[ch];
        deliver(ch, nil, 0);
        for (NSUInteger offset = 0; offset < raw.length; offset += frame) {
            NSData *pcm = [raw subdataWithRange:NSMakeRange(offset, MIN(frame, raw.length-offset))];
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (offset/frame + 1)*100*NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
                const int16_t *samples = pcm.bytes;
                double squares = 0.;
                for (NSUInteger i = 0; i < pcm.length/2; i++) squares += samples[i]*samples[i];
                deliver(ch, pcm, MIN(1., sqrt(squares/(pcm.length/2))/3600.));
            });
        }
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (length/frame+10)*100*NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        deliver(nil, nil, 0);
    });
    return YES;
}
