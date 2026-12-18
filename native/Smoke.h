// Test-only. Use the actual app, file importer, speech recognizer and renderer.
// In smoke mode the host is structurally prevented from opening audio devices.
static NSString *CueFixture(NSURL *root, NSString *name) {
    NSURL *path = [[root URLByAppendingPathComponent:@"build/fixtures05"] URLByAppendingPathComponent:name];
    NSData *data = [NSData dataWithContentsOfURL:path];
    if (!data.length) { NSLog(@"Missing synthetic fixture %@", name); exit(8); }
    return [NSString stringWithFormat:@"send('importData',{name:'%@',data:'%@'});",
            name, [data base64EncodedStringWithOptions:0]];
}

static NSArray *CueSteps(NSURL *root) {
    BOOL online = [NSProcessInfo.processInfo.arguments containsObject:@"--smoke-codex"];
    NSString *set = @"window.probe={events:[],noSearch:0,start:0};window.prior=window.receive;"
    "window.receive=m=>{prior(m);if(!['level','audio'].includes(m.event))probe.events.push(m);"
    "if(m.event==='preview'||m.event==='result'){"
    "let tick=()=>Math.round(performance.now()-probe.start);"
    "if(m.event==='result')probe.finalMs=tick();"
    "else if(!probe.dom&&$('headline').textContent.length)probe.dom={ms:tick(),chars:$('headline').textContent.length,visibility:document.visibilityState};"
    "if(m.event==='preview'&&!probe.firstDeltaMs)probe.firstDeltaMs=tick();"
    "if(document.hidden){probe.hidden=true;return;}"
    "requestAnimationFrame(()=>requestAnimationFrame(()=>{if(document.hidden)return;const len=$('headline').textContent.length;"
    "if(len>=9&&!probe.ms)probe.ms=tick();"
    "if(len>0&&!probe.finalMs&&!probe.visible)probe.visible={ms:tick(),chars:len};}));}};"
    "window.count=k=>probe.events.filter(e=>e.event===k).length;"
    "window.last=k=>probe.events.filter(e=>e.event===k).at(-1);"
    "window.say=s=>{let a=document.getElementById('input');a.value=s;a.dispatchEvent(new Event('input'));document.getElementById('send').click()};"
    "window.begin=()=>{document.getElementById('start').click()};"
    "window.listenNow=()=>{$('remote').value='system';$('mic').value='mic';$('remote').onchange();$('confirmStart').click()};"
    "window.askNow=()=>{probe.start=performance.now();$('ask').click()};";
    NSMutableArray *steps = [NSMutableArray arrayWithObject:@[@"phase==='setup'&&!$('start').disabled", @"home",set]];
    if (online && [NSProcessInfo.processInfo.arguments containsObject:@"--research"]) {
        [steps addObjectsFromArray:@[
          @[@"catalog.length>0",@"",CueFixture(root,@"项目经历.docx")],
          @[@"files.length===1 && !files[0].error",@"",@"say('这是我的简历。我准备面试联发科的 AI SoC 岗位。先只根据材料用一句话说出我定位的瓶颈。')"],
          @[@"count('chatResult')===1 && last('chatResult').text.includes('预处理') && !probe.events.some(e=>e.message==='正在搜索公开资料…')",@"brief",@"say('充分调研适合我的岗位，然后把官网的JD以及你对我每个JD的个人见解和建议都列出来')"],
          @[@"probe.events.some(e=>e.event==='chatProgress' && e.message==='正在搜索公开资料…')",@"researching",@""],
          @[(@"count('chatResult')===2 && (()=>{const has=m=>probe.events.some(e=>e.event==='chatProgress'&&e.message===m);"
             "if(count('chatPreview')<2||!has('正在核对来源…')||!has('检索工具返回了来源地址。')||!document.querySelector('#messages .reply:last-child a[href^=https]')) throw Error('Missing tool evidence or rendered link');"
             "const answer=last('chatResult').text, scope=probe.events.filter(e=>e.message?.startsWith('公开检索范围')).map(e=>e.message).join(' ');"
             "if(!scope.includes('联发科')||/预处理|分段计时|开发板|图像分类|部署/.test(scope)||!answer.includes('联发科')||!/分段计时|预处理|开发板|图像分类|部署/.test(answer)) throw Error('Unexpected scope or missing document context');"
             "const sc=$('main');if(sc.scrollHeight-sc.scrollTop-sc.clientHeight>5)throw Error('The last line is outside the reading area');"
             "return true})()"),@"research",@"document.querySelector('.reply:last-child').scrollIntoView({block:'start'})"],
          @[@"true",@"research-top",@""]
        ]];
        return steps;
    } else if (online && [NSProcessInfo.processInfo.arguments containsObject:@"--files"]) {
        NSString *batch = [@[CueFixture(root,@"项目经历.docx"),CueFixture(root,@"面试.pptx"),CueFixture(root,@"补充.md"),CueFixture(root,@"岗位说明.pdf")] componentsJoinedByString:@""];
        [steps addObjectsFromArray:@[
          @[@"catalog.length>0",@"",@"options({model:'',effort:''})"],
          @[@"optionCount===0",@"",batch],
          @[@"files.length===4 && files.every(f=>!f.error) && !count('chatPending')",@"four",@"say('逐份核对。PDF 末页那块验证板的代号是什么？再摘录 PPT 第 2 页的备注、Word 提到的瓶颈和 Markdown 里的目标。每项一行，开头用文件名加空格和原始页码、幻灯片号或段号。保留原标号，不用表格和代码块。')"],
          @[@"count('chatResult')===1 && last('chatResult').text.includes('TULIP-7319') && last('chatResult').text.includes('冷启动') && last('chatResult').text.includes('预处理') && last('chatResult').text.includes('复测') && /第\\s*3\\s*段/.test(last('chatResult').text)",@"sources",@"[...document.querySelectorAll('.ref')].find(r=>r.textContent.includes('pdf'))?.click()"],
          @[@"$('dialog').open && document.querySelector('#detail mark')?.textContent.includes('36')",@"page36",@"$('close').click();removeFile(ctx.documents.find(d=>d.name.endsWith('pdf')).id)"],
          @[@"ctx.documents.length===3 && !pendingContext",@"",@"say('仅根据现在仍然可用的资料，终面验证板的代号是什么？找不到就直说，没有证据不要猜。')"],
          @[@"count('chatResult')===2 && !last('chatResult').text.includes('TULIP')",@"withdraw",@"$('skills').click();$('skillSearch').value='ai-collaboration-prompts';listSkills()"],
          @[@"$('dialog').open && $('skillList').querySelector('button')!==null",@"skills",@"[...$('skillList').querySelectorAll('button')].find(b=>b.firstChild.textContent==='ai-collaboration-prompts').click();say('请用所选技能，只返回其路由表中第一项对应的 reference 文件名。')"],
          @[@"count('chatResult')===3 && last('chatResult').text.includes('expert-intent-reconstruction.md')",@"skillResult",@""]
        ]];
        return steps;
    }
    if (online) {
        if ([NSProcessInfo.processInfo.arguments containsObject:@"--live-only"]) {
            [steps addObject:@[@"catalog.length>0",@"",@"probe.noSearch=1;$('settings').click()"]];
        } else [steps addObjectsFromArray:@[
          @[@"catalog.length>0", @"", @"say('我准备面试联发科的AI SOC岗位，你可以搜索一下这个岗位的相关要求，然后我们一起准备面试')"],
          @[@"count('chatProgress')>0", @"searching",@""],
          @[@"count('chatResult')===1 && count('chatPreview')>1 && last('chatResult').text.includes('http')",@"search",@"$('settings').click()"]
        ]];
        [steps addObjectsFromArray:@[
          @[@"$('dialog').open&&$('model').options.length>1",@"models",@"$('model').value=catalog.find(m=>m.efforts?.includes('low'))?.id||'';$('model').onchange();$('effort').value='low';$('effort').onchange();$('close').click()"],
          @[@"optionCount===0 && (!opts.model || opts.effort==='low')",@"",CueFixture(root,@"项目经历.docx")],
          @[@"files.length===1&&!files[0].error",@"attachments",@"say('请结合项目经历，模拟一轮技术面试，一次只问一道题。先针对部署问一个简短的问题。')"],
          @[@"count('chatResult')===2-probe.noSearch",@"exercise",@"say('量化是同事做的。我负责板端部署和性能分析。按文档内容，追问我一个具体的问题就好。')"],
          @[@"count('chatResult')===3-probe.noSearch",@"prepare",@"begin()"],
          @[@"$('dialog').open&&!$('setupPanel').hidden",@"setup",@"listenNow()"],
          @[@"phase==='live'&&rows.size>=3&&[...rows.values()].some(t=>t.speaker==='me')&&[...rows.values()].some(t=>t.speaker==='other')",@"dual",@"$('record').click()"],
          @[@"$('dialog').open",@"transcript",@"$('close').click()"],
          @[@"$('question').textContent.includes('量化')",@"",@"askNow()"],
          @[@"count('result')===1&&count('preview')>1&&$('headline').textContent.includes('同事')&&probe.dom&&probe.dom.chars<$('headline').textContent.length&&(probe.ms>0||probe.hidden===true&&document.hidden)",@"live",@"$('stop').click()"],
          @[@"phase==='stopped'&&document.querySelector('.segment')!==null",@"stopped",@"say('只引用本段我实际说过的原话，另起一行说出你刚才建议我怎么回答量化问题。明确区分，尽量简短。')"],
          @[@"count('chatResult')===4-probe.noSearch&&last('chatResult').text.includes('量化') && (()=>{const sc=$('main');if(sc.scrollHeight-sc.scrollTop-sc.clientHeight>5)throw Error('Review ended above last line');return true})()",@"review",@""]
        ]];
    } else {
        [steps addObjectsFromArray:@[
          @[@"!!window.probe",@"",@"begin()"],
          @[@"$('dialog').open",@"setup",@"listenNow()"],
          @[@"phase==='live'&&rows.size>=3&&[...rows.values()].some(t=>t.speaker==='me')&&[...rows.values()].some(t=>t.speaker==='other')&&!count('pending')",@"audio",@"$('record').click()"],
          @[@"$('dialog').open",@"transcript",@"$('close').click();$('liveMore').click();$('fix').click()"],
          @[@"$('dialog').open && $('fixText').value.includes('量化')",@"correction",@"$('fixText').value='模型的量化工作也由你负责吗？';$('saveFix').click()"],
          @[@"count('corrected')===1 && $('question').textContent.includes('量化工作') && !count('pending')",@"corrected",@"$('pause').click()"],
          @[@"phase==='paused'",@"pause",@"$('pause').click()"],
          @[@"phase==='live'&&count('started')===2",@"",@"$('stop').click()"],
          @[@"phase==='stopped'&&document.querySelector('.segment')!==null",@"segment",@"$('start').click()"],
          @[@"phase==='live'&&count('started')===3",@"",@"$('stop').click()"],
          @[@"phase==='stopped'&&document.querySelectorAll('.segment').length===2",@"twosegments",@""]
        ]];
    }
    return steps;
}

