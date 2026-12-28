// What the one screen shows and what its buttons do. Every value comes from one of the apps; nothing is made up here.
'use strict';
const quick = new URLSearchParams(location.search).has('fast');           // the tests do not wait for the animation
const STEP_MS = quick ? 90 : 1100, POLL_MS = quick ? 250 : 500;
const still = matchMedia('(prefers-reduced-motion: reduce)');
const TONE = { ok: { bg: '#dff2e8', fg: '#0b4a31' }, bad: { bg: '#fce6e3', fg: '#861810' }, wait: { bg: '#fdf0d2', fg: '#5f3c00' } };
const GOOD = { fg: '#0b5c3c', bg: '#dff2e8' }, BAD = { fg: '#971c13', bg: '#fce6e3' }, ODD = { fg: '#704600', bg: '#fdf0d2' }, OFF = { fg: '#4a5460', bg: '#e9ecef' };
const GREEN = '#2c7a58', RED = '#b3261e', YELLOW = '#8a5a00', INK = '#1b2229', LINE = { ok: GREEN, go: GREEN, bad: RED, wait: YELLOW };
const PORTS = { 'psp>tok': [178, 62, 240, 62], 'psp>gw': [178, 130, 240, 130], 'gw>mi': [432, 130, 520, 130], 'mi>led': [520, 198, 432, 198], 'gw>led': [336, 164, 336, 164],
  'mi>btok': [696, 62, 758, 62], 'mi>core': [696, 130, 758, 130], 'core>acc': [860, 164, 860, 164] };
const NODES = ['psp', 'tok', 'gw', 'led', 'mi', 'btok', 'core', 'acc'], EDGES = ['psptok', 'pspgw', 'gwmi', 'miled', 'gwled', 'mibtok', 'micore', 'coreacc'];
const CHECKS = ['Genuine', 'Not expired', 'Not cancelled', 'Client is active', 'Allowed to do this', 'Within its limit'];
const START = ['psp', 'psp', 'go', 'Choose a case and play it, or send your own request', 'The path of the request appears here, step by step.', '', ''];
const SETTLEMENT = 'OPSETTLE01', KARIM = 'NGB0012345678';

const s = { sel: 'ok', tabs: { o: 0, m: 0, b: 0 }, id: '', secret: '', grant: 'cc', w: true, ref: false, renew: true, auth: 'bearer', token: '', method: 'POST',
  path: '/payments/v1/', heads: [], body: '', nn: '', nw: true, note: null, mxIn: '', shown: '', bank: 'NGB', bankList: [], apps: { orbit: null, mxip: null, banks: {} }, setup: { ready: false, text: 'Starting…' },
  steps: [], story: null, run: null, i: 0, playing: false, moved: true, working: '', error: '', ready: false };

const http = async (method, path, body) => {
  let r;
  try { r = await fetch(path, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) }); }
  catch (e) { throw new Error('The screen’s own server does not answer.'); }
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(out.error || `Unexpected answer: ${r.status}`);
  return out;
};
const get = (path) => http('GET', path), tell = (app, path, body = {}) => http('POST', `/api/do/${app}${path}`, body);
const money = (x) => { const [w, p] = String(x).split('.'); return w.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (p ? '.' + p : ''); };
const clock = (sec) => new Date(sec * 1000).toTimeString().slice(0, 5);
const short = (t, n) => (t.length > n ? t.slice(0, n - 1) + '…' : t);
const claims = (t) => { try { const p = t.trim().split('.'); return p.length === 3 ? JSON.parse(atob(p[1].replace(/-/g, '+').replace(/_/g, '/'))) : null; } catch (e) { return null; } };
const set = (change) => { Object.assign(s, change); paint(); };

// One button at a time. Its name is shown while the apps work, and what went wrong if something did.
async function work(name, job) {
  if (s.working) return;
  set({ working: name, error: '' });
  try { await job(); } catch (e) { s.error = e.message; }
  s.working = '';
  await refresh(true);
}

