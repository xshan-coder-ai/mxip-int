#!/usr/bin/env python3
"""MXIP demo console (M31): a one-page web UI that lets non-technical people run named scenarios against the LOCAL lab
stack (scripts/e2e/run.sh) and see, in plain words, what happened to each payment.

LAB ONLY. It reads the per-run, dev-only credentials run.sh writes to deploy/compose/.e2e (partner client, approvals
signing key), talks only to localhost, and listens only on 127.0.0.1. It refuses to start without those lab files.
Never point it at Dev, QA or production.

  python3 tools/demo-console/server.py              # then open http://localhost:8095
  python3 tools/demo-console/server.py --selftest   # run every scenario headless; exit 0 only if all behave (CI)

Standard library only; uses `docker compose exec` (read-only SQL on the ledger journal) and `openssl` (lab read token),
like the scripts in scripts/e2e.
"""
import base64
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
HERE = os.path.dirname(os.path.abspath(__file__))
COMPOSE_DIR = os.path.join(ROOT, "deploy", "compose")
LAB = os.path.join(COMPOSE_DIR, ".e2e")
PORT = int(os.environ.get("DEMO_PORT", "8095"))
ORIGIN_FORM = re.compile(r"^https?://[a-z0-9.-]+(:\d{1,5})?$")


def parse_origins(raw):
    """Split DEMO_ALLOWED_ORIGINS (comma-separated, exact scheme://host[:port]) into (valid, invalid). No wildcards."""
    valid, invalid = [], []
    for o in (raw or "").split(","):
        o = o.strip().rstrip("/").lower()
        if o:
            (valid if ORIGIN_FORM.match(o) else invalid).append(o)
    return valid, invalid


# Extra origins allowed to POST, for example a tunnel used for a remote demo
# (DEMO_ALLOWED_ORIGINS=https://name.ngrok-free.dev). localhost on PORT is always allowed.
EXTRA_ORIGINS = parse_origins(os.environ.get("DEMO_ALLOWED_ORIGINS"))[0]


def allowed_origins():
    return {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}", *EXTRA_ORIGINS}

GW = "https://localhost:8243/payments/v1"
APIM = "https://localhost:9443"
MXTL = "http://localhost:8080"
OPS = "http://localhost:8081"
ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
E2E = re.compile(r"^MXE[0-9A-HJKMNP-TV-Z]{26}$")
FILE_NAME = re.compile(r"^NGB_MX_SETTLE_\d{8}_\d{4}\.csv$")
NGB_ADMIN = "http://localhost:8089/__admin"

# Plain words for the ledger states (TxnState) and for the components.
STATE_WORDS = {
    "RECEIVED": "Accepted and recorded; waiting its turn to go to the bank",
    "SUBMITTING": "Being sent to the bank (NGB)",
    "UNKNOWN": "The bank did not answer in time; MXIP is asking the bank what happened",
    "COMPLETED": "The bank confirmed the transfer",
    "FAILED": "The bank refused the transfer; no money moved",
    "REJECTED": "Refused at the door; never sent to the bank",
    "SETTLED": "Matched against the bank's settlement file",
    "RECON_EXCEPTION": "Held for a person to check against the bank's records",
    "REVERSAL_PENDING": "A reversal was requested and is waiting for the bank",
    "REVERSED": "The transfer was reversed",
}
PARTNER_WORDS = {
    "PENDING": "in progress", "COMPLETED": "completed", "FAILED": "failed",
    "REVERSING": "being reversed", "REVERSED": "reversed",
}
HEALTH = [  # (name, plain description, url, healthy if status in)
    ("API gateway", "Where partners send payments", GW + "/01ARZ3NDEKTSV4RRFFQ69G5FAV", (401,)),
    ("Ledger", "The record of every payment", MXTL + "/actuator/health/readiness", (200,)),
    ("Integration engine", "Talks to the bank", "http://localhost:8290/payments/v1/01ARZ3NDEKTSV4RRFFQ69G5FAV", (401,)),
    ("Message queue", "Hands work between services", "http://localhost:15672/", (200,)),
    ("Bank simulator", "Pretends to be NGB", "http://localhost:8089/__admin/health", (200,)),
    ("Partner simulator", "Pretends to be Orbit Pay", "http://localhost:8090/__admin/health", (200,)),
    ("Permit registry simulator", "Pretends to be CPR", "http://localhost:8091/__admin/health", (200,)),
]
LINKS = [
    ("Monitoring dashboards (Grafana)", "http://localhost:3000"),
    ("API Publisher", "https://localhost:9443/publisher"),
    ("Message queue console", "http://localhost:15672"),
    ("Tracing (Jaeger)", "http://localhost:16686"),
]


