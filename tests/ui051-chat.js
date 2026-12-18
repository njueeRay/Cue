'use strict';

// node --test tests/ui051-chat.js。纯 Node 回放，尺寸和计时由测试提供，无 WK、网络或设备。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const read = file => readFileSync(join(__dirname,'../ui',file),'utf8');
const html = read('index.html');
const scripts = [...html.matchAll(/<script defer src="([^"]+)"/g)].map(([,file])=>
  new vm.Script(read(file),{filename:file}));

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.value = this.className = '';
    this.classList = {
      add: name=>this.classList.toggle(name,true),
      remove: name=>this.classList.toggle(name,false),
      toggle: (name,set)=>{
        const names = this.className.split(' ').filter(n=>n && n!==name);
        if (set) names.push(name);
        this.className = names.join(' ');
      }
    };
  }
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children.at(-1); }
  get childElementCount() { return this.children.length; }
  get textContent() { return this.children.map(c=>c.textContent ?? c).join(''); }
  set textContent(s) { this.replaceChildren(...(s?[s]:[])); }
  remove() {
    if (!this.parentNode) return;
    const list = this.parentNode.children;
    list.splice(list.indexOf(this),1);
    this.parentNode = null;
  }
  append(...items) {
    for (const item of items) {
      if (item.tag==='#fragment') { this.append(...item.children); continue; }
      if (typeof item!=='string') { item.remove(); item.parentNode=this; }
      this.children.push(item);
    }
  }
  replaceChildren(...items) {
    for (const child of this.children) if (child.tag) child.parentNode=null;
    this.children = [];
    this.append(...items);
  }
  prepend(item) { this.insertBefore(item,this.firstChild); }
  insertBefore(item,before) {
    item.parentNode = this;
    this.children.splice(this.children.indexOf(before),0,item);
  }
  addEventListener(name,fn) { this['on'+name]=fn; }
  setAttribute(name,value) { this[name]=value; }
  toggleAttribute(name,set) { this[name]=set; }
  querySelectorAll() { return []; }
  querySelector(tag) { return this.children.find(c=>c.tag===tag); }
  focus() {}
  close() { this.open=false; }
  add(option) { this.append(option); }
}
function setup() {
  const ids = Object.fromEntries([...html.matchAll(/<(\w+)[^>]*\bid="([^"]+)"[^>]*>/g)]
    .map(([,tag,id])=>[id,new Element(tag)]));
  const {messages,input,main} = ids;
  ids.pause.append(new Element('span'),new Element('svg'));
  ids.mic.value='mic';
  ids.remote.value='tencent';
  const document = Object.assign(new Element('document'),{
    body:new Element('body'), getElementById:id=>ids[id],
    createElement:tag=>new Element(tag), createElementNS:(_,tag)=>new Element(tag),
    createDocumentFragment:()=>new Element('#fragment')
  });
  const sent = [], timers = new Map();
  let next=0;
  const win = vm.createContext({
    Option:class extends Element {
      constructor(label,value) { super('option');this.textContent=label;this.value=value; }
    },
    document, URL, addEventListener() {}, clearInterval() {},
    setTimeout(fn) { timers.set(++next,fn);return next; },
    clearTimeout(id) { timers.delete(id); },
    ResizeObserver:class {
      constructor(fn) { this.fn=fn; }
      observe(node) { node.resize=this.fn; }
    },
    webkit:{messageHandlers:{cue:{postMessage:payload=>sent.push({...payload})}}}
  });
  win.window=win;
  let top=0;
  main.clientHeight=360;
  main.scrollHeight=360;
  Object.defineProperty(main,'scrollTop',{
    get:()=>top, set:v=>{top=Math.max(0,Math.min(v,main.scrollHeight-main.clientHeight));}
  });
  for (const script of scripts) script.runInContext(win);
  const emit = (event,serial,data={})=>win.receive({event,serial,...data});
  emit('hello',null,{sid:1,conversation_id:'c'});
  const type = s=>{input.value=s;input.oninput();};
  const enter = props=>input.onkeydown({key:'Enter',preventDefault(){},...props});
  const send = s=>{type(s);enter();};
  const stop = ()=>ids.composer.onsubmit({preventDefault(){}});
  const find = name=>messages.lastChild.children.find(n=>n.className.split(' ').includes(name));
  const action = label=>find('replyTools').children.find(n=>n.textContent===label);
  const flush = ()=>{ for (const [k,fn] of timers) {timers.delete(k);fn();} };
  return {ids,win,sent,timers,flush,emit,type,enter,send,stop,find,action};
}