// ---------------------------------------------------------------- what the apps say
let asked = 0;
async function refresh(force) {
  if (!force && s.run && !finished()) return;                             // balances change when the path has shown why
  const mine = ++asked;
  try {
    const { setup, bankList, ...apps } = await get('/api/state');
    if (mine !== asked) return;
    const link = (a) => a.mxip && a.mxip.banks[s.bank] && a.mxip.banks[s.bank].secret, before = link(s.apps);
    s.setup = setup; s.bankList = bankList;
    s.apps = apps;
    if (link(apps) && link(apps) !== before) s.mxIn = link(apps);
    if (apps.orbit && setup.ready && !s.ready) await first();
  } catch (e) { s.error = e.message; }
  paint();
}
async function first() {
  s.ready = true;
  const c = s.apps.orbit.clients.find((x) => x.name === 'Orbit Pay'), t = s.apps.orbit.tokens.find((x) => x.name === 'Current token');
  Object.assign(s, { id: c.id, secret: c.secret, token: t ? t.value : '' });
  await fresh();
}
async function fresh() {
  const n = await tell('orbit', '/api/next');
  Object.assign(s, { method: 'POST', path: '/payments/v1/', body: JSON.stringify({ op_payment_ref: n.ref, amount: '250000', currency: 'IQD', creditor: { ngb_account: KARIM }, purpose: 'TRANSFER' }, null, 2),
    heads: [{ k: 'Content-Type', v: 'application/json', on: true }, { k: 'Idempotency-Key', v: n.key, on: true }, { k: 'X-Correlation-ID', v: n.ref, on: true }] });
}

// ---------------------------------------------------------------- following one request
let pollTimer, stepTimer, moveTimer;
const finished = () => !s.story || (s.story.done && s.i >= s.steps.length - 1);
function follow(run, from = 0) {
  clearTimeout(pollTimer); clearTimeout(stepTimer);
  Object.assign(s, { run, story: from ? { ...s.story, done: false } : { done: false, ans: null, fin: null, stop: null, dec: null, ansAt: null }, steps: from ? s.steps : [], i: Math.max(0, from - 1), playing: true, moved: true });
  const began = Date.now(); let hadBank = false;
  const poll = async () => {
    try {
      const story = await get('/api/story/' + run);
      if (s.run !== run) return;
      if (from && story.held && story.steps.length <= from && Date.now() - began < 60000) story.done = false;   // it waited before; wait for what comes next
      const hadToken = s.steps.some((x) => x[0] === 'tok' && x[2] === 'ok'), empty = !s.steps.length;
      s.story = story; s.steps = story.steps; s.i = Math.min(s.i, Math.max(0, s.steps.length - 1));
      if (!hadToken && s.steps.some((x) => x[0] === 'tok' && x[2] === 'ok')) await newToken();
      if (story.bank && !hadBank) { hadBank = true; showBank(story.bank); }
      if (empty && s.steps.length) move();
      paint();
    } catch (e) { s.error = e.message; s.story = { ...s.story, done: true }; }
    if (s.run === run && !s.story.done) pollTimer = setTimeout(poll, POLL_MS);
  };
  poll();
  clearTimeout(stepTimer); stepTimer = setTimeout(tick, STEP_MS);
  paint();
}
function showBank(code) { s.bank = code; const l = s.apps.mxip && s.apps.mxip.banks[code]; s.mxIn = l ? l.secret : ''; }
async function newToken() {                                               // the token that Orbit Pay just got is attached from now on
  const { orbit } = await get('/api/state');
  if (!orbit) return;
  s.apps = { ...s.apps, orbit };
  if (orbit.tokens[0]) s.token = orbit.tokens[0].value;
}
function tick() {
  clearTimeout(stepTimer);
  if (!s.playing) return;
  if (s.i < s.steps.length - 1) { s.i++; move(); }
  if (finished()) { s.playing = false; refresh(true); return; }
  stepTimer = setTimeout(tick, STEP_MS);
}
function move() {
  clearTimeout(moveTimer);
  s.moved = still.matches || quick;
  paint();
  if (!s.moved) moveTimer = setTimeout(() => set({ moved: true }), 50);
}
function show(i, playing = false) {
  clearTimeout(stepTimer);
  const was = finished();
  s.i = Math.max(0, Math.min(s.steps.length - 1, i)); s.playing = playing;
  move();
  if (playing) stepTimer = setTimeout(tick, STEP_MS); else if (finished() && !was) refresh(true);
}

