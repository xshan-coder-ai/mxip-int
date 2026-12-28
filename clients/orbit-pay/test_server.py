"""Orbit Pay's own tests: no network, no Docker. python3 -m unittest discover -s clients/orbit-pay -p 'test_*.py'"""
import hashlib
import hmac
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

import server

KEY, SECRET, PASSWORD = "ab" * 32, "the-client-secret-value", "correct horse battery"
ORIGIN = "http://localhost:8096"
TXN = "01KDJ8C1D44FEXAMP1E0000001"
BODY = json.dumps({"op_payment_ref": "PAY-1", "amount": "250000", "currency": "IQD", "creditor": {"ngb_account": "NGB0012345678"}, "purpose": "TRANSFER"})
K1, K2 = "0f7fc48f-ca2d-4772-9c1e-5b8d0e6a3f21", "77b1c0de-91aa-4c1f-8f02-3d5a7e9b1c44"


def env(folder, **more):
    return {"GATEWAY_URL": "https://gw.example:8243", "TOKEN_URL": "https://gw.example:9443/oauth2/token", "CLIENT_ID": "the-client-id", "CLIENT_SECRET": SECRET,
            "WEBHOOK_KEYS": KEY, "APP_PASSWORD": PASSWORD, "PUBLIC_URL": ORIGIN, "DATA_DIR": folder, **more}


class FakeGate:
    """MXIP as Orbit Pay sees it. answers: what the next payment requests get; None means no answer."""

    def __init__(self):
        self.calls, self.answers, self.n, self.revoked, self.on_post, self.fee = [], [], 0, set(), None, None

    def call(self, method, url, headers, body=None, timeout=25):
        path = urllib.parse.urlsplit(url).path
        self.calls.append((method, path, dict(headers), body))
        if path == "/oauth2/token":
            self.n += 1
            form = urllib.parse.parse_qs(body.decode())
            return 200, {}, json.dumps({"access_token": f"real-token-number-{self.n}-abcdefghijklmnop", "expires_in": 3600, "scope": form.get("scope", ["default"])[0]})
        if path == "/oauth2/revoke":
            self.revoked.add(urllib.parse.parse_qs(body.decode())["token"][0])
            return 200, {}, ""
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        if not token or token in self.revoked:
            return 401, {}, '{"code":"900901","message":"Invalid Credentials"}'
        if path.startswith("/permits/"):
            return self.fee
        if method == "GET":
            return (404, {}, "{}") if path.endswith(server.NOBODY) else (200, {}, json.dumps({"mx_txn_id": path.rsplit("/", 1)[-1], "status": "COMPLETED", "ngb_ref": "NGB-1"}))
        if self.on_post:
            self.on_post()
        a = self.answers.pop(0) if self.answers else (202, {}, json.dumps({"mx_txn_id": TXN, "op_payment_ref": "PAY-1", "status": "PENDING"}))
        if a is None:
            raise server.Unreachable("timeout")
        return a

    def posts(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].startswith("/payments/")]


