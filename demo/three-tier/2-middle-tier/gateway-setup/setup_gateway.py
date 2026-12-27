#!/usr/bin/env python3
"""Runs once after WSO2 API Manager starts, using its public admin APIs. The five steps can also be done by hand in the
Publisher and Developer Portal (https://localhost:9443/publisher and /devportal):

    1. sign in to the admin APIs
    2. create the Payments API from the platform's own OpenAPI contract, pointing at MI
    3. deploy it on the gateway and publish it
    4. register the client app and subscribe it to the API
    5. issue the app's id and secret, and write them where the client tier reads them

Safe to run again: the API is reused, and so are the app's id and secret while they still work. If they do not (API Manager
does not hand out an old secret again), the app is registered anew.
Differences from production, as in scripts/e2e/run.sh: no client certificates and no per-operation scopes.
"""
import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import yaml

APIM = os.environ.get("APIM", "https://apim:9443")
OUT = os.environ.get("OUT", "/partner/client-credentials.json")
CERT = os.environ.get("CERT", "/partner/gateway-cert.pem")
ADMIN = "admin:admin"                      # the public image's default; this demo listens on your computer only
SCOPES = "apim:api_view apim:api_create apim:api_publish apim:subscribe apim:app_manage apim:sub_manage"
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.check_hostname = False                 # the image's certificate says "localhost"; we trust exactly this certificate
ctx.load_verify_locations(CERT)