// ---------------------------------------------------------------- the buttons
const signIn = () => ({ id: s.id.trim(), secret: s.secret, grant: s.grant, write: s.w, refund: s.ref });
const request = (token, again) => ({ method: s.method, path: s.path.trim(), auth: s.auth, token, headers: s.heads.filter((h) => h.on && h.k.trim()).map(({ k, v }) => ({ k, v })), body: s.method === 'POST' ? s.body : '', renew: s.renew, again: !!again });
const start = async (what) => follow((await tell('orbit', '/api/run', what)).run);
const playCase = () => work('Preparing the case…', async () => {
  const c = await http('POST', '/api/case/' + s.sel, {});
  Object.assign(s, { tabs: { ...s.tabs, o: c.send ? 0 : 1, m: 0 }, id: c.ask.id, secret: c.ask.secret, grant: c.ask.grant, w: c.ask.write, ref: c.ask.refund, renew: c.renew, auth: c.auth, method: c.method, path: c.path, body: c.body, heads: c.headers, shown: c.shown || '', note: null });
  showBank(c.bank);
  if (c.token !== '$new') s.token = c.token;
  await start({ ...(c.sign_in ? { ask: signIn() } : {}), ...(c.send ? { send: request(c.token, c.again) } : {}) });
});
const send = () => work('Sending…', () => start({ send: request(s.token.trim()) }));
const again = () => { if (s.story && s.story.held && s.run) follow(s.run, s.steps.length); };   // something was put right: watch the waiting payment

