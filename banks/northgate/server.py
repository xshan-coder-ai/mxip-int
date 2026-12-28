#!/usr/bin/env python3
"""Northgate Bank: a fictional bank, hosted on its own. One process, standard library only.

The accounts, the seven checks and the double entry are demo/three-apps/banks/bank.py, used unchanged. This file puts two
doors around them, each with its own port:

  PARTNER_PORT  MXIP's entrance, HTTPS: POST /oauth2/token and POST /CoreBank/TransferService. Nothing else is there.
  STAFF_PORT    the staff's page, behind a password: transfers, accounts, MXIP's access.

"Closing" the bank ends MXIP's token and refuses new ones for a while (503). MXIP then knows that nothing was sent, and its
payments wait. Closing the port instead would look like an unclear answer behind a reverse proxy.
"""
import collections
import hmac
import importlib.util
import json
import os
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SESSION_SECONDS, SIGN_INS_PER_MINUTE, MOST_BODY = 8 * 3600, 10, 20_000
CLOSED_SECONDS = 60
MODES = {"ok": 0, "slow": 5, "late": 35, "closed": 0}       # seconds an answer is held back; MXIP waits 10 to 11


# ------------------------------------------------------------------ settings
class Settings:
    def __init__(self, env):
        self.problems = []

        def text(name, default=None):
            """NAME, or the content of the file named by NAME_FILE (a mounted secret)."""
            path = env.get(name + "_FILE", "").strip()
            if path:
                try:
                    with open(path, encoding="utf-8") as f:
                        return f.read().strip()
                except OSError as e:
                    self.problems.append(f"{name}_FILE cannot be read: {e.strerror}")
                    return ""
            v = env.get(name, "").strip()
            if not v and default is None:
                self.problems.append(f"{name} is not set")
            return v or default or ""

        self.partner_id, self.partner_secret = text("PARTNER_ID", "mxip-middleware"), text("PARTNER_SECRET")
        self.password, self.public_url = text("STAFF_PASSWORD"), text("PUBLIC_URL").rstrip("/").lower()
        self.cert, self.key = text("TLS_CERT", ""), text("TLS_KEY", "")
        self.behind_proxy, self.demo = text("BEHIND_PROXY", "no") == "yes", text("DEMO_CONTROLS", "off") == "on"
        self.data = text("DATA_DIR", "/data")
        self.partner_port, self.staff_port = text("PARTNER_PORT", "8443"), text("STAFF_PORT", "8080")

        p = urllib.parse.urlsplit(self.public_url)
        if self.public_url and (not p.hostname or p.path or p.scheme not in ("https", "http")
                                or (p.scheme == "http" and p.hostname not in ("localhost", "127.0.0.1"))):
            self.problems.append("PUBLIC_URL must be https://host[:port] (http only for localhost), without a path")
        if self.password and len(self.password) < 12:
            self.problems.append("STAFF_PASSWORD needs at least 12 characters")
        if self.partner_secret and len(self.partner_secret) < 24:
            self.problems.append("PARTNER_SECRET needs at least 24 characters")
        if bool(self.cert) != bool(self.key):
            self.problems.append("TLS_CERT and TLS_KEY go together")
        elif not self.cert and not self.behind_proxy:
            self.problems.append("MXIP's entrance needs HTTPS: set TLS_CERT and TLS_KEY, or BEHIND_PROXY=yes when a proxy does it")
        if not (self.partner_port.isdigit() and self.staff_port.isdigit()):
            self.problems.append("PARTNER_PORT and STAFF_PORT must be numbers")

    def tls(self):
        if not self.cert:
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cert, self.key)
        return ctx