test('音频未授权仍可发送文字，公开检索词只作文本，澄清后正常追问',()=>{
  const {emit,ids,sent,type,enter,send,find,action,flush} = setup();
  emit('permissions',null,{mic:'denied'});
  emit('meetingApp',null,{available:false});
  assert.equal(ids.confirmStart.disabled,true);
  type('查一下');
  assert.equal(ids.send.disabled,false);
  for (const props of [{isComposing:true},{keyCode:229},{shiftKey:true},{repeat:true}]) enter(props);
  assert.equal(sent.length,1);
  enter();
  const {requestId}=sent.at(-1);
  assert.ok(typeof requestId==='string' && requestId);
  assert.deepEqual(sent.at(-1),{cmd:'chat',sid:1,text:'查一下',requestId});
  emit('chatPending',1);
  const message='公开检索词 · <b>测试</b>';
  emit('chatProgress',1,{message});
  assert.equal(find('activity').textContent,message);
  assert.equal(find('activity').children.at(-1),message);
  emit('chatPreview',1,{text:'过渡文字'});
  emit('chatResult',1,{provider:'cue',text:'想查哪一方面？'});
  flush();
  assert.equal(find('markdown').textContent,'想查哪一方面？');
  assert.equal(action('重试'),undefined);
  send('只看公开资料');
  assert.equal(sent.at(-1).text,'只看公开资料');
});

test('长回复合并预览，跟随高度变化，阅读、手动回底与最终渲染互不抢位置',()=>{
  const {ids,emit,send,timers,flush,find} = setup();
  const {main,jumpBottom} = ids;
  send('分析');
  emit('chatPending',1);
  const paragraph='这是长中文回复。'.repeat(400);
  for (let n=1;n<=200;n++) emit('chatPreview',1,{text:paragraph+'\n\n'+n});
  assert.equal(timers.size,1);
  main.scrollHeight=1500;
  flush();
  assert.equal(find('markdown').lastChild.textContent,'200');
  assert.equal(main.scrollTop,1140);
  const first=find('markdown').firstChild;
  main.clientHeight=250;
  main.resize();
  assert.equal(main.scrollTop,1250);
  main.scrollTop=1100;
  main.onscroll();
  main.scrollHeight=2400;
  emit('chatPreview',1,{text:paragraph+'\n\n续写'});
  flush();
  assert.equal(find('markdown').firstChild,first);
  assert.equal(main.scrollTop,1100);
  assert.equal(jumpBottom.hidden,false);
  jumpBottom.onclick();
  assert.equal(main.scrollTop,2150);
  assert.equal(jumpBottom.hidden,true);
  main.scrollHeight=2700;
  emit('chatProgress',1,{message:'正在整理'});
  assert.equal(main.scrollTop,2450);
  main.scrollTop=500;
  main.onscroll();
  emit('chatResult',1,{text:paragraph+'\n\n结尾'});
  assert.equal(main.scrollTop,500);
  main.scrollTop=2450;
  main.onscroll();
  assert.equal(jumpBottom.hidden,true);
});

test('首段替换进度导致 WK 收缩滚动范围后仍跟到定稿',()=>{
  const {ids,send,emit,find,flush} = setup();
  const {main} = ids;
  main.scrollHeight=1300;
  send('回顾刚才的建议');
  emit('chatPending',1);
  emit('chatProgress',1,{message:'正在理解本轮要求…'});
  const progress=find('activity');
  const clear=progress.replaceChildren.bind(progress);
  progress.replaceChildren=(...items)=>{
    clear(...items);
    main.scrollHeight=1230;
    main.scrollTop=870;
  };
  emit('chatPreview',1,{text:'我实际说了'});
  assert.ok(progress.firstChild);
  flush();
  main.scrollHeight=1570;
  emit('chatPreview',1,{delta:'一句话'});
  flush();
  assert.equal(main.scrollTop,1210);
  assert.ok(ids.jumpBottom.hidden);
});

test('流式段落变为表格时保留跟随，重排前已上滚时不抢位置',()=>{
  const {ids,emit,send,flush,win}=setup();
  const main=ids.main;
  send('核对来源');
  emit('chatPending',1);
  main.scrollHeight=2000;
  emit('chatPreview',1,{text:'较长的段落'});
  flush();
  const original=win.markdown;
  win.markdown=(...args)=>{
    // WK 布局收缩后校正 scrollTop，随后正文与操作行撑高。
    main.scrollTop=900;
    original(...args);
    main.scrollHeight=1770;
  };
  emit('chatPreview',1,{text:'|依据|链接|\n|---|---|\n|一|链接|'});
  flush();
  assert.equal(main.scrollTop,1410);
  main.scrollTop=640;
  main.onscroll();
  win.markdown=original;
  emit('chatResult',1,{text:'完成'});
  assert.equal(main.scrollTop,640);
});