def call(method, path, body=None, headers=None, ok=(200, 201)):
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    h = {"Content-Type": "application/json"} if isinstance(body, (dict, list)) else {}
    req = urllib.request.Request(APIM + path, data=data, method=method, headers={**h, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=120, context=ctx) as r:
            status, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    if status not in ok:
        raise RuntimeError(f"{method} {path}: HTTP {status}: {text[:400]}")
    return json.loads(text) if text.strip() else {}


def retry(what, fn, tries=30, wait=4):
    """API Manager indexes new things in the background, so a fresh API or key can take a few seconds to appear."""
    for i in range(1, tries + 1):
        try:
            result = fn()
            if result:
                return result
            problem = "not there yet"
        except (RuntimeError, OSError, ValueError) as e:
            problem = str(e)
        print(f"   {what}: waiting ({i}/{tries}) {problem}", flush=True)
        time.sleep(wait)
    sys.exit(f"gave up: {what}")


def basic(pair):
    return {"Authorization": "Basic " + base64.b64encode(pair.encode()).decode()}


def sign_in():
    app = call("POST", "/client-registration/v0.17/register",
               {"callbackUrl": "https://localhost", "clientName": "demo_setup", "owner": "admin",
                "grantType": "client_credentials password refresh_token", "saasApp": True}, basic(ADMIN))
    form = urllib.parse.urlencode({"grant_type": "password", "username": "admin", "password": "admin", "scope": SCOPES})
    token = call("POST", "/oauth2/token", form.encode(), {**basic(f"{app['clientId']}:{app['clientSecret']}"),
                 "Content-Type": "application/x-www-form-urlencoded"})
    return {"Authorization": "Bearer " + token["access_token"]}


def contract():
    """The platform's real contract, without the production-only per-operation permissions."""
    with open("/api/swagger.yaml", encoding="utf-8") as f:
        spec = yaml.safe_load(f)
    spec.pop("security", None)
    for path in spec["paths"].values():
        for op in path.values():
            if isinstance(op, dict):
                op.pop("security", None)
    spec["components"].pop("securitySchemes", None)
    return json.dumps(spec)


def create_api(auth):
    found = [a for a in call("GET", "/api/am/publisher/v4/apis?query=name:PaymentsAPI", headers=auth)["list"]
             if a["name"] == "PaymentsAPI"]
    if found:
        return found[0]["id"]
    target = {"url": "http://mi:8290/payments/v1", "config": {"actionDuration": "5000", "actionSelect": "fault",
                                                                 "retryTimeOut": "0"}}
    props = {"name": "PaymentsAPI", "version": "v1", "context": "/payments", "policies": ["Unlimited"],
             "transport": ["https"], "enableSchemaValidation": True, "visibility": "PUBLIC",
             "endpointConfig": {"endpoint_type": "http", "production_endpoints": target, "sandbox_endpoints": target}}
    edge = "demo" + uuid.uuid4().hex
    part = ('--{e}\r\nContent-Disposition: form-data; name="{n}"{f}\r\nContent-Type: {t}\r\n\r\n{b}\r\n').format
    body = (part(e=edge, n="file", f='; filename="swagger.json"', t="application/json", b=contract())
            + part(e=edge, n="additionalProperties", f="", t="application/json", b=json.dumps(props))
            + f"--{edge}--\r\n").encode()
    return call("POST", "/api/am/publisher/v4/apis/import-openapi", body,
                {**auth, "Content-Type": f"multipart/form-data; boundary={edge}"})["id"]


def deploy_and_publish(auth, api):
    base = f"/api/am/publisher/v4/apis/{api}"
    if not call("GET", base + "/revisions?query=deployed:true", headers=auth).get("list"):
        rev = call("POST", base + "/revisions", {"description": "three-tier demo"}, auth)["id"]
        call("POST", f"{base}/deploy-revision?revisionId={rev}",
             [{"name": "Default", "vhost": "localhost", "displayOnDevportal": True}], auth)
    if call("GET", base, headers=auth)["lifeCycleStatus"] != "PUBLISHED":
        call("POST", f"/api/am/publisher/v4/apis/change-lifecycle?apiId={api}&action=Publish", None, auth)
    return True


def saved_keys():
    """The id and secret from an earlier start, if the gate still accepts them."""
    try:
        with open(OUT, encoding="utf-8") as f:
            k = json.load(f)
        call("POST", "/oauth2/token", b"grant_type=client_credentials", {
            **basic(f"{k['client_id']}:{k['client_secret']}"), "Content-Type": "application/x-www-form-urlencoded"})
        return k
    except (OSError, ValueError, KeyError, RuntimeError):
        return None


def subscribe(auth, api):
    dp = "/api/am/devportal/v3"
    retry("API visible in the Developer Portal", lambda: call("GET", f"{dp}/apis/{api}", headers=auth))
    apps = [a for a in call("GET", dp + "/applications?query=orbit-pay-app", headers=auth)["list"]
            if a["name"] == "orbit-pay-app"]
    for old in apps:
        call("DELETE", f"{dp}/applications/{old['applicationId']}", headers=auth, ok=(200, 204))
    app = call("POST", dp + "/applications", {"name": "orbit-pay-app", "throttlingPolicy": "Unlimited",
                                               "description": "The client app of the three-tier demo"}, auth)["applicationId"]
    call("POST", dp + "/subscriptions", {"applicationId": app, "apiId": api, "throttlingPolicy": "Unlimited"}, auth)
    keys = call("POST", f"{dp}/applications/{app}/generate-keys",
                {"keyType": "PRODUCTION", "keyManager": "Resident Key Manager",
                 "grantTypesToBeSupported": ["client_credentials"], "callbackUrl": "", "validityTime": 3600}, auth)
    return {"client_id": keys["consumerKey"], "client_secret": keys["consumerSecret"]}


def main():
    print("1. sign in to WSO2 API Manager", flush=True)
    auth = retry("sign in", sign_in)
    print("2. create the Payments API from its contract", flush=True)
    api = retry("create the API", lambda: create_api(auth), tries=5)
    print("3. deploy it on the gateway and publish it", flush=True)
    retry("deploy and publish", lambda: deploy_and_publish(auth, api), tries=8)
    print("4. register and subscribe the client app", flush=True)
    keys = saved_keys() or retry("subscribe the client app", lambda: subscribe(auth, api), tries=8)
    tmp = OUT + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keys, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)
    print("5. the client app's id and secret are ready", flush=True)


if __name__ == "__main__":
    main()