def is_local_url(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


class LabError(Exception):
    pass


def plain_state(state):
    return STATE_WORDS.get(state, state.replace("_", " ").capitalize() if state else "")


def journal_to_timeline(rows):
    """rows of (entry_type, from_state, to_state, hh:mm:ss.ms) -> state changes in plain words, oldest first."""
    out = []
    for entry, frm, to, at in rows:
        if not to or to == frm:
            continue
        out.append({"at": at, "state": to, "words": plain_state(to), "detail": entry})
    return out


def b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def lab_jwt(key_file, sub, role, use, ttl=600, now=None, sign=None, act="", tgt=""):
    """A lab token signed with the per-run dev key via openssl, like scripts/e2e/approval.sh: use=read (P-015, role
    ops-viewer), use=operator (an operator's own action token) or use=approval (an approver's), bound to act + tgt."""
    now = int(now if now is not None else time.time())
    head = b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = b64url(json.dumps({"iss": "mx-ops-idp", "aud": "mxtl-approvals", "sub": sub, "roles": [role], "act": act,
                              "tgt": str(tgt), "jti": uuid.uuid4().hex, "use": use, "iat": now, "exp": now + ttl},
                             separators=(",", ":")).encode())
    signing = f"{head}.{body}".encode()
    sig = (sign or _openssl_sign)(key_file, signing)
    return f"{head}.{body}.{b64url(sig)}"


def _openssl_sign(key_file, data):
    r = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_file, "-binary"], input=data,
                       capture_output=True, check=False)
    if r.returncode != 0:
        raise LabError("openssl could not sign the lab read token")
    return r.stdout


class Lab:
    """Everything that touches the running lab stack; replaced by a fake in the unit tests."""

    def __init__(self):
        self._token, self._token_exp = None, 0
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False          # localhost lab certificates only (urls are fixed above)
        self._ctx.verify_mode = ssl.CERT_NONE

    @staticmethod
    def lab_ready():
        need = [os.path.join(LAB, "partner-client"), os.path.join(LAB, "approvals", "issuer.key.pem")]
        return [p for p in need if not os.path.isfile(p)]

    def http(self, method, url, body=None, headers=None, timeout=20):
        if not url.startswith(("https://localhost:", "http://localhost:")):
            raise LabError("the demo console talks to localhost only")
        data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ctx) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError, TimeoutError):
            return 0, ""

    def partner_token(self):
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        with open(os.path.join(LAB, "partner-client")) as f:
            cred = f.read().strip()
        auth = base64.b64encode(cred.encode()).decode()
        st, txt = self.http("POST", APIM + "/oauth2/token", b"grant_type=client_credentials",
                            {"Authorization": "Basic " + auth, "Content-Type": "application/x-www-form-urlencoded"})
        if st != 200:
            raise LabError(f"the gateway did not issue a partner token (HTTP {st}); is the lab stack running?")
        j = json.loads(txt)
        self._token, self._token_exp = j["access_token"], time.time() + int(j.get("expires_in", 3600))
        return self._token

    def read_token(self):
        return lab_jwt(os.path.join(LAB, "approvals", "issuer.key.pem"), "demo.viewer", "ops-viewer", "read")

    def action_token(self, sub, use, act, tgt):
        role = "ops-operator" if use == "operator" else "ops-approver"
        return lab_jwt(os.path.join(LAB, "approvals", "issuer.key.pem"), sub, role, use, ttl=300, act=act, tgt=tgt)

    def _sql(self, q):
        r = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "mxtl_owner", "-d", "mxtl",
                            "-At", "-F", "\t", "-c", q], cwd=COMPOSE_DIR, capture_output=True, text=True, check=False)
        if r.returncode != 0:
            raise LabError("could not read the ledger")
        return r.stdout.strip()

    def next_file_seq(self):
        """The next regular settlement-file sequence of this year, as the e2e cases compute it (else the file is HELD)."""
        return int(self._sql("SELECT coalesce(max(file_seq),0) + 1 FROM mx_settlement_file WHERE replaces IS NULL "
                             "AND status <> 'QUARANTINED' AND EXTRACT(YEAR FROM business_date) = "
                             "EXTRACT(YEAR FROM current_date)") or "1")

    def file_status(self, name):
        if not FILE_NAME.match(name or ""):
            raise LabError("not a settlement file name")
        return self._sql(f"SELECT status FROM mx_settlement_file WHERE name = '{name}'")

    def open_break(self, mx_txn_id):
        """(break_id, break_type) of the newest open break of a payment, or None."""
        if not ULID.match(mx_txn_id or ""):
            raise LabError("not a payment id")
        row = self._sql(f"SELECT break_id, break_type FROM mx_recon_break WHERE mx_txn_id = '{mx_txn_id}' "
                        "AND status NOT IN ('CLOSED','TIMING') ORDER BY break_id DESC LIMIT 1")
        return (int(row.split("\t")[0]), row.split("\t")[1]) if row else None

    def demo_breaks(self):
        """Open breaks on demo payments (op_payment_ref DEMO-...): [(break_id, break_type, status)]."""
        out = self._sql("SELECT b.break_id, b.break_type, b.status FROM mx_recon_break b JOIN mx_transaction t "
                        "USING (mx_txn_id) WHERE t.op_payment_ref LIKE 'DEMO-%' "
                        "AND b.status NOT IN ('CLOSED','TIMING') ORDER BY b.break_id")
        return [(int(a), t, st) for a, t, st in (line.split("\t") for line in out.splitlines() if line.count("\t") == 2)]

    def unsettled(self):
        """e2e ids of completed payments that no settlement file has confirmed yet. With the lab's missing tolerance
        of 0 days, any of them left out of a file becomes an OPEN MISSING_IN_FILE break, so every demo file lists them."""
        out = self._sql("SELECT t.e2e_id FROM mx_transaction t WHERE t.state = 'COMPLETED' AND t.flagged IS NULL "
                        "AND NOT EXISTS (SELECT 1 FROM mx_settlement_record r WHERE r.e2e_id = t.e2e_id "
                        "AND r.rec_type = 'POST') ORDER BY t.completed_at")
        return [e for e in out.split() if E2E.match(e)]

    def timing_count(self):
        return int(self._sql("SELECT count(*) FROM mx_recon_break WHERE status = 'TIMING'") or "0")

    def ledger_state(self, mx_txn_id):
        if not ULID.match(mx_txn_id or ""):
            raise LabError("not a payment id")
        return self._sql(f"SELECT state FROM mx_transaction WHERE mx_txn_id = '{mx_txn_id}'")

    def journal(self, mx_txn_id):
        if not ULID.match(mx_txn_id or ""):
            raise LabError("not a payment id")
        q = ("SELECT entry_type, coalesce(from_state,''), coalesce(to_state,''), to_char(recorded_at,'HH24:MI:SS.MS') "
             f"FROM mx_journal WHERE mx_txn_id = '{mx_txn_id}' ORDER BY id")
        r = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "mxtl_owner", "-d", "mxtl",
                            "-At", "-F", "\t", "-c", q], cwd=COMPOSE_DIR, capture_output=True, text=True, check=False)
        if r.returncode != 0:
            raise LabError("could not read the ledger journal")
        return [tuple(line.split("\t")) for line in r.stdout.splitlines() if line.count("\t") == 3]


