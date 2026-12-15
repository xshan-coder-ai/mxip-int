// Smoke + idempotency invariants through the gateway (k6). Not a load test: see CH-52 for the
// open-model load profile. Uses the NGB mock; every accepted request is a payment.
//   k6 run tests/k6/payments-smoke.js -e BASE_URL=https://localhost:8243/payments/v1 -e TOKEN=...
// Nightly soak (M17): -e VUS=10 -e ITERATIONS=1000 -e POLL_SECONDS=120 -e REF_PREFIX=SOAK-<run>; the accept call is
// tagged name=accept so its p95 appears in the exported summary.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { uuidv4 } from 'https://jslib.k6.io/k6-utils/1.4.0/index.js';

// Partner mTLS (k8s-e2e): CLIENT_CERT / CLIENT_KEY are PEM paths inside the k6 container.
const tlsAuth = __ENV.CLIENT_CERT ? [{ cert: open(__ENV.CLIENT_CERT), key: open(__ENV.CLIENT_KEY) }] : undefined;

export const options = {
  ...(tlsAuth ? { tlsAuth } : {}),
  vus: Number(__ENV.VUS || 5),
  iterations: Number(__ENV.ITERATIONS || 50),
  thresholds: {
    checks: ['rate==1.0'],               // one broken invariant fails the run (D-CH52-1)
    http_req_duration: [`p(99)<${__ENV.P99_MS || 1500}`],
    'http_req_duration{name:accept}': [`p(95)<${__ENV.ACCEPT_P95_MS || 1500}`],
  },
  insecureSkipTLSVerify: __ENV.INSECURE === '1',
};

const BASE = __ENV.BASE_URL;
const headers = (key) => ({
  'Content-Type': 'application/json',
  Authorization: `Bearer ${__ENV.TOKEN}`,
  'Idempotency-Key': key,
  'X-Correlation-ID': `k6-${__VU}-${__ITER}`,
});

export default function () {
  const key = uuidv4();
  const body = JSON.stringify({
    op_payment_ref: `${__ENV.REF_PREFIX || 'K6'}-${__VU}-${__ITER}-${Date.now()}`,
    amount: '250000',
    currency: 'IQD',
    creditor: { ngb_account: 'NGB0012345678' },
    purpose: 'TRANSFER',
  });

  const first = http.post(`${BASE}/`, body, { headers: headers(key), tags: { name: 'accept' } });
  if (first.status !== 202 && __ITER === 0 && __VU === 1) {
    console.error(`first accept failed: HTTP ${first.status} ${String(first.body).slice(0, 400)}`);
  }
  check(first, {
    'accept is 202 (never a synchronous success)': (r) => r.status === 202,
    'accept says PENDING': (r) => r.json('status') === 'PENDING',
  });

  // Same key, same body: byte-identical replay with the same mx_txn_id.
  const replay = http.post(`${BASE}/`, body, { headers: headers(key) });
  check(replay, {
    'replay is 202': (r) => r.status === 202,
    'replay is byte-identical': (r) => r.body === first.body,
  });

  // Same key, different body: 422, not stored.
  const reused = http.post(`${BASE}/`, body.replace('250000', '250001'), { headers: headers(key) });
  check(reused, { 'key reuse is 422': (r) => r.status === 422 });

  // Missing key: 400.
  const noKey = http.post(`${BASE}/`, body, { headers: { ...headers(key), 'Idempotency-Key': '' } });
  check(noKey, { 'missing key is 400': (r) => r.status === 400 });

  // Outcome converges by GET (default NGB mock posts).
  const id = first.json('mx_txn_id');
  let status = 'PENDING';
  for (let i = 0; i < Number(__ENV.POLL_SECONDS || 20) && status === 'PENDING'; i++) {
    sleep(1);
    const g = http.get(`${BASE}/${id}`, { headers: { Authorization: `Bearer ${__ENV.TOKEN}` }, tags: { name: 'status' } });
    if (g.status !== 200 && i === 0 && __ITER === 0 && __VU === 1) {
      console.error(`first status read failed: HTTP ${g.status} ${String(g.body).slice(0, 400)}`);
    }
    status = g.status === 200 ? g.json('status') : status;
  }
  check(status, { 'payment reaches COMPLETED': (s) => s === 'COMPLETED' });
}
