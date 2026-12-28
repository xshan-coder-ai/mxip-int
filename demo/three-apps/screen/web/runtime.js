// A very small template runtime for this one page: fills {{ values }}, repeats <sc-for> (or, inside a list box,
// each="…"), keeps or drops <sc-if>, and changes only what differs, so that typing is never interrupted. No library.
'use strict';
const template = document.getElementById('page');
const stage = document.getElementById('stage');
const look = (path, v) => path.split('.').reduce((o, k) => (o === null || o === undefined ? undefined : o[k]), v);
const inner = (text) => text.replace(/[{}\s]/g, '');
const fill = (text, v) => text.replace(/\{\{ ?([\w.]+) ?\}\}/g, (m, p) => { const x = look(p, v); return x === undefined || x === null ? '' : x; });
const EVENTS = { onclick: 'click', onchange: 'change' };

function build(from, v, to) {
  for (const n of from.childNodes) {
    if (n.nodeType === 3) { to.append(fill(n.data, v)); continue; }
    if (n.nodeType !== 1) continue;
    const tag = n.localName;
    if (tag === 'sc-for') { for (const item of look(inner(n.getAttribute('list')), v) || []) build(n, { ...v, [n.getAttribute('as')]: item }, to); continue; }
    if (tag === 'sc-if') { if (look(inner(n.getAttribute('value')), v)) build(n, v, to); continue; }
    if (n.hasAttribute('each') && !v.each) { for (const item of look(n.getAttribute('each'), v) || []) { const one = document.createElement('div'); one.append(n.cloneNode(true)); build(one, { ...v, each: item }, to); } continue; }
    const e = n.cloneNode(false);
    e.removeAttribute('each');
    e.now = {};
    for (const a of [...n.attributes]) {
      if (EVENTS[a.name]) { e.removeAttribute(a.name); e.now[EVENTS[a.name]] = look(inner(a.value), v); }
      else if (a.name === 'checked') { e.removeAttribute('checked'); e.now.checked = !!look(inner(a.value), v); }
      else if (a.name === 'value' && ['input', 'textarea', 'select'].includes(tag)) { e.removeAttribute('value'); e.now.value = String(fill(a.value, v)); }
      else e.setAttribute(a.name, fill(a.value, v));
    }
    build(n, v, e);
    to.append(e);
  }
}

function settle(e, now) {
  e.onclick = now.click || null;
  const typed = e.localName === 'textarea' || (e.localName === 'input' && !['checkbox', 'radio'].includes(e.type));
  e.oninput = typed ? now.change || null : null;
  e.onchange = typed ? null : now.change || null;
  if (now.checked !== undefined && e.checked !== now.checked) e.checked = now.checked;
  if (now.value !== undefined && e.value !== now.value) e.value = now.value;
}

function merge(old, fresh) {
  for (let i = 0; i < fresh.childNodes.length; i++) {
    const a = old.childNodes[i], b = fresh.childNodes[i];
    if (!a) { const c = b.nodeType === 3 ? document.createTextNode(b.data) : b.cloneNode(false); old.append(c); if (b.nodeType === 1) { merge(c, b); settle(c, b.now); } continue; }
    if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) { const c = b.nodeType === 3 ? document.createTextNode(b.data) : b.cloneNode(false); a.replaceWith(c); if (b.nodeType === 1) { merge(c, b); settle(c, b.now); } continue; }
    if (b.nodeType === 3) { if (a.data !== b.data) a.data = b.data; continue; }
    for (const x of [...a.attributes]) if (!b.hasAttribute(x.name)) a.removeAttribute(x.name);
    for (const x of b.attributes) if (a.getAttribute(x.name) !== x.value) a.setAttribute(x.name, x.value);
    merge(a, b);
    settle(a, b.now);
  }
  while (old.childNodes.length > fresh.childNodes.length) old.lastChild.remove();
}

function draw(values) {
  const fresh = document.createElement('div');
  build(template.content, values, fresh);
  merge(stage, fresh);
}

function fit() {
  const s = Math.min(innerWidth / 1440, innerHeight / 810);
  stage.style.transform = `translate(${Math.max(0, (innerWidth - 1440 * s) / 2)}px, ${Math.max(0, (innerHeight - 810 * s) / 2)}px) scale(${s})`;
}
addEventListener('resize', fit);
fit();