# ---------------------------------------------------------------- scenarios
def payment_body(ref, amount):
    return {"op_payment_ref": ref, "amount": amount, "currency": "IQD",
            "creditor": {"ngb_account": "NGB0012345678"}, "purpose": "TRANSFER"}


class Run:
    def __init__(self, scenario, auto=None):
        self.id = uuid.uuid4().hex[:12]
        self.scenario = scenario
        self.steps, self.payments = [], []
        self.done, self.passed = False, None
        self.lock = threading.Lock()
        self.waiting = None                  # {"prompt", "choices": [{"id", "label"}]} while the presenter decides
        self._answer, self._event = None, threading.Event()
        self._auto = list(auto) if auto is not None else None   # selftest: the presenter's choices, in order

    def ask(self, prompt, choices, timeout=900):
        """Pause until the presenter picks one of `choices` [(id, label)] in the page (or the selftest's next pick)."""
        if self._auto is not None:
            pick = self._auto.pop(0)
            if pick == "__stop__":
                raise LabError("the presenter walked away (selftest stop)")
            self.say("choice", f"{prompt} {dict(choices)[pick]}.")
            return pick
        with self.lock:
            self.waiting = {"prompt": prompt, "choices": [{"id": i, "label": l} for i, l in choices]}
            self._answer = None
            self._event.clear()
        if not self._event.wait(timeout):
            with self.lock:
                self.waiting = None
            raise LabError("nobody chose within 15 minutes; the scenario stopped")
        with self.lock:
            pick, self.waiting = self._answer, None
        self.say("choice", f"{prompt} {dict(choices)[pick]}.")
        return pick

    def answer(self, pick):
        with self.lock:
            if not self.waiting or pick not in {c["id"] for c in self.waiting["choices"]}:
                return False
            self._answer = pick
        self._event.set()
        return True

    def say(self, kind, text):
        with self.lock:
            self.steps.append({"at": time.strftime("%H:%M:%S"), "kind": kind, "text": text})

    def view(self):
        with self.lock:
            return {"id": self.id, "scenario": self.scenario, "steps": list(self.steps), "payments": list(self.payments),
                    "done": self.done, "passed": self.passed, "waiting": self.waiting}


def _headers(lab, key=None, token=True):
    h = {"Content-Type": "application/json", "X-Correlation-ID": "demo-" + uuid.uuid4().hex[:8]}
    if token:
        h["Authorization"] = "Bearer " + lab.partner_token()
    if key:
        h["Idempotency-Key"] = key
    return h


def _send(run, lab, amount, label):
    ref = f"DEMO-{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:4]}"
    key = str(uuid.uuid4())
    run.say("info", f"Orbit Pay sends a payment of {int(amount):,} IQD to account NGB0012345678 ({label}).")
    st, txt = lab.http("POST", GW + "/", payment_body(ref, amount), _headers(lab, key))
    if st != 202:
        run.say("fail", f"The gateway did not accept it (HTTP {st}).")
        return None, ref, key
    pid = json.loads(txt)["mx_txn_id"]
    with run.lock:
        run.payments.append(pid)
    run.say("ok", f"MXIP accepted it straight away and gave it the tracking number {pid}. "
                  "The partner hears \"in progress\"; nothing is promised before the bank answers.")
    return pid, ref, key


