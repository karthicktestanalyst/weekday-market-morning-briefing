#!/usr/bin/env python3
"""
End-to-end validator for the Weekday Indian Market Morning Briefing:
1. Verifies segregated English and Tamil sections (no inline Tamil inside English).
2. Verifies all 3 indices, S3..R3 Pivot columns, 5 explicit zones, and 4 Key Triggers.
3. Validates publication_payload.json schema & SHA-256 integrity.
4. Executes a live loopback HTTP webhook contract test (POST, headers, Bearer auth,
   Idempotency-Key, SHA-256 header, JSON body, HTTPS-only rejection check).
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.server
import json
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from market_briefing_tool import IST, compute_pivots, estimate_opening_bands, purge_old_reports
import publish_webhook
import schedule_guard

TAMIL_RANGE = re.compile(r"[\u0B80-\u0BFF]")


def validate_report_markdown(report_path: Path) -> None:
    text = report_path.read_text(encoding="utf-8")
    if "## English" not in text or "## தமிழ்" not in text:
        raise AssertionError("Report must contain exact segregated '## English' and '## தமிழ்' headings.")

    en_part, ta_part = text.split("## தமிழ்", 1)
    if TAMIL_RANGE.search(en_part):
        raise AssertionError("Detected inline Tamil characters inside the English section.")
    if not TAMIL_RANGE.search(ta_part):
        raise AssertionError("Tamil section does not contain Tamil script.")

    for req in (
        "Nifty 50",
        "Bank Nifty",
        "BSE Sensex",
        "| S3 | S2 | S1 | Pivot (PP) | R1 | R2 | R3 |",
        "Max Pain",
        "Seller Support",
        "DII Strong Support",
        "Resistance",
        "Strong Resistance",
        "India VIX",
        "Crude Oil",
        "FII / DII",
        "US Equities, Treasury Yields",
        "Geopolitics",
        "SEBI Disclosures",
        "Other Global Markets",
    ):
        if req not in en_part:
            raise AssertionError(f"English section missing required element: {req}")

    for req_ta in (
        "நிஃப்டி 50",
        "பேங்க் நிஃப்டி",
        "பிஎஸ்இ சென்செக்ஸ்",
        "மேக்ஸ் பெயின்",
        "விற்பனையாளர் ஆதரவு",
        "DII வலுவான ஆதரவு",
        "உடனடி எதிர்ப்பு",
        "வலுவான எதிர்ப்பு",
        "இந்தியா VIX",
        "கச்சா எண்ணெய்",
        "FII / DII",
        "அமெரிக்கப் பங்குகள்",
        "உலக அரசியல்",
        "SEBI",
        "மற்ற உலகச் சந்தைகள்",
    ):
        if req_ta not in ta_part:
            raise AssertionError(f"Tamil section missing required element: {req_ta}")


def run_loopback_webhook_contract_test(payload_path: Path) -> dict:
    # 1. Verify external non-HTTPS URLs are strictly rejected
    try:
        publish_webhook.validate_webhook_url("http://example.com/hook", allow_localhost_test=False)
        raise AssertionError("Non-HTTPS external webhook URL should have been rejected.")
    except ValueError:
        pass

    received: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            received["path"] = self.path
            received["content_type"] = self.headers.get("Content-Type", "")
            received["auth"] = self.headers.get("Authorization", "")
            received["idempotency_key"] = self.headers.get("Idempotency-Key", "")
            received["sha256_header"] = self.headers.get("X-Briefing-SHA256", "")
            received["body"] = json.loads(raw.decode("utf-8"))
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"accepted":true}')

        def log_message(self, format, *args):  # noqa: A002
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        res = publish_webhook.publish(
            payload_path=payload_path,
            webhook_url=f"http://127.0.0.1:{port}/webhook/briefing",
            webhook_token="contract-test-token",
            allow_localhost_test=True,
        )
    finally:
        server.shutdown()
        server.server_close()

    if res.get("status") != "published" or res.get("http_status") != 202:
        raise AssertionError(f"Loopback webhook test failed: {res}")
    if received.get("auth") != "Bearer contract-test-token":
        raise AssertionError("Webhook Authorization Bearer header mismatch.")
    if not received.get("idempotency_key"):
        raise AssertionError("Missing Idempotency-Key header.")
    if received.get("sha256_header") != received["body"].get("sha256_digest"):
        raise AssertionError("X-Briefing-SHA256 header does not match payload digest.")
    return {
        "loopback_http_status": res["http_status"],
        "https_enforcement": "verified",
        "idempotency_key": received["idempotency_key"],
        "sha256_verified": True,
    }


def run_retention_cleanup_test() -> dict:
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        stale_pdf = tdir / "briefing_2025-01-15_old.pdf"
        fresh_pdf = tdir / "briefing_fresh.pdf"
        stale_pdf.write_bytes(b"%PDF-1.4\n%stale\n")
        fresh_pdf.write_bytes(b"%PDF-1.4\n%fresh\n")
        old_ts = time.time() - (45 * 86400)
        os.utime(stale_pdf, (old_ts, old_ts))
        res = purge_old_reports(retention_days=30, target_dirs=[tdir])
        if stale_pdf.exists():
            raise AssertionError("Stale >30-day PDF was not deleted by purge_old_reports.")
        if not fresh_pdf.exists():
            raise AssertionError("Fresh <30-day PDF was unexpectedly deleted.")
        return {"deleted_stale": res["deleted_count"] == 1, "kept_fresh": res["kept_count"] == 1}


def run_schedule_guard_test() -> dict:
    morning = dt.datetime(2026, 12, 30, 8, 30, tzinfo=IST)  # Wednesday 8:30 AM IST
    late_afternoon = dt.datetime(2026, 12, 30, 15, 55, tzinfo=IST)  # Wednesday 3:55 PM IST
    saturday = dt.datetime(2027, 1, 2, 8, 30, tzinfo=IST)  # Saturday 8:30 AM IST

    r_ok = schedule_guard.evaluate_guard(morning, "schedule", preview=False, force_deliver=False)
    r_stale = schedule_guard.evaluate_guard(late_afternoon, "schedule", preview=False, force_deliver=False)
    r_wknd = schedule_guard.evaluate_guard(saturday, "schedule", preview=False, force_deliver=False)
    r_manual = schedule_guard.evaluate_guard(late_afternoon, "workflow_dispatch", preview=False, force_deliver=True)

    if not r_ok["should_run"]:
        raise AssertionError(f"Morning schedule should run, got: {r_ok}")
    if r_stale["should_run"]:
        raise AssertionError(f"Delayed afternoon schedule should be blocked, got: {r_stale}")
    if r_wknd["should_run"]:
        raise AssertionError(f"Weekend schedule should be skipped, got: {r_wknd}")
    if not r_manual["should_run"]:
        raise AssertionError(f"Forced manual workflow_dispatch should run anytime, got: {r_manual}")
    return {"morning_allowed": True, "stale_afternoon_blocked": True, "weekend_blocked": True, "manual_override": True}


def validate_mathematical_invariants(payload: dict) -> dict:
    indices = payload["indices"]
    pivots = payload["pivots"]
    zones = payload["zones"]
    vix = payload["triggers"]["india_vix"]
    vix_close = float(vix["vix_close"])

    # 1. Verify India VIX 1-sigma daily & weekly percentage math
    exp_daily_pct = round(vix_close / math.sqrt(252.0), 2)
    exp_weekly_pct = round(vix_close / math.sqrt(52.0), 2)
    if abs(vix["daily_1sigma_pct"] - exp_daily_pct) > 0.01:
        raise AssertionError(f"VIX daily_1sigma_pct mismatch: {vix['daily_1sigma_pct']} vs {exp_daily_pct}")
    if abs(vix["weekly_1sigma_pct"] - exp_weekly_pct) > 0.01:
        raise AssertionError(f"VIX weekly_1sigma_pct mismatch: {vix['weekly_1sigma_pct']} vs {exp_weekly_pct}")

    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        idx = indices[sym]
        h, l, c = float(idx["high"]), float(idx["low"]), float(idx["close"])
        if not (l <= c <= h and h >= l):
            raise AssertionError(f"Invalid OHLC ordering for {sym}: H={h}, L={l}, C={c}")

        # 2. Verify classic floor pivots & strict monotonicity
        exp_piv = compute_pivots(h, l, c)
        actual_piv = pivots[sym]
        for k, v in exp_piv.items():
            if abs(actual_piv[k] - v) > 0.02:
                raise AssertionError(f"Pivot {sym}.{k} mismatch: {actual_piv[k]} vs {v}")
        order = [actual_piv[k] for k in ("S3", "S2", "S1", "PP", "R1", "R2", "R3")]
        if h > l and not all(order[i] < order[i + 1] for i in range(len(order) - 1)):
            raise AssertionError(f"Pivot levels not strictly increasing for {sym}: {order}")

        # 3. Verify per-index VIX 1-sigma points
        exp_pts = round(c * (vix_close / 100.0) / math.sqrt(252.0), 2)
        v_idx = vix["per_index"][sym]
        if abs(v_idx["daily_1sigma_pts"] - exp_pts) > 0.05:
            raise AssertionError(f"VIX points mismatch for {sym}: {v_idx['daily_1sigma_pts']} vs {exp_pts}")

        # 4. Verify 5-Zone directional & straddle math invariants
        z = zones[sym]
        if z.get("available"):
            if abs(z["straddle_price"] - round(z["atm_ce"] + z["atm_pe"], 2)) > 0.02:
                raise AssertionError(f"Straddle sum mismatch for {sym}")
            if abs(z["straddle_lower_be"] - round(z["atm_strike"] - z["straddle_price"], 2)) > 0.02:
                raise AssertionError(f"Straddle lower BE mismatch for {sym}")
            if abs(z["straddle_upper_be"] - round(z["atm_strike"] + z["straddle_price"], 2)) > 0.02:
                raise AssertionError(f"Straddle upper BE mismatch for {sym}")
            if z["pe_fresh_act"]["strike"] > c:
                raise AssertionError(f"{sym} Seller Support Put strike {z['pe_fresh_act']['strike']} is ABOVE spot {c}")
            if z["pe_total"]["strike"] > c:
                raise AssertionError(f"{sym} DII Strong Support Put strike {z['pe_total']['strike']} is ABOVE spot {c}")
            if z["pe_total"]["strike"] > z["pe_fresh_act"]["strike"]:
                raise AssertionError(f"{sym} DII Strong Support {z['pe_total']['strike']} > Seller Support {z['pe_fresh_act']['strike']}")
            if z["ce_fresh_act"]["strike"] < c:
                raise AssertionError(f"{sym} Resistance Call strike {z['ce_fresh_act']['strike']} is BELOW spot {c}")
            if z["ce_total"]["strike"] < c:
                raise AssertionError(f"{sym} Strong Resistance Call strike {z['ce_total']['strike']} is BELOW spot {c}")
            if z["ce_total"]["strike"] < z["ce_fresh_act"]["strike"]:
                raise AssertionError(f"{sym} Strong Resistance {z['ce_total']['strike']} < Resistance {z['ce_fresh_act']['strike']}")

    # 5. Synthetic regression test for basis-adjusted GIFT Nifty rollover day (Dec 30 scenario)
    synth_indices = {
        "NIFTY": {"close": 25274.85},
        "BANKNIFTY": {"close": 62849.75},
        "SENSEX": {"close": 82181.98},
    }
    synth_gift = {"available": True, "is_pre_market": True, "last": 25464.00, "pct_change": 0.34}
    synth_fut = {"close": 25404.60}  # +129.75 futures basis over spot
    est = estimate_opening_bands(synth_indices, synth_gift, nifty_near_futures=synth_fut)
    if abs(est["NIFTY"]["implied_gap_pts"] - 59.40) > 0.05 or abs(est["NIFTY"]["estimated_open"] - 25334.25) > 0.05:
        raise AssertionError(f"Basis-adjusted GIFT Nifty regression test failed: {est['NIFTY']}")

    return {
        "pivots_verified": True,
        "vix_1sigma_verified": True,
        "zone_hierarchy_verified": True,
        "gift_basis_adjustment_verified": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate generated briefing and webhook contract.")
    parser.add_argument("--report", default="output/report.md")
    parser.add_argument("--payload", default="output/publication_payload.json")
    args = parser.parse_args()

    report_path = Path(args.report)
    payload_path = Path(args.payload)
    validate_report_markdown(report_path)
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    digest = publish_webhook.validate_payload(payload)
    math_result = validate_mathematical_invariants(payload)
    hook_result = run_loopback_webhook_contract_test(payload_path)
    retention_result = run_retention_cleanup_test()
    guard_result = run_schedule_guard_test()
    print(json.dumps({
        "status": "ok",
        "report_validated": str(report_path),
        "payload_sha256": digest,
        "math_invariants": math_result,
        "webhook_contract_test": hook_result,
        "retention_30d_test": retention_result,
        "schedule_guard_test": guard_result,
    }, indent=2))


if __name__ == "__main__":
    main()
