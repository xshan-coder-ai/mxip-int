#!/usr/bin/env python3
"""Runs once after WSO2 API Manager starts, using its public admin APIs. The five steps can also be done by hand in the
Publisher and Developer Portal (https://localhost:9443/publisher and /devportal):

    1. sign in to the admin APIs
    2. create the Payments API from the platform's own OpenAPI contract, pointing at MI
    3. deploy it on the gateway and publish it
    4. create two groups of client owners, "may pay" and "may only read", and a limit of 20 requests a minute
    5. register the Orbit Pay app, issue its id and secret, and write them where the client tier reads them

Safe to run again: the API is reused, and so are the app's id and secret while they still work. If they do not (API Manager
does not hand out an old secret again), the app is registered anew.
Difference from production: no client certificates (mutual TLS).

Permissions: the contract asks for payments:write to pay and payments:read to read. API Manager gives a permission to a
client only if the client's owner has the matching role, so each client is owned by one of the two groups above.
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
SCOPES = ("apim:api_view apim:api_create apim:api_publish apim:tier_view apim:tier_manage apim:admin "
          "apim:subscription_view apim:subscription_block")
OWNER_SCOPES = "apim:subscribe apim:app_manage apim:sub_manage apim:api_view"
PERMISSIONS = {"payments:write": "mx-pay", "payments:read": "mx-read"}              # permission -> role
OWNERS = {"pay": ("clients-may-pay", ["mx-pay", "mx-read"]), "read": ("clients-may-read", ["mx-read"])}
LIMITS = {"trial": "Trial20PerMinute", "none": "Unlimited"}
DP = "/api/am/devportal/v3"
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


def sign_in(user="admin", password="admin", scopes=SCOPES):
    app = call("POST", "/client-registration/v0.17/register",
               {"callbackUrl": "https://localhost", "clientName": "demo_setup", "owner": "admin",
                "grantType": "client_credentials password refresh_token", "saasApp": True}, basic(ADMIN))
    form = urllib.parse.urlencode({"grant_type": "password", "username": user, "password": password, "scope": scopes})
    token = call("POST", "/oauth2/token", form.encode(), {**basic(f"{app['clientId']}:{app['clientSecret']}"),
                 "Content-Type": "application/x-www-form-urlencoded"})
    return {"Authorization": "Bearer " + token["access_token"]}


def owner(kind):
    """Signed in as the owner of clients that may pay, or may only read."""
    return sign_in(OWNERS[kind][0], os.environ["CLIENT_OWNER_PW"], OWNER_SCOPES)


def users(action, body):
    """API Manager's user store speaks SOAP only."""
    ns = "http://service.ws.um.carbon.wso2.org"
    xml = (f'<e:Envelope xmlns:e="http://schemas.xmlsoap.org/soap/envelope/" xmlns:s="{ns}"><e:Body><s:{action}>{body}</s:{action}>'
           "</e:Body></e:Envelope>")
    req = urllib.request.Request(APIM + "/services/RemoteUserStoreManagerService", data=xml.encode(), headers={
        **basic(ADMIN), "Content-Type": "text/xml", "SOAPAction": "urn:" + action})
    try:
        with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
            return r.read().decode()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{action}: HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:300]}") from e


def create_owners():
    for role in PERMISSIONS.values():
        if ">true<" not in users("isExistingRole", f"<s:roleName>{role}</s:roleName>"):
            users("addRole", f"<s:roleName>{role}</s:roleName>")
    for name, roles in OWNERS.values():
        if ">true<" not in users("isExistingUser", f"<s:userName>{name}</s:userName>"):
            users("addUser", f"<s:userName>{name}</s:userName><s:credential>{os.environ['CLIENT_OWNER_PW']}</s:credential>"
                  + "".join(f"<s:roleList>{x}</s:roleList>" for x in [*roles, "Internal/subscriber"])
                  + "<s:requirePasswordChange>false</s:requirePasswordChange>")
    return True


def create_limit(auth):
    base = "/api/am/admin/v4/throttling/policies/subscription"
    if not any(p["policyName"] == LIMITS["trial"] for p in call("GET", base, headers=auth)["list"]):
        call("POST", base, {"policyName": LIMITS["trial"], "displayName": "Trial, 20 requests a minute",
                            "description": "20 requests a minute", "billingPlan": "FREE", "stopOnQuotaExceed": True,
                            "subscriberCount": 0, "graphQLMaxComplexity": 0, "graphQLMaxDepth": 0,
                            "defaultLimit": {"type": "REQUESTCOUNTLIMIT",
                                             "requestCount": {"timeUnit": "min", "unitTime": 1, "requestCount": 20}}}, auth)
    return True


