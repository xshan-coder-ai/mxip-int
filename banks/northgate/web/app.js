'use strict';
// Northgate Bank's staff page. It shows what the bank recorded and does what the staff press.
const $ = (id) => document.getElementById(id);
const text = (id, v) => { if ($(id).textContent !== v) $(id).textContent = v; };
const clock = (ms) => new Date(ms).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
const fmt = (n) => String(n || '?').replace(/^\d+/, (d) => d.replace(/\B(?=(\d{3})+(?!\d))/g, ','));
function el(tag, props, ...kids) { const e = Object.assign(document.createElement(tag), props || {}); e.append(...kids); return e; }

// result -> the question that stopped it (7: none), tag, tone, reason
const RESULT = {
  POSTED: [7, 'Paid', 'ok'], ALREADY_DONE: [2, 'Seen before', 'odd'],
  TOKEN_ENDED: [0, 'Refused', 'no', 'MXIP’s token had ended, so the bank did not look any further.'],
  TransferNotPermitted: [1, 'Refused', 'no', 'MXIP may not pay from Orbit Pay’s account.'],
  InvalidCreditorAccount: [3, 'Refused', 'no', 'There is no account with this number.'],
  AccountClosed: [4, 'Refused', 'no', 'The receiving account is closed.'],
  AmountLimitExceeded: [5, 'Refused', 'no', 'It is above the limit for one transfer.'],
  InsufficientFunds: [6, 'Refused', 'no', 'Orbit Pay’s account does not hold enough.'],
  UNREADABLE: [-1, 'Not readable', 'odd', 'The bank could not read the message.'],
};
let S = null, screen = 'transfers', chosen = null, timer = 0;

async function api(path, body) {
  let r;
  try { r = await fetch('/api/' + path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }); }
  catch (e) { throw new Error('The bank’s server does not answer.'); }
  const b = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== 'sign-in') askSignIn();
  if (!r.ok) throw new Error(b.error || 'That did not work.');
  return b;
}
function askSignIn() {
  clearTimeout(timer); S = null; $('desk').hidden = true; $('secret-box').hidden = true; text('secret', '');
  if ($('front').hidden) { $('front').hidden = false; $('password').focus(); }
}
const name = (id) => { const a = S.accounts.find((x) => x.id === id); return a ? a.holder : 'Account ' + (id || '?'); };

