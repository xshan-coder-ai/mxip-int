"""Unit tests for mxops (M26): tokens only from the environment (or files it names), right headers per command,
token-like arguments and bodies refused, exit codes, probe posture."""
import contextlib
import http.server
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mxops  # noqa: E402

JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJvcHMuYSJ9.c2lnbmF0dXJlc2lnbmF0dXJl"
SEEN = []


class Handler(http.server.BaseHTTPRequestHandler):
    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        SEEN.append((self.command, self.path, self.headers, body))   # case-insensitive
        code = 200 if self.headers.get("X-MX-Operator") else 401
        out = json.dumps({"ok": code == 200}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = _answer

    def log_message(self, *a):
        pass


class Mxops(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def run_cli(self, argv, env, stdin=""):
        SEEN.clear()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mxops.main(argv, env=dict(env, MXOPS_URL=self.url), stdin=io.StringIO(stdin))
        return code, out.getvalue(), err.getvalue()

    def test_get_sends_the_read_token_only(self):
        code, out, err = self.run_cli(["get", "/v1/dr/site"], {"MXOPS_READ_TOKEN": "R", "MXOPS_OPERATOR_TOKEN": "O"})
        self.assertEqual(code, 0)
        method, path, headers, _ = SEEN[0]
        self.assertEqual((method, path, headers.get("X-MX-Operator")), ("GET", "/v1/dr/site", "R"))
        self.assertNotIn("X-MX-Approval", headers)
        self.assertIn("HTTP 200", err)
        self.assertNotIn("R", err.replace("HTTP", ""))

    def test_act_sends_operator_and_approvers_from_files(self):
        with tempfile.TemporaryDirectory() as d:
            for k, v in (("op", "O1"), ("ap", "A1"), ("ap2", "A2")):
                open(os.path.join(d, k), "w").write(v + "\n")
            env = {"MXOPS_OPERATOR_TOKEN_FILE": os.path.join(d, "op"), "MXOPS_APPROVER_TOKEN_FILE": os.path.join(d, "ap"),
                   "MXOPS_APPROVER2_TOKEN_FILE": os.path.join(d, "ap2"), "MXOPS_READ_TOKEN": "R",
                   "MXOPS_READ_TOKEN_FILE": os.path.join(d, "missing")}
            code, _, _ = self.run_cli(["act", "/v1/recon/breaks/7/write-off/approve", "-"], env, stdin='{"note":"x"}')
        self.assertEqual(code, 0)
        method, path, headers, body = SEEN[0]
        self.assertEqual(method, "POST")
        self.assertEqual((headers["X-MX-Operator"], headers["X-MX-Approval"], headers["X-MX-Approval-2"]), ("O1", "A1", "A2"))
        self.assertEqual(json.loads(body), {"note": "x"})

    def test_no_token_means_no_header_and_exit_1_on_refusal(self):
        code, out, err = self.run_cli(["act", "/v1/recon/breaks/7/acknowledge"], {})
        self.assertEqual(code, 1)
        self.assertNotIn("X-MX-Operator", SEEN[0][2])
        self.assertEqual(SEEN[0][3], b"{}")
        self.assertIn("HTTP 401", err)

    def test_tokens_in_arguments_or_bodies_are_refused(self):
        for argv in (["get", "/v1/dr/site", JWT], ["get", "/v1/dr/site?t=" + JWT], [JWT]):
            code, _, err = self.run_cli(argv, {})
            self.assertEqual(code, 2, argv)
            self.assertIn("never from arguments", err)
        code, _, _ = self.run_cli(["act", "/v1/cpr/windows", "-"], {}, stdin=json.dumps({"approval": JWT}))
        self.assertEqual(code, 2)
        self.assertEqual(SEEN, [])                                  # nothing was sent

    def test_usage_errors(self):
        self.assertEqual(self.run_cli(["get", "recon/breaks"], {})[0], 2)
        self.assertEqual(self.run_cli(["act", "/v1/cpr/windows", "-"], {}, stdin="not json")[0], 2)
        self.assertEqual(self.run_cli(["delete", "/v1/x"], {})[0], 2)
        self.assertEqual(self.run_cli([], {})[0], 2)

    def test_probe_wants_ops_open_and_ledger_closed(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        free = closed.getsockname()[1]
        closed.close()                                              # nothing listens there now
        port = self.srv.server_address[1]
        code, out, _ = self.run_cli(["probe"], {"MXOPS_LEDGER_PORT": str(free)})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["ledger"], "blocked")
        code, out, _ = self.run_cli(["probe"], {"MXOPS_LEDGER_PORT": str(port)})
        self.assertEqual(code, 3)                                   # the MI port answering is a policy failure


if __name__ == "__main__":
    unittest.main()
