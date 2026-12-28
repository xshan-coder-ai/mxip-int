"""Self-tests without Docker:   python3 -m unittest discover -s demo/three-apps/tests
Rules of each app on its own, the path builder, and the records parser. The cases themselves are played by run_cases.py."""
import base64
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "screen"), str(ROOT / "mxip" / "console")]
import cases                                                                     # noqa: E402
import records                                                                   # noqa: E402
import story                                                                     # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


bank = load("bank_app", "banks/bank.py")
orbit = load("orbit_app", "orbit-pay/app.py")
KARIM = "NGB0012345678"


def soap(kind, e2e="MXE1", amount="250000", account=KARIM, currency="IQD"):
    inside = f'<n:EndToEndId>{e2e}</n:EndToEndId>' + (f'<n:Amount currency="{currency}">{amount}</n:Amount><n:CreditorAccount>{account}</n:CreditorAccount>' if kind == "SubmitTransfer" else "")
    return f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><n:{kind}Request xmlns:n="{bank.NGB}">{inside}</n:{kind}Request></s:Body></s:Envelope>'


class BankTest(unittest.TestCase):
    def setUp(self):
        self.b = bank.Bank(os.path.join(tempfile.mkdtemp(), "b.db"))

    def ask(self, secret="example-ngb-secret", form="grant_type=client_credentials&scope=transfers%3Acreate", who="mxip-middleware"):
        return self.b.sign_in("Basic " + base64.b64encode(f"{who}:{secret}".encode()).decode(), form)

    def bearer(self):
        return "Bearer " + self.ask()[1]["access_token"]

    def balance(self, account=KARIM):
        return next(a["balance"] for a in self.b.state()["accounts"] if a["id"] == account)

    def test_sign_in(self):
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.ask("wrong")[0], 401)
        self.assertEqual(self.ask(who="somebody")[0], 401)
        self.assertEqual(self.b.sign_in(None, "")[0], 401)
        self.assertEqual(self.b.sign_in("Basic ???", "")[0], 401)
        self.assertEqual(self.ask(form="grant_type=password")[0], 400)
        self.assertEqual(self.ask(form="grant_type=client_credentials&scope=everything")[0], 400)

    def test_no_transfer_without_a_valid_token(self):
        good = self.bearer()
        for bad in (None, "", "Bearer", "Bearer made-up", good.replace("Bearer", "Basic")):
            self.assertEqual(self.b.handle(soap("SubmitTransfer"), bad)[0], 401, bad)
        self.b.end_tokens()
        self.assertEqual((self.b.handle(soap("SubmitTransfer"), good)[0], self.b.token_state()), (401, "ended"))
        self.assertEqual(self.balance(), "1,250,000")

    def test_a_new_secret_ends_the_old_one_and_its_tokens(self):
        good, new = self.bearer(), self.b.new_secret()
        self.assertEqual((self.ask()[0], self.ask(new)[0], self.b.handle(soap("SubmitTransfer"), good)[0]), (401, 200, 401))

    def test_a_suspended_partner(self):
        self.b.setting("active", "no")
        self.assertEqual(self.ask()[0], 401)

    def test_rules(self):
        t = self.bearer()
        for kw, reason in (({"account": "NGB0099999999"}, "InvalidCreditorAccount"), ({"account": bank.SETTLEMENT}, "InvalidCreditorAccount"), ({"account": "NGB0034567890"}, "AccountClosed"),
                           ({"amount": "10000001"}, "AmountLimitExceeded")):
            status, reply, _ = self.b.handle(soap("SubmitTransfer", e2e=reason, **kw), t)
            self.assertEqual((status, f"ngb:{reason}<" in reply), (500, True), reason)
        self.b.settlement(True)
        self.assertIn("InsufficientFunds", self.b.handle(soap("SubmitTransfer", e2e="F"), t)[1])
        self.b.settlement(False)
        self.b.setting("may_pay", "no")
        status, reply, _ = self.b.handle(soap("SubmitTransfer", e2e="P"), t)
        self.assertEqual((status, "TransferNotPermitted" in reply), (403, True))
        self.assertEqual(self.balance(), "1,250,000")

    def test_the_same_reference_moves_money_once(self):
        t = self.bearer()
        first, again = self.b.handle(soap("SubmitTransfer"), t)[1], self.b.handle(soap("SubmitTransfer"), t)[1]
        self.assertEqual(first, again)
        self.assertEqual((self.balance(), self.b.journey("MXE1")["times_money_moved"], self.b.state()["balanced"]), ("1,500,000", 1, True))
        self.assertIn("POSTED", self.b.handle(soap("GetTransferStatus"), t)[1])
        self.assertIn("NOT_FOUND", self.b.handle(soap("GetTransferStatus", e2e="X"), t)[1])

    def test_unreadable_messages(self):
        t = self.bearer()
        self.assertEqual(self.b.handle("not xml", t)[0], 400)
        self.assertEqual(self.b.handle('<!DOCTYPE x [<!ENTITY a "b">]>' + soap("SubmitTransfer"), t)[0], 400)
        for kw in ({"amount": "-5"}, {"amount": "NaN"}, {"amount": "0"}, {"currency": "USD"}):
            status, reply, _ = self.b.handle(soap("SubmitTransfer", e2e="U", **kw), t)
            self.assertEqual((status, "Subcode" in reply), (500, False), kw)


