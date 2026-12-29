#!/usr/bin/env python3
"""
Validated Publication Webhook Publisher for Weekday Indian Market Morning Briefing.
Enforces strict JSON schema, SHA-256 digest verification, HTTPS-only production URLs,
Idempotency-Key headers, and optional Bearer token authentication.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

REQUIRED_KEYS = {
    "schema_version",
    "event",
    "run_id",
    "generated_at_ist",
    "briefing_date_ist",
    "prior_eod_date",
    "is_market_holiday",
    "indices",
    "pivots",
    "zones",
    "triggers",
    "markdown_en",
    "markdown_ta",
    "markdown_full",
    "sha256_digest",
}


def validate_payload(payload: dict) -> str:
    missing = sorted(REQUIRED_KEYS - set(payload.keys()))
    if missing:
        raise ValueError(f"Publication payload missing required keys: {', '.join(missing)}")
    if payload["event"] != "market_briefing.published":
        raise ValueError(f"Unexpected event type: {payload['event']}")
    computed = hashlib.sha256(payload["markdown_full"].encode("utf-8")).hexdigest()
    if computed != payload["sha256_digest"]:
        raise ValueError("SHA-256 digest mismatch between markdown_full and sha256_digest.")
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        if sym not in payload["pivots"]:
            raise ValueError(f"Missing pivots for {sym}")
        if sym not in payload["zones"]:
            raise ValueError(f"Missing zones for {sym}")
    return computed


def validate_webhook_url(url: str, allow_localhost_test: bool = False) -> None:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.netloc:
        return
    if allow_localhost_test and parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return
    raise ValueError(
        "PUBLICATION_WEBHOOK_URL must be a valid https:// URL (local http://127.0.0.1 allowed only with --allow-localhost-test)."
    )


def publish(
    payload_path: Path,
    webhook_url: str,
    webhook_token: str = "",
    allow_localhost_test: bool = False,
    timeout: int = 30,
) -> dict:
    raw_text = payload_path.read_text(encoding="utf-8")
    payload = json.loads(raw_text)
    digest = validate_payload(payload)

    if not webhook_url:
        return {
            "status": "skipped_unconfigured",
            "validated": True,
            "sha256_digest": digest,
            "message": "PUBLICATION_WEBHOOK_URL is not configured; payload validated and ready for artifact upload.",
        }

    validate_webhook_url(webhook_url, allow_localhost_test=allow_localhost_test)

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "weekday-market-morning-briefing/1.0",
        "Idempotency-Key": str(payload["run_id"]),
        "X-Briefing-Date-IST": str(payload["briefing_date_ist"]),
        "X-Briefing-SHA256": digest,
    }
    if webhook_token:
        headers["Authorization"] = f"Bearer {webhook_token}"

    req = Request(webhook_url, data=body, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            status_code = resp.status
            resp_body = resp.read(512).decode("utf-8", errors="ignore")
    except HTTPError as err:
        raise RuntimeError(f"Webhook rejected payload with HTTP {err.code}") from None
    except URLError as err:
        raise RuntimeError(f"Webhook connection failed: {err.reason}") from None

    if not (200 <= status_code < 300):
        raise RuntimeError(f"Webhook returned non-2xx HTTP status: {status_code}")

    return {
        "status": "published",
        "http_status": status_code,
        "idempotency_key": str(payload["run_id"]),
        "sha256_digest": digest,
        "response_preview": resp_body[:160],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate and publish market briefing JSON payload to a webhook.")
    parser.add_argument("--payload", default="output/publication_payload.json", help="Path to publication_payload.json")
    parser.add_argument("--url", default=os.environ.get("PUBLICATION_WEBHOOK_URL", "").strip(), help="Webhook HTTPS URL")
    parser.add_argument("--require-url", action="store_true", help="Fail if PUBLICATION_WEBHOOK_URL is not set.")
    parser.add_argument("--allow-localhost-test", action="store_true", help="Allow http://127.0.0.1 loopback for CI/local testing.")
    args = parser.parse_args()

    url = (args.url or "").strip()
    token = os.environ.get("PUBLICATION_WEBHOOK_TOKEN", "").strip()
    if args.require_url and not url:
        raise SystemExit("PUBLICATION_WEBHOOK_URL is required when --require-url is set.")

    result = publish(
        payload_path=Path(args.payload),
        webhook_url=url,
        webhook_token=token,
        allow_localhost_test=args.allow_localhost_test,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