test('首轮失败、重试再次失败、重试成功均复用原气泡，复制与草稿互相独立',()=>{
  const {ids,emit,send,type,action,find,flush,sent} = setup();
  send('原问题');
  emit('chatPending',7);
  const original='第一段 **原文**';
  emit('chatPreview',7,{text:original});
  emit('chatFailed',7,{message:'连接中断',text:''});
  const body=find('markdown'), copy=action('复制'), retry=action('重试');
  assert.equal(body.textContent,'第一段 原文');
  assert.equal(find('activity').textContent,'连接中断');
  type('保留草稿');
  retry.onclick();
  retry.onclick();
  assert.deepEqual(sent.filter(s=>s.retry),[{cmd:'chat',retry:7,sid:1,requestId:sent.at(-1).requestId}]);
  emit('chatPending',8);
  emit('chatPreview',8,{text:'临时片段'});
  flush();
  assert.equal(find('markdown'),body);
  assert.equal(action('复制'),copy);
  copy.onclick();
  assert.equal(sent.at(-1).text,original);
  emit('chatFailed',8,{message:'暂时断开'});
  action('复制').onclick();
  assert.equal(sent.at(-1).text,original);
  action('重试').onclick();
  assert.equal(sent.at(-1).retry,8);
  emit('chatPending',9);
  emit('chatPending',9);
  emit('chatResult',8,{text:'过期'});
  assert.equal(body.textContent,'第一段 原文');
  emit('chatResult',9,{text:'最终内容'});
  action('复制').onclick();
  assert.equal(sent.at(-1).text,'最终内容');
  assert.equal(ids.messages.childElementCount,2);
  assert.equal(ids.input.value,'保留草稿');
  assert.equal(ids.send.disabled,false);
  assert.equal(action('重试'),undefined);
});

test('失效 notice、不可重试失败与旧按钮都不再发起请求',()=>{
  const {emit,send,type,action,find,sent,ids} = setup();
  send('甲');
  emit('chatPending',1);
  emit('chatPreview',1,{text:'未完成'});
  emit('chatFailed',1,{message:'暂时失败'});
  type('乙');
  const old=action('重试');
  old.onclick();
  const {requestId}=sent.at(-1);
  emit('notice',null,{message:'其他通知'});
  emit('notice',null,{requestId:'旧编号',message:'旧通知'});
  assert.equal(action('重试'),old);
  assert.equal(old.disabled,true);
  emit('notice',null,{requestId,message:'重试已失效'});
  assert.equal(action('重试'),undefined);
  assert.equal(ids.input.value,'乙');
  assert.equal(ids.send.disabled,false);
  assert.equal(find('markdown').textContent,'未完成');
  send('乙');
  emit('chatPending',2);
  emit('chatFailed',2,{message:'不能重试',retryable:false,text:'可复制'});
  assert.equal(action('重试'),undefined);
  action('复制').onclick();
  assert.equal(sent.at(-1).text,'可复制');
  send('丙');
  emit('chatPending',3);
  emit('chatFailed',3,{message:'中断'});
  const older=action('重试');
  send('丁');
  emit('chatPending',4);
  assert.equal(older.parentNode,null);
  emit('chatResult',4,{text:'完成'});
  const count=sent.length;
  old.onclick();
  older.onclick();
  assert.equal(sent.length,count);
});

test('停止去重，取消时取最后快照，迟到补充、旧计时器和重置都不动新草稿',()=>{
  const {ids,emit,send,type,enter,stop,action,find,sent,timers,flush} = setup();
  send('第一轮');
  emit('chatPending',1);
  emit('chatPreview',1,{text:'未刷新的片段'});
  type('补充');
  enter();
  assert.equal(sent.at(-1).cmd,'chat');
  enter({metaKey:true});
  assert.equal(sent.at(-1).cmd,'steer');
  type('新草稿');
  stop();stop();
  assert.equal(sent.filter(s=>s.cmd==='cancel').length,1);
  assert.equal(ids.send.disabled,true);
  emit('chatCancelled',1);
  flush();
  assert.equal(ids.send.disabled,false);
  assert.equal(find('markdown').textContent,'未刷新的片段');
  action('重试').onclick();
  assert.deepEqual(sent.at(-1),{cmd:'chat',text:'第一轮',sid:1,requestId:sent.at(-1).requestId});
  stop();
  emit('chatPending',2);
  emit('steered',1,{text:'补充'});
  assert.equal(find('steered'),undefined);
  emit('chatCancelled',2);
  assert.equal(ids.input.value,'新草稿');
  enter();
  emit('chatPending',3);
  emit('chatPreview',3,{text:'最后一次'});
  assert.equal(timers.size,1);
  emit('reset',null,{conversation_id:'d',sid:2});
  assert.equal(timers.size,0);
  emit('chatResult',3,{conversation_id:'c',text:'旧回复'});
  flush();
  assert.equal(ids.messages.childElementCount,0);
});