def load_books(s):
    """bank.py reads its settings from the environment when it is loaded."""
    for path in (os.path.join(HERE, "bank.py"),                                             # in the image
                 os.path.join(HERE, "..", "..", "demo", "three-apps", "banks", "bank.py")):  # in the repository
        if os.path.isfile(path):
            ours = {"BANK_CODE": "NGB", "BANK_NAME": "Northgate Bank", "PARTNER_ID": s.partner_id, "PARTNER_SECRET": s.partner_secret,
                    "BANK_DB": os.path.join(s.data, "northgate.db")}
            before = {k: os.environ.get(k) for k in ours}
            os.environ.update(ours)
            try:
                spec = importlib.util.spec_from_file_location("northgate_books", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            finally:
                for k, v in before.items():
                    os.environ.pop(k) if v is None else os.environ.update({k: v})
            return module
    raise FileNotFoundError("bank.py")


# ------------------------------------------------------------------ the bank
class Northgate:
    def __init__(self, s):
        self.s, self.books = s, load_books(s)
        self.bank = self.books.Bank(os.path.join(s.data, "northgate.db"))
        os.chmod(os.path.join(s.data, "northgate.db"), 0o600)
        self.closed_until = 0

    def closed(self):
        return time.time() < self.closed_until

    # -------------------------------------------------------------- for MXIP
    def token(self, authorization, form):
        if self.closed():
            return 503, {"error": "temporarily_unavailable"}
        out = self.bank.sign_in(authorization, form)
        with self.bank.lock:                                 # strangers may knock as often as they like
            self.bank.db.execute("DELETE FROM sign_in WHERE id <= (SELECT max(id) FROM sign_in) - 500")
        return out

    def transfer(self, xml, authorization):
        """(status, reply, seconds to hold it back). A caller without a token of ours leaves no trace in the books."""
        if self.bank.token_problem(authorization) in ("NO_TOKEN", "UNKNOWN_TOKEN"):
            return 401, "", 0
        return self.bank.handle(xml, authorization)

    # -------------------------------------------------------------- for the staff
    def state(self):
        b, money = self.bank, self.books.money
        rows = b._rows("SELECT id, at_ms, e2e_id, creditor, amount, result, ngb_ref, request, reply FROM message "
                       "WHERE kind = 'SubmitTransfer' ORDER BY id DESC LIMIT 40")
        full = b.state()
        return {"accounts": full["accounts"], "balanced": full["balanced"], "partner": full["partner"], "may_pay": full["may_pay"],
                "token": full["token"], "sign_ins": full["sign_ins"], "transfers": rows, "partner_id": self.s.partner_id,
                "limit": money(int(self.books.LIMIT * 1000)), "closed_seconds": max(0, int(self.closed_until - time.time())),
                "mode": "closed" if self.closed() else b.mode, "demo": self.s.demo, "now": int(time.time() * 1000)}

    def act(self, path, b):
        """One press of a staff button. None: no such button."""
        bank = self.bank

        def yes(k):
            if not isinstance(b[k], bool):
                raise ValueError(k)
            return "yes" if b[k] else "no"
        if path == "/api/partner":
            bank.setting("active", yes("on"))
            if not b["on"]:
                bank.end_tokens()
        elif path == "/api/may-pay":
            bank.setting("may_pay", yes("on"))
        elif path == "/api/end-token":
            bank.end_tokens()
        elif path == "/api/new-secret":
            return {"secret": self._new_secret()}
        elif path == "/api/account":
            if not bank.open_account(str(b["id"]), yes("on") == "yes"):
                raise ValueError("id")
        elif path == "/api/mode" and self.s.demo:
            seconds = MODES[b["mode"]]
            with bank.lock:
                bank.mode, bank.slow_next = ("ok" if b["mode"] == "closed" else b["mode"]), float(seconds)
            self.closed_until = time.time() + CLOSED_SECONDS if b["mode"] == "closed" else 0
            if b["mode"] == "closed":
                bank.end_tokens()
        else:
            return None
        return {"ok": True}

    def _new_secret(self):
        """Longer than the demo's. The old secret and every token given for it stop working at once."""
        fresh = "ngb-" + secrets.token_hex(24)
        self.bank.setting("secret", self.books.digest(fresh))
        self.bank.end_tokens()
        return fresh


# ------------------------------------------------------------------ web
class Door(BaseHTTPRequestHandler):
    app, server_version, sys_version, protocol_version, timeout = None, "Northgate", "", "HTTP/1.1", 60

    def reply(self, status, data, kind="application/json", extra=()):
        if not isinstance(data, bytes):
            data = (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)).encode()
        self.send_response(status)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), *extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():       # WSO2 MI sends chunked bodies
            out = b""
            while size := int(self.rfile.readline(100).split(b";")[0].strip() or b"0", 16):
                if size < 0 or len(out) + size > MOST_BODY:
                    raise ValueError
                out += self.rfile.read(size)
                self.rfile.readline(100)
            while self.rfile.readline(1000) not in (b"\r\n", b"\n", b""):
                pass
            return out
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= MOST_BODY:
            raise ValueError
        return self.rfile.read(size)

    def read_or_refuse(self):
        try:
            return self.body()
        except ValueError:
            self.close_connection = True
            self.reply(413, "", "text/plain")
            return None

    def log_message(self, *a):
        pass


class PartnerDoor(Door):
    """All that MXIP, and the internet, can reach."""

    def do_GET(self):
        self.reply(404, "", "text/plain")

    def do_POST(self):
        raw = self.read_or_refuse()
        if raw is None:
            return None
        sent, auth = raw.decode("utf-8", "replace"), self.headers.get("Authorization")
        if self.path == "/oauth2/token":
            status, out = self.app.token(auth, sent)
            return self.reply(status, out, extra=[("Retry-After", "30")] if status == 503 else [])
        if self.path != "/CoreBank/TransferService":
            return self.reply(404, "", "text/plain")
        status, reply, wait = self.app.transfer(sent, auth)
        time.sleep(wait)
        try:
            return self.reply(status, reply, "application/soap+xml; charset=UTF-8",
                              [("WWW-Authenticate", 'Bearer realm="northgate", error="invalid_token"')] if status == 401 else [])
        except OSError:                                      # MXIP stopped waiting; what was booked stays booked
            self.close_connection = True
            return None


FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
         "/style.css": ("style.css", "text/css; charset=utf-8"), "/figtree.woff2": ("figtree.woff2", "font/woff2"),
         "/plexmono.woff2": ("plexmono.woff2", "font/woff2")}


class StaffDoor(Door):
    sessions, tries, guard = {}, collections.deque(), threading.Lock()
    SAFE = [("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]

    def answer(self, status, data, extra=()):
        self.reply(status, data, extra=[*self.SAFE, *extra])

    def session(self):
        m = re.search(r"(?:^|;\s*)northgate_session=([A-Za-z0-9_-]{43})(?:;|$)", self.headers.get("Cookie") or "")
        with self.guard:
            return m[1] if m and self.sessions.get(m[1], 0) > time.time() else None

    def do_GET(self):
        if self.path in FILES:                               # the page holds no data by itself
            name, kind = FILES[self.path]
            with open(os.path.join(HERE, "web", name), "rb") as f:
                return self.reply(200, f.read(), kind, self.SAFE)
        if self.path == "/health":
            return self.answer(200, {"up": True})
        if self.path == "/api/state":
            return self.answer(200, self.app.state()) if self.session() else self.answer(401, {"error": "Please sign in."})
        return self.answer(404, {"error": "Not found."})

    def do_POST(self):
        raw = self.read_or_refuse()
        if raw is None:
            return None
        if (self.headers.get("Origin") or "").lower() != self.app.s.public_url:
            return self.answer(403, {"error": "This page is not allowed to do that."})
        try:
            b = json.loads(raw or b"{}")
            if not isinstance(b, dict):
                raise ValueError
            if self.path == "/api/sign-in":
                return self.sign_in(b)
            sid = self.session()
            if not sid:
                return self.answer(401, {"error": "Please sign in."})
            if self.path == "/api/sign-out":
                with self.guard:
                    self.sessions.pop(sid, None)
                return self.answer(200, {"ok": True})
            out = self.app.act(self.path, b)
            return self.answer(200, out) if out else self.answer(404, {"error": "Not found."})
        except (ValueError, KeyError, TypeError):
            return self.answer(422, {"error": "The bank could not use this."})

    def sign_in(self, b):
        now = time.time()
        with self.guard:
            while self.tries and self.tries[0] < now - 60:
                self.tries.popleft()
            if len(self.tries) >= SIGN_INS_PER_MINUTE:
                return self.answer(429, {"error": "Too many tries. Wait a minute."})
            if not hmac.compare_digest(str(b.get("password") or "").encode(), self.app.s.password.encode()):
                self.tries.append(now)
                return self.answer(401, {"error": "That is not the password."})
            for k in [k for k, end in self.sessions.items() if end <= now]:
                del self.sessions[k]
            sid = secrets.token_urlsafe(32)
            self.sessions[sid] = now + SESSION_SECONDS
        secure = "; Secure" if self.app.s.public_url.startswith("https:") else ""
        return self.answer(200, {"ok": True}, [("Set-Cookie", f"northgate_session={sid}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}{secure}")])


class Server(ThreadingHTTPServer):
    daemon_threads = True
    tls = None

    def finish_request(self, request, client_address):       # in the connection's own thread: a slow handshake blocks nobody
        if not self.tls:
            return super().finish_request(request, client_address)
        request.settimeout(10)
        with self.tls.wrap_socket(request, server_side=True) as safe:
            return super().finish_request(safe, client_address)

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if not isinstance(e, OSError):                       # ssl.SSLError is an OSError: a caller that does not trust us
            super().handle_error(request, client_address)


def build(s, tls=None, host="0.0.0.0"):
    app = Northgate(s)
    partner = Server((host, int(s.partner_port)), type("Partner", (PartnerDoor,), {"app": app}))
    partner.tls = tls
    staff = Server((host, int(s.staff_port)), type("Staff", (StaffDoor,), {"app": app, "sessions": {}, "tries": collections.deque()}))
    return app, partner, staff


def main():
    s, tls = Settings(os.environ), None
    if not s.problems:
        try:
            tls = s.tls()
        except (OSError, ValueError) as e:
            s.problems.append(f"TLS_CERT or TLS_KEY could not be used: {e}")
    if s.problems:
        print("Northgate Bank cannot start:\n" + "\n".join("  - " + p for p in s.problems), file=sys.stderr)
        return 2
    os.makedirs(s.data, exist_ok=True)
    _, partner, staff = build(s, tls)
    threading.Thread(target=partner.serve_forever, daemon=True).start()
    print(f"Northgate Bank: MXIP's entrance on :{s.partner_port} ({'HTTPS' if tls else 'behind a proxy'}), staff on :{s.staff_port} for {s.public_url}", flush=True)
    staff.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
