#!/usr/bin/env python3
"""
Deterministic EOD Market Data, Holiday Calendar, Pre-Market Cue & Tamil PDF Engine
for the Weekday Indian Market Morning Briefing (Nifty 50, Bank Nifty, BSE Sensex).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import re
import shutil
import subprocess
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from config_loader import load_runtime_config

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"


def _cfg() -> dict[str, Any]:
    return load_runtime_config()


def http_get(url: str, timeout: int = 25, extra_headers: dict[str, str] | None = None) -> bytes:
    hdrs = dict(HEADERS)
    if extra_headers:
        hdrs.update(extra_headers)
    req = Request(url, headers=hdrs)
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    s = str(val).strip().replace(",", "")
    if not s or s == "-":
        return default
    try:
        return float(s)
    except ValueError:
        return default


def to_int(val: Any, default: int = 0) -> int:
    return int(round(to_float(val, float(default))))


def compute_pivots(high: float, low: float, close: float) -> dict[str, float]:
    pp = (high + low + close) / 3.0
    r1 = 2.0 * pp - low
    s1 = 2.0 * pp - high
    r2 = pp + (high - low)
    s2 = pp - (high - low)
    r3 = high + 2.0 * (pp - low)
    s3 = low - 2.0 * (high - pp)
    return {
        "S3": round(s3, 2),
        "S2": round(s2, 2),
        "S1": round(s1, 2),
        "PP": round(pp, 2),
        "R1": round(r1, 2),
        "R2": round(r2, 2),
        "R3": round(r3, 2),
    }


def fetch_holiday_status(as_of: dt.date) -> dict[str, Any]:
    calendar: dict[str, dict[str, Any]] = {}
    source = "weekday_fallback"
    try:
        hol_url = str(_cfg().get("holidays_url") or "").strip()
        if hol_url:
            raw = json.loads(http_get(hol_url, timeout=15).decode("utf-8"))
            for row in raw.get("data") or []:
                if row.get("date"):
                    calendar[row["date"]] = row
            if calendar:
                source = "exchange_holiday_feed"
    except Exception:
        pass

    def is_open_exchange(day: dt.date, exchange: str) -> bool:
        entry = calendar.get(day.isoformat(), {})
        open_ex = {x.get("exchange") for x in (entry.get("open_exchanges") or [])}
        closed_ex = set(entry.get("closed_exchanges") or [])
        if exchange in open_ex:
            return True
        return day.weekday() < 5 and exchange not in closed_ex

    nse_open = is_open_exchange(as_of, "NSE")
    bse_open = is_open_exchange(as_of, "BSE")
    is_trading_day = nse_open or bse_open

    entry = calendar.get(as_of.isoformat(), {})
    reason = ""
    if not is_trading_day:
        if entry.get("description"):
            reason = str(entry["description"])
        elif as_of.weekday() >= 5:
            reason = f"Weekend ({as_of.strftime('%A')})"
        else:
            reason = "NSE/BSE Trading Holiday"

    next_day = as_of + dt.timedelta(days=1)
    for _ in range(14):
        if is_open_exchange(next_day, "NSE") or is_open_exchange(next_day, "BSE"):
            break
        next_day += dt.timedelta(days=1)

    return {
        "is_trading_day": is_trading_day,
        "is_market_holiday": not is_trading_day,
        "nse_open": nse_open,
        "bse_open": bse_open,
        "closure_reason": reason,
        "next_trading_day": next_day.isoformat(),
        "next_trading_weekday": next_day.strftime("%A"),
        "calendar_source": source,
    }


def fetch_gift_nifty(as_of: dt.date | None = None) -> dict[str, Any]:
    now_ist = dt.datetime.now(IST)
    target_date = as_of or now_ist.date()
    is_pre_market = now_ist.date() == target_date and now_ist.time() < dt.time(9, 15)
    cfg = _cfg()
    try:
        html = http_get(str(cfg["gift_nifty_url"]), timeout=15).decode("utf-8", errors="ignore")
        m = re.search(r'id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
        if not m:
            m = re.search(r"__NEXT_DATA__[^>]*>(.*?)</script>", html, re.S)
        if not m:
            raise ValueError("NEXT_DATA_missing")
        props = json.loads(m.group(1))["props"]["pageProps"]
        row = props["consumptionData"]["stockData"]
        last = to_float(row.get("lastprice"))
        prev = to_float(row.get("prevclose"))
        opening = to_float(row.get("open"))
        high = to_float(row.get("high"))
        low = to_float(row.get("low"))
        lastupd = str(row.get("lastupd") or "").strip()
        if last <= 0 or prev <= 0:
            raise ValueError("invalid_quote")
        chg = round(last - prev, 2)
        pct = round((last - prev) / prev * 100.0, 2)
        quote_pre_market = is_pre_market
        try:
            q_dt = dt.datetime.strptime(lastupd, "%d %b, %Y %H:%M").replace(tzinfo=IST)
            if q_dt.date() == target_date:
                quote_pre_market = q_dt.time() < dt.time(9, 15)
        except Exception:
            pass
        return {
            "available": True,
            "source": "GIFT Nifty Feed",
            "last": round(last, 2),
            "prev_close": round(prev, 2),
            "open": round(opening, 2),
            "high": round(high, 2),
            "low": round(low, 2),
            "points_change": chg,
            "pct_change": pct,
            "timestamp_ist": lastupd,
            "is_pre_market": quote_pre_market,
            "session_phase": "pre_market" if quote_pre_market else "post_open_or_intraday",
        }
    except Exception as mc_exc:
        try:
            ms_url = str(cfg.get("nse_market_status_url") or "")
            ms_ref = str(cfg.get("nse_base_referer") or "")
            ms_raw = json.loads(
                http_get(
                    ms_url,
                    timeout=12,
                    extra_headers={"Referer": ms_ref} if ms_ref else None,
                ).decode("utf-8")
            )
            gn = ms_raw.get("giftnifty") or {}
            last = to_float(gn.get("LASTPRICE"))
            chg = to_float(gn.get("DAYCHANGE"))
            pct = to_float(gn.get("PERCHANGE"))
            if last > 0:
                return {
                    "available": True,
                    "source": "GIFT Nifty Exchange Fallback",
                    "last": round(last, 2),
                    "prev_close": round(last - chg, 2),
                    "open": None,
                    "high": None,
                    "low": None,
                    "points_change": round(chg, 2),
                    "pct_change": round(pct, 2),
                    "timestamp_ist": str(gn.get("TIMESTMP") or "").strip(),
                    "is_pre_market": is_pre_market,
                    "session_phase": "pre_market" if is_pre_market else "post_open_or_intraday",
                }
        except Exception:
            pass
        return {"available": False, "error": str(mc_exc), "is_pre_market": is_pre_market}


def fetch_participant_oi(eod_date: dt.date) -> dict[str, Any]:
    """Fetch official Participant-wise OI CSV via encrypted runtime config template."""
    try:
        tpl = str(_cfg()["nse_participant_oi_tpl"])
        url = tpl.format(ddmmyyyy=eod_date.strftime("%d%m%Y"))
        raw = http_get(url, timeout=15).decode("utf-8-sig", errors="replace")
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if len(lines) < 3:
            return {"available": False, "error": "short_csv"}
        rows = list(csv.DictReader(io.StringIO("\n".join(lines[1:]))))
        participants: dict[str, dict[str, int]] = {}
        for r in rows:
            ct = (r.get("Client Type") or "").strip()
            if ct not in ("FII", "DII", "Client", "Pro"):
                continue
            fl = to_int(r.get("Future Index Long"))
            fs = to_int(r.get("Future Index Short"))
            cl = to_int(r.get("Option Index Call Long"))
            cs = to_int(r.get("Option Index Call Short"))
            pl = to_int(r.get("Option Index Put Long"))
            ps = to_int(r.get("Option Index Put Short"))
            participants[ct] = {
                "fut_idx_long": fl,
                "fut_idx_short": fs,
                "fut_idx_net": fl - fs,
                "opt_idx_call_net": cl - cs,
                "opt_idx_put_net": pl - ps,
            }
        if not participants:
            return {"available": False, "error": "no_participants"}
        return {
            "available": True,
            "date": eod_date.isoformat(),
            "source": "Exchange Participant OI",
            "participants": participants,
        }
    except Exception as exc:
        return {"available": False, "error": str(exc)}


def fetch_market_headlines(max_per_bucket: int = 3) -> dict[str, list[dict[str, str]]]:
    """Fetch categorized recent geopolitical, US/Fed, trade, and Indian market headlines via encrypted config RSS feeds."""
    raw_buckets = _cfg().get("rss_feeds") or {}
    buckets: dict[str, list[tuple[str, str]]] = {
        k: [(str(pair[0]), str(pair[1])) for pair in (raw_buckets.get(k) or []) if len(pair) >= 2]
        for k in ("us_fed", "geopolitics", "india_markets")
    }
    patterns = {
        "us_fed": re.compile(r"(fed|fomc|treasury|yield|bond|auction|rate|inflation|pce|cpi|dollar|tariff|trade|trump|us\b|chip)", re.I),
        "geopolitics": re.compile(r"(iran|hormuz|israel|gaza|oil|tanker|russia|ukraine|putin|war|missile|cuba|strike|sanction|china|taiwan)", re.I),
        "india_markets": re.compile(r"(nifty|sensex|bank|fii|dii|rbi|iip|gdp|rupee|sebi|ipo|result|profit|stake|deal|order|it\b|pharma|realty|auto)", re.I),
    }
    out: dict[str, list[dict[str, str]]] = {k: [] for k in buckets}
    seen: set[str] = set()
    for bucket, feed_list in buckets.items():
        pat = patterns[bucket]
        for src, url in feed_list:
            if len(out[bucket]) >= max_per_bucket:
                break
            try:
                xml_bytes = http_get(url, timeout=12)
                root = ET.fromstring(xml_bytes)
                for item in root.findall("./channel/item"):
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    if not title or title.lower() in seen:
                        continue
                    if not pat.search(title):
                        continue
                    seen.add(title.lower())
                    out[bucket].append({"source": src, "title": title, "link": link})
                    if len(out[bucket]) >= max_per_bucket:
                        break
            except Exception:
                continue
    return out


def fetch_sebi_disclosures(max_items: int = 5) -> dict[str, Any]:
    """Fetch recent corporate announcements matching SEBI PIT/SAST, results, deals & trading window."""
    rules = [
        ("trading window", "Trading Window Notice", "வர்த்தகச் சாளர அறிவிப்பு"),
        ("takeovers regulations|substantial acquisition", "SAST Disclosure", "SAST பங்கு வாங்குதல் அறிவிப்பு"),
        ("insider trading", "PIT Insider Disclosure", "PIT உள்நபர் வர்த்தக அறிவிப்பு"),
        ("financial results", "Financial Results", "காலாண்டு நிதி முடிவு"),
        ("acquisition|order win|award of order|fund rais", "Deal / Order / Fundraise", "ஒப்பந்தம் / நிதி திரட்டல் அறிவிப்பு"),
    ]
    try:
        cfg = _cfg()
        url = str(cfg["nse_corp_announcements_url"])
        ref = str(cfg.get("nse_corp_referer") or "")
        rows = json.loads(
            http_get(url, timeout=12, extra_headers={"Referer": ref} if ref else None).decode("utf-8")
        )
        items: list[dict[str, str]] = []
        for row in rows:
            text = f"{row.get('desc') or ''} {row.get('attchmntText') or ''}".lower()
            for pat, cat_en, cat_ta in rules:
                if re.search(pat, text):
                    items.append({
                        "symbol": str(row.get("symbol") or "").strip(),
                        "timestamp": str(row.get("an_dt") or "").strip(),
                        "category_en": cat_en,
                        "category_ta": cat_ta,
                        "desc": str(row.get("desc") or "").strip()[:120],
                    })
                    break
            if len(items) >= max_items:
                break
        return {"available": True, "source": "Exchange Corporate Filings", "items": items}
    except Exception as exc:
        return {"available": False, "error": str(exc), "items": []}


def fetch_bulk_block_deals(max_items: int = 4) -> dict[str, Any]:
    """Fetch latest Bulk & Block Deals summarized by value (Rs Cr)."""
    try:
        cfg = _cfg()
        url = str(cfg["nse_large_deals_url"])
        ref = str(cfg.get("nse_large_deals_referer") or "")
        raw = json.loads(
            http_get(url, timeout=12, extra_headers={"Referer": ref} if ref else None).decode("utf-8")
        )
        as_on = str(raw.get("as_on_date") or "").strip()
        deals: list[dict[str, Any]] = []
        for deal_type, key in (("Bulk", "BULK_DEALS_DATA"), ("Block", "BLOCK_DEALS_DATA")):
            bucket = []
            for row in raw.get(key) or []:
                qty = to_float(row.get("qty"))
                watp = to_float(row.get("watp"))
                val_cr = round((qty * watp) / 1e7, 2)
                if val_cr <= 0:
                    continue
                bucket.append({
                    "type": deal_type,
                    "symbol": str(row.get("symbol") or "").strip(),
                    "side": str(row.get("buySell") or "").strip(),
                    "date": str(row.get("date") or as_on).strip(),
                    "value_cr": val_cr,
                    "client": str(row.get("clientName") or "").strip()[:45],
                })
            bucket.sort(key=lambda x: x["value_cr"], reverse=True)
            deals.extend(bucket[: max_items // 2])
        return {"available": True, "as_on_date": as_on, "source": "Exchange Large Deals", "items": deals}
    except Exception as exc:
        return {"available": False, "error": str(exc), "items": []}


def estimate_opening_bands(
    indices: dict[str, dict[str, Any]],
    gift_nifty: dict[str, Any],
    nifty_near_futures: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Estimate basis-adjusted implied cash opening level & range for Nifty 50, Bank Nifty, and BSE Sensex.
    GIFT Nifty is a futures contract; comparing GIFT directly against Nifty Spot without subtracting the
    near-month Nifty Futures cost-of-carry basis (Fut Close - Spot Close) overstates the cash gap on T+1
    rollover days. Comparing GIFT against Nifty Near-Month Futures Close isolates the true implied cash move.
    """
    out: dict[str, dict[str, Any]] = {}
    if not gift_nifty.get("available"):
        return out
    n_close = float((indices.get("NIFTY") or {}).get("close") or 0.0)
    if n_close <= 0:
        return out
    ref_price = float(gift_nifty["last"]) if gift_nifty.get("is_pre_market") else float(gift_nifty.get("open") or gift_nifty["last"])
    fut_close = float((nifty_near_futures or {}).get("close") or 0.0)
    if fut_close > 0:
        futures_basis = round(fut_close - n_close, 2)
        implied_nifty_gap_pts = ref_price - fut_close
        implied_gap_pct = (implied_nifty_gap_pts / n_close) * 100.0
        basis_method = "basis_adjusted_vs_nifty_futures"
    else:
        futures_basis = 0.0
        implied_gap_pct = float(gift_nifty.get("pct_change") or 0.0)
        implied_nifty_gap_pts = n_close * (implied_gap_pct / 100.0)
        basis_method = "gift_pct_change_fallback"

    label = "Pre-market GIFT Nifty (basis-adjusted)" if gift_nifty.get("is_pre_market") else "GIFT Nifty session open (basis-adjusted)"

    for sym, half_band in (("NIFTY", 25.0), ("BANKNIFTY", 100.0), ("SENSEX", 100.0)):
        c = float((indices.get(sym) or {}).get("close") or 0.0)
        if c <= 0:
            continue
        est_pts = round(c * (implied_gap_pct / 100.0), 2)
        est_lvl = round(c + est_pts, 2)
        out[sym] = {
            "reference_used": label,
            "basis_method": basis_method,
            "gift_ref_price": round(ref_price, 2),
            "nifty_futures_close": round(fut_close, 2) if fut_close > 0 else None,
            "nifty_futures_basis": futures_basis,
            "prior_close": round(c, 2),
            "implied_gap_pts": est_pts,
            "implied_gap_pct": round(implied_gap_pct, 2),
            "estimated_open": est_lvl,
            "estimated_open_low": round(est_lvl - half_band, 0),
            "estimated_open_high": round(est_lvl + half_band, 0),
        }
    return out


