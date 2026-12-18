'use strict';
const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const show = (id, visible) => { $(id).hidden = !visible; };
const note = message => { text('alert', message || ''); show('alert', !!message); };
function node(tag, value, cls) {
  const el = document.createElement(tag);
  if (value) el.textContent = value;
  if (cls) el.className = cls;
  return el;
}
function icon(name) {
  const wrapper = node('i');
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const use = document.createElementNS(svg.namespaceURI,'use');
  use.setAttribute('href','#i-' + name);
  svg.append(use);
  wrapper.setAttribute('aria-hidden','true');
  wrapper.append(svg);
  return wrapper;
}
for (const el of document.querySelectorAll('[data-i]')) el.replaceWith(icon(el.dataset.i));
function button(value, handler, cls) {
  const el = node('button',value,cls);
  el.type = 'button';
  el.onclick = handler;
  return el;
}
let checking=false, playbackOnly=false, checkStep=0;
let preDemoAuto=false, saveFailed=false, stopWarning='', closing=false, startingAt=0;
let sid = 0, mode = 'meeting', source = 'text', phase = 'setup', auto = false, demo = false;
let focus = 0, serial = 0, rows = [], catalog = [], online = false, resultText = '', busy = false;
let startedAt = 0, selectedHistory = false, action = 'cue', auth = null, modelReady = false;
let toneUntil=0, systemChecked=false, perms = {}, audio = {}, intro = true, tick, previewCount = 0;
const send = (cmd, payload = {}) => window.webkit.messageHandlers.cue.postMessage({cmd, sid, ...payload});
const title = () => mode === 'meeting' ? '会议' : '面试';
const engineName = id => (catalog.find(x=>x.id===id)?.name || id || '本地提示');
const laneNames = {mic:'麦克风',system:'系统声音'};
const lanes = src => src==='text' ? [] : src==='both' ? ['system','mic'] : [src];
const effortNames = {none:'关闭', minimal:'极低', low:'低', medium:'中',high:'高', xhigh:'超高', max:'最高',ultra:'极高',persistent:'持续'};
const sampleData = {
  meeting:{goal:'确定首批交付范围',notes:'第一批交付包含登录和订单查询，周五可验收。\n批量导出仍需评估。',
    turns:[['other','客户希望下周一开始试用。'],['me','我建议把交付拆成两批。'],['other','那第一批周五能交付哪些功能？']]},
  interview:{goal:'讲清一次技术选型',notes:'订单查询项目中，我用慢查询日志定位索引缺失。\n团队决定优先修复索引，暂缓扩容。',
    turns:[['other','我们接着聊聊你负责的项目。'],['me','我参与过订单查询的性能优化。'],['other','当时你怎么选择订单查询的优化方案？']]}
};
function page(which) {
  for (const id of ['setup','session','archive']) show(id,which===id);
  show('library', which==='setup');
  show('compact', which==='session' && phase==='live');
  show('timer', which==='session' && phase==='live');
  if (which!=='session') text('scene','');
}
function scene(value) {
  mode = value;
  const meeting = mode === 'meeting';
  $('meeting').setAttribute('aria-pressed',meeting);
  $('interview').setAttribute('aria-pressed',!meeting);
  text('welcome',meeting?'今天想聊些什么？':'这次面试，想突出什么？');
  $('goal').placeholder = meeting ? '给这场会议定个目标' : '目标岗位或想展示的优势';
  $('notes').placeholder = meeting ? '补充背景、关键数字或待确认的分歧（选填）' : '分段标注「岗位要求」和「我的经历」，便于区分资料';
  text('goLabel','开始'+title());
}
function trigger(value) {
  auto=value;
  $('auto').checked=value;
  $('manual').setAttribute('aria-pressed',!value);
  $('automatic').setAttribute('aria-pressed',value);
  consent();
}
function checks() {
  const src=$('source').value;
  const mic=$('checkMic'), sys=$('checkSystem');
  show('checks',src!=='text');
  $('language').disabled=src==='text';
  $('inspect').disabled=src==='text' || $('start').disabled;
  mic.hidden=!lanes(src).includes('mic');
  sys.hidden=!lanes(src).includes('system');
  mic.className=perms.mic==='granted'?'good':perms.mic==='denied'?'bad':'';
  mic.textContent='麦克风'+({granted:'已授权',denied:'未授权'}[perms.mic]||'待授权');
  sys.textContent=systemChecked?'已检测到系统声音':'系统声音待试音'; sys.className=systemChecked?'good':'';
  consent();
}
function consent() {
  const net=$('engine').value;
  const hint={mic:'本机转写，发言统一标为「现场」。',text:'',system:'本机转写所有应用的播放声音。',both:'本机转写麦克风和各应用声音，建议戴耳机。'}[$('source').value];
  const ai=net ? (auto?'自动及手动回答、复盘':'提问或复盘')+'会向 Codex 发送相关转写、目标和资料片段，计入用量。':'本地提示不联网。';
  const save=($('keep').checked?'仅在本机保存转写和问答，不存录音。':'本机不保留会话。')+(net?'服务端留存依账户设置。':'');
  const language=$('source').value!=='text' && $('language').value==='en'?'英语转写，中文提示。':'';
  text('consent',hint+language+ai+save);
}
function efforts(selector, input, current='') {
  const selected=catalog.find(row=>row.id===$(selector).value);
  const choices=selected?.efforts||[];
  $(input).replaceChildren(...choices.map(x=>new Option(effortNames[x]||x,x)));
  $(input).value=[current,'none','minimal','low','medium',...choices].find(x=>x && choices.includes(x))||'';
  show(input,choices.length>0);
  if(input==='effort') {
    show('inference',!!selected);
    text('engineHint',choices.length?'Codex · 分句显示':'Codex · 使用默认强度');
    show('quick',!selected&&catalog.length>0);
    show('refresh',!!selected||catalog.length===0);
  }
}
function listModels(items) {
  modelReady=true;
  $('startCheck').disabled=false;
  text('startCheck',items.length?'开始真机测试':'仅测试本地声音');
  catalog=items;
  const rank=id=>['spark','nano','mini','luna','sol'].findIndex(part=>id.toLowerCase().split('-').includes(part));
  const preferred=items.filter(m=>rank(m.id)>=0).sort((a,b)=>rank(a.id)-rank(b.id))[0]||items.find(x=>x.default)||items[0];
  $('quick').dataset.model=preferred?.id||'';
  $('quick').title=preferred?'选用 '+preferred.name+' 和最低可用推理强度':'';
  const prev=$('engine').value, intensity=$('effort').value;
  $('engine').replaceChildren(new Option('本地提示',''),...items.map(m=>new Option(m.name+(m===preferred?' · 快捷选择':''),m.id)));
  if(items.some(x=>x.id===prev)) $('engine').value=prev;
  efforts('engine','effort',intensity);
  text('refresh',items.length?'刷新':auth?'重试 Codex':'Codex 未登录 · 重试');
  $('refresh').disabled=false;
  $('refresh').title=items.length?'刷新模型列表':'请检查 Codex CLI 的 ChatGPT 登录状态后重试';
  if(phase==='live') controls();
  if(phase==='setup' && auth && !items.length) note('模型列表暂不可用。可重试，或直接用本地提示。');
  consent();
}
function start(sample) {
  if (phase!=='setup') return;
  if(sample) preDemoAuto=auto;
  phase='starting'; note(''); demo=sample;
  const data=sampleData[mode];
  const model=demo?'':$('engine').value;
  const automated=demo||auto;
  send('start',{mode,source:demo?'text':$('source').value,language:$('language').value,
    auto:automated,auto_codex:automated&&!!model,online:!!model,model,effort:$('effort').value,
    keep:!demo&&$('keep').checked,goal:demo?data.goal:$('goal').value,notes:demo?data.notes:$('notes').value});
}
function compact(value) {
  document.body.classList.toggle('tight',value);
  text('sizeLabel',value?'展开':'小窗');
  send('compact',{value});
}
function clock() {
  const elapsed=Math.floor((Date.now()-startedAt)/1000);
  text('timer',String(Math.floor(elapsed/60)).padStart(2,'0')+':'+String(elapsed%60).padStart(2,'0'));
  for (const ch of lanes(source)) {
    const item=audio[ch];
    if (item?.state==='connecting' && !item.waiting && Date.now()-item.last>6500) {
      item.waiting=true; text('state-'+ch,'等待接通'); repair();
    }
    if (item?.state!=='running') continue;
    const now=Date.now();
    if (now-item.frame>2800) {
      setLane(ch,'stall','长时间没有收到音频帧，检查设备后重试。');
    } else if(now-item.last>8000 && !item.silent) {
      item.silent=true; text('state-'+ch,item.heard?'暂时安静':'暂无声音');
      for(const bar of item.bars) bar.classList.remove('lit');
      if(!item.heard || phase==='testing') repair();
    }
  }
}
function testSound() {
  if(phase!=='setup')return;
  phase='testing'; source=$('source').value; startedAt=Date.now();
  if(source==='text') {phase='setup';return;}
  note(''); page('session'); text('scene','试音'); show('timer',true);
  text('testHelp',source==='mic'?'请对着麦克风说一句话。':source==='system'?'请播放一段能听见的声音。':'戴好耳机，播放一段声音，再对着麦克风说一句话。');
  for(const id of ['testIntro','testFooter']) show(id,true);
  for(const id of ['answer','actions','compose','live','record','turns','ended']) show(id,false);
  toneUntil=0; $('endTest').disabled=false;
  show('tone',source!=='mic'); $('tone').disabled=true;
  makeLanes(); testSummary(); clock(); tick=setInterval(clock,500);
  send('testSound',{source});
}
function testSummary() {
  const all=Object.keys(audio), heard=all.filter(c=>audio[c].heard && !audio[c].silent && audio[c].state==='running');
  if(audio.system?.reference && !heard.includes('system') && audio.system.state==='running'){
    text('testSummary','检测到测试时段的声音，请再播放实际内容。');
    return;
  }
  text('testSummary',heard.length===all.length?(all.length===2?'两路都已收到声音。':'已收到声音。'):
    heard.length?'还需确认'+laneNames[all.find(c=>!heard.includes(c))]+'。':'等待声音信号…');
}
function makeLanes() {
  audio={};
  $('channels').replaceChildren(); $('diagnosis').replaceChildren();
  show('channels',source!=='text'); show('diagnosis',false); show('flush',false);
  for(const ch of lanes(source)) {
    const row=node('div','','lane'), label=node('small','准备中'), meter=node('div','','meter');
    row.id='lane-'+ch; label.id='state-'+ch;
    for(let i=0;i<9;i++) meter.append(node('span'));
    row.append(icon(ch),node('b',laneNames[ch]),label,meter);
    $('channels').append(row);
    audio[ch]={state:'loading',bars:meter.children};
  }
}
function setLane(ch,state,message='') {
  const item=audio[ch]; if(!item) return;
  Object.assign(item,{state,message,last:Date.now(),frame:Date.now(),silent:false,heard:false,reference:false,waiting:false});
  if(ch==='system'&&phase==='testing') $('tone').disabled=state!=='running';
  if(playbackOnly && state==='running') {
    text('instruction','已接通系统声音，正在对比浏览器与本机播放。');
    send('marker',{name:'video'});
  } else if(checking&&!playbackOnly&&phase==='live'&&checkStep===0&&state==='running') {
    $('nextStep').disabled=false;
    if(Object.values(audio).every(x=>x.state==='running')) {
      checkStep=1; send('marker',{name:'video'});
      text('instruction','现在播放视频 8 秒，然后暂停。');
    } else text('instruction','等待另一路连接，若失败可重试或直接继续。');
  }
  const fail=['error','ended','stall'].includes(state);
  $('lane-'+ch).className='lane '+(fail?'error':state);
  $('lane-'+ch).title=message;
  text('state-'+ch,({connecting:'正在连接',running:'已连接',stall:'没有数据',ended:'已断开',error:'未连接'})[state]||'准备中');
  for(const el of item.bars) el.className='';
  repair();
}
function level(ch,value) {
  const item=audio[ch];
  if(!item || !['running','stall'].includes(item.state)) return;
  if(item.state==='stall') setLane(ch,'running');
  item.frame=Date.now();
  if(value>.041) {
    const reference=phase==='testing' && item.frame<toneUntil;
    if(reference) {
      // 外放的测试音也可能被麦克风拾取。电平仍显示，两路均不据此判定通过。
      if(!item.reference){
        item.reference=true; text('state-'+ch,'测试音时段'); testSummary();
      }
    } else if(!item.heard || item.silent || item.reference) {
      const initial=item.silent;
      item.silent=false; item.reference=false; item.heard=true; text('state-'+ch,'已收到声音');
      if(initial) repair();
      else if(phase==='testing') testSummary();
    }
    if(!reference) item.last=item.frame;
  }
  const bars=value<.015?0:Math.ceil(Math.sqrt(value)*9);
  for(let i=0;i<9;i++) item.bars[i].classList.toggle('lit',i<bars);
}
function repair() {
  const box=$('diagnosis'); box.replaceChildren();
  for(const [ch,item] of Object.entries(audio)) {
    if(item.waiting) {
      const msg=ch==='system'?'等待系统声音。若 macOS 请求录制权限，请允许 Cue 仅录制系统音频。':'等待麦克风。请查看 macOS 是否请求访问权限。';
      const tip=node('div','','repair');
      tip.append(node('span',msg),button('设置',()=>send('settings',{channel:ch})));
      box.append(tip); continue;
    }
    if(!['error','ended','stall'].includes(item.state) &&
       (!item.silent || (item.heard && phase!=='testing'))) continue;
    const row=node('div','','repair');
    let msg=ch==='system'?'系统声音未连接，检查「仅系统音频录制」。':'麦克风未连接，检查授权和输入设备。';
    if(item.silent) msg=ch==='system'?'系统通道已连接，尚未收到声音。请检查网页静音和播放设备。':'麦克风已连接，尚未听到发言。';
    if(item.silent && item.heard) msg=laneNames[ch]+'已安静 8 秒。可再试一次，观察电平。';
    if(item.state==='stall') msg=laneNames[ch]+'没有传入数据，请重连。';
    const hint=node('span',msg);
    hint.title=item.message||'';
    row.append(hint);
    if(item.message && !item.silent) {
      row.append(button('详情',()=>{hint.textContent=hint.textContent===msg?item.message:msg;}));
    }
    row.append(button('设置',()=>send('settings',{channel:ch})));
    row.append(button('重试',()=>{setLane(ch,'connecting');send('retry',{channel:ch});}));
    box.append(row);
  }
  show('diagnosis',!!box.children.length);
  if(phase==='testing') {testSummary();return;}
  show('flush',Object.values(audio).some(x=>x.state==='running'));
  if (intro && !rows.length) idle();
}
function idle() {
  let value=auto?'问题说完后，自动生成回答。':'听到问题后，按 ⌘ ↵ 获取回答。';
  let hint=source==='both'?'对方和我的发言将按声源分别显示。':'发言将按时间显示在这里。';
  const states=Object.values(audio);
  if (source==='text') {
    value='输入对方的问题，回车加入对话。'; hint='可在下方切换「对方」或「我」。';
  } else if(states.some(x=>x.waiting)) {
    value=states.some(x=>x.state==='running')?'已接通的声道会继续转写。':'正在等待音频设备接通。';
    hint='可手动补充发言。';
  } else if(states.some(x=>['connecting','loading'].includes(x.state))) {
    value='正在准备语音识别…'; hint='准备好后，每路声音会单独显示连接状态。';
  } else if(!states.some(x=>x.state==='running')) {
    value='当前没有音频输入，可在下方补充问题。'; hint='恢复声音后，转写会接着显示在这里。';
  } else if(source==='both' && audio.system?.state!=='running') {
    value='麦克风可用。对方的问题请先手动输入。'; hint='当前仅转写你的发言。也可以点选原话提问。';
  } else if(source==='both' && audio.mic?.state!=='running') {
    value='正在听对方的声音，你的发言可以手动补充。';
  }
  clearCard(value);
  text('empty',hint);
}
function clearCard(value) {
  $('answer').className='waiting';
  text('kind',rows.length?'本轮问题':'对话提示'); text('provider','');
  text('headline',value); $('points').replaceChildren();
  for(const id of ['quote','warning','copy','cancel']) show(id,false);
  text('quote',''); text('warning',''); resultText=''; busy=false;
}
function choose(id) {
  const row=rows.find(t=>t.id===id);
  focus=row?row.id:0; show('subject',!!row);
  text('question',row?.text||''); $('question').title=row?.text||''; text('role',row?.label||'');
  for(const item of $('turns').children) item.classList.toggle('active',item.dataset.id===String(focus));
  $('answer').scrollTop=0;
}
function controls() {
  const allowed=phase==='live'&&(rows.length || $('sentence').value.trim().length);
  $('ask').disabled=$('follow').disabled=!allowed;
  show('connect',!demo && !online && catalog.length>0);
  text('askLabel',online?'问 Codex':'给我提示');
}
function append(turn,channel,end) {
  intro=false; show('empty',false);
  const label=turn.speaker==='room'?'现场':turn.speaker==='me'?'我':'对方';
  const row=button('',()=>{if(phase==='live') send('ask',{id:turn.id,action:'cue'});},'turn');
  row.dataset.id=String(turn.id);
  row.append(node('span',label),node('span',turn.text,'words'),node('time',$('timer').textContent));
  row.classList.toggle('mine',turn.speaker==='me');
  const box=$('turns');
  const bottom=box.scrollHeight-box.clientHeight-box.scrollTop<30;
  row.dataset.end=String(end);
  const next=Array.from(box.querySelectorAll('.turn')).find(el=>Number(el.dataset.end)>end);
  box.insertBefore(row,next||null); rows.push({...turn,label});
  if(rows.length>300) {
    const expired=rows.shift();
    box.querySelector('[data-id="'+expired.id+'"]')?.remove();
  }
  if(bottom) box.scrollTop=box.scrollHeight;
  if(!focus || focus<rows[0].id) {
    serial=0; choose(turn.id); clearCard('已收到发言。点选原话或按 ⌘ ↵ 提问。');
  }
  text('count','实时转写 · '+turn.id);
  controls();
}
function present(data,ms,stage) {
  const draft=stage==='draft', partial=stage==='preview';
  busy=draft||partial;
  if(partial) previewCount++;
  $('answer').className=partial?'streaming':'';
  const name=engineName($('liveEngine').value);
  text('provider',draft?'本地提示 · 等待 Codex':partial?'Codex · 正在回答':
    (data.provider==='codex'?'Codex':'本地提示')+(ms>100?' · '+(ms/1000).toFixed(1)+' 秒':''));
  $('provider').title=name;
  // Keep short Chinese clauses together when the window has room.
  const chunks=data.headline.match(/[^，。？！；、]+[，。？！；、]?|./gu)||[];
  $('headline').replaceChildren(...chunks.map(part=>node('span',part,part.length<=15?'clause':'')));
  const points=data.points.filter(p=>!data.source||!/^(可引用|参考)「/.test(p));
  $('points').replaceChildren(...points.map(p=>node('li',p)));
  text('quote',data.source?'资料  '+data.source:'');
  show('quote',!!data.source&&!data.headline.includes(data.source));
  text('warning',data.warning||''); show('warning',!!data.warning);
  show('copy',!busy); show('cancel',busy);
  resultText=busy?'':[data.headline,...points].join('\n');
  if(action==='recap') $('recap').disabled=busy;
}
function liveSelection(model,effort) {
  $('liveEngine').replaceChildren(new Option('本地提示',''),...catalog.map(m=>new Option(m.name,m.id)));
  $('liveEngine').value=model;
  $('liveEngine').disabled=!model;
  efforts('liveEngine','liveEffort',effort);
}
function options() {
  const model=$('liveEngine').value;
  send('options',{auto,auto_codex:auto&&!!model,online:!!model,model,effort:$('liveEffort').value});
}
function setupLive(msg) {
  phase='live'; rows=[]; serial=0; intro=true; previewCount=0;
  source=msg.source; online=msg.online; trigger(msg.auto); focus=0;
  page('session'); startedAt=Date.now(); clearInterval(tick);
  document.body.classList.toggle('typing',source==='text');
  saveFailed=false; stopWarning=''; show('retrySave',false);
  text('scene',title()+(demo?'示例':source==='text'?' · 文字':'')+(msg.keep?' · 保存文字':''));
  for(const id of ['actions','compose','live','record','turns']) show(id,true);
  show('ended',false); show('echo',false); $('stop').disabled=false; $('tinyStop').disabled=false;
  $('turns').replaceChildren(node('p','','empty')); $('turns').firstElementChild.id='empty';
  text('count','实时转写'); text('guide','点选原话提问');
  liveSelection(online?msg.model:'',msg.effort);
  makeLanes(); choose(0); controls(); idle(); clock(); tick=setInterval(clock,500);
  if(checking) {
    show('checkStep',true); text('scene','真机测试');
    text('instruction','先允许麦克风和系统声音，等待两路连接。');
    $('nextStep').disabled=true;
    $('reset').onclick=()=>send('finishCheck');
    text('reset','完成测试');
    if(playbackOnly) {
      text('scene','播放对照测试'); show('nextStep',false);
      text('instruction','仅检查系统声音，本机转写，22 秒后停止。');
    }
  }
  if(demo) for(const [speaker,value] of sampleData[mode].turns) send('turn',{speaker,text:value});
  if(closing) stop();
}
function stop() {
  if(phase!=='live')return;
  $('approve').close(); phase='stopping'; serial=0; clearInterval(tick); compact(false);
  $('stop').disabled=$('tinyStop').disabled=true; text('scene','正在结束…');
  show('timer',false); show('compact',false); send('stop');
}
function resetUI() {
  phase='setup'; note(''); compact(false); clearInterval(tick);
  rows=[]; serial=0; focus=0; resultText=''; online=false; intro=true; audio={};
  $('sentence').value=''; $('speaker').value='other';
  if(!demo) {
    systemChecked=false;
    $('goal').value=''; $('notes').value=''; $('keep').checked=false; $('engine').value='';
    efforts('engine','effort');
  }
  trigger(demo&&preDemoAuto); demo=false; closing=false; saveFailed=false;
  for(const id of ['turns','entries','channels','diagnosis']) $(id).replaceChildren();
  $('notes').oninput(); choose(0); clearCard(''); page('setup');
  $('setup').scrollTop=0; send('permissions');
  startingAt=performance.now();
}
function saveStatus(failed) {
  saveFailed=failed;
  show('retrySave',failed); $('retrySave').disabled=false;
  if(failed) text('guide','本次记录未保存');
  note([stopWarning,failed?'保存失败。文字仍在本场，可重试保存。':''].filter(Boolean).join(' '));
}
function retrySave() {
  if(!saveFailed || phase!=='stopped' || $('retrySave').disabled) return;
  $('retrySave').disabled=true; send('retrySave');
}
function historyList(items) {
  page('archive'); note(''); selectedHistory=false; text('archiveTitle','本机记录');
  const box=$('entries'); box.replaceChildren();
  if(!items.length) {
    const empty=node('div','','empty');
    empty.append(icon('clock'),node('h2','还没有对话记录'),node('p','在首页开启「结束后保存文字记录」，本场转写和问答就会保存在这台 Mac 上。'));
    box.append(empty);
  }
  for(const row of items) {
    const view=button('',()=>send('read',{id:row.id}),'view');
    const desc=node('span');
    desc.append(node('b',row.mode==='meeting'?'会议':'面试'),node('small',row.created+'  ·  '+row.count+' 条发言'));
    view.append(icon(row.mode==='meeting'?'people':'bag'),desc);
    const entry=node('div','','entry');
    const remove=button('删除',()=>{
      if(remove.textContent==='确认删除') { send('delete',{id:row.id}); return; }
      remove.textContent='确认删除'; setTimeout(()=>{remove.textContent='删除';},3000);
    });
    entry.append(view,remove);
    box.append(entry);
  }
}
function historyItem(record) {
  selectedHistory=true;
  text('archiveTitle',(record.mode==='meeting'?'会议':'面试')+' · '+record.created);
  const box=$('entries'); box.replaceChildren();
  const grouped=new Map();
  for(const a of record.answers) {
    if(!grouped.has(a.focus)) grouped.set(a.focus,[]);
    grouped.get(a.focus).push(a);
  }
  for(const t of record.turns) {
    const line=node('div','','saved');
    line.append(node('small',t.speaker==='me'?'我':t.speaker==='room'?'现场':'对方'),node('p',t.text));
    for(const a of grouped.get(t.id)||[]) {
      const r=a.result;
      const answer=node('aside');
      answer.append(icon('mark'),node('small',(a.action==='followup'?'追问':'回答')+' · '+(r.provider==='codex'?'Codex':'本地提示')),
        node('p',[r.headline,...r.points].join('\n')));
      line.append(answer);
    }
    box.append(line);
  }
}
window.receive=msg=>{
  if(msg.event==='fatal') {
    $('approve').close(); phase='error'; clearInterval(tick); text('scene','连接中断'); note(msg.message);
    for(const el of document.querySelectorAll('button,input,select,textarea')) el.disabled=true;
    return;
  }
  if(phase==='error'||msg.sid<sid) return;
  if(msg.sid!==undefined) sid=msg.sid;
  if(['preview','draft','result','failed'].includes(msg.event) &&
    (!serial || msg.serial!==serial || (action!=='recap' && msg.focus!==focus)))return;
  switch(msg.event) {
    case 'checkIntro':
      checking=true; playbackOnly=msg.playbackOnly;
      document.body.classList.add('checking');
      if(playbackOnly) {
        $('setup').inert=true;
        note('3 秒后检查系统声音，不打开麦克风。关闭窗口可取消。');
        setTimeout(()=>{if(phase==='setup') start(false);},3000);
      } else $('beginCheck').showModal();
      break;
    case 'permissions': perms=msg; checks(); break;
    case 'hello': $('start').disabled=$('sample').disabled=false; checks(); break;
    case 'auth': auth=msg.available; break;
    case 'models': listModels(msg.items); break;
    case 'import': {
      const added=msg.text.trim(), combined=[$('notes').value.trim(),added].filter(Boolean).join('\n');
      if(!added) note('请选用 UTF-8 编码的 TXT 或 Markdown 文件，大小不超过 256 KB。');
      else if(combined.length>4000) note('资料超过 4000 字，请粘贴最相关的几段。');
      else { note(''); $('notes').value=combined; $('notes').oninput(); }
      break;
    }
    case 'started': setupLive(msg); break;
    case 'closeRequest':
      $('discard').close(); closing=true;
      if(phase==='stopped') retrySave();
      else if(phase==='live') stop();
      break;
    case 'asr':
      if(phase!=='live')break;
      if(msg.state==='error') {
        note(msg.message); source='text'; document.body.classList.add('typing'); makeLanes(); if(!rows.length) idle();
        text('scene',title()+' · 文字');
      } else if(msg.state==='warning') note(msg.message);
      break;
    case 'testEnded':
      if(phase!=='testing') break;
      clearInterval(tick); phase='setup';
      for(const id of ['testIntro','testFooter']) show(id,false);
      show('answer',true); page('setup');
      if(audio.system) systemChecked=audio.system.heard&&!audio.system.silent&&audio.system.state==='running';
      checks();
      audio={}; break;
    case 'audio': if(phase==='live'||phase==='testing') setLane(msg.channel,msg.state,msg.message); break;
    case 'level': if(phase==='live'||phase==='testing') level(msg.channel,msg.value); break;
    case 'echo': show('echo',true); break;
    case 'turn': append(msg.turn,msg.channel,msg.end); break;
    case 'cleared':
      serial=0; choose(msg.focus);
      clearCard(msg.reason || (auto?'已收到。可点选原话主动提问。':'按 ⌘ ↵ 回答这句，或点下方「追问」。'));
      break;
    case 'pending':
      if(phase!=='live'&&phase!=='stopped') break;
      if(msg.action!=='recap' && !rows.some(t=>t.id===msg.focus)) break;
      action=msg.action; serial=msg.serial; previewCount=0; choose(action==='recap'?0:msg.focus);
      clearCard('正在整理…'); busy=true; $('answer').className='';
      text('kind',{cue:'建议回答',followup:'可以追问',recap:title()+'复盘'}[action]);
      show('cancel',msg.online);
      if(action==='recap') $('recap').disabled=true;
      break;
    case 'draft': case 'preview': case 'result':
      present(msg.result,msg.ms,msg.event);
      if(checking && msg.event==='preview' && previewCount===1) {
        requestAnimationFrame(()=>send('marker',{name:'stream'}));
      }
      if(checking && msg.event==='result') {
        text('instruction',msg.result.provider==='codex'?'已收到 Codex 回答，可结束测试。':'已收到本地提示，检查模型状态。');
        requestAnimationFrame(()=>send('marker',{name:'render'}));
      }
      if(msg.event==='result') serial=0;
      break;
    case 'cancelled':
      serial=0; clearCard('已停止生成。'); $('recap').disabled=false; break;
    case 'options':
      serial=0; online=msg.online; trigger(msg.auto); controls();
      liveSelection(online?msg.model:'',msg.effort);
      if(busy) clearCard('已切换设置，可重新提问。');
      else if(rows.length&&!resultText) clearCard(auto?'将自动回答接下来的完整问题。':'手动模式，按 ⌘ ↵ 提问。');
      else if(!rows.length) idle();
      break;
    case 'draining':
      show('checkStep',false);
      phase='draining'; serial=0; clearInterval(tick); compact(false);
      for(const id of ['channels','diagnosis','compact','actions','live','compose','flush','timer']) show(id,false);
      choose(0); clearCard('正在接收最后一段转写…'); break;
    case 'stopped':
      if(checking) send('marker',{name:'released'});
      phase='stopped'; serial=0; text('scene',title()+'已结束'); show('ended',true);
      for(const r of $('turns').querySelectorAll('button')) r.disabled=true;
      text('count','本场转写 · '+msg.count);
      text('guide',msg.saved?'已保存文字记录':'返回后清空本场内容');
      $('recap').disabled=!msg.count;
      text('recap',online?'Codex 复盘':'生成复盘');
      choose(0); clearCard(msg.count?'本场共 '+msg.count+' 条发言。':'没有收到发言。');
      text('kind',msg.count>60?'复盘取最近 60 条':'本场结束');
      stopWarning=[msg.timeout?'收尾超时，可能有部分发言未转写。':'',
        msg.asr_issues?'识别或音频中断 '+msg.asr_issues+' 次，转写可能不完整。':''].filter(Boolean).join(' ');
      saveStatus(msg.save_failed); closing=false;
      break;
    case 'saveResult':
      saveStatus(!msg.saved); closing=false;
      if(msg.saved) text('guide','已保存文字记录');
      break;
    case 'reset': resetUI(); break;
    case 'history': historyList(msg.items); break;
    case 'record': historyItem(msg.record); break;
    case 'notice': note(msg.message); break;
    case 'failed': serial=0; clearCard(msg.message); $('recap').disabled=false; break;
  }
};
$('leaveCheck').onclick=()=>send('finishCheck');
$('beginCheck').oncancel=e=>{e.preventDefault();send('finishCheck');};
$('startCheck').onclick=()=>{
  $('beginCheck').close();
  if(catalog.length) $('quick').click();
  trigger(true); start(false);
};
$('nextStep').onclick=()=>{
  if(phase!=='live')return;
  if(checkStep<2) {
    checkStep=2;send('marker',{name:'mic'});
    text('instruction','请说「我来负责订单查询，周五可以验收。」停顿两秒后点右侧。');
    text('nextStep','播放测试题');
  } else if(checkStep===2) {
    checkStep=3; send('marker',{name:'reference'}); send('play');show('nextStep',false);
    text('instruction','正在播放测试题。请保持安静，等候回答。');
  }
};
$('meeting').onclick=()=>scene('meeting');
$('interview').onclick=()=>scene('interview');
$('import').onclick=()=>send('import');
$('start').onclick=e=>{
  if(e.isTrusted && e.detail>0 && (e.detail>1 || (startingAt && performance.now()-startingAt<450)))return;
  start(false);
};
$('sample').onclick=()=>start(true);
$('library').onclick=()=>send('history');
$('back').onclick=()=>{if(selectedHistory) send('history'); else { $('entries').replaceChildren(); page('setup'); }};
$('notes').oninput=()=>{
  const n=$('notes').value.length;
  text('length',n+' / 4000'); show('length',n>0);
};
$('source').onchange=()=>{systemChecked=false;checks();}; $('keep').onchange=consent;
$('language').onchange=consent;
$('inspect').onclick=testSound;
$('tone').onclick=()=>{
  if(phase!=='testing'||audio.system?.state!=='running')return;
  toneUntil=Date.now()+2000;
  for(const [ch,item] of Object.entries(audio)){
    item.heard=false; item.reference=false; item.silent=false;
    if(item.state==='running'){
      text('state-'+ch,'等待测试音');
      item.last=Date.now();
    }
  }
  repair(); send('tone');
};
$('endTest').onclick=()=>{ $('endTest').disabled=true; send('endTest'); };
$('manual').onclick=()=>trigger(false);
$('automatic').onclick=()=>trigger(true);
$('quick').onclick=()=>{ $('engine').value=$('quick').dataset.model; $('engine').onchange(); };
$('refresh').onclick=()=>{ note(''); $('refresh').disabled=true; text('refresh','检查 Codex'); send('models'); };
$('engine').onchange=()=>{efforts('engine','effort'); consent();};
$('connect').onclick=()=>{
  if(phase!=='live'||!catalog.length||online||demo) return;
  $('pickModel').replaceChildren(...catalog.map(m=>new Option(m.name,m.id)));
  $('pickModel').value=$('quick').dataset.model;
  efforts('pickModel','pickEffort');
  text('share',(auto?'已开启自动回答，新问题也会触发调用。':'手动模式下，提问或复盘时才发送。')+
    'Codex 会收到本场相关转写（含之前的发言）、目标和资料片段，消耗账户用量。音频留在本机。');
  $('approve').showModal();
  $('stay').focus();
};
$('pickModel').onchange=()=>efforts('pickModel','pickEffort');
$('stay').onclick=()=>$('approve').close();
$('agree').onclick=()=>{
  $('approve').close();
  if(phase==='live'&&!online&&$('pickModel').value) {
    send('enableCodex',{model:$('pickModel').value,effort:$('pickEffort').value});
  }
};
$('liveEngine').onchange=()=>{efforts('liveEngine','liveEffort'); options();};
$('liveEffort').onchange=options;
$('auto').onchange=()=>{auto=$('auto').checked;options();};
$('auto').title='仅为接下来识别出的完整问题生成回答。选用 Codex 时会发送相关上下文并消耗用量。';
function submitTurn(request) {
  if(phase!=='live' || $('approve').open || checking)return;
  const value=$('sentence').value.trim();
  if(value) {
    send('turn',{speaker:$('speaker').value,text:value,action:request});
    $('sentence').value=''; controls();
    if(source!=='text') document.body.classList.remove('typing');
  } else if(request && focus) send('ask',{action:request,id:focus});
}
$('sentence').oninput=()=>{
  controls(); document.body.classList.toggle('typing',source==='text'||!!$('sentence').value.trim());
};
$('ask').onclick=()=>submitTurn('cue');
$('follow').onclick=()=>submitTurn('followup');
$('cancel').onclick=()=>{serial=0;send('cancel');};
$('compact').onclick=()=>compact(!document.body.classList.contains('tight'));
$('flush').onclick=()=>send('flush');
$('stop').onclick=$('tinyStop').onclick=stop;
$('recap').onclick=e=>{
  if(phase==='stopped' && !(e.isTrusted && e.detail>1)) send('ask',{action:'recap'});
};
$('copy').onclick=()=>{
  if(!resultText)return;
  send('copy',{text:resultText}); text('copy','已复制');
  setTimeout(()=>$('copy').replaceChildren(icon('copy')),1400);
};
$('retrySave').onclick=retrySave;
$('reset').onclick=e=>{
  if(e.isTrusted && e.detail>1) return;
  if(saveFailed) { $('discard').showModal(); $('stayHere').focus(); }
  else send('reset');
};
$('stayHere').onclick=()=>$('discard').close();
$('dropSave').onclick=()=>{$('discard').close(); send('reset',{discard:true});};
$('compose').onsubmit=event=>{ event.preventDefault(); submitTurn(); };
window.addEventListener('keydown',event=>{
  if (phase==='live' && event.metaKey && event.key==='Enter' && !event.isComposing) {
    event.preventDefault();
    if(!event.repeat) submitTurn('cue');
  }
});
window.addEventListener('focus',()=>{if(phase==='setup'&&sid) send('permissions');});
scene('meeting'); checks(); trigger(false); text('refresh','检查 Codex'); $('refresh').disabled=true;
send('hello');