def contract():
    """The platform's real contract. Its permissions are set on the API afterwards, tied to our two roles."""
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
    props = {"name": "PaymentsAPI", "version": "v1", "context": "/payments", "policies": list(LIMITS.values()),
             "transport": ["https"], "enableSchemaValidation": True, "visibility": "PUBLIC",
             "endpointConfig": {"endpoint_type": "http", "production_endpoints": target, "sandbox_endpoints": target}}
    edge = "demo" + uuid.uuid4().hex
    part = ('--{e}\r\nContent-Disposition: form-data; name="{n}"{f}\r\nContent-Type: {t}\r\n\r\n{b}\r\n').format
    body = (part(e=edge, n="file", f='; filename="swagger.json"', t="application/json", b=contract())
            + part(e=edge, n="additionalProperties", f="", t="application/json", b=json.dumps(props))
            + f"--{edge}--\r\n").encode()
    return call("POST", "/api/am/publisher/v4/apis/import-openapi", body,
                {**auth, "Content-Type": f"multipart/form-data; boundary={edge}"})["id"]


def set_permissions(auth, api):
    """Pay needs payments:write, read needs payments:read. True if something had to change."""
    path = f"/api/am/publisher/v4/apis/{api}"
    a = call("GET", path, headers=auth)
    if {s["scope"]["name"] for s in a.get("scopes", [])} == set(PERMISSIONS) and set(a["policies"]) == set(LIMITS.values()):
        return False
    a["policies"] = list(LIMITS.values())
    a["scopes"] = [{"scope": {"name": n, "displayName": n, "description": n, "bindings": [role]}, "shared": False}
                   for n, role in PERMISSIONS.items()]
    for op in a["operations"]:
        op["scopes"] = ["payments:write" if op["verb"].upper() == "POST" else "payments:read"]
    call("PUT", path, a, auth)
    return True


def deploy_and_publish(auth, api):
    base = f"/api/am/publisher/v4/apis/{api}"
    changed = set_permissions(auth, api)
    if changed or not call("GET", base + "/revisions?query=deployed:true", headers=auth).get("list"):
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
        return k if "payments:write" in token(k["client_id"], k["client_secret"]).get("scope", "").split() else None
    except (OSError, ValueError, KeyError, RuntimeError):
        return None


def token(client_id, secret):
    return call("POST", "/oauth2/token", b"grant_type=client_credentials&scope=payments:write+payments:read", {
        **basic(f"{client_id}:{secret}"), "Content-Type": "application/x-www-form-urlencoded"})


def api_id(auth):
    return next(a["id"] for a in call("GET", DP + "/apis?query=name:PaymentsAPI", headers=auth)["list"] if a["name"] == "PaymentsAPI")


def new_client(auth, name, description, limit):
    """Application, subscription, id and secret: what registering a client means in API Manager."""
    app = call("POST", DP + "/applications", {"name": name, "throttlingPolicy": "Unlimited", "description": description}, auth)["applicationId"]
    sub = call("POST", DP + "/subscriptions", {"applicationId": app, "apiId": api_id(auth), "throttlingPolicy": LIMITS[limit]}, auth)
    keys = call("POST", f"{DP}/applications/{app}/generate-keys",
                {"keyType": "PRODUCTION", "keyManager": "Resident Key Manager",
                 "grantTypesToBeSupported": ["client_credentials"], "callbackUrl": "", "validityTime": 3600}, auth)
    return {"app": app, "subscription": sub["subscriptionId"], "keys": keys["keyMappingId"],
            "client_id": keys["consumerKey"], "client_secret": keys["consumerSecret"]}


def register_orbit_pay():
    auth = owner("pay")
    for old in call("GET", DP + "/applications?query=orbit-pay-app", headers=auth)["list"]:
        if old["name"] == "orbit-pay-app":
            call("DELETE", f"{DP}/applications/{old['applicationId']}", headers=auth, ok=(200, 204))
    made = new_client(auth, "orbit-pay-app", "The client app of the three-tier demo", "none")
    return {k: made[k] for k in ("client_id", "client_secret")}


def main():
    print("1. sign in to WSO2 API Manager", flush=True)
    auth = retry("sign in", sign_in)
    retry("client owners", create_owners, tries=5)
    retry("request limit", lambda: create_limit(auth), tries=5)
    print("2. create the Payments API from its contract", flush=True)
    api = retry("create the API", lambda: create_api(auth), tries=5)
    print("3. deploy it on the gateway and publish it", flush=True)
    retry("deploy and publish", lambda: deploy_and_publish(auth, api), tries=8)
    print("4. register the Orbit Pay app", flush=True)
    keys = saved_keys() or retry("register the client app", register_orbit_pay, tries=10)
    tmp = OUT + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keys, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, OUT)
    print("5. the client app's id and secret are ready", flush=True)


if __name__ == "__main__":
    main()
