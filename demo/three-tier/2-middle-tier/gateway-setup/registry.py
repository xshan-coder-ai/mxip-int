#!/usr/bin/env python3
"""Tier 2: the registration desk. It registers clients in WSO2 API Manager and can switch them off, on, or remove them.

It keeps a list of who is registered. It never keeps a secret: the secret is shown once, to whoever registers.
Demo only: the desk has no login of its own, so it is reachable only through the presenter's screen on this computer.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import setup_gateway as am

DATA = os.environ.get("DATA", "/data/clients.json")
GATE = os.environ.get("GATE_URL", "https://apim:8243/payments/v1")
NOBODY = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
MOST = 50
SHORT = 6                                    # seconds, for showing an expired token
lock = threading.RLock()


class Refused(Exception):
    def __init__(self, status, errors):
        super().__init__(str(errors))
        self.status, self.errors = status, errors


def load():
    try:
        with open(DATA, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save(clients):
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    with open(DATA + ".part", "w", encoding="utf-8") as f:
        json.dump(clients, f)
    os.replace(DATA + ".part", DATA)


def check(b, clients):
    """The desk's own checks, before API Manager is asked. Returns the clean details."""
    text = lambda k: b.get(k).strip() if isinstance(b.get(k), str) else ""
    name, contact, email = text("name"), text("contact"), text("email")
    errors = {}
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{2,39}", name):
        errors["name"] = "Use 3 to 40 letters, digits, spaces or dashes."
    if not 2 <= len(contact) <= 60:
        errors["contact"] = "Enter the name of a person we can talk to."
    if len(email) > 100 or not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[A-Za-z]{2,}", email):
        errors["email"] = "Enter an email address, like name@company.com."
    if b.get("may") not in am.OWNERS:
        errors["may"] = "Choose what the client may do."
    if b.get("limit") not in am.LIMITS:
        errors["limit"] = "Choose how many requests it may send."
    if errors:
        raise Refused(422, errors)
    if any(c["name"].lower() == name.lower() for c in clients) or name.lower() == "orbit-pay-app":
        raise Refused(409, {"name": "A client with this name is already registered."})
    if len(clients) >= MOST:
        raise Refused(409, {"name": f"The desk keeps at most {MOST} clients. Remove one first."})
    return {"name": name, "contact": contact, "email": email, "may": b["may"], "limit": b["limit"]}


def step(sid, order, tier, actor, title, plain, why, proof):
    return {"id": "reg-" + sid, "tier": tier, "at": int(time.time() * 1000), "order": order, "actor": actor, "title": title,
            "plain": plain, "why": why, "proof": [{"label": a, "body": b} for a, b in proof], "tone": "ok"}


def knows(token):
    """True once the gate lets this client through. The harmless question asks for a payment that does not exist."""
    req = urllib.request.Request(f"{GATE}/{NOBODY}", headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=20, context=am.ctx):
            return True
    except urllib.error.HTTPError as e:
        return e.code == 404


