#!/usr/bin/env python3
"""Takes the handbook's pictures from the running page.   pictures.py [--url http://localhost:8700]"""
import argparse
import os
import pathlib
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from run_cases import BY_ID, play                                                # noqa: E402

OUT = pathlib.Path(__file__).resolve().parents[1] / "handbook-images"
PICTURES = [("ok", "paid", ()), ("t5", "expired-token", ("Token check",)), ("a1", "get-a-token", ("Get a token",)), ("m4", "bank-refuses-mxip", ("Bank link", "Access")), ("b9", "lost-answer", ()), ("r5", "clients", ("Clients",))]

if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--url", default="http://localhost:8700")
    a = a.parse_args()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
        page = browser.new_page(viewport={"width": 1440, "height": 810})
        page.goto(a.url + "/?fast")
        page.wait_for_function("demo.ready", timeout=420_000)
        for cid, name, tabs in PICTURES:
            for t in ("Request", "Steps", "Accounts", *tabs):
                page.get_by_role("button", name=t, exact=True).first.click()
            play(page, BY_ID[cid])
            for t in tabs:
                page.get_by_role("button", name=t, exact=True).first.click()
            page.wait_for_timeout(900)
            page.screenshot(path=OUT / f"{name}.png")
            print(name, flush=True)
            for t in ("Request", "Steps", "Accounts"):
                page.get_by_role("button", name=t, exact=True).first.click()
        browser.close()
