'use strict';

const $ = id => document.getElementById(id);
const show = (id,visible) => {$(id).hidden=!visible;};
const text = (id,value) => {$(id).textContent=value??'';};
const lengthOf = value => Array.from(value).length;
const scroller = $('main');
let following = true, followedTop = 0;
function toEnd(node) {
  node.scrollTop = node.scrollHeight;
  followedTop = node.scrollTop;
  following = true;
  show('jumpBottom',false);
}
function readPosition() {
  if ($('messages').hidden) return;
  following = scroller.scrollHeight-scroller.clientHeight-Math.max(0,scroller.scrollTop) <= 4;
  show('jumpBottom',!following);
}
function shouldFollow() {
  return following && scroller.scrollTop>=followedTop-4;
}
function followReply(stick) {
  if ($('messages').hidden) return;
  // WK 可能在下一次 scroll 通知前先交付一批文字。
  if (stick===true || shouldFollow()) toEnd(scroller);
  else readPosition();
}
scroller.addEventListener('scroll',readPosition,{passive:true});
// 输入框、附件和提示都会改变可读高度，不一定触发 window.resize。
if (window.ResizeObserver) new ResizeObserver(followReply).observe(scroller);
$('jumpBottom').onclick = ()=>{
  toEnd(scroller);
  $('input').focus({preventScroll:true});
};
function el(tag,cls='',value='') {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = value;
  return node;
}
function button(label,run,cls='') {
  const node = el('button',cls,label);
  node.type = 'button';
  node.onclick = run;
  return node;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const use = document.createElementNS(svg.namespaceURI,'use');
  use.setAttribute('href','#i-'+name);
  svg.setAttribute('aria-hidden','true');
  svg.classList.add(name);
  svg.append(use);
  return svg;
}
document.querySelectorAll('[data-icon]').forEach(i=>i.replaceWith(icon(i.dataset.icon)));

let sid = 0, phase = 'connecting', conversationId = '', transition = '', saveFailed = false;
const idle = () => ['setup','stopped'].includes(phase);
const inSession = () => ['live','paused','draining'].includes(phase);
const blocked = () => !!transition || (!idle() && !['live','paused'].includes(phase));
let hotkeyPressedAt;
function send(cmd,payload={}) {
  const bridge = window.webkit?.messageHandlers?.cue;
  if (!bridge) { notice('未连接 Cue，请在桌面应用中打开。'); return false; }
  try {
    if (cmd==='ask' && payload.action==='latest' && hotkeyPressedAt!==undefined)
      payload={...payload,pressedAt:hotkeyPressedAt};
    bridge.postMessage({...payload,cmd,sid});
    return true;
  } catch {
    notice('未能发送，请稍后重试。');
    return false;
  }
}
window.send = send;
function command(cmd,payload) {
  if (blocked()) return;
  transition = cmd;
  layout();
  send(cmd,payload);
}
function notice(message='') {
  const dialog = $('dialog').open;
  text(dialog?'dialogNotice':'noticeText',message);
  show(dialog?'dialogNotice':'notice',message);
}
$('dismiss').onclick = ()=>notice();
let menu = null, anchor = null;
function hideMenu() {
  if (!menu) return;
  anchor.setAttribute('aria-expanded','false');
  menu.hidden = true;
  menu = null;
}
for (const [id,target] of [['more','menu'],['plus','addMenu'],['liveMore','liveMenu']]) {
  $(id).onclick = e=>{
    const same = menu===$(target);
    hideMenu();
    if (same) return;
    menu = $(target);
    anchor = $(id);
    anchor.setAttribute('aria-expanded','true');
    menu.hidden = false;
    const r = anchor.getBoundingClientRect();
    menu.style.left = Math.max(8,Math.min(r.left,innerWidth-menu.offsetWidth-8))+'px';
    menu.style.top = Math.max(26,Math.min(innerHeight-menu.offsetHeight-8,
      id==='more'?r.bottom+4:r.top-menu.offsetHeight-4))+'px';
    if (!e.detail) menu.querySelector('button:not([hidden])')?.focus();
  };
  $(target).addEventListener('click',hideMenu,true);
}
document.addEventListener('pointerdown',e=>{
  if (menu && !menu.contains(e.target) && !anchor.contains(e.target)) hideMenu();
});
document.addEventListener('keydown',e=>{
  if (e.isComposing || e.key!=='Escape') return;
  if (menu) {hideMenu();anchor.focus();}
  else if ($('dialog').open) {e.preventDefault();dismiss();}
});
function panel(id,title) {
  hideMenu();
  for (const part of $('content').children) part.hidden = part.id!==id;
  show('dialogNotice',false);
  text('heading',title);
  const dialog = $('dialog');
  if (!dialog.open) {
    if (inSession()) dialog.show();
    else dialog.showModal();
  }
  dialog.scrollTop = 0;
}
function dismiss() {
  if (phase==='testing') return endTest();
  $('dialog').close();
}
$('close').onclick = dismiss;
$('dialog').oncancel = e=>{e.preventDefault();dismiss();};

