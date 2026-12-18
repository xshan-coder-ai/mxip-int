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
        self.files, self.breaks, self.states, self.tokens = {}, {}, {}, []
        self.timing, self.file_bodies, self.pending = 0, [], []

    def unsettled(self):
        return list(self.pending)

    def demo_breaks(self):
        return [(b, t, st) for b, (p, t, st) in sorted(self.breaks.items()) if st not in ("CLOSED", "TIMING")]

    def timing_count(self):
        return self.timing

    def action_token(self, sub, use, act, tgt):
        self.tokens.append((sub, use, act, tgt))
        return f"{use}:{sub}:{act}:{tgt}"

    def next_file_seq(self):
        return len(self.files) + 1

    def file_status(self, name):
        if not S.FILE_NAME.match(name):           # the real Lab refuses other names before any SQL
            raise S.LabError("not a settlement file name")
        return self.files.get(name)

    def open_break(self, pid):
        for bid, (p, t, st) in self.breaks.items():
            if p == pid and st not in ("CLOSED", "TIMING"):
                return bid, t
        return None

    def ledger_state(self, pid):
        return self.states.get(pid, "COMPLETED")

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
        if url == S.NGB_ADMIN + "/settlement-file":
            name = f"NGB_MX_SETTLE_20261218_{body['file_seq']:04d}.csv"   # as mocks/ngb/ngb_mock.py names it
            self.files[name] = "DONE"
            self.file_bodies.append(body)
            listed = set(body.get("only", self.pending)) if body.get("posts", True) else set()
            self.pending = [e for e in self.pending if e not in listed]
            if not self.pending:
                self.timing = 0                        # TIMING breaks belong to payments the file now lists
            for e2e in body.get("amount_delta", {}):
                pid = e2e[3:]
                self.breaks[len(self.breaks) + 101] = (pid, "FIELD_MISMATCH", "OPEN")
                self.states[pid] = "RECON_EXCEPTION"
            return 201, json.dumps({"name": name, "records": 1})
        if url.startswith(S.OPS + "/v1/recon/breaks/") and method == "POST":
            bid, action = int(url.split("/")[-2]), url.split("/")[-1]
            pid, t, st = self.breaks[bid]
            expected = {"acknowledge": "operator:ops.a:break.acknowledge", "propose": "operator:ops.a:break.propose",
                        "bank-answer": "operator:ops.a:break.bank-answer"}
            allowed = {"acknowledge": ("OPEN", "ESCALATED"), "propose": ("INVESTIGATING",), "bank-answer": ("BANK_QUERY",)}
            if action in expected:
                if headers.get("X-MX-Operator") != f"{expected[action]}:{bid}":
                    return 401, ""
                if st not in allowed[action]:
                    return 409, ""
                self.breaks[bid] = (pid, t, "PROPOSED" if action == "propose" else "INVESTIGATING")
                return 200, "{}"
            if action == "approve":
                who = body["approver"]
                if headers.get("X-MX-Approval") != f"approval:{who}:break.approve:{bid}":
                    return 401, ""
                if st != "PROPOSED":
                    return 409, ""
                if who == "ops.a":
                    return 422, ""
                self.breaks[bid] = (pid, t, "CLOSED")
                self.states[pid] = "SETTLED"
                return 200, "{}"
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


def run(sid, lab, auto=None):
    r = S.Run(sid, auto=S.AUTO.get(sid, []) if auto is None else auto)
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


