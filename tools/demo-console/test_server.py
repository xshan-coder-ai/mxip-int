"""Self-test of the demo console (M31): scenarios against a fake lab, the lab read token, and the web server's guards.
Run: python3 -m unittest discover -s tools/demo-console -p 'test_*.py' -v"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import server as S

S.time.sleep = lambda s: None            # scenarios poll once a second; not in tests


class FakeLab:
    """Gateway + ledger behaviour the scenarios rely on, after the NGB simulator's amount rules."""

    def __init__(self, broken=None):
        self.by_key, self.payments, self.polls, self.broken = {}, {}, {}, broken
        self.n = 0

    def partner_token(self):
        return "partner-token"

    def read_token(self):
        return "read-token"

    def http(self, method, url, body=None, headers=None, timeout=20):
        headers = headers or {}
        if url.startswith(S.GW) and method == "POST":
            if "Authorization" not in headers:
                return 401, ""
            key, sig = headers["Idempotency-Key"], json.dumps(body, sort_keys=True)
            if key in self.by_key:
                pid, old = self.by_key[key]
                return (202, json.dumps({"mx_txn_id": pid, "status": "PENDING"})) if old == sig else (422, "")
            self.n += 1
            pid = f"01JDEMO{self.n:019d}"
            self.by_key[key] = (pid, sig)
            self.payments[pid] = body["amount"]
            return 202, json.dumps({"mx_txn_id": pid, "status": "PENDING"})
        if url.startswith(S.GW) and method == "GET":
            pid = url.rsplit("/", 1)[-1]
            self.polls[pid] = self.polls.get(pid, 0) + 1
            amount = self.payments[pid]
            if amount.endswith("999"):
                s = "FAILED"
            elif amount.endswith("777"):
                s = "COMPLETED" if self.polls[pid] > 3 else "PENDING"
            else:
                s = self.broken or ("COMPLETED" if self.polls[pid] > 1 else "PENDING")
            return 200, json.dumps({"mx_txn_id": pid, "status": s})
        if url == S.OPS + "/v1/recon/breaks":
            return 200, json.dumps([{"break_id": 1, "status": "OPEN"}, {"break_id": 2, "status": "CLOSED"}])
        if url == S.OPS + "/v1/dr/site":
            return 200, json.dumps({"mode": "NORMAL"})
        return 0, ""

    def journal(self, pid):
        a = self.payments[pid]
        rows = [("ACCEPTED", "", "RECEIVED", "10:00:00.001"), ("ATTEMPT_STARTED", "RECEIVED", "SUBMITTING", "10:00:00.200")]
        if a.endswith("999"):
            rows.append(("OUTCOME_FAILED", "SUBMITTING", "FAILED", "10:00:00.400"))
        elif a.endswith("777"):
            rows += [("OUTCOME_UNKNOWN", "SUBMITTING", "UNKNOWN", "10:00:10.300"),
                     ("INQUIRY_RESULT", "UNKNOWN", "COMPLETED", "10:00:12.000")]
        else:
            rows.append(("OUTCOME_COMPLETED", "SUBMITTING", "COMPLETED", "10:00:00.500"))
        return rows


def run(sid, lab):
    r = S.Run(sid)
    S.execute(r, lab)
    return r


class Scenarios(unittest.TestCase):
    def test_every_scenario_passes_against_correct_behaviour(self):
        for sid in S.SCENARIOS:
            with self.subTest(sid):
                r = run(sid, FakeLab())
                self.assertTrue(r.done)
                self.assertTrue(r.passed, [s["text"] for s in r.steps])

    def test_late_bank_story_names_the_inquiry(self):
        r = run("late", FakeLab())
        text = " ".join(s["text"] for s in r.steps)
        self.assertIn("asking the bank what happened", text)
        self.assertIn("never guessed", text)

    def test_wrong_outcome_fails_the_scenario(self):
        r = run("normal", FakeLab(broken="FAILED"))
        self.assertFalse(r.passed)
        self.assertEqual(r.steps[-1]["kind"], "fail")

    def test_duplicate_makes_one_payment(self):
        lab = FakeLab()
        r = run("duplicate", lab)
        self.assertTrue(r.passed)
        self.assertEqual(len(lab.payments), 1)

    def test_lab_errors_become_plain_messages(self):
        class Down(FakeLab):
            def partner_token(self):
                raise S.LabError("the gateway did not issue a partner token (HTTP 0); is the lab stack running?")
        r = run("normal", Down())
        self.assertFalse(r.passed)
        self.assertIn("is the lab stack running", r.steps[-1]["text"])

    def test_ops_summary_counts_only_open_breaks(self):
        self.assertEqual(S.ops_summary(FakeLab()), {"open_breaks": 1, "site_mode": "NORMAL"})