const defaults = () => ({model:'',effort:'',keep:false,auto:false});
let opts = defaults(), catalog = [], auth = null, optionCount = 0;
function settingsView() {
  const names = {none:'关闭',minimal:'极低',low:'低',medium:'中',high:'高',xhigh:'超高',max:'最高'};
  const efforts = catalog.find(m=>m.id===opts.model)?.efforts||[];
  $('model').replaceChildren(new Option('Codex 默认',''),...catalog.map(m=>new Option(m.name||m.id,m.id)));
  if (opts.model && !catalog.some(m=>m.id===opts.model)) $('model').add(new Option(opts.model,opts.model));
  $('model').value = opts.model;
  $('effort').replaceChildren(new Option('默认',''),...efforts.map(e=>new Option(names[e]||e,e)));
  $('effort').value = opts.effort;
  $('effort').disabled = !efforts.length;
  $('keep').checked = opts.keep;
  $('keep').disabled = !idle() || saveFailed;
  $('language').disabled = !idle();
  const usage = opts.model?'准备与现场共用所选模型。':'准备与现场均使用 Codex 默认模型。';
  text('auth',auth?.message || (auth?.available===false?'请检查本机 Codex 登录。':catalog.length?usage:'列表尚不可用，仍可直接发送。'));
}
function options(patch) {
  Object.assign(opts,patch);
  optionCount++;
  settingsView();
  send('options',opts);
}
$('model').onchange = ()=>options({model:$('model').value,effort:''});
$('effort').onchange = ()=>options({effort:$('effort').value});
$('keep').onchange = ()=>options({keep:$('keep').checked});
$('refresh').onclick = ()=>send('models');
$('conflict').onclick = $('settings').onclick = $('liveSettings').onclick = ()=>{
  settingsView();
  placeKeys('settingsKeys');
  panel('preferences','模型与设置');
};