function values() {
  const { orbit, mxip, banks } = s.apps, bank = banks[s.bank], here = s.bankList.find((b) => b.code === s.bank) || { name: 'Bank', start: '' }, cur = s.steps[s.i] || START, last = s.steps.length > 0 && s.i === s.steps.length - 1, over = last && finished(), st = s.story || {};
  const typed = (k) => (e) => set({ [k]: e.target.value }), flip = (k) => () => set({ [k]: !s[k] }), act = (name, job) => () => work(name, job);
  // the path
  const n = {}, e = {};
  NODES.forEach((k) => { n[k] = { c: '#aeb8c1', c2: '#5a646e', t: 'Idle', r: '0px', g: 'transparent' }; });
  EDGES.forEach((k) => { e[k] = { c: '#aeb8c1', w: '2' }; });
  s.steps.slice(0, s.i + 1).forEach(([f, t, tone], j) => {
    const now = j === s.i, before = s.steps[j - 1], relay = tone === 'bad' && ((before && before[2] === 'bad' && before[0] !== f) || (f === 'gw' && s.steps.slice(0, j).some((x) => x[2] === 'bad' && x[0] === 'core' && x[3] === 'The bank says no')) || (f === 'mi' && t === 'led'));
    n[f] = relay ? { ...n[f], c: GREEN, c2: GREEN, t: 'Passed it back' } : { ...n[f], c: LINE[tone], c2: LINE[tone], t: { ok: 'Done', go: 'Done', bad: 'Refused', wait: 'Waiting' }[tone] };
    if (t !== f) {
      const no = tone === 'bad' && t === 'psp';
      if (n[t].t === 'Idle' || now) n[t] = { ...n[t], c: no ? RED : GREEN, c2: no ? RED : GREEN, t: no ? 'Got a refusal' : now && !over ? 'Receiving' : 'Done' };
      if (tone === 'wait') n[t] = { ...n[t], c: YELLOW, c2: YELLOW, t: 'Waiting' };
      e[e[f + t] ? f + t : t + f] = { c: LINE[tone], w: now ? '5' : '3' };
    }
    if (now) [f, t].forEach((k) => { n[k].r = '4px'; n[k].g = tone === 'bad' ? '#f6cdc8' : tone === 'wait' ? '#f7e0ae' : '#bfe3d1'; });
  });
  const d = PORTS[cur[0] + '>' + cur[1]], q = d || PORTS[cur[1] + '>' + cur[0]], p = q ? ((d ? s.moved : !s.moved) ? q.slice(2) : q.slice(0, 2)) : [0, 0];
  let room = 14; const lines = [];
  for (const l of cur[5].split('\n')) { room -= Math.max(1, Math.ceil(l.length / 55)); if (room < 1 && lines.length) { lines.push('…'); break; } lines.push(l); }
  // Orbit Pay
  const parsed = (() => { try { return JSON.parse(s.body); } catch (x) { return null; } })(), account = parsed && parsed.creditor ? parsed.creditor.ngb_account : '';
  const payees = s.bankList.flatMap((b) => ((banks[b.code] && banks[b.code].accounts) || []).slice(1).map((a) => ({ id: a.id, t: `${a.holder}, ${b.name}` })));
  const tokens = orbit ? orbit.tokens : [], mine = tokens.find((x) => x.value === s.token.trim()), said = claims(s.token), hasAns = !!st.ans && s.i >= st.ansAt, hasFin = over && !!st.fin;
  let valid = true; try { JSON.parse(s.body); } catch (x) { valid = false; }
  const scope = mine ? mine.scope : said ? String(said.scope || '') : '', who = mine ? mine.client : said ? short(String(said.client_id || said.azp || 'unknown client'), 20) : '';
  const change = (i, v) => set({ heads: s.heads.map((h, j) => (j === i ? { ...h, ...v } : h)) });
  const sum = !st.ans ? { ...OFF, a: s.run && !over ? 'Waiting for the answer' : 'No answer yet', b: '' } : hasFin ? { ...TONE[st.fin.tone], a: 'Final answer: ' + st.fin.t, b: st.fin.d } : hasAns ? { ...TONE[st.ans.tone], a: st.ans.s, b: st.ans.why } : { ...OFF, a: 'Waiting for the answer', b: '' };
  // MXIP
  const seen = st.stop !== null && st.stop !== undefined && hasAns;
  const clients = (mxip ? mxip.clients : []).slice(-4).map((c) => {
    const own = tokens.find((t) => t.cid === c.client_id && t.state === 'ok'), limited = c.limit === 'trial', base = { n: c.name, may: (c.may === 'pay' ? 'pay and read' : 'read only') + (limited ? ', 20 a minute' : '') };
    if (c.state === 'off') return { ...base, ...BAD, t: 'Suspended', b: 'Reactivate', go: act(`Reactivating ${c.name}…`, () => tell('mxip', `/api/clients/${c.client_id}/on`)) };
    if (limited) return { ...base, ...GOOD, t: 'Active', b: 'Use up limit', go: act(`Sending many requests as ${c.name}…`, async () => { if (!own) throw new Error(`${c.name} has no working token.`); if (!(await tell('orbit', '/api/use-up', { token: own.value })).limit_reached) throw new Error('The limit was not reached.'); s.token = own.value; }) };
    return { ...base, ...GOOD, t: 'Active', b: 'Suspend', go: act(`Suspending ${c.name}, until the gateway knows it…`, async () => { await tell('mxip', `/api/clients/${c.client_id}/off`); if (own) await tell('orbit', '/api/until-refused', { token: own.value }); }) };
  });
  const link = mxip && mxip.banks[s.bank] ? mxip.banks[s.bank].state : 'ready';
  // the bank
  const accounts = bank ? bank.accounts : [], poor = accounts.length && +accounts[0].balance.replace(/,/g, '') < 1000000, shop = accounts[accounts.length - 1], moved = bank && bank.moves[0];
  const tab = {}; Object.entries({ o: 3, m: 4, b: 2 }).forEach(([k, m]) => { for (let j = 0; j < m; j++) { const on = s.tabs[k] === j; tab[k + j] = { on, bg: on ? '#ffffff' : 'transparent', fg: on ? INK : '#ffffff', pick: () => set({ tabs: { ...s.tabs, [k]: j } }) }; } });
  return { ...s, n, e, tab, sum, zone: s.run && st.bank ? (s.bankList.find((b) => b.code === st.bank) || here).name : 'The bank', bankName: here.name, bankStart: here.start, pickBank: (x) => { showBank(x.target.value); paint(); }, payees, payTo: payees.some((x) => x.id === account) ? account : '',
    setPayTo: (x) => { if (parsed && x.target.value) { parsed.creditor = { ngb_account: x.target.value }; set({ body: JSON.stringify(parsed, null, 2) }); } }, off: { o: !orbit, m: !mxip, b: !bank }, msg: s.error ? { t: s.error, c: '#971c13' } : { t: s.working || s.setup.text, c: '#505a64' },
    cur: { title: cur[3], detail: cur[4], msg: lines.join('\n') }, pos: s.steps.length ? `${s.i + 1}/${s.steps.length}${st.done ? '' : '…'}` : '',
    pk: { x: p[0] - 23 + 'px', y: p[1] - 12 + 'px', o: q ? 1 : 0, bg: cur[2] === 'bad' ? RED : cur[2] === 'wait' ? YELLOW : INK, key: cur[6] === 'token' || cur[6] === 'id', tr: s.moved && !still.matches ? 'transform 0.7s ease-in-out' : 'none' },
    bar: TONE[cur[2]] || TONE.ok, log: s.steps.slice(0, s.i + 1).slice(-20).map((x, j, all) => ({ title: x[3], t: { ok: 'Passed', go: 'Sent', bad: 'Refused', wait: 'Waiting' }[x[2]], tc: LINE[x[2]], w: j === all.length - 1 ? 600 : 400 })),
    pick: (x) => { s.sel = x.target.value; playCase(); }, playCase, play: () => { if (s.playing) show(s.i); else show(last ? 0 : s.i, true); }, playLabel: s.playing ? 'Pause' : last ? 'Play again' : 'Play', next: () => show(s.i + 1), back: () => show(s.i - 1), end: () => show(s.steps.length - 1),
    // Orbit Pay
    read: !s.token.trim() ? { ...ODD, t: 'No token yet. Paste one, or assign one above.' } : !said ? { ...ODD, t: 'This does not look like a token. You can still send it.' } : { ...(mine && mine.state === 'ok' ? GOOD : ODD), t: `${who}, ${mine && mine.state === 'cancelled' ? 'cancelled' : (said.exp * 1000 < Date.now() ? 'ended ' : 'ends ') + clock(said.exp)}, ${scope.includes('write') ? 'may read and pay' : scope.includes('payments:read') ? 'may only read' : 'opens nothing'}${mine ? '.' : '. Not one of Orbit Pay’s.'}` },
    mine: tokens.map((x) => ({ id: x.tid, n: x.name, d: x.state === 'cancelled' ? 'cancelled' : (x.state === 'ended' ? 'ended ' : 'ends ') + clock(x.ends) })), tokPick: mine ? mine.tid : '', setTokPick: (x) => { const t = tokens.find((y) => y.tid === x.target.value); if (t) set({ token: t.value, auth: 'bearer' }); },
    bs: valid ? { t: 'Valid JSON', c: '#0b5c3c' } : { t: 'Not valid JSON', c: '#704600' }, heads: s.heads.map((h, i) => ({ ...h, flip: () => change(i, { on: !h.on }), setK: (x) => change(i, { k: x.target.value }), setV: (x) => change(i, { v: x.target.value }) })),
    pays: (orbit ? orbit.payments : []).slice(0, 5).map((x) => ({ ref: x.ref, amt: `${money(x.amount)} ${x.currency}`, ...{ COMPLETED: { ...GOOD, t: 'Paid' }, FAILED: { ...BAD, t: 'Not paid' }, PENDING: { ...ODD, t: 'Waiting for the bank' } }[x.status], read: () => set({ tabs: { ...s.tabs, o: 0 }, method: 'GET', path: '/payments/v1/' + x.txn }) })),
    setId: typed('id'), setSecret: typed('secret'), setGrant: typed('grant'), flipW: flip('w'), flipRef: flip('ref'), flipRenew: flip('renew'), setAuth: typed('auth'), setToken: typed('token'), setMethod: typed('method'), setPath: typed('path'), setBody: typed('body'),
    getToken: act('Asking for a token…', () => start({ ask: signIn() })), send, fresh: act('', fresh), cancelTok: act('Cancelling, until the gateway knows it…', async () => { if (!mine) throw new Error('This is not one of Orbit Pay’s tokens.'); await tell('orbit', '/api/cancel', { token: mine.value }); }),
    newKey: () => set({ heads: s.heads.map((h) => (h.k.toLowerCase() === 'idempotency-key' ? { ...h, v: crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g, (c) => (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16)), on: true } : h)) }),
    // MXIP
    checks: CHECKS.map((x, k) => ({ n: x, ...(!seen ? { ...OFF, t: 'Not yet' } : st.stop === -1 ? { ...OFF, t: 'No token' } : k < st.stop ? { ...GOOD, t: 'Passed' } : k === st.stop ? { ...BAD, t: 'Failed' } : { ...OFF, t: 'Skipped' }) })), clients, setNn: typed('nn'), flipNw: flip('nw'),
    reg: act('Registering, until the gateway knows the client…', async () => { const c = await tell('mxip', '/api/clients', { name: s.nn.trim(), may: s.nw ? 'pay' : 'read', limit: 'none' }); Object.assign(s, { nn: '', note: { t: `${short(c.name, 26)} is registered.`, name: c.name, id: c.client_id, s: c.secret } }); }),
    newSec: act('Making a new secret…', async () => { const c = mxip.clients.find((x) => x.name === 'Orbit Pay'), r = await tell('mxip', `/api/clients/${c.client_id}/new-secret`); s.note = { t: 'Orbit Pay has a new secret.', name: 'Orbit Pay', id: c.client_id, s: r.secret }; }),
    give: act('', async () => { await tell('orbit', '/api/client', { name: s.note.name, id: s.note.id, secret: s.note.s }); Object.assign(s, { tabs: { ...s.tabs, o: 1 }, id: s.note.id, secret: s.note.s, note: null }); }),
    bk: link === 'refused' ? { ...BAD, t: `${here.name} does not let MXIP in`, d: 'Payments wait until this is put right.' } : link === 'unreachable' ? { ...ODD, t: `${here.name} does not answer`, d: 'Payments wait, and are tried again.' } : link === 'token' ? { ...GOOD, t: 'Signed in', d: `MXIP has a token at ${here.name}.` } : { ...GOOD, t: 'Ready', d: 'MXIP signs in with the next payment.' },
    setMxIn: typed('mxIn'), saveSec: act('Saving, and trying it at the bank…', async () => { const r = await tell('mxip', '/api/bank-link/' + s.bank, { secret: s.mxIn.trim() }); if (r.result === 'refused') throw new Error('Saved, but the bank refuses this secret.'); if (r.result === 'unreachable') throw new Error('Saved, but the bank does not answer.'); s.shown = ''; again(); }),
    ledgerAway: !!(mxip && mxip.ledger_away), flipLedger: act('', () => tell('mxip', '/api/ledger', { seconds: mxip.ledger_away ? 0 : 8 })),
    // the bank
    pt: bank && !bank.partner ? { ...BAD, t: 'Suspended', b: 'Reactivate' } : { ...GOOD, t: 'Active', b: 'Suspend' }, flipPartner: act('', async () => { await tell(s.bank, '/api/partner', { active: !bank.partner }); if (!bank.partner) again(); }),
    mp: bank && !bank.may_pay ? { ...BAD, t: 'Not permitted', b: 'Permit' } : { ...GOOD, t: 'Permitted', b: 'Withdraw' }, flipMay: act('', () => tell(s.bank, '/api/may-pay', { may: !bank.may_pay })),
    bt: { none: { ...OFF, t: 'None yet', b: 'End it' }, valid: { ...GOOD, t: 'Valid', b: 'End it' }, ended: { ...ODD, t: 'Ended', b: 'End it' } }[bank ? bank.token : 'none'], endBank: act('', () => tell(s.bank, '/api/end-token')),
    bankSec: act('', async () => { s.shown = (await tell(s.bank, '/api/new-secret')).secret; }), modes: [['ok', 'Normally'], ['slow', 'Slowly, after 5 seconds'], ['late', 'Move the money, but lose the answer'], ['closed', 'Closed for 12 seconds']].map(([m, t]) => ({ t, on: !!bank && bank.mode === m, pick: act('', () => tell(s.bank, '/api/mode', { mode: m })) })),
    dec: over && st.dec && st.bank === s.bank ? { ...TONE[st.dec.tone], t: st.dec.t, d: st.dec.d } : { ...OFF, t: over ? 'The bank was not asked' : 'Nothing decided yet', d: over ? 'The request stopped before the bank.' : '' },
    accs: accounts.map((a) => ({ h: a.holder, id: a.id, bal: a.balance, st: a.open ? 'Open' : 'Closed', sc: a.open ? '#0b5c3c' : '#971c13', hl: hasFin && st.fin.t === 'COMPLETED' && st.bank === s.bank && moved && moved.creditor === a.id ? '#e3f0eb' : 'transparent' })),
    emptyB: poor ? 'Refill settlement' : 'Nearly empty settlement', flipEmpty: act('', () => tell(s.bank, '/api/settlement', { low: !poor })), closeB: shop ? `${shop.open ? 'Close' : 'Open'} ${shop.holder}` : 'Close account', flipClose: act('', () => tell(s.bank, '/api/account', { id: shop.id, open: !shop.open })),
    lastMove: moved ? `Last: ${moved.amount} IQD to ${moved.holder}, receipt ${moved.ngb_ref}` : 'No money has moved yet.' };
}
function paint() { draw(values()); }
window.demo = s;                                                          // for the tests: read only
paint();
refresh(true);
setInterval(() => { if (!s.working) refresh(false); }, 2000);