class FourEyes(unittest.TestCase):
    def test_selftest_path_shows_the_refusal_then_settles(self):
        lab = FakeLab()
        r = run("four_eyes", lab)
        self.assertTrue(r.passed, [s["text"] for s in r.steps])
        text = " ".join(s["text"] for s in r.steps)
        self.assertIn("Refused (HTTP 422)", text)
        self.assertIn("Approved by a second person", text)
        pid = r.payments[0]
        self.assertEqual(lab.states[pid], "SETTLED")
        self.assertEqual([t[:3] for t in lab.tokens], [("ops.a", "operator", "break.acknowledge"),
                         ("ops.a", "operator", "break.propose"), ("ops.a", "approval", "break.approve"),
                         ("ops.b", "approval", "break.approve")])

    def test_selftest_without_the_refusal_does_not_pass(self):
        r = run("four_eyes", FakeLab(), auto=["propose", "second"])
        self.assertFalse(r.passed)

    def test_presenter_clicks_drive_the_story(self):
        lab, r = FakeLab(), S.Run("four_eyes")
        t = threading.Thread(target=S.execute, args=(r, lab)); t.start()
        clicks = ["propose", "second"]
        for _ in range(2000):
            if r.done:
                break
            w = r.view()["waiting"]
            if w and clicks:
                self.assertFalse(r.answer("nonsense"))
                self.assertTrue(r.answer(clicks.pop(0)))
            S.time.sleep(0)
            t.join(0.005)
        t.join(2)
        self.assertTrue(r.done and r.passed, [s["text"] for s in r.steps])
        self.assertIn("Tip: run it again", " ".join(s["text"] for s in r.steps))

    def test_answer_when_not_waiting_is_refused(self):
        self.assertFalse(S.Run("four_eyes").answer("propose"))

    def test_open_break_count_ignores_timing(self):
        class L(FakeLab):
            def http(self, method, url, body=None, headers=None, timeout=20):
                if url == S.OPS + "/v1/recon/breaks":
                    return 200, json.dumps([{"status": "OPEN"}, {"status": "TIMING"}, {"status": "PROPOSED"}])
                return super().http(method, url, body, headers, timeout)
        self.assertEqual(S.ops_summary(L())["open_breaks"], 2)


class Reset(unittest.TestCase):
    def test_presenter_walking_away_leaves_a_proposed_case(self):
        lab = FakeLab()
        r = run("four_eyes", lab, auto=["propose", "__stop__"])
        self.assertFalse(r.passed)
        self.assertEqual([b[2] for b in lab.demo_breaks()], ["PROPOSED"])

    def test_reset_closes_leftovers_with_four_eyes_and_matches_waiting_payments(self):
        lab = FakeLab()
        run("four_eyes", lab, auto=["propose", "__stop__"])
        lab.pending = [f"MXE01JWAIT{i:016d}" for i in range(5)]
        lab.tokens.clear()
        r = run("reset", lab)
        text = " ".join(x["text"] for x in r.steps)
        self.assertTrue(r.passed, text)
        self.assertIn("Closed 1 leftover demo case", text)
        self.assertIn("confirmed 5 of them", text)
        self.assertEqual((lab.demo_breaks(), lab.pending), ([], []))
        self.assertEqual(lab.tokens[-1][:3], ("ops.b", "approval", "break.approve"))   # never the proposer
        self.assertEqual(len(lab.file_bodies[-1]["only"]), 5)                            # lists every waiting payment

    def test_four_eyes_file_lists_waiting_payments_so_none_is_set_aside(self):
        lab = FakeLab()
        lab.pending = ["MXE01JWAIT0000000000000000001", "MXE01JWAIT0000000000000000002"]
        r = run("four_eyes", lab)
        self.assertTrue(r.passed)
        body = lab.file_bodies[0]
        self.assertEqual(set(lab.pending), set())
        self.assertEqual(len(body["only"]), 3)
        self.assertEqual(list(body["amount_delta"]), ["MXE" + r.payments[0]])

    def test_timing_cases_without_waiting_payments_are_reported(self):
        lab = FakeLab()
        lab.timing = 2
        r = run("reset", lab)
        self.assertFalse(r.passed)
        self.assertIn("2 cases waiting for a bank file", r.steps[-1]["text"])

    def test_reset_walks_every_open_state(self):
        lab = FakeLab()
        lab.payments.update({"P1": "1", "P2": "1", "P3": "1"})
        lab.breaks.update({201: ("P1", "FIELD_MISMATCH", "OPEN"), 202: ("P2", "FIELD_MISMATCH", "BANK_QUERY"),
                           203: ("P3", "FIELD_MISMATCH", "ESCALATED")})
        r = run("reset", lab)
        self.assertTrue(r.passed, [x["text"] for x in r.steps])
        self.assertEqual(lab.demo_breaks(), [])

    def test_nothing_to_do_writes_no_file(self):
        lab = FakeLab()
        r = run("reset", lab)
        text = " ".join(x["text"] for x in r.steps)
        self.assertTrue(r.passed)
        self.assertIn("No leftover demo cases", text)
        self.assertIn("No payments are waiting", text)
        self.assertEqual(lab.file_bodies, [])

    def test_other_break_types_are_left_for_a_person(self):
        lab = FakeLab()
        lab.payments["P9"] = "1"
        lab.breaks[301] = ("P9", "MISSING_IN_FILE", "OPEN")
        r = run("reset", lab)
        self.assertFalse(r.passed)
        self.assertEqual(r.steps[-1]["kind"], "warn")
        self.assertIn("missing in file", r.steps[-1]["text"])

    def test_selftest_reset_leaves_then_tidies(self):
        lab = FakeLab()
        lab.pending = ["MXE01JWAIT0000000000000000003"]
        self.assertTrue(S.selftest(lab, ["reset"]))
        self.assertEqual((lab.demo_breaks(), lab.pending), ([], []))

    def test_selftest_reset_waiting_needs_waiting_payments_and_settles_them(self):
        lab = FakeLab()
        self.assertFalse(S.selftest(lab, ["reset_waiting"]))
        lab.pending = [f"MXE01JWAIT{i:016d}" for i in range(7)]
        self.assertTrue(S.selftest(lab, ["reset_waiting"]))
        self.assertEqual(lab.pending, [])