let lane = 'chat', drafts = {chat:'',me:'',other:''}, chat = null, waiting = null;
let steerPending = null, disclosed = false, chatSerial = -1, retryButton = null;
let requestSequence = 0;
const nextRequestId = () => 'ui-'+(++requestSequence);
const acceptsAck = (m,pending) => m.requestId==null || m.requestId===pending?.requestId;
function useLane(next) {
  drafts[lane] = $('input').value;
  lane = next;
  $('liveSource').value = lane;
  $('input').value = drafts[lane];
  inputState();
}
function inputState() {
  const input = $('input'), value = input.value.trim();
  const privateChat = lane==='chat', pending = chat || waiting, busy = privateChat && !!pending;
  const validFiles = files.some(d=>!d.error);
  const label = busy?(pending.stopping?'正在停止…':'停止生成'):privateChat?'发送':'加入转写';
  const submit = $('send');
  if (submit.title!==label) {
    submit.title = label;
    submit.setAttribute('aria-label',label);
    submit.replaceChildren(icon(busy?'stop':'up'));
    submit.classList.toggle('busy',busy);
  }
  submit.disabled = busy ? pending.stopping : blocked() || !!waiting || (privateChat && !!pendingContext) ||
    (!value && !(privateChat && validFiles)) || (!privateChat && phase!=='live');
  if (retryButton) retryButton.disabled = !!pending || !!pendingContext || blocked() || !privateChat;
  const canSteer = privateChat && chat && !chat.stopping;
  input.placeholder = !privateChat?'输入实际说过的原话…':canSteer?'补充当前轮，按 ⌘↩ 发送…':
    inSession()?'私下问一句…':$('messages').childElementCount?'继续讨论…':'说说你的目标，或把资料拖到这里';
  input.setAttribute('aria-label',privateChat?'和 Cue 对话':'补录'+speakers[lane]);
  show('badges',privateChat);
  show('plus',privateChat);
  const hints = [];
  if (privateChat && !disclosed && (value || validFiles))
    hints.push('发送后，Codex 会收到相关对话、转写和非私密资料，计入用量。');
  if (canSteer && value) hints.push(steerPending?'正在发送补充…':'⌘↩ 补充当前轮，仅发送文字。');
  text('disclosure',hints.join(' '));
  show('disclosure',hints.length);
  input.style.height='auto';
  if (input.clientWidth) input.style.height=input.scrollHeight+'px';
}
function layout() {
  const live = inSession(), discussing = !live || chatView;
  const empty = !live && !$('messages').childElementCount;
  document.body.dataset.phase = phase;
  document.body.dataset.view = live && !chatView?'live':'chat';
  document.body.toggleAttribute('data-session',live);
  for (const id of ['liveHeader','controls','liveSource','returnLive']) show(id,live);
  show('top',!live);
  show('live',!discussing);
  show('empty',empty);
  show('messages',discussing && !empty);
  show('bottom',discussing && !empty);
  show('jumpBottom',discussing && !empty && !following);
  show('review',segment>0);
  $('start').disabled = blocked() || saveFailed;
  $('more').disabled = blocked();
  $('liveSource').disabled = phase!=='live';
  $('input').disabled = phase==='error';
  const dock = $(empty?'landing':'bottom');
  if ($('composer').parentNode!==dock) {
    const typing = document.activeElement===$('input');
    dock.append($('composer'));
    if (typing) $('input').focus({preventScroll:true});
  }
  if (live) renderLive();
  inputState();
}
function submit(steer=false) {
  const value = $('input').value.trim();
  if (blocked() || waiting) return;
  if (lengthOf(value)>6000) return notice('内容超过 6000 字，请分段发送。');
  if (lane!=='chat') {
    if (!value || phase!=='live') return;
    send('turn',{text:value,speaker:lane});
    $('input').value='';
    return returnLive();
  }
  if (pendingContext) return;
  if (chat) {
    if (steer && value && !steerPending && !chat.stopping) {
      const requestId = nextRequestId();
      steerPending = {text:value,requestId};
      if (!send('steer',{text:value,requestId})) steerPending = null;
      inputState();
    }
    return;
  }
  const docs = files.filter(d=>!d.error);
  if (!docs.length && !value) return;
  const job = {text:value || '请先阅读这份材料。',skill,docs:docs.map(({id,name})=>({id,name}))};
  if (docs.length) return publish([...ctx.documents,...docs],job);
  submitJob(job);
}
function submitJob(job) {
  if (!sendChat(job)) return;
  if ($('input').value.trim()===job.text) $('input').value = '';
  if (skill===job.skill) skill = '';
  renderFiles();
  $('input').focus({preventScroll:true});
}
function sendChat(job,retrySerial) {
  if (chat || waiting || pendingContext || blocked() || lane!=='chat') return false;
  notice();
  const payload = retrySerial!=null ? {retry:retrySerial} : {text:job.text,...(job.skill?{skill:job.skill}:{})};
  const requestId = nextRequestId();
  waiting = {job,stopping:false,requestId};
  if (!send('chat',{...payload,requestId})) { waiting=null;return false; }
  disclosed = true;
  inputState();
  return true;
}
$('composer').onsubmit = e=>{
  e.preventDefault();
  const pending = chat || waiting;
  if (!pending || lane!=='chat') return submit();
  if (pending.stopping || !send('cancel',{lane:'chat'})) return;
  pending.stopping = true;
  inputState();
};
$('input').oninput = inputState;
$('input').onkeydown = e=>{
  if (e.key!=='Enter' || e.shiftKey || e.isComposing || e.keyCode===229) return;
  e.preventDefault();
  if (!e.repeat && !e.altKey && !e.ctrlKey) submit(e.metaKey);
};
window.addEventListener('resize',()=>{hideMenu();inputState();followReply();});

