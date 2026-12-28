"""python3 -m unittest discover -s banks/northgate"""
import base64, http.client, json, os, re, ssl, subprocess, sys, tempfile, threading, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import server  # noqa: E402

SECRET, PASSWORD, ORIGIN = "a-test-secret-for-mxip-0001", "a-test-password", "http://localhost:8097"
OPEN, CLOSED, TOKEN, PAY = "NGB0012345678", "NGB0034567890", "/oauth2/token", "/CoreBank/TransferService"


def settings(**more):
    return server.Settings({"PARTNER_SECRET": SECRET, "STAFF_PASSWORD": PASSWORD, "PUBLIC_URL": ORIGIN, "BEHIND_PROXY": "yes",
                            "PARTNER_PORT": "0", "STAFF_PORT": "0", **more})


def envelope(e2e, to=OPEN, amount="250000", kind="SubmitTransferRequest", currency="IQD"):
    body = (f"<n:DebtorAccount>NGB0099999999</n:DebtorAccount><n:CreditorAccount>{to}</n:CreditorAccount>"
            f'<n:Amount currency="{currency}">{amount}</n:Amount>') if kind.startswith("Submit") else ""
    return (f'<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:n="urn:example:ngb:corebank:v1"><e:Body>'
            f"<n:{kind}><n:EndToEndId>{e2e}</n:EndToEndId>{body}</n:{kind}></e:Body></e:Envelope>")