def fetch_fii_dii_flows() -> dict[str, Any]:
    try:
        cfg = _cfg()
        ref = str(cfg.get("nse_fiidii_referer") or "")
        raw = json.loads(
            http_get(
                str(cfg["nse_fiidii_url"]),
                timeout=15,
                extra_headers={"Referer": ref} if ref else None,
            ).decode("utf-8")
        )
        out: dict[str, Any] = {"available": True, "source": "Exchange Provisional Cash Data"}
        for row in raw:
            cat = str(row.get("category") or "").upper()
            date_str = str(row.get("date") or "").strip()
            entry = {
                "date": date_str,
                "buy_cr": round(to_float(row.get("buyValue")), 2),
                "sell_cr": round(to_float(row.get("sellValue")), 2),
                "net_cr": round(to_float(row.get("netValue")), 2),
            }
            if "FII" in cat or "FPI" in cat:
                out["fii"] = entry
                out["date"] = date_str
            elif "DII" in cat:
                out["dii"] = entry
                out.setdefault("date", date_str)
        if "fii" in out or "dii" in out:
            return out
        return {"available": False, "error": "empty_fiidii"}
    except Exception as exc:
        return {"available": False, "error": str(exc)}


def fetch_yahoo_ohlc(symbol: str, target_date: dt.date | None = None, strict_before: dt.date | None = None) -> dict[str, Any] | None:
    try:
        url = str(_cfg()["yahoo_chart_tpl"]).format(symbol=symbol)
        raw = http_get(url, timeout=15)
        data = json.loads(raw.decode("utf-8"))
        res = data["chart"]["result"][0]
        timestamps = res.get("timestamp") or []
        quote = res["indicators"]["quote"][0]
        rows = []
        for idx, ts in enumerate(timestamps):
            d_ist = dt.datetime.fromtimestamp(ts, tz=IST).date()
            if strict_before is not None and d_ist >= strict_before:
                continue
            o = quote["open"][idx]
            h = quote["high"][idx]
            l = quote["low"][idx]
            c = quote["close"][idx]
            if c is None:
                continue
            rows.append({
                "date": d_ist.isoformat(),
                "open": round(float(o), 2) if o is not None else None,
                "high": round(float(h), 2) if h is not None else None,
                "low": round(float(l), 2) if l is not None else None,
                "close": round(float(c), 2),
            })
        if not rows:
            return None
        chosen_idx = len(rows) - 1
        if target_date is not None:
            iso = target_date.isoformat()
            for i, r in enumerate(rows):
                if r["date"] == iso:
                    chosen_idx = i
                    break
        chosen = dict(rows[chosen_idx])
        if chosen_idx > 0:
            prev_c = rows[chosen_idx - 1]["close"]
            chosen["prev_close"] = prev_c
            chosen["points_change"] = round(chosen["close"] - prev_c, 2)
            chosen["pct_change"] = round((chosen["close"] - prev_c) / prev_c * 100.0, 2)
        return chosen
    except Exception as exc:
        return {"error": str(exc)}