def signed(seq=1, status="COMPLETED", event="evt-1", txn=TXN, ref="PAY-1", key=KEY, ts=None, **more):
    raw = json.dumps({"event_id": event, "sequence": seq, "mx_txn_id": txn, "op_payment_ref": ref, "status": status, "ngb_ref": "NGB-1", **more}).encode()
    ts = str(int(ts or time.time()))
    return {"X-MX-Timestamp": ts, "X-MX-Event-Id": event, "X-MX-Signature": "v1=" + hmac.new(bytes.fromhex(key), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()}, raw


class Base(unittest.TestCase):
    more = {}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.settings = server.Settings(env(self.dir.name, **self.more))
        self.assertEqual([], self.settings.problems)
        self.gate = FakeGate()
        self.app = self.start()

    def start(self):
        app = server.App(self.settings, self.gate)
        self.addCleanup(app.store.db.close)
        return app

    def wait(self, rid):
        end = time.time() + 5
        while rid in self.app.sending and time.time() < end:
            time.sleep(0.005)
        return self.run_of(rid)

    def pay(self, body=BODY, key=K1, **kw):
        return self.wait(self.app.pay({"body": body, "key": key, **kw})["run"])

    def run_of(self, rid):
        return next(r for r in self.app.state()["runs"] if r["id"] == rid)


class Paying(Base):
    def test_saved_with_its_key_before_the_first_byte_is_sent(self):
        seen = []
        self.gate.on_post = lambda: seen.append(self.app.store.one("SELECT key, body, status FROM run"))
        self.pay()
        self.assertEqual([{"key": K1, "body": BODY, "status": "NEW"}], seen)

    def test_sent_exactly_as_written(self):
        odd = '{ "op_payment_ref":"PAY-1",\n "amount" : 5 }'
        self.pay(odd)
        self.assertEqual(odd.encode(), self.gate.posts()[0][3])

    def test_no_answer_and_503_keep_the_key_and_one_run(self):
        self.gate.answers = [None, (503, {}, '{"type":"https://x/ledger-unavailable"}')]
        r = self.pay()
        self.assertEqual("NEW", r["status"])
        self.wait(self.app.again(r["id"])["run"])
        self.assertEqual("NEW", self.run_of(r["id"])["status"])
        r = self.pay()                                        # pressing Pay again is the same payment too
        self.assertEqual("PENDING", r["status"])
        self.assertEqual({K1}, {c[2]["Idempotency-Key"] for c in self.gate.posts()})
        self.assertEqual({BODY.encode()}, {c[3] for c in self.gate.posts()})
        self.assertEqual(1, len(self.app.state()["runs"]))

    def test_a_refusal_at_the_door_does_not_settle_an_earlier_unanswered_try(self):
        self.gate.answers = [None, (401, {}, '{"code":"900901"}')]
        r = self.pay()
        r = self.wait(self.app.again(r["id"])["run"])
        self.assertEqual("NEW", r["status"])                  # it may have arrived the first time
        self.assertTrue(r["events"][-1]["open"])
        self.assertEqual("PENDING", self.wait(self.app.again(r["id"])["run"])["status"])

    def test_422_settles_it(self):
        self.gate.answers = [None, (422, {}, '{"type":"https://x/invalid-amount"}')]
        r = self.pay()
        self.assertEqual("REFUSED", self.wait(self.app.again(r["id"])["run"])["status"])

    def test_survives_a_restart(self):
        self.gate.answers = [None]
        r = self.pay()
        app = self.start()
        self.assertEqual(r["id"], app.state()["runs"][0]["id"])
        self.app = app
        self.assertEqual("PENDING", self.wait(app.again(r["id"])["run"])["status"])
        self.assertEqual(K1, self.gate.posts()[-1][2]["Idempotency-Key"])

    def test_pressed_while_on_its_way(self):
        hold = threading.Event()
        self.gate.on_post = lambda: hold.wait(5)
        rid = self.app.pay({"body": BODY, "key": K1})["run"]
        with self.assertRaises(server.Problem) as e:
            self.app.pay({"body": BODY, "key": K1})
        self.assertEqual(409, e.exception.status)
        hold.set()
        self.wait(rid)
        self.assertEqual(1, len(self.gate.posts()))

    def test_twice(self):
        ok = (202, {}, json.dumps({"mx_txn_id": TXN, "status": "PENDING"}))
        self.gate.answers = [ok, (202, {"x-mx-replay": "true"}, ok[2])]
        r = self.pay(case="twice")
        self.assertEqual(["sent", "accepted", "sent", "replay"], [e["kind"] for e in r["events"]])
        self.assertEqual("PENDING", r["status"])

    def test_reuse_takes_the_last_key(self):
        with self.assertRaises(server.Problem):
            self.app.pay({"body": BODY, "key": K1, "case": "reuse"})
        self.pay()
        self.gate.answers = [(422, {}, '{"type":"https://x/idempotency-key-reused"}')]
        r = self.pay(BODY.replace("PAY-1", "PAY-2"), K2, case="reuse")
        self.assertEqual(("REFUSED", K1), (r["status"], self.gate.posts()[-1][2]["Idempotency-Key"]))
        self.assertEqual("idempotency-key-reused", r["events"][-1]["reason"])

    def test_draft_references_never_repeat(self):
        a = [self.app.draft() for _ in range(3)]
        b = self.start().draft()
        self.assertEqual(4, len({x["ref"] for x in [*a, b]}))
        self.assertTrue(all(server.UUID.fullmatch(x["key"]) for x in a))

    def test_asking_repairs_a_lost_webhook(self):
        r = self.pay()
        self.assertIn("COMPLETED", self.app.ask(r["id"])["raw"])
        self.assertEqual(("COMPLETED", "NGB-1"), tuple(self.run_of(r["id"])[k] for k in ("status", "receipt")))

    def test_permit_fee(self):
        self.gate.fee = (200, {}, json.dumps({"quote_id": TXN, "permit_id": "BLD-1", "amount": "25000", "currency": "IQD", "expires_at": "2030-01-01T00:00:00Z"}))
        q = self.app.quote("BLD-1")
        self.assertEqual(("25000", "NGB0012345678"), (q["amount"], q["account"]))
        fee = json.dumps({**json.loads(BODY), "purpose": "PERMIT_FEE", "quote_id": TXN})
        self.assertEqual(("Civic Permits Registry", "Karim Hassan"), (self.pay(fee)["to"], self.pay(BODY.replace("PAY-1", "PAY-2"), K2)["to"]))
        self.gate.fee = (409, {}, "{}")
        with self.assertRaises(server.Problem):
            self.app.quote("BLD-1")
        n = len(self.gate.calls)
        for bad in ("", "../payments", "a b c d", "x" * 65):
            with self.assertRaises(server.Problem):
                self.app.quote(bad)
        self.assertEqual(n, len(self.gate.calls))


class Tokens(Base):
    def test_cancelled_token_is_refused_until_a_new_one(self):
        r = self.pay(case="cancelled")
        self.assertEqual(("REFUSED", 401), (r["status"], r["events"][-1]["status"]))
        self.assertEqual("cancelled", self.app.state()["token"]["state"])
        self.app.new_token()
        self.assertEqual("PENDING", self.pay(key=K2)["status"])

    def test_renews_a_token_that_ran_out(self):
        self.pay()
        self.app.token["ends"] = time.time() - 1
        self.assertEqual("ended", self.app.state()["token"]["state"])
        self.pay(BODY.replace("PAY-1", "PAY-2"), K2)
        self.assertEqual(2, self.gate.n)

    def test_typed_and_removed(self):
        self.app.use_typed("let-me-in")
        self.pay()
        self.assertEqual("Bearer let-me-in", self.gate.posts()[0][2]["Authorization"])
        self.app.use_typed("")
        self.pay(key=K2)
        self.assertNotIn("Authorization", self.gate.posts()[1][2])
        for bad in ("a b", "a\r\nX: y", "é"):
            with self.assertRaises(server.Problem):
                self.app.use_typed(bad)

    def test_permissions_hidden_where_mxip_does_not_check_them(self):
        with self.assertRaises(server.Problem):
            self.app.pay({"body": BODY, "key": K1, "case": "read"})
        self.pay()
        self.assertNotIn(b"scope", self.gate.calls[0][3])


class Permissions(Base):
    more = {"SCOPES": "payments:write payments:read permits:read"}

    def test_read_only_token_for_one_payment(self):
        self.pay(case="read")
        self.assertIn(b"scope=payments%3Aread", self.gate.calls[0][3])
        self.assertNotIn(b"write", self.gate.calls[0][3])
        self.assertEqual("none", self.app.state()["token"]["state"])      # our own token is untouched
        self.app.new_token(["payments:read"])
        self.assertEqual(["payments:read"], self.app.state()["token"]["scopes"])
        with self.assertRaises(server.Problem):
            self.app.new_token(["everything"])


class News(Base):
    def test_genuine_news_settles_the_payment(self):
        r = self.pay()
        self.assertTrue(self.app.webhook(*signed()))
        self.assertEqual("COMPLETED", self.run_of(r["id"])["status"])

    def test_bad_stale_and_odd_news_change_nothing(self):
        r = self.pay()
        h, raw = signed()
        for headers, body in (signed(key="cd" * 32), signed(ts=time.time() - 3600), (h, raw + b" "), ({}, raw), ({**h, "X-MX-Signature": "v1=é"}, raw),
                              signed(status="PAID"), signed(seq="1"), signed(txn="x")):
            self.assertFalse(self.app.webhook(headers, body))
        self.assertEqual(("PENDING", []), (self.run_of(r["id"])["status"], self.app.state()["news"]))

    def test_repeated_and_older_news_change_nothing(self):
        r = self.pay()
        self.app.webhook(*signed(seq=2, status="REVERSED", event="evt-2"))
        self.assertTrue(self.app.webhook(*signed(seq=1, status="COMPLETED", event="evt-1")))
        self.assertTrue(self.app.webhook(*signed(seq=2, status="REVERSED", event="evt-2")))
        r = self.run_of(r["id"])
        self.assertEqual(("REVERSED", 1), (r["status"], sum(e["kind"] == "final" for e in r["events"])))

    def test_news_faster_than_the_answer(self):
        self.gate.on_post = lambda: self.app.webhook(*signed())
        r = self.pay()
        self.assertEqual(("COMPLETED", TXN), (r["status"], r["txn"]))

    def test_news_settles_a_payment_whose_answer_was_lost(self):
        self.gate.answers = [None]
        r = self.pay()
        self.app.webhook(*signed())
        self.assertEqual("COMPLETED", self.run_of(r["id"])["status"])
        with self.assertRaises(server.Problem):
            self.app.again(r["id"])

    def test_news_about_an_unknown_payment_is_accepted_once(self):
        self.assertTrue(self.app.webhook(*signed()))

    def test_the_check_is_mxips_own_file(self):
        mock = os.path.join(server.HERE, "..", "..", "mocks", "orbitpay", "orbitpay_mock.py")
        self.assertEqual(os.path.realpath(mock), os.path.realpath(self.app.verify.__code__.co_filename))
        self.assertNotEqual(KEY, os.environ.get("WEBHOOK_KEYS"))


class Web(Base):
    def setUp(self):
        super().setUp()
        server.Handler.app = self.app
        server.Handler.sessions.clear()
        server.Handler.tries.clear()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def http(self, method, path, body=None, origin=ORIGIN, cookie=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        h = {**({"Origin": origin} if origin and method == "POST" else {}), **({"Cookie": cookie} if cookie else {}), **(headers or {})}
        c.request(method, path, body if isinstance(body, (bytes, type(None))) else json.dumps(body), h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read().decode("utf-8", "replace")
        c.close()
        return out

    def sign_in(self):
        status, h, _ = self.http("POST", "/api/sign-in", {"password": PASSWORD})
        self.assertEqual(200, status)
        self.assertIn("HttpOnly; SameSite=Strict", h["Set-Cookie"])
        return h["Set-Cookie"].split(";")[0]

    def test_nothing_works_without_signing_in(self):
        self.assertEqual(401, self.http("GET", "/api/state")[0])
        for path in ("draft", "pay", "again", "ask", "quote", "token", "token/typed", "sign-out"):
            self.assertEqual(401, self.http("POST", "/api/" + path, {})[0], path)
        self.assertEqual(401, self.http("GET", "/api/state", cookie="orbit_session=" + "a" * 43)[0])
        self.assertEqual([], self.gate.calls)

    def test_other_origins_are_refused(self):
        cookie = self.sign_in()
        for origin in (None, "https://evil.example", "null", ORIGIN + ".evil.example"):
            self.assertEqual(403, self.http("POST", "/api/draft", {}, origin=origin, cookie=cookie)[0])
        self.assertEqual(200, self.http("POST", "/api/draft", {}, cookie=cookie)[0])

    def test_guessing_is_slowed_down(self):
        got = [self.http("POST", "/api/sign-in", {"password": "guess"})[0] for _ in range(11)]
        self.assertEqual([401] * 10 + [429], got)

    def test_sign_out_ends_the_session(self):
        cookie = self.sign_in()
        self.assertEqual(200, self.http("POST", "/api/sign-out", {}, cookie=cookie)[0])
        self.assertEqual(401, self.http("GET", "/api/state", cookie=cookie)[0])

    def test_no_secret_reaches_the_browser(self):
        cookie = self.sign_in()
        rid = json.loads(self.http("POST", "/api/pay", {"body": BODY, "key": K1}, cookie=cookie)[2])["run"]
        self.wait(rid)
        self.app.webhook(*signed())
        seen = self.http("GET", "/api/state", cookie=cookie)[2] + self.http("POST", "/api/ask", {"run": rid}, cookie=cookie)[2]
        for name in ("/", "/app.js", "/style.css"):
            status, h, text = self.http("GET", name)
            self.assertEqual(200, status)
            self.assertIn("default-src 'self'", h["Content-Security-Policy"])
            seen += text
        for secret in (SECRET, KEY, PASSWORD, self.app.token["value"], server.base64.b64encode(f"the-client-id:{SECRET}".encode()).decode()):
            self.assertNotIn(secret, seen)
        self.assertIn("real-token…mnop", seen)

    def test_webhook_needs_no_sign_in_only_a_genuine_signature(self):
        self.pay()
        h, raw = signed()
        self.assertEqual(401, self.http("POST", "/orbit-pay/webhooks", raw, origin=None)[0])
        chunked = b"%x\r\n" % len(raw) + raw + b"\r\n0\r\n\r\n"                      # as WSO2 MI sends it
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        c.putrequest("POST", "/orbit-pay/webhooks")
        for k, v in {**h, "Transfer-Encoding": "chunked"}.items():
            c.putheader(k, v)
        c.endheaders(chunked)
        self.assertEqual(200, c.getresponse().status)
        c.close()
        self.assertEqual("COMPLETED", self.app.state()["runs"][0]["status"])

    def test_files_and_receipts(self):
        for path in ("/server.py", "/../server.py", "/web/app.js", "/.env", "/__admin/webhooks"):
            self.assertEqual(404, self.http("GET", path)[0])
        self.settings.receipts = True
        self.app.webhook(*signed())
        a = json.loads(self.http("GET", "/__admin/webhooks")[2])["attempts"][0]
        self.assertEqual((200, True, "evt-1", 1, "COMPLETED", True), tuple(a[k] for k in ("status", "signature_ok", "event_id", "sequence", "payment_status", "body_event_id_matches_header")))

    def test_too_long(self):
        self.assertEqual(413, self.http("POST", "/api/pay", b"", headers={"Content-Length": "9999999"})[0])


class Start(unittest.TestCase):
    def test_names_every_missing_setting_and_stops(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(server.HERE, "server.py")], env={"PATH": os.environ["PATH"]}, capture_output=True, text=True, timeout=30)
        self.assertEqual(2, r.returncode)
        for name in ("GATEWAY_URL", "TOKEN_URL", "CLIENT_ID", "CLIENT_SECRET", "WEBHOOK_KEYS", "APP_PASSWORD", "PUBLIC_URL"):
            self.assertIn(name + " is not set", r.stderr)

    def test_refuses_unsafe_settings(self):
        for more in ({"PUBLIC_URL": "http://pay.example"}, {"PUBLIC_URL": "https://pay.example/app"}, {"GATEWAY_URL": "http://gw"}, {"APP_PASSWORD": "short"},
                     {"WEBHOOK_KEYS": "nothex"}, {"CLIENT_CERT": "/a.pem"}, {"CLIENT_SECRET_FILE": "/no/such/file"}):
            with self.subTest(more):
                self.assertEqual(1, len(server.Settings(env("/tmp", **more)).problems))
        self.assertEqual([], server.Settings(env("/tmp", PUBLIC_URL="https://pay.example")).problems)

    def test_secret_from_a_file(self):
        with tempfile.NamedTemporaryFile("w") as f:
            f.write("from-a-file\n")
            f.flush()
            e = env("/tmp", CLIENT_SECRET_FILE=f.name)
            del e["CLIENT_SECRET"]
            self.assertEqual("from-a-file", server.Settings(e).client_secret)


class Certificates(unittest.TestCase):
    """The gateway's certificate is always checked, also when TLS_NAME says which name to expect."""

    def test_name_and_issuer(self):
        import ssl
        with tempfile.TemporaryDirectory() as d:
            for n in ("a", "b"):
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                                "-keyout", f"{d}/{n}.key", "-out", f"{d}/{n}.pem"], check=True, capture_output=True)

            class Hello(server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()

                def log_message(self, *a):
                    pass
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), Hello)
            httpd.handle_error = lambda *a: None
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(f"{d}/a.pem", f"{d}/a.key")
            httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                def get(**more):
                    return server.Gateway(server.Settings(env(d, **more))).call("GET", f"https://127.0.0.1:{httpd.server_port}/", {}, timeout=5)[0]
                self.assertEqual(200, get(CA_CERT=f"{d}/a.pem", TLS_NAME="localhost"))
                for more in ({"CA_CERT": f"{d}/a.pem"}, {"CA_CERT": f"{d}/b.pem", "TLS_NAME": "localhost"}, {"CA_CERT": f"{d}/a.pem", "TLS_NAME": "other"}, {"TLS_NAME": "localhost"}):
                    with self.subTest(more), self.assertRaises(server.Unreachable):
                        get(**more)
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