class Running(unittest.TestCase):
    env, tls = {}, False

    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.dir, ctx = d.name, None
        if self.tls:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=bank", "-addext",
                            "subjectAltName=DNS:localhost", "-keyout", d.name + "/k", "-out", d.name + "/c"], check=True, capture_output=True)
            ctx = settings(TLS_CERT=d.name + "/c", TLS_KEY=d.name + "/k").tls()
        self.s = settings(DATA_DIR=d.name, **self.env)
        self.assertEqual(self.s.problems, [])
        self.app, self.partner, self.staff = server.build(self.s, ctx, "127.0.0.1")
        for x in (self.partner, self.staff):
            threading.Thread(target=x.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
            self.addCleanup(x.server_close); self.addCleanup(x.shutdown)
        self.addCleanup(self.app.bank.db.close)
        self.cookie = None

    def call(self, door, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", door.server_address[1], timeout=20)
        try:
            c.request(method, path, body, headers or {}, encode_chunked="Transfer-Encoding" in (headers or {}))
            r = c.getresponse()
            return r.status, r.read().decode("utf-8", "replace"), dict(r.getheaders())
        finally:
            c.close()

    # MXIP
    def token(self, secret=SECRET):
        s, b, _ = self.call(self.partner, "POST", TOKEN, "grant_type=client_credentials&scope=transfers:create",
                            {"Authorization": "Basic " + base64.b64encode(f"mxip-middleware:{secret}".encode()).decode(),
                             "Content-Type": "application/x-www-form-urlencoded"})
        return json.loads(b)["access_token"] if s == 200 else s

    def pay(self, token, e2e="e-1", **k):
        return self.call(self.partner, "POST", PAY, envelope(e2e, **k), {"Authorization": f"Bearer {token}"} if token else {})[:2]

    # staff
    def staff_post(self, path, body=None, origin=ORIGIN):
        h = {"Origin": origin, "Content-Type": "application/json", **({"Cookie": self.cookie} if self.cookie else {})}
        s, b, hs = self.call(self.staff, "POST", "/api/" + path, json.dumps(body or {}), h)
        if path == "sign-in" and s == 200:
            self.set_cookie = hs["Set-Cookie"]; self.cookie = self.set_cookie.split(";")[0]
        return s, json.loads(b)

    def state(self):
        s, b, _ = self.call(self.staff, "GET", "/api/state", headers={"Cookie": self.cookie or ""})
        return s, json.loads(b)

    def sign_in(self):
        self.assertEqual(self.staff_post("sign-in", {"password": PASSWORD})[0], 200)


class MxipsEntrance(Running):
    def test_a_payment_moves_money_once_and_the_books_balance(self):
        t = self.token()
        first, again = self.pay(t), self.pay(t)
        self.assertEqual(first[0], 200)
        self.assertEqual(re.search("NgbRef>([^<]+)", first[1])[1], re.search("NgbRef>([^<]+)", again[1])[1])
        self.sign_in(); st = self.state()[1]
        self.assertEqual([x["result"] for x in st["transfers"]], ["ALREADY_DONE", "POSTED"])
        self.assertTrue(st["balanced"])

    def test_refusals_move_nothing(self):
        t = self.token(); self.sign_in(); before = self.state()[1]["accounts"]
        for e2e, k, why in (("a", {"to": CLOSED}, "AccountClosed"), ("b", {"to": "NGB0000000000"}, "InvalidCreditorAccount"),
                            ("c", {"amount": "999999999"}, "AmountLimitExceeded")):
            self.assertIn(why, self.pay(t, e2e, **k)[1])
        self.assertEqual(self.state()[1]["accounts"], before)

    def test_no_token_no_answer_and_no_trace(self):
        for t in (None, "made-up"):
            self.assertEqual(self.pay(t)[0], 401)
        self.sign_in(); self.assertEqual(self.state()[1]["transfers"], [])

    def test_only_two_functions_are_here(self):
        for p in ("/", "/health", "/api/state", "/api/sign-in", "/app.js", "/_admin/calls", TOKEN, PAY):
            self.assertEqual(self.call(self.partner, "GET", p)[0], 404, p)
        for p in ("/", "/api/sign-in", "/api/new-secret", "/api/mode"):
            self.assertEqual(self.call(self.partner, "POST", p, "{}", {"Origin": ORIGIN})[0], 404, p)

    def test_the_staff_door_takes_no_payments(self):
        self.assertIn(self.call(self.staff, "POST", PAY, envelope("x"), {"Authorization": f"Bearer {self.token()}"})[0], (401, 403, 404))
        self.sign_in(); self.assertEqual(self.state()[1]["transfers"], [])

    def test_chunked_bodies_as_mi_sends_them(self):
        s, b, _ = self.call(self.partner, "POST", PAY, iter([envelope("ch")[:90].encode(), envelope("ch")[90:].encode()]),
                            {"Authorization": f"Bearer {self.token()}", "Transfer-Encoding": "chunked"})
        self.assertEqual(s, 200); self.assertIn("NgbRef", b)

    def test_too_much_and_nonsense(self):
        self.assertEqual(self.call(self.partner, "POST", PAY, "x" * 30000)[0], 413)
        self.assertEqual(self.call(self.partner, "POST", PAY, None, {"Content-Length": "-4"})[0], 413)

    def test_the_knocking_list_stays_short(self):
        for _ in range(3): self.token("wrong")
        self.app.bank.db.executemany("INSERT INTO sign_in SELECT max(id)+?, 1, 'x', 'y' FROM sign_in", [(i,) for i in range(1, 700)])
        self.token("wrong")
        self.assertLessEqual(self.app.bank._rows("SELECT count(*) c FROM sign_in")[0]["c"], 501)


class Staff(Running):
    env = {"DEMO_CONTROLS": "on"}

    def test_nothing_without_the_password(self):
        self.assertEqual(self.state()[0], 401)
        for p in ("partner", "may-pay", "end-token", "new-secret", "account", "mode", "sign-out"):
            self.assertEqual(self.staff_post(p, {"on": False, "id": OPEN, "mode": "late"})[0], 401, p)
        self.assertEqual(self.staff_post("sign-in", {"password": "no"})[0], 401)
        self.assertIsInstance(self.token(), str)

    def test_only_from_our_own_page(self):
        self.assertEqual(self.staff_post("sign-in", {"password": PASSWORD}, "https://evil.example")[0], 403)
        self.sign_in(); self.assertEqual(self.staff_post("partner", {"on": False}, "https://evil.example")[0], 403)
        for part in ("HttpOnly", "SameSite=Strict"): self.assertIn(part, self.set_cookie)

    def test_ten_tries_a_minute(self):
        got = [self.staff_post("sign-in", {"password": "no"})[0] for _ in range(11)]
        self.assertEqual(got, [401] * 10 + [429]); self.assertEqual(self.staff_post("sign-in", {"password": PASSWORD})[0], 429)

    def test_sign_out_ends_it(self):
        self.sign_in(); self.staff_post("sign-out"); self.assertEqual(self.state()[0], 401)

    def test_suspending_shuts_mxip_out_at_once(self):
        t = self.token(); self.sign_in(); self.staff_post("partner", {"on": False})
        self.assertEqual(self.pay(t)[0], 401); self.assertIsInstance(self.token(), int)
        self.staff_post("partner", {"on": True}); self.assertEqual(self.pay(self.token())[0], 200)

    def test_a_new_secret_is_shown_once(self):
        t = self.token(); self.sign_in(); s, b = self.staff_post("new-secret")
        self.assertGreaterEqual(len(b["secret"]), 24); self.assertEqual(self.pay(t)[0], 401)
        self.assertIsInstance(self.token(), int); self.assertIsInstance(self.token(b["secret"]), str)
        with open(os.path.join(self.dir, "northgate.db"), "rb") as f: raw = json.dumps(self.state()[1]) + f.read().decode("latin-1")
        for x in (b["secret"], SECRET): self.assertNotIn(x, raw)

    def test_a_restart_keeps_the_new_secret_and_the_books(self):
        self.pay(self.token()); self.sign_in(); new = self.staff_post("new-secret")[1]["secret"]
        self.app = server.Northgate(self.s); self.addCleanup(self.app.bank.db.close)
        auth = lambda x: "Basic " + base64.b64encode(f"mxip-middleware:{x}".encode()).decode()
        form = "grant_type=client_credentials&scope=transfers:create"
        self.assertEqual(self.app.token(auth(new), form)[0], 200); self.assertNotEqual(self.app.token(auth(SECRET), form)[0], 200)
        self.assertEqual(len(self.app.state()["transfers"]), 1)

    def test_accounts_and_rights(self):
        self.sign_in(); t = self.token(); self.staff_post("account", {"id": OPEN, "on": False})
        self.assertIn("AccountClosed", self.pay(t, "a")[1]); self.staff_post("account", {"id": OPEN, "on": True})
        self.staff_post("may-pay", {"on": False}); self.assertIn("TransferNotPermitted", self.pay(t, "b")[1])
        for p, b in (("account", {"id": "x", "on": True}), ("account", {}), ("partner", {"on": "yes"}), ("mode", {"mode": "x"})):
            self.assertEqual(self.staff_post(p, b)[0], 422, p)

    def test_a_closed_bank_takes_nothing_and_says_so(self):
        t = self.token(); self.sign_in(); self.staff_post("mode", {"mode": "closed"})
        self.assertEqual((self.token(), self.pay(t)[0]), (503, 401)); self.assertEqual(self.state()[1]["mode"], "closed")
        self.staff_post("mode", {"mode": "ok"}); self.assertEqual(self.pay(self.token())[0], 200)

    def test_a_lost_answer_still_moves_the_money(self):
        server.MODES["late"], keep = 1, server.MODES["late"]; self.addCleanup(server.MODES.__setitem__, "late", keep)
        self.sign_in(); t = self.token(); self.staff_post("mode", {"mode": "late"})
        a = time.time(); self.pay(t); self.assertGreaterEqual(time.time() - a, 1)
        self.assertEqual(self.state()[1]["transfers"][0]["result"], "POSTED"); self.assertEqual(self.state()[1]["mode"], "ok")

    def test_the_page(self):
        for p in server.FILES:
            s, _, h = self.call(self.staff, "GET", p); self.assertEqual(s, 200); self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        for p in ("/server.py", "/../server.py", "/northgate.db"): self.assertEqual(self.call(self.staff, "GET", p)[0], 404)


class NoDemoButtons(Running):
    def test_they_do_not_exist(self):
        self.sign_in(); self.assertEqual(self.staff_post("mode", {"mode": "late"})[0], 404); self.assertFalse(self.state()[1]["demo"])


class Https(Running):
    tls = True

    def test_https_only_with_its_own_certificate(self):
        port = self.partner.server_address[1]
        silent = __import__("socket").create_connection(("127.0.0.1", port)); self.addCleanup(silent.close)   # blocks nobody
        ctx = ssl.create_default_context(cafile=self.dir + "/c")
        c = http.client.HTTPSConnection("localhost", port, context=ctx, timeout=10)
        for _ in range(2):                                   # and the connection is kept
            c.request("POST", PAY, envelope("x")); r = c.getresponse(); r.read(); self.assertEqual(r.status, 401)
        c.close()
        with self.assertRaises(ssl.SSLError):
            http.client.HTTPSConnection("localhost", port, context=ssl.create_default_context(), timeout=10).request("GET", "/")
        with self.assertRaises((OSError, http.client.HTTPException)):
            self.call(self.partner, "POST", PAY, "x")


class SettingsAreChecked(unittest.TestCase):
    def test_problems(self):
        for bad in ({"PARTNER_SECRET": ""}, {"PARTNER_SECRET": "short"}, {"STAFF_PASSWORD": "short"}, {"PUBLIC_URL": "http://bank.example"},
                    {"PUBLIC_URL": "https://b.example/x"}, {"BEHIND_PROXY": ""}, {"TLS_CERT": "/x"}, {"STAFF_PORT": "x"},
                    {"PARTNER_SECRET_FILE": "/nowhere"}):
            self.assertTrue(settings(**bad).problems, bad)
        self.assertEqual(settings().problems, [])

    def test_no_secret_in_the_message(self):
        p = subprocess.run([sys.executable, os.path.join(HERE, "server.py")], env={"PARTNER_SECRET": SECRET, "STAFF_PASSWORD": "short-one"}, capture_output=True, text=True)
        self.assertEqual(p.returncode, 2); self.assertNotIn(SECRET, p.stderr); self.assertNotIn("short-one", p.stderr)


if __name__ == "__main__":
    unittest.main()