def _wait(run, lab, pid, want, timeout):
    """Poll the partner-visible status until it is in `want`; narrate each change."""
    seen, end = None, time.time() + timeout
    while time.time() < end:
        st, txt = lab.http("GET", f"{GW}/{pid}", headers=_headers(lab))
        if st == 200:
            s = json.loads(txt).get("status")
            if s != seen:
                seen = s
                run.say("info", f"The partner checks the status: {PARTNER_WORDS.get(s, s)}.")
            if s in want:
                return s
        time.sleep(1)
    return seen


def _story(run, lab, pid):
    try:
        rows = journal_to_timeline(lab.journal(pid))
        if rows:
            run.say("info", "What the ledger recorded, step by step (it keeps every step and never rewrites one):")
        for step in rows:
            run.say("step", f"{step['at']}  {step['words']}.")
    except LabError as e:
        run.say("warn", f"Could not read the ledger's record: {e}")


def sc_normal(run, lab):
    pid, _, _ = _send(run, lab, "250000", "a normal transfer")
    if not pid:
        return False
    s = _wait(run, lab, pid, {"COMPLETED", "FAILED"}, 40)
    _story(run, lab, pid)
    if s == "COMPLETED":
        run.say("ok", "Done: the bank confirmed the transfer and the partner sees \"completed\".")
        return True
    run.say("fail", f"Expected \"completed\", got \"{s}\".")
    return False


def sc_insufficient(run, lab):
    pid, _, _ = _send(run, lab, "250999", "the customer does not have enough money")
    if not pid:
        return False
    s = _wait(run, lab, pid, {"COMPLETED", "FAILED"}, 40)
    _story(run, lab, pid)
    if s == "FAILED":
        run.say("ok", "Done: the bank refused it, no money moved, and the partner is told \"failed\".")
        return True
    run.say("fail", f"Expected \"failed\", got \"{s}\".")
    return False


def sc_late(run, lab):
    pid, _, _ = _send(run, lab, "250777", "the bank will answer too late")
    if not pid:
        return False
    run.say("info", "The bank simulator is set to answer after 15 seconds; MXIP waits only 10. Watch what happens (about a minute).")
    s = _wait(run, lab, pid, {"COMPLETED", "FAILED"}, 150)
    _story(run, lab, pid)
    if s == "COMPLETED":
        run.say("ok", "Done: MXIP never guessed. It marked the payment as unknown, asked the bank, learned the money "
                      "had moved, and only then told the partner \"completed\". The late answer was ignored safely.")
        return True
    run.say("fail", f"Expected \"completed\" after the inquiry, got \"{s}\".")
    return False


def sc_duplicate(run, lab):
    ref = f"DEMO-{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:4]}"
    key, body = str(uuid.uuid4()), payment_body(ref, "125000")
    run.say("info", "Orbit Pay sends a payment of 125,000 IQD, then its network hiccups and it sends exactly the "
                    "same request again.")
    st1, t1 = lab.http("POST", GW + "/", body, _headers(lab, key))
    st2, t2 = lab.http("POST", GW + "/", body, _headers(lab, key))
    if st1 != 202 or st2 != 202:
        run.say("fail", f"Unexpected answers: HTTP {st1} and HTTP {st2}.")
        return False
    a, b = json.loads(t1)["mx_txn_id"], json.loads(t2)["mx_txn_id"]
    with run.lock:
        run.payments.append(a)
    if a == b:
        run.say("ok", f"Both requests got the same tracking number {a}: MXIP recorded one payment, so the customer "
                      "is charged once.")
        _wait(run, lab, a, {"COMPLETED", "FAILED"}, 40)
        _story(run, lab, a)
        return True
    run.say("fail", f"Two different payments were created ({a}, {b}).")
    return False


def sc_conflict(run, lab):
    ref = f"DEMO-{time.strftime('%H%M%S')}-{uuid.uuid4().hex[:4]}"
    key = str(uuid.uuid4())
    run.say("info", "Orbit Pay sends a payment, then reuses the same request key for a DIFFERENT amount by mistake.")
    st1, _ = lab.http("POST", GW + "/", payment_body(ref, "100000"), _headers(lab, key))
    st2, _ = lab.http("POST", GW + "/", payment_body(ref, "900000"), _headers(lab, key))
    if st1 == 202 and st2 == 422:
        run.say("ok", "The first was accepted. The second was refused (HTTP 422): MXIP will not let one request key "
                      "mean two different payments.")
        return True
    run.say("fail", f"Expected 202 then 422, got {st1} then {st2}.")
    return False


def sc_no_token(run, lab):
    run.say("info", "Someone without valid credentials tries to send a payment.")
    st, _ = lab.http("POST", GW + "/", payment_body("DEMO-INTRUDER", "50000"), _headers(lab, str(uuid.uuid4()), False))
    if st == 401:
        run.say("ok", "Refused at the gateway (HTTP 401). It never reached the ledger or the bank.")
        return True
    run.say("fail", f"Expected 401, got HTTP {st}.")
    return False


def _ops_post(lab, path, body, operator=None, approver=None):
    h = {"Content-Type": "application/json"}
    if operator:
        h["X-MX-Operator"] = operator
    if approver:
        h["X-MX-Approval"] = approver
    return lab.http("POST", OPS + path, body, h)


