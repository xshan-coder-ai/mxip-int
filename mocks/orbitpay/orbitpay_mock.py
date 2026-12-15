#!/usr/bin/env python3
"""Orbit Pay webhook receiver mock (handbook TBL-CH57-03), standard library only.

POST /orbit-pay/webhooks
    verifies X-MX-Signature over the RAW bytes received: v1=hex(HMAC-SHA256(key, ts + "." + body)),
    constant-time, any v1= value may match (rotation), |now - ts| <= TOLERANCE_SECONDS (CH-12 §8B).
    401 on a bad or stale signature; otherwise 200, unless a scripted 503 sequence is pending.
    Dedupes on event_id (a repeat is 200 and recorded as duplicate).
Admin:
    POST /__admin/fail-next   {"count": N, "status": 503}   next N valid deliveries get that status
    GET  /__admin/webhooks    every delivery attempt with verification result and the status returned
    POST /__admin/reset
Env: WEBHOOK_KEYS (comma-separated hex keys), TOLERANCE_SECONDS (300), PORT (8080)
"""
import hashlib
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEYS = [bytes.fromhex(k.strip()) for k in os.environ.get("WEBHOOK_KEYS", "").split(",") if k.strip()]
TOLERANCE = int(os.environ.get("TOLERANCE_SECONDS", "300"))
PORT = int(os.environ.get("PORT", "8080"))
_lock = threading.Lock()
_attempts = []          # every POST
_accepted = set()       # event_ids accepted with 2xx
_fail = {"count": 0, "status": 503, "retry_after": None}   # retry_after: seconds sent as Retry-After (M13)


def verify(ts, sig_header, body):
    if not ts or not ts.isdigit() or abs(time.time() - int(ts)) > TOLERANCE:
        return False, "stale-or-missing-timestamp"
    offered = [s.strip()[3:] for s in (sig_header or "").split(",") if s.strip().startswith("v1=")]
    for key in KEYS:
        expected = hmac.new(key, ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(expected, o) for o in offered):
            return True, "ok"
    return False, "bad-signature"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _read(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            parts = []
            while True:
                size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    break
                parts.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(parts)
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _send(self, status, obj, headers=None):
        data = json.dumps(obj).encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/__admin/webhooks"):
            with _lock:
                self._send(200, {"attempts": list(_attempts)})
        elif self.path == "/__admin/health":
            self._send(200, {"status": "UP"})
        else:
            self._send(404, {})

    def do_POST(self):
        raw = self._read()
        if self.path == "/__admin/fail-next":
            cfg = json.loads(raw or b"{}")
            with _lock:
                _fail["count"] = int(cfg.get("count", 1))
                _fail["status"] = int(cfg.get("status", 503))
                _fail["retry_after"] = cfg.get("retry_after")
            self._send(200, dict(_fail))
            return
        if self.path == "/__admin/reset":
            with _lock:
                _attempts.clear(); _accepted.clear(); _fail["count"] = 0
            self._send(200, {})
            return
        if self.path != "/orbit-pay/webhooks":
            self._send(404, {})
            return
        ok, reason = verify(self.headers.get("X-MX-Timestamp"), self.headers.get("X-MX-Signature"), raw)
        try:
            payload = json.loads(raw) if ok else {}
        except ValueError:
            ok, reason, payload = False, "invalid-json", {}
        event_id = self.headers.get("X-MX-Event-Id") or payload.get("event_id")
        extra = {}
        with _lock:
            if not ok:
                status = 401
            elif _fail["count"] > 0:
                _fail["count"] -= 1
                status = _fail["status"]
                if _fail.get("retry_after") is not None:
                    extra = {"Retry-After": str(_fail["retry_after"])}
            else:
                status = 200
                if event_id in _accepted:
                    reason = "duplicate"
                _accepted.add(event_id)
            _attempts.append({
                "received_ms": int(time.time() * 1000), "status": status, "signature_ok": ok, "reason": reason,
                "event_id": event_id, "sequence": payload.get("sequence"), "mx_txn_id": payload.get("mx_txn_id"),
                "payment_status": payload.get("status"), "body_event_id_matches_header":
                    (payload.get("event_id") == self.headers.get("X-MX-Event-Id")) if ok else None,
            })
        self._send(status, {"received": status == 200}, extra)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print(f"orbitpay-mock listening on :{PORT} with {len(KEYS)} key(s)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
