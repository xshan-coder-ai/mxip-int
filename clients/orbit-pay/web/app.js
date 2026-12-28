'use strict';
// Orbit Pay's page. It shows what the server recorded and holds no secret: tokens arrive already masked.
const $ = (id) => document.getElementById(id);
const fmt = (n) => String(n).replace(/^(\d+)/, (d) => d.replace(/\B(?=(\d{3})+(?!\d))/g, ','));
const clock = (ms, sec) => new Date(ms).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', ...(sec ? { second: '2-digit' } : {}) });
const text = (id, v) => { if ($(id).textContent !== v) $(id).textContent = v; };
function el(tag, props, ...kids) { const e = Object.assign(document.createElement(tag), props || {}); e.append(...kids); return e; }

const WORD = { NEW: 'No answer yet', PENDING: 'Waiting for the bank', COMPLETED: 'Paid', FAILED: 'Not paid', REVERSING: 'Being returned', REVERSED: 'Money returned' };
const SAY = { NEW: 'We do not know yet whether MXIP has it. Sending it again is safe: it keeps its request key.', PENDING: 'The bank has not answered yet. Please do not pay again.',
  COMPLETED: 'The money arrived.', FAILED: 'No money moved. It is safe to make a new payment.', REVERSING: 'The bank is sending the money back.', REVERSED: 'The bank sent the money back.' };
const NEWS = { COMPLETED: 'is paid', FAILED: 'was not paid', REVERSING: 'is being returned', REVERSED: 'was returned', PENDING: 'is waiting' };
const FILTERS = [['all', 'All'], ['WAIT', 'Waiting'], ['COMPLETED', 'Paid'], ['FAILED', 'Not paid'], ['BACK', 'Returned']];

let S = null, screen = 'pay', kind = 't', quote = null, draft = null, shown = null, open = null, filter = 'all', told = '', timer = 0, busy = false, settled = null;