def sc_four_eyes(run, lab):
    """A settlement difference becomes a break; one officer proposes the fix; only a second officer may approve it."""
    pid, _, _ = _send(run, lab, "300000", "the bank will later report it differently")
    if not pid or _wait(run, lab, pid, {"COMPLETED", "FAILED"}, 40) != "COMPLETED":
        run.say("fail", "The payment did not complete, so there is nothing to reconcile.")
        return False
    run.say("info", "At the end of the day the bank sends its settlement file: its own list of every transfer it booked. "
                    "In this demo the bank's file shows 1 IQD more than MXIP sent, as if the bank made a typing mistake.")
    time.sleep(2)                              # NGB's file time has second precision; the cut-off must follow the payment
    e2e, seq = "MXE" + pid, lab.next_file_seq()
    # The file lists every completed payment no earlier file confirmed (else the lab, with 0 days' tolerance, would
    # set each of them aside as missing), with this payment's amount 1.000 IQD higher.
    listed = sorted(set(lab.unsettled()) | {e2e})
    st, txt = lab.http("POST", NGB_ADMIN + "/settlement-file", {"file_seq": seq, "only": listed,
                                                                 "amount_delta": {e2e: "1.000"}},
                       {"Content-Type": "application/json"})
    if st != 201:
        run.say("fail", f"The bank simulator did not write its file (HTTP {st}).")
        return False
    name = json.loads(txt)["name"]
    run.say("info", f"The bank published {name}. MXIP collects it over secure file transfer and compares it, line by "
                    "line, with its own ledger.")
    end, status = time.time() + 180, ""
    while time.time() < end:
        status = lab.file_status(name)
        if status in ("DONE", "QUARANTINED"):
            break
        time.sleep(3)
    if status != "DONE":
        run.say("fail", f"The file was not reconciled within 3 minutes (status: {status or 'not seen yet'}).")
        return False
    brk = lab.open_break(pid)
    if not brk or brk[1] != "FIELD_MISMATCH":
        run.say("fail", f"Expected a FIELD_MISMATCH break for this payment, found {brk}.")
        return False
    b = brk[0]
    run.say("ok", f"MXIP found the difference and opened case {b} (\"amounts do not match\"). It set the payment aside "
                  "for a person to check. The partner still sees \"completed\": the money did move.")

    run.ask("Sara, an operations officer, picks up the case.",
            [("propose", "Sara takes the case and proposes a fix")])
    st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/acknowledge", {"actor": "ops.a"},
                      operator=lab.action_token("ops.a", "operator", "break.acknowledge", b))
    if st != 200:
        run.say("fail", f"Sara could not take the case (HTTP {st}).")
        return False
    st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/propose",
                      {"operator": "ops.a", "target": "SETTLED", "ngb_letter": "NGB letter: posted amount corrected (demo)"},
                      operator=lab.action_token("ops.a", "operator", "break.propose", b))
    if st != 200:
        run.say("fail", f"Sara's proposal was not recorded (HTTP {st}).")
        return False
    run.say("info", "Sara records the bank's letter confirming the correct amount, and proposes closing the case as "
                    "settled. Her signed token is valid for 5 minutes, for this one action on this one case.")

    refused = False
    for _ in range(4):
        who = run.ask("Who approves Sara's fix?", [("self", "Sara approves it herself"),
                                                   ("second", "Omar, a second officer, approves it")])
        if who == "self":
            st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/approve", {"approver": "ops.a"},
                              approver=lab.action_token("ops.a", "approval", "break.approve", b))
            if st != 422:
                run.say("fail", f"Sara's own approval should be refused, but MXIP answered HTTP {st}.")
                return False
            refused = True
            still = lab.ledger_state(pid)
            run.say("ok", "Refused (HTTP 422). The four-eyes rule: the person who proposes a fix can never approve it. "
                          f"Nothing changed; the payment is still set aside ({plain_state(still).lower()}).")
            continue
        st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/approve", {"approver": "ops.b"},
                          approver=lab.action_token("ops.b", "approval", "break.approve", b))
        if st != 200:
            run.say("fail", f"Omar's approval was not accepted (HTTP {st}).")
            return False
        state = lab.ledger_state(pid)
        _, txt = lab.http("GET", f"{GW}/{pid}", headers=_headers(lab))
        partner = json.loads(txt).get("status") if txt else None
        _story(run, lab, pid)
        if state == "SETTLED" and partner == "COMPLETED":
            run.say("ok", "Approved by a second person, so the case is closed: the payment is matched to the bank's "
                          "records and the partner still sees \"completed\". The ledger keeps who proposed, who approved, "
                          "and the bank's letter.")
            if not refused:
                run.say("info", "Tip: run it again and let Sara approve her own fix first, to show the refusal.")
            return True if (refused or run._auto is None) else False
        run.say("fail", f"Expected the payment settled and the partner completed, found {state} / {partner}.")
        return False
    run.say("fail", "Nobody else approved, so the case stays open.")
    return False


def _wait_file(lab, name, seconds):
    end, status = time.time() + seconds, ""
    while time.time() < end:
        status = lab.file_status(name)
        if status in ("DONE", "QUARANTINED"):
            return status
        time.sleep(3)
    return status


