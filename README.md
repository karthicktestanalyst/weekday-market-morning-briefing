# Weekday Indian Market Morning Briefing (8:30 AM IST)

Automated weekday (Monday–Friday, NSE/BSE holiday-aware) pre-market briefing pipeline for **Nifty 50**, **Bank Nifty**, and **BSE Sensex**, delivering segregated **English** and **Tamil (தமிழ்)** summaries, standalone Tamil A4 PDFs, validated publication webhook payloads, and authenticated **Telegram** delivery.

## Schedule
- **GitHub Actions:** `53 2 * * 1-5` (**02:53 UTC = 8:23 AM IST, Monday–Friday** — shifted off `:00` UTC peak queue congestion so Telegram delivery lands by ~8:30 AM IST) via `.github/workflows/morning-briefing.yml`.
- **Holiday Handling:** Automatically checks official NSE/BSE holiday schedules; on holidays or weekends, publishes a closure notice with carried-forward prior-session levels, pivots, and next-session outlook.

## Modules
- `market_briefing_tool.py`: Fetches official NSE/BSE EOD archives (Index Close, NSE/BSE F&O UDiFF Bhavcopies), NSE/BSE holiday status, Moneycontrol GIFT Nifty, NSE FII/DII provisional cash flows, crude oil, and renders standalone Tamil A4 PDFs.
- `generate_briefing.py`: Generates segregated `output/report.md` (`## English` + `## தமிழ்`), `output/tamil_briefing.html`, and SHA-256 verified `output/publication_payload.json`.
- `validate_briefing.py`: Validates Markdown segregation, Pivot tables (`S3`–`R3`), 5 explicit zones, Key Triggers, JSON schema, SHA-256 integrity, HTTPS-only enforcement, and runs a live loopback HTTP webhook contract test.
- `publish_webhook.py`: Publishes the validated JSON payload to `PUBLICATION_WEBHOOK_URL` with optional Bearer token (`PUBLICATION_WEBHOOK_TOKEN`), `Idempotency-Key`, and `X-Briefing-SHA256`.
- `telegram_delivery.py`: Authenticates via `getMe`/`getChat` (with optional `TELEGRAM_BOT_ID` identity guard) and delivers segregated English & Tamil Telegram messages (and optional Tamil PDF via `sendDocument`).

## Required GitHub Actions Secrets
- `TELEGRAM_BOT_TOKEN` — Telegram Bot API token
- `TELEGRAM_CHAT_ID` — Destination Telegram group/chat ID
- `TELEGRAM_BOT_ID` — Expected Telegram numeric bot ID for identity verification
- `PUBLICATION_WEBHOOK_URL` *(optional)* — HTTPS webhook endpoint for `market_briefing.published` events
- `PUBLICATION_WEBHOOK_TOKEN` *(optional)* — Bearer token sent in `Authorization` header
