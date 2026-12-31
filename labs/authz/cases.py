#!/usr/bin/env python3
"""The authorization lab: python3 cases.py <work dir> [case ...]

Six mechanisms, each proved by a call that passes and a call that is refused with an exact status and error code.
A refused call must also leave the backend untouched. Controls show that the refusal comes from the mechanism and not
from a broken API. Prints one "== <title>: PASS|FAIL" line per mechanism and exits 1 if any failed.
"""
import base64
import json
import pathlib
import secrets
import subprocess
import sys
import time
import urllib.error
import uuid

from am import GW, MGT, Admin, b64, call, claims, multipart, request

WORK = pathlib.Path(sys.argv[1]).resolve()
MI = "https://localhost:8253"
BACKEND = "http://localhost:8094"
OAUTH = ["oauth_basic_auth_api_key_mandatory", "oauth2"]
SETTLE_S = 120          # longest wait for a deployment or for the client certificates to be reloaded


class Failed(Exception):
    pass


# ---------------------------------------------------------------- calls and checks
def cert(name):
    return str(WORK / f"{name}.crt"), str(WORK / f"{name}.key")


def send(method, url, token=None, headers=None, client=None):
    """(status, error code or None) of one API call."""
    headers = {"Content-Type": "application/json", **(headers or {})}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    status, body, got = request(method, url, b"{}" if method == "POST" else None, headers, client)
    code = body.get("code") if isinstance(body, dict) else None
    return status, code or got.get("X-Lab-Error-Code")


def backend_calls():
    return call("GET", f"{BACKEND}/__admin/calls")[1]["calls"]


def show(ok, label, got, want):
    def text(x):
        return f"{x[0]} {x[1]}" if isinstance(x, tuple) and x[1] else str(x[0] if isinstance(x, tuple) else x)
    print(f"  {'ok ' if ok else 'BAD'} {label}: {text(got)}" + ("" if ok else f" (expected {text(want)})"), flush=True)
    if not ok:
        raise Failed(label)


def passes(label, *args, settle=False, **kw):
    """The call reaches the backend. settle: repeat until it does, while the gateway is still deploying."""
    end = time.time() + (SETTLE_S if settle else 0)
    while True:
        try:
            got = send(*args, **kw)
        except (urllib.error.URLError, OSError):     # the listener restarts while it reloads certificates
            got = ("no answer", None)
        if got[0] == 200 or time.time() >= end:
            return show(got == (200, None), label, got, (200, None))
        time.sleep(2)


def wait_until_open(method, url, new_token, **kw):
    end = time.time() + SETTLE_S
    while time.time() < end:
        try:
            if send(method, url, new_token(), **kw)[0] == 200:
                return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(3)
    raise Failed(f"{url} did not open within {SETTLE_S} s")


def refused(label, status, code, *args, **kw):
    before = backend_calls()
    got = send(*args, **kw)
    show(got == (status, code), label, got, (status, code))
    show(backend_calls() == before, "    the backend saw no call", "yes", "")


# ---------------------------------------------------------------- API Manager objects
def make_api(am, name, operations, scheme=OAUTH, scopes=(), certificates=(), policy=None):
    """Create, deploy and publish an API. operations: (verb, target, scopes); scopes: (name, roles)."""
    url = {"url": BACKEND}
    context = "/authzlab-" + name.lower()
    api = am.pub("POST", "/apis", {
        "name": f"AuthzLab{name}", "context": context, "version": "v1", "policies": ["Unlimited"],
        "transport": ["https"], "securityScheme": scheme,
        "endpointConfig": {"endpoint_type": "http", "production_endpoints": url, "sandbox_endpoints": url},
        "operations": [{"verb": v, "target": t, "scopes": list(s), "throttlingPolicy": "Unlimited",
                        "authType": "Application & Application User"} for v, t, s in operations],
        "scopes": [{"shared": False, "scope": {"name": n, "displayName": n, "bindings": roles}} for n, roles in scopes]})
    ident = api["id"]
    if policy:
        for op in api["operations"]:
            op["operationPolicies"]["request"] = [policy]
        am.pub("PUT", f"/apis/{ident}", api)
    for c in certificates:
        body, kind = multipart({"alias": f"authzlab{c}", "tier": "Unlimited"}, {"certificate": (f"{c}.crt", (WORK / f"{c}.crt").read_bytes())})
        am.pub("POST", f"/apis/{ident}/client-certs/PRODUCTION", body, headers={"Content-Type": kind})
    revision = am.pub("POST", f"/apis/{ident}/revisions", {"description": "authorization lab"})["id"]
    am.pub("POST", f"/apis/{ident}/deploy-revision?revisionId={revision}",
           [{"name": "Default", "vhost": "localhost", "displayOnDevportal": True}])
    am.pub("POST", f"/apis/change-lifecycle?apiId={ident}&action=Publish")
    return ident, f"{GW}{context}/v1"


