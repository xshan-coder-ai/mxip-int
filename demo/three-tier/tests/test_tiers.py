"""Self-tests of the demo's own code: no Docker, no network beyond localhost, no WSO2.
Run: python3 -m unittest discover -s demo/three-tier/tests -p 'test_*.py' -v"""
import hashlib
import hmac
import importlib.util
import json
import os
import pathlib
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
KEY = "ab" * 32
os.environ["DEMO_WEBHOOK_KEY"] = KEY
os.environ["SLOW_SECONDS"] = "0.2"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


bank = load("bank", "3-bank-tier/bank.py")
client = load("client", "1-client-app/app.py")
viewer = load("viewer", "2-middle-tier/step-viewer/viewer.py")
stage = load("stage", "stage/stage.py")
TXN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def soap(kind, e2e="MXE1", amount="1000", account="NGB0012345678", currency="IQD"):
    body = (f'<n:Amount currency="{currency}">{amount}</n:Amount><n:CreditorAccount>{account}</n:CreditorAccount>'
            if kind == "SubmitTransfer" else "")
    return (f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><n:{kind}Request xmlns:n="{bank.NGB}">'
            f"<n:EndToEndId>{e2e}</n:EndToEndId>{body}</n:{kind}Request></s:Body></s:Envelope>")


class BankTest(unittest.TestCase):
    def setUp(self):
        self.b = bank.Bank(":memory:")

    def balances(self):
        return {a["id"]: a["balance"] for a in self.b.state()["accounts"]}

    def test_a_transfer_moves_money_once_and_the_books_balance(self):
        status, first, _ = self.b.handle(soap("SubmitTransfer"))
        self.assertEqual(status, 200)
        self.assertEqual(self.b.handle(soap("SubmitTransfer"))[1], first)      # same reference: same receipt
        self.assertEqual(self.balances()["NGB0012345678"], "1,251,000")
        self.assertEqual(self.balances()["OPSETTLE01"], "499,999,000")
        self.assertEqual(self.b.journey("MXE1")["times_money_moved"], 1)
        self.assertTrue(self.b.state()["balanced"])

    def test_every_refusal_has_its_reason_and_moves_nothing(self):
        before = self.balances()
        cases = [({"account": "NGB0034567890"}, "AccountClosed"), ({"account": "NGB0000000000"}, "InvalidCreditorAccount"),
                 ({"account": "OPSETTLE01"}, "InvalidCreditorAccount"), ({"amount": "10000001"}, "AmountLimitExceeded")]
        for i, (kw, code) in enumerate(cases):
            status, reply, _ = self.b.handle(soap("SubmitTransfer", f"MXE{i}", **kw))
            self.assertEqual((status, f"ngb:{code}<" in reply), (500, True), code)
        self.b.db.execute("UPDATE account SET fils=5 WHERE id='OPSETTLE01'")
        self.assertIn("ngb:InsufficientFunds<", self.b.handle(soap("SubmitTransfer", "MXE9"))[1])
        self.b.db.execute("UPDATE account SET fils=500000000000 WHERE id='OPSETTLE01'")
        self.assertEqual(self.balances(), before)

    def test_unusable_messages_are_not_business_refusals(self):
        """No listed reason: the middle tier must treat them as "unclear", never as a definite no."""
        for kw in ({"amount": "-5"}, {"amount": "abc"}, {"amount": "NaN"}, {"amount": "1.0001"}, {"currency": "USD"}):
            status, reply, _ = self.b.handle(soap("SubmitTransfer", **kw))
            self.assertEqual((status, "Subcode" in reply), (500, False), kw)
        self.assertEqual(self.b.handle("not xml")[0], 400)
        self.assertEqual(self.b.handle('<!DOCTYPE x [<!ENTITY a "b">]>' + soap("SubmitTransfer"))[0], 400)

    def test_status_question(self):
        self.assertIn("NOT_FOUND", self.b.handle(soap("GetTransferStatus", "MXE7"))[1])
        self.b.handle(soap("SubmitTransfer", "MXE7"))
        self.assertIn("POSTED", self.b.handle(soap("GetTransferStatus", "MXE7"))[1])

    def test_slow_applies_to_one_payment_and_the_money_moves_first(self):
        self.b.slow_next = True
        self.assertGreater(self.b.handle(soap("SubmitTransfer", "MXE1"))[2], 0)
        self.assertEqual(self.b.journey("MXE1")["times_money_moved"], 1)
        self.assertEqual(self.b.handle(soap("SubmitTransfer", "MXE2"))[2], 0)

    def test_closing_the_bank_really_refuses_connections(self):
        door = bank.SoapDoor(type("S", (bank.SoapHandler,), {"bank": self.b}), 0)
        door.set(True)
        url = f"http://127.0.0.1:{door.server.server_address[1]}/CoreBank/TransferService"
        with urllib.request.urlopen(urllib.request.Request(url, soap("GetTransferStatus").encode()), timeout=5) as r:
            self.assertEqual(r.headers["Connection"], "close")
        door.set(False)
        with self.assertRaises(urllib.error.URLError) as e:
            urllib.request.urlopen(url, b"", timeout=2)
        self.assertIsInstance(e.exception.reason, ConnectionRefusedError)

    def test_books_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            bank.Bank(d + "/b.db").handle(soap("SubmitTransfer", "MXE1"))
            self.assertIn("POSTED", bank.Bank(d + "/b.db").handle(soap("GetTransferStatus", "MXE1"))[1])


