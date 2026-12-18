'use strict';

document.getElementById('importSummary').textContent = importLimits.summary;
const kinds = {unknown:'随对话使用',prep:'仅用于准备',private:'私密 · 不发给模型',personal:'本人经历',job:'岗位要求',project:'项目资料'};
const emptyContext = () => ({documents:[],goal:'',policy:'auto'});
let ctx = emptyContext(), files = [], skill = '', skills = [], docNumber = 0;
let rev = -1, pendingContext = null, skillStatus = '';
const notes = new Map(), versions = new Map(), labels = new Map();
const allDocs = () => [...ctx.documents,...files];
const labelOf = d => labels.get(d.id) || d.name;

function publish(documents,job=null) {
  if (pendingContext) return;
  const requestId = nextRequestId();
  pendingContext = {requestId,documents,job};
  if (!send('context',{...ctx,documents,requestId})) pendingContext = null;
  renderFiles();
}
function receiveContext(m) {
  if (!acceptsAck(m,pendingContext) || (m.rev!=null && m.rev<rev)) return;
  const pending = pendingContext;
  const documents = m.documents ?? pending?.documents;
  if (!Array.isArray(documents)) return;
  // 旧版回执没有编号时，不能把无关的资料快照当成本次提交成功。
  if (pending && m.requestId==null && (documents.length!==pending.documents.length ||
      pending.documents.some(d=>!documents.some(x=>x.id===d.id && (x.kind==null || d.kind===x.kind))))) return;
  if (pending || (m.rev!=null && m.rev!==rev)) retireRetry();
  for (const d of ctx.documents) if (!documents.some(x=>x.id===d.id)) notes.delete(d.id);
  rev = m.rev ?? rev;
  pendingContext = null;
  ctx = {documents,goal:m.goal??ctx.goal,policy:m.policy??ctx.policy};
  const job = pending?.job;
  if (job) files = files.filter(f=>!documents.some(d=>d.id===f.id));
  if (pending && inSession()) clearCue('资料已更新，可重新提问。');
  renderFiles();
  if (!job) return;
  if (job.docs.some(d=>!documents.some(x=>x.id===d.id))) return notice('资料未全部确认，请检查后重新发送。');
  submitJob(job);
}
function importFile(m) {
  const name = m.name || '未命名资料', value = m.text || '';
  let error = m.event === 'importError' ? m.message || '无法读取文件。' : '';
  if (!error && !value.trim()) error = '没有可用文字。';
  if (!name.trim() || lengthOf(name)>importLimits.MAX_NAME_CHARS) error = `文件名为空或超过 ${importLimits.MAX_NAME_CHARS} 字。`;
  const docs = allDocs().filter(d=>!d.error && !d.loading);
  if (!error && (lengthOf(value)>importLimits.MAX_DOCUMENT_CHARS || docs.length>=importLimits.MAX_DOCUMENTS ||
      docs.reduce((n,d)=>n+lengthOf(d.text),lengthOf(value))>importLimits.MAX_TOTAL_CHARS))
    error = '超出上限。'+importLimits.summary;
  const version = (versions.get(name)||0)+1;
  const id = 'doc-'+(++docNumber);
  if (!error) {
    versions.set(name,version);
    labels.set(id,version===1 ? name : name+' · 版本 '+version);
  }
  if (m.warning) notes.set(id,m.warning);
  const doc = {id,name,text:error?'':value,kind:'unknown'};
  if (error) doc.error = error;
  files.push(doc);
  if (inSession() && !chatView) openChat();
  if (lane !== 'chat') useLane('chat');
  renderFiles();
}
function removeFile(id) {
  if (pendingContext) return notice('资料正在更新，请稍后再移除。');
  if (ctx.documents.some(d=>d.id===id)) return publish(ctx.documents.filter(d=>d.id!==id));
  files = files.filter(d=>d.id!==id);
  notes.delete(id);
  renderFiles();
}
function classify(doc) {
  const select = el('select');
  select.setAttribute('aria-label',labelOf(doc)+' 的用途');
  for (const [key,value] of Object.entries(kinds)) select.add(new Option(value,key));
  select.value = doc.kind;
  select.dataset.doc = doc.id;
  select.disabled = !!pendingContext;
  select.onchange = () => {
    if (pendingContext) { select.value=doc.kind;return; }
    const change = d => d.id===doc.id ? {...d,kind:select.value} : d;
    if (files.some(d=>d.id===doc.id)) files = files.map(change);
    else return publish(ctx.documents.map(change));
    renderFiles();
  };
  return select;
}
function openReference(id,quote) {
  const d = allDocs().find(x=>x.id===id);
  if (!d) return notice('资料已移除。');
  const box = $('detail'), controls = el('div','actions');
  controls.append(classify(d),button('移除',()=>{removeFile(id);dismiss();}),button('全部资料',materials));
  box.replaceChildren(controls);
  if (notes.has(id)) box.append(el('small','alert',notes.get(id)));
  const body = el('div','body',d.text);
  box.append(body);
  let marker;
  if (quote) {
    const n = quote.match(/\d+/)?.[0];
    const variants = [];
    const isDocx=/\.docx$/i.test(d.name), isPptx=/\.pptx$/i.test(d.name);
    if (n && isDocx) variants.push('【第 '+n+' 段】');
    if (n && isPptx) variants.push('【幻灯片 '+n+'】');
    if (n && /\.pdf$/i.test(d.name)) variants.push('【第 '+n+' 页】');
    if (n && /\.md$/i.test(d.name) && quote.includes('节')) {
      const heading = d.text.match(/^#{1,6}\s+.+$/gm)?.[Number(n)-1];
      if (heading) variants.push(heading);
    }
    variants.push(quote);
    if (n && /页|幻灯片|段|张/.test(quote)) {
      const unit = quote.includes('段')?'段':'页';
      variants.push('第 '+n+' '+unit,'第'+n+unit,'幻灯片 '+n,'幻灯片'+n);
    }
    const hit = variants.find(s=>d.text.includes(s));
    if (hit) {
      const i = d.text.indexOf(hit);
      marker = el('mark','',hit);
      body.replaceChildren(d.text.slice(0,i),marker,d.text.slice(i+hit.length));
    } else body.prepend(el('small','','未精确匹配引用 · '+quote));
  }
  panel('detail',labelOf(d));
  marker?.scrollIntoView({block:'center'});
}
function fileButton(d) {
  const id = d.id;
  const b = button(labelOf(d),()=>openReference(id),'file');
  b.dataset.doc = d.id;
  b.prepend(icon('file'));
  return b;
}
function renderFiles() {
  const badges = $('badges'), list = $('documents');
  const detail = $('detail').querySelector('select[data-doc]');
  if (detail) {
    const doc = allDocs().find(d=>d.id===detail.dataset.doc);
    detail.disabled = !!pendingContext || !doc;
    if (doc) detail.value = doc.kind;
  }
  badges.replaceChildren();
  list.replaceChildren();
  if (!allDocs().length) list.append(el('p','muted','这场对话还没有资料。'));
  for (const d of allDocs()) {
    const draft = files.includes(d), group = el('div','doc'), actions = el('div','field');
    const remove = () => removeFile(d.id);
    const retry = () => { if (d.error) remove(); pickFile(); };
    if (draft) {
      const chip = el('div','chip');
      const open = d.error ? button(d.name+' · 导入失败',materials) : fileButton(d);
      if (d.kind!=='unknown') open.append(' · '+kinds[d.kind]);
      const close = button('',remove,'square');
      close.setAttribute('aria-label','移除 '+d.name);
      close.append(icon('x'));
      chip.append(open,close);
      badges.append(chip);
      if (d.error || notes.has(d.id)) badges.append(el('small','alert',d.error||notes.get(d.id)));
    }
    group.append(el('small','',draft?'草稿':'本场已添加'),d.error?el('p','',d.name):fileButton(d));
    if (notes.has(d.id)||d.error) group.append(el('small','alert',d.error||notes.get(d.id)));
    if (!d.error) actions.append(classify(d));
    actions.append(button(d.error?'重试':'重选',retry),button('移除',remove));
    group.append(actions);
    list.append(group);
  }
  if (skill) badges.append(button(skill+' ×',()=>{skill='';renderFiles();},'muted'));
  for (const b of $('messages').querySelectorAll('[data-doc]')) {
    const d = ctx.documents.find(x=>x.id===b.dataset.doc);
    b.disabled = !d;
    if (!d && !b.dataset.removed) { b.append(' · 已移除'); b.dataset.removed = '1'; }
  }
  inputState();
}
function materials(){renderFiles();panel('materials','本场资料');}
function pickFile(){dismiss();send('import');}
function listSkills() {
  const query = $('skillSearch').value.trim().toLowerCase(), list = $('skillList');
  list.replaceChildren();
  for (const s of skills.filter(s=>(s.name+' '+(s.description||'')).toLowerCase().includes(query))) {
    const b = button(s.name,()=>{skill=s.name;renderFiles();dismiss();$('input').focus();});
    b.append(el('small','',s.description||''));
    list.append(b);
  }
  if (!list.childElementCount) {
    list.append(el('p','muted',skills.length?'没有匹配的技能。':'暂无可用技能。'));
    if (!skills.length) list.append(button('重新加载',()=>send('models')));
  }
  if (skillStatus) list.append(el('p','muted',skillStatus));
}
function setupFiles() {
  $('context').onclick = $('manage').onclick = materials;
  $('pick').onclick = $('add').onclick = pickFile;
  $('doneFiles').onclick = dismiss;
  $('skills').onclick = () => {
    $('skillSearch').value='';
    listSkills();
    panel('skillPanel','选择本轮技能');
    $('skillSearch').focus();
  };
  $('skillSearch').oninput = listSkills;
  window.ondragover = e => {
    e.preventDefault();
    if (e.dataTransfer.types.includes('Files') && !blocked()) show('dropHint',true);
  };
  window.ondragleave = e => { if (!e.relatedTarget) show('dropHint',false); };
  window.ondrop = async e => {
    e.preventDefault();
    show('dropHint',false);
    if (blocked()) return;
    const batch = [...e.dataTransfer.files], conversation = conversationId;
    if (!batch.length) return;
    dismiss();
    if (batch.length>importLimits.MAX_DOCUMENTS) return notice(`一次最多拖入 ${importLimits.MAX_DOCUMENTS} 份资料。`);
    for (const file of batch) {
      const name = file.name;
      if (file.size>importLimits.MAX_FILE_BYTES) {
        importFile({name,event:'importError',message:`文件超过 ${importLimits.MAX_FILE_BYTES/1048576} MB，请拆分后重试。`});
        continue;
      }
      try {
        const data = await new Promise((resolve,reject)=>{
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(',')[1]);
          reader.onerror = reader.onabort = reject;
          reader.readAsDataURL(file);
        });
        if (conversationId!==conversation) return;
        send('importData',{name,data});
      } catch { importFile({name,event:'importError',message:'读取失败，请重新选择。'}); }
    }
  };
}