def register(b):
    with lock:
        clients = load()
        d = check(b, clients)
        nice = lambda x: json.dumps(x, indent=2, ensure_ascii=False)
        may = "send payments and read them" if d["may"] == "pay" else "only read payments"
        steps = [step("form", 0, "client", d["name"], "A new client asks to be registered",
                      "It says who it is, who to call, and what it wants to do.", "The bank side must know who is behind every request.",
                      [("The details the client gave", nice(d))]),
                 step("check", 1, "middle", "Registration desk", "The desk checks the details",
                      "Every field is filled in properly, and nobody else uses this name.",
                      "Mistakes are corrected now, not when the first payment fails.",
                      [("The desk's checks", "name: allowed characters, 3 to 40 long: ok\nname not used yet: ok\ncontact person: ok\nemail: ok\npermission and limit chosen: ok")])]
        auth = am.owner(d["may"])
        made = am.new_client(auth, d["name"], f"Contact: {d['contact']}, {d['email']}", d["limit"])
        client = {**d, "client_id": made["client_id"], "app": made["app"], "subscription": made["subscription"], "keys": made["keys"],
                  "state": "on", "at": int(time.time() * 1000)}
        save([*clients, client])
        limit = "20 requests a minute" if d["limit"] == "trial" else "as many requests as it needs"
        steps.append(step("create", 2, "middle", "WSO2 API Manager", "WSO2 API Manager registers the client",
                          f"It opens a file for the client, signs it up for the Payments API, and notes that it may {may} and send {limit}.",
                          "The permission is tied to the client itself. It cannot give itself more.",
                          [("What the desk asked API Manager to do (its real admin API)",
                            f"POST {am.DP}/applications          name: {d['name']}\nPOST {am.DP}/subscriptions         limit: {am.LIMITS[d['limit']]}\n"
                            f"POST {am.DP}/applications/…/generate-keys   way to get a token: client_credentials"),
                           ("What API Manager created", nice({k: made[k] for k in ("app", "subscription", "client_id")}))]))
    token, ready = am.token(made["client_id"], made["client_secret"])["access_token"], False
    for _ in range(40):                                   # the gate learns about new clients in the background
        if ready := knows(token):
            break
        time.sleep(1)
    steps.append(step("keys", 3, "client", d["name"], "The client receives its id and secret",
                      "The id is like a user name. The secret is like a password, and it is shown only this once.",
                      "The desk keeps no copy of the secret, so it cannot be stolen from the desk.",
                      [("What the client received", nice({"client_id": made["client_id"], "client_secret": "(shown once, on the next screen)"}))]))
    return {"client": public(client), "secret": made["client_secret"], "ready": ready, "steps": steps}


def public(c):
    return {k: c[k] for k in ("name", "contact", "email", "may", "limit", "client_id", "state", "at")}


def change(client_id, action, b):
    with lock:
        clients = load()
        c = next((x for x in clients if x["client_id"] == client_id), None)
        if not c:
            raise Refused(404, {"client": "This client is not registered."})
        if action in ("off", "on"):
            am.call("POST", f"/api/am/publisher/v4/subscriptions/{'' if action == 'off' else 'un'}block-subscription?subscriptionId="
                    + c["subscription"] + ("&blockState=BLOCKED" if action == "off" else ""), None, am.sign_in())
            c["state"] = action
            save(clients)
            return public(c)
        auth = am.owner(c["may"])
        if action == "remove":
            am.call("DELETE", f"{am.DP}/applications/{c['app']}", headers=auth, ok=(200, 204))
            save([x for x in clients if x is not c])
            return public(c)
        keys = f"{am.DP}/applications/{c['app']}/oauth-keys/{c['keys']}"
        if action == "new-secret":
            old = [x["secretId"] for x in am.call("GET", keys + "/secrets", headers=auth)["list"]]
            made = am.call("POST", keys + "/generate-secret", {"additionalProperties": {"description": "issued by the registration desk"}}, auth)
            for x in old:
                am.call("POST", keys + "/revoke-secret", {"secretId": x}, auth, ok=(200, 204))
            return {**public(c), "secret": made["secretValue"]}
        if action == "token-life":                          # how long this client's next tokens work
            seconds = b.get("seconds")
            if seconds not in (SHORT, 3600):
                raise Refused(422, {"seconds": f"{SHORT} or 3600"})
            k = am.call("GET", keys, headers=auth)
            k["additionalProperties"] = {**(k.get("additionalProperties") or {}), "application_access_token_expiry_time": seconds}
            am.call("PUT", keys, k, auth)
            return public(c)
    raise Refused(404, {"client": "unknown action"})


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/clients":
            return self.send(200, [public(c) for c in load()])
        self.send(200, {"up": True}) if self.path == "/health" else self.send(404, {})

    def do_POST(self):
        try:
            b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            m = re.fullmatch(r"/clients/([A-Za-z0-9_-]{8,80})/(off|on|remove|new-secret|token-life)", self.path)
            if self.path == "/clients":
                self.send(201, register(b if isinstance(b, dict) else {}))
            elif m:
                self.send(200, change(m[1], m[2], b))
            else:
                self.send(404, {})
        except Refused as e:
            self.send(e.status, {"errors": e.errors})
        except ValueError:
            self.send(422, {"errors": {"name": "The form could not be read."}})
        except (RuntimeError, OSError, KeyError, StopIteration) as e:
            print(f"registration desk: {type(e).__name__}: {e}", flush=True)
            self.send(502, {"errors": {"name": "WSO2 API Manager did not do what the desk asked. Try again in a moment."}})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("registration desk on :8080", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