class FakeGate:
    def __init__(self, status=202, fail=False):
        self.status, self.fail, self.sent = status, fail, []

    def token(self):
        return {"access_token": "secret-token-that-must-not-be-shown-in-full", "token_type": "Bearer", "expires_in": 3600}

    def http(self, method, url, body=None, headers=None):
        if self.fail:
            raise client.Unreachable("no connection")
        self.sent.append((method, json.loads(body) if body else None, headers))
        if "Authorization" not in headers:
            return 401, {}, '{"code":"900902"}'
        return self.status, {"X-MX-Replay": "true"} if len(self.sent) > 1 else {}, json.dumps({"mx_txn_id": TXN, "status": "PENDING"})


class ClientTest(unittest.TestCase):
    def pay(self, gate, wait_for="PENDING", **kw):
        app = client.App(gate)
        ref, problem = app.pay("NGB0012345678", "250,000", **kw)
        self.assertIsNone(problem)
        end = time.time() + 3
        while app.payments[ref]["status"] != wait_for and time.time() < end:
            time.sleep(0.01)
        time.sleep(0.05)
        self.assertEqual(app.payments[ref]["status"], wait_for)
        return app, ref

    def result(self, app, status="COMPLETED", key=KEY, event="evt-1", age=0):
        raw = json.dumps({"event_id": event, "mx_txn_id": TXN, "status": status, "ngb_ref": "NGB-1"}).encode()
        ts = str(int(time.time()) - age)
        sig = "v1=" + hmac.new(bytes.fromhex(key), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
        return app.webhook({"X-MX-Timestamp": ts, "X-MX-Signature": sig}, raw)

    def test_paid(self):
        app, ref = self.pay(FakeGate())
        self.assertEqual(app.state()["on_hold"], "250,000")
        self.assertEqual(self.result(app), 200)
        self.assertEqual(self.result(app), 200)                       # delivered twice
        self.assertEqual((app.payments[ref]["status"], app.state()["on_hold"], app.balance), ("COMPLETED", None, 24_750_000))
        self.assertEqual([s["id"] for s in app.journey(ref)["steps"]], ["app-press", "app-pass", "app-receipt", "app-result"])

    def test_the_money_comes_back_once_when_the_bank_says_no(self):
        app, _ = self.pay(FakeGate())
        self.result(app, "FAILED")
        self.result(app, "FAILED", event="evt-2")
        self.assertEqual(app.balance, client.OPENING)

    def test_a_result_without_a_genuine_seal_changes_nothing(self):
        app, ref = self.pay(FakeGate())
        self.assertEqual(self.result(app, key="cd" * 32), 401)
        self.assertEqual(self.result(app, age=client.MAX_AGE + 60), 401)
        self.assertEqual(app.payments[ref]["status"], "PENDING")

    def test_pressed_twice_sends_the_same_request_key(self):
        gate = FakeGate()
        self.pay(gate, double=True)
        self.assertEqual(len(gate.sent), 2)
        self.assertEqual(gate.sent[0][2]["Idempotency-Key"], gate.sent[1][2]["Idempotency-Key"])

    def test_a_result_that_overtakes_the_tracking_number_is_kept(self):
        app = client.App(FakeGate())
        self.assertEqual(self.result(app), 200)
        ref, _ = app.pay("NGB0012345678", "1000")
        time.sleep(0.2)
        self.assertEqual(app.payments[ref]["status"], "COMPLETED")

    def test_unclear_keeps_the_hold_and_refused_returns_it(self):
        app, _ = self.pay(FakeGate(fail=True), "UNSURE")
        self.assertEqual(app.state()["on_hold"], "250,000")
        app, _ = self.pay(FakeGate(status=422), "REFUSED")
        self.assertEqual(app.balance, client.OPENING)

    def test_the_stranger_has_no_pass_and_touches_no_wallet(self):
        gate = FakeGate()
        app, _ = self.pay(gate, "REFUSED", stranger=True)
        self.assertNotIn("Authorization", gate.sent[0][2])
        self.assertEqual((app.balance, app.state()["payments"]), (client.OPENING, []))

    def test_bad_amounts(self):
        app = client.App(FakeGate())
        for amount in ("", "abc", "-1", "0", "1.5", "NaN", "Infinity", "1e30", "25000001", None):
            self.assertIsNone(app.pay("NGB0012345678", amount)[0], amount)
        self.assertIsNone(app.pay("NGB-NOBODY", "1")[0])
        self.assertEqual(app.balance, client.OPENING)

    def test_secrets_are_not_in_the_steps(self):
        app, ref = self.pay(FakeGate())
        self.assertNotIn("must-not-be-shown", json.dumps(app.journey(ref)))


class ViewerTest(unittest.TestCase):
    T0 = datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)

    def journal(self, *kinds):
        to = {"ACCEPTED": "RECEIVED", "ATTEMPT_STARTED": "SUBMITTING", "OUTCOME_COMPLETED": "COMPLETED", "OUTCOME_NOT_SENT": "RECEIVED",
              "OUTCOME_AMBIGUOUS": "UNKNOWN", "INQUIRY_RESOLVED": "COMPLETED", "OUTCOME_REJECTED_BY_BANK": "FAILED"}
        return [{"id": i, "entry_type": k, "from_state": None, "to_state": to.get(k), "evidence": {"fault_code": "ngb:AccountClosed"},
                 "correlation_id": "c", "recorded_at": self.T0 + timedelta(seconds=i)} for i, k in enumerate(kinds)]

    def steps(self, *kinds, logs=None):
        p = {"mx_txn_id": TXN, "amount": "250000", "currency": "IQD", "creditor": "NGB1", "ngb_ref": "NGB-1"}
        return viewer.build_steps(p, self.journal(*kinds), [], None, logs or {})

    def test_failed_tries_are_one_step_that_counts(self):
        ids = lambda *k: [s["id"] for s in self.steps(*k)]
        fail = ("ATTEMPT_STARTED", "OUTCOME_NOT_SENT")
        s = self.steps("ACCEPTED", *fail * 3)
        self.assertEqual([x["id"] for x in s], ["mid-ledger", "mid-send", "mid-retry"])
        self.assertIn("so far: 3", s[-1]["plain"])
        self.assertNotIn("mid-send-again", ids("ACCEPTED", *fail, "ATTEMPT_STARTED"))        # not known yet
        self.assertEqual(ids("ACCEPTED", *fail, "ATTEMPT_STARTED", "OUTCOME_COMPLETED")[-2:], ["mid-send-again", "mid-outcome"])

    def test_refusal_reason_in_plain_words(self):
        self.assertIn("account closed", self.steps("ACCEPTED", "ATTEMPT_STARTED", "OUTCOME_REJECTED_BY_BANK")[-1]["plain"])

    def test_unknown_then_settled(self):
        self.assertEqual([s["id"] for s in self.steps("ACCEPTED", "ATTEMPT_STARTED", "OUTCOME_AMBIGUOUS", "INQUIRY_RESOLVED")][-2:],
                         ["mid-unknown", "mid-resolved"])

    def test_no_log_line_no_gate_step(self):
        self.assertNotIn("mid-gate", [s["id"] for s in self.steps("ACCEPTED")])

    def test_mi_log_line(self):
        line = ("[2026-12-27 09:00:01,250]  INFO {LogMediator} - {api:PaymentsAPI} event = payments-accept-received, "
                "correlation_id = OP-1, client_id = 8f3c")
        e = viewer.parse_log_line(line)
        self.assertEqual((e["event"], e["client_id"], e["at"]), ("payments-accept-received", "8f3c", viewer.ms(self.T0) + 1250))
        self.assertEqual(e["line"].split("] ")[1].split(",")[0], "event = payments-accept-received")
        self.assertIsNone(viewer.parse_log_line("no event here"))