test('空预览重连不抹掉原片段，成功后整体替换，隐藏的私聊不滚动现场',()=>{
  const {ids,emit,send,find,action,sent,flush} = setup();
  send('准备');
  emit('chatPending',1);
  emit('chatPreview',1,{text:'重连前'});
  emit('chatPreview',1,{text:''});
  emit('chatProgress',1,{message:'正在重连'});
  emit('chatPreview',1,{text:'重连后'});
  flush();
  action('复制').onclick();
  assert.equal(sent.at(-1).text,'重连前');
  emit('started',null,{source:'text',sid:2});
  assert.equal(ids.messages.hidden,true);
  ids.main.scrollHeight=1200;
  ids.main.scrollTop=130;
  emit('chatResult',1,{text:'新的完整回复'});
  assert.equal(ids.main.scrollTop,130);
  assert.equal(find('markdown').textContent,'新的完整回复');
});

test('模型只区分默认与显式选择，切换回默认清除推理强度',()=>{
  const {emit,ids,sent}=setup();
  emit('models',null,{items:[{id:'sample',efforts:['low']}]});
  assert.equal(ids.model.firstChild.textContent,'Codex 默认');
  assert.match(ids.auth.textContent,/均使用 Codex 默认/);
  ids.model.value='sample';
  ids.model.onchange();
  assert.match(ids.auth.textContent,/共用所选模型/);
  ids.effort.value='low';
  ids.effort.onchange();
  ids.model.value='';
  ids.model.onchange();
  assert.equal(sent.at(-1).effort,'');
  assert.equal(ids.effort.disabled,true);
});

test('资料失败保留草稿，按编号确认后只发一次，旧回执不影响新输入',()=>{
  const {emit,send,enter,sent,ids,type}=setup();
  emit('import',null,{name:'样例.txt',text:'模拟内容'});
  send('先看资料');
  const first=sent.at(-1);
  assert.equal(first.cmd,'context');
  assert.ok(typeof first.requestId==='string' && first.requestId);
  emit('notice',null,{message:'无关'});
  enter();
  assert.equal(sent.at(-1),first);
  emit('notice',null,{requestId:first.requestId,message:'校验失败'});
  assert.equal(ids.badges.childElementCount,1);
  assert.equal(ids.input.value,'先看资料');
  assert.equal(ids.send.disabled,false);
  enter();
  const second=sent.at(-1);
  assert.notEqual(second.requestId,first.requestId);
  type('下一条');
  emit('context',null,first);
  emit('notice',null,{requestId:first.requestId,message:'迟到'});
  assert.equal(sent.at(-1),second);
  emit('context',null,second);
  const job=sent.at(-1);
  assert.equal(job.cmd,'chat');
  assert.equal(job.text,'先看资料');
  assert.notEqual(job.requestId,second.requestId);
  assert.equal(ids.badges.childElementCount,0);
  emit('context',null,second);
  emit('chatPending',99,{requestId:first.requestId});
  emit('notice',null,{message:'无关'});
  assert.equal(ids.messages.childElementCount,0);
  emit('chatPending',1,{requestId:job.requestId});
  assert.equal(ids.messages.childElementCount,2);
  assert.equal(sent.filter(s=>s.cmd==='chat').length,1);
  assert.equal(ids.input.value,'下一条');
});

test('兼容无编号资料确认，匹配的 chat 拒绝恢复输入，过期确认不建气泡',()=>{
  const {emit,send,sent,ids}=setup();
  emit('import',null,{name:'测试.txt',text:'样例'});
  send('草稿');
  emit('context',null,{documents:sent.at(-1).documents});
  const {requestId,cmd}=sent.at(-1);
  assert.equal(cmd,'chat');
  emit('notice',null,{message:'无编号'});
  assert.equal(ids.send.title,'停止生成');
  emit('notice',null,{requestId,message:'发送失败'});
  assert.equal(ids.input.value,'草稿');
  emit('chatPending',1,{requestId});
  assert.equal(ids.messages.childElementCount,0);
});

