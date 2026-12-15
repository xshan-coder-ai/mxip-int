// Ramp and spike (CH-52 §3.2; M19). Open arrivals (ramping-arrival-rate) so a slowing MX cannot hide saturation.
//   MODE=ramp  : steps of STEPS percent (default 25,50,75,100,120) of TARGET POST/s; each step ramps in RAMP_UP_S,
//                holds STEP_S; the first WARMUP_S of each hold are tagged window=warmup and left out of the step's
//                measurement (window=measure). Per step: accepts and accept p95 (tags step=S<i>, window=measure).
//   MODE=spike : BASE_S at BASE POST/s, a jump to SPIKE POST/s in 5 s held SPIKE_S, back to BASE for BASE_S
//                (tags phase=base1 | spike | base2).
// Thresholds (D-CH52-1 for a measuring run): error rate below ERROR_RATE; latency is recorded, not gated, because the
// point is to find the knee. Correctness (every accepted payment COMPLETED, oracle O1-O31) is checked by the soak.
import http from 'k6/http';
import { check } from 'k6';
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

const MODE = __ENV.MODE || 'ramp';
const TARGET = Number(__ENV.TARGET || 16);
const STEPS = (__ENV.STEPS || '25,50,75,100,120').split(',').map(Number);
const RAMP_UP_S = Number(__ENV.RAMP_UP_S || 10);
const STEP_S = Number(__ENV.STEP_S || 60);
const WARMUP_S = Number(__ENV.WARMUP_S || 15);
const BASE = Number(__ENV.BASE || Math.max(1, Math.round(TARGET / 4)));
const SPIKE = Number(__ENV.SPIKE || TARGET * 2);
const BASE_S = Number(__ENV.BASE_S || 60);
const SPIKE_S = Number(__ENV.SPIKE_S || 30);
const CLIENT_TIMEOUT_S = 30;
const accepts = new Counter('load_accepts');

const rates = STEPS.map((p) => Math.max(1, Math.round((TARGET * p) / 100)));
const peak = MODE === 'ramp' ? Math.max(...rates) : SPIKE;
const stages = MODE === 'ramp'
  ? rates.flatMap((r) => [{ target: r, duration: `${RAMP_UP_S}s` }, { target: r, duration: `${STEP_S}s` }])
  : [{ target: BASE, duration: `${BASE_S}s` }, { target: SPIKE, duration: '5s' }, { target: SPIKE, duration: `${SPIKE_S}s` },
     { target: BASE, duration: '5s' }, { target: BASE, duration: `${BASE_S}s` }];

const thresholds = { [`http_req_failed{name:accept}`]: [`rate<${__ENV.ERROR_RATE || 0.01}`] };
if (MODE === 'ramp') {
  rates.forEach((_, i) => {                           // a threshold per tag set makes k6 export the sub-metric
    thresholds[`http_req_duration{step:S${i + 1},window:measure}`] = ['p(95)>=0'];
    thresholds[`load_accepts{step:S${i + 1},window:measure}`] = ['count>=0'];
  });
} else {
  ['base1', 'spike', 'base2'].forEach((p) => {
    thresholds[`http_req_duration{phase:${p}}`] = ['p(95)>=0'];
    thresholds[`load_accepts{phase:${p}}`] = ['count>=0'];
  });
}

export const options = {
  insecureSkipTLSVerify: __ENV.INSECURE === '1',
  summaryTrendStats: ['avg', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: {
    load: {
      executor: 'ramping-arrival-rate', startRate: MODE === 'ramp' ? rates[0] : BASE, timeUnit: '1s', stages,
      preAllocatedVUs: Math.max(10, peak * 2), maxVUs: Math.min(peak * CLIENT_TIMEOUT_S, 900),
    },
  },
  thresholds,
};

/** Tags for the current moment: which step (and warm-up or measure) or which spike phase. */
function tags() {
  const t = (Date.now() - exec.scenario.startTime) / 1000;
  if (MODE === 'ramp') {
    const span = RAMP_UP_S + STEP_S;
    const i = Math.min(Math.floor(t / span), rates.length - 1);
    const inHold = t - i * span - RAMP_UP_S;
    return { step: `S${i + 1}`, window: inHold >= WARMUP_S ? 'measure' : 'warmup' };
  }
  if (t < BASE_S) return { phase: 'base1' };
  if (t < BASE_S + 5 + SPIKE_S + 5) return { phase: 'spike' };
  return { phase: 'base2' };
}

export function setup() {
  console.log(`LOAD_T0_MS=${Date.now()} MODE=${MODE} RATES=${MODE === 'ramp' ? rates.join(',') : `${BASE}/${SPIKE}`}`);
}

export default function () {
  const tg = tags();
  const r = http.post(`${__ENV.BASE_URL}/`, JSON.stringify({
    op_payment_ref: `${__ENV.REF_PREFIX || 'LOAD'}-${__VU}-${__ITER}-${Date.now()}`, amount: '250000', currency: 'IQD',
    creditor: { ngb_account: 'NGB0012345678' }, purpose: 'TRANSFER',
  }), {
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${__ENV.TOKEN}`, 'Idempotency-Key': uuidv4() },
    tags: { name: 'accept', ...tg }, timeout: `${CLIENT_TIMEOUT_S}s`,
  });
  if (r.status === 202) accepts.add(1, tg);
  check(r, { 'accept is 202': (x) => x.status === 202 });
}
