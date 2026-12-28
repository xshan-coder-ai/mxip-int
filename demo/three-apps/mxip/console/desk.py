"""MXIP's registration desk: registers clients in WSO2 API Manager, suspends, reactivates or removes them.

It never keeps a secret: the secret is shown once, to whoever registers.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

import setup_gateway as am

DATA = os.environ.get("DATA", "/data/clients.json")
GATE = os.environ.get("GATE_URL", "https://apim:8243/payments/v1")
NOBODY = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
MOST = 50
SHORT = 6                                    # seconds, for showing an expired token
lock = threading.RLock()


class Refused(Exception):
    def __init__(self, status, why):
        super().__init__(why)
        self.status = status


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
    name = b.get("name").strip() if isinstance(b.get("name"), str) else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{2,39}", name):
        raise Refused(422, "Use 3 to 40 letters, digits, spaces or dashes for the name.")
    if b.get("may") not in am.OWNERS or b.get("limit", "none") not in am.LIMITS:
        raise Refused(422, "Choose what the client may do.")
    if any(c["name"].lower() == name.lower() for c in clients):
        raise Refused(409, "A client with this name is already registered.")
    if len(clients) >= MOST:
        raise Refused(409, f"The desk keeps at most {MOST} clients.")
    return {"name": name, "may": b["may"], "limit": b.get("limit", "none")}


def knows(token):
    """True once the gateway lets this client through. The harmless question asks for a payment that does not exist."""
    req = urllib.request.Request(f"{GATE}/{NOBODY}", headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=20, context=am.ctx):
            return True
    except urllib.error.HTTPError as e:
        return e.code == 404


def register(b):
    """Registers a client. "replace" first removes one of the same name, also when API Manager has already forgotten it."""
    with lock:
        clients = load()
        if b.get("replace") is True:
            for c in [c for c in clients if c["name"].lower() == str(b.get("name")).strip().lower()]:
                try:
                    am.call("DELETE", f"{am.DP}/applications/{c['app']}", headers=am.owner(c["may"]), ok=(200, 204, 404))
                except RuntimeError as e:
                    print(f"desk: {c['name']} was not in API Manager any more: {e}", flush=True)
                clients.remove(c)
            save(clients)
        d = check(b, clients)
        auth = am.owner(d["may"])
        for old in am.call("GET", am.DP + "/applications?limit=100", headers=auth)["list"]:
            if old["name"] == d["name"]:                       # left behind by an interrupted start
                am.call("DELETE", f"{am.DP}/applications/{old['applicationId']}", headers=auth, ok=(200, 204))
        made = am.new_client(auth, d["name"], "Registered at the MXIP desk", d["limit"])
        client = {**d, "client_id": made["client_id"], "app": made["app"], "subscription": made["subscription"], "keys": made["keys"],
                  "state": "on", "at": int(time.time() * 1000)}
        save([*clients, client])
    for _ in range(40):                                        # the gateway learns about new clients in the background
        if knows(am.token(made["client_id"], made["client_secret"])["access_token"]):
            break
        time.sleep(1)
    return {**public(client), "secret": made["client_secret"]}


def public(c):
    return {k: c[k] for k in ("name", "may", "limit", "client_id", "state", "at")}


def change(client_id, action, b):
    with lock:
        clients = load()
        c = next((x for x in clients if x["client_id"] == client_id), None)
        if not c:
            raise Refused(404, "This client is not registered.")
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
                raise Refused(422, f"A token lasts {SHORT} or 3600 seconds here.")
            k = am.call("GET", keys, headers=auth)
            k["additionalProperties"] = {**(k.get("additionalProperties") or {}), "application_access_token_expiry_time": seconds}
            am.call("PUT", keys, k, auth)
            return public(c)
    raise Refused(404, "Unknown action.")