def sc_reset(run, lab):
    """Between audiences: close leftover demo cases with the four-eyes flow; let a full bank file match the
    not-yet-due cases. Lab only, like everything here."""
    run.say("info", "Getting the lab ready for the next audience: tidying up what earlier demos left behind.")
    closed, left = 0, []
    for b, btype, status in lab.demo_breaks():
        if btype != "FIELD_MISMATCH" or status not in ("OPEN", "ESCALATED", "INVESTIGATING", "BANK_QUERY", "PROPOSED"):
            left.append(f"case {b} ({btype.replace('_', ' ').lower()}, {status.lower()})")
            continue
        if status in ("OPEN", "ESCALATED"):
            st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/acknowledge", {"actor": "ops.a"},
                              operator=lab.action_token("ops.a", "operator", "break.acknowledge", b))
            status = "INVESTIGATING" if st == 200 else status
        if status == "BANK_QUERY":
            st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/bank-answer",
                              {"actor": "ops.a", "note": "NGB letter: posted amount corrected (demo reset)"},
                              operator=lab.action_token("ops.a", "operator", "break.bank-answer", b))
            status = "INVESTIGATING" if st == 200 else status
        if status == "INVESTIGATING":
            st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/propose",
                              {"operator": "ops.a", "target": "SETTLED",
                               "ngb_letter": "NGB letter: posted amount corrected (demo reset)"},
                              operator=lab.action_token("ops.a", "operator", "break.propose", b))
            status = "PROPOSED" if st == 200 else status
        if status == "PROPOSED":
            st = 0
            for approver in ("ops.b", "ops.c"):           # never the proposer: four-eyes holds during a reset too
                st, _ = _ops_post(lab, f"/v1/recon/breaks/{b}/approve", {"approver": approver},
                                  approver=lab.action_token(approver, "approval", "break.approve", b))
                if st == 200:
                    break
            if st == 200:
                closed += 1
                continue
        left.append(f"case {b} (could not be closed automatically; it is {status.lower()})")
    if closed:
        run.say("ok", f"Closed {closed} leftover demo case{'s' if closed != 1 else ''} the proper way: Sara proposed "
                      "the fix and a second officer approved it, exactly as in \"Two people must agree\".")
    else:
        run.say("ok", "No leftover demo cases to close.")

    pending, timing = lab.unsettled(), lab.timing_count()
    waiting = len(pending) + timing
    if pending:
        run.say("info", f"{len(pending)} completed payment{'s are' if len(pending) != 1 else ' is'} waiting for the "
                        "bank's end-of-day file (nobody needs to act). Asking the bank simulator for a file that "
                        "lists all of them.")
        time.sleep(2)                               # the file's cut-off must follow every completed payment
        seq = lab.next_file_seq()
        st, txt = lab.http("POST", NGB_ADMIN + "/settlement-file", {"file_seq": seq, "only": pending},
                           {"Content-Type": "application/json"})
        if st != 201:
            run.say("fail", f"The bank simulator did not write its file (HTTP {st}).")
            return False
        name = json.loads(txt)["name"]
        status = _wait_file(lab, name, 240)
        if status != "DONE":
            run.say("fail", f"The bank's file {name} was not reconciled within 4 minutes (status: {status or 'not seen'}).")
            return False
        still, still_t = len(lab.unsettled()), lab.timing_count()
        run.say("ok", f"The bank's file {name} confirmed {len(pending) - still} of them: matched and settled.")
        if still or still_t:
            left.append(f"{still + still_t} payment{'s' if still + still_t != 1 else ''} still waiting for a bank file")
    elif timing:
        left.append(f"{timing} case{'s' if timing != 1 else ''} waiting for a bank file")
    if not waiting:
        run.say("ok", "No payments are waiting for the bank's file.")

    if left:
        run.say("warn", "Left for a person to look at: " + "; ".join(left) + ".")
        return False
    run.say("ok", "The lab is ready: no open demo cases, nothing waiting on the bank. Press \"Check the system\" "
                  "to confirm everything is green.")
    return True


SCENARIOS = {  # id: (title, what the audience will see, function, seconds)
    "normal": ("Send a normal payment", "A transfer goes in, reaches the bank, and completes.", sc_normal, 10),
    "insufficient": ("Customer has too little money", "The bank refuses it; no money moves; the partner is told.",
                     sc_insufficient, 10),
    "late": ("The bank answers too late", "MXIP never guesses: it checks with the bank before saying anything.",
             sc_late, 75),
    "duplicate": ("Partner sends it twice", "The same request arrives twice; only one payment is made.",
                  sc_duplicate, 10),
    "conflict": ("Same request key, different amount", "A mistaken reuse is refused, not processed.", sc_conflict, 5),
    "no_token": ("Request without credentials", "An unauthorised request is stopped at the gateway.", sc_no_token, 3),
    "four_eyes": ("Two people must agree", "The bank reports a different amount; you play two officers fixing it.",
                  sc_four_eyes, 60),
}
# Presenter script (GET /script): what to press, what to say, what the audience should notice. One printed page.
SCRIPT = {
    "normal": ("Press Show me.", "A partner sends a transfer. MXIP answers at once with a tracking number, but promises "
               "nothing until the bank confirms.", "The status changes from \"in progress\" to \"completed\"."),
    "insufficient": ("Press Show me.", "The customer does not have enough money. The bank refuses, and MXIP passes that "
                     "on honestly: no money moves.", "The story ends with \"failed\"; nothing was taken."),
    "late": ("Press Show me, then talk while it waits (about a minute).",
             "The bank is slow. Instead of guessing, MXIP marks the payment unknown and asks the bank what happened.",
             "\"Asking the bank what happened\", then \"completed\". The late answer is ignored safely."),
    "duplicate": ("Press Show me.", "The partner's network hiccups and the same request arrives twice.",
                  "Both requests get the same tracking number: the customer is charged once."),
    "conflict": ("Press Show me.", "The partner reuses a request key for a different amount by mistake.",
                 "The second request is refused instead of being processed."),
    "no_token": ("Press Show me.", "Someone without credentials tries to send money.",
                 "Stopped at the gateway; it never reaches the ledger or the bank."),
    "four_eyes": ("Press Show me. At the purple buttons: Sara takes the case; then Sara approves herself; then Omar.",
                  "The bank's end-of-day file disagrees by 1 IQD. A person must check, and no one may approve their own fix.",
                  "Sara's own approval is refused; Omar's is accepted and the case closes."),
}


