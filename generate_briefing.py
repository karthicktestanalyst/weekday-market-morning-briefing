#!/usr/bin/env python3
"""
Generate the complete segregated English & Tamil Weekday Indian Market Morning Briefing
(Nifty 50, Bank Nifty, BSE Sensex), standalone Tamil HTML (for A4 PDF), and structured
publication webhook payload JSON.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
from typing import Any

from market_briefing_tool import IST, build_offline_fixture_bundle, fetch_eod_bundle, purge_old_reports

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"

TAMIL_WEEKDAYS = {
    "Monday": "திங்கட்கிழமை",
    "Tuesday": "செவ்வாய்க்கிழமை",
    "Wednesday": "புதன்கிழமை",
    "Thursday": "வியாழக்கிழமை",
    "Friday": "வெள்ளிக்கிழமை",
    "Saturday": "சனிக்கிழமை",
    "Sunday": "ஞாயிற்றுக்கிழமை",
}


def fmt_num(val: Any, decimals: int = 2) -> str:
    if val is None or val == "":
        return "N/A"
    try:
        return f"{float(val):,.{decimals}f}"
    except (TypeError, ValueError):
        return str(val)


def fmt_signed(val: Any, decimals: int = 2) -> str:
    if val is None or val == "":
        return "N/A"
    try:
        return f"{float(val):+,.{decimals}f}"
    except (TypeError, ValueError):
        return str(val)


def fmt_oi_en(val: int | float) -> str:
    v = float(val)
    sign = "+" if v > 0 else ("-" if v < 0 else "")
    av = abs(v)
    if av >= 1e7:
        return f"{sign}{av / 1e7:.2f} Cr"
    if av >= 1e5:
        return f"{sign}{av / 1e5:.2f}L"
    return f"{sign}{int(round(av)):,}"


def fmt_oi_ta(val: int | float) -> str:
    v = float(val)
    sign = "+" if v > 0 else ("-" if v < 0 else "")
    av = abs(v)
    if av >= 1e7:
        return f"{sign}{av / 1e7:.2f} கோடி"
    if av >= 1e5:
        return f"{sign}{av / 1e5:.2f} லட்சம்"
    return f"{sign}{int(round(av)):,}"


def fmt_oi_abs_en(val: int | float) -> str:
    av = abs(float(val))
    if av >= 1e7:
        return f"{av / 1e7:.2f} Cr"
    if av >= 1e5:
        return f"{av / 1e5:.2f}L"
    return f"{int(round(av)):,}"


def fmt_oi_abs_ta(val: int | float) -> str:
    av = abs(float(val))
    if av >= 1e7:
        return f"{av / 1e7:.2f} கோடி"
    if av >= 1e5:
        return f"{av / 1e5:.2f} லட்சம்"
    return f"{int(round(av)):,}"


def expected_range(sym: str, data: dict[str, Any]) -> tuple[float, float, str, str]:
    vix_idx = (data["india_vix_implied"]["per_index"] or {}).get(sym) or {}
    piv = (data["pivots"] or {}).get(sym) or {}
    chain = (data["option_chains"] or {}).get(sym) or {}
    near = chain.get("near_expiry") if chain.get("available") else None

    v_low = vix_idx.get("daily_range_low")
    v_high = vix_idx.get("daily_range_high")
    if near and near.get("is_expiry_today"):
        s_low = near["straddle_lower_be"]
        s_high = near["straddle_upper_be"]
        low = round(min(s_low, piv.get("S1", s_low)), 0)
        high = round(max(s_high, piv.get("R2", s_high)), 0)
        en_note = f"Straddle {fmt_num(s_low, 0)}–{fmt_num(s_high, 0)}; VIX 1σ {fmt_num(v_low, 0)}–{fmt_num(v_high, 0)}"
        ta_note = f"ஸ்ட்ராடில் {fmt_num(s_low, 0)}–{fmt_num(s_high, 0)}; VIX 1σ {fmt_num(v_low, 0)}–{fmt_num(v_high, 0)}"
        return low, high, en_note, ta_note
    if v_low and v_high:
        low, high = round(v_low, 0), round(v_high, 0)
        if near:
            en_note = f"VIX 1σ daily; {near['expiry']} straddle {fmt_num(near['straddle_lower_be'], 0)}–{fmt_num(near['straddle_upper_be'], 0)}"
            ta_note = f"VIX 1σ தினசரி; {near['expiry']} ஸ்ட்ராடில் {fmt_num(near['straddle_lower_be'], 0)}–{fmt_num(near['straddle_upper_be'], 0)}"
        else:
            en_note = "VIX 1σ implied"
            ta_note = "VIX 1σ கணக்கீடு"
        return low, high, en_note, ta_note
    return piv.get("S1", 0.0), piv.get("R1", 0.0), "Pivot S1–R1", "பிவட் S1–R1"


def extract_zones(sym: str, data: dict[str, Any]) -> dict[str, Any]:
    chain = data["option_chains"].get(sym) or {}
    piv = data["pivots"].get(sym) or {}
    spot = float((data["indices"].get(sym) or {}).get("close") or 0.0)
    fii_dii = data.get("fii_dii_cash") or {}

    if not chain.get("available"):
        return {
            "available": False,
            "max_pain": f"Pivot {fmt_num(piv.get('PP'))} (Option chain unavailable)",
            "seller_support": f"{fmt_num(piv.get('S1'))} – {fmt_num(piv.get('S2'))}",
            "dii_strong_support": f"{fmt_num(piv.get('S3'))} – {fmt_num(piv.get('S2'))}",
            "resistance": f"{fmt_num(piv.get('R1'))} – {fmt_num(piv.get('R2'))}",
            "strong_resistance": f"{fmt_num(piv.get('R3'))}",
        }

    near = chain["near_expiry"]
    pe_fresh_act = (near.get("top_pe_fresh_actionable") or near["top_pe_fresh_oi"])[0]
    pe_fresh_raw = near["top_pe_fresh_oi"][0]

    pe_tot_candidates = near.get("top_pe_overall_actionable") or near["top_pe_overall_oi"]
    deeper_pe = [x for x in pe_tot_candidates if x["strike"] < pe_fresh_act["strike"]]
    pe_total = deeper_pe[0] if deeper_pe else pe_tot_candidates[0]
    pe_total_raw = near["top_pe_overall_oi"][0]
    pe_total_2 = next((x for x in pe_tot_candidates if x["strike"] != pe_total["strike"]), None)

    ce_fresh_act = (near.get("top_ce_fresh_actionable") or near["top_ce_fresh_oi"])[0]
    ce_fresh_raw = near["top_ce_fresh_oi"][0]

    ce_tot_candidates = near.get("top_ce_overall_actionable") or near["top_ce_overall_oi"]
    higher_ce = [x for x in ce_tot_candidates if x["strike"] > ce_fresh_act["strike"]]
    ce_total = higher_ce[0] if higher_ce else ce_tot_candidates[0]
    ce_total_raw = near["top_ce_overall_oi"][0]
    ce_total_2 = next((x for x in ce_tot_candidates if x["strike"] != ce_total["strike"]), None)

    dte_days = int(near.get("dte_calendar_days", 0))
    if dte_days <= 2:
        lower_be_anchor = min(float(near["straddle_lower_be"]), spot)
        upper_be_anchor = max(float(near["straddle_upper_be"]), spot)
        be_mode = "near_expiry_straddle"
    else:
        lower_be_anchor = min(float(near.get("daily_lower_be", near["straddle_lower_be"])), spot)
        upper_be_anchor = max(float(near.get("daily_upper_be", near["straddle_upper_be"])), spot)
        be_mode = "dte_scaled_1d_straddle"

    dii_ctx_en = "recent DII cash support"
    dii_ctx_ta = "சமீபத்திய DII பண ஆதரவு"
    if fii_dii.get("available") and fii_dii.get("dii") and fii_dii.get("fii"):
        fn = fii_dii["fii"]["net_cr"]
        dn = fii_dii["dii"]["net_cr"]
        dt_str = fii_dii.get("date", data["prior_eod_date"])
        dii_ctx_en = f"prior session ({dt_str}) FII {fmt_signed(fn)} Cr / DII {fmt_signed(dn)} Cr cash flow"
        dii_ctx_ta = f"முந்தைய நாள் ({dt_str}) FII {fmt_signed(fn)} கோடி / DII {fmt_signed(dn)} கோடி பண வரவு"

    sup_lo = round(min(float(pe_fresh_act["strike"]), lower_be_anchor))
    sup_hi = round(max(float(pe_fresh_act["strike"]), lower_be_anchor))
    res_lo = round(min(float(ce_fresh_act["strike"]), upper_be_anchor))
    res_hi = round(max(float(ce_fresh_act["strike"]), upper_be_anchor))

    return {
        "available": True,
        "expiry": near["expiry"],
        "is_expiry_today": near["is_expiry_today"],
        "dte_calendar_days": dte_days,
        "be_mode": be_mode,
        "pcr": near["pcr"],
        "overall_pcr": chain.get("overall_pcr_all_expiries", near["pcr"]),
        "max_pain": near["max_pain"],
        "spot_vs_max_pain": round(spot - float(near["max_pain"]), 2),
        "atm_strike": near["atm_strike"],
        "atm_ce": near["atm_ce_close"],
        "atm_pe": near["atm_pe_close"],
        "straddle_price": near["atm_straddle_price"],
        "straddle_lower_be": near["straddle_lower_be"],
        "straddle_upper_be": near["straddle_upper_be"],
        "daily_lower_be": round(lower_be_anchor, 2),
        "daily_upper_be": round(upper_be_anchor, 2),
        "pe_fresh_act": pe_fresh_act,
        "pe_fresh_raw": pe_fresh_raw,
        "pe_total": pe_total,
        "pe_total_raw": pe_total_raw,
        "pe_total_2": pe_total_2,
        "ce_fresh_act": ce_fresh_act,
        "ce_fresh_raw": ce_fresh_raw,
        "ce_total": ce_total,
        "ce_total_raw": ce_total_raw,
        "ce_total_2": ce_total_2,
        "dii_ctx_en": dii_ctx_en,
        "dii_ctx_ta": dii_ctx_ta,
        "seller_support_band": f"{sup_lo:,.0f} – {sup_hi:,.0f}",
        "resistance_band": f"{res_lo:,.0f} – {res_hi:,.0f}",
    }


def build_english_markdown(data: dict[str, Any], zones: dict[str, dict[str, Any]]) -> str:
    ms = data["market_status"]
    as_of = data["as_of_ist"]
    as_of_wd = data["as_of_weekday"]
    eod = data["prior_eod_date"]
    eod_wd = data["prior_eod_weekday"]
    indices = data["indices"]
    pivots = data["pivots"]
    vix = data["india_vix_implied"]
    gift = data["gift_nifty"]
    fii_dii = data["fii_dii_cash"]
    crude = data["crude_oil"]
    gc = data["global_cues"]

    lines: list[str] = [
        "## English",
        "",
        f"**Indian Market Morning Briefing — {as_of_wd}, {as_of} (8:30 AM IST)**",
    ]

    if ms["is_market_holiday"]:
        lines.extend([
            "",
            f"> **Market Closure Notice:** NSE and BSE are closed today ({as_of_wd}, {as_of}) due to **{ms['closure_reason']}**.",
            f"> **Next Trading Session:** {ms['next_trading_weekday']}, {ms['next_trading_day']}. Latest completed session ({eod_wd}, {eod}) closing levels, pivots, and option-chain zones are carried forward below.",
            "",
        ])
    else:
        exp_notes = []
        for sym, lbl in (("NIFTY", "Nifty 50"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "BSE Sensex")):
            z = zones[sym]
            if z.get("available") and z.get("is_expiry_today"):
                exp_notes.append(f"{lbl} Expiry Today ({z['expiry']})")
        exp_str = f" | **Expiry Alert:** {', '.join(exp_notes)}" if exp_notes else ""
        lines.extend([
            f"- **Market Status:** Active NSE & BSE trading session (Prior EOD reference: {eod_wd}, {eod}){exp_str}.",
            "",
        ])

    # Section 1: Expected Open
    gift = data["gift_nifty"]
    open_est = data.get("opening_estimates") or {}
    part_oi = data.get("participant_oi") or {}
    headlines_by_topic = data.get("headlines_by_topic") or {}
    sebi = data.get("sebi_disclosures") or {}
    deals = data.get("bulk_block_deals") or {}

    lines.append("### 1. Expected Open & Prior Session Close")
    if gift.get("available"):
        n_close = float(indices["NIFTY"]["close"])
        n_est = open_est.get("NIFTY") or {}
        implied_gap = float(n_est.get("implied_gap_pts", round(float(gift["last"]) - n_close, 2)))
        fut_c = n_est.get("nifty_futures_close")
        fut_b = n_est.get("nifty_futures_basis", 0.0)
        basis_note_en = (
            f"basis-adjusted vs Nifty Fut close {fmt_num(fut_c)} [{fmt_signed(fut_b)} basis]"
            if fut_c
            else f"vs Nifty 50 prior spot close {fmt_num(n_close)}"
        )
        if gift.get("is_pre_market"):
            tone = "positive gap-up" if implied_gap > 25 else ("negative gap-down" if implied_gap < -25 else "flat to mildly positive/muted")
            lines.append(
                f"- **GIFT Nifty Pre-Market Cue ({gift['source']}):** {fmt_num(gift['last'])} ({fmt_signed(gift['points_change'])} pts / {fmt_signed(gift['pct_change'])}% vs GIFT prior close {fmt_num(gift['prev_close'])}; updated {gift['timestamp_ist']} IST) — implies a **{tone}** cash start (**{fmt_signed(implied_gap)} pts**, {basis_note_en}; prior spot close {fmt_num(n_close)})."
            )
        else:
            o_val = gift.get("open")
            o_txt = f"Open {fmt_num(o_val)} / High {fmt_num(gift.get('high'))} / Low {fmt_num(gift.get('low'))} | " if o_val else ""
            lines.append(
                f"- **GIFT Nifty Cue ({gift['source']}, post-open/intraday timestamp {gift['timestamp_ist']} IST):** {o_txt}Latest {fmt_num(gift['last'])} ({fmt_signed(gift['points_change'])} pts / {fmt_signed(gift['pct_change'])}%). *(Basis-adjusted session-open cue: {fmt_signed(implied_gap)} pts, {basis_note_en}.)*"
            )
        if open_est:
            est_bits = []
            for sym, lbl in (("NIFTY", "Nifty 50"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "BSE Sensex")):
                e = open_est.get(sym)
                if e:
                    est_bits.append(f"**{lbl}:** ~{fmt_num(e['estimated_open_low'], 0)} – {fmt_num(e['estimated_open_high'], 0)} ({fmt_signed(e['implied_gap_pts'], 0)} pts / {fmt_signed(e['implied_gap_pct'])}%)")
            if est_bits:
                lines.append("- **Estimated Cash Opening Bands (Basis-Adjusted):** " + " | ".join(est_bits) + ".")
    else:
        lines.append("- **GIFT Nifty Cue:** Live GIFT Nifty feed unavailable at generation time; track NSE pre-open equilibrium at 9:07 AM IST and near-month futures basis below.")

    fut_parts = []
    for sym, lbl in (("NIFTY", "Nifty"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "Sensex")):
        ch = data["option_chains"].get(sym) or {}
        nf = ch.get("near_futures")
        if nf:
            basis = round(float(nf["close"]) - float(indices[sym]["close"]), 2)
            fut_parts.append(f"{lbl} Fut ({nf['expiry']}): {fmt_num(nf['close'])} ({fmt_signed(basis)} basis, OI {fmt_oi_abs_en(nf['oi'])}, ΔOI {fmt_oi_en(nf['chng_oi'])})")
    if fut_parts:
        lines.append("- **Index Futures Cues (Prior EOD):** " + " | ".join(fut_parts) + ".")

    us_parts = []
    for key, lbl in (("sp500", "S&P 500"), ("nasdaq", "Nasdaq")):
        g = gc.get(key) or {}
        if g.get("close"):
            us_parts.append(f"{lbl} {fmt_num(g['close'])} ({fmt_signed(g.get('pct_change'))}%)")
    if us_parts:
        lines.append("- **Overnight Global Cues:** " + " | ".join(us_parts) + ".")

    lines.extend([
        "",
        "| Index | Prior Close | Change | Prior Open | Prior High | Prior Low |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ])
    for sym, lbl in (("NIFTY", "Nifty 50"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "BSE Sensex")):
        idx = indices[sym]
        lines.append(
            f"| **{lbl}** | **{fmt_num(idx.get('close'))}** | {fmt_signed(idx.get('points_change'))} ({fmt_signed(idx.get('pct_change'))}%) | {fmt_num(idx.get('open'))} | {fmt_num(idx.get('high'))} | {fmt_num(idx.get('low'))} |"
        )

    # Section 2: Intraday Support & Resistance Levels
    lines.extend([
        "",
        "### 2. Intraday Support & Resistance Levels (Standard Floor Pivots)",
        "",
        "| Index | S3 | S2 | S1 | Pivot (PP) | R1 | R2 | R3 | Expected Full-Day Range |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ])
    for sym, lbl in (("NIFTY", "Nifty 50"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "BSE Sensex")):
        p = pivots[sym]
        r_lo, r_hi, r_note, _ = expected_range(sym, data)
        lines.append(
            f"| **{lbl}** | {fmt_num(p['S3'])} | {fmt_num(p['S2'])} | {fmt_num(p['S1'])} | **{fmt_num(p['PP'])}** | {fmt_num(p['R1'])} | {fmt_num(p['R2'])} | {fmt_num(p['R3'])} | **{fmt_num(r_lo, 0)} – {fmt_num(r_hi, 0)}** ({r_note}) |"
        )

    # Section 3: Prior-Session EOD Data Table & Explicit 5-Zone Mapping
    lines.extend([
        "",
        f"### 3. Prior-Session EOD Data Table & Explicit Zone Mapping ({eod})",
        "",
        "| Metric | Nifty 50 | Bank Nifty | BSE Sensex |",
        "| :--- | :---: | :---: | :---: |",
    ])

    def add_eod_row(label: str, fn) -> None:
        cells = [fn(zones[s]) if zones[s].get("available") else "N/A" for s in ("NIFTY", "BANKNIFTY", "SENSEX")]
        lines.append(f"| **{label}** | {cells[0]} | {cells[1]} | {cells[2]} |")

    add_eod_row("Active Near Expiry", lambda z: z["expiry"] + (" (Today)" if z["is_expiry_today"] else ""))
    add_eod_row("Near-Expiry OI PCR", lambda z: f"{z['pcr']:.2f} (All: {z['overall_pcr']:.2f})")
    add_eod_row("Max Pain Strike", lambda z: f"**{z['max_pain']:,}**")
    add_eod_row("ATM Straddle", lambda z: f"{z['atm_strike']:,} (₹{z['straddle_price']:.2f})")
    add_eod_row("Straddle Breakevens", lambda z: f"{fmt_num(z['straddle_lower_be'])} – {fmt_num(z['straddle_upper_be'])}")
    add_eod_row("Highest Fresh Put OI Add", lambda z: f"{z['pe_fresh_act']['strike']:,} PE ({fmt_oi_en(z['pe_fresh_act']['chng_oi'])})")
    add_eod_row("Largest Overall Put OI", lambda z: f"{z['pe_total']['strike']:,} PE ({fmt_oi_abs_en(z['pe_total']['oi'])})")
    add_eod_row("Highest Fresh Call OI Add", lambda z: f"{z['ce_fresh_act']['strike']:,} CE ({fmt_oi_en(z['ce_fresh_act']['chng_oi'])})")
    add_eod_row("Largest Overall Call OI", lambda z: f"{z['ce_total']['strike']:,} CE ({fmt_oi_abs_en(z['ce_total']['oi'])})")

    for sym, lbl in (("NIFTY", "Nifty 50"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "BSE Sensex")):
        z = zones[sym]
        lines.append("")
        if not z.get("available"):
            lines.extend([
                f"**{lbl} — Explicit Zone Mapping (Pivot Fallback)**",
                f"- **Max Pain:** {z['max_pain']}",
                f"- **Seller Support:** {z['seller_support']}",
                f"- **DII Strong Support:** {z['dii_strong_support']}",
                f"- **Resistance:** {z['resistance']}",
                f"- **Strong Resistance:** {z['strong_resistance']}",
            ])
            continue

        pin_note = (
            "Active expiry today — strong pinning magnet around Max Pain unless decisive breakout occurs."
            if z["is_expiry_today"]
            else f"Heading into {z['expiry']} expiry; spot sits {fmt_signed(z['spot_vs_max_pain'], 0)} pts vs Max Pain."
        )
        wing_pe = (
            f" (raw deep-OTM wing: {z['pe_fresh_raw']['strike']:,} PE {fmt_oi_en(z['pe_fresh_raw']['chng_oi'])})"
            if z["pe_fresh_raw"]["strike"] != z["pe_fresh_act"]["strike"]
            else ""
        )
        wing_ce = (
            f" (raw deep-OTM wing: {z['ce_fresh_raw']['strike']:,} CE {fmt_oi_en(z['ce_fresh_raw']['chng_oi'])})"
            if z["ce_fresh_raw"]["strike"] != z["ce_fresh_act"]["strike"]
            else ""
        )
        sec_pe = f"; secondary Put base at {z['pe_total_2']['strike']:,} PE ({fmt_oi_abs_en(z['pe_total_2']['oi'])})" if z.get("pe_total_2") else ""
        sec_ce = f"; secondary Call wall at {z['ce_total_2']['strike']:,} CE ({fmt_oi_abs_en(z['ce_total_2']['oi'])})" if z.get("ce_total_2") else ""

        be_lower_lbl = (
            f"ATM straddle lower breakeven **{fmt_num(z['straddle_lower_be'])}**"
            if z.get("dte_calendar_days", 0) <= 2
            else f"1-day time-scaled straddle floor **{fmt_num(z['daily_lower_be'])}** ({z['expiry']} expiry breakeven {fmt_num(z['straddle_lower_be'])})"
        )
        be_upper_lbl = (
            f"ATM straddle upper breakeven **{fmt_num(z['straddle_upper_be'])}**"
            if z.get("dte_calendar_days", 0) <= 2
            else f"1-day time-scaled straddle ceiling **{fmt_num(z['daily_upper_be'])}** ({z['expiry']} expiry breakeven {fmt_num(z['straddle_upper_be'])})"
        )

        lines.extend([
            f"**{lbl} (Expiry: {z['expiry']}) — Explicit Zone Mapping**",
            f"- **Max Pain:** **{z['max_pain']:,}** | PCR **{z['pcr']:.2f}** — {pin_note}",
            f"- **Seller Support:** **{z['seller_support_band']}** — Highest fresh OTM Put OI addition at **{z['pe_fresh_act']['strike']:,} PE** ({fmt_oi_en(z['pe_fresh_act']['chng_oi'])}, total {fmt_oi_abs_en(z['pe_fresh_act']['oi'])}){wing_pe} paired with {be_lower_lbl}.",
            f"- **DII Strong Support:** **{z['pe_total']['strike']:,}** — Actionable Put OI base below spot at **{z['pe_total']['strike']:,} PE** ({fmt_oi_abs_en(z['pe_total']['oi'])}){sec_pe}; institutional dip-buying cushion framed by {z['dii_ctx_en']}.",
            f"- **Resistance:** **{z['resistance_band']}** — {be_upper_lbl} and highest fresh OTM Call OI addition at **{z['ce_fresh_act']['strike']:,} CE** ({fmt_oi_en(z['ce_fresh_act']['chng_oi'])}, total {fmt_oi_abs_en(z['ce_fresh_act']['oi'])}){wing_ce}.",
            f"- **Strong Resistance:** **{z['ce_total']['strike']:,}** — Major OTM Call OI ceiling at **{z['ce_total']['strike']:,} CE** ({fmt_oi_abs_en(z['ce_total']['oi'])}){sec_ce}; breakout hurdle for short-covering.",
        ])

    # Section 4: Key Triggers
    lines.extend([
        "",
        "### 4. Key Triggers",
        f"- **India VIX & Implied Move:** Closed at **{fmt_num(vix['vix_close'])}** ({fmt_signed(vix['vix_points_change'])} / {fmt_signed(vix['vix_pct_change'])}%). Daily 1σ implied move: **±{vix['daily_1sigma_pct']:.2f}%** (Nifty ±{fmt_num(vix['per_index']['NIFTY']['daily_1sigma_pts'], 0)} pts | Bank Nifty ±{fmt_num(vix['per_index']['BANKNIFTY']['daily_1sigma_pts'], 0)} pts | Sensex ±{fmt_num(vix['per_index']['SENSEX']['daily_1sigma_pts'], 0)} pts); Weekly 1σ: **±{vix['weekly_1sigma_pct']:.2f}%**.",
    ])

    oi_summary = []
    for sym, lbl in (("NIFTY", "Nifty"), ("BANKNIFTY", "Bank Nifty"), ("SENSEX", "Sensex")):
        z = zones[sym]
        if z.get("available"):
            oi_summary.append(f"{lbl} PCR {z['pcr']:.2f} / Max Pain {z['max_pain']:,}")
    if oi_summary:
        lines.append("- **OI / Max Pain / PCR:** " + " | ".join(oi_summary) + ".")

    brent = crude.get("brent") or {}
    wti = crude.get("wti") or {}
    if brent.get("close") or wti.get("close"):
        lines.append(
            f"- **Crude Oil:** Brent Crude **${fmt_num(brent.get('close'))}/bbl** ({fmt_signed(brent.get('pct_change'))}%) | WTI Crude **${fmt_num(wti.get('close'))}/bbl** ({fmt_signed(wti.get('pct_change'))}%)."
        )
    else:
        lines.append("- **Crude Oil:** Live crude futures quote unavailable.")

    if fii_dii.get("available") and fii_dii.get("fii") and fii_dii.get("dii"):
        fii = fii_dii["fii"]
        dii = fii_dii["dii"]
        lines.append(
            f"- **FII / DII Cash Flows (Provisional, {fii_dii.get('date', eod)}):** FII Net **{fmt_signed(fii['net_cr'])} Cr** (Buy ₹{fmt_num(fii['buy_cr'])} Cr / Sell ₹{fmt_num(fii['sell_cr'])} Cr) | DII Net **{fmt_signed(dii['net_cr'])} Cr** (Buy ₹{fmt_num(dii['buy_cr'])} Cr / Sell ₹{fmt_num(dii['sell_cr'])} Cr)."
        )
    else:
        lines.append("- **FII / DII Cash Flows:** Provisional exchange FII/DII feed unavailable at generation time.")

    if part_oi.get("available") and part_oi.get("participants", {}).get("FII"):
        pts = part_oi["participants"]
        f_net = pts["FII"]["fut_idx_net"]
        d_net = pts.get("DII", {}).get("fut_idx_net", 0)
        c_net = pts.get("Client", {}).get("fut_idx_net", 0)
        p_net = pts.get("Pro", {}).get("fut_idx_net", 0)
        f_tone = "net short (cautious/hedged)" if f_net < 0 else "net long (bullish)"
        lines.append(
            f"- **FII Index Futures Positioning ({part_oi['date']} EOD):** FII **{fmt_oi_en(f_net)} contracts** ({f_tone}) | DII {fmt_oi_en(d_net)} | Pro {fmt_oi_en(p_net)} | Retail Clients {fmt_oi_en(c_net)}."
        )

    # Section 5: US Stocks, Treasury Yields & Policy
    lines.extend([
        "",
        "### 5. US Equities, Treasury Yields & Policy",
    ])
    us_line = []
    for key, lbl in (("sp500", "S&P 500"), ("nasdaq", "Nasdaq"), ("dow", "Dow Jones"), ("us10y", "US 10Y Yield (%)")):
        g = gc.get(key) or {}
        if g.get("close"):
            sfx = "%" if key == "us10y" else ""
            us_line.append(f"**{lbl}:** {fmt_num(g['close'])}{sfx} ({fmt_signed(g.get('pct_change'))}%)")
    if us_line:
        lines.append("- " + " | ".join(us_line))
    for h in headlines_by_topic.get("us_fed") or []:
        lines.append(f"- [{h['source']}] {h['title']}")
    if not us_line and not (headlines_by_topic.get("us_fed")):
        lines.append("- No verified US equity/yield update available at generation time.")

    # Section 6: Geopolitics (Iran-US, Russia-Ukraine & Global Risk)
    lines.extend([
        "",
        "### 6. Geopolitics (Iran–US, Russia–Ukraine & Global Risk)",
    ])
    geo_items = headlines_by_topic.get("geopolitics") or []
    if geo_items:
        for h in geo_items:
            lines.append(f"- [{h['source']}] {h['title']}")
    else:
        lines.append("- No major new geopolitical headline matched the automated RSS window.")

    # Section 7: Trade, FX & SEBI PIT/SAST / Bulk & Block Deals
    lines.extend([
        "",
        "### 7. Trade, USD/INR & SEBI Disclosures / Bulk & Block Deals",
    ])
    fx = gc.get("usdinr") or {}
    if fx.get("close"):
        lines.append(f"- **USD/INR:** ₹{fmt_num(fx['close'])} ({fmt_signed(fx.get('pct_change'))}%) — higher USD/INR typically weighs on FII equity flows while supporting IT/export earners.")
    sebi_items = sebi.get("items") or []
    if sebi_items:
        lines.append("- **Recent NSE/SEBI Disclosures (PIT / SAST / Results / Orders):**")
        for s in sebi_items:
            lines.append(f"  - **{s['symbol']}** — {s['category_en']} ({s['timestamp']}): {s['desc']}")
    else:
        lines.append("- **NSE/SEBI Disclosures:** Live exchange announcement feed unavailable or no matching PIT/SAST filings in latest batch.")
    deal_items = deals.get("items") or []
    if deal_items:
        lines.append(f"- **Latest Bulk & Block Deals (as on {deals.get('as_on_date', eod)}):**")
        for d in deal_items:
            lines.append(f"  - **{d['symbol']}** ({d['type']} {d['side']}): ₹{fmt_num(d['value_cr'])} Cr — {d['client']}")

    # Section 8: Other Global Markets, Gold & Indian Market Movers
    lines.extend([
        "",
        "### 8. Other Global Markets, Gold & Indian Market News",
    ])
    gm_line = []
    for key, lbl in (("hang_seng", "Hang Seng"), ("ftse", "FTSE 100"), ("gold", "Gold (USD/oz)")):
        g = gc.get(key) or {}
        if g.get("close"):
            gm_line.append(f"**{lbl}:** {fmt_num(g['close'])} ({fmt_signed(g.get('pct_change'))}%)")
    if gm_line:
        lines.append("- " + " | ".join(gm_line))
    for h in headlines_by_topic.get("india_markets") or []:
        lines.append(f"- [{h['source']}] {h['title']}")

    if ms["is_market_holiday"]:
        lines.append(f"- **Next-Session Outlook ({ms['next_trading_day']}):** Watch global cues and prior Pivot levels (Nifty PP {fmt_num(pivots['NIFTY']['PP'])}, Bank Nifty PP {fmt_num(pivots['BANKNIFTY']['PP'])}, Sensex PP {fmt_num(pivots['SENSEX']['PP'])}) at next market open.")

    return "\n".join(lines).strip()


def build_tamil_markdown(data: dict[str, Any], zones: dict[str, dict[str, Any]]) -> str:
    ms = data["market_status"]
    as_of = data["as_of_ist"]
    as_of_wd = TAMIL_WEEKDAYS.get(data["as_of_weekday"], data["as_of_weekday"])
    eod = data["prior_eod_date"]
    eod_wd = TAMIL_WEEKDAYS.get(data["prior_eod_weekday"], data["prior_eod_weekday"])
    indices = data["indices"]
    pivots = data["pivots"]
    vix = data["india_vix_implied"]
    gift = data["gift_nifty"]
    fii_dii = data["fii_dii_cash"]
    crude = data["crude_oil"]
    gc = data["global_cues"]

    lines: list[str] = [
        "## தமிழ்",
        "",
        f"**இந்திய பங்குச்சந்தை காலை முன்னோட்டம் — {as_of_wd}, {as_of} (காலை 8:30 IST)**",
    ]

    if ms["is_market_holiday"]:
        next_wd = TAMIL_WEEKDAYS.get(ms["next_trading_weekday"], ms["next_trading_weekday"])
        lines.extend([
            "",
            f"> **சந்தை விடுமுறை அறிவிப்பு:** இன்று ({as_of_wd}, {as_of}) **{ms['closure_reason']}** காரணமாக NSE மற்றும் BSE சந்தைகள் மூடப்பட்டுள்ளன.",
            f"> **அடுத்த வர்த்தக நாள்:** {next_wd}, {ms['next_trading_day']}. கடைசி நிறைவுற்ற அமர்வின் ({eod_wd}, {eod}) முடிவு நிலைகள், பிவட் மற்றும் ஆப்ஷன் மண்டலங்கள் கீழே தொடரப்பட்டுள்ளன.",
            "",
        ])
    else:
        exp_notes = []
        for sym, lbl in (("NIFTY", "நிஃப்டி 50"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "பிஎஸ்இ சென்செக்ஸ்")):
            z = zones[sym]
            if z.get("available") and z.get("is_expiry_today"):
                exp_notes.append(f"{lbl} காலாவதி இன்று ({z['expiry']})")
        exp_str = f" | **காலாவதி அறிவிப்பு:** {', '.join(exp_notes)}" if exp_notes else ""
        lines.extend([
            f"- **சந்தை நிலை:** இன்று NSE மற்றும் BSE வழக்கமான வர்த்தக நாள் (முந்தைய EOD ஆதாரம்: {eod_wd}, {eod}){exp_str}.",
            "",
        ])

    open_est = data.get("opening_estimates") or {}
    part_oi = data.get("participant_oi") or {}
    headlines_by_topic = data.get("headlines_by_topic") or {}
    sebi = data.get("sebi_disclosures") or {}
    deals = data.get("bulk_block_deals") or {}

    # Beginner-friendly overview box (NOT a literal translation of English)
    nifty_pcr = zones["NIFTY"].get("pcr") if zones["NIFTY"].get("available") else None
    nifty_mp = zones["NIFTY"].get("max_pain") if zones["NIFTY"].get("available") else None
    fii_fut_txt = ""
    if part_oi.get("available") and part_oi.get("participants", {}).get("FII"):
        fn = part_oi["participants"]["FII"]["fut_idx_net"]
        fii_fut_txt = (
            f"வெளிநாட்டு முதலீட்டாளர்கள் (FII) ஃபியூச்சர்ஸ் சந்தையில் **{fmt_oi_ta(fn)} ஒப்பந்தங்கள்** நிகர விற்பனை (short) நிலையில் இருப்பதால், மேல்நோக்கிய ஏற்றத்தில் அவசரப்படாமல் கவனமாக இருப்பது நல்லது."
            if fn < 0
            else f"வெளிநாட்டு முதலீட்டாளர்கள் (FII) ஃபியூச்சர்ஸ் சந்தையில் **{fmt_oi_ta(fn)} ஒப்பந்தங்கள்** நிகர வாங்குதல் (long) நிலையில் இருப்பது சந்தைக்கு நம்பிக்கை தருகிறது."
        )
    lines.extend([
        "",
        "> **புதியவர்களுக்கான சுருக்கக் குறிப்பு (எளிமையான விளக்கம்):**",
        f"> • **சந்தை மூட்:** {('ஆப்ஷன் தரவின்படி (PCR ' + f'{nifty_pcr:.2f}' + ', மேக்ஸ் பெயின் ' + f'{nifty_mp:,}' + ') இன்று சந்தை பெரும்பாலும் ஒரு குறுகிய வரம்புக்குள் (range-bound) இருக்க வாய்ப்புள்ளது.') if nifty_pcr is not None else 'முந்தைய பிவட் நிலைகளை வைத்து சந்தையின் திசையைப் பார்க்கலாம்.'}",
        f"> • **பெரிய முதலீட்டாளர்கள் சிக்னல்:** {fii_fut_txt if fii_fut_txt else 'பணச் சந்தை (Cash) மற்றும் ஃபியூச்சர்ஸ் வரவுகளை ஒன்றாகப் பார்ப்பது முக்கியம்.'}",
        f"> • **எப்படிப் படிப்பது?** **ஆதரவு (S1/S2/S3)** என்றால் விலை குறையும்போது வாங்குபவர்கள் வரும் இடம்; **எதிர்ப்பு (R1/R2/R3)** என்றால் விலை உயரும்போது லாபம் எடுத்து விற்பவர்கள் வரும் இடம்.",
        "",
    ])

    # Section 1
    lines.append("### 1. எதிர்பார்க்கப்படும் தொடக்கம் மற்றும் முந்தைய நாள் முடிவு")
    if gift.get("available"):
        n_close = float(indices["NIFTY"]["close"])
        n_est = open_est.get("NIFTY") or {}
        implied_gap = float(n_est.get("implied_gap_pts", round(float(gift["last"]) - n_close, 2)))
        fut_c = n_est.get("nifty_futures_close")
        fut_b = n_est.get("nifty_futures_basis", 0.0)
        basis_ta = (
            f"நிஃப்டி ஃபியூச்சர் முடிவு {fmt_num(fut_c)} [{fmt_signed(fut_b)} பிரீமியம்] கழித்த உண்மையான ஸ்பாட் இடைவெளி"
            if fut_c
            else f"முந்தைய ஸ்பாட் முடிவு {fmt_num(n_close)} உடன் ஒப்பீடு"
        )
        if gift.get("is_pre_market"):
            tone = "நேர்மறை உயர்வுடன் (Gap-Up)" if implied_gap > 25 else ("சரிவுடன் (Gap-Down)" if implied_gap < -25 else "சமநிலையான அல்லது லேசான நகர்வுடன்")
            lines.append(
                f"- **GIFT நிஃப்டி (காலை நேர முன்னோட்டம்):** GIFT நிஃப்டி ஒரு ஃபியூச்சர்ஸ் ஒப்பந்தம் என்பதால், அதன் விலையான **{fmt_num(gift['last'])}** ({fmt_signed(gift['points_change'])} புள்ளிகள் / {fmt_signed(gift['pct_change'])}%; நேரம் {gift['timestamp_ist']} IST)-இலிருந்து ஃபியூச்சர்ஸ் பிரீமியத்தைக் கழித்துப் பார்த்தால், சந்தை **{tone}** (**{fmt_signed(implied_gap)} புள்ளிகள்**, {basis_ta}) தொடங்க வாய்ப்புள்ளது."
            )
        else:
            o_val = gift.get("open")
            o_txt = f"தொடக்கம் {fmt_num(o_val)} / உச்சம் {fmt_num(gift.get('high'))} / தாழ்வு {fmt_num(gift.get('low'))} | " if o_val else ""
            lines.append(
                f"- **GIFT நிஃப்டி (நேரடி நிலவரம், நேரம் {gift['timestamp_ist']} IST):** {o_txt}தற்போதைய விலை **{fmt_num(gift['last'])}** ({fmt_signed(gift['points_change'])} புள்ளிகள் / {fmt_signed(gift['pct_change'])}%). *(ஃபியூச்சர்ஸ் பிரீமியம் கழித்த தொடக்க மதிப்பீடு: {fmt_signed(implied_gap)} புள்ளிகள், {basis_ta}.)*"
            )
        if open_est:
            est_bits = []
            for sym, lbl in (("NIFTY", "நிஃப்டி 50"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "பிஎஸ்இ சென்செக்ஸ்")):
                e = open_est.get(sym)
                if e:
                    est_bits.append(f"**{lbl}:** சுமார் {fmt_num(e['estimated_open_low'], 0)} – {fmt_num(e['estimated_open_high'], 0)} ({fmt_signed(e['implied_gap_pts'], 0)} புள்ளிகள் / {fmt_signed(e['implied_gap_pct'])}%)")
            if est_bits:
                lines.append("- **மூன்று குறியீடுகளுக்கான தொடக்க வரம்பு (பிரீமியம் சரிசெய்யப்பட்ட மதிப்பீடு):** " + " | ".join(est_bits) + ".")
    else:
        lines.append("- **GIFT நிஃப்டி அறிகுறி:** நேரடி GIFT நிஃப்டி தரவு கிடைக்கவில்லை; காலை 9:07 IST முன்-திறப்பு நிலையையும் கீழே உள்ள ஃபியூச்சர்ஸ் நிலைகளையும் கவனிக்கவும்.")

    fut_parts = []
    for sym, lbl in (("NIFTY", "நிஃப்டி"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "சென்செக்ஸ்")):
        ch = data["option_chains"].get(sym) or {}
        nf = ch.get("near_futures")
        if nf:
            basis = round(float(nf["close"]) - float(indices[sym]["close"]), 2)
            fut_parts.append(f"{lbl} ஃபியூச்சர் ({nf['expiry']}): {fmt_num(nf['close'])} ({fmt_signed(basis)} வேறுபாடு, OI {fmt_oi_abs_ta(nf['oi'])}, ΔOI {fmt_oi_ta(nf['chng_oi'])})")
    if fut_parts:
        lines.append("- **குறியீட்டு ஃபியூச்சர்ஸ் நிலை (முந்தைய EOD):** " + " | ".join(fut_parts) + ".")

    us_parts = []
    for key, lbl in (("sp500", "S&P 500"), ("nasdaq", "Nasdaq")):
        g = gc.get(key) or {}
        if g.get("close"):
            us_parts.append(f"{lbl} {fmt_num(g['close'])} ({fmt_signed(g.get('pct_change'))}%)")
    if us_parts:
        lines.append("- **உலகளாவிய சந்தை அறிகுறிகள்:** " + " | ".join(us_parts) + ".")

    lines.extend([
        "",
        "| குறியீடு | முந்தைய முடிவு | மாற்றம் | தொடக்கம் | உச்சம் | தாழ்வு |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ])
    for sym, lbl in (("NIFTY", "நிஃப்டி 50"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "பிஎஸ்இ சென்செக்ஸ்")):
        idx = indices[sym]
        lines.append(
            f"| **{lbl}** | **{fmt_num(idx.get('close'))}** | {fmt_signed(idx.get('points_change'))} ({fmt_signed(idx.get('pct_change'))}%) | {fmt_num(idx.get('open'))} | {fmt_num(idx.get('high'))} | {fmt_num(idx.get('low'))} |"
        )

    # Section 2
    lines.extend([
        "",
        "### 2. இன்றைய ஆதரவு மற்றும் எதிர்ப்பு நிலைகள் (பிவட் அட்டவணை)",
        "",
        "| குறியீடு | S3 | S2 | S1 | பிவட் (PP) | R1 | R2 | R3 | எதிர்பார்க்கப்படும் முழுநாள் வரம்பு |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ])
    for sym, lbl in (("NIFTY", "நிஃப்டி 50"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "பிஎஸ்இ சென்செக்ஸ்")):
        p = pivots[sym]
        r_lo, r_hi, _, ta_note = expected_range(sym, data)
        lines.append(
            f"| **{lbl}** | {fmt_num(p['S3'])} | {fmt_num(p['S2'])} | {fmt_num(p['S1'])} | **{fmt_num(p['PP'])}** | {fmt_num(p['R1'])} | {fmt_num(p['R2'])} | {fmt_num(p['R3'])} | **{fmt_num(r_lo, 0)} – {fmt_num(r_hi, 0)}** ({ta_note}) |"
        )

    # Section 3
    lines.extend([
        "",
        f"### 3. முந்தைய நாள் EOD ஆப்ஷன் தரவு அட்டவணை மற்றும் 5-மண்டல பகுப்பாய்வு ({eod})",
        "",
        "| அளவீடு | நிஃப்டி 50 | பேங்க் நிஃப்டி | பிஎஸ்இ சென்செக்ஸ் |",
        "| :--- | :---: | :---: | :---: |",
    ])

    def add_eod_row_ta(label: str, fn) -> None:
        cells = [fn(zones[s]) if zones[s].get("available") else "கிடைக்கவில்லை" for s in ("NIFTY", "BANKNIFTY", "SENSEX")]
        lines.append(f"| **{label}** | {cells[0]} | {cells[1]} | {cells[2]} |")

    add_eod_row_ta("அருகிலுள்ள காலாவதி", lambda z: z["expiry"] + (" (இன்று)" if z["is_expiry_today"] else ""))
    add_eod_row_ta("காலாவதி OI PCR", lambda z: f"{z['pcr']:.2f} (மொத்தம்: {z['overall_pcr']:.2f})")
    add_eod_row_ta("மேக்ஸ் பெயின் (Max Pain)", lambda z: f"**{z['max_pain']:,}**")
    add_eod_row_ta("ATM ஸ்ட்ராடில்", lambda z: f"{z['atm_strike']:,} (₹{z['straddle_price']:.2f})")
    add_eod_row_ta("ஸ்ட்ராடில் பிரேக்ஈவன் வரம்பு", lambda z: f"{fmt_num(z['straddle_lower_be'])} – {fmt_num(z['straddle_upper_be'])}")
    add_eod_row_ta("அதிக புதிய புட் OI சேர்க்கை", lambda z: f"{z['pe_fresh_act']['strike']:,} PE ({fmt_oi_ta(z['pe_fresh_act']['chng_oi'])})")
    add_eod_row_ta("அதிகபட்ச மொத்த புட் OI", lambda z: f"{z['pe_total']['strike']:,} PE ({fmt_oi_abs_ta(z['pe_total']['oi'])})")
    add_eod_row_ta("அதிக புதிய கால் OI சேர்க்கை", lambda z: f"{z['ce_fresh_act']['strike']:,} CE ({fmt_oi_ta(z['ce_fresh_act']['chng_oi'])})")
    add_eod_row_ta("அதிகபட்ச மொத்த கால் OI", lambda z: f"{z['ce_total']['strike']:,} CE ({fmt_oi_abs_ta(z['ce_total']['oi'])})")

    for sym, lbl in (("NIFTY", "நிஃப்டி 50"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "பிஎஸ்இ சென்செக்ஸ்")):
        z = zones[sym]
        lines.append("")
        if not z.get("available"):
            lines.extend([
                f"**{lbl} — 5-மண்டல நிலைகள் (பிவட் அடிப்படை)**",
                f"- **மேக்ஸ் பெயின்:** {z['max_pain']}",
                f"- **விற்பனையாளர் ஆதரவு:** {z['seller_support']}",
                f"- **DII வலுவான ஆதரவு:** {z['dii_strong_support']}",
                f"- **உடனடி எதிர்ப்பு:** {z['resistance']}",
                f"- **வலுவான எதிர்ப்பு:** {z['strong_resistance']}",
            ])
            continue

        pin_note = (
            "இன்று காலாவதி நாள் — தெளிவான பிரேக்அவுட் இல்லையெனில் மேக்ஸ் பெயின் அருகே வலுவான ஈர்ப்பு இருக்கும்."
            if z["is_expiry_today"]
            else f"{z['expiry']} காலாவதியை நோக்கி நகர்கிறது; ஸ்பாட் விலை மேக்ஸ் பெயினுடன் {fmt_signed(z['spot_vs_max_pain'], 0)} புள்ளிகள் வேறுபாட்டில் உள்ளது."
        )
        wing_pe = (
            f" (தொலைவு ஹெட்ஜ்: {z['pe_fresh_raw']['strike']:,} PE {fmt_oi_ta(z['pe_fresh_raw']['chng_oi'])})"
            if z["pe_fresh_raw"]["strike"] != z["pe_fresh_act"]["strike"]
            else ""
        )
        wing_ce = (
            f" (தொலைவு ஹெட்ஜ்: {z['ce_fresh_raw']['strike']:,} CE {fmt_oi_ta(z['ce_fresh_raw']['chng_oi'])})"
            if z["ce_fresh_raw"]["strike"] != z["ce_fresh_act"]["strike"]
            else ""
        )
        sec_pe = f"; அடுத்த புட் தளம் {z['pe_total_2']['strike']:,} PE ({fmt_oi_abs_ta(z['pe_total_2']['oi'])})" if z.get("pe_total_2") else ""
        sec_ce = f"; அடுத்த கால் சுவர் {z['ce_total_2']['strike']:,} CE ({fmt_oi_abs_ta(z['ce_total_2']['oi'])})" if z.get("ce_total_2") else ""

        be_lower_ta = (
            f"ஸ்ட்ராடில் கீழ் பிரேக்ஈவன் **{fmt_num(z['straddle_lower_be'])}**"
            if z.get("dte_calendar_days", 0) <= 2
            else f"இன்றைய 1-நாள் ஸ்ட்ராடில் எல்லை **{fmt_num(z['daily_lower_be'])}** ({z['expiry']} காலாவதி பிரேக்ஈவன் {fmt_num(z['straddle_lower_be'])})"
        )
        be_upper_ta = (
            f"ஸ்ட்ராடில் மேல் பிரேக்ஈவன் **{fmt_num(z['straddle_upper_be'])}**"
            if z.get("dte_calendar_days", 0) <= 2
            else f"இன்றைய 1-நாள் ஸ்ட்ராடில் மேல் எல்லை **{fmt_num(z['daily_upper_be'])}** ({z['expiry']} காலாவதி பிரேக்ஈவன் {fmt_num(z['straddle_upper_be'])})"
        )

        lines.extend([
            f"**{lbl} (காலாவதி: {z['expiry']}) — தெளிவான 5-மண்டல நிலைகள் (எளிமையான அர்த்தத்துடன்)**",
            f"- **மேக்ஸ் பெயின் (Max Pain):** **{z['max_pain']:,}** | PCR **{z['pcr']:.2f}** — ஆப்ஷன் விற்பனையாளர்களுக்கு மிகக் குறைந்த நஷ்டம் ஏற்படும் இடம். {pin_note}",
            f"- **விற்பனையாளர் ஆதரவு (Seller Support):** **{z['seller_support_band']}** — ஸ்பாட்டுக்குக் கீழே புதியதாக அதிக புட் ஆப்ஷன்கள் விற்கப்பட்ட இடம் (**{z['pe_fresh_act']['strike']:,} PE**, {fmt_oi_ta(z['pe_fresh_act']['chng_oi'])}, மொத்தம் {fmt_oi_abs_ta(z['pe_fresh_act']['oi'])}){wing_pe} மற்றும் {be_lower_ta}. இதன் கீழ் சென்றால் சரிவு வேகமாகலாம்.",
            f"- **DII வலுவான ஆதரவு (DII Strong Support):** **{z['pe_total']['strike']:,}** — ஸ்பாட்டுக்குக் கீழே உள்ள வலுவான புட் OI தளம் (**{z['pe_total']['strike']:,} PE**, {fmt_oi_abs_ta(z['pe_total']['oi'])}){sec_pe}. விலை இங்கே வந்தால் உள்நாட்டு நிறுவனங்கள் (DII) வாங்கி சந்தையைத் தாங்கும் வாய்ப்பு அதிகம் ({z['dii_ctx_ta']}).",
            f"- **உடனடி எதிர்ப்பு (Resistance):** **{z['resistance_band']}** — {be_upper_ta} மற்றும் ஸ்பாட்டுக்கு மேலே புதிய கால் OI சேர்க்கை (**{z['ce_fresh_act']['strike']:,} CE**, {fmt_oi_ta(z['ce_fresh_act']['chng_oi'])}, மொத்தம் {fmt_oi_abs_ta(z['ce_fresh_act']['oi'])}){wing_ce}. இங்கே முதலில் லாபப் பதிவு (selling) வரலாம்.",
            f"- **வலுவான எதிர்ப்பு (Strong Resistance):** **{z['ce_total']['strike']:,}** — ஸ்பாட்டுக்கு மேலே அதிகபட்ச கால் OI சுவர் (**{z['ce_total']['strike']:,} CE**, {fmt_oi_abs_ta(z['ce_total']['oi'])}){sec_ce}. இதைத் தாண்டி நிலைத்தால் மட்டுமே பெரிய ஏற்றம் (breakout / short-covering) வரும்.",
        ])

    # Section 4
    lines.extend([
        "",
        "### 4. முக்கிய சந்தை இயக்கிகள் (Key Triggers)",
        f"- **இந்தியா VIX மற்றும் எதிர்பார்க்கப்படும் நகர்வு:** **{fmt_num(vix['vix_close'])}** ({fmt_signed(vix['vix_points_change'])} / {fmt_signed(vix['vix_pct_change'])}%). ஒரு நாள் 1σ நகர்வு: **±{vix['daily_1sigma_pct']:.2f}%** (நிஃப்டி ±{fmt_num(vix['per_index']['NIFTY']['daily_1sigma_pts'], 0)} | பேங்க் நிஃப்டி ±{fmt_num(vix['per_index']['BANKNIFTY']['daily_1sigma_pts'], 0)} | சென்செக்ஸ் ±{fmt_num(vix['per_index']['SENSEX']['daily_1sigma_pts'], 0)} புள்ளிகள்); வாராந்திர 1σ: **±{vix['weekly_1sigma_pct']:.2f}%**.",
    ])

    oi_summary = []
    for sym, lbl in (("NIFTY", "நிஃப்டி"), ("BANKNIFTY", "பேங்க் நிஃப்டி"), ("SENSEX", "சென்செக்ஸ்")):
        z = zones[sym]
        if z.get("available"):
            oi_summary.append(f"{lbl} PCR {z['pcr']:.2f} / மேக்ஸ் பெயின் {z['max_pain']:,}")
    if oi_summary:
        lines.append("- **OI / மேக்ஸ் பெயின் / PCR நிலை:** " + " | ".join(oi_summary) + ".")

    brent = crude.get("brent") or {}
    wti = crude.get("wti") or {}
    if brent.get("close") or wti.get("close"):
        lines.append(
            f"- **கச்சா எண்ணெய் (Crude Oil):** பிரென்ட் **${fmt_num(brent.get('close'))}/பீப்பாய்** ({fmt_signed(brent.get('pct_change'))}%) | WTI **${fmt_num(wti.get('close'))}/பீப்பாய்** ({fmt_signed(wti.get('pct_change'))}%)."
        )
    else:
        lines.append("- **கச்சா எண்ணெய்:** நேரடி கச்சா எண்ணெய் தரவு கிடைக்கவில்லை.")

    if fii_dii.get("available") and fii_dii.get("fii") and fii_dii.get("dii"):
        fii = fii_dii["fii"]
        dii = fii_dii["dii"]
        lines.append(
            f"- **FII / DII பண வரவு (தற்காலிக தரவு, {fii_dii.get('date', eod)}):** வெளிநாட்டு நிறுவனங்கள் (FII) நிகரம் **{fmt_signed(fii['net_cr'])} கோடி** (வாங்குதல் ₹{fmt_num(fii['buy_cr'])} கோடி / விற்பனை ₹{fmt_num(fii['sell_cr'])} கோடி) | உள்நாட்டு நிறுவனங்கள் (DII) நிகரம் **{fmt_signed(dii['net_cr'])} கோடி** (வாங்குதல் ₹{fmt_num(dii['buy_cr'])} கோடி / விற்பனை ₹{fmt_num(dii['sell_cr'])} கோடி). எளிமையாக: FII மற்றும் DII இருவரும் வாங்கும் போது சந்தை வலிமையாக இருக்கும்; ஒருவருக்கொருவர் எதிராக இருக்கும்போது ஏற்ற இறக்கம் (volatility) அதிகமாக இருக்கும்."
        )
    else:
        lines.append("- **FII / DII பண வரவு:** தற்காலிக FII/DII தரவு கிடைக்கவில்லை.")

    if part_oi.get("available") and part_oi.get("participants", {}).get("FII"):
        pts = part_oi["participants"]
        f_net = pts["FII"]["fut_idx_net"]
        d_net = pts.get("DII", {}).get("fut_idx_net", 0)
        c_net = pts.get("Client", {}).get("fut_idx_net", 0)
        p_net = pts.get("Pro", {}).get("fut_idx_net", 0)
        explain_ta = (
            "இதன் அர்த்தம்: வெளிநாட்டு நிறுவனங்கள் இன்னும் சந்தை குறையும் என்ற பாதுகாப்பு (hedge/short) நிலையில் அதிக ஒப்பந்தங்களை வைத்துள்ளன."
            if f_net < 0
            else "இதன் அர்த்தம்: வெளிநாட்டு நிறுவனங்கள் சந்தை உயரும் என்ற நம்பிக்கையில் (long) அதிக ஒப்பந்தங்களை வைத்துள்ளன."
        )
        lines.append(
            f"- **FII இன்டெக்ஸ் ஃபியூச்சர்ஸ் நிலை ({part_oi['date']} EOD):** FII **{fmt_oi_ta(f_net)} ஒப்பந்தங்கள்** | DII {fmt_oi_ta(d_net)} | Pro {fmt_oi_ta(p_net)} | சில்லறை முதலீட்டாளர்கள் (Client) {fmt_oi_ta(c_net)}. {explain_ta}"
        )

    # Section 5 (Tamil beginner-friendly): US Stocks, Treasury Yields & Policy
    lines.extend([
        "",
        "### 5. அமெரிக்கப் பங்குகள், பத்திர மகசூல் மற்றும் வட்டி விகிதக் குறிப்புகள்",
    ])
    us_ta = []
    for key, lbl in (("sp500", "S&P 500"), ("nasdaq", "Nasdaq"), ("dow", "Dow Jones"), ("us10y", "அமெரிக்க 10Y பத்திர மகசூல்")):
        g = gc.get(key) or {}
        if g.get("close"):
            sfx = "%" if key == "us10y" else ""
            us_ta.append(f"**{lbl}:** {fmt_num(g['close'])}{sfx} ({fmt_signed(g.get('pct_change'))}%)")
    if us_ta:
        lines.append("- " + " | ".join(us_ta))
    us10y_val = (gc.get("us10y") or {}).get("close")
    if us10y_val:
        y_note = (
            "பத்திர மகசூல் 4.5%–5% அருகில் அதிகமாக இருந்தால், அமெரிக்க வட்டி விகிதம் அதிகமாகவே இருக்கும் என்று அர்த்தம்; இதனால் இந்தியப் பங்குகளில் அந்நிய முதலீடு (FII) கொஞ்சம் தயங்கும்."
            if float(us10y_val) >= 4.5
            else "பத்திர மகசூல் மிதமாக இருப்பதால் பங்குச்சந்தைகளுக்கு பெரிய வட்டி அழுத்தம் இல்லை."
        )
        lines.append(f"- **எளிமையான அர்த்தம்:** {y_note}")
    us_cnt = len(headlines_by_topic.get("us_fed") or [])
    if us_cnt:
        lines.append(f"- மேலுள்ள ஆங்கிலப் பகுதியில் அமெரிக்க ஃபெட்/வட்டி/கருவூலச் செய்திகள் ({us_cnt}) இணைக்கப்பட்டுள்ளன.")

    # Section 6 (Tamil beginner-friendly): Geopolitics
    lines.extend([
        "",
        "### 6. உலக அரசியல் மற்றும் போர்ப் பதற்றங்கள் (ஈரான்–அமெரிக்கா, ரஷ்யா–உக்ரைன்)",
    ])
    geo_cnt = len(headlines_by_topic.get("geopolitics") or [])
    lines.append(
        f"- **நிலைமை:** இன்று முக்கிய உலக அரசியல் / போர் / கச்சா எண்ணெய் சார்ந்த {geo_cnt} தலைப்புகள் ஆங்கிலப் பகுதியில் இணைக்கப்பட்டுள்ளன."
        if geo_cnt
        else "- **நிலைமை:** தற்போதைய செய்தித் தொகுப்பில் புதிய பெரிய உலக அரசியல் அதிர்ச்சி செய்தி இல்லை."
    )
    lines.append("- **முதலீட்டாளர்களுக்கான அர்த்தம்:** மத்திய கிழக்கு (ஈரான்–அமெரிக்கா / ஹார்முஸ்) அல்லது ரஷ்யா–உக்ரைன் பதற்றம் அதிகரித்தால் கச்சா எண்ணெய் விலை உயரும்; இந்தியா பெரும்பாலான எண்ணெயை இறக்குமதி செய்வதால், எண்ணெய் விலை உயர்வு நமது சந்தைக்கு எதிர்மறையாக இருக்கும்.")

    # Section 7 (Tamil beginner-friendly): FX, SEBI PIT/SAST & Bulk/Block Deals
    lines.extend([
        "",
        "### 7. ரூபாய் மதிப்பு, SEBI அறிவிப்புகள் மற்றும் பெரிய பங்குப் பரிவர்த்தனைகள் (Bulk/Block Deals)",
    ])
    fx = gc.get("usdinr") or {}
    if fx.get("close"):
        lines.append(
            f"- **அமெரிக்க டாலருக்கு நிகரான ரூபாய் (USD/INR):** ₹{fmt_num(fx['close'])} ({fmt_signed(fx.get('pct_change'))}%). *எளிமையாக:* டாலர் வலுப்பெற்று ரூபாய் பலவீனமானால் அந்நிய முதலீடு வெளியேறும் அபாயம் கூடும்; ஆனால் IT மற்றும் ஏற்றுமதி நிறுவனங்களுக்கு இது சாதகம்."
        )
    sebi_items = sebi.get("items") or []
    if sebi_items:
        lines.append("- **சமீபத்திய NSE/SEBI நிறுவன அறிவிப்புகள்:**")
        for s in sebi_items:
            lines.append(f"  - **{s['symbol']}** — {s['category_ta']} ({s['timestamp']})")
        lines.append("  - *(PIT = நிறுவன உள்நபர்கள் பங்கு வாங்குதல்/விற்றல்; SAST = பெரிய பங்கு வாங்குதல்/கையகப்படுத்தல்; Trading Window = காலாண்டு முடிவுகளுக்கு முன் உள்ள தடைக்காலம்.)*")
    else:
        lines.append("- **SEBI அறிவிப்புகள்:** இந்த நேரத்தில் புதிய PIT/SAST அறிவிப்பு தரவு கிடைக்கவில்லை.")
    deal_items = deals.get("items") or []
    if deal_items:
        lines.append(f"- **பெரிய பரிவர்த்தனைகள் — Bulk / Block Deals ({deals.get('as_on_date', eod)}):**")
        for d in deal_items:
            side_ta = "வாங்குதல்" if "BUY" in d["side"].upper() else ("விற்பனை" if "SELL" in d["side"].upper() else d["side"])
            lines.append(f"  - **{d['symbol']}** ({d['type']} {side_ta}): ₹{fmt_num(d['value_cr'])} கோடி — {d['client']}")

    # Section 8 (Tamil beginner-friendly): Other Global Markets, Gold & Domestic News
    lines.extend([
        "",
        "### 8. மற்ற உலகச் சந்தைகள், தங்கம் மற்றும் இந்தியச் சந்தைச் செய்திகள்",
    ])
    gm_ta = []
    for key, lbl in (("hang_seng", "ஹாங் செங் (ஆசியா)"), ("ftse", "FTSE 100 (ஐரோப்பா)"), ("gold", "தங்கம் (டாலர்/அவுன்ஸ்)")):
        g = gc.get(key) or {}
        if g.get("close"):
            gm_ta.append(f"**{lbl}:** {fmt_num(g['close'])} ({fmt_signed(g.get('pct_change'))}%)")
    if gm_ta:
        lines.append("- " + " | ".join(gm_ta))
    lines.append("- **எளிமையான அர்த்தம்:** ஆசிய, ஐரோப்பிய சந்தைகள் பச்சை நிறத்தில் இருந்தால் காலை தொடக்கத்திற்கு ஆதரவு கிடைக்கும்; தங்கம் விலை வேகமாக உயர்ந்தால் உலக முதலீட்டாளர்கள் பாதுகாப்பான முதலீட்டை நாடுகிறார்கள் (சந்தையில் பயம் உள்ளது) என்று அர்த்தம்.")
    ind_cnt = len(headlines_by_topic.get("india_markets") or [])
    if ind_cnt:
        lines.append(f"- இன்று முக்கிய இந்தியச் சந்தை / துறை சார்ந்த {ind_cnt} தலைப்புகள் ஆங்கிலப் பகுதியில் இணைக்கப்பட்டுள்ளன.")

    if ms["is_market_holiday"]:
        lines.append(f"- **அடுத்த அமர்வு முன்னோட்டம் ({ms['next_trading_day']}):** அடுத்த சந்தை திறப்பில் உலகளாவிய அறிகுறிகள் மற்றும் முந்தைய பிவட் நிலைகளை (நிஃப்டி PP {fmt_num(pivots['NIFTY']['PP'])}, பேங்க் நிஃப்டி PP {fmt_num(pivots['BANKNIFTY']['PP'])}, சென்செக்ஸ் PP {fmt_num(pivots['SENSEX']['PP'])}) கவனிக்கவும்.")

    return "\n".join(lines).strip()


def markdown_to_html_fragment(md_text: str) -> str:
    """Minimal deterministic Markdown-to-HTML converter for Tamil PDF rendering."""
    import re

    out: list[str] = []
    lines = md_text.splitlines()
    i = 0

    def inline_fmt(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        return s

    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|---") or (line.startswith("|") and i + 1 < len(lines) and ":---" in lines[i + 1]):
            headers = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append("<table><thead><tr>" + "".join(f"<th>{inline_fmt(h)}</th>" for h in headers) + "</tr></thead><tbody>")
            for r in rows:
                out.append("<tr>" + "".join(f"<td>{inline_fmt(c)}</td>" for c in r) + "</tr>")
            out.append("</tbody></table>")
            continue
        if line.startswith("## "):
            out.append(f"<h1>{inline_fmt(line[3:])}</h1>")
        elif line.startswith("### "):
            out.append(f"<h2>{inline_fmt(line[4:])}</h2>")
        elif line.startswith("> "):
            out.append(f"<blockquote>{inline_fmt(line[2:])}</blockquote>")
        elif line.startswith("- "):
            items = []
            while i < len(lines) and lines[i].strip().startswith("- "):
                items.append(f"<li>{inline_fmt(lines[i].strip()[2:])}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        else:
            out.append(f"<p>{inline_fmt(line)}</p>")
        i += 1
    return "\n".join(out)


def build_tamil_html(tamil_md: str, data: dict[str, Any]) -> str:
    body = markdown_to_html_fragment(tamil_md)
    title = f"இந்திய பங்குச்சந்தை காலை முன்னோட்டம் - {data['as_of_ist']}"
    return f"""<!DOCTYPE html>
