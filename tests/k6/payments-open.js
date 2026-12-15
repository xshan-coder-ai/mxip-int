// Open-model load (CH-52 §3.2, CH-77 §6; M18): partner traffic arrives whether or not MX is slow, so POST and GET
// are two constant-arrival-rate scenarios. A dropped iteration (no free VU) or a failed threshold fails the run
// (D-CH52-1); the soak also checks the achieved POST rate against the target (within 2 %) and that every accepted
// payment reaches COMPLETED, then runs the oracle.
//   k6 run tests/k6/payments-open.js -e BASE_URL=https://localhost:8243/payments/v1 -e TOKEN=... -e INSECURE=1 \
//     -e RATE=10 -e DURATION=3m -e GET_RATE=5 -e REF_PREFIX=OPEN-<run>
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

const RATE = Number(__ENV.RATE || 10);
const GET_RATE = Number(__ENV.GET_RATE || Math.max(1, Math.round(RATE / 2)));
const DURATION = __ENV.DURATION || '3m';
const CLIENT_TIMEOUT_S = 30;                         // TBL-CH25-02: VUs = rate x client timeout (Little's law)
const posts = new Counter('open_posts');

export const options = {
  insecureSkipTLSVerify: __ENV.INSECURE === '1',
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  scenarios: {
    post_payments: {
      executor: 'constant-arrival-rate', exec: 'postPayment',
      rate: RATE, timeUnit: '1s', duration: DURATION,
      preAllocatedVUs: Math.max(10, RATE * 3), maxVUs: RATE * CLIENT_TIMEOUT_S,
    },
    get_status: {
      executor: 'constant-arrival-rate', exec: 'getStatus',
      rate: GET_RATE, timeUnit: '1s', duration: DURATION,
      preAllocatedVUs: Math.max(5, GET_RATE * 3), maxVUs: GET_RATE * CLIENT_TIMEOUT_S,
    },
  },
  thresholds: {
    dropped_iterations: ['count<1'],
    'http_req_duration{scenario:post_payments}': [`p(95)<${__ENV.ACCEPT_P95_MS || 1000}`, `p(99)<${__ENV.ACCEPT_P99_MS || 2000}`],
    'http_req_failed{scenario:post_payments}': [`rate<${__ENV.ERROR_RATE || 0.001}`],
    'http_req_duration{scenario:get_status}': [`p(95)<${__ENV.GET_P95_MS || 1000}`],
    'http_req_failed{scenario:get_status}': [`rate<${__ENV.ERROR_RATE || 0.001}`],
    'checks{scenario:post_payments}': ['rate==1.0'],
  },
};

const BASE = __ENV.BASE_URL;
const auth = { Authorization: `Bearer ${__ENV.TOKEN}` };
const body = (ref) => JSON.stringify({
  op_payment_ref: ref, amount: '250000', currency: 'IQD', creditor: { ngb_account: 'NGB0012345678' }, purpose: 'TRANSFER',
});

// A few payments the GET scenario reads (status polling is its own arrival rate, CH-52 §3.2).
export function setup() {
  const ids = [];
  for (let i = 0; i < 5; i++) {
    const r = http.post(`${BASE}/`, body(`${__ENV.REF_PREFIX || 'OPEN'}-SEED-${i}`),
      { headers: { ...auth, 'Content-Type': 'application/json', 'Idempotency-Key': uuidv4() } });
    if (r.status !== 202) throw new Error(`seed payment: HTTP ${r.status} ${String(r.body).slice(0, 300)}`);
    ids.push(r.json('mx_txn_id'));
  }
  return { ids };
}

export function postPayment() {
  const r = http.post(`${BASE}/`, body(`${__ENV.REF_PREFIX || 'OPEN'}-${__VU}-${__ITER}-${Date.now()}`), {
    headers: { ...auth, 'Content-Type': 'application/json', 'Idempotency-Key': uuidv4() },
    tags: { name: 'accept' }, timeout: `${CLIENT_TIMEOUT_S}s`,
  });
  posts.add(1);
  check(r, {
    'accept is 202': (x) => x.status === 202,
    'accept says PENDING': (x) => x.status === 202 && x.json('status') === 'PENDING',
  });
}

export function getStatus(data) {
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  const r = http.get(`${BASE}/${id}`, { headers: auth, tags: { name: 'status' }, timeout: `${CLIENT_TIMEOUT_S}s` });
  check(r, { 'status read is 200': (x) => x.status === 200 });
}
