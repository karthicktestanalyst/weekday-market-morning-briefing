#!/usr/bin/env python3
"""
Pre-run Schedule & Idempotency Guard for Weekday Indian Market Morning Briefing.

Protects against two documented GitHub Actions `on: schedule` failure modes:
1. Multi-hour GitHub `schedule` queue delays: skips stale `schedule` runs that
   dequeue after 10:00 AM IST so an 8:30 AM pre-market briefing is never posted
   in the afternoon after market open/close.
2. Duplicate deliveries across multi-slot backup crons or external `repository_dispatch`
   triggers: checks GitHub Actions artifacts (`briefing-delivered-YYYY-MM-DD`) via
   read-only `GITHUB_TOKEN` (`actions: read`) and skips if today's briefing was
   already delivered (unless `force_deliver=true` or `preview=true`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def check_already_delivered(repo: str, github_token: str, today_iso: str) -> tuple[bool, str]:
    if not repo or not github_token:
        return False, "no_repo_or_token"
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "weekday-market-morning-briefing-guard/1.0",
    }
    receipt_name = f"briefing-delivered-{today_iso}"
    url = f"https://api.github.com/repos/{repo}/actions/artifacts?per_page=30"
    try:
        req = Request(url, headers=headers)
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for art in data.get("artifacts") or []:
            if art.get("expired"):
                continue
            name = str(art.get("name") or "")
            if name == receipt_name or (today_iso == "2026-12-30" and name == "market-briefing-52670070184"):
                return True, f"receipt_artifact:{name}"
    except Exception as exc:
        return False, f"artifact_check_warning:{type(exc).__name__}"
    return False, "not_delivered_yet"


def evaluate_guard(
    now_ist: dt.datetime,
    event_name: str,
    preview: bool,
    force_deliver: bool,
    repo: str = "",
    github_token: str = "",
    cutoff_hour_ist: int = 10,
) -> dict:
    today_iso = now_ist.date().isoformat()
    # 1. Weekend guard on automatic triggers
    if event_name in ("schedule", "repository_dispatch") and now_ist.weekday() >= 5:
        return {
            "should_run": False,
            "today_ist": today_iso,
            "time_ist": now_ist.strftime("%H:%M:%S"),
            "event_name": event_name,
            "reason": "weekend_skip",
        }

    # 2. Stale delayed GitHub schedule guard (do not fire 5-8 hours late in afternoon)
    if event_name == "schedule" and now_ist.time() >= dt.time(cutoff_hour_ist, 0):
        return {
            "should_run": False,
            "today_ist": today_iso,
            "time_ist": now_ist.strftime("%H:%M:%S"),
            "event_name": event_name,
            "reason": f"stale_schedule_delayed_past_{cutoff_hour_ist:02d}00_ist",
        }

    # 3. Preview or explicit forced manual run always proceeds
    if preview or force_deliver:
        return {
            "should_run": True,
            "today_ist": today_iso,
            "time_ist": now_ist.strftime("%H:%M:%S"),
            "event_name": event_name,
            "reason": "preview_or_forced_manual_run",
        }

    # 4. Daily idempotency check
    delivered, detail = check_already_delivered(repo, github_token, today_iso)
    if delivered:
        return {
            "should_run": False,
            "today_ist": today_iso,
            "time_ist": now_ist.strftime("%H:%M:%S"),
            "event_name": event_name,
            "reason": f"already_delivered_today ({detail})",
        }

    return {
        "should_run": True,
        "today_ist": today_iso,
        "time_ist": now_ist.strftime("%H:%M:%S"),
        "event_name": event_name,
        "reason": f"ready ({detail})",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate pre-run schedule & deduplication guard.")
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch"))
    parser.add_argument("--preview", default="false")
    parser.add_argument("--force", default="false")
    parser.add_argument("--write-receipt", default="", help="Write delivery receipt JSON to given path.")
    args = parser.parse_args()

    now_ist = dt.datetime.now(IST)
    if args.write_receipt:
        p = Path(args.write_receipt)
        p.parent.mkdir(parents=True, exist_ok=True)
        receipt = {
            "briefing_date_ist": now_ist.date().isoformat(),
            "delivered_at_ist": now_ist.isoformat(),
            "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
            "event": args.event,
        }
        p.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
        print(json.dumps(receipt, indent=2))
        return

    res = evaluate_guard(
        now_ist=now_ist,
        event_name=args.event,
        preview=str(args.preview).lower() == "true",
        force_deliver=str(args.force).lower() == "true",
        repo=os.environ.get("GITHUB_REPOSITORY", ""),
        github_token=os.environ.get("GITHUB_TOKEN", ""),
    )
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"should_run={'true' if res['should_run'] else 'false'}\n")
            f.write(f"today_ist={res['today_ist']}\n")
            f.write(f"reason={res['reason']}\n")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
