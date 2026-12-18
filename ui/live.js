'use strict';

let source = '', scope = '', segment = 0, compact = false, pinned = true, chatView = false;
let confirmed = '', meetingAvailable = null, micAccess = '', hotkeyOK = null;
let current = 0, queued = 0, selected = 0, request = null, answer = null, retry = null;
let closing = false, segmentTime = 0, runTime = 0, lastSerial = -1;
const rows = new Map();
const speakers = {me:'我',other:'对方',room:'混合声'};
function selection() {
  const remote = $('remote').value, mic = $('mic').value==='mic';
  return {source:remote==='off' ? mic?'mic':'text' : mic?'both':'system',
    scope:remote==='tencent'?'tencent':'system',language:$('language').value};
}
function audioHint() {
  const s = selection(), tencent = s.scope==='tencent', missing = tencent && meetingAvailable===false;
  const denied = ['both','mic'].includes(s.source) && micAccess==='denied';
  text('soundHint',[
    missing?'未检测到腾讯会议。请打开应用后刷新，或明确选择其他来源。':'',
    !tencent && ['both','system'].includes(s.source)?'系统声音包含其他应用的播放。':'',
    s.source==='text'?'仅文字补录，不开启设备。':s.source==='mic'?'仅麦克风，可能混入现场声音。':'',
    denied?'麦克风未授权，请在系统设置中允许访问或关闭麦克风。':''
  ].filter(Boolean).join(' '));
  show('grant',denied);
  show('checkMeeting',missing || denied);
  $('confirmStart').disabled = missing || denied || blocked();
  $('inspect').disabled = missing || denied || s.source==='text' || blocked();
  text('retention',opts.keep?'停听后会保存本机转写。':'停听后不保存转写文件。');
}
function placeKeys(target) {
  $(target).append($('hotkeyField'));
  show('hotkeyField',true);
}
function setupAudio() {
  placeKeys('setupKeys');
  audioHint();
  panel('setupPanel','开始听');
  send('permissions');
}
function startListening() {
  if (!idle() || saveFailed || blocked()) return;
  const s = selection();
  if ((s.scope==='tencent' && meetingAvailable===false) ||
      (micAccess==='denied' && ['both','mic'].includes(s.source))) return setupAudio();
  dismiss();
  send('setHotkey',{shortcut:$('shortcut').value});
  command('start',{...s,...opts});
}
function setCompact(enabled) {
  compact = enabled;
  send('compact',{enabled,value:enabled,pinned});
}
function openChat(value='chat') {
  dismiss();
  chatView = true;
  if (compact) setCompact(false);
  useLane(value);
  layout();
  toEnd($('main'));
  $('input').focus({preventScroll:true});
}
function returnLive() {
  dismiss();
  chatView = false;
  useLane('chat');
  if (!compact) setCompact(true);
  layout();
  $('main').scrollTop = 0;
}
function compose(value) { openChat(value); }
function renderSource() {
  const name = source==='text'?'仅文字':source==='mic'?'麦克风':scope==='tencent'?'腾讯会议':'系统声音';
  const lanes = Object.values(audio);
  const failed = lanes.filter(l=>['ended','error','stall'].includes(l.state));
  const connected = lanes.filter(l=>l.state==='running');
  const state = phase==='draining'?'正在收尾':phase==='paused'?'已暂停':source==='text'?'未收音':
    lanes.length && lanes.every(l=>l.state==='finished')?'样例已播完':
    failed.length ? (connected.length?'一路中断':'未连接') :
    connected.length!==lanes.length || !connected.length?'连接中':'正在听';
  const label = name+(source==='both'?' + 麦克风':'')+' · '+state;
  if ($('stage').textContent!==label) text('stage',label);
  if (failed.length) confirmed = '';
}
function renderLive() {
  const paused = phase==='paused', draining = phase==='draining';
  renderSource();
  $('meterToggle').disabled = paused || draining || source==='text';
  $('meterToggle').title = Object.keys(audio).map(key=>soundNames[key]).join('和')+' · 查看电平';
  $('pause').querySelector('span').textContent = paused?'继续':'暂停';
  $('pause').querySelector('svg').style.display = paused?'none':'';
  $('pause').disabled = blocked();
  $('stop').disabled = transition==='stop' || (draining && transition!=='pause');
  $('ask').disabled = blocked();
  text('min',compact?'退出浮窗':'进入浮窗');
  text('pin',pinned?'取消置顶':'置顶浮窗');
  show('pin',compact);
  show('manualTurn',!paused && !draining);
  text('asides',chatView?'回到现场':'私聊与完整对话');
  const shortcut = $('shortcut').value;
  const bound = shortcut!=='off' && phase==='live';
  text('keys',bound && hotkeyOK ? $('shortcut').selectedOptions[0].textContent : '');
  show('conflict',bound && hotkeyOK===false);
  const question = rows.get(request?.focus ?? answer?.focus ?? current);
  text('question',question?.text || (request?'':paused?'已暂停。':source==='text'?'补录一句现场原话。':'等对方开口，或补录一句原话。'));
  show('fix',!!question && !draining);
  show('supplement',!question && !request && phase==='live');
  show('unpin',!!queued);
  show('selected',!!selected && selected===current && !request && !answer);
  for (const id of ['shorten','follow','translate','copy']) show(id,!!answer && !request);
  show('retryCue',!!retry);
  show('cancel',!!request);
  show('backChat',!!chat && !chatView);
}
function clearCue(reason='') {
  answer = request = retry = null;
  for (const id of ['headline','warning','points','citation']) text(id,'');
  text('progress',reason);
  show('detailAnswer',false);
  $('detailAnswer').open = false;
  $('citation').onclick = null;
  if (inSession()) renderLive();
}
function ask(action='latest',id) {
  if (!inSession() || blocked()) return;
  if (chatView) returnLive();
  if ($('dialog').open) dismiss();
  hideMenu();
  notice();
  if (action==='latest') selected = 0;
  $('ask').classList.add('pressed');
  clearTimeout(ask.timer);
  ask.timer = setTimeout(()=>$('ask').classList.remove('pressed'),220);
  send('ask',action==='latest'?{action}:{action,id});
}
function cueEvent(m) {
  if (!['live','paused'].includes(phase)) return;
  if (m.event==='focus') {
    current = m.focus || 0;
    queued = m.queued || 0;
    renderLive();
    return;
  }
  if (m.event==='cleared') {
    current = m.focus || 0;
    clearCue(m.reason);
    if (!current && m.reason?.includes('重试')) {
      retry = {action:'latest'};
      renderLive();
    }
    return;
  }
  if (m.event==='pending') {
    if (m.serial<=lastSerial) return;
    lastSerial = m.serial;
    clearCue(m.focus?'正在回答…':'正在识别最后一句…');
    current = m.focus;
    request = m;
    selected = 0;
    if (!chatView) $('main').scrollTop = 0;
    renderLive();
    return;
  }
  if (!request || m.serial!==request.serial || (m.focus!=null && m.focus!==request.focus)) return;
  if (m.event==='cueProgress') return text('progress',m.message);
  if (m.event==='failed'||m.event==='cancelled') {
    text('headline','');
    retry = m.event==='failed'?request:null;
    request = null;
    text('progress',m.message || '已停止生成。');
  } else {
    const r = m.result || {};
    text('progress','');
    text('headline',r.headline);
    text('warning',r.warning);
    if (m.event==='result') {
      answer = {...request,result:r};
      request = null;
      text('points',(r.points||[]).join('\n'));
      show('detailAnswer',!!(r.source || r.document || r.points?.length));
      show('citation',!!(r.source || r.document));
      text('citation',[r.document,r.source].filter(Boolean).join(' · '));
      $('citation').onclick = () => {
        const matches = ctx.documents.filter(d=>!['private','prep'].includes(d.kind) &&
          d.name===r.document && (!r.source || d.text.includes(r.source)));
        if (matches.length===1) openReference(matches[0].id,r.source);
        else materials();
      };
    }
  }
  renderLive();
}
function transcript(part=0,history=null) {
  const box = $('detail');
  box.replaceChildren();
  if (history) box.append(button('返回记录',()=>send('history')));
  else {
    const filters = el('div','row');
    filters.append(button(part?'全场原话':'本段原话',()=>transcript(part?0:segment)));
    if (part>1) filters.append(button('上一段',()=>transcript(part-1)));
    if (part && part<segment) filters.append(button('下一段',()=>transcript(part+1)));
    box.append(filters);
  }
  const turns = history?history.turns:[...rows.values()].filter(t=>!part || t.segment===part);
  if (!turns.length) box.append(el('p','muted','这段没有收到发言。'));
  for (const t of turns) {
    const canSelect = !history && inSession() && t.segment===segment && !blocked();
    const item = canSelect ? button('',()=>{
      if (chatView) returnLive();
      dismiss();
      selected = t.id;
      send('select',{id:t.id});
    },'turn') : el('div','saved');
    item.append(el('small','',(!part && t.segment?'第 '+t.segment+' 段 · ':'')+(speakers[t.speaker]||'现场')+
      (canSelect?' · 选中这句':'')),el('p','',t.text));
    if (t.original) item.append(el('small','muted','修正前 · '+t.original));
    for (const a of history?.answers||[]) if (a.focus===t.id) item.append(el('small','','Cue · '+a.result.headline));
    box.append(item);
  }
  panel('detail',history?history.created||'本机转写':part?'第 '+part+' 段原话':'全场原话');
}
function started(m) {
  transition = '';
  phase = 'live';
  source = m.source;
  scope = m.scope || selection().scope;
  confirmed = JSON.stringify({...selection(),source,scope,keep:opts.keep});
  runTime = Date.now();
  if (!m.resumed) {
    segment = m.segment || segment+1;
    segmentTime = selected = queued = current = 0;
    chatView = false;
    clearCue();
    useLane('chat');
    setCompact(true);
  }
  notice();
  $('meterToggle').setAttribute('aria-expanded','false');
  show('channels',false);
  soundNames.system = scope==='tencent'?'腾讯会议':'系统声音';
  initSound(source);
  layout();
  if (closing) command('stop');
}
function stopped(m) {
  transition = '';
  stopSound();
  dismiss();
  segmentTime += Math.max(0,Date.now()-runTime);
  phase = m.paused?'paused':'stopped';
  if (request) clearCue();
  if (m.paused) {
    layout();
    if (closing) command('stop');
    return;
  }
  closing = chatView = false;
  if (compact) setCompact(false);
  clearCue();
  useLane('chat');
  const part = m.segment || segment;
  const marker = el('div','segment');
  marker.dataset.segment = part;
  const duration = segmentTime<60000?'不足 1 分钟':Math.floor(segmentTime/60000)+' 分钟';
  marker.append(el('strong','','已停听 · '+duration),button('查看本段原话 ›',()=>transcript(part)));
  if (m.timeout || m.asr_issues) marker.append(el('small','alert',m.timeout?'收尾超时，尾句可能不完整。':'声音或识别曾中断，转写可能不完整。'));
  $('messages').append(marker);
  saveStatus(m);
  toEnd($('main'));
}
function saveStatus(m) {
  saveFailed = !!(m.save_failed || m.saving || (m.event==='saveResult' && !m.saved));
  show('saveAlert',saveFailed);
  $('retrySave').disabled = !!m.saving;
  text('retrySave',m.saving?'正在保存…':'重试保存');
  layout();
}
function setupLive() {
  $('start').onclick = () => {
    if (confirmed===JSON.stringify({...selection(),keep:opts.keep})) startListening();
    else setupAudio();
  };
  $('confirmStart').onclick = startListening;
  $('setup').onclick = setupAudio;
  $('grant').onclick = () => send('settings',{channel:'mic'});
  $('checkMeeting').onclick = () => send('permissions');
  $('mic').onchange = $('remote').onchange = audioHint;
  $('shortcut').onchange = () => {
    hotkeyOK = null;
    send('setHotkey',{shortcut:$('shortcut').value});
    if (inSession()) renderLive();
  };
  $('meterToggle').onclick = () => {
    if (chatView) returnLive();
    const visible = $('channels').hidden;
    show('channels',visible);
    $('meterToggle').setAttribute('aria-expanded',String(visible));
  };
  $('min').onclick = () => {
    if (chatView) return returnLive();
    setCompact(!compact);
    layout();
  };
  $('pin').onclick = () => {pinned=!pinned;setCompact(compact);layout();};
  $('pause').onclick = () => command(phase==='paused'?'resume':'pause');
  $('stop').onclick = () => {
    dismiss();
    if (transition==='pause') {transition='stop';send('stop');layout();}
    else command('stop');
  };
  $('ask').onclick = () => ask();
  $('selected').onclick = () => ask('cue',selected);
  $('retryCue').onclick = () => ask(retry.action,retry.focus);
  $('unpin').onclick = () => {selected=0;send('unpin');};
  $('cancel').onclick = () => send('cancel',{lane:'cue'});
  for (const action of ['translate','follow','shorten']) $(action).onclick = () => {
    if (answer) ask(action==='follow'?'followup':action,answer.focus);
  };
  $('copy').onclick = () => {if(answer) send('copy',{text:[answer.result.headline,...answer.result.points||[]].join('\n')});};
  $('record').onclick = () => transcript(segment);
  $('fix').onclick = () => {
    const row=rows.get(request?.focus ?? answer?.focus ?? current);
    if (!row || row.segment!==segment) return;
    $('fixText').value=row.text;
    panel('fixPanel','修正原话');
    $('fixText').focus();
    $('saveFix').onclick=()=>{
      if (!inSession() || blocked() || !$('fixText').value.trim()) return;
      send('correct',{id:row.id,text:$('fixText').value.trim()});
      dismiss();
    };
  };
  $('skipFix').onclick=dismiss;
  $('review').onclick = () => transcript();
  $('supplement').onclick = $('manualTurn').onclick = () => openChat('other');
  $('asides').onclick = () => chatView?returnLive():openChat();
  $('backChat').onclick = () => openChat();
  $('returnLive').onclick = returnLive;
  $('liveSource').onchange = () => useLane($('liveSource').value);
  $('retrySave').onclick = () => send('retrySave');
  $('inspect').onclick = () => {
    beforeTest = phase;
    phase = 'testing';
    stoppingTest = false;
    $('endTest').disabled = false;
    const s = selection();
    show('channels',true);
    show('tone',s.scope==='system' && s.source!=='mic');
    soundNames.system = s.scope==='tencent'?'腾讯会议':'系统声音';
    panel('testPanel','试音');
    initSound(s.source);
    send('testSound',s);
  };
  $('tone').onclick = () => {toneUntil=Date.now()+2000;clock();send('tone');};
  $('endTest').onclick = endTest;
}
