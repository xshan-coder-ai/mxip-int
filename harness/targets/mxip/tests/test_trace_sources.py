"""MXIP trace adapter against MXIP's real mocks: the NGB, CPR and Orbit Pay mocks are started from the SUT (plain
Python, no Docker), sent real requests, then read through target.yaml's trace sources. Also maps rows shaped like the
ledger journal and toxiproxy's /proxies. Proves the mappings fit the real record shapes and leak no bodies."""
import hashlib
import hmac
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

import yaml

TARGET = pathlib.Path(__file__).resolve().parents[1]
CORE = TARGET.parent.parent / "core"
sys.path.insert(0, str(CORE))
import lint  # noqa: E402
import tracer  # noqa: E402

CTX = {"run": "r1", "iteration": 1, "stack": "e2e-main"}
KEY = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def post(url, body, headers=None):
    req = urllib.request.Request(url, data=body.encode(), headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


class MxipTraceSourcesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = lint.Target(TARGET)
        cls.sources = {s["name"]: s for s in cls.t.cfg["trace"]["sources"]}
        cls.procs, cls.ports = [], {}
        for name, script, env in (("ngb", "mocks/ngb/ngb_mock.py", {"LATE_REPLY_SECONDS": "0", "SETTLEMENT_DIR": tempfile.mkdtemp()}),
                                  ("cpr", "mocks/cpr/cpr_mock.py", {"SLOW_SECONDS": "0"}),
                                  ("orbitpay", "mocks/orbitpay/orbitpay_mock.py", {"WEBHOOK_KEYS": KEY})):
            port = free_port()
            p = subprocess.Popen([sys.executable, str(cls.t.sut / script)], env=dict(os.environ, PORT=str(port), **env),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cls.procs.append(p)
            cls.ports[name] = port
        for name, port in cls.ports.items():
            for _ in range(100):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/__admin/health", timeout=1)
                    break
                except Exception:
                    time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        for p in cls.procs:
            p.terminate()
            p.wait(timeout=10)

    def source(self, name, port):
        s = dict(self.sources[name])
        s["url"] = s["url"].replace(s["url"].split("/")[2], f"localhost:{port}")
        return s

    def test_ngb_calls(self):
        port = self.ports["ngb"]
        submit = ('<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" xmlns:ngb="urn:example:ngb:corebank:v1">'
                  '<soap:Body><ngb:SubmitTransferRequest><ngb:EndToEndId>MXE01TRACE</ngb:EndToEndId>'
                  '<ngb:Amount currency="IQD">1000</ngb:Amount><ngb:CreditorAccount>NGB0012345678</ngb:CreditorAccount>'
                  '</ngb:SubmitTransferRequest></soap:Body></soap:Envelope>')
        inquiry = submit.replace("SubmitTransferRequest", "GetTransferStatusRequest")
        self.assertEqual(post(f"http://127.0.0.1:{port}/CoreBank/TransferService", submit, {"Content-Type": "application/soap+xml"}), 200)
        post(f"http://127.0.0.1:{port}/CoreBank/TransferService", inquiry, {"Content-Type": "application/soap+xml"})
        c = tracer.Collector({}, self.t.sut, self.t.lab_hosts, "r1")
        c.read(self.source("ngb-calls", port), CTX)
        evs = sorted((e for e in c.events if e["source"] == "ngb-calls"), key=lambda e: e["event"] != "SubmitTransfer")
        self.assertEqual(sorted(e["event"] for e in evs), ["Inquiry", "SubmitTransfer"], c.stats)
        self.assertEqual((evs[0]["e2e"], evs[0]["txn"], evs[0]["to"]), ("MXE01TRACE", "01TRACE", "ngb-mock"))
        self.assertEqual(evs[0]["detail"], {"status": 200})
        self.assertNotIn("CreditorAccount", json.dumps(evs))
        stats = self.source("ngb-in-flight", port)
        c.read(stats, CTX)
        sample = [e for e in c.events if e["source"] == "ngb-in-flight"][0]
        self.assertEqual(sample["kind"], "sample")
        self.assertIn("max_in_flight", sample["detail"])

    def test_cpr_calls(self):
        port = self.ports["cpr"]
        body = ('<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><cpr:QuoteFee '
                'xmlns:cpr="urn:example:cpr"><cpr:PermitId>P-TRACE-1</cpr:PermitId></cpr:QuoteFee></soap:Body></soap:Envelope>')
        post(f"http://127.0.0.1:{port}/cpr/PermitService", body, {"Content-Type": "text/xml"})
        c = tracer.Collector({}, self.t.sut, self.t.lab_hosts, "r1")
        c.read(self.source("cpr-calls", port), CTX)
        evs = [e for e in c.events if e["source"] == "cpr-calls"]
        self.assertTrue(evs, c.stats)
        self.assertEqual(evs[-1]["detail"].get("permit_id"), "P-TRACE-1")
        self.assertEqual(evs[-1]["component"], "cpr-mock")

    def test_webhooks(self):
        port = self.ports["orbitpay"]
        raw = json.dumps({"event_id": "ev-1", "sequence": 1, "mx_txn_id": "01WEB", "status": "COMPLETED"})
        ts = str(int(time.time()))
        sig = hmac.new(bytes.fromhex(KEY), ts.encode() + b"." + raw.encode(), hashlib.sha256).hexdigest()
        st = post(f"http://127.0.0.1:{port}/orbit-pay/webhooks", raw,
                  {"Content-Type": "application/json", "X-MX-Timestamp": ts, "X-MX-Signature": f"v1={sig}", "X-MX-Event-Id": "ev-1"})
        self.assertEqual(st, 200)
        c = tracer.Collector({}, self.t.sut, self.t.lab_hosts, "r1")
        c.read(self.source("webhooks", port), CTX)
        ev = [e for e in c.events if e["source"] == "webhooks"][0]
        self.assertEqual((ev["txn"], ev["e2e"], ev["state"], ev["event"]), ("01WEB", "MXE01WEB", "COMPLETED", "webhook_attempt"))
        self.assertIs(ev["detail"]["signature_ok"], True)
        self.assertNotIn(sig, json.dumps(ev))

    def test_journal_and_fault_shapes(self):
        row = {"id": 12, "mx_txn_id": "01J", "entry_type": "OUTCOME_AMBIGUOUS", "from_state": "SUBMITTING",
               "to_state": "UNKNOWN", "claim_version": 1, "ms": int(time.time() * 1000)}
        ev = tracer.to_event(self.sources["journal"], row, CTX, 0)
        self.assertEqual((ev["kind"], ev["event"], ev["state"], ev["txn"], ev["e2e"]), ("state", "OUTCOME_AMBIGUOUS", "UNKNOWN", "01J", "MXE01J"))
        self.assertEqual(ev["detail"], {"from_state": "SUBMITTING", "claim_version": 1})
        proxy = {"_key": "ngb", "name": "ngb", "enabled": True, "listen": "[::]:8189",
                 "toxics": [{"name": "reply_lost", "type": "timeout", "attributes": {"timeout": 0}}]}
        ev = tracer.to_event(self.sources["faults"], proxy, CTX, 1)
        self.assertEqual((ev["kind"], ev["level"], ev["to"]), ("fault", "tcp", "ngb"))
        self.assertEqual(ev["detail"]["toxics"], ["reply_lost"])

    def test_every_source_is_lab_only_and_valid(self):
        for s in self.sources.values():
            if s["type"] == "http":
                host = s["url"].split("/")[2].split(":")[0]
                self.assertIn(host, self.t.lab_hosts, s["name"])
            self.assertIn(s.get("when", "checkpoint"), ("checkpoint", "poll"))


if __name__ == "__main__":
    unittest.main()
