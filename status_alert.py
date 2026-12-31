#!/usr/bin/env python3
"""
Isolated Operational Status & Failure Alerter for Weekday Market Morning Briefing.

Uses dedicated encrypted secrets (`ALERT_TELEGRAM_BOT_TOKEN`, `ALERT_TELEGRAM_CHAT_ID`,
optional `ALERT_TELEGRAM_BOT_ID`) completely separate from the main report bot.
Never logs tokens, bot handles, chat IDs, or private URLs.
Safely skips (exit 0) if alert secrets are not yet configured.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _api_get(token: str, method: str, params: dict[str, str] | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    if params:
        url += "?" + urlencode(params)
    with urlopen(url, timeout=20) as resp:
        data = json.load(resp)
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} returned ok=false.")
    return data["result"]


def _send_html(token: str, chat_id: str, text: str) -> int:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": '{"is_disabled":true}',
    }).encode("utf-8")
    with urlopen(url, data=data, timeout=25) as resp:
        res = json.load(resp)
    mid = res.get("result", {}).get("message_id")
    if not res.get("ok") or not mid:
        raise RuntimeError("Alert bot did not return a confirmed message_id.")
    return int(mid)


def build_status_message(
    date_ist: str,
    event_name: str,
    job_status: str,
    should_run: str,
    guard_reason: str,
    failed_step: str,
    run_id: str,
    run_url: str,
    pdf_sent: str,
) -> str | None:
    if should_run == "false" and job_status == "success":
        # Silent on expected duplicate backup-slot or weekend skips
        return None
    ts = dt.datetime.now(IST).strftime("%H:%M IST")
    if job_status == "success":
        pdf_lbl = "Sent" if pdf_sent == "success" else "Skipped"
        return (
            f"<b>✅ Morning Briefing OK — {html.escape(date_ist)}</b>\n"
            f"Time: {ts} | Trigger: <code>{html.escape(event_name)}</code>\n"
            f"Delivery: {pdf_lbl} | Run: #{html.escape(run_id)}"
        )
    step_lbl = failed_step or "unknown"
    link_line = f"\nLogs: {html.escape(run_url)}" if run_url else ""
    return (
        f"<b>🚨 Morning Briefing {html.escape(job_status.upper())} — {html.escape(date_ist)}</b>\n"
        f"Time: {ts} | Trigger: <code>{html.escape(event_name)}</code>\n"
        f"Stage: <code>{html.escape(step_lbl)}</code> | Run: #{html.escape(run_id)}"
        f"{link_line}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Send isolated status/failure alert via secondary Telegram bot.")
    parser.add_argument("--test", action="store_true", help="Send a short test alert verifying alert bot setup.")
    parser.add_argument("--job-status", default=os.environ.get("JOB_STATUS", "success"))
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "workflow_dispatch"))
    parser.add_argument("--date-ist", default=dt.datetime.now(IST).date().isoformat())
    parser.add_argument("--should-run", default=os.environ.get("SHOULD_RUN", "true"))
    parser.add_argument("--guard-reason", default=os.environ.get("GUARD_REASON", ""))
    parser.add_argument("--failed-step", default=os.environ.get("FAILED_STEP", ""))
    parser.add_argument("--pdf-sent", default=os.environ.get("DELIVER_OUTCOME", ""))
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "local"))
    parser.add_argument("--run-url", default="")
    args = parser.parse_args()

    token = os.environ.get("ALERT_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("ALERT_TELEGRAM_CHAT_ID", "").strip()
    expected_bot_id = os.environ.get("ALERT_TELEGRAM_BOT_ID", "").strip()

    if not token or not chat_id:
        print(json.dumps({"status": "skipped_unconfigured"}))
        return

    try:
        me = _api_get(token, "getMe")
        if not me.get("is_bot"):
            raise RuntimeError("Alert token is not a bot.")
        if expected_bot_id and str(me.get("id", "")) != expected_bot_id:
            raise RuntimeError("ALERT_TELEGRAM_BOT_ID mismatch.")
        _api_get(token, "getChat", {"chat_id": chat_id})

        if args.test:
            msg = (
                f"<b>🔔 Alert Bot Connected — {html.escape(args.date_ist)}</b>\n"
                f"Separate monitoring channel verified for Morning Briefing status &amp; failure alerts."
            )
        else:
            msg = build_status_message(
                date_ist=args.date_ist,
                event_name=args.event,
                job_status=args.job_status,
                should_run=args.should_run,
                guard_reason=args.guard_reason,
                failed_step=args.failed_step,
                run_id=args.run_id,
                run_url=args.run_url,
                pdf_sent=args.pdf_sent,
            )
        if not msg:
            print(json.dumps({"status": "skipped_non_delivery_slot", "reason": args.guard_reason}))
            return
        mid = _send_html(token, chat_id, msg)
        print(json.dumps({"status": "alert_sent", "alert_message_id": mid}))
    except HTTPError as err:
        print(json.dumps({"status": "alert_error", "http_status": err.code}))
        raise SystemExit(1) from None
    except (URLError, RuntimeError) as err:
        print(json.dumps({"status": "alert_error", "detail": str(err)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