def find_latest_eod_session(as_of: dt.date, max_lookback: int = 12) -> tuple[dt.date, bytes | None, bytes | None, bytes | None]:
    """Walk backwards strictly before `as_of` to find the latest published EOD date via encrypted runtime templates."""
    cfg = _cfg()
    ind_tpl = str(cfg["nse_indices_archive_tpl"])
    nse_fo_tpl = str(cfg["nse_fo_bhavcopy_tpl"])
    bse_fo_tpl = str(cfg["bse_fo_bhavcopy_tpl"])
    for offset in range(1, max_lookback + 1):
        d = as_of - dt.timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ddmmyyyy = d.strftime("%d%m%Y")
        yyyymmdd = d.strftime("%Y%m%d")
        ind_url = ind_tpl.format(ddmmyyyy=ddmmyyyy)
        nse_fo_url = nse_fo_tpl.format(yyyymmdd=yyyymmdd)
        bse_fo_url = bse_fo_tpl.format(yyyymmdd=yyyymmdd)
        ind_bytes = nse_fo_bytes = bse_fo_bytes = None
        try:
            ind_bytes = http_get(ind_url, timeout=20)
        except Exception:
            ind_bytes = None
        try:
            nse_fo_bytes = http_get(nse_fo_url, timeout=25)
        except Exception:
            nse_fo_bytes = None
        try:
            bse_fo_bytes = http_get(bse_fo_url, timeout=20)
        except Exception:
            bse_fo_bytes = None

        if ind_bytes and nse_fo_bytes and bse_fo_bytes:
            return d, ind_bytes, nse_fo_bytes, bse_fo_bytes
        if nse_fo_bytes or bse_fo_bytes or ind_bytes:
            return d, ind_bytes, nse_fo_bytes, bse_fo_bytes

    yf_nifty = fetch_yahoo_ohlc("%5ENSEI", strict_before=as_of)
    if yf_nifty and yf_nifty.get("date"):
        return dt.date.fromisoformat(yf_nifty["date"]), None, None, None
    raise RuntimeError(f"Could not locate published EOD data before {as_of}.")


