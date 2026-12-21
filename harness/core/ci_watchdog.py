"""Nightly watchdog: GitHub runs scheduled workflows late or skips them under load. Run by a second, later cron of the
harness workflow, this checks that a scheduled harness run was created in the last N hours (queued, running or
done). If none was, it starts one by workflow dispatch and says so in the job log and summary.

Usage: ci_watchdog.py --repo OWNER/REPO --workflow FILE --ref BRANCH [--max-age-hours 26] [--mode nightly]
                      [--exclude-title TITLE] [--dry-run]
Needs GH_TOKEN (the job's GITHUB_TOKEN with actions: write) for the dispatch; reading runs of a public repository
works without it. Exit 0 when a run exists or was dispatched, 1 when the dispatch failed, 2 on bad arguments."""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.request

API = "https://api.github.com"


def missed(runs, now, max_age_hours, exclude_title=None):
    """True when no scheduled run (other than the watchdog's own, told apart by its title) was created in the window."""
    since = now - dt.timedelta(hours=max_age_hours)
    for r in runs:
        if r.get("event") != "schedule" or (exclude_title and r.get("display_title") == exclude_title):
            continue
        created = dt.datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
        if created >= since:
            return False
    return True


def call(method, path, token=None, body=None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return json.loads(data) if data else {}


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--ref", default="main")
    ap.add_argument("--max-age-hours", type=float, default=26)
    ap.add_argument("--mode", default="nightly")
    ap.add_argument("--exclude-title")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    token = os.environ.get("GH_TOKEN")
    runs = call("GET", f"/repos/{a.repo}/actions/workflows/{a.workflow}/runs?event=schedule&per_page=30", token)
    now = dt.datetime.now(dt.timezone.utc)
    if not missed(runs.get("workflow_runs", []), now, a.max_age_hours, a.exclude_title):
        print(f"watchdog: a scheduled {a.workflow} run was created in the last {a.max_age_hours:g} h; nothing to do")
        return 0
    msg = f"no scheduled {a.workflow} run was created in the last {a.max_age_hours:g} h (GitHub skipped or delayed it)"
    if a.dry_run:
        print(f"::warning title=Nightly missed::{msg}; dry run, not dispatched")
        return 0
    try:
        call("POST", f"/repos/{a.repo}/actions/workflows/{a.workflow}/dispatches", token,
             {"ref": a.ref, "inputs": {"mode": a.mode}})
    except Exception as e:  # noqa: BLE001
        print(f"::error title=Nightly missed::{msg}; the dispatch failed: {e}")
        return 1
    print(f"::warning title=Nightly missed::{msg}; started one by workflow dispatch (mode {a.mode}, ref {a.ref})")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"### Nightly watchdog\n\n{msg}. Started one by workflow dispatch (mode `{a.mode}`).\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
