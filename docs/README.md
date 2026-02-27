# X-Scraper — Project Overview

A **Python-based tweet scraper** that collects tweets from a list of X (Twitter) accounts and saves them as JSON (and optionally CSV) files.

It supports **three operating modes**:

| Mode | Entry Point | How it works | Auth needed? | History depth |
|------|------------|-------------|--------------|--------------|
| **Guest DOM** (default) | `python main.py` | Launches Chrome via Playwright, scrolls profiles, reads DOM elements | No login required | ~2–3 days |
| **Auth API** (sync) | `python main.py` | Logs in once, calls GraphQL endpoint directly (no browser per-run) | One-time login | Full history |
| **Async Optimized** | `python main_async.py` | Concurrent aiohttp workers, Redis dedup, session pool, priority tiers | Pre-created session | Real-time polling |

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt
playwright install chromium

# 2. Add accounts to accounts.csv (one per line under account_name header)

# 3. Run in Guest DOM mode (default)
python main.py

# 4. Run in Auth API mode (full history)
#    Set in .env: USE_AUTH_API=true, X_USERNAME=..., X_PASSWORD=...
python main.py

# 5. Run async optimized mode (requires Redis)
python main_async.py

# 6. Scrape a single account
python main.py --account_name BBCWorld
python main_async.py --account BBCWorld --once

# 7. Generate the HTML dashboard
python -m dashboard.generate_summary
```

---

## Output

Every account gets its own file in the `output/` folder:

```
output/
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

## Project Structure

```
X-Scraper/
├── main.py               ← Sync entry point (Guest DOM + Auth API modes)
├── main_async.py          ← Async entry point (Redis + session pool + tiers)
├── config/settings.py     ← Centralised Config class, env helpers, ROOT_DIR
├── scrapers/
│   ├── dom_scraper.py     ← Playwright-based DOM scraper
│   ├── auth_scraper.py    ← Authenticated GraphQL API scraper
│   └── async_fetcher.py   ← Async aiohttp fetcher with DummyCookieJar
├── core/
│   ├── session_pool.py    ← Multi-session pool with health tracking
│   └── scheduler.py       ← Priority tier definitions & classification
├── db/
│   ├── sqlite_store.py    ← SQLite dedup (never saves the same tweet twice)
│   └── redis_store.py     ← Redis since-ID & seen-URL store
├── utils/
│   ├── logger.py          ← Logging (console + file + blocked.log)
│   ├── text.py            ← Text cleaning, UTC→IST conversion
│   └── output.py          ← JSON/CSV save/load helpers
├── dashboard/
│   ├── generate_summary.py ← Build HTML dashboard from tweet data
│   └── summary.html       ← Auto-generated dashboard
├── sessions/session.json  ← Saved auth cookies
├── output/                ← Per-account tweet JSON/CSV files
├── logs/                  ← X_log.log, blocked.log
└── docs/                  ← Documentation
```

---

## Docs Index

- [architecture.md](architecture.md) — Full folder structure, module dependency map, execution flows
- [api_internals.md](api_internals.md) — How the Auth API mode works, raw curl examples
- [configuration.md](configuration.md) — Every `.env` setting explained (including async mode)