def parse_nse_indices(ind_bytes: bytes | None, eod_date: dt.date, as_of: dt.date) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if ind_bytes:
        text = ind_bytes.decode("utf-8-sig", errors="replace")
        targets = {"Nifty 50": "NIFTY", "Nifty Bank": "BANKNIFTY", "India VIX": "INDIA_VIX"}
        for row in csv.DictReader(io.StringIO(text)):
            name = (row.get("Index Name") or "").strip()
            if name in targets:
                key = targets[name]
                out[key] = {
                    "name": name,
                    "date": (row.get("Index Date") or "").strip(),
                    "open": round(to_float(row.get("Open Index Value")), 2),
                    "high": round(to_float(row.get("High Index Value")), 2),
                    "low": round(to_float(row.get("Low Index Value")), 2),
                    "close": round(to_float(row.get("Closing Index Value")), 2),
                    "points_change": round(to_float(row.get("Points Change")), 2),
                    "pct_change": round(to_float(row.get("Change(%)")), 2),
                }

    # Yahoo fallback if any NSE index was missing
    fallbacks = [
        ("NIFTY", "Nifty 50", "%5ENSEI"),
        ("BANKNIFTY", "Nifty Bank", "%5ENSEBANK"),
        ("INDIA_VIX", "India VIX", "%5EINDIAVIX"),
    ]
    for key, label, yf_sym in fallbacks:
        if key not in out:
            yf = fetch_yahoo_ohlc(yf_sym, target_date=eod_date, strict_before=as_of) or {}
            if yf.get("close"):
                yf["name"] = label
                out[key] = yf
    return out


