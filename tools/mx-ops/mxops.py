#!/usr/bin/env python3
"""mxops: the operations CLI for MXTL's operations listener (P-015, M26). Runs in the mx-ops namespace, the only one
NetworkPolicy admits to mxtl:8081.

  mxops get PATH                   GET an operations read (breaks, DR register and site, CPR windows, sagas, files)
  mxops act PATH [BODY_FILE|-]     POST a four-eyes action; the body is a JSON file, "-" for stdin, or {} if omitted
  mxops probe                      NetworkPolicy self-check: the operations port must be open and the ledger's MI
                                   port closed from here (exit 0 only then)

Tokens come only from the environment, never from arguments (they would land in shell history, pod specs and
process lists): MXOPS_READ_TOKEN, MXOPS_OPERATOR_TOKEN, MXOPS_APPROVER_TOKEN, MXOPS_APPROVER2_TOKEN, or the same
names with _FILE naming a file that holds the token (a Secret volume refreshed by the operations IdP; tokens live at
most 15 min). Any argument that looks like a token is refused. Tokens are never printed.
Other settings: MXOPS_URL (default http://mxtl.mx-z3-core.svc:8081), MXOPS_LEDGER_PORT (the MI-only port probe
expects closed, default 8080), MXOPS_TIMEOUT (seconds, default 10).
Output: the response body on stdout, "HTTP <status>" on stderr; exit 0 on 2xx, 1 otherwise, 2 on usage errors.
"""
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

JWT_LIKE = re.compile(r"(^|[^A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
HEADERS = (("MXOPS_OPERATOR_TOKEN", "X-MX-Operator"), ("MXOPS_APPROVER_TOKEN", "X-MX-Approval"),
           ("MXOPS_APPROVER2_TOKEN", "X-MX-Approval-2"))


class Usage(Exception):
    pass


def token(name, env=os.environ):
    """The token in $NAME, else in the file $NAME_FILE (missing file = no token); None when neither is set."""
    v = env.get(name)
    if v:
        return v.strip()
    f = env.get(name + "_FILE")
    if f and os.path.isfile(f):
        with open(f) as fh:
            v = fh.read().strip()
        return v or None
    return None


def check_args(args):
    for a in args:
        if JWT_LIKE.search(a):
            raise Usage("tokens come from the environment (MXOPS_*_TOKEN or MXOPS_*_TOKEN_FILE), never from arguments")


def base(env=os.environ):
    return env.get("MXOPS_URL", "http://mxtl.mx-z3-core.svc:8081").rstrip("/")


def path_of(p):
    if not p.startswith("/v1/"):
        raise Usage("PATH must start with /v1/ (e.g. /v1/recon/breaks)")
    return p


def request(method, path, body=None, env=os.environ):
    headers = {"Accept": "application/json"}
    if method == "GET":
        t = token("MXOPS_READ_TOKEN", env)
        if t:
            headers["X-MX-Operator"] = t
    else:
        headers["Content-Type"] = "application/json"
        for var, header in HEADERS:
            t = token(var, env)
            if t:
                headers[header] = t
    req = urllib.request.Request(base(env) + path, data=body, method=method, headers=headers)
    timeout = float(env.get("MXOPS_TIMEOUT", "10"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def reachable(host, port, timeout=3.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe(env=os.environ):
    u = urllib.parse.urlsplit(base(env))
    host, ops = u.hostname, u.port or 80
    ledger = int(env.get("MXOPS_LEDGER_PORT", "8080"))
    result = {"host": host, "ops_port": ops, "ops": "open" if reachable(host, ops) else "blocked",
              "ledger_port": ledger, "ledger": "open" if reachable(host, ledger) else "blocked"}
    print(json.dumps(result))
    return 0 if result["ops"] == "open" and result["ledger"] == "blocked" else 3


def main(argv, env=os.environ, stdin=sys.stdin):
    try:
        check_args(argv)
        if not argv or argv[0] in ("-h", "--help", "help"):
            print(__doc__)
            return 0 if argv else 2
        cmd, rest = argv[0], argv[1:]
        if cmd == "probe" and not rest:
            return probe(env)
        if cmd == "get" and len(rest) == 1:
            status, out = request("GET", path_of(rest[0]), env=env)
        elif cmd == "act" and len(rest) in (1, 2):
            src = rest[1] if len(rest) == 2 else None
            body = b"{}" if src is None else (stdin.read().encode() if src == "-" else open(src, "rb").read())
            json.loads(body)                                   # refuse a malformed body before sending
            check_args([body.decode("utf-8", "replace")])     # nor a token pasted into the body
            status, out = request("POST", path_of(rest[0]), body, env)
        else:
            raise Usage("usage: mxops get PATH | mxops act PATH [BODY_FILE|-] | mxops probe")
    except Usage as e:
        print(f"mxops: {e}", file=sys.stderr)
        return 2
    except ValueError:
        print("mxops: the body is not JSON", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"mxops: {e.__class__.__name__}: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(out.decode("utf-8", "replace"))
    if out and not out.endswith(b"\n"):
        sys.stdout.write("\n")
    print(f"HTTP {status}", file=sys.stderr)
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
