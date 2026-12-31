"""Small client for the API Manager 4.7 REST APIs used by the authorization lab (Python standard library only)."""
import base64
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid

MGT = "https://localhost:9443"
GW = "https://localhost:8243"


def b64(text):
    return base64.b64encode(text.encode()).decode()


def claims(jwt, part=1):
    """Header (0) or payload (1) of a JWT, decoded without verification."""
    seg = jwt.split(".")[part]
    return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))


def call(*args, **kw):
    """(status, parsed body) of request()."""
    return request(*args, **kw)[:2]


def request(method, url, body=None, headers=None, cert=None, form=False):
    """(status, parsed body, response headers). `cert` = (certificate, key) presented as the TLS client certificate. Lab hosts only."""
    if urllib.parse.urlparse(url).hostname not in ("localhost", "127.0.0.1"):
        raise ValueError(f"lab hosts only: {url}")
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE      # the products' self-signed lab certificates
    if cert:
        ctx.load_cert_chain(*cert)
    headers = dict(headers or {})
    if form:
        data = urllib.parse.urlencode(body).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif isinstance(body, bytes) or body is None:
        data = body
    else:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=60) as r:
            status, raw, got = r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        status, raw, got = e.code, e.read(), e.headers
    try:
        return status, json.loads(raw), got
    except ValueError:
        return status, raw.decode(errors="replace"), got


def multipart(fields, files):
    """(body, content type) for the Publisher's file uploads. files: {field: (name, bytes)}"""
    boundary = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (name, data) in files.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                   f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


class Admin:
    """Calls the Publisher, Developer Portal and user store APIs as the lab's admin user."""

    SCOPES = ("apim:api_view apim:api_create apim:api_manage apim:api_publish apim:api_delete apim:shared_scope_manage "
              "apim:ep_certificates_add apim:client_certificates_add apim:client_certificates_view apim:subscribe "
              "apim:app_manage apim:sub_manage apim:api_key apim:admin apim:common_operation_policy_view")

    def __init__(self, user="admin", password="admin"):     # the products' own default lab account
        self.basic = "Basic " + b64(f"{user}:{password}")
        st, c = call("POST", f"{MGT}/client-registration/v0.17/register",
                     {"callbackUrl": "localhost", "clientName": "authz_lab_admin", "owner": user, "saasApp": True,
                      "grantType": "password refresh_token"}, {"Authorization": self.basic})
        self.expect(st, c, 200)
        st, t = call("POST", f"{MGT}/oauth2/token", {"grant_type": "password", "username": user, "password": password,
                                                     "scope": self.SCOPES},
                     {"Authorization": "Basic " + b64(f"{c['clientId']}:{c['clientSecret']}")}, form=True)
        self.expect(st, t, 200)
        self.auth = {"Authorization": f"Bearer {t['access_token']}"}

    @staticmethod
    def expect(status, body, *ok):
        if status not in ok:
            raise RuntimeError(f"HTTP {status} (expected {ok}): {json.dumps(body)[:600]}")
        return body

    def pub(self, method, path, body=None, ok=(200, 201), **kw):
        return self.expect(*call(method, f"{MGT}/api/am/publisher/v4{path}", body, {**self.auth, **kw.get("headers", {})}), *ok)

    def dev(self, method, path, body=None, ok=(200, 201)):
        return self.expect(*call(method, f"{MGT}/api/am/devportal/v3{path}", body, self.auth), *ok)

    def users(self, operation, body):
        """The user store admin service (SOAP): API Manager 4.7 ships no SCIM endpoint. Returns (status, raw XML)."""
        env = ('<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" xmlns:w="http://service.ws.um.carbon.wso2.org">'
               f"<s:Body><w:{operation}>{body}</w:{operation}></s:Body></s:Envelope>")
        return call("POST", f"{MGT}/services/RemoteUserStoreManagerService", env.encode(),
                    {"Authorization": self.basic, "Content-Type": "text/xml; charset=UTF-8", "SOAPAction": f"urn:{operation}"})

    def role(self, name):
        if "true" not in str(self.users("isExistingRole", f"<w:roleName>{name}</w:roleName>")[1]):
            self.expect(*self.users("addRole", f"<w:roleName>{name}</w:roleName>"), 200, 202)

    def user(self, name, password, *roles):
        """Create the user again, so that this run's password is the valid one."""
        if "true" in str(self.users("isExistingUser", f"<w:userName>{name}</w:userName>")[1]):
            self.expect(*self.users("deleteUser", f"<w:userName>{name}</w:userName>"), 200, 202)
        self.expect(*self.users("addUser", f"<w:userName>{name}</w:userName><w:credential>{password}</w:credential>"
                                + "".join(f"<w:roleList>{r}</w:roleList>" for r in roles)
                                + "<w:requirePasswordChange>false</w:requirePasswordChange>"), 200, 202)