class Gate:
    """Answers like the gateway, and remembers what it was sent."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def call(self, method, url, headers, body=None):
        self.seen.append((method, url, dict(headers), body))
        status, out = self.answers.pop(0) if self.answers else (404, {"type": "x/not-found"})
        return status, {}, json.dumps(out)


def jwt(**c):
    return "h." + base64.urlsafe_b64encode(json.dumps(c).encode()).decode().rstrip("=") + ".s"


class OrbitTest(unittest.TestCase):
    ok = {"method": "POST", "path": "/payments/v1/", "auth": "bearer", "token": "t", "headers": [], "body": "{}"}

    def test_only_well_formed_requests_to_the_gateway(self):
        self.assertEqual(orbit.clean(self.ok)["path"], "/payments/v1/")
        for change in ({"method": "DELETE"}, {"path": "http://elsewhere/"}, {"path": "//elsewhere/x"}, {"path": "/a b"}, {"path": "/a\r\nX: 1"}, {"token": "a b"}, {"token": "a\r\nX: 1"}, {"auth": "?"},
                       {"headers": [{"k": "X-A", "v": "1\r\nX-B: 2"}]}, {"headers": [{"k": "X A", "v": "1"}]}, {"headers": [{"k": "Host", "v": "x"}]}, {"headers": [{"k": "Authorization", "v": "x"}]}, {"body": "x" * 70_000}):
            with self.assertRaises(ValueError, msg=change):
                orbit.clean({**self.ok, **change})

    def run_one(self, gate, b):
        a = orbit.App(gate, tempfile.mkdtemp())
        a.keep_client({"name": "Orbit Pay", "id": "C1", "secret": "very-secret"})
        r = a.runs[a.start(b)["run"]]
        end = time.time() + 10
        while not r["done"] and time.time() < end:
            time.sleep(0.02)
        return a, r

    def test_the_new_token_is_attached_and_the_secret_is_never_told(self):
        token = jwt(client_id="C1", scope="payments:write", exp=time.time() + 3600)
        gate = Gate((200, {"access_token": token, "scope": "payments:write", "expires_in": 3600}), (401, {"code": "900901"}))
        _, r = self.run_one(gate, {"ask": {"id": "C1", "secret": "very-secret"}, "send": {**self.ok, "token": "$new"}})
        self.assertEqual(gate.seen[1][2]["Authorization"], "Bearer " + token)
        self.assertEqual([e["kind"] for e in r["events"]], ["ask", "token", "send", "answer"])
        self.assertNotIn("very-secret", json.dumps(r))
        self.assertNotIn(token, json.dumps(r))

    def test_no_token_means_nothing_is_sent(self):
        gate = Gate((401, {"error": "invalid_client"}))
        _, r = self.run_one(gate, {"ask": {"id": "C1", "secret": "wrong"}, "send": {**self.ok, "token": "$new"}})
        self.assertEqual((len(gate.seen), r["events"][-1]["kind"], r["events"][-1]["error"]), (1, "no-token", "invalid_client"))

    def test_a_restart_remembers(self):
        a, _ = self.run_one(Gate((404, {})), {"send": {**self.ok, "method": "GET"}})
        self.assertEqual(orbit.App(Gate(), os.path.dirname(a.file)).state()["clients"][0]["id"], "C1")


class StoryTest(unittest.TestCase):
    token = {"known": True, "looks_real": True, "ended": False, "cancelled": False, "client": "Orbit Pay", "cid": "C1", "scope": "payments:write", "ends": 1}

    def run_(self, *events, txn=None, done=True):
        sent = {"method": "POST", "path": "/payments/v1/", "auth": "bearer", "headers": [["Idempotency-Key", "x"]], "body": "{}"}
        return {"id": "R1", "at": 0, "events": [{"at": i, "kind": "send", "method": "POST", "renewed": False, "attached": True, "text": "POST /"} if e == "send" else e for i, e in enumerate(events)], "done": done, "txn": txn, "sent": sent}

    def answer(self, status, code="", problem="", **kw):
        return {"at": 5, "kind": "answer", "method": "POST", "status": status, "code": code, "problem": problem, "detail": "", "replay": False, "token": {**self.token, **kw}, "text": "{}"}

    def test_which_check_failed(self):
        for a, stop in ((self.answer(401, "900902"), -1), (self.answer(401, "900901", known=False), 0), (self.answer(401, "900901", ended=True), 1), (self.answer(401, "900901", cancelled=True), 2), (self.answer(401, "900907"), 3),
                        (self.answer(403, "900910"), 4), (self.answer(429, "900804"), 5), (self.answer(400, "400"), 6), (self.answer(422, problem="invalid-amount"), 7)):
            self.assertEqual(story.tell(self.run_("send", a))["stop"], stop, a)

    def test_a_missing_app_never_breaks_the_path(self):
        r = self.run_("send", self.answer(202), txn="T")
        self.assertEqual(story.tell(r)["steps"][-1][3], "Orbit Pay gets a tracking number")
        self.assertEqual(story.tell(r)["fin"]["t"], "PENDING")

    def test_an_ended_bank_token(self):
        j = lambda at, entry, **ev: {"k": "journal", "at": at, "entry": entry, "from": "", "to": "", "evidence": ev}
        m = {"mx_txn_id": "T", "op_payment_ref": "P", "amount": "1", "currency": "IQD", "creditor": KARIM, "state": "COMPLETED", "ngb_ref": "N", "e2e_id": "MXET",
             "events": [j(1, "ACCEPTED"), j(2, "ATTEMPT_STARTED"), {"k": "bank-auth", "at": 3, "result": "REUSED"}, {"k": "bank-answer", "at": 4, "http": "401"}, {"k": "bank-auth", "at": 5, "result": "NEW"},
                        {"k": "bank-answer", "at": 6, "http": "200"}, j(7, "OUTCOME_COMPLETED")]}
        titles = [s[3] for s in story.tell(self.run_("send", self.answer(202), txn="T"), m, name="Eastbridge Bank")["steps"]]
        self.assertIn("MXIP sends the transfer with an old bank token", titles)
        self.assertEqual(titles[-5:], ["MXIP signs in to Eastbridge Bank", "The bank returns a bank token", "MXIP sends the transfer, bank token attached", "The bank answers with a receipt", "The ledger records the result"])

    def test_soap_is_shown_tidily(self):
        self.assertEqual(story.tidy(soap("GetTransferStatus")), "<n:GetTransferStatusRequest>\n  <n:EndToEndId>MXE1</n:EndToEndId>\n</n:GetTransferStatusRequest>")


class RecordsTest(unittest.TestCase):
    def test_the_integrators_log_line(self):
        e = records.parse_log_line("[2026-12-28 01:02:03,456]  INFO {LogMediator} - {inboundendpoint:NgbDispatchInbound} event = bank-auth, mx_txn_id = 01AB, bank = EBB, result = REUSED")
        self.assertEqual((e["event"], e["bank"], e["result"], e["at"] % 1000), ("bank-auth", "EBB", "REUSED", 456))


class ImagesTest(unittest.TestCase):
    """mxip/images.sh with stand-ins for docker, make and mvn: when are the platform's images built again?"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.script = self.root / "demo/three-apps/mxip/images.sh"
        for d in ("demo/three-apps/mxip", "integration", "services", "bin"):
            (self.root / d).mkdir(parents=True)
        shutil.copy(pathlib.Path(__file__).resolve().parents[1] / "mxip/images.sh", self.script)
        self.source = self.root / "integration/Seq.xml"
        self.source.write_text("one")
        self.ids, self.builds = self.root / "ids", self.root / "builds"
        self.tool("docker", f'[ -f "{self.ids}" ] && cat "{self.ids}"')
        self.tool("make", f'echo x >> "{self.builds}"; echo "built $(wc -l < "{self.builds}")" > "{self.ids}"; '
                          f'mkdir -p "{self.root}/integration/target"; date > "{self.root}/integration/target/out"')
        self.tool("mvn", "true")

    def tool(self, name, body):
        f = self.root / "bin" / name
        f.write_text(f"#!/bin/sh\n{body}\n")
        f.chmod(0o755)

    def start(self):
        subprocess.run([str(self.script)], check=True, capture_output=True,
                       env={**os.environ, "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"})
        return len(self.builds.read_text().split()) if self.builds.exists() else 0

    def test_built_once_and_not_again(self):
        self.assertEqual([self.start(), self.start()], [1, 1])

    def test_images_of_an_older_demo_are_not_used(self):
        self.ids.write_text("an old integrator")
        self.assertEqual(self.start(), 1)

    def test_built_again_after_the_sources_or_the_images_change(self):
        self.start()
        self.source.write_text("two")
        self.assertEqual(self.start(), 2)
        self.ids.write_text("built on another branch")
        self.assertEqual(self.start(), 3)


class CasesTest(unittest.TestCase):
    def test_the_list_on_the_page_is_the_list_of_cases(self):
        page = (ROOT / "screen/web/index.html").read_text(encoding="utf-8")
        for c in cases.CASES:
            self.assertIn(f'<option value="{c["id"]}">{c["name"]}</option>', page)
        self.assertEqual(len(cases.BY_ID), len(cases.CASES))


if __name__ == "__main__":
    unittest.main()
