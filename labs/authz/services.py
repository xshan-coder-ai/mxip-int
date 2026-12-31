"""Stand-ins for the authorization lab, loopback only (Python standard library).

:8094  backend  answers any call with {"backend": "reached", path, headers}; GET /__admin/calls returns how many it saw
:8093  idp      GET /jwks returns the public key of the lab identity provider (WORK/idp.key)
"""
import base64
import http.server
import json
import pathlib
import subprocess
import sys
import threading

WORK = pathlib.Path(sys.argv[1])
seen, lock = [], threading.Lock()


def jwks():
    out = subprocess.run(["openssl", "rsa", "-in", str(WORK / "idp.key"), "-noout", "-modulus"], capture_output=True, check=True)
    n = bytes.fromhex(out.stdout.decode().strip().split("=")[1])
    return {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": "authzlab-1", "e": "AQAB",
                      "n": base64.urlsafe_b64encode(n).rstrip(b"=").decode()}]}


class Base(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def answer(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


class Backend(Base):
    def drain(self):
        """Read the whole body: unread bytes would be taken for the next request on the same connection."""
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            while size := int(self.rfile.readline().split(b";")[0], 16):
                self.rfile.read(size + 2)
            while self.rfile.readline().strip():
                pass
        else:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def any(self):
        self.drain()
        with lock:
            if self.path == "/__admin/calls":
                return self.answer({"calls": len(seen)})
            seen.append(self.path)
        self.answer({"backend": "reached", "method": self.command, "path": self.path,
                     "headers": sorted(k.lower() for k in self.headers)})
    do_GET = do_POST = do_PUT = do_DELETE = any


class Idp(Base):
    def do_GET(self):
        self.answer(jwks())


if __name__ == "__main__":
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", 8093), Idp).serve_forever, daemon=True).start()
    http.server.ThreadingHTTPServer(("127.0.0.1", 8094), Backend).serve_forever()