<html lang="ta">
<head>
<meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
  @page {{ size: A4; margin: 12mm; }}
  body {{
    font-family: "Nirmala UI", "Noto Sans Tamil", "Latha", "Segoe UI", sans-serif;
    font-size: 9.5pt;
    line-height: 1.45;
    color: #1a202c;
    margin: 0;
  }}
  h1 {{
    font-size: 14pt;
    color: #0f3d6e;
    border-bottom: 2px solid #0f3d6e;
    padding-bottom: 4px;
    margin: 0 0 8px 0;
  }}
  h2 {{
    font-size: 11pt;
    color: #164e63;
    background: #eef6fb;
    padding: 5px 8px;
    border-left: 4px solid #0f3d6e;
    margin: 12px 0 6px 0;
    page-break-after: avoid;
  }}
  p {{ margin: 4px 0; }}
  ul {{ margin: 4px 0 8px 18px; padding: 0; }}
  li {{ margin: 3px 0; }}
  blockquote {{
    margin: 6px 0;
    padding: 6px 10px;
    background: #fff7ed;
    border-left: 4px solid #c2410c;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    margin: 6px 0 10px 0;
    font-size: 8.5pt;
    page-break-inside: avoid;
  }}
  th, td {{
    border: 1px solid #cbd5e1;
    padding: 4px 5px;
    text-align: center;
  }}
  th {{
    background: #0f3d6e;
    color: #ffffff;
    font-weight: 700;
  }}
  td:first-child, th:first-child {{ text-align: left; }}
  tr:nth-child(even) td {{ background: #f8fafc; }}
</style>
</head>
<body>
{body}
</body>
</html>
"""


def build_bilingual_html(en_md: str, ta_md: str, data: dict[str, Any]) -> str:
    en_body = markdown_to_html_fragment(en_md)
    ta_body = markdown_to_html_fragment(ta_md)
    title = f"Indian Market Morning Briefing (Bilingual) - {data['as_of_ist']}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
  @page {{ size: A4; margin: 10mm; }}
  body {{
    font-family: "Nirmala UI", "Segoe UI", "Noto Sans Tamil", "Latha", sans-serif;
    font-size: 8.6pt;
    line-height: 1.4;
    color: #1a202c;
    margin: 0;
  }}
  h1 {{
    font-size: 13pt;
    color: #0f3d6e;
    border-bottom: 2px solid #0f3d6e;
    padding-bottom: 3px;
    margin: 0 0 6px 0;
  }}
  h2 {{
    font-size: 10pt;
    color: #164e63;
    background: #eef6fb;
    padding: 4px 8px;
    border-left: 4px solid #0f3d6e;
    margin: 8px 0 4px 0;
    page-break-after: avoid;
  }}
  p {{ margin: 3px 0; }}
  ul {{ margin: 3px 0 6px 16px; padding: 0; }}
  li {{ margin: 2px 0; }}
  blockquote {{
    margin: 5px 0;
    padding: 5px 9px;
    background: #fff7ed;
    border-left: 4px solid #c2410c;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    margin: 4px 0 8px 0;
    font-size: 8pt;
    page-break-inside: avoid;
  }}
  th, td {{
    border: 1px solid #cbd5e1;
    padding: 3px 4px;
    text-align: center;
  }}
  th {{
    background: #0f3d6e;
    color: #ffffff;
    font-weight: 700;
  }}
  td:first-child, th:first-child {{ text-align: left; }}
  tr:nth-child(even) td {{ background: #f8fafc; }}
  .page-break {{ page-break-before: always; }}
</style>
</head>
<body>
<section lang="en">
{en_body}
</section>
<section lang="ta" class="page-break">
{ta_body}
</section>
</body>
</html>
"""


def generate_all(
    as_of: dt.date | None = None,
    out_dir: Path = OUTPUT_DIR,
    retention_days: int = 30,
    offline_fixture: bool = False,
) -> dict[str, Any]:
    data = build_offline_fixture_bundle(as_of=as_of) if offline_fixture else fetch_eod_bundle(as_of=as_of, save_json=True)
    zones = {sym: extract_zones(sym, data) for sym in ("NIFTY", "BANKNIFTY", "SENSEX")}

    en_md = build_english_markdown(data, zones)
    ta_md = build_tamil_markdown(data, zones)
    full_md = en_md + "\n\n---\n\n" + ta_md + "\n"
    sha256_digest = hashlib.sha256(full_md.encode("utf-8")).hexdigest()

    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "report.md"
    tamil_html_path = out_dir / "tamil_briefing.html"
    bilingual_html_path = out_dir / "bilingual_briefing.html"
    payload_path = out_dir / "publication_payload.json"

    report_path.write_text(full_md, encoding="utf-8")
    tamil_html_path.write_text(build_tamil_html(ta_md, data), encoding="utf-8")
    bilingual_html_path.write_text(build_bilingual_html(en_md, ta_md, data), encoding="utf-8")

    pub_payload = {
        "schema_version": "1.0.0",
        "event": "market_briefing.published",
        "run_id": os.environ.get("GITHUB_RUN_ID", f"local-{data['as_of_ist']}"),
        "generated_at_ist": data["generated_at_ist"],
        "briefing_date_ist": data["as_of_ist"],
        "prior_eod_date": data["prior_eod_date"],
        "is_market_holiday": data["market_status"]["is_market_holiday"],
        "market_status": data["market_status"],
        "indices": data["indices"],
        "pivots": data["pivots"],
        "zones": zones,
        "triggers": {
            "india_vix": data["india_vix_implied"],
            "crude_oil": data["crude_oil"],
            "fii_dii_cash": data["fii_dii_cash"],
            "gift_nifty": data["gift_nifty"],
            "opening_estimates": data.get("opening_estimates"),
        },
        "markdown_en": en_md,
        "markdown_ta": ta_md,
        "markdown_full": full_md,
        "sha256_digest": sha256_digest,
    }
    payload_path.write_text(json.dumps(pub_payload, indent=2, ensure_ascii=False), encoding="utf-8")
    cleanup_info = purge_old_reports(
        retention_days=retention_days,
        target_dirs=[out_dir, BASE_DIR / "data", BASE_DIR / "pdf"],
    )

    return {
        "report": str(report_path),
        "tamil_html": str(tamil_html_path),
        "bilingual_html": str(bilingual_html_path),
        "payload": str(payload_path),
        "retention_cleanup": cleanup_info,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate English + Tamil morning briefing and publication payload.")
    parser.add_argument("--as-of", help="Target date YYYY-MM-DD (defaults to today IST).")
    parser.add_argument("--out-dir", default=str(OUTPUT_DIR), help="Output directory for generated artifacts.")
    parser.add_argument("--retention-days", type=int, default=30, help="Auto-delete local reports/PDFs older than N days (default: 30).")
    parser.add_argument("--offline-fixture", action="store_true", help="Use deterministic URL-free fixture (for unauthenticated PR CI checks).")
    args = parser.parse_args()
    as_of = dt.date.fromisoformat(args.as_of) if args.as_of else dt.datetime.now(IST).date()
    result = generate_all(
        as_of=as_of,
        out_dir=Path(args.out_dir),
        retention_days=args.retention_days,
        offline_fixture=args.offline_fixture,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