class Words(unittest.TestCase):
    def test_every_ledger_state_has_plain_words(self):
        for st in ("RECEIVED", "REJECTED", "SUBMITTING", "UNKNOWN", "COMPLETED", "FAILED",
                   "REVERSAL_PENDING", "REVERSED", "SETTLED", "RECON_EXCEPTION"):
            self.assertNotEqual(S.plain_state(st), st)

    def test_timeline_keeps_only_state_changes(self):
        rows = [("ACCEPTED", "", "RECEIVED", "t1"), ("NOTE", "RECEIVED", "RECEIVED", "t2"), ("X", "RECEIVED", "", "t3"),
                ("OUTCOME", "RECEIVED", "COMPLETED", "t4")]
        self.assertEqual([t["state"] for t in S.journal_to_timeline(rows)], ["RECEIVED", "COMPLETED"])

    def test_journal_refuses_anything_but_a_payment_id(self):
        with self.assertRaises(S.LabError):
            S.Lab().journal("x'; DROP TABLE mx_journal; --")

    def test_lab_talks_to_localhost_only(self):
        with self.assertRaises(S.LabError):
            S.Lab().http("GET", "https://example.com/")


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class ReadToken(unittest.TestCase):
    def test_read_token_is_rs256_and_verifies_with_the_lab_key(self):
        d = tempfile.mkdtemp()
        key, pub = os.path.join(d, "k.pem"), os.path.join(d, "p.pem")
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", key],
                       check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", pub], check=True, capture_output=True)
        tok = S.lab_jwt(key, "demo.viewer", "ops-viewer", "read", ttl=600, now=1000)
        h, b, sig = tok.split(".")
        claims = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        self.assertEqual((claims["use"], claims["roles"], claims["aud"], claims["exp"]),
                         ("read", ["ops-viewer"], "mxtl-approvals", 1600))
        sigf = os.path.join(d, "s.bin")
        with open(sigf, "wb") as f:
            f.write(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)))
        v = subprocess.run(["openssl", "dgst", "-sha256", "-verify", pub, "-signature", sigf],
                           input=f"{h}.{b}".encode(), capture_output=True)
        self.assertEqual(v.returncode, 0, v.stderr)


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        S.LAB_INSTANCE = FakeLab()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
        S.PORT = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{S.PORT}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def req(self, path, method="GET", headers=None):
        r = urllib.request.Request(self.base + path, method=method, headers=headers or {}, data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_page_is_served_with_a_content_security_policy(self):
        st, h, body = self.req("/")
        self.assertEqual(st, 200)
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        self.assertIn(b"MXIP demo console", body)

    def test_page_never_uses_innerHTML(self):
        with open(os.path.join(S.HERE, "index.html")) as f:
            self.assertNotIn("innerHTML", f.read())

    def test_scenarios_are_listed(self):
        st, _, body = self.req("/api/scenarios")
        self.assertEqual({s["id"] for s in json.loads(body)}, set(S.SCENARIOS))

    def test_a_run_starts_and_finishes(self):
        st, _, body = self.req("/api/scenarios/no_token/run", "POST")
        self.assertEqual(st, 202)
        rid = json.loads(body)["id"]
        for _ in range(50):
            _, _, b = self.req(f"/api/runs/{rid}")
            if json.loads(b)["done"]:
                break
        self.assertTrue(json.loads(b)["passed"])

    def test_cross_origin_start_is_refused(self):
        st, _, _ = self.req("/api/scenarios/normal/run", "POST", {"Origin": "https://evil.example"})
        self.assertEqual(st, 403)

    def test_unknown_scenario_is_404(self):
        self.assertEqual(self.req("/api/scenarios/nope/run", "POST")[0], 404)


if __name__ == "__main__":
    unittest.main()
