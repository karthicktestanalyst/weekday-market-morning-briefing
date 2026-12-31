# Weekday Indian Market Morning Briefing

Automated weekday (Monday–Friday, exchange-holiday-aware) pre-market analytics and bilingual (**English** + **தமிழ்**) briefing pipeline for **Nifty 50**, **Bank Nifty**, and **BSE Sensex**.

## Architecture
- `config_loader.py`: Loads encrypted runtime configuration (data-feed endpoints and operational thresholds) from encrypted CI secrets or a local Windows DPAPI-sealed vault. No external data-feed URLs or credentials are stored in source control.
- `market_briefing_tool.py`: Computes classic floor pivots (`S3`–`R3`), India VIX `1σ` implied moves, basis-adjusted opening bands, near-expiry PCR, Max Pain, DTE-scaled ATM straddle breakevens, strict directional OTM support/resistance walls, 30-day report retention cleanup, and headless A4 PDF rendering.
- `generate_briefing.py`: Produces segregated English and beginner-friendly Tamil Markdown, print-ready Tamil & Bilingual HTML/PDF templates, and SHA-256 signed webhook payloads.
- `validate_briefing.py`: Enforces Markdown segregation, mathematical invariants, HTTPS-only webhook rules, loopback HTTP delivery contracts, 30-day retention cleanup, and schedule window guards.
- `schedule_guard.py`: Enforces pre-market execution cutoffs and daily deduplication receipts across scheduled runs.
- `publish_webhook.py` & `telegram_delivery.py`: Authenticated delivery adapters reading credentials exclusively from encrypted runtime secrets.