function createReply(job) {
  const mine = el('div','me'), assets = el('div','files');
  for (const d of job.docs) assets.append(fileButton(d));
  if (job.skill) assets.append(el('small','',job.skill));
  mine.append(assets,el('p','',job.text));
  const author = el('div','author','Cue');
  author.prepend(icon('mark'));
  job.reply = el('article','reply');
  job.body = el('div','markdown');
  job.progress = el('div','activity');
  job.progress.setAttribute('role','status');
  job.actions = el('div','replyTools');
  job.reply.append(author,job.body,job.progress,job.actions);
  $('messages').append(mine,job.reply);
  if (!$('title').textContent) {
    const name = job.text.split(/[，。！？,!?\n]/)[0].trim();
    text('title',Array.from(name || job.docs[0]?.name || '对话').slice(0,28).join(''));
  }
}
function retireRetry() {
  retryButton?.remove();
  retryButton = null;
}
function restoreSteer() {
  if (!steerPending) return;
  const {text} = steerPending;
  steerPending = null;
  const draft = lane==='chat' ? $('input').value : drafts.chat;
  if (!draft.trim()) {
    if (lane==='chat') $('input').value=text;
    else drafts.chat=text;
  } else if (draft.trim()!==text) {
    // 新草稿优先，未送达的补充由用户选择是否取回。
    const recover = button('恢复未送达的补充',()=>{
      if (lane!=='chat') useLane('chat');
      const input = $('input');
      if (input.value.trim()!==text) input.value = [text,input.value].filter(Boolean).join('\n');
      recover.remove();
      inputState();
      input.focus({preventScroll:true});
    },'muted');
    chat.job.reply.append(recover);
  }
}
function beginChat(m) {
  if (!acceptsAck(m,waiting) || m.serial<=chatSerial) return;
  if (chat) finishChat({event:'chatCancelled',serial:chat.serial});
  chatSerial = m.serial;
  const job = waiting?.job || {text:m.text,skill:m.skill,docs:[]};
  const again = !!job.reply;
  retireRetry();
  if (!again) createReply(job);
  // 一轮只有一对气泡。每次尝试各自缓冲，旧片段和复制按钮留到成功。
  chat = {serial:m.serial,job,stopping:!!waiting?.stopping,steps:[],value:'',stream:{},timer:null};
  waiting = null;
  job.progress.textContent = again?'正在重新生成…':'正在回复…';
  layout();
  if (!again && !$('messages').hidden) toEnd(scroller);
  else followReply();
}
function previewChat(turn,value) {
  if (typeof value!=='string' || value===turn.value) return;
  const {job} = turn;
  // 自动重连也会发空快照。保留已收到的片段，下一次快照从头开始。
  if (!value && turn.value) {
    clearTimeout(turn.timer);
    turn.timer = null;
    if (!job.saved) keepReply(turn,turn.value);
    turn.value = '';
    job.progress.textContent = '正在重新生成…';
    followReply();
    return;
  }
  turn.value = value;
  if (job.saved) return;
  if (turn.timer!==null) return;
  turn.timer = setTimeout(()=>{
    turn.timer = null;
    if (chat!==turn || job.saved) return;
    // 表格成形或临时段落被替换会缩短正文。先记录阅读位置，避免将浏览器的高度修正当成手动上滚。
    const stick = shouldFollow();
    // 同一帧清理进度和绘制首段。提前隐藏进度会让 WebKit 收缩滚动范围，误判为上滚。
    if (job.progress.firstChild) job.progress.replaceChildren();
    markdown(job.body,turn.value,turn.stream);
    followReply(stick);
  },64);
}
function keepReply(turn,value) {
  if (!value.trim()) return;
  const {job} = turn;
  markdown(job.body,value,turn.stream);
  job.saved = value;
  job.actions.replaceChildren(button('复制',()=>send('copy',{text:value})));
  job.actions.classList.add('visible');
}
function finishChat(m) {
  const stick = shouldFollow();
  const {job,steps,value} = chat;
  const {progress,actions} = job;
  clearTimeout(chat.timer);
  const result = typeof m.text==='string' && m.text.trim() ? m.text : value;
  const success = m.event==='chatResult' && !!result.trim();
  if (success || !job.saved) keepReply(chat,result);
  progress.replaceChildren();
  if (success) {
    actions.classList.remove('visible');
    if (steps.length) {
      const details = el('details');
      details.append(el('summary','','查看处理过程'));
      for (const step of steps) details.append(el('p','',step));
      progress.append(details);
    }
    if (m.warning) progress.append(el('small','alert',m.warning));
  } else {
    const stopped = m.event==='chatCancelled';
    progress.textContent = m.message || (stopped?'已停止生成。':'未收到完整回复。');
    if (m.retryable!==false) {
      const retry = button('重试',()=>{
        if (retry===retryButton) sendChat(job,m.event==='chatFailed'?m.serial:undefined);
      },'retry');
      retryButton = retry;
      actions.classList.add('visible');
      actions.append(retry);
    }
  }
  restoreSteer();
  chat = null;
  layout();
  followReply(stick);
}
function chatEvent(m) {
  if (!chat || m.serial!==chat.serial) return;
  if (m.event==='chatPreview') return previewChat(chat,typeof m.delta==='string' ? chat.value+m.delta : m.text);
  if (m.event!=='chatProgress') return finishChat(m);
  const {progress} = chat.job;
  if (!m.message || progress.textContent===m.message) return;
  const stick = shouldFollow();
  if (chat.steps.at(-1)!==m.message) chat.steps.push(m.message);
  progress.replaceChildren();
  if (/检索|搜索|查找/.test(m.message)) progress.append(icon('search'));
  progress.append(m.message);
  followReply(stick);
}
function historyList(items=[]) {
  const box = $('archive');
  box.replaceChildren();
  if (!items.length) box.append(el('p','muted','还没有记录。可在开听前选择保存转写。'));
  for (const item of items) {
    const row = el('div','field');
    const remove = button('删除',()=>{
      if (remove.textContent==='确认删除') return send('delete',{id:item.id});
      remove.textContent='确认删除';
      setTimeout(()=>{remove.textContent='删除';},3000);
    });
    row.append(button(item.created+' · '+item.count+' 条原话',()=>send('read',{id:item.id})),remove);
    box.append(row);
  }
  panel('archive','本机记录');
}
$('history').onclick = ()=>send('history');
$('new').onclick = ()=>{
  text('resetHint',(saveFailed?'未保存的转写将丢失。':'')+'当前对话、资料、原话和草稿都会清空。已保存的本机记录不受影响。');
  panel('fresh','新建对话？');
};
$('stayHere').onclick = dismiss;
$('reset').onclick = ()=>{dismiss();command('reset',saveFailed?{discard:true}:{});};
function reset() {
  hideMenu();
  $('dialog').close();
  stopSound();
  if (compact) setCompact(false);
  phase='setup';
  transition=skill=confirmed='';
  pendingContext=steerPending=null;
  closing=saveFailed=disclosed=false;
  current=selected=queued=segment=optionCount=0;
  chatView=false;
  lane='chat';
  $('liveSource').value='chat';
  clearCue();
  rev=lastSerial=chatSerial=-1;
  ctx=emptyContext();
  opts=defaults();
  files=[];
  if (chat) clearTimeout(chat.timer);
  retireRetry();
  following=true;
  followedTop=0;
  chat=waiting=null;
  drafts={chat:'',me:'',other:''};
  for (const map of [rows,notes,labels,versions]) map.clear();
  for (const id of ['messages','title','detail','archive']) $(id).replaceChildren();
  $('input').value='';
  $('language').value='zh';
  show('saveAlert',false);
  notice();
  renderFiles();
  layout();
  $('input').focus();
}