def analyze_option_chain(
    rows: list[dict[str, str]],
    symbol: str,
    as_of: dt.date,
    spot_close_hint: float | None = None,
) -> dict[str, Any]:
    opt_by_expiry: dict[str, list[dict[str, Any]]] = defaultdict(list)
    fut_rows: list[dict[str, Any]] = []
    underlying_prices: list[float] = []

    for r in rows:
        if (r.get("TckrSymb") or "").strip().upper() != symbol:
            continue
        inst_tp = (r.get("FinInstrmTp") or "").strip().upper()
        xpry = (r.get("XpryDt") or "").strip()
        und = to_float(r.get("UndrlygPric"))
        if und > 0:
            underlying_prices.append(und)
        if inst_tp == "IDF":
            fut_rows.append({
                "expiry": xpry,
                "open": round(to_float(r.get("OpnPric")), 2),
                "high": round(to_float(r.get("HghPric")), 2),
                "low": round(to_float(r.get("LwPric")), 2),
                "close": round(to_float(r.get("ClsPric")), 2),
                "oi": to_int(r.get("OpnIntrst")),
                "chng_oi": to_int(r.get("ChngInOpnIntrst")),
            })
        elif inst_tp == "IDO":
            opt_tp = (r.get("OptnTp") or "").strip().upper()
            if opt_tp not in ("CE", "PE"):
                continue
            opt_by_expiry[xpry].append({
                "strike": to_float(r.get("StrkPric")),
                "opt_type": opt_tp,
                "close": to_float(r.get("ClsPric")),
                "oi": to_int(r.get("OpnIntrst")),
                "chng_oi": to_int(r.get("ChngInOpnIntrst")),
                "vol": to_int(r.get("TtlTradgVol")),
            })

    spot_close = spot_close_hint if (spot_close_hint and spot_close_hint > 0) else (
        underlying_prices[0] if underlying_prices else 0.0
    )

    as_of_iso = as_of.isoformat()
    active_expiries = sorted(e for e in opt_by_expiry.keys() if e >= as_of_iso)
    if not active_expiries:
        active_expiries = sorted(opt_by_expiry.keys())
    if not active_expiries:
        return {"available": False, "symbol": symbol, "spot_close": round(spot_close, 2)}

    near_expiry = active_expiries[0]
    next_expiry = active_expiries[1] if len(active_expiries) > 1 else None

    def summarize_expiry(expiry_str: str) -> dict[str, Any]:
        contracts = opt_by_expiry[expiry_str]
        strikes_map: dict[float, dict[str, dict[str, Any]]] = defaultdict(dict)
        total_ce_oi = 0
        total_pe_oi = 0
        total_ce_chng = 0
        total_pe_chng = 0

        for c in contracts:
            k = c["strike"]
            strikes_map[k][c["opt_type"]] = c
            if c["opt_type"] == "CE":
                total_ce_oi += c["oi"]
                total_ce_chng += c["chng_oi"]
            else:
                total_pe_oi += c["oi"]
                total_pe_chng += c["chng_oi"]

        pcr = round(total_pe_oi / total_ce_oi, 4) if total_ce_oi > 0 else 0.0
        sorted_strikes = sorted(strikes_map.keys())
        active_strikes = [
            s for s in sorted_strikes
            if (strikes_map[s].get("CE", {}).get("oi", 0) + strikes_map[s].get("PE", {}).get("oi", 0)) > 0
        ] or sorted_strikes

        min_pain = None
        max_pain_strike = active_strikes[0]
        for cand in active_strikes:
            pain = 0.0
            for s in active_strikes:
                ce_oi = strikes_map[s].get("CE", {}).get("oi", 0)
                pe_oi = strikes_map[s].get("PE", {}).get("oi", 0)
                if cand > s and ce_oi > 0:
                    pain += (cand - s) * ce_oi
                elif cand < s and pe_oi > 0:
                    pain += (s - cand) * pe_oi
            if min_pain is None or pain < min_pain:
                min_pain = pain
                max_pain_strike = cand

        both_strikes = [s for s in sorted_strikes if "CE" in strikes_map[s] and "PE" in strikes_map[s]]
        atm_strike = min(both_strikes, key=lambda s: abs(s - spot_close))
        atm_ce = strikes_map[atm_strike]["CE"]["close"]
        atm_pe = strikes_map[atm_strike]["PE"]["close"]
        straddle_price = round(atm_ce + atm_pe, 2)
        lower_be = round(atm_strike - straddle_price, 2)
        upper_be = round(atm_strike + straddle_price, 2)

        dte_days = max((dt.date.fromisoformat(expiry_str) - as_of).days, 0)
        trading_sessions_left = 1 if dte_days <= 1 else max(1, round(dte_days * 5.0 / 7.0))
        daily_straddle_move = round(straddle_price / math.sqrt(trading_sessions_left), 2)
        daily_lower_be = round(spot_close - daily_straddle_move, 2)
        daily_upper_be = round(spot_close + daily_straddle_move, 2)

        ce_list = [c for c in contracts if c["opt_type"] == "CE"]
        pe_list = [c for c in contracts if c["opt_type"] == "PE"]

        # Strict directional filters: Support Puts must be <= spot; Resistance Calls must be >= spot.
        # Exclude ultra-cheap (<1.5% of ATM straddle or <Rs 3) far-OTM margin-hedge wings when liquid strikes exist.
        pe_below = [c for c in pe_list if c["strike"] <= spot_close]
        ce_above = [c for c in ce_list if c["strike"] >= spot_close]
        min_prem = max(3.0, round(straddle_price * 0.015, 2))

        pe_fresh_band = (
            [c for c in pe_below if c["strike"] >= spot_close * 0.965 and c["close"] >= min_prem]
            or [c for c in pe_below if c["strike"] >= spot_close * 0.96]
            or pe_below
            or pe_list
        )
        pe_total_band = (
            [c for c in pe_below if c["strike"] >= spot_close * 0.955 and c["close"] >= min_prem]
            or [c for c in pe_below if c["strike"] >= spot_close * 0.95]
            or pe_below
            or pe_list
        )
        ce_fresh_band = (
            [c for c in ce_above if c["strike"] <= spot_close * 1.035 and c["close"] >= min_prem]
            or [c for c in ce_above if c["strike"] <= spot_close * 1.04]
            or ce_above
            or ce_list
        )
        ce_total_band = (
            [c for c in ce_above if c["strike"] <= spot_close * 1.045 and c["close"] >= min_prem]
            or [c for c in ce_above if c["strike"] <= spot_close * 1.05]
            or ce_above
            or ce_list
        )

        def fmt_top(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [
                {
                    "strike": int(x["strike"]) if x["strike"].is_integer() else x["strike"],
                    "oi": x["oi"],
                    "chng_oi": x["chng_oi"],
                    "close": round(x["close"], 2),
                }
                for x in items[:5]
            ]

        return {
            "expiry": expiry_str,
            "is_expiry_today": expiry_str == as_of_iso,
            "dte_calendar_days": dte_days,
            "trading_sessions_left": trading_sessions_left,
            "total_ce_oi": total_ce_oi,
            "total_pe_oi": total_pe_oi,
            "total_ce_chng_oi": total_ce_chng,
            "total_pe_chng_oi": total_pe_chng,
            "pcr": pcr,
            "max_pain": int(max_pain_strike) if max_pain_strike.is_integer() else max_pain_strike,
            "atm_strike": int(atm_strike) if atm_strike.is_integer() else atm_strike,
            "atm_ce_close": round(atm_ce, 2),
            "atm_pe_close": round(atm_pe, 2),
            "atm_straddle_price": straddle_price,
            "straddle_lower_be": lower_be,
            "straddle_upper_be": upper_be,
            "daily_straddle_move": daily_straddle_move,
            "daily_lower_be": daily_lower_be,
            "daily_upper_be": daily_upper_be,
            "top_pe_fresh_oi": fmt_top(sorted(pe_list, key=lambda x: x["chng_oi"], reverse=True)),
            "top_pe_fresh_actionable": fmt_top(sorted(pe_fresh_band, key=lambda x: x["chng_oi"], reverse=True)),
            "top_pe_overall_oi": fmt_top(sorted(pe_list, key=lambda x: x["oi"], reverse=True)),
            "top_pe_overall_actionable": fmt_top(sorted(pe_total_band, key=lambda x: x["oi"], reverse=True)),
            "top_ce_fresh_oi": fmt_top(sorted(ce_list, key=lambda x: x["chng_oi"], reverse=True)),
            "top_ce_fresh_actionable": fmt_top(sorted(ce_fresh_band, key=lambda x: x["chng_oi"], reverse=True)),
            "top_ce_overall_oi": fmt_top(sorted(ce_list, key=lambda x: x["oi"], reverse=True)),
            "top_ce_overall_actionable": fmt_top(sorted(ce_total_band, key=lambda x: x["oi"], reverse=True)),
        }

    all_ce_oi = sum(c["oi"] for e in active_expiries for c in opt_by_expiry[e] if c["opt_type"] == "CE")
    all_pe_oi = sum(c["oi"] for e in active_expiries for c in opt_by_expiry[e] if c["opt_type"] == "PE")
    overall_pcr = round(all_pe_oi / all_ce_oi, 4) if all_ce_oi > 0 else 0.0

    active_futs = sorted([f for f in fut_rows if f["expiry"] >= as_of_iso], key=lambda x: x["expiry"])
    near_fut = active_futs[0] if active_futs else (sorted(fut_rows, key=lambda x: x["expiry"])[0] if fut_rows else None)
    next_fut = active_futs[1] if len(active_futs) > 1 else None

    result: dict[str, Any] = {
        "available": True,
        "symbol": symbol,
        "spot_close": round(spot_close, 2),
        "near_futures": near_fut,
        "next_futures": next_fut,
        "overall_pcr_all_expiries": overall_pcr,
        "near_expiry": summarize_expiry(near_expiry),
    }
    if next_expiry:
        result["next_expiry"] = summarize_expiry(next_expiry)
    return result


def build_offline_fixture_bundle(as_of: dt.date | None = None) -> dict[str, Any]:
    """Deterministic URL-free synthetic EOD fixture for unauthenticated Pull Request CI checks."""
    as_of = as_of or dt.date(2026, 12, 30)
    eod_date = as_of - dt.timedelta(days=1)
    indices = {
        "NIFTY": {"name": "Nifty 50", "date": eod_date.isoformat(), "open": 25401.30, "high": 25428.95, "low": 25141.80, "close": 25274.85, "points_change": -115.80, "pct_change": -0.46},
        "BANKNIFTY": {"name": "Nifty Bank", "date": eod_date.isoformat(), "open": 63490.30, "high": 63522.90, "low": 62541.50, "close": 62849.75, "points_change": -542.00, "pct_change": -0.86},
        "SENSEX": {"name": "BSE Sensex", "date": eod_date.isoformat(), "open": 82689.33, "high": 82747.95, "low": 81795.52, "close": 82181.98, "points_change": -337.10, "pct_change": -0.41},
        "INDIA_VIX": {"name": "India VIX", "date": eod_date.isoformat(), "open": 12.95, "high": 13.26, "low": 12.73, "close": 13.10, "points_change": 0.15, "pct_change": 1.18},
    }
    vix_close = 13.10
    pivots = {s: compute_pivots(indices[s]["high"], indices[s]["low"], indices[s]["close"]) for s in ("NIFTY", "BANKNIFTY", "SENSEX")}
    vix_moves = {}
    for s in ("NIFTY", "BANKNIFTY", "SENSEX"):
        c = indices[s]["close"]
        dp = round(c * (vix_close / 100.0) / math.sqrt(252.0), 2)
        wp = round(c * (vix_close / 100.0) / math.sqrt(52.0), 2)
        vix_moves[s] = {"daily_1sigma_pts": dp, "daily_range_low": round(c - dp, 2), "daily_range_high": round(c + dp, 2), "weekly_1sigma_pts": wp}

    def mk_chain(sym: str, spot: float, fut_c: float, atm: int, ce_c: float, pe_c: float, pe_f: int, pe_t: int, ce_f: int, ce_t: int, mp: int) -> dict[str, Any]:
        st = round(ce_c + pe_c, 2)
        exp = (as_of + dt.timedelta(days=6)).isoformat()
        dm = round(st / 2.0, 2)
        return {
            "available": True,
            "symbol": sym,
            "spot_close": spot,
            "near_futures": {"expiry": exp, "open": fut_c, "high": fut_c + 50, "low": fut_c - 50, "close": fut_c, "oi": 1000000, "chng_oi": 25000},
            "next_futures": None,
            "overall_pcr_all_expiries": 0.91,
            "near_expiry": {
                "expiry": exp,
                "is_expiry_today": False,
                "dte_calendar_days": 6,
                "trading_sessions_left": 4,
                "total_ce_oi": 10000000,
                "total_pe_oi": 9100000,
                "total_ce_chng_oi": 500000,
                "total_pe_chng_oi": 450000,
                "pcr": 0.91,
                "max_pain": mp,
                "atm_strike": atm,
                "atm_ce_close": ce_c,
                "atm_pe_close": pe_c,
                "atm_straddle_price": st,
                "straddle_lower_be": round(atm - st, 2),
                "straddle_upper_be": round(atm + st, 2),
                "daily_straddle_move": dm,
                "daily_lower_be": round(spot - dm, 2),
                "daily_upper_be": round(spot + dm, 2),
                "top_pe_fresh_oi": [{"strike": pe_f, "oi": 4000000, "chng_oi": 1500000, "close": 95.0}],
                "top_pe_fresh_actionable": [{"strike": pe_f, "oi": 4000000, "chng_oi": 1500000, "close": 95.0}],
                "top_pe_overall_oi": [{"strike": pe_t, "oi": 5500000, "chng_oi": 900000, "close": 45.0}],
                "top_pe_overall_actionable": [{"strike": pe_t, "oi": 5500000, "chng_oi": 900000, "close": 45.0}],
                "top_ce_fresh_oi": [{"strike": ce_f, "oi": 4200000, "chng_oi": 1600000, "close": 90.0}],
                "top_ce_fresh_actionable": [{"strike": ce_f, "oi": 4200000, "chng_oi": 1600000, "close": 90.0}],
                "top_ce_overall_oi": [{"strike": ce_t, "oi": 6000000, "chng_oi": 1100000, "close": 35.0}],
                "top_ce_overall_actionable": [{"strike": ce_t, "oi": 6000000, "chng_oi": 1100000, "close": 35.0}],
            },
        }

    chains = {
        "NIFTY": mk_chain("NIFTY", 25274.85, 25404.60, 25250, 175.55, 142.95, 25200, 24500, 25500, 26000, 25300),
        "BANKNIFTY": mk_chain("BANKNIFTY", 62849.75, 63097.00, 62800, 605.40, 515.50, 62500, 61500, 63500, 64500, 63000),
        "SENSEX": mk_chain("SENSEX", 82181.98, 82250.00, 82200, 350.00, 311.00, 81500, 80500, 82500, 83500, 82300),
    }
    gift = {"available": True, "source": "GIFT Nifty Feed", "last": 25464.00, "prev_close": 25378.50, "open": 25459.00, "high": 25488.00, "low": 25425.00, "points_change": 85.50, "pct_change": 0.34, "timestamp_ist": "30 Dec, 2026 08:30", "is_pre_market": True, "session_phase": "pre_market"}
    return {
        "generated_at_ist": dt.datetime.now(IST).isoformat(),
        "as_of_ist": as_of.isoformat(),
        "as_of_weekday": as_of.strftime("%A"),
        "prior_eod_date": eod_date.isoformat(),
        "prior_eod_weekday": eod_date.strftime("%A"),
        "market_status": {"is_trading_day": True, "is_market_holiday": False, "nse_open": True, "bse_open": True, "closure_reason": "", "next_trading_day": (as_of + dt.timedelta(days=1)).isoformat(), "next_trading_weekday": "Thursday", "calendar_source": "fixture"},
        "gift_nifty": gift,
        "opening_estimates": estimate_opening_bands(indices, gift, nifty_near_futures=chains["NIFTY"]["near_futures"]),
        "fii_dii_cash": {"available": True, "source": "Exchange Provisional Cash Data", "date": eod_date.isoformat(), "fii": {"date": eod_date.isoformat(), "buy_cr": 13090.16, "sell_cr": 8359.14, "net_cr": 4731.02}, "dii": {"date": eod_date.isoformat(), "buy_cr": 14085.27, "sell_cr": 16179.36, "net_cr": -2094.09}},
        "participant_oi": {"available": True, "date": eod_date.isoformat(), "source": "Exchange Participant OI", "participants": {"FII": {"fut_idx_long": 50000, "fut_idx_short": 135217, "fut_idx_net": -85217, "opt_idx_call_net": 0, "opt_idx_put_net": 0}, "DII": {"fut_idx_net": 6924}, "Pro": {"fut_idx_net": -32104}, "Client": {"fut_idx_net": 110397}}},
        "headlines_by_topic": {"us_fed": [{"source": "Global Feed", "title": "Treasury yields hold steady ahead of policy minutes", "link": ""}], "geopolitics": [{"source": "World Feed", "title": "Energy shipping routes monitored amid regional talks", "link": ""}], "india_markets": [{"source": "Markets Feed", "title": "Benchmark indices track institutional flows into year-end", "link": ""}]},
        "sebi_disclosures": {"available": True, "source": "Exchange Corporate Filings", "items": [{"symbol": "SAMPLECO", "timestamp": "29-Dec-2026 20:00:00", "category_en": "Trading Window Notice", "category_ta": "வர்த்தகச் சாளர அறிவிப்பு", "desc": "Closure of trading window"}]},
        "bulk_block_deals": {"available": True, "as_on_date": eod_date.isoformat(), "source": "Exchange Large Deals", "items": [{"type": "Block", "symbol": "SAMPLECO", "side": "BUY", "date": eod_date.isoformat(), "value_cr": 85.50, "client": "INSTITUTIONAL FUND"}]},
        "indices": indices,
        "india_vix_implied": {"vix_close": vix_close, "vix_points_change": 0.15, "vix_pct_change": 1.18, "daily_1sigma_pct": round(vix_close / math.sqrt(252.0), 2), "weekly_1sigma_pct": round(vix_close / math.sqrt(52.0), 2), "per_index": vix_moves},
        "pivots": pivots,
        "option_chains": chains,
        "global_cues": {"sp500": {"close": 7393.40, "pct_change": -0.34}, "nasdaq": {"close": 24936.33, "pct_change": -0.61}, "dow": {"close": 50455.94, "pct_change": -0.05}, "us10y": {"close": 5.06, "pct_change": 0.40}, "usdinr": {"close": 93.57, "pct_change": 0.07}, "gold": {"close": 3560.20, "pct_change": -0.11}, "hang_seng": {"close": 22762.55, "pct_change": 1.18}, "ftse": {"close": 10945.50, "pct_change": 0.07}},
        "crude_oil": {"brent": {"close": 86.42, "pct_change": -3.30}, "wti": {"close": 78.32, "pct_change": -0.77}},
    }


def fetch_eod_bundle(as_of: dt.date | None = None, save_json: bool = True) -> dict[str, Any]:
    as_of = as_of or dt.datetime.now(IST).date()
    holiday_status = fetch_holiday_status(as_of)
    eod_date, ind_bytes, nse_fo_bytes, bse_fo_bytes = find_latest_eod_session(as_of)

    indices = parse_nse_indices(ind_bytes, eod_date, as_of)

    nse_fo_rows: list[dict[str, str]] = []
    if nse_fo_bytes:
        with zipfile.ZipFile(io.BytesIO(nse_fo_bytes)) as zf:
            csv_name = zf.namelist()[0]
            with zf.open(csv_name) as f:
                nse_fo_rows = list(csv.DictReader(io.TextIOWrapper(f, "utf-8-sig", errors="replace")))

    bse_fo_rows: list[dict[str, str]] = []
    if bse_fo_bytes:
        bse_fo_rows = list(csv.DictReader(io.StringIO(bse_fo_bytes.decode("utf-8-sig", errors="replace"))))

    sensex_ohlc = fetch_yahoo_ohlc("%5EBSESN", target_date=eod_date, strict_before=as_of) or {}
    brent_crude = fetch_yahoo_ohlc("BZ%3DF")
    wti_crude = fetch_yahoo_ohlc("CL%3DF")
    sp500 = fetch_yahoo_ohlc("%5EGSPC")
    nasdaq = fetch_yahoo_ohlc("%5EIXIC")
    dow = fetch_yahoo_ohlc("%5EDJI")
    us10y = fetch_yahoo_ohlc("%5ETNX")
    usdinr = fetch_yahoo_ohlc("INR%3DX")
    gold = fetch_yahoo_ohlc("GC%3DF")
    hang_seng = fetch_yahoo_ohlc("%5EHSI")
    ftse = fetch_yahoo_ohlc("%5EFTSE")

    nifty_chain = analyze_option_chain(nse_fo_rows, "NIFTY", as_of, indices.get("NIFTY", {}).get("close"))
    banknifty_chain = analyze_option_chain(nse_fo_rows, "BANKNIFTY", as_of, indices.get("BANKNIFTY", {}).get("close"))
    sensex_spot_hint = sensex_ohlc.get("close") if isinstance(sensex_ohlc, dict) else None
    sensex_chain = analyze_option_chain(bse_fo_rows, "SENSEX", as_of, sensex_spot_hint)

    if not sensex_ohlc.get("close"):
        sensex_ohlc["close"] = sensex_chain.get("spot_close")
    sensex_ohlc["name"] = "BSE Sensex"
    indices["SENSEX"] = sensex_ohlc

    vix_data = indices.get("INDIA_VIX") or {"close": 13.0, "points_change": 0.0, "pct_change": 0.0}
    vix_close = float(vix_data.get("close") or 13.0)
    vix_daily_pct = round(vix_close / math.sqrt(252.0), 2)
    vix_weekly_pct = round(vix_close / math.sqrt(52.0), 2)

    pivots: dict[str, Any] = {}
    vix_moves: dict[str, Any] = {}
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        idx_data = indices.get(sym) or {}
        if idx_data.get("high") and idx_data.get("low") and idx_data.get("close"):
            pivots[sym] = compute_pivots(idx_data["high"], idx_data["low"], idx_data["close"])
            c = float(idx_data["close"])
            daily_pts = round(c * (vix_close / 100.0) / math.sqrt(252.0), 2)
            weekly_pts = round(c * (vix_close / 100.0) / math.sqrt(52.0), 2)
            vix_moves[sym] = {
                "daily_1sigma_pts": daily_pts,
                "daily_range_low": round(c - daily_pts, 2),
                "daily_range_high": round(c + daily_pts, 2),
                "weekly_1sigma_pts": weekly_pts,
            }

    gift_nifty = fetch_gift_nifty(as_of=as_of)
    opening_estimates = estimate_opening_bands(
        indices,
        gift_nifty,
        nifty_near_futures=nifty_chain.get("near_futures") if nifty_chain.get("available") else None,
    )
    fii_dii = fetch_fii_dii_flows()
    participant_oi = fetch_participant_oi(eod_date)
    headlines_by_topic = fetch_market_headlines(max_per_bucket=3)
    sebi_disclosures = fetch_sebi_disclosures(max_items=5)
    bulk_block_deals = fetch_bulk_block_deals(max_items=4)

    payload = {
        "generated_at_ist": dt.datetime.now(IST).isoformat(),
        "as_of_ist": as_of.isoformat(),
        "as_of_weekday": as_of.strftime("%A"),
        "prior_eod_date": eod_date.isoformat(),
        "prior_eod_weekday": eod_date.strftime("%A"),
        "market_status": holiday_status,
        "gift_nifty": gift_nifty,
        "opening_estimates": opening_estimates,
        "fii_dii_cash": fii_dii,
        "participant_oi": participant_oi,
        "headlines_by_topic": headlines_by_topic,
        "sebi_disclosures": sebi_disclosures,
        "bulk_block_deals": bulk_block_deals,
        "indices": indices,
        "india_vix_implied": {
            "vix_close": vix_close,
            "vix_points_change": vix_data.get("points_change", 0.0),
            "vix_pct_change": vix_data.get("pct_change", 0.0),
            "daily_1sigma_pct": vix_daily_pct,
            "weekly_1sigma_pct": vix_weekly_pct,
            "per_index": vix_moves,
        },
        "pivots": pivots,
        "option_chains": {
            "NIFTY": nifty_chain,
            "BANKNIFTY": banknifty_chain,
            "SENSEX": sensex_chain,
        },
        "global_cues": {
            "sp500": sp500,
            "nasdaq": nasdaq,
            "dow": dow,
            "us10y": us10y,
            "usdinr": usdinr,
            "gold": gold,
            "hang_seng": hang_seng,
            "ftse": ftse,
        },
        "crude_oil": {
            "brent": brent_crude,
            "wti": wti_crude,
        },
    }

    if save_json:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        out_file = DATA_DIR / f"eod_briefing_{as_of.isoformat()}.json"
        out_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        purge_old_reports(retention_days=30)
    return payload


def purge_old_reports(retention_days: int = 30, target_dirs: list[Path] | None = None) -> dict[str, Any]:
    """Automatically delete generated PDFs, HTML, Markdown, and JSON snapshots older than `retention_days`."""
    if retention_days < 1:
        raise ValueError("retention_days must be >= 1")
    now_utc = dt.datetime.now(dt.timezone.utc)
    cutoff_ts = (now_utc - dt.timedelta(days=retention_days)).timestamp()
    cutoff_date = (dt.datetime.now(IST).date() - dt.timedelta(days=retention_days))
    dirs = target_dirs or [DATA_DIR, BASE_DIR / "output", BASE_DIR / "pdf"]
    allowed_exts = {".pdf", ".html", ".md", ".json", ".bot-receipt"}
    date_pat = re.compile(r"(20\d{2}-\d{2}-\d{2})")

    deleted: list[str] = []
    kept = 0
    for d in dirs:
        if not d.exists() or not d.is_dir():
            continue
        for p in d.iterdir():
            if not p.is_file():
                continue
            if p.suffix.lower() not in allowed_exts and not p.name.endswith(".bot-receipt"):
                continue
            is_expired = p.stat().st_mtime < cutoff_ts
            m = date_pat.search(p.name)
            if m:
                try:
                    file_date = dt.date.fromisoformat(m.group(1))
                    if file_date < cutoff_date:
                        is_expired = True
                except ValueError:
                    pass
            if is_expired:
                try:
                    p.unlink()
                    deleted.append(str(p))
                except OSError:
                    pass
            else:
                kept += 1
    return {
        "retention_days": retention_days,
        "cutoff_date": cutoff_date.isoformat(),
        "deleted_count": len(deleted),
        "deleted_files": deleted,
        "kept_count": kept,
    }


def cmd_cleanup(args: argparse.Namespace) -> None:
    res = purge_old_reports(retention_days=args.days)
    print(json.dumps(res, indent=2))


def cmd_fetch_eod(args: argparse.Namespace) -> None:
    as_of = dt.date.fromisoformat(args.as_of) if args.as_of else dt.datetime.now(IST).date()
    payload = fetch_eod_bundle(as_of=as_of, save_json=True)
    print(json.dumps(payload, indent=2))


def find_browser_binary() -> str:
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    for name in ("google-chrome", "chromium", "chromium-browser", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError("No Chromium/Edge browser found for headless Tamil PDF rendering.")


def cmd_render_tamil_pdf(args: argparse.Namespace) -> None:
    html_path = Path(args.html).resolve()
    pdf_path = Path(args.pdf).resolve()
    if not html_path.exists():
        raise FileNotFoundError(f"Input HTML not found: {html_path}")
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    browser = find_browser_binary()
    file_url = html_path.as_uri()
    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path}",
        file_url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if res.returncode != 0 or not pdf_path.exists() or pdf_path.stat().st_size < 1000:
        raise RuntimeError(f"PDF rendering failed (rc={res.returncode}): {res.stderr}")
    print(json.dumps({"status": "ok", "pdf_path": str(pdf_path), "size_bytes": pdf_path.stat().st_size}))


def main() -> None:
    parser = argparse.ArgumentParser(description="Weekday Indian Market Morning Briefing Data & PDF Engine")
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch-eod", help="Fetch latest prior-session NSE/BSE EOD data and option chains.")
    p_fetch.add_argument("--as-of", help="Target briefing date YYYY-MM-DD (defaults to today IST).")
    p_fetch.set_defaults(func=cmd_fetch_eod)

    p_pdf = sub.add_parser("render-tamil-pdf", help="Render standalone Tamil HTML report to A4 PDF.")
    p_pdf.add_argument("--html", required=True, help="Absolute path to UTF-8 Tamil HTML file.")
    p_pdf.add_argument("--pdf", required=True, help="Absolute path to output PDF file.")
    p_pdf.set_defaults(func=cmd_render_tamil_pdf)

    p_clean = sub.add_parser("cleanup", help="Auto-delete generated PDFs and report snapshots older than N days (default 30).")
    p_clean.add_argument("--days", type=int, default=30, help="Retention window in days (default: 30).")
    p_clean.set_defaults(func=cmd_cleanup)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
