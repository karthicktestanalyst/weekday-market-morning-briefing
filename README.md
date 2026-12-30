# Weekday Indian Market Morning Briefing (8:30 AM IST)

Automated weekday (Monday–Friday, NSE/BSE holiday-aware) pre-market briefing pipeline for **Nifty 50**, **Bank Nifty**, and **BSE Sensex**, delivering segregated **English** and **Tamil (தமிழ்)** summaries, standalone Tamil A4 PDFs, validated publication webhook payloads, and authenticated **Telegram** delivery.

## Schedule & Exact-Time Cloud Trigger
- **Multi-Slot GitHub Actions Crons:** `25 2`, `45 2`, `55 2`, and `10 3 * * 1-5` (**07:55–08:40 IST, Monday–Friday**) with automatic **daily deduplication receipt (`briefing-delivered-YYYY-MM-DD`)** and a **10:00 AM IST stale-schedule guard** (prevents delayed afternoon GitHub `schedule` queues from double-sending or posting stale morning reports).
- **Zero-Delay Cloud Trigger (`repository_dispatch`):** Any free external cloud cron (e.g., **cron-job.org**, **Cloudflare Workers**, or **Google Cloud Scheduler**) can trigger instant `<3s` execution at **08:28 AM IST Mon–Fri** by `POST`ing `{"event_type":"morning-briefing"}` to `https://api.github.com/repos/karthicktestanalyst/weekday-market-morning-briefing/dispatches` with a fine-grained PAT (`Contents: Read & Write` on this repo only).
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