function drawTransfers() {
  const list = S.transfers, x = list.find((t) => t.id === chosen) || list[0];
  $('no-transfers').hidden = list.length > 0; $('chosen').hidden = !x;
  const mark = JSON.stringify([list.map((t) => t.id), x && x.id]);
  if ($('transfers').dataset.mark !== mark) {
    const had = document.activeElement && document.activeElement.dataset.id;
    $('transfers').dataset.mark = mark;
    $('transfers').replaceChildren(...list.map((t) => {
      const [, word, tone] = RESULT[t.result] || RESULT.UNREADABLE;
      const b = el('button', { type: 'button', onclick: () => { chosen = t.id; drawTransfers(); } }, el('span', {}, el('b', { textContent: name(t.creditor) }), el('small', { textContent: clock(t.at_ms) + ', ' + fmt(t.amount) + ' IQD' })), el('i', { className: 'tag ' + tone, textContent: word }));
      b.setAttribute('aria-pressed', t === x); b.dataset.id = t.id; return el('li', {}, b);
    }));
    const again = had && $('transfers').querySelector('[data-id="' + had + '"]'); if (again) again.focus();
  }
  if (!x) return;
  const [stop, , , why] = RESULT[x.result] || RESULT.UNREADABLE, who = name(x.creditor), paid = x.result === 'POSTED', again = x.result === 'ALREADY_DONE', money = fmt(x.amount) + ' IQD';
  text('t-head', paid ? who + ' was paid' : again ? 'Asked twice, paid once' : 'The bank said no');
  text('t-sub', paid ? 'Receipt ' + x.ngb_ref + ', at ' + clock(x.at_ms) + '.' : again ? 'The bank gave its first receipt again: ' + x.ngb_ref + '. No money moved this time.' : why + ' No money moved.');
  $('sheet').className = 'sheet' + (paid ? ' moved' : ''); text('t-to', 'Into ' + who + '’s account'); text('t-out', paid ? '− ' + money : 'Nothing'); text('t-in', paid ? '+ ' + money : 'Nothing');
  const Q = ['Does MXIP have a valid token?', 'May MXIP pay from this account?', 'Is this a new transfer?', 'Does the receiving account exist?', 'Is that account open?', 'Is it at most ' + S.limit + ' IQD?', 'Is there enough money?'];
  $('checks').replaceChildren(...Q.map((q, k) => el('li', { className: k < stop ? '' : k > stop ? 'rest' : again ? 'again' : 'stop' }, el('span', { textContent: q }), el('b', { textContent: k < stop ? 'Yes' : k > stop ? 'Not asked' : again ? 'No, done before' : 'No' }))));
  text('raw', 'POST /CoreBank/TransferService\nAuthorization: Bearer (hidden)\n\n' + x.request + '\n\n────────\n\n' + (x.reply || '401 Unauthorized'));
}
function drawAccounts() {
  const own = S.accounts[0];
  text('own-name', own.holder + ', ' + own.id); text('own', own.balance + ' IQD');
  $('books').className = 'books' + (S.balanced ? '' : ' bad'); text('books-a', S.balanced ? 'The books balance' : 'The books do not balance');
  $('accounts').replaceChildren(...S.accounts.slice(1).map((a) => {
    const b = el('button', { type: 'button', textContent: a.open ? 'Close' : 'Open', onclick: () => press('account', { id: a.id, on: !a.open }) }); b.setAttribute('aria-label', (a.open ? 'Close ' : 'Open ') + a.holder);
    return el('tr', {}, el('th', { scope: 'row' }, a.holder, el('div', { className: 'mono', textContent: a.id })), el('td', { className: 'num', textContent: a.balance + ' IQD' }), el('td', {}, el('i', { className: 'tag ' + (a.open ? 'ok' : 'no'), textContent: a.open ? 'Open' : 'Closed' })), el('td', {}, b));
  }));
}
function drawAccess() {
  const set = (id, tone, word) => { $(id).className = tone; text(id, word); };
  set('r-active', S.partner ? 'ok' : 'no', S.partner ? 'Active' : 'Suspended'); text('b-active', S.partner ? 'Suspend' : 'Let it in');
  set('r-may', S.may_pay ? 'ok' : 'no', S.may_pay ? 'Allowed' : 'Not allowed'); text('b-may', S.may_pay ? 'Withdraw' : 'Allow');
  set('r-token', S.token === 'valid' ? 'ok' : 'odd', { valid: 'Valid', ended: 'Ended', none: 'None yet' }[S.token]); $('b-token').disabled = S.token !== 'valid';
  $('knocks').replaceChildren(...(S.sign_ins.length ? S.sign_ins.map((k) => { const ok = k.result === 'token issued'; return el('li', { title: k.result }, el('time', { textContent: clock(k.at_ms) }), el('span', { textContent: k.caller }), el('b', { className: ok ? 'ok' : 'no', textContent: ok ? 'Let in' : 'Turned away' })); }) : [el('li', { textContent: 'Nobody yet.' })]));
  $('demo').hidden = !S.demo; for (const r of document.getElementsByName('mode')) r.checked = r.value === S.mode;
}
function draw() {
  const [dot, a, b] = S.closed_seconds ? ['wait', 'Closed for ' + S.closed_seconds + ' s', 'MXIP’s payments wait.'] : !S.partner ? ['no', 'MXIP is shut out', 'Its payments wait.'] : ['', 'Open for MXIP', S.token === 'valid' ? 'It holds a valid token.' : 'It signs in with its next payment.'];
  $('door-dot').className = 'dot ' + dot; text('door-a', a); text('door-b', b);
  drawTransfers(); drawAccounts(); drawAccess();
}
function show(n) { screen = n; for (const k of ['transfers', 'accounts', 'access']) $('screen-' + k).hidden = k !== n; for (const b of $('nav').children) b.setAttribute('aria-pressed', b.dataset.screen === n); }
function complain(m) { text('trouble', m); $('trouble').hidden = !m; }
async function refresh() {
  clearTimeout(timer);
  try { const s = await api('state'); const newest = S && S.transfers[0] && S.transfers[0].id; if (s.transfers[0] && s.transfers[0].id !== newest) chosen = s.transfers[0].id; S = s; complain(''); draw(); }
  catch (e) { if ($('desk').hidden && S === null) return; complain(e.message + ' Trying again.'); }
  timer = setTimeout(refresh, 2000);
}
async function press(path, body) { try { const r = await api(path, body || {}); await refresh(); return r; } catch (e) { complain(e.message); return null; } }
async function start() { S = await api('state'); $('front').hidden = true; $('desk').hidden = false; show(screen); await refresh(); }

$('sign-in').addEventListener('submit', async (ev) => { ev.preventDefault(); text('sign-in-error', ''); try { await api('sign-in', { password: $('password').value }); $('password').value = ''; await start(); } catch (e) { text('sign-in-error', e.message); } });
$('nav').onclick = (ev) => { const b = ev.target.closest('[data-screen]'); if (b) show(b.dataset.screen); };
$('raw-flip').onclick = () => { const on = $('raw').hidden; $('raw').hidden = !on; $('raw-flip').setAttribute('aria-expanded', on); text('raw-flip', on ? 'Hide the message' : 'Show the message, for engineers'); };
$('b-active').onclick = () => press('partner', { on: !S.partner });
$('b-may').onclick = () => press('may-pay', { on: !S.may_pay });
$('b-token').onclick = () => press('end-token');
$('b-secret').onclick = async () => { const r = await press('new-secret'); if (r) { text('secret', r.secret); $('secret-box').hidden = false; } };
$('demo').onchange = (ev) => press('mode', { mode: ev.target.value });
$('sign-out').onclick = async () => { await api('sign-out', {}).catch(() => {}); askSignIn(); };
start().catch((e) => { if ($('front').hidden) { document.body.prepend(el('p', { className: 'note bad', textContent: e.message + ' Reload the page to try again.' })); } });