class App:
    """A Developer Portal application, subscribed to `apis`, with production keys."""

    def __init__(self, am, name, apis, application_scopes=()):
        self.id = am.dev("POST", "/applications", {"name": f"authzlab-{name}", "throttlingPolicy": "Unlimited",
                                                   "description": "authorization lab", "tokenType": "JWT"})["applicationId"]
        for api in apis:
            am.dev("POST", "/subscriptions", {"apiId": api, "applicationId": self.id, "throttlingPolicy": "Unlimited"})
        body = {"keyType": "PRODUCTION", "grantTypesToBeSupported": ["client_credentials", "password"], "validityTime": "3600"}
        if application_scopes:
            body["additionalProperties"] = {"application_scopes": list(application_scopes)}
        keys = am.dev("POST", f"/applications/{self.id}/generate-keys", body)
        self.basic = "Basic " + b64(f"{keys['consumerKey']}:{keys['consumerSecret']}")

    def token(self, headers=None, **form):
        status, body = call("POST", f"{MGT}/oauth2/token", {"grant_type": "client_credentials", **form},
                            {"Authorization": self.basic, **(headers or {})}, form=True)
        if status != 200:
            raise Failed(f"no token: HTTP {status} {body}")
        return body["access_token"]


def clean(am):
    """Remove what an earlier run left behind (applications first: a subscribed API cannot be deleted)."""
    for app in am.dev("GET", "/applications?limit=100")["list"]:
        if app["name"].startswith("authzlab-"):
            am.dev("DELETE", f"/applications/{app['applicationId']}", ok=(200, 202))
    for api in am.pub("GET", "/apis?limit=100&query=name:AuthzLab")["list"]:
        am.pub("DELETE", f"/apis/{api['id']}")


# ---------------------------------------------------------------- the six mechanisms
def scope_role(am):
    scope = "authzlab:approve"
    am.role("lab-manager")      # the Publisher refuses a scope whose role does not exist (404, code 903250)
    am.role("lab-clerk")
    api, url = make_api(am, "Transfers", [("GET", "/transfers", ()), ("POST", "/transfers", (scope,))],
                        scopes=[(scope, ["lab-manager"])])
    app = App(am, "portal", [api])
    tokens = {}
    for user, role in (("lab_alice", "lab-manager"), ("lab_bob", "lab-clerk")):
        password = secrets.token_urlsafe(12)
        am.user(user, password, role)
        tokens[user] = app.token(grant_type="password", username=user, password=password, scope=scope)
    passes("alice (lab-manager) POST /transfers", "POST", f"{url}/transfers", tokens["lab_alice"], settle=True)
    show(claims(tokens["lab_bob"])["scope"] == "default", "bob (lab-clerk) still gets a token, its scope is",
         claims(tokens["lab_bob"])["scope"], "default")
    refused("bob POST /transfers", 403, "900910", "POST", f"{url}/transfers", tokens["lab_bob"])
    passes("control: bob GET /transfers, which needs no scope", "GET", f"{url}/transfers", tokens["lab_bob"])


