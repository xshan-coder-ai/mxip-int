#!/usr/bin/env python3
"""Screenshots of the running demo's four screens. Usage: screenshots.py OUTPUT_DIR"""
import os
import sys

from playwright.sync_api import sync_playwright

out = sys.argv[1]
os.makedirs(out, exist_ok=True)


def play(page, sid, stops):
    """Runs one situation; saves the screen at the steps whose title contains a wanted text, and at the result."""
    page.goto("http://localhost:8700/")
    page.click(f"button[data-id={sid}]")
    left = dict(stops)
    page.wait_for_selector("#who.client, #who.middle, #who.bank", timeout=30_000)
    while True:
        page.wait_for_timeout(700)
        title = page.inner_text("#what")
        for text in [t for t in left if t in title]:
            page.screenshot(path=f"{out}/{left.pop(text)}.png")
        if page.query_selector(".checks"):
            page.screenshot(path=f"{out}/{sid}-result.png")
            return
        page.wait_for_selector("#next:not([disabled])", timeout=120_000)
        page.click("#next")


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 810})
    page.goto("http://localhost:8700/")
    page.wait_for_selector(".choices button")
    page.wait_for_timeout(1500)
    page.screenshot(path=f"{out}/stage-start.png")
    play(page, "normal", {"front gate checks": "normal-gate", "translates": "normal-translate", "moves the money": "normal-bank"})
    play(page, "refused", {"says no": "refused-bank"})
    play(page, "late", {"unknown": "late-unknown"})
    for name, port, size in (("client-app", 8701, (480, 900)), ("middle-tier", 8702, (1440, 1000)), ("bank-tier", 8703, (1440, 1000))):
        page.set_viewport_size({"width": size[0], "height": size[1]})
        page.goto(f"http://localhost:{port}/")
        page.wait_for_timeout(2500)
        page.screenshot(path=f"{out}/{name}.png")
    browser.close()
