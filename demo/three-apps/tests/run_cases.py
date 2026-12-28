#!/usr/bin/env python3
"""Plays the cases on the page itself, in a real browser, the way the audience would: choose the case, watch it finish. For each
one it checks Orbit Pay's answer, the final answer, how often the bank moved money, and that nothing on the page overflows.

    run_cases.py [--url http://localhost:8700] [--shots DIR] [case ...]
"""
import argparse
import os
import pathlib
import sys
import time

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "screen"))
from cases import BY_ID, CASES                                                          # noqa: E402

OVERFLOW = """(tag) => { const o = [], d = document.documentElement;
  if (d.scrollHeight > innerHeight || d.scrollWidth > innerWidth || document.body.scrollHeight > innerHeight) o.push('the page scrolls');
  const r = document.querySelector('#stage > div'); if (r.scrollHeight > r.clientHeight + 1 || r.scrollWidth > r.clientWidth + 1) o.push('the page is too full');
  document.querySelectorAll('[data-fit]').forEach((x) => { if (x.scrollHeight > x.clientHeight + 1 || x.scrollWidth > x.clientWidth + 1) o.push(x.dataset.fit + ' ' + x.scrollHeight + '/' + x.clientHeight); });
  document.querySelectorAll('button').forEach((x) => { if (x.scrollWidth > x.clientWidth + 1) o.push('button ' + x.innerText); });
  document.querySelectorAll('[style*="height: 65px"],[style*="height: 34px"]').forEach((x) => { if (x.localName === 'div' && x.scrollHeight > x.clientHeight + 1) o.push('text "' + x.innerText.slice(0, 90) + '"'); });
  return o; }"""
TABS = [("Request", "Steps", "Accounts"), ("Get a token", "Token check", "Access"), ("Payments", "Clients", "Accounts"), ("Request", "Bank link", "Accounts")]


def play(page, case):
    """Chooses the case on the page and waits for its end. Returns (what the story says, seconds)."""
    t0, before = time.time(), page.evaluate("demo.run")
    if page.evaluate("demo.sel") == case["id"]:
        page.get_by_role("button", name="Play this case").click()
    else:
        page.locator("header select").select_option(case["id"])
    page.wait_for_function("(b) => (demo.run !== b || demo.error) && !demo.working", arg=before, timeout=150_000)
    if error := page.evaluate("demo.error"):
        raise AssertionError(f"the page says: {error}")
    page.wait_for_function("demo.story && demo.story.done && demo.i >= demo.steps.length - 1", timeout=200_000)
    page.wait_for_timeout(400)
    return page.evaluate("demo.story"), time.time() - t0


def problems(page, case, story):
    want, out = case["expect"], []
    said = story["ans"]["s"]
    if not said.startswith(str(want["status"])):
        out.append(f"answer {said}, expected {want['status']}")
    if want["code"] and want["code"] not in said:
        out.append(f"answer {said}, expected {want['code']}")
    if (story["fin"] or {}).get("t") != want["final"]:
        out.append(f"final answer {(story['fin'] or {}).get('t')}, expected {want['final']}")
    if story["moved"] is not None and story["moved"] != want["moved"]:
        out.append(f"money moved {story['moved']} times, expected {want['moved']}")
    if story["txn"] and story["moved"] is None:
        out.append("the bank's records are missing")
    for tabs in TABS:
        for name in tabs:
            page.get_by_role("button", name=name, exact=True).first.click()
        out += [f"{'/'.join(tabs)}: {x}" for x in page.evaluate(OVERFLOW, case["id"])]
    for name in TABS[0]:
        page.get_by_role("button", name=name, exact=True).first.click()
    return out


def main():
    a = argparse.ArgumentParser()
    a.add_argument("cases", nargs="*")
    a.add_argument("--url", default="http://localhost:8700")
    a.add_argument("--shots")
    a = a.parse_args()
    failed, errors = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROMIUM") or None)
        page = browser.new_page(viewport={"width": 1440, "height": 810})
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(a.url + "/?fast")
        page.wait_for_function("demo.ready", timeout=420_000)
        for case in [c for c in CASES if not a.cases or c["id"] in a.cases]:
            try:
                story, took = play(page, case)
                bad = problems(page, case, story)
            except Exception as e:                                              # noqa: BLE001  (one broken case must not hide the others)
                story, took, bad = page.evaluate("demo.story") or {"steps": [], "ans": None, "fin": None}, 0, [str(e).split("\n")[0]]
            print(f"{'ok    ' if not bad else 'FAILED'} {case['id']:<4} {case['name']:<38} {(story['ans'] or {}).get('s', '-'):<40} {(story['fin'] or {}).get('t', '-'):<10} {len(story['steps']):>2} steps {took:5.1f} s", flush=True)
            if bad or os.environ.get("TELL"):
                for x in bad:
                    print("         " + x)
                for s in story["steps"]:
                    print(f"           {s[0]:>4} > {s[1]:<4} {s[2]:<4} {s[3]} | {s[4]}")
                failed += [case["id"]] if bad else []
            if a.shots:
                os.makedirs(a.shots, exist_ok=True)
                page.screenshot(path=f"{a.shots}/{case['id']}.png")
        browser.close()
    for e in errors:
        print("PAGE ERROR", e)
    print(f"{len(failed)} failed: {' '.join(failed)}" if failed else "All cases ended as expected.")
    sys.exit(bool(failed or errors))


if __name__ == "__main__":
    main()
