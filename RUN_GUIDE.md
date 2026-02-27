# X-Scraper — Run Guide

Complete step-by-step instructions for setting up and running the X (Twitter) scraper.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Installation](#2-installation)
3. [Configuration](#3-configuration)
4. [Running the Scraper](#4-running-the-scraper)
5. [Viewing Results](#5-viewing-results)
6. [Dashboard](#6-dashboard)
7. [Common Workflows](#7-common-workflows)
8. [Troubleshooting](#8-troubleshooting)

---

## 1. Prerequisites

| Requirement | Version | Purpose |
|---|---|---|
| Python | 3.10+ | Runtime |
| Redis | 5.0+ | Async mode dedup (only for `main_async.py`) |
| Git | any | Version control (optional) |

> **Redis is only required for async mode** (`main_async.py`). Sync mode (`main.py`) works without it.

---

## 2. Installation

### 2.1 Clone & enter the project

```bash
cd "D:\scraping\X scraping"
cd X-Scraper
```

### 2.2 Create & activate a virtual environment

```powershell
# Windows (PowerShell)
python -m venv ..\scrap_venv
& ..\scrap_venv\Scripts\Activate.ps1
```

```bash
# Linux / macOS
python3 -m venv ../scrap_venv
source ../scrap_venv/bin/activate
```

### 2.3 Install dependencies

```bash
pip install -r requirements.txt
```

### 2.4 Install Playwright browser (Guest DOM mode only)

```bash
playwright install chromium
```

> Skip this step if you only plan to use Auth API mode.

---

## 3. Configuration

All settings live in the **`.env`** file at the project root. Open it in any text editor.

### 3.1 Add target accounts

Edit `accounts.csv` — one handle per line (no `@` symbol):

```csv
account_name
POTUS
BBCWorld
Reuters
ElonMusk
```

### 3.2 Choose scrape mode

| Setting | Value | Description |
|---|---|---|
| `USE_AUTH_API=false` | Guest DOM | Uses Playwright to scroll timelines. No login needed. Gets ~2 days of tweets. |
| `USE_AUTH_API=true` | Auth API | Uses GraphQL API with your X credentials. Full tweet history, much faster. |

### 3.3 Auth API credentials (if `USE_AUTH_API=true`)

```dotenv
X_USERNAME=your_x_handle
X_PASSWORD=your_password
X_EMAIL=your_email@example.com
SESSION_FILE=sessions/session.json
```

### 3.4 Async mode settings (if using `main_async.py`)

```dotenv
REDIS_URL=redis://localhost:6379/0        # Your Redis server URL
ASYNC_MAX_CONCURRENCY=5                   # Parallel workers
ASYNC_TWEET_COUNT=5                       # Tweets per request
ASYNC_MAX_POLL_PAGES=1                    # Pages per poll (1=real-time, 3+=catchup)
```

### 3.5 Output settings

```dotenv
OUTPUT_DIR=output        # Folder for tweet files
SAVE_JSON=true           # Save .json files
SAVE_CSV=false           # Save .csv files (set true to enable)
```

### 3.6 Polling / continuous mode

```dotenv
CONTINUOUS=true          # true = keep polling, false = run once and exit
POLL_INTERVAL=60         # Seconds between poll cycles
```

---

## 4. Running the Scraper

> **Always activate the virtual environment first:**
> ```powershell
> & D:\scraping\scrap_venv\Scripts\Activate.ps1
> cd "D:\scraping\X scraping\X-Scraper"
> ```

### 4.1 Sync Mode — `main.py`

Best for: simple runs, Guest DOM scraping, single-session Auth API.

```bash
# Scrape ALL accounts in accounts.csv (runs once if CONTINUOUS=false)
python main.py

# Scrape a single account
python main.py --account_name BBCWorld

# Run in continuous polling mode (set CONTINUOUS=true in .env first)
python main.py
```

**First-time Auth API login:**
If `USE_AUTH_API=true` and no `sessions/session.json` exists, a Chromium browser opens automatically. The script types your credentials. If X asks for 2FA or CAPTCHA, complete it manually in the browser. Once your home feed loads, the session is saved and the browser closes.

### 4.2 Async Mode — `main_async.py` ⚡ (Recommended)

Best for: monitoring many accounts, real-time polling, maximum speed.

**Requires:** Redis running + valid `sessions/session.json` from a previous Auth API login.

```bash
# Scrape all accounts once, then exit
python main_async.py --once

# Scrape a single account once
python main_async.py --account BBCWorld --once

# Continuous polling with priority tiers (Ctrl+C to stop gracefully)
python main_async.py

# Continuous polling for a single account
python main_async.py --account Reuters
```

**Priority tiers** (automatic, based on account name):

| Tier | Poll Interval | Accounts |
|---|---|---|
| 1 — HIGH | 10-15 sec | POTUS, Reuters, BBCWorld, realDonaldTrump, VP, etc. |
| 2 — MEDIUM | 20-30 sec | jpmorgan, GoldmanSachs, BlackRock, business, markets, etc. |
| 3 — LOW | 45-60 sec | All other accounts |

### 4.3 CLI Quick Reference

| Command | What it does |
|---|---|
| `python main.py` | Sync scrape all accounts (Guest or Auth based on `.env`) |
| `python main.py --account_name BBCWorld` | Sync scrape single account |
| `python main_async.py --once` | Async scrape all accounts, exit when done |
| `python main_async.py --account BBCWorld --once` | Async scrape one account, exit |
| `python main_async.py` | Async continuous polling (Ctrl+C to stop) |
| `python -m dashboard.generate_summary` | Generate HTML dashboard |

---

## 5. Viewing Results

### Tweet files

After scraping, check the `output/` folder:

```
output/
├── BBCWorld_tweets.json
├── BBCWorld_tweets.csv      (if SAVE_CSV=true)
├── POTUS_tweets.json
├── Reuters_tweets.json
└── ... (one file per account)
```

### JSON structure

```json
{
  "account": "BBCWorld",
  "updated_at": "27-Feb-2026 01:41:52 PM IST",
  "total_tweets": 22,
  "date_range": "2026-02-27 → 2026-02-25",
  "tweets": [
    {
      "text": "Breaking news headline...",
      "date": "27-Feb-2026",
      "time": "07:11:52 PM IST",
      "tweetUrl": "https://x.com/BBCWorld/status/123456789",
      "tweet_id": "123456789",
      "scraped_at": "27-Feb-2026 01:41:51 PM IST"
    }
  ]
}
```

### Logs

Check `logs/X_log.log` for detailed runtime logs and `logs/blocked.log` for blocked/empty accounts.

---

## 6. Dashboard

Generate a self-contained HTML dashboard that shows all scraped tweets with search, filtering, and auto-refresh:

```bash
python -m dashboard.generate_summary
```

Open `dashboard/summary.html` in any browser. It auto-refreshes every 30 seconds.

---

## 7. Common Workflows

### 🔄 First-time setup (Auth API)

```bash
# 1. Activate venv
& D:\scraping\scrap_venv\Scripts\Activate.ps1
cd "D:\scraping\X scraping\X-Scraper"

# 2. Set USE_AUTH_API=true in .env, add your X credentials

# 3. Run once to create session (browser will open for login)
python main.py --account_name BBCWorld

# 4. Session saved to sessions/session.json — no more browser popups!
```

### 📡 Real-time monitoring (38 accounts)

```bash
# Make sure Redis is running, then:
python main_async.py
# Scrapes all 38 accounts with priority tiers, polls continuously
# Press Ctrl+C to stop gracefully
```

### 🎯 Quick check — one account

```bash
python main_async.py --account POTUS --once
```

### 📊 Generate dashboard after scraping

```bash
python -m dashboard.generate_summary
# Open dashboard/summary.html in your browser
```

### 🔁 Full pipeline

```bash
# 1. Scrape everything once
python main_async.py --once

# 2. Generate dashboard
python -m dashboard.generate_summary

# 3. Open dashboard
start dashboard\summary.html
```

---

## 8. Troubleshooting

| Problem | Solution |
|---|---|
| `No session files found!` | Run `main.py` with `USE_AUTH_API=true` first to create `sessions/session.json` via browser login |
| `Redis connection failed` | Start Redis server. Check `REDIS_URL` in `.env` matches your Redis host/port |
| `Rate-limited / 429` | Normal — the scraper auto-pauses. Reduce `ASYNC_MAX_CONCURRENCY` or increase `RATE_LIMIT_COOLDOWN` |
| `playwright not found` | Run `pip install playwright && playwright install chromium` |
| `accounts.csv not found` | Make sure `accounts.csv` exists in the project root with a `account_name` header |
| `Empty tweets for an account` | Account may be private, suspended, or rate-limited. Check `logs/blocked.log` |
| `Import errors` | Activate venv: `& D:\scraping\scrap_venv\Scripts\Activate.ps1` and run from project root |
| Dashboard shows 0 tweets | Run the scraper first, then `python -m dashboard.generate_summary` |

### Stop the scraper

- **Sync mode**: Press `Ctrl+C` — finishes current account then exits.
- **Async mode**: Press `Ctrl+C` — graceful shutdown, closes all connections.

---

## File Reference

| File | Purpose |
|---|---|
| `main.py` | Sync entry point (Guest DOM + Auth API) |
| `main_async.py` | Async entry point (Redis + session pool + tiers) |
| `.env` | All configuration settings |
| `accounts.csv` | Target X account handles |
| `requirements.txt` | Python package dependencies |
| `sessions/session.json` | Cached auth cookies (auto-generated) |
| `output/` | Scraped tweet data (JSON/CSV) |
| `logs/` | Runtime logs |
| `dashboard/summary.html` | Auto-generated HTML dashboard |
| `scraper.db` | SQLite dedup database |
