// Only injected into --smoke-codex --bench. No UI, file or device APIs are added to everyday Cue.
async function measure(samples) {
  const until = async (fn, ms=15000)=>{
    const end=performance.now()+ms;
    while (!fn()) {
      if (performance.now()>end) throw Error('wait '+fn);
      await new Promise(resolve=>setTimeout(resolve,22));
    }
  };
  const now=()=>Math.round(performance.now());
  let r, ready=false;
  const receiveUI=window.receive;
  window.receive=m=>{
    receiveUI(m);
    const sample=r;
    if(m.event==='asr' && m.state==='ready') ready=true;
    if(!sample) return;
    if(m.event==='turn'&&m.channel==='system'){
      sample.heard=m.turn.text;
      sample.focus=m.turn.id;
      sample.finalASR=now();
    }
    if(m.event==='benchTail' && m.sid===sid && sample.press==null){
      // 将原生最后一块的发送时刻映射到页面时钟，保留跨桥延迟。
      const tail=m.tailWallMs-performance.timeOrigin;
      if(!Number.isFinite(tail) || tail>performance.now()+2 || tail<sample.start-2){
        sample.failure='原生尾音时间无效';
        return;
      }
      sample.end=Math.round(tail);
      sample.press=now();
      $('ask').click();
      requestAnimationFrame(()=>requestAnimationFrame(()=>{sample.feedback=now()}));
    }
    if(m.event==='pending'&&m.focus) {
      sample.selected=m.focus;
      sample.request=now();
    }
    if(m.event==='preview'||m.event==='result'){
      requestAnimationFrame(()=>requestAnimationFrame(()=>{
        const value=$('headline').textContent;
        if(sample.frames.at(-1)?.[1]!==value)sample.frames.push([now(),value]);
        if(m.event==='result')sample.done=now();
      }));
    }
    if (m.event==='failed') sample.failure=m.message;
  };
  try {
    if(document.hidden)throw Error('计时需要可见窗口，请在屏幕解锁后启动');
    document.addEventListener('visibilitychange',()=>{
      if(document.hidden&&r)send('benchAbort',{message:'计时期间窗口已隐藏，本轮无效'});
    });
    await until(()=>catalog.length>0);
    for(let i=0;i<samples.length;i++){
      const x=samples[i];
      if(i%2===0) {
        if(i){
          $('stop').click();
          await until(()=>phase==='stopped');
          command('reset');
          await until(()=>phase==='setup');
        }
        ready=false;
        options({model:'',effort:''});
        await until(()=>optionCount===0);
        command('start',{source:'system',language:'zh',scope:'system',...opts});
        // WKWebView 从准备窗口移入浮窗时会短暂脱离视图。换窗结束才开始计时。
        await until(()=>phase==='live' && ready && !document.hidden);
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        if(document.hidden)throw Error('样本开始前窗口已隐藏');
      }
      if(document.hidden)throw Error('计时需要可见窗口');
      r={id:x.id,group:x.group,mode:i%2?'warm':'first',frames:[],start:now()};
      send('turn',{speaker:'me',text:'接下来谈新的问题。'+x.context});
      send('benchPlay',{index:i});
      await until(()=>r.failure||r.done,55000);
      send('benchRow',{row:r});
      r=null;
    }
    $('stop').click();
    await until(()=>phase==='stopped');
    send('benchEnd');
  }catch(e) {
    send('benchAbort',{message:String(e)});
  }
}