def script_html():
    esc = lambda t: (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    rows = "".join(
        f"<tr><td><b>{i}. {esc(SCENARIOS[k][0])}</b><br><span class=q>about {SCENARIOS[k][3]} s</span></td>"
        f"<td>{esc(SCRIPT[k][0])}</td><td>{esc(SCRIPT[k][1])}</td><td>{esc(SCRIPT[k][2])}</td></tr>"
        for i, k in enumerate(SCENARIOS, 1))
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>MXIP demo: presenter script</title>
<style>@page {{ size: A4 landscape; margin: 12mm; }}
body {{ font: 12px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; color: #1f1f1e; margin: 16px; }}
h1 {{ font-size: 18px; margin: 0 0 4px; }} p {{ margin: 4px 0 10px; }} .q {{ color: #5f5e5a; font-size: 11px; }}
table {{ border-collapse: collapse; width: 100%; }} th, td {{ border: 1px solid #d9d7cf; padding: 6px 8px; vertical-align: top; text-align: left; }}
th {{ background: #f2f1ec; font-weight: 600; }} ol {{ margin: 4px 0 10px 18px; padding: 0; }}
.noprint {{ margin-bottom: 10px; }} @media print {{ .noprint {{ display: none; }} body {{ margin: 0; }} }}</style></head>
<body><div class="noprint"><button onclick="window.print()">Print this page</button></div>
<h1>MXIP demo: presenter script</h1>
<p class="q">Lab only: simulated bank (NGB), partner (Orbit Pay) and registry (CPR). No real money moves.</p>
<b>Before the audience arrives</b>
<ol><li>Start the lab (<code>scripts/e2e/run.sh</code>) and the console (<code>make demo</code>); open http://localhost:{PORT}.</li>
<li>Press <b>Prepare for the next audience</b> and wait for \u201cThe lab is ready\u201d.</li>
<li>Press <b>Check the system</b>: every tile should be green.</li></ol>
<table><tr><th style="width:18%">Situation</th><th style="width:22%">You do</th><th style="width:32%">You say</th>
<th style="width:28%">The audience should notice</th></tr>{rows}</table>
<p class="q">Each story ends with \u201cThe platform behaved exactly as designed\u201d. If it says otherwise, press Check the
system, then Prepare for the next audience, and run it again.</p></body></html>"""

AUTO = {"four_eyes": ["propose", "self", "second"]}   # selftest: the presenter's clicks


def execute(run, lab):
    try:
        fn = sc_reset if run.scenario == "reset" else SCENARIOS[run.scenario][2]
        run.passed = bool(fn(run, lab))
    except LabError as e:
        run.say("fail", str(e))
        run.passed = False
    except Exception as e:  # keep the demo alive; show a plain message
        run.say("fail", f"Something unexpected went wrong: {type(e).__name__}.")
        run.passed = False
    finally:
        run.done = True


# ---------------------------------------------------------------- status panels
def health(lab):
    out = []
    for name, desc, url, ok in HEALTH:
        st, _ = lab.http("GET", url, timeout=4)
        out.append({"name": name, "desc": desc, "up": st in ok})
    return out


def ops_summary(lab):
    h = {"X-MX-Operator": lab.read_token()}
    st, txt = lab.http("GET", OPS + "/v1/recon/breaks", headers=h, timeout=6)
    breaks = None
    if st == 200:
        j = json.loads(txt)
        items = j if isinstance(j, list) else j.get("breaks", j.get("items", []))
        breaks = sum(1 for b in items if str(b.get("status", "")).upper() not in ("CLOSED", "TIMING"))
    st2, txt2 = lab.http("GET", OPS + "/v1/dr/site", headers=h, timeout=6)
    mode = json.loads(txt2).get("mode") if st2 == 200 else None
    return {"open_breaks": breaks, "site_mode": mode}


# ---------------------------------------------------------------- web server
RUNS = {}
RUNS_LOCK = threading.Lock()
LAB_INSTANCE = None


class Handler(BaseHTTPRequestHandler):
    def _json(self, status, obj):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        lab = LAB_INSTANCE
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path == "/script":
            b = script_html().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path == "/api/scenarios":
            self._json(200, [{"id": k, "title": v[0], "what": v[1], "seconds": v[3]} for k, v in SCENARIOS.items()])
        elif self.path == "/api/health":
            self._json(200, health(lab))
        elif self.path == "/api/ops":
            try:
                self._json(200, ops_summary(lab))
            except (LabError, ValueError):
                self._json(200, {"open_breaks": None, "site_mode": None})
        elif self.path == "/api/links":
            # local_only: the console URL works only on the presenter's machine; the page hides such links elsewhere.
            self._json(200, [{"name": n, "url": u, "local_only": is_local_url(u)} for n, u in LINKS])
        elif self.path.startswith("/api/runs/"):
            with RUNS_LOCK:
                r = RUNS.get(self.path.rsplit("/", 1)[-1])
            self._json(200, r.view()) if r else self._json(404, {"error": "no such run"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        # Same-origin only (plus DEMO_ALLOWED_ORIGINS): a page on another site cannot start runs or click choices.
        origin = self.headers.get("Origin")
        if origin and origin.rstrip("/").lower() not in allowed_origins():
            return self._json(403, {"error": "cross-origin request refused"})
        c = re.match(r"^/api/runs/([0-9a-f]{12})/choose/([a-z_]+)$", self.path)
        if c:
            with RUNS_LOCK:
                r = RUNS.get(c.group(1))
            if not r:
                return self._json(404, {"error": "no such run"})
            return self._json(200, {"ok": True}) if r.answer(c.group(2)) else self._json(409, {"error": "not waiting for that"})
        if self.path == "/api/reset":
            sid = "reset"
        else:
            m = re.match(r"^/api/scenarios/([a-z_]+)/run$", self.path)
            if not m or m.group(1) not in SCENARIOS:
                return self._json(404, {"error": "no such scenario"})
            sid = m.group(1)
        run = Run(sid)
        with RUNS_LOCK:
            RUNS[run.id] = run
        threading.Thread(target=execute, args=(run, LAB_INSTANCE), daemon=True).start()
        self._json(202, {"id": run.id})

    def log_message(self, fmt, *args):
        pass


def selftest(lab, only=None):
    ok = True
    for sid in (only or list(SCENARIOS)):
        if sid == "reset_waiting":
            before = len(lab.unsettled())
            print(f"== Payments waiting for a bank file before the reset: {before}")
            ok = ok and before > 0
            run = Run("reset")
            execute(run, lab)
            run.passed = run.passed and not lab.unsettled() and lab.timing_count() == 0
            print(f"== Prepare for the next audience (payments waiting): {'PASS' if run.passed else 'FAIL'}")
            for st in run.steps:
                print(f"   [{st['kind']}] {st['text']}")
            ok = ok and run.passed
            continue
        if sid == "reset":
            # Leave a demo case behind on purpose (the presenter walks away after Sara's proposal), then reset.
            lead = Run("four_eyes", auto=["propose", "__stop__"])
            execute(lead, lab)
            left = [b for b in lab.demo_breaks() if b[2] == "PROPOSED"]
            print(f"== Left a demo case behind for the reset: {'yes' if left else 'NO'} {left}")
            ok = ok and bool(left)
        run = Run(sid, auto=AUTO.get(sid, []))
        execute(run, lab)
        if sid == "reset" and run.passed:
            run.passed = not lab.demo_breaks() and lab.timing_count() == 0 and not lab.unsettled()
        print(f"== {SCENARIOS[sid][0] if sid in SCENARIOS else 'Prepare for the next audience'}: "
              f"{'PASS' if run.passed else 'FAIL'}")
        for s in run.steps:
            print(f"   [{s['kind']}] {s['text']}")
        ok = ok and run.passed
    print("demo-console selftest:", "PASS" if ok else "FAIL")
    return ok


def main(argv):
    global LAB_INSTANCE
    bad = parse_origins(os.environ.get("DEMO_ALLOWED_ORIGINS"))[1]
    if bad:
        print("DEMO_ALLOWED_ORIGINS: not an exact origin (scheme://host[:port], no paths or wildcards): "
              + ", ".join(bad), file=sys.stderr)
        return 2
    missing = Lab.lab_ready()
    if missing:
        print("The lab stack has not been started (missing " + ", ".join(os.path.relpath(p, ROOT) for p in missing)
              + "). Run scripts/e2e/run.sh first.", file=sys.stderr)
        return 2
    LAB_INSTANCE = Lab()
    if "--selftest" in argv:
        only = [a for a in argv if a != "--selftest"]
        unknown = [a for a in only if a not in SCENARIOS and a not in ("reset", "reset_waiting")]
        if unknown:
            print("unknown scenarios: " + " ".join(unknown), file=sys.stderr)
            return 2
        return 0 if selftest(LAB_INSTANCE, only or None) else 1
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"MXIP demo console (lab only): http://localhost:{PORT}  (Ctrl+C to stop)")
    if EXTRA_ORIGINS:
        print("Also accepting actions from: " + ", ".join(EXTRA_ORIGINS))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