async function api(path, body) {
  let r;
  try {
    r = await fetch('/api/' + path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch (e) { throw new Error('Orbit Pay’s server does not answer.'); }
  const b = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== 'sign-in') { askSignIn(); throw new Error(b.error || 'Please sign in.'); }
  if (!r.ok) throw new Error(b.error || 'That did not work.');
  return b;
}
const guard = (errorId, fn) => async (ev) => { if (ev) ev.preventDefault(); text(errorId, ''); try { await fn(ev); } catch (e) { text(errorId, e.message); } };

// ---------------------------------------------------------------- signing in
function askSignIn() {
  clearTimeout(timer); S = null;
  $('nav').hidden = $('chip').hidden = true; $('lost').hidden = true;
  for (const x of document.querySelectorAll('.screen')) x.hidden = true;
  if ($('sign-in').hidden) { $('sign-in').hidden = false; $('password').focus(); }
}
$('sign-in').addEventListener('submit', guard('sign-in-error', async () => {
  await api('sign-in', { password: $('password').value });
  $('password').value = ''; $('sign-in').hidden = true;
  await start();
}));

// ---------------------------------------------------------------- the payment being written
const CLOSED = 'NGB0034567890'; // a closed account at both banks, the simulator and Northgate
function caseAmount(v) { // the bank simulator decides by the last three digits
  const n = v.replace(/\D/g, '').slice(0, 12), end = { slow: '777' }[$('case').value];
  return end && n ? (n.length > 3 ? n.slice(0, -3) : '250') + end : n;
}
function payload() {
  const p = kind === 'p';
  const b = { op_payment_ref: draft.ref, amount: p ? (quote ? quote.amount : '') : caseAmount($('amount').value), currency: p && quote ? quote.currency : 'IQD',
    creditor: { ngb_account: p ? (quote ? quote.account : '') : $('who').value }, purpose: p ? 'PERMIT_FEE' : 'TRANSFER' };
  if (p && quote) b.quote_id = quote.quote_id;
  return JSON.stringify(b, null, 2);
}
function written() { // the form changed: the message follows it
  $('body').value = payload(); drawForm();
}
async function newDraft() { draft = await api('draft', {}); $('key').value = draft.key; quote = null; written(); }
function drawForm() {
  $('kind-t').setAttribute('aria-pressed', kind === 't'); $('kind-p').setAttribute('aria-pressed', kind === 'p');
  $('for-t').hidden = kind !== 't'; $('for-p').hidden = kind !== 'p';
  text('who-account', 'Bank account ' + $('who').value);
  const a = kind === 'p' ? (quote ? quote.amount : '') : caseAmount($('amount').value);
  const ok = !!a && !/^0+$/.test(a);
  text('pay', busy ? 'Paying…' : ok ? 'Pay ' + fmt(a) + ' IQD' : 'Pay');
  $('pay').disabled = busy || !ok; $('send').disabled = busy;
  text('fee-a', quote ? fmt(quote.amount) + ' ' + quote.currency : 'No fee yet');
  text('fee-b', quote ? 'From the Civic Permits Registry. This price is held until ' + clock(Date.parse(quote.expires_at)) + '.' : 'Enter the permit number, then find the fee.');
}
async function send() {
  if (busy) return;
  busy = true; drawForm();
  try {
    const c = $('case').value;
    const r = await api('pay', { body: $('body').value, key: $('key').value, case: c === 'refuse' || c === 'slow' ? 'none' : c });
    shown = r.run;
    await refresh();
  } finally { busy = false; if (draft) drawForm(); }
}
async function sendAgain(id) { const r = await api('again', { run: id }); shown = r.run; show('pay'); await refresh(); }

// ---------------------------------------------------------------- the story of one payment
function tell(r) { // facts from the server, in plain words
  const who = r.to || (r.account ? 'Account ' + r.account : 'nobody'), money = (r.amount ? fmt(r.amount) : '?') + ' ' + r.currency, out = [];
  const add = (e, at, tone, t, d, head, sub, words) => out.push({ e, at, tone, t, d, head, sub, words });
  let answered = false;
  for (const e of r.events) {
    if (e.kind === 'sent') add(e, 0, 'go', answered ? 'Orbit Pay sent the same request again' : 'Orbit Pay sent the payment', 'With its request key, so it can never be paid twice.', 'Sending your payment', money + ' to ' + who, ['Sent it', 'Checking', 'Not yet']);
    if (e.kind === 'accepted') add(e, 1, 'go', 'MXIP wrote it down', 'We got a tracking number. The money has not moved yet.', 'MXIP has your payment', 'MXIP is passing it on to the bank.', ['Sent it', 'Wrote it down', 'Next']);
    if (e.kind === 'replay') add(e, 1, 'ok', 'MXIP recognised the request key', 'Same key, same tracking number. It is one payment.', 'Still only one payment', 'MXIP gave the same answer as before.', ['Sent it twice', 'Counted it once', 'Asked once']);
    if (e.kind === 'unsure') add(e, 1, 'wait', 'No clear answer from MXIP', 'We kept the request and its key.', 'We do not know yet', 'Sending it again is safe. It can never be paid twice.', ['Kept the key', 'No clear answer', 'Not known']);
    if (e.kind === 'no-token') add(e, 0, 'no', 'We could not get a token', e.raw, 'We could not get a token', e.raw, ['No token', 'Not asked', 'Not asked']);
    if (e.kind === 'refused') { const [h, s] = why(e); add(e, 1, 'no', 'MXIP said no', e.open ? 'An earlier try may still have arrived.' : 'Nothing was sent to the bank. No money moved.', h, e.open ? s + ' Then send this payment again: that is safe.' : s, ['Got a “no”', 'Refused it', 'Never asked']); }
    if (e.kind === 'final') {
      const by = e.by === 'webhook' ? 'MXIP told us, and its signature is genuine' : 'We asked MXIP';
      if (e.state === 'COMPLETED') add(e, 2, 'ok', 'Paid. ' + by, e.receipt ? 'Bank receipt ' + e.receipt : '', who + ' has the money', money + ' arrived.' + (e.receipt ? ' Bank receipt ' + e.receipt + '.' : ''), ['Knows it is paid', 'Told us', 'Paid']);
      else if (e.state === 'FAILED') add(e, 2, 'no', 'Not paid. ' + by, 'MXIP keeps the bank’s reason. Its support team can tell us.', 'The bank said no', 'No money moved. It is safe to make a new payment.', ['Knows it failed', 'Told us', 'Refused it']);
      else if (e.state !== 'PENDING') add(e, 2, 'wait', WORD[e.state] + '. ' + by, '', WORD[e.state], SAY[e.state], ['Knows it', 'Told us', WORD[e.state]]);
    }
    if (e.kind !== 'sent') answered = true;
  }
  const last = out[out.length - 1];
  if (last && r.status === 'PENDING' && S.now - last.e.at > 3000) {
    const slow = S.now - r.created > 20000;
    add({ at: last.e.at }, 2, 'wait', slow ? 'Still waiting for the bank' : 'Waiting for the bank', slow ? 'Waiting is not failing. Please do not pay again.' : 'MXIP will call us when it is done.',
      slow ? 'The bank is taking longer than usual' : 'Waiting for the bank', slow ? 'Please do not pay again. MXIP is finding out.' : 'MXIP will tell us when it is done.', ['Waiting', 'Asking the bank', slow ? 'Slow to answer' : 'Working']);
  }
  return out;
}
function why(e) {
  const t = S.token.state;
  if (e.status === 401) return t === 'removed' ? ['We sent no token', 'Get a token under Connection, then pay again.'] : t === 'typed' ? ['MXIP does not know this token', 'Get a real one under Connection, then pay again.'] : ['MXIP no longer accepts our token', 'Get a new token under Connection, then pay again.'];
  if (e.status === 403) return ['This token may look, but not pay', 'A payment needs a token that may send payments.'];
  return { 'idempotency-key-reused': ['This request key is already taken', 'One key belongs to one payment. Make a new key.'], 'duplicate-reference': ['This payment already exists', 'Every payment needs its own reference.'],
    'quote-invalid': ['The fee quote cannot be used', 'Find the fee again, then pay.'], 'too-many-decimals': ['That amount cannot be paid', 'Use whole dinars.'], 'unsupported-currency': ['MXIP does not accept this currency', 'Use IQD or USD.'] }[e.reason]
    || (e.status === 400 ? ['MXIP could not read the request', 'The message does not follow the agreed form.'] : ['MXIP refused the request', e.detail || 'Answer ' + e.status + '.']);
}
function drawStory() {
  const r = S.runs.find((x) => x.id === shown);
  if (r) S.now = Math.max(S.now, r.created);
  const steps = r ? tell(r) : [], c = steps[steps.length - 1] || (r && r.sending ? { at: 0, tone: 'go', head: 'Getting ready', sub: 'Orbit Pay is preparing the request.', words: ['Preparing', 'Waiting', 'Waiting'] } : null)
    || { at: -1, tone: 'go', head: 'Ready when you are', sub: 'Choose who gets the money, then press Pay.', words: ['Ready', 'Waiting', 'Waiting'] };
  text('hero-ref', r ? r.ref || 'No reference' : ''); text('hero-title', c.head); text('hero-sub', c.sub);
  $('hero-again').hidden = !(r && r.status === 'NEW' && !r.sending && steps.length);
  $('fill').className = c.tone; $('fill').style.width = Math.max(0, c.at) * 50 + '%';
  [0, 1, 2].forEach((k) => { const s = $('stop-' + k); s.className = 'stop' + (k === c.at ? ' now ' + c.tone : k < c.at ? ' lit' : ''); s.querySelector('.word').textContent = c.words[k]; });
  const mark = steps.map((x) => x.t + x.e.at).join('|');
  if ($('story').dataset.mark !== mark) {
    $('story').dataset.mark = mark;
    $('story').replaceChildren(...steps.map((x) => el('li', {}, el('time', { textContent: clock(x.e.at, true) }), el('div', {}, el('b', { textContent: x.t }), el('span', { textContent: x.d })))));
  }
  text('raw', r ? r.events.filter((e) => e.raw).map((e) => e.raw).join('\n\n────────\n\n') : 'Nothing sent yet.');
}

// ---------------------------------------------------------------- the other two screens
function drawList() {
  const all = S.runs.filter((r) => WORD[r.status]);
  const want = { all: () => true, WAIT: (r) => r.status === 'NEW' || r.status === 'PENDING', BACK: (r) => r.status.startsWith('REVERS') }[filter] || ((r) => r.status === filter);
  $('filters').replaceChildren(...FILTERS.map(([k, t]) => { const b = el('button', { type: 'button', textContent: t, onclick: () => { filter = k; drawList(); } }); b.setAttribute('aria-pressed', filter === k); return b; }));
  const rows = all.filter(want), d = all.find((r) => r.id === open) || rows[0];
  $('rows').replaceChildren(...rows.map((r) => {
    const b = el('button', { type: 'button', textContent: 'Open', onclick: () => { open = r.id; told = ''; drawList(); } }); b.setAttribute('aria-label', 'Open ' + r.ref);
    const th = el('th', { scope: 'row' }, r.to || r.account || 'Unknown', el('div', { textContent: r.ref + ', ' + clock(r.created) }));
    return el('tr', { className: d === r ? 'on' : '' }, th, el('td', { className: 'num', textContent: fmt(r.amount) + ' ' + r.currency }), el('td', {}, el('span', { className: 'tag ' + r.status, textContent: WORD[r.status] })), el('td', {}, b));
  }));
  $('no-rows').hidden = rows.length > 0; $('detail').hidden = !d;
  if (!d) return;
  const f = d.events.filter((e) => e.kind === 'final').pop();
  open = d.id; text('d-ref', d.ref); text('d-head', WORD[d.status]); text('d-say', SAY[d.status]); text('d-txn', d.txn || 'None yet'); text('d-receipt', d.receipt || 'None');
  text('d-news', !f ? 'Nothing yet' : f.by === 'webhook' ? 'Received at ' + clock(f.at) + ', signature is genuine' : 'We asked at ' + clock(f.at));
  $('d-ask').hidden = !d.txn; $('d-again').hidden = d.status !== 'NEW' || d.sending; $('d-told').hidden = !told; text('d-told', told);
}
function token() {
  const t = S.token, left = Math.max(0, Math.round((t.ends - S.now) / 60000)), pay = !S.scopes.length || t.scopes.includes('payments:write');
  return { ok: pay ? ['good', 'Token works, ends in ' + left + ' min', 'This token works', 'It ends in ' + left + ' minutes and may send payments.'] : ['', 'Token may only look', 'This token may only look', 'MXIP will refuse a payment sent with it.'],
    ended: ['', 'Token ran out', 'This token has run out', 'Orbit Pay gets a new one with the next payment.'], cancelled: ['bad', 'Token was cancelled', 'This token was cancelled', 'Get a new one to pay again.'],
    typed: ['', 'Token typed by hand', 'You typed this token', 'MXIP will check whether it is genuine.'], removed: ['bad', 'No token', 'We send no token', 'MXIP will not open the door without one.'],
    none: t.why ? ['bad', 'No token', 'We could not get a token', t.why] : ['', 'No token yet', 'No token yet', 'Orbit Pay gets one with the first payment.'] }[t.state];
}
function drawLink() {
  const [tone, chip, head, say] = token();
  $('chip').className = 'chip ' + tone; text('chip-text', chip);
  $('token-box').className = 'note ' + tone; text('token-head', head); text('token-say', say); text('token-shown', S.token.shown); text('tech-token', S.token.shown);
  if ($('cid').value !== S.client_id) $('cid').value = S.client_id;
  text('hook', S.webhook);
  $('news').replaceChildren(...(S.news.length ? S.news.map((n) => el('li', {}, el('time', { textContent: clock(n.at) }), el('b', { textContent: (n.ref || 'A payment') + ' ' + (NEWS[n.status] || n.status) }), el('i', { textContent: 'Signature is genuine' }))) : [el('li', { textContent: 'Nothing yet.' })]));
}
function show(name) {
  screen = name;
  for (const n of ['pay', 'list', 'link']) $('screen-' + n).hidden = n !== name;
  for (const b of $('nav').children) b.setAttribute('aria-pressed', b.dataset.screen === name);
}
function draw() { drawStory(); drawLink(); if (screen === 'list') drawList(); }

async function refresh() {
  clearTimeout(timer);
  try {
    S = await api('state'); $('lost').hidden = true; draw();
  } catch (e) {
    if (!$('sign-in').hidden) return;
    text('lost', e.message + ' Trying again.'); $('lost').hidden = false;
  }
  const r = S && S.runs.find((x) => x.id === shown);
  if (r && draft && r.ref === draft.ref && r.status !== 'NEW' && !r.sending && settled !== r.id) {
    settled = r.id;                                                  // the next payment never carries this one's key
    if (r.status === 'REFUSED') $('key').value = draft.key = (await api('draft', {}).catch(() => draft)).key;
    else await newDraft().catch(() => {});
  }
  const moving = r && (r.sending || r.status === 'PENDING');
  timer = setTimeout(refresh, moving ? 1000 : 5000);
}
async function start() {
  S = await api('state');
  $('sign-in').hidden = true; $('nav').hidden = $('chip').hidden = false;
  if (!$('who').options.length) for (const [k, v] of Object.entries(S.payees)) $('who').append(el('option', { value: k, textContent: v }));
  const looks = S.scopes.includes('payments:read'); $('case-read').hidden = $('case-read').disabled = !looks;
  $('scopes').hidden = !S.scopes.length;
  if ($('scopes').children.length === 1) for (const s of S.scopes) {
    $('scopes').append(el('label', {}, el('input', { type: 'checkbox', value: s, checked: true }), el('span', { textContent: { 'payments:write': 'Send payments', 'payments:read': 'Look up payments', 'permits:read': 'Find permit fees' }[s] || s }), el('code', { className: 'mono soft', textContent: s })));
  }
  shown = shown || (S.runs[0] && S.runs[0].id);
  await newDraft(); show(screen); await refresh();
}

// ---------------------------------------------------------------- buttons
document.addEventListener('click', (ev) => { const b = ev.target.closest('[data-screen]'); if (b && S) { show(b.dataset.screen); draw(); } });
$('kind-t').onclick = () => { kind = 't'; written(); };
$('kind-p').onclick = () => { kind = 'p'; if ($('case').value === 'refuse' || $('case').value === 'slow') $('case').value = 'none'; written(); };
$('who').onchange = written;
$('amount').oninput = () => { const n = $('amount').value.replace(/\D/g, '').slice(0, 12); $('amount').value = fmt(n); written(); };
$('amount').onchange = () => { $('amount').value = fmt(caseAmount($('amount').value)); written(); };
$('case').onchange = () => { const c = $('case').value; if (c === 'refuse' || c === 'slow') kind = 't'; if (c === 'refuse') $('who').value = CLOSED; else if ($('who').value === CLOSED) $('who').selectedIndex = 0; if (c === 'slow') $('amount').value = fmt(caseAmount($('amount').value)); else if (/777$/.test($('amount').value)) $('amount').value = '250,000'; written(); };
$('permit').oninput = () => { quote = null; written(); };
$('find-fee').onclick = guard('pay-error', async () => { quote = await api('quote', { permit: $('permit').value }); written(); });
$('permit').onkeydown = (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); $('find-fee').click(); } };
$('pay-form').addEventListener('submit', guard('pay-error', send));
$('send').onclick = guard('pay-error', send);
$('new-key').onclick = guard('pay-error', async () => { $('key').value = (await api('draft', {})).key; });
$('tech-flip').onclick = () => { const on = $('tech').hidden; $('tech').hidden = !on; $('tech-flip').setAttribute('aria-expanded', on); text('tech-word', on ? 'Hide' : 'Show'); };
$('hero-again').onclick = guard('pay-error', () => sendAgain(shown));
$('d-again').onclick = async () => { try { await sendAgain(open); } catch (e) { told = e.message; drawList(); } };
$('d-ask').onclick = async () => { try { told = (await api('ask', { run: open })).raw; } catch (e) { told = e.message; } await refresh(); };
$('get-token').onclick = guard('token-error', async () => {
  const chosen = [...$('scopes').querySelectorAll('input:checked')].map((x) => x.value);
  if (S.scopes.length && !chosen.length) throw new Error('Choose at least one thing the token should let us do.');
  if ($('case').value === 'cancelled') $('case').value = 'none';
  try { await api('token', S.scopes.length ? { scopes: chosen } : {}); } finally { await refresh(); }
});
$('use-typed').onclick = guard('token-error', async () => { if (!$('typed').value.trim()) throw new Error('Paste or type a token first.'); await api('token/typed', { token: $('typed').value }); await refresh(); });
$('use-none').onclick = guard('token-error', async () => { await api('token/typed', { token: '' }); await refresh(); });
$('sign-out').onclick = async () => { await api('sign-out', {}).catch(() => {}); draft = null; shown = null; askSignIn(); };

start().catch((e) => { if ($('sign-in').hidden) { text('lost', e.message + ' Reload the page to try again.'); $('lost').hidden = false; } });