def app_scope(am):
    scope = "authzlab:settle"
    am.role("lab-manager")
    api, url = make_api(am, "Settlement", [("POST", "/settle", (scope,)), ("GET", "/settle", ())],
                        scopes=[(scope, ["lab-manager"])])
    job, report = App(am, "settlement-job", [api], [scope]), App(am, "reporting-job", [api])
    passes("settlement job, scope allowed for the application, POST /settle", "POST", f"{url}/settle",
           job.token(scope=scope), settle=True)
    token = report.token(scope=scope)
    show(claims(token)["scope"] == "default", "reporting job asks for the same scope and gets", claims(token)["scope"], "default")
    refused("reporting job POST /settle", 403, "900910", "POST", f"{url}/settle", token)
    refused("settlement job that forgot to ask for the scope", 403, "900910", "POST", f"{url}/settle", job.token())
    passes("control: reporting job GET /settle, which needs no scope", "GET", f"{url}/settle", token)


def api_key(am):
    scheme = ["api_key", "oauth_basic_auth_api_key_mandatory"]
    apis = {n: make_api(am, n, [("GET", "/rates", ())], scheme) for n in ("RatesA", "RatesB")}
    app = App(am, "website", [ident for ident, _ in apis.values()])
    keys = {}
    for name, (ident, _) in apis.items():
        keys[name] = am.dev("POST", f"/apis/{ident}/api-keys/generate",
                            {"keyName": f"authzlab-{name}", "keyType": "PRODUCTION", "validityPeriod": 3600})["apikey"]

    def rates(api, key):
        return "GET", f"{apis[api][1]}/rates", None, {"ApiKey": keys[key]}
    for name in apis:           # wait for both APIs with an answer other than 404
        end = time.time() + SETTLE_S
        while send("GET", f"{apis[name][1]}/rates")[0] == 404 and time.time() < end:
            time.sleep(2)
    time.sleep(3)
    refused("new key of API A, not linked to a subscribed application yet", 403, "900908", *rates("RatesA", "RatesA"))
    for name, (ident, _) in apis.items():
        listed = am.dev("GET", f"/apis/{ident}/api-keys")
        key = next(k for k in listed if k["keyName"] == f"authzlab-{name}")
        am.dev("POST", f"/apis/{ident}/api-keys/associate", {"keyUUID": key["keyUUID"], "applicationUUID": app.id})
    passes("key of API A on API A", *rates("RatesA", "RatesA"), settle=True)
    passes("control: key of API B on API B", *rates("RatesB", "RatesB"), settle=True)
    refused("key of API A on API B, the application subscribes to both", 403, "900908", *rates("RatesB", "RatesA"))


def bound_token(am):
    api, url = make_api(am, "Payments", [("POST", "/payments", ())],
                        ["oauth2", "mutualssl", "mutualssl_mandatory", "oauth_basic_auth_api_key_mandatory"],
                        certificates=("partner", "other"))
    app = App(am, "partner-bank", [api])
    der = "".join(x for x in (WORK / "partner.crt").read_text().splitlines() if "CERTIFICATE" not in x)
    bound, plain = app.token({"x-lab-client-cert": der}), app.token()
    thumbprint = claims(bound).get("cnf", {}).get("x5t#S256")
    show(bool(thumbprint) and "cnf" not in claims(plain), "token bound to partner's certificate, cnf x5t#S256",
         thumbprint, "a thumbprint, and none in the plain token")
    pay = ("POST", f"{url}/payments")
    # Wait for both certificate timers (configure.py) with tokens of their own, so that nothing the gateway may cache
    # about a refused token reaches the tokens under test.
    for name in ("partner", "other"):
        wait_until_open(*pay, app.token, client=cert(name))
    passes("bound token with partner's certificate", *pay, bound, client=cert("partner"))
    passes("control: plain token with the other registered certificate", *pay, plain, client=cert("other"))
    refused("bound token with the other registered certificate", 401, "900901", *pay, bound, client=cert("other"))
    refused("bound token without a client certificate", 401, "900901", *pay, bound)


