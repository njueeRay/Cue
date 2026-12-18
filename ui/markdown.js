'use strict';

// 仅解释可显示的语法。原文一律经文本节点，链接只交给原生打开。
function httpLink(value) {
  if (!/^https?:\/\/[^\s<>]+$/i.test(value)) return false;
  try {
    const u = new URL(value);
    return !u.username && !u.password && !!u.hostname;
  } catch { return false; }
}
function inline(parent, source, depth = 0) {
  if (!/[.\x60*_]|https?:\/\//i.test(source)) {
    parent.append(source);
    return;
  }
  const tokens = /(\x60[^\x60\n]+\x60)|\*\*([^*\n]+)\*\*|__([^_\n]+)__|\[([^\]\n]+)\]\((https?:\/\/[^\s<>()]*(?:\([^\s<>()]*\)[^\s<>()]*)*)\)|(https?:\/\/[^\s<>"'，。；！？、【】「」（）]+)|([^\s\[\]()<>，。；：、【】]{1,200}\.(?:pdf|docx?|pptx?|md|txt|markdown))(?:\s*[·，,、:：]?\s*((?:第\s*)?\d+\s*(?:页|段|张|节)|幻灯片\s*\d+))?/gi;
  let end = 0;
  for (const match of source.matchAll(tokens)) {
    let [raw, code, bold, emphasis, label, url, direct, file, location] = match;
    parent.append(source.slice(end, match.index));
    if (code) parent.append(el('code','',code.slice(1,-1)));
    else if (bold || emphasis) {
      const strong = el('strong');
      if (depth < 2) inline(strong, bold || emphasis, depth + 1);
      else strong.textContent = bold || emphasis;
      parent.append(strong);
    } else if (file) {
      const docs = ctx.documents.filter(d => file.endsWith(d.name) && d.kind !== 'private');
      if (docs.length === 1) {
        const doc = docs[0];
        parent.append(file.slice(0,-doc.name.length),button(raw.slice(file.length-doc.name.length),
          () => openReference(doc.id,location), 'ref'));
      } else parent.append(raw);
    } else {
      if (direct) {
        raw = direct.replace(/[.,;:!?\]}*]+$/,'');
        while (raw.endsWith(')') && raw.split(')').length > raw.split('(').length) raw = raw.slice(0,-1);
        url = raw;
      }
      if (!httpLink(url)) parent.append(raw);
      else {
        const link = el('a','',label || url);
        link.href = link.title = url;
        link.rel = 'noreferrer noopener';
        link.draggable = false;
        link.onclick = e => { e.preventDefault(); send('openURL',{url}); };
        link.onauxclick = e => e.preventDefault();
        parent.append(link);
      }
    }
    end = match.index + raw.length;
  }
  parent.append(source.slice(end));
}
function markdown(target, value, stream) {
  const source = value.replace(/\r\n?/g,'\n');
  if (stream?.source===source) return;
  // 只复用解析器在代码块外遇到完整空行的前缀，允许累积快照修订或重写。
  const reuse = stream?.anchor?.parentNode===target && source.startsWith(stream.prefix);
  const offset = reuse ? stream.prefix.length : 0;
  const fragment = document.createDocumentFragment();
  const lines = source.slice(offset).split('\n');
  const cells = line => line.trim().replace(/^\||\|$/g,'').split('|').map(v=>v.trim());
  const list = /^\s*(?:([-*+])|(\d+)[.)])\s+(.+)$/;
  let paragraph, boundary = 0, anchor;
  for (let i=0; i<lines.length; i++) {
    const line = lines[i], heading = line.match(/^(#{1,6})\s+(.+)/), item = line.match(list);
    if (!line.trim()) {
      paragraph = null;
      if (stream && i+1<lines.length && fragment.lastChild) {
        boundary = i+1;
        anchor = fragment.lastChild;
      }
      continue;
    }
    let node;
    if (/^\s{0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      node = el('hr');
    } else if (/^\s*\x60{3}/.test(line)) {
      const block = [];
      while (++i<lines.length && !/^\s*\x60{3}/.test(lines[i])) block.push(lines[i]);
      node = el('pre');
      node.append(el('code','',block.join('\n')));
    } else if (line.includes('|') && lines[i+1]?.includes('|') && cells(lines[i+1]).every(x=>/^:?-{3,}:?$/.test(x))) {
      node = el('div','table');
      const table = el('table');
      node.append(table);
      function row(data, tag) {
        const tr = el('tr');
        for (const part of cells(data)) {
          const cell = el(tag);
          inline(cell,part);
          tr.append(cell);
        }
        table.append(tr);
      }
      row(line,'th');
      i++;
      while (lines[i+1]?.includes('|')) row(lines[++i],'td');
    } else if (heading) {
      node = el('h'+Math.min(heading[1].length+2,6));
      inline(node,heading[2]);
    } else if (item) {
      node = el(item[1]?'ul':'ol');
      if (item[2]) node.start = Number(item[2]);
      let entry = item;
      do {
        const li = el('li');
        inline(li,entry[3]);
        node.append(li);
        entry = lines[i+1]?.match(list);
        if (!entry || !!entry[1] !== !!item[1]) break;
        i++;
      } while (entry);
    } else if (/^>\s?/.test(line)) {
      node = el('blockquote');
      inline(node,line.replace(/^>\s?/,''));
    } else {
      if (!paragraph) { paragraph = el('p'); fragment.append(paragraph); }
      else paragraph.append('\n');
      inline(paragraph,line);
      continue;
    }
    paragraph = null;
    fragment.append(node);
  }
  if (reuse) {
    while (target.lastChild!==stream.anchor) target.lastChild.remove();
    target.append(fragment);
  } else target.replaceChildren(fragment);
  if (stream) {
    stream.source = source;
    if (anchor) {
      stream.anchor = anchor;
      stream.prefix = source.slice(0,offset) + lines.slice(0,boundary).join('\n') + '\n';
    } else if (!reuse) stream.anchor = null;
  }
}