window.receive = m=>{
  if (phase==='error' || (m.sid!=null && m.sid<sid)) return;
  if (m.conversation_id && conversationId && m.conversation_id!==conversationId && m.event!=='reset') return;
  if (m.sid!=null && ['hello','started','reset'].includes(m.event)) sid=m.sid;
  if (m.conversation_id) conversationId=m.conversation_id;
  switch (m.event) {
    case 'hello': phase='setup'; layout(); $('input').focus(); break;
    case 'auth': auth=m; settingsView(); break;
    case 'models':
      catalog=m.items||[];
      skills=m.skills||[];
      skillStatus=m.skillStatus||'';
      listSkills();
      settingsView();
      break;
    case 'options':
      if (optionCount && --optionCount) break;
      for (const k of ['model','effort','keep']) if (m[k]!=null) opts[k]=m[k];
      settingsView();
      break;
    case 'permissions': micAccess=m.mic; audioHint(); break;
    case 'meetingApp': meetingAvailable=m.available; audioHint(); break;
    case 'import': case 'importError': importFile(m); break;
    case 'context': receiveContext(m); break;
    case 'chatPending': beginChat(m); break;
    case 'chatPreview': case 'chatProgress': case 'chatResult': case 'chatFailed': case 'chatCancelled': chatEvent(m); break;
    case 'steered':
      if (chat && steerPending && acceptsAck(m,steerPending) && steerPending.text===m.text && (m.serial==null || m.serial===chat.serial)) {
        const {reply,body} = chat.job;
        reply.insertBefore(el('small','steered','你补充了 · '+m.text),body);
        if (lane==='chat' && $('input').value.trim()===m.text) $('input').value='';
        if (drafts.chat.trim()===m.text) drafts.chat='';
        steerPending=null;
        inputState();
        followReply();
      }
      break;
    case 'started': started(m); break;
    case 'hotkeyState':
      if (m.shortcut) $('shortcut').value=m.shortcut;
      hotkeyOK=m.available;
      if (inSession()) renderLive();
      break;
    case 'hotkey':
      if (phase==='live' && $('shortcut').value!=='off' && m.sid===sid) {
        // 只在本次同步 ask 中携带原生单调秒，不能污染下次点击或重试。
        hotkeyPressedAt=m.pressedAt;
        try { ask(); } finally { hotkeyPressedAt=undefined; }
      }
      break;
    case 'testEnded': testEnded(); break;
    case 'audio': setLane(m.channel,m.state,m.message); break;
    case 'level': level(m.channel,m.value); break;
    case 'demoEnded':
      for (const channel of Object.keys(audio)) setLane(channel,'finished');
      break;
    case 'asr':
      if (phase==='live' && ['error','warning'].includes(m.state)) {
        if (m.state==='error') {confirmed='';source='text';stopSound();layout();}
        notice(m.message);
      }
      break;
    case 'corrected':
      if (!inSession()) break;
      retireRetry();
      rows.set(m.turn.id,m.turn);
      selected=m.turn.id;
      renderLive();
      break;
    case 'turn':
      if (!inSession()) break;
      rows.set(m.turn.id,{...m.turn,segment:m.turn.segment||m.segment||segment});
      heardTurn(m.channel);
      break;
    case 'focus': case 'cleared': case 'pending': case 'preview': case 'draft':
    case 'result': case 'failed': case 'cancelled': case 'cueProgress': cueEvent(m); break;
    case 'draining': phase='draining';stopSound();layout();break;
    case 'stopped': stopped(m); break;
    case 'history': historyList(m.items); break;
    case 'record': transcript(0,m.record); break;
    case 'saveResult': saveStatus(m); break;
    case 'reset': reset(); break;
    case 'closeRequest':
      if (phase==='testing') return endTest();
      dismiss();
      if (saveFailed && idle()) return $('retrySave').click();
      closing=true;
      if (inSession() && !blocked()) command('stop');
      break;
    case 'notice':
      if (m.requestId!=null) {
        if (m.requestId===pendingContext?.requestId) {
          pendingContext=null;
          renderFiles();
        } else if (m.requestId===steerPending?.requestId) {
          restoreSteer();
          inputState();
        } else if (m.requestId===waiting?.requestId) {
          const failed = waiting.job;
          waiting=null;
          if (failed.reply) {
            retireRetry();
            failed.progress.textContent=m.message || '本次重试已失效。';
            inputState();
            followReply();
            break;
          }
          if (lane==='chat' && !$('input').value) $('input').value=failed.text;
          else if (lane!=='chat' && !drafts.chat) drafts.chat=failed.text;
          if (!skill && failed.skill) skill=failed.skill;
          renderFiles();
        } else break;
        notice(m.message);
        break;
      }
      if (m.name) return importFile({...m,event:'importError'});
      if (request && !request.focus && /听清/.test(m.message)) return text('progress',m.message);
      if (phase!=='draining') transition='';
      layout();
      notice(m.message);
      break;
    case 'fatal':
      if (chat) finishChat({event:'chatFailed',message:'生成中断。',retryable:false});
      pendingContext=waiting=null;
      retireRetry();
      phase='error';
      stopSound();
      dismiss();
      layout();
      notice(m.message);
      for (const node of document.querySelectorAll('button,input,select,textarea')) node.disabled=true;
      break;
  }
};
setupFiles();
setupLive();
layout();
send('hello');
