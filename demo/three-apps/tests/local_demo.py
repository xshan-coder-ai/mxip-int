#!/usr/bin/env python3
"""The demo without Docker: the real Orbit Pay, banks and screen, with a stand-in for MXIP (stand_in_mxip.py).
For the self-tests and for working on the page.   python3 tests/local_demo.py   then open http://localhost:8700"""
import importlib.util
import os
import pathlib
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "screen"), str(ROOT / "tests")]
import story                                                                     # noqa: E402
sys.modules["story_rules"] = story
import stand_in_mxip                                                             # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Demo:
    """All parts in one process. Ports count up from base: screen, Orbit Pay, MXIP, three banks,
    the gateway, the banks' partner doors."""

    def __init__(self, base=8700):
        p = [base + i for i in range(10)]
        self.url = f"http://127.0.0.1:{p[0]}"
        folder = tempfile.mkdtemp()
        os.environ.update(SLOW_SECONDS="9")
        self.banks, self.servers = {}, []
        for i, (code, name) in enumerate((("NGB", "Northgate Bank"), ("EBB", "Eastbridge Bank"), ("CVB", "Cedar Valley Bank"))):
            os.environ.update(BANK_CODE=code, BANK_NAME=name)
            app = load("bank_" + code, "banks/bank.py")
            bank, door, console = app.build(os.path.join(folder, code + ".db"), p[7 + i], p[3 + i])
            door.set(True)
            self.banks[code] = (bank, door)
            self.servers.append(console)
        self.middle = stand_in_mxip.Middle({c: f"http://127.0.0.1:{p[7 + i]}" for i, c in enumerate(self.banks)}, wait=7.0)
        self.servers += [stand_in_mxip.serve(self.middle, p[2], "console"), stand_in_mxip.serve(self.middle, p[6], "gate")]
        self.orbit = load("orbit", "orbit-pay/app.py")
        self.orbit.GATE, self.orbit.TOKEN_URL = f"http://127.0.0.1:{p[6]}", f"http://127.0.0.1:{p[6]}/oauth2/token"
        self.orbit.Handler.app = self.orbit.App(folder=folder)
        self.screen = load("screen", "screen/screen.py")
        self.screen.APPS.update({"Orbit Pay": f"http://127.0.0.1:{p[1]}", "MXIP": f"http://127.0.0.1:{p[2]}", **{c: f"http://127.0.0.1:{p[3 + i]}" for i, c in enumerate(self.banks)}})
        self.servers += [ThreadingHTTPServer(("127.0.0.1", p[1]), self.orbit.Handler), ThreadingHTTPServer(("127.0.0.1", p[0]), self.screen.Handler)]
        for s in (*self.servers[:3], *self.servers[-2:]):
            s.daemon_threads = True
            threading.Thread(target=s.serve_forever, daemon=True).start()
        threading.Thread(target=self.screen.keep_set_up, daemon=True).start()

    def ready(self, seconds=60):
        end = time.time() + seconds
        while not self.screen.director.setup["ready"] and time.time() < end:
            time.sleep(0.2)
        return self.screen.director.setup["ready"]


if __name__ == "__main__":
    demo = Demo()
    print("ready" if demo.ready() else "not ready", demo.url, flush=True)
    threading.Event().wait()