def opa(am):
    found = am.pub("GET", "/operation-policies?limit=80&query=name:opaPolicy")["list"][0]
    api, url = make_api(am, "Branches", [("GET", "/transfers", ()), ("POST", "/transfers", ())], policy={
        "policyName": "opaPolicy", "policyVersion": "v1", "policyId": found["id"], "policyType": "common",
        "parameters": {"serverUrl": "http://localhost:8181/v1/data", "policy": "authzlab", "rule": "allow",
                       "sendAccessToken": "false", "maxOpenConnections": "20", "connectionTimeout": "5"}})
    token = App(am, "branch-office", [api]).token()
    call_ = ("POST", f"{url}/transfers", token)
    passes("POST /transfers from branch HQ", *call_, {"x-branch": "HQ"}, settle=True)
    refused("POST /transfers from branch KHI", 403, "902012", *call_, {"x-branch": "KHI"})
    refused("POST /transfers without the header", 403, "902012", *call_)
    passes("control: GET /transfers, allowed for every branch", "GET", f"{url}/transfers", token)


def idp_token(header=None, drop=(), **changes):
    """A token of the lab identity provider (RFC 9068 access token), signed with WORK/idp.key."""
    now = int(time.time())
    body = {"iss": "https://idp.authzlab.test", "sub": "orders-client", "aud": "https://orders.authzlab.test",
            "jti": uuid.uuid4().hex, "iat": now, "exp": now + 600, "scope": "orders:read orders:write", **changes}
    for name in drop:
        del body[name]

    def enc(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    text = ".".join(enc(json.dumps(x).encode()) for x in ({"alg": "RS256", "typ": "at+jwt", "kid": "authzlab-1", **(header or {})}, body))
    done = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(WORK / "idp.key")], input=text.encode(), capture_output=True, check=True)
    return f"{text}.{enc(done.stdout)}"


def mi_jwt(_am):
    orders, bound = f"{MI}/authzlab-orders/orders", f"{MI}/authzlab-orders-bound/orders"
    passes("token with orders:write, POST /orders", "POST", orders, idp_token())
    refused("token with orders:read only, POST /orders", 403, "900910", "POST", orders, idp_token(scope="orders:read"))
    passes("control: the same scope on GET /orders", "GET", orders, idp_token(scope="orders:read"))
    refused("token for another audience", 401, "900901", "GET", orders, idp_token(aud="https://other.authzlab.test"))
    refused("ID token style typ JWT instead of at+jwt", 401, "900905", "GET", orders, idp_token({"typ": "JWT"}))
    refused("expired token", 401, "900901", "GET", orders, idp_token(iat=int(time.time()) - 1200, exp=int(time.time()) - 600))
    refused("no token", 401, "900902", "GET", orders)
    refused("token without cnf where the handler keeps certificate binding on", 401, "900901", "GET", bound, idp_token())


CASES = {
    "scope-role": ("Scope bound to a role", scope_role),
    "app-scope": ("Application scope with client credentials", app_scope),
    "api-key": ("API key bound to one API", api_key),
    "bound-token": ("Mutual TLS with a certificate-bound token", bound_token),
    "opa": ("OPA policy", opa),
    "mi-jwt": ("Micro Integrator JWT handler", mi_jwt),
}


def main():
    chosen = sys.argv[2:] or list(CASES)
    unknown = [c for c in chosen if c not in CASES]
    if unknown:
        sys.exit(f"unknown case {', '.join(unknown)}; known: {', '.join(CASES)}")
    am = Admin()
    clean(am)
    failed = 0
    for name in chosen:
        title, run = CASES[name]
        try:
            run(am)
            verdict = "PASS"
        except (Failed, RuntimeError, urllib.error.URLError, OSError, KeyError, StopIteration, subprocess.CalledProcessError) as e:
            print(f"  {type(e).__name__}: {e}")
            verdict, failed = "FAIL", failed + 1
        print(f"== {title}: {verdict}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