class StageTest(unittest.TestCase):
    def world(self, app_status="COMPLETED", moved=1, state="COMPLETED", mid=200):
        at = int(time.time() * 1000)
        step = lambda i, t, age: {"id": i, "tier": t, "at": at - age, "order": 0}
        calls = []

        def call(method, url, body=None, timeout=6):
            calls.append((method, url))
            if url.endswith("/api/health"):
                return 200, {"open": True, "messages": 4}
            if "/api/pay" in url:
                return 202, {"ref": "OP-1"}
            if url.startswith(stage.APP + "/api/journey"):
                return 200, {"txn": TXN, "status": app_status, "words": "w", "steps": [step("b", "client", 5000), step("d", "client", self.young)]}
            if url.startswith(stage.MID):
                return (200, {"found": True, "e2e_id": "MXE1", "state": state, "state_words": "x", "delivered": True,
                              "steps": [step("a", "middle", 6000)]}) if mid == 200 else (mid, {})
            if url.startswith(stage.BANK + "/api/journey"):
                return 200, {"steps": [step("c", "bank", 4000)], "times_money_moved": moved}
            return 200, {}
        return stage.Stage(call, offline_seconds=0.01), calls

    young = 3000

    def test_order_and_verdict(self):
        s, _ = self.world()
        s.run("normal")
        j = s.journey("OP-1")
        self.assertEqual([x["id"] for x in j["steps"]], ["a", "b", "c", "d"])
        self.assertTrue(j["done"] and j["verdict"]["ok"])

    def test_a_double_booking_or_disagreement_is_shown_as_wrong(self):
        for kw in ({"moved": 2}, {"moved": 0}, {"state": "UNKNOWN"}, {"app_status": "FAILED"}):
            s, _ = self.world(**kw)
            s.run("normal")
            self.assertFalse(s.journey("OP-1")["verdict"]["ok"], kw)

    def test_a_silent_tier_is_not_an_ending(self):
        s, _ = self.world(mid=0)
        s.run("normal")
        self.assertFalse(s.journey("OP-1")["done"])

    def test_the_newest_steps_wait_until_their_order_is_certain(self):
        self.young = 100
        s, _ = self.world()
        s.run("normal")
        j = s.journey("OP-1")
        self.assertEqual((len(j["steps"]), j["done"]), (3, False))

    def test_one_payment_at_a_time(self):
        s, _ = self.world()
        self.assertIsNone(s.run("normal")[1])
        self.assertIsNotNone(s.run("normal")[1])
        self.assertFalse(s.reset())

    def test_the_bank_is_opened_again(self):
        s, calls = self.world()
        s.run("offline")
        time.sleep(0.1)
        self.assertEqual([u.rsplit("/", 1)[1] for m, u in calls if m == "POST"], ["close", "pay", "open"])


if __name__ == "__main__":
    unittest.main()