class Script(unittest.TestCase):
    def test_script_covers_every_scenario_on_one_page(self):
        self.assertEqual(set(S.SCRIPT), set(S.SCENARIOS))
        h = S.script_html()
        for sid, v in S.SCENARIOS.items():
            self.assertIn(v[0], h)
        self.assertEqual(h.count("<tr>"), len(S.SCENARIOS) + 1)
        self.assertIn("@page", h)
        self.assertIn("Prepare for the next audience", h)


class Words(unittest.TestCase):
    def test_every_ledger_state_has_plain_words(self):
        for st in ("RECEIVED", "REJECTED", "SUBMITTING", "UNKNOWN", "COMPLETED", "FAILED",
                   "REVERSAL_PENDING", "REVERSED", "SETTLED", "RECON_EXCEPTION"):
            self.assertNotEqual(S.plain_state(st), st)

    def test_timeline_keeps_only_state_changes(self):
        rows = [("ACCEPTED", "", "RECEIVED", "t1"), ("NOTE", "RECEIVED", "RECEIVED", "t2"), ("X", "RECEIVED", "", "t3"),
                ("OUTCOME", "RECEIVED", "COMPLETED", "t4")]
        self.assertEqual([t["state"] for t in S.journal_to_timeline(rows)], ["RECEIVED", "COMPLETED"])

    def test_file_names_follow_the_ngb_simulator(self):
        # mocks/ngb/ngb_mock.py: NGB_MX_SETTLE_<business_date without dashes>_<seq:04d>.csv (live run M32)
        with open(os.path.join(S.ROOT, "mocks", "ngb", "ngb_mock.py")) as f:
            self.assertIn("NGB_MX_SETTLE_{bd.replace('-', '')}_{seq:04d}", f.read())
        self.assertTrue(S.FILE_NAME.match("NGB_MX_SETTLE_20261218_0008.csv"))
        self.assertFalse(S.FILE_NAME.match("NGB_MX_SETTLE_20261218_0008.csv'; --"))

    def test_journal_refuses_anything_but_a_payment_id(self):
        with self.assertRaises(S.LabError):
            S.Lab().journal("x'; DROP TABLE mx_journal; --")

    def test_lab_talks_to_localhost_only(self):
        with self.assertRaises(S.LabError):
            S.Lab().http("GET", "https://example.com/")


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class ReadToken(unittest.TestCase):
    def test_action_token_carries_action_and_target(self):
        tok = S.lab_jwt("unused", "ops.a", "ops-operator", "operator", ttl=300, now=1000, sign=lambda k, d: b"sig",
                        act="break.propose", tgt=42)
        b = tok.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        self.assertEqual((c["use"], c["act"], c["tgt"], c["roles"], c["exp"]),
                         ("operator", "break.propose", "42", ["ops-operator"], 1300))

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

    def test_choices_need_a_waiting_run_and_the_same_origin(self):
        st, _, body = self.req("/api/scenarios/no_token/run", "POST")
        rid = json.loads(body)["id"]
        self.assertEqual(self.req(f"/api/runs/{rid}/choose/propose", "POST", {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req(f"/api/runs/{rid}/choose/propose", "POST")[0], 409)
        self.assertEqual(self.req("/api/runs/000000000000/choose/propose", "POST")[0], 404)

    def test_script_page_and_reset_route(self):
        st, h, body = self.req("/script")
        self.assertEqual(st, 200)
        self.assertIn(b"presenter script", body)
        st, _, body = self.req("/api/reset", "POST")
        self.assertEqual(st, 202)
        rid = json.loads(body)["id"]
        for _ in range(50):
            _, _, b = self.req(f"/api/runs/{rid}")
            if json.loads(b)["done"]:
                break
        self.assertEqual(json.loads(b)["scenario"], "reset")
        self.assertEqual(self.req("/api/reset", "POST", {"Origin": "https://evil.example"})[0], 403)

    def test_unknown_scenario_is_404(self):
        self.assertEqual(self.req("/api/scenarios/nope/run", "POST")[0], 404)

    def test_tunnel_origin_is_refused_unless_configured(self):
        tunnel = "https://dipped-cabbage-magma.ngrok-free.dev"
        self.assertEqual(self.req("/api/scenarios/no_token/run", "POST", {"Origin": tunnel})[0], 403)
        saved = S.EXTRA_ORIGINS
        S.EXTRA_ORIGINS = S.parse_origins(tunnel + "/")[0]
        try:
            self.assertEqual(self.req("/api/scenarios/no_token/run", "POST", {"Origin": tunnel})[0], 202)
            self.assertEqual(self.req("/api/reset", "POST", {"Origin": tunnel.upper()})[0], 202)
            st, _, body = self.req("/api/scenarios/no_token/run", "POST", {"Origin": tunnel})
            rid = json.loads(body)["id"]
            self.assertEqual(self.req(f"/api/runs/{rid}/choose/propose", "POST", {"Origin": tunnel})[0], 409)  # past the origin check
            self.assertEqual(self.req("/api/reset", "POST", {"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(self.req("/api/reset", "POST", {"Origin": tunnel + ".evil.example"})[0], 403)
        finally:
            S.EXTRA_ORIGINS = saved

    def test_localhost_stays_allowed_by_default(self):
        self.assertEqual(self.req("/api/reset", "POST", {"Origin": f"http://localhost:{S.PORT}"})[0], 202)
        self.assertEqual(self.req("/api/reset", "POST", {"Origin": f"http://127.0.0.1:{S.PORT}"})[0], 202)

    def test_links_say_which_open_only_on_the_presenters_machine(self):
        st, _, body = self.req("/api/links")
        links = json.loads(body)
        self.assertEqual(len(links), len(S.LINKS))
        self.assertTrue(all(l["local_only"] for l in links))      # every console link is localhost today
        self.assertFalse(S.is_local_url("https://grafana.example.org"))
        self.assertTrue(S.is_local_url("https://127.0.0.1:9443/publisher"))

    def test_page_reports_a_refused_start_instead_of_polling(self):
        with open(os.path.join(S.HERE, "index.html")) as f:
            page = f.read()
        self.assertNotIn("getJSON(s.id === 'reset'", page)       # the old start read r.id from an error body
        self.assertIn("if (!res.ok || !res.body.id)", page)
        self.assertIn("failRun(res.message)", page)
        self.assertIn("!l.local_only", page)


class Origins(unittest.TestCase):
    def test_parse_keeps_exact_origins_and_rejects_the_rest(self):
        valid, invalid = S.parse_origins(" https://A.ngrok-free.dev/ , http://10.0.0.5:8095,,*,https://x.dev/path,ftp://h ")
        self.assertEqual(valid, ["https://a.ngrok-free.dev", "http://10.0.0.5:8095"])
        self.assertEqual(invalid, ["*", "https://x.dev/path", "ftp://h"])
        self.assertEqual(S.parse_origins(None), ([], []))

    def test_main_refuses_to_start_with_a_bad_origin(self):
        saved = os.environ.get("DEMO_ALLOWED_ORIGINS")
        os.environ["DEMO_ALLOWED_ORIGINS"] = "*"
        try:
            self.assertEqual(S.main([]), 2)
        finally:
            if saved is None:
                os.environ.pop("DEMO_ALLOWED_ORIGINS")
            else:
                os.environ["DEMO_ALLOWED_ORIGINS"] = saved


if __name__ == "__main__":
    unittest.main()
