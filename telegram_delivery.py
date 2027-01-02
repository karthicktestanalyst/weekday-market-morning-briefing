#!/usr/bin/env python3
"""
Authenticated Telegram Bot Delivery for Weekday Indian Market Morning Briefing.
- Reads credentials strictly from environment variables (never hardcoded or logged).
- Verifies bot identity via getMe (and TELEGRAM_BOT_ID / NSE_OI_BOT_ID if set) and
  destination chat accessibility via getChat.
- Delivers segregated English and Tamil summaries cleanly under Telegram's 4096-unit limit,
  with optional standalone Tamil PDF upload via sendDocument.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def get_credentials() -> tuple[str, str, str]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = (os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("NSE_OI_CHAT_ID") or "").strip()
    bot_id = (os.environ.get("TELEGRAM_BOT_ID") or os.environ.get("NSE_OI_BOT_ID") or "").strip()
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is not set in environment.")
    if not chat_id:
        raise SystemExit("TELEGRAM_CHAT_ID (or NSE_OI_CHAT_ID) is not set in environment.")
    return token, chat_id, bot_id


def api_get(token: str, method: str, params: dict[str, str] | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    if params:
        url += "?" + urlencode(params)
    try:
        with urlopen(url, timeout=30) as resp:
            data = json.load(resp)
    except HTTPError as err:
        raise SystemExit(f"Telegram {method} failed with HTTP {err.code}.") from None
    except URLError:
        raise SystemExit(f"Telegram {method} connection failed.") from None
    if not data.get("ok"):
        raise SystemExit(f"Telegram {method} returned ok=false.")
    return data["result"]


def authenticate(token: str, chat_id: str, expected_bot_id: str = "") -> dict:
    me = api_get(token, "getMe")
    if not me.get("is_bot"):
        raise SystemExit("Authenticated Telegram identity is not a bot.")
    actual_bot_id = str(me.get("id", ""))
    if expected_bot_id and actual_bot_id != expected_bot_id:
        raise SystemExit("Authenticated Telegram bot ID does not match configured TELEGRAM_BOT_ID / NSE_OI_BOT_ID.")
    chat = api_get(token, "getChat", {"chat_id": chat_id})
    return {
        "authenticated": True,
        "bot_id_verified": bool(expected_bot_id),
        "chat_type": chat.get("type", ""),
        "destination_verified": bool(chat.get("id")),
    }


def format_section_for_telegram(md_section: str) -> str:
    """Convert Markdown section to clean Telegram HTML with readable compact tables."""
    lines = md_section.splitlines()
    out: list[str] = []
    i = 0

    def inline_html(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        return s

    while i < len(lines):
        line = lines[i].strip()
        if not line:
            out.append("")
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and (":---" in lines[i + 1] or "|---" in lines[i + 1]):
            headers = [re.sub(r"\*\*", "", c.strip()) for c in line.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([re.sub(r"\*\*", "", c.strip()) for c in lines[i].strip().strip("|").split("|")])
                i += 1
            for r in rows:
                if len(headers) >= 8 and headers[1] == "S3":
                    # Pivot table compact block
                    out.append(
                        f"<b>{html.escape(r[0])}</b>\n"
                        f"S3 {html.escape(r[1])} | S2 {html.escape(r[2])} | S1 {html.escape(r[3])} | "
                        f"<b>PP {html.escape(r[4])}</b> | R1 {html.escape(r[5])} | R2 {html.escape(r[6])} | R3 {html.escape(r[7])}\n"
                        f"Range: {html.escape(r[8])}"
                    )
                else:
                    parts = [f"{html.escape(h)}: {html.escape(v)}" for h, v in zip(headers[1:], r[1:])]
                    out.append(f"<b>{html.escape(r[0])}</b> — " + " | ".join(parts))
            continue
        if line.startswith("## "):
            out.append(f"<b>━━ {inline_html(line[3:])} ━━</b>")
        elif line.startswith("### "):
            out.append(f"\n<b>▸ {inline_html(line[4:])}</b>")
        elif line.startswith("> "):
            out.append(f"<i>{inline_html(line[2:])}</i>")
        elif line.startswith("- "):
            out.append("• " + inline_html(line[2:]))
        else:
            out.append(inline_html(line))
        i += 1

    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_utf16(text: str, max_units: int = 3850) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in text.splitlines():
        candidate = (current + "\n" + line) if current else line
        if len(candidate.encode("utf-16-le")) // 2 > max_units:
            if current.strip():
                chunks.append(current.strip())
            current = line
        else:
            current = candidate
    if current.strip():
        chunks.append(current.strip())
    return chunks


def send_message(token: str, chat_id: str, html_text: str) -> int:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urlencode({
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "link_preview_options": '{"is_disabled":true}',
    }).encode("utf-8")
    try:
        with urlopen(url, data=data, timeout=40) as resp:
            res = json.load(resp)
    except HTTPError as err:
        detail = ""
        try:
            detail = json.load(err).get("description", "")
        except Exception:
            pass
        raise SystemExit(f"Telegram sendMessage failed (HTTP {err.code}): {detail}") from None
    except URLError:
        raise SystemExit("Telegram sendMessage connection failed.") from None
    mid = res.get("result", {}).get("message_id")
    if not res.get("ok") or not mid:
        raise SystemExit("Telegram sendMessage did not return a confirmed message_id.")
    return int(mid)


def send_document(token: str, chat_id: str, pdf_path: Path, caption: str = "") -> int:
    with pdf_path.open("rb") as f:
        header = f.read(5)
        if pdf_path.suffix.lower() != ".pdf" or header != b"%PDF-":
            raise SystemExit(f"Invalid PDF file: {pdf_path.name}")
        pdf_bytes = header + f.read()

    boundary = "----BriefingBoundary" + uuid.uuid4().hex
    parts: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8")
        )

    add_field("chat_id", chat_id)
    if caption:
        add_field("caption", caption)
    parts.append(
        (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"document\"; filename=\"{pdf_path.name}\"\r\n"
            f"Content-Type: application/pdf\r\n\r\n"
        ).encode("utf-8")
        + pdf_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    req = Request(
        f"https://api.telegram.org/bot{token}/sendDocument",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=60) as resp:
            res = json.load(resp)
    except HTTPError as err:
        raise SystemExit(f"Telegram sendDocument failed (HTTP {err.code}).") from None
    except URLError:
        raise SystemExit("Telegram sendDocument connection failed.") from None
    mid = res.get("result", {}).get("message_id")
    if not res.get("ok") or not mid:
        raise SystemExit("Telegram sendDocument did not return a confirmed message_id.")
    return int(mid)


def main() -> None:
    parser = argparse.ArgumentParser(description="Authenticate and deliver segregated English/Tamil briefing to Telegram.")
    parser.add_argument("--auth-only", action="store_true", help="Verify Telegram bot & chat identity without sending.")
    parser.add_argument("--report", default="output/report.md", help="Path to generated report.md")
    parser.add_argument("--pdf", default="", help="Optional standalone Tamil PDF path to attach via sendDocument.")
    parser.add_argument("--tag", default="", help="Optional header tag (e.g. 'LIVE TEST').")
    args = parser.parse_args()

    token, chat_id, bot_id = get_credentials()
    auth_info = authenticate(token, chat_id, bot_id)
    if args.auth_only:
        print(json.dumps(auth_info, indent=2))
        return

    report_text = Path(args.report).read_text(encoding="utf-8")
    en_raw, ta_rest = report_text.split("## தமிழ்", 1)
    ta_raw = "## தமிழ்" + ta_rest

    en_html = format_section_for_telegram(en_raw.replace("---", "").strip())
    ta_html = format_section_for_telegram(ta_raw.strip())
    if args.tag:
        en_html = f"<b>[{html.escape(args.tag)}]</b>\n" + en_html
        ta_html = f"<b>[{html.escape(args.tag)}]</b>\n" + ta_html

    sent_ids: dict[str, list[int]] = {"english": [], "tamil": []}
    for chunk in split_utf16(en_html):
        sent_ids["english"].append(send_message(token, chat_id, chunk))
    for chunk in split_utf16(ta_html):
        sent_ids["tamil"].append(send_message(token, chat_id, chunk))

    pdf_mid = None
    extra_pdf_results: list[dict] = []
    if args.pdf:
        pdf_path = Path(args.pdf)
        if pdf_path.exists():
            cap = (
                "Indian Market Morning Briefing — Bilingual (English + தமிழ்) PDF"
                if "bilingual" in pdf_path.name.lower()
                else "தமிழ் காலை சந்தை முன்னோட்டம் (Standalone Tamil PDF)"
            )
            pdf_mid = send_document(token, chat_id, pdf_path, caption=cap)

            # Optional isolated PDF-only delivery to additional Telegram group(s)
            extra_raw = os.environ.get("EXTRA_PDF_CHAT_IDS", "").strip()
            extra_token = (os.environ.get("EXTRA_PDF_BOT_TOKEN", "").strip() or token)
            extra_ids = [x.strip() for x in extra_raw.split(",") if x.strip() and x.strip() != chat_id]
            for idx, extra_cid in enumerate(extra_ids, 1):
                try:
                    emid = send_document(extra_token, extra_cid, pdf_path, caption=cap)
                    extra_pdf_results.append({"target_index": idx, "status": "sent", "message_id": emid})
                except SystemExit as exc:
                    extra_pdf_results.append({"target_index": idx, "status": "failed", "error": str(exc)[:80]})
                except Exception as exc:
                    extra_pdf_results.append({"target_index": idx, "status": "failed", "error": type(exc).__name__})

    print(json.dumps({
        "auth": auth_info,
        "delivered": True,
        "message_ids": sent_ids,
        "pdf_message_id": pdf_mid,
        "extra_pdf_deliveries": extra_pdf_results,
    }, indent=2))


if __name__ == "__main__":
    main()