static void CueSmokeStep(WKWebView *web, NSURL *root, NSArray *steps, NSUInteger step, int retries) {
    if (step==steps.count) {
        [web evaluateJavaScript:@"JSON.stringify({events:probe.events.filter(m=>['chatProgress','chatResult','chatFailed','turn','corrected','result','stopped'].includes(m.event)),screenMs:probe.ms||null,hiddenDuringStream:!!probe.hidden,firstDOM:probe.dom,firstDeltaMs:probe.firstDeltaMs,visibleBeforeFinal:probe.visible||null,finalMs:probe.finalMs,deltas:count('preview'),chatDeltas:count('chatPreview')})"
            completionHandler:^(NSString *report, NSError *err) {
                BOOL real = [NSProcessInfo.processInfo.arguments containsObject:@"--smoke-codex"];
                BOOL files = [NSProcessInfo.processInfo.arguments containsObject:@"--files"];
                NSURL *p=[root URLByAppendingPathComponent:[NSProcessInfo.processInfo.arguments containsObject:@"--research"]?@"output/v052/research.json":files?@"output/v052/documents.json":[NSProcessInfo.processInfo.arguments containsObject:@"--live-only"]?@"output/v052/live-only.json":real?@"output/v052/online.json":@"output/v052/offline.json"];
                if (err || ![report writeToURL:p atomically:YES encoding:NSUTF8StringEncoding error:nil]) exit(3);
                NSLog(@"Smoke passed %lu", (unsigned long)step); [NSApp terminate:nil];
            }];
        return;
    }
    NSArray *row=steps[step];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 170*NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
        NSString *check = [NSString stringWithFormat:@"(()=>{if(window.probe&&(count('chatFailed')||count('failed')))throw Error('Cue request failed');return (%@)})()",row[0]];
        [web evaluateJavaScript:check completionHandler:^(id ok, NSError *err) {
            if (retries%120==0 && ![ok boolValue]) {
                [web evaluateJavaScript:@"JSON.stringify({pending:count('chatPending'),final:count('chatResult'),updates:count('chatPreview'),links:document.querySelectorAll('.reply:last-child .markdown a').length,steps:count('chatProgress')})" completionHandler:^(NSString *details,__unused NSError *e) {NSLog(@"Smoke progress %@",details);}];
            }
            if (err || retries<=0) {
                NSLog(@"Smoke failed on %lu %@ %@", (unsigned long)step,row[0],err);
                [web evaluateJavaScript:@"JSON.stringify([document.body.innerText.slice(-300),window.probe&&[count('result'),count('preview'),probe.firstDeltaMs,probe.ms,probe.visible,probe.finalMs,document.visibilityState]])"
                    completionHandler:^(NSString *state,__unused NSError *e) {NSLog(@"Smoke state %@",state);exit(3);}];
                return;
            }
            if (![ok boolValue]) { CueSmokeStep(web,root,steps,step,retries-1); return; }
            NSLog(@"Passed %lu %@", (unsigned long)step,row[1]);
            void (^advance)(void) = ^{
                [web evaluateJavaScript:[row[2] stringByAppendingString:@";void 0"] completionHandler:^(__unused id value, NSError *e) {
                    if(e){ NSLog(@"Smoke action error %@",e);exit(4); }
                    CueSmokeStep(web,root,steps,step+1,[NSProcessInfo.processInfo.arguments containsObject:@"--smoke-codex"]?3600:420);
                }];
            };
            if (![row[1] length]) {advance();return;}
            [web evaluateJavaScript:@"[...document.querySelectorAll('#app,header,footer,main,form,dialog')].filter(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+1).map(n=>n.id)"
                completionHandler:^(NSArray *bad, NSError *e){
                    if (e || bad.count) { NSLog(@"Clipping on %@ %@",row[1],bad);exit(6); }
                }];
            [web takeSnapshotWithConfiguration:nil completionHandler:^(NSImage *image, NSError *error) {
                NSURL *target=[root URLByAppendingPathComponent:[NSString stringWithFormat:@"output/v052/%@.png",row[1]]];
                NSData *data=[[NSBitmapImageRep imageRepWithData:image.TIFFRepresentation]
                              representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
                if(error||![data writeToURL:target atomically:YES])exit(5);
                advance();
            }];
        }];
    });
}
static void runSmoke(WKWebView *web, NSURL *root) { CueSmokeStep(web,root,CueSteps(root),0,65); }
