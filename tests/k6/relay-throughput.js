// M12 outbox relay throughput (CH-08 §8C, D-023): a burst of accepts straight to MXTL's internal accept endpoint
// (as MI calls it), so the outbox fills faster than one poll drains it. scripts/e2e/relay-bench.sh runs this once with
// batch confirms and once with per-row confirms and measures publish lag and throughput from the outbox itself.
import http from 'k6/http';
import { check } from 'k6';

export const options = {
  scenarios: {
    burst: { executor: 'shared-iterations', vus: Number(__ENV.VUS || 40), iterations: Number(__ENV.N || 400), maxDuration: '180s' },
  },
  thresholds: { checks: ['rate==1.0'] },
};

function uuid() {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
  });
}

export default function () {
  const ref = `${__ENV.PREFIX}-${__VU}-${__ITER}`;
  const body = JSON.stringify({ op_payment_ref: ref, amount: '1', currency: 'IQD',
    creditor: { ngb_account: 'NGB0012345678' }, purpose: 'TRANSFER' });
  const r = http.post(`${__ENV.MXTL}/v1/accept`, body, { headers: {
    'Content-Type': 'application/json', 'X-MX-Client-Id': 'relay-bench', 'Idempotency-Key': uuid() } });
  check(r, { 'accepted 202': (x) => x.status === 202 });
}
