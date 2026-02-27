# X-Scraper — Project Overview

A **Python-based tweet scraper** that collects tweets from a list of X (Twitter) accounts and saves them as JSON (and optionally CSV) files.

It supports **two completely independent scraping modes**:

| Mode | How it works | Auth needed? | History depth |
|------|-------------|--------------|--------------|
| **Guest DOM** (default) | Launches a real Chrome browser via Playwright, scrolls the profile page, reads tweet DOM elements | No login required | ~2–3 days (what X shows to logged-out users) |
| **Auth API** | Logs in once, saves session cookies, calls X's internal GraphQL endpoint directly (no browser per-run) | One-time login | Full history (years) |

---

## Quick Start

```bash
# 1. Install dependencies
pip install playwright requests
playwright install chromium

# 2. Add accounts to accounts.csv (one per line under account_name header)

# 3. Run in Guest DOM mode (default)
python main.py

# 4. Run in Auth API mode (full history)
#    Set in .env: USE_AUTH_API=true, X_USERNAME=..., X_PASSWORD=...
python main.py

# 5. Scrape a single account
python main.py --account_name BBCWorld
```

---

## Output

Every account gets its own file in the `Output/` folder:

```
Output/
  BBCWorld_tweets.json
  BBCWorld_tweets.csv      ← if SAVE_CSV=true in .env
  POTUS_tweets.json
  ...
```

### JSON structure
```json
{
  "account": "BBCWorld",
  "updated_at": "25-Feb-2026 10:30:00 AM IST",
  "total_tweets": 347,
  "date_range": "25-Feb-2026 → 01-Jan-2024",
  "tweets": [
    {
      "text": "Breaking: ...",
      "date": "25-Feb-2026",
      "time": "09:15:32 AM IST",
      "displayTime": "Feb 25",
      "tweetUrl": "https://x.com/BBCWorld/status/1234567890",
      "scraped_at": "25-Feb-2026 10:29:55 AM IST"
    }
  ]
}
```

---

## Project Files at a Glance

| File | What it does |
|------|-------------|
| `main.py` | Entry point — CLI, config loading, orchestration loop |
| `x_scraper.py` | Browser-based (Playwright) DOM scraper |
| `auth_scraper.py` | Authenticated GraphQL API scraper (no browser) |
| `dedup.py` | SQLite deduplication — never saves the same tweet twice |
| `logger.py` | Logging setup — console + `X_log.log` + `blocked.log` |
| `accounts.csv` | List of X handles to scrape |
| `.env` | All configuration knobs |
| `session.json` | Saved auth cookies (Auth API mode only) |
| `scraper.db` | SQLite DB of all scraped tweet URLs |

---

## Docs Index

- [architecture.md](architecture.md) — Full project structure, module-by-module flow
- [api_internals.md](api_internals.md) — How the Auth API mode works, raw curl examples
- [configuration.md](configuration.md) — Every `.env` setting explained