test('补充按编号恢复，终态抢先保留新草稿，旧版确认仍可用',()=>{
  const {emit,send,enter,type,sent,ids,find}=setup();
  send('提问');
  emit('chatPending',1);
  type('补充甲');
  enter({metaKey:true});
  const first=sent.at(-1);
  assert.ok(typeof first.requestId==='string' && first.requestId);
  emit('notice',null,{message:'无关'});
  emit('steered',1,{text:'补充甲',requestId:'旧编号'});
  enter({metaKey:true});
  assert.equal(sent.at(-1),first);
  type('');
  emit('notice',null,{requestId:first.requestId,message:'未送达'});
  assert.equal(ids.input.value,'补充甲');
  enter({metaKey:true});
  emit('steered',1,{text:'补充甲'});
  assert.equal(ids.input.value,'');
  type('补充甲');
  enter({metaKey:true});
  emit('steered',1,{text:'补充甲',requestId:first.requestId});
  assert.equal(ids.input.value,'补充甲');
  emit('steered',1,{text:'补充甲',requestId:sent.at(-1).requestId});
  assert.equal(ids.input.value,'');
  type('补充乙');
  enter({metaKey:true});
  type('新草稿');
  emit('chatResult',1,{text:'完成'});
  assert.equal(ids.input.value,'新草稿');
  find('muted').onclick();
  assert.equal(ids.input.value,'补充乙\n新草稿');
});

test('资料变更确认前锁定重试，确认后撤销过期入口，保留原片段',()=>{
  const {emit,send,action,win,sent,find}=setup();
  emit('context',null,{rev:1,documents:[{id:'a',name:'样例',text:'示例',kind:'unknown'}]});
  send('示例');
  emit('chatPending',1,{requestId:sent.at(-1).requestId});
  emit('chatFailed',1,{text:'片段'});
  const old=action('重试');
  win.removeFile('a');
  const change=sent.at(-1);
  assert.equal(change.cmd,'context');
  assert.equal(old.disabled,true);
  emit('context',null,{rev:2,documents:[],requestId:change.requestId});
  old.onclick();
  assert.equal(action('重试'),undefined);
  assert.equal(sent.at(-1),change);
  assert.equal(find('markdown').textContent,'片段');
});

test('增量 Markdown 与全量结果相同，包含围栏内空行、表格、改写与回退',()=>{
  const {win}=setup(), stream={}, target=new Element('div');
  function shape(node) {
    return node.tag ? [node.tag,node.start,node.href,node.children.map(shape)] : node;
  }
  const text='# 标题\r\n\r\n```js\n第一行\n\n**代码**\n```\n\n|甲|乙|\n|---|---|\n|1|2|\n\n1. 列表\n2. **加粗**\n\n---\n\n> 引用';
  const check = value=>{
    const fresh=new Element('div');
    win.markdown(target,value,stream);
    win.markdown(fresh,value);
    assert.deepEqual(shape(target),shape(fresh));
  };
  for (let i=1;i<=text.length;i++) check(text.slice(0,i));
  for (const s of [text.slice(0,20),'改写\n\n正文','',text]) check(s);
  assert.ok(target.children.some(n=>n.tag==='hr'));
});

test('桌面增量、修订和最终快照收敛，忽略上轮残余帧',()=>{
  const {emit,send,flush,find} = setup();
  send('继续'); emit('chatPending',2);
  emit('chatPreview',2,{text:'中文'});
  emit('chatPreview',1,{delta:'串台'});
  emit('chatPreview',2,{delta:'𠀀'});
  flush();
  assert.equal(find('markdown').textContent,'中文𠀀');
  emit('chatPreview',2,{text:'修订'});
  emit('chatPreview',2,{delta:'版'});
  flush();
  assert.equal(find('markdown').textContent,'修订版');
  emit('chatResult',2,{text:'定稿'});
  flush();
  assert.equal(find('markdown').textContent,'定稿');
});

test('文件名和正文都按 Unicode 码点计数，额外一字即拒绝',()=>{
  const {win,emit} = setup();
  const limits=vm.runInContext('importLimits',win);
  const name = '𠀀'.repeat(limits.MAX_NAME_CHARS-3)+'.md';
  const text = '𠀀'.repeat(limits.MAX_DOCUMENT_CHARS);
  emit('import',null,{name,text});
  emit('import',null,{name:'a.md',text:text+'字'});
  emit('import',null,{name:'字'+name,text:'ok'});
  const docs = vm.runInContext('allDocs()',win);
  assert.ok(!docs[0].error && docs[1].error && docs[2].error);
});
