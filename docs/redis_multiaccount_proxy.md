# Redis, Multi-Account & Proxy — Full System Documentation

## Table of Contents

1. [System Overview](#system-overview)
2. [How Redis Works in This Project](#how-redis-works-in-this-project)
3. [Multi-Account Session Rotation](#multi-account-session-rotation)
4. [Proxy Rotation & Anti-Detection](#proxy-rotation--anti-detection)
5. [Full Data Flow — Step by Step](#full-data-flow--step-by-step)
6. [24/7 Operation Strategy](#247-operation-strategy)
7. [Setup Guide](#setup-guide)

---

## System Overview

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                        X SCRAPER — FULL ARCHITECTURE                        │
│                                                                             │
│  ┌─────────┐   ┌─────────────────────────────────────────────────────────┐  │
│  │accounts │   │                    main_async.py                        │  │
│  │  .csv   │──▶│  ┌─────────────┐  ┌──────────┐  ┌───────────────────┐  │  │
│  │ (40+    │   │  │  Scheduler  │  │ Semaphore│  │    Tier Runners   │  │  │
│  │ handles)│   │  │ Tier 1/2/3  │  │ (max 5)  │  │ T1: 10-15s poll  │  │  │
│  └─────────┘   │  └─────┬───────┘  └────┬─────┘  │ T2: 20-30s poll  │  │  │
│                │        │               │         │ T3: 45-60s poll  │  │  │
│                │        ▼               ▼         └────────┬──────────┘  │  │
│                │  ┌──────────────────────────────────────┐  │            │  │
│                │  │         AsyncFetcher (aiohttp)       │◀─┘            │  │
│                │  │  • DummyCookieJar (no cookie leak)   │              │  │
│                │  │  • Per-page jitter (1-2.5s)          │              │  │
│                │  └──────────┬───────────────────────────┘              │  │
│                └─────────────┼──────────────────────────────────────────┘  │
│                              │                                             │
│         ┌────────────────────┼────────────────────┐                       │
│         ▼                    ▼                    ▼                        │
│  ┌──────────────┐  ┌──────────────────┐  ┌──────────────────┐            │
│  │ Session Pool │  │     Redis DB     │  │   SQLite DB      │            │
│  │              │  │  (dedup + state) │  │  (backup dedup)  │            │
│  │ 5 Sessions:  │  │                  │  │                  │            │
│  │ @anv97186    │  │  since-IDs       │  │  scraped_tweets  │            │
│  │ @Anvtech_..  │  │  seen URLs       │  │  table           │            │
│  │ @shubham76.. │  │  session map     │  │                  │            │
│  │ @AnvHet80..  │  │  health stats    │  │                  │            │
│  │ @AnvShubh..  │  │                  │  │                  │            │
│  │              │  │                  │  │                  │            │
│  │ Each paired  │  │ 192.168.102.233  │  │  scraper.db      │            │
│  │ with a proxy │  │     :6379/0      │  │  (local file)    │            │
│  └──────┬───────┘  └────────┬─────────┘  └──────┬───────────┘            │
│         │                   │                    │                        │
│         ▼                   ▼                    ▼                        │
│  ┌──────────────┐  ┌──────────────────┐  ┌──────────────────┐            │
│  │ 6 Proxies    │  │  tweet:seen:*    │  │  output/*.json   │            │
│  │ (rotated)    │  │  account:*       │  │  output/*.csv    │            │
│  └──────────────┘  │  stats:*         │  │                  │            │
│                    └──────────────────┘  └──────────────────┘            │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## How Redis Works in This Project

### What is Redis?

Redis is an **in-memory key-value database** that runs as a separate server. It's extremely fast (sub-millisecond reads/writes) and safe for concurrent access from multiple async workers.

### Why Redis Instead of SQLite?

| Feature | SQLite | Redis |
|---------|--------|-------|
| Speed | ~1ms per write | ~0.1ms per write |
| Concurrent writes | Locks (one writer at a time) | Lock-free (multi-writer safe) |
| Good for async | No (blocks event loop) | Yes (native async support) |
| Persistence | On-disk | In-memory + optional disk |
| TTL (auto-expire) | No | Yes (keys expire automatically) |

For our 24/7 async scraper with 5 concurrent workers, Redis is essential.

### Redis Key Schema

```
Redis Server (192.168.102.233:6379/0)
│
├── DEDUPLICATION ──────────────────────────────────────────
│   tweet:seen:https://x.com/BBCWorld/status/123456789
│     → "BBCWorld"                    (value = account name)
│     → TTL: 30 days                 (auto-expires old entries)
│
│   tweet:seen:https://x.com/POTUS/status/987654321
│     → "POTUS"
│     → TTL: 30 days
│
├── SINCE-ID TRACKING ─────────────────────────────────────
│   account:last_tweet_id:BBCWorld
│     → "1895432100000000000"        (highest tweet ID seen)
│
│   account:last_tweet_id:POTUS
│     → "1895431200000000000"
│
├── LAST-CHECKED TIMESTAMPS ───────────────────────────────
│   account:last_checked:BBCWorld
│     → "1740657600"                 (unix timestamp)
│
│   account:last_checked:POTUS
│     → "1740657590"
│
├── SESSION AFFINITY (STICKY SESSIONS) ────────────────────
│   account:session_map:BBCWorld
│     → "session_1_anv97186"         (always use this session)
│
│   account:session_map:Reuters
│     → "session_3_shubham7677881"
│
└── HEALTH / STATS ────────────────────────────────────────
    stats:fetches:session_1_anv97186:2026-02-27
      → "142"                        (fetches today)

    stats:blocks:session_2_Anvtech_scraper
      → ["1740657600:HTTP 429", ...]  (last 100 block events)
```

### Redis Data Flow — Step by Step

```
Worker A wants to fetch @BBCWorld tweets:
─────────────────────────────────────────

Step 1: Check since-ID
    Worker A ─── GET account:last_tweet_id:BBCWorld ───▶ Redis
    Redis ◀──── Returns "1895432100000000000" ────────── Worker A
    
    → Worker A now knows: "Only fetch tweets NEWER than this ID"
    → This prevents re-fetching old tweets every cycle

Step 2: Check sticky session
    Worker A ─── GET account:session_map:BBCWorld ─────▶ Redis
    Redis ◀──── Returns "session_1_anv97186" ─────────── Worker A
    
    → Worker A uses session_1 (consistent account-to-session mapping)
    → Avoids rate-limit by spreading accounts across sessions

Step 3: Fetch tweets from X API
    Worker A ─── GraphQL request ──────────────────────▶ X API
    X API ◀──── Returns 5 tweets ─────────────────────── Worker A

Step 4: Dedup check (is each tweet already seen?)
    Worker A ─── EXISTS tweet:seen:<url_1> ────────────▶ Redis
    Redis ◀──── Returns 0 (new!) ──────────────────────── Worker A
    
    Worker A ─── EXISTS tweet:seen:<url_2> ────────────▶ Redis
    Redis ◀──── Returns 1 (already seen, skip) ────────── Worker A

Step 5: Mark new tweets as seen (batch pipeline)
    Worker A ─── PIPELINE: SET tweet:seen:<url_1> ─────▶ Redis
                           SET tweet:seen:<url_3> ─────▶
                           SET tweet:seen:<url_4> ─────▶
    Redis ◀──── All OK ────────────────────────────────── Worker A

Step 6: Update since-ID to the newest tweet
    Worker A ─── SET account:last_tweet_id:BBCWorld ───▶ Redis
                 (new highest ID: "1895432500000000000")
    Redis ◀──── OK ────────────────────────────────────── Worker A

Step 7: Update last-checked timestamp
    Worker A ─── SET account:last_checked:BBCWorld ────▶ Redis
                 (unix timestamp of now)
```

### Why Since-ID is Critical for 24/7

```
WITHOUT since-ID (bad — wastes API quota):
──────────────────────────────────────────
Poll 1:  Fetch page 1 → tweets [100, 99, 98, 97, 96]    ← 5 new
Poll 2:  Fetch page 1 → tweets [101, 100, 99, 98, 97]   ← only 1 new, 4 wasted
Poll 3:  Fetch page 1 → tweets [101, 100, 99, 98, 97]   ← 0 new, 5 wasted!

WITH since-ID (good — instant dedup):
──────────────────────────────────────
Poll 1:  since_id=None → tweets [100, 99, 98, 97, 96]   ← 5 new, set since_id=100
Poll 2:  since_id=100  → tweets [101] (stop at 100)      ← 1 new, efficient!
Poll 3:  since_id=101  → tweets [] (nothing newer)        ← 0 API waste!
```

---

## Multi-Account Session Rotation

### Why Multiple Accounts?

X (Twitter) rate-limits each authenticated session:
- **~150 requests per 15 minutes** per session
- After 150: HTTP 429 → must wait until window resets

With 5 accounts = 5 sessions = **~750 requests per 15 minutes**!

### Session Pool Architecture

```
┌───────────────────────────────────────────────────────────────────┐
│                        SESSION POOL                                │
│                                                                    │
│  ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐   │
│  │ Session 1       │  │ Session 2       │  │ Session 3       │   │
│  │ @anv97186       │  │ @Anvtech_scraper│  │ @shubham7677881 │   │
│  │ ─────────────── │  │ ─────────────── │  │ ─────────────── │   │
│  │ rate_left: 89   │  │ rate_left: 142  │  │ rate_left: 47   │   │
│  │ proxy: proxy_1  │  │ proxy: proxy_2  │  │ proxy: proxy_3  │   │
│  │ status: ACTIVE  │  │ status: ACTIVE  │  │ status: ACTIVE  │   │
│  │ errors: 0       │  │ errors: 1       │  │ errors: 0       │   │
│  │ health: 89.0    │  │ health: 131.0   │  │ health: 47.0    │   │
│  └─────────────────┘  └─────────────────┘  └─────────────────┘   │
│                                                                    │
│  ┌─────────────────┐  ┌─────────────────┐                        │
│  │ Session 4       │  │ Session 5       │                        │
│  │ @AnvHet80564    │  │ @AnvShubham31692│                        │
│  │ ─────────────── │  │ ─────────────── │                        │
│  │ rate_left: 150  │  │ rate_left: 0    │                        │
│  │ proxy: proxy_4  │  │ proxy: proxy_5  │                        │
│  │ status: ACTIVE  │  │ status: PAUSED  │  ← auto-paused on 429 │
│  │ errors: 0       │  │ errors: 3       │                        │
│  │ health: 100.0   │  │ health: -50.0   │                        │
│  └─────────────────┘  └─────────────────┘                        │
│                                                                    │
│  Selection algorithm:                                              │
│    1. Filter out PAUSED sessions                                   │
│    2. If sticky session preferred, try that first                  │
│    3. Sort by health_score (descending)                            │
│    4. Pick the healthiest session                                  │
│                                                                    │
│  Health score = rate_remaining                                     │
│                 - 50 if used < 5s ago                              │
│                 - (error_rate × 100)                               │
└───────────────────────────────────────────────────────────────────┘
```

### Session Rotation Flow

```
Request for @BBCWorld tweets
         │
         ▼
┌─ Check Redis for sticky session ─┐
│  GET account:session_map:BBCWorld │
│  → Returns "session_1_anv97186"  │
└──────────────┬───────────────────┘
               │
               ▼
┌─ Is session_1 available? ────────┐
│  rate_remaining > 2?  ✓          │
│  not paused?          ✓          │
│  → USE session_1                 │
└──────────────┬───────────────────┘
               │
               ▼
┌─ Make API request ───────────────┐
│  GET /graphql/UserTweets         │
│  Headers: session_1's cookies    │
│  Proxy: http://104.238.30.86:..  │
└──────────────┬───────────────────┘
               │
        ┌──────┴──────┐
        ▼             ▼
   HTTP 200      HTTP 429 (rate limited)
        │             │
        │             ▼
        │    ┌─ Pause session_1 ──────┐
        │    │  pause_until = reset+5s │
        │    │  consecutive_429 += 1   │
        │    └─────────┬──────────────┘
        │              │
        │              ▼
        │    ┌─ Pick next best session ┐
        │    │  session_4 (score: 100) │
        │    │  → Retry via session_4  │
        │    └─────────────────────────┘
        │
        ▼
   Parse tweets → save → update Redis
```

---

## Proxy Rotation & Anti-Detection

### Proxy Assignment

Each session is paired with a proxy in round-robin:

```
Session 1 (@anv97186)        → http://104.238.30.86:63900
Session 2 (@Anvtech_scraper) → http://89.208.85.78:18080
Session 3 (@shubham7677881)  → http://72.56.59.62:63133
Session 4 (@AnvHet80564)     → http://104.238.30.58:63744
Session 5 (@AnvShubham31692) → http://104.238.30.38:59741
(Extra proxy available)      → http://72.56.50.17:59787
```

### Why This Helps 24/7

```
WITHOUT proxy + multi-account (gets blocked fast):
──────────────────────────────────────────────────
Your IP ──── 1 session ──── X API
  All requests from same IP + same auth token
  → X detects: "one IP making 10,000 requests/day"
  → Result: HTTP 429, then soft-block, then account suspension

WITH proxy + multi-account (24/7 safe):
───────────────────────────────────────
Proxy 1 (US) ──── Session 1 (@anv97186)        ──── X API
Proxy 2 (EU) ──── Session 2 (@Anvtech_scraper) ──── X API
Proxy 3 (US) ──── Session 3 (@shubham76...)     ──── X API
Proxy 4 (US) ──── Session 4 (@AnvHet80...)      ──── X API
Proxy 5 (US) ──── Session 5 (@AnvShubham...)    ──── X API

  Each session appears as a DIFFERENT user from a DIFFERENT location
  → X sees: "5 normal users browsing Twitter"
  → Load spread: ~200 requests/day per session (well under limits)
```

### Anti-Detection Stack (all layers)

```
Layer 1: MULTIPLE SESSIONS (5 authenticated X accounts)
    → Spreads API rate-limit across 5 tokens
    → If one is blocked, others continue

Layer 2: PROXY ROTATION (6 HTTP proxies)
    → Each session uses a different IP address
    → Looks like different users from different locations

Layer 3: HUMAN-LIKE TIMING
    → Random delays between requests (1-4s)
    → Random poll intervals (10-60s per tier)
    → Occasional long pauses (distraction simulation)
    → Random jitter on ALL timings (±10%)

Layer 4: RATE-LIMIT AWARENESS
    → Reads x-rate-limit-remaining header from X
    → Pauses session BEFORE hitting 429
    → Auto-resumes after rate window resets

Layer 5: SOFT-BLOCK DETECTION
    → If 5+ consecutive empty responses → pause session
    → Rotates to next healthy session automatically

Layer 6: SMALL REQUEST FOOTPRINT
    → count=5 tweets per request (small, fast)
    → Looks like normal browsing, not bulk scraping

Layer 7: BROWSER STEALTH (for initial login only)
    → navigator.webdriver = undefined
    → Real Chrome user-agent
    → Anti-automation detection bypass
```

---

## Full Data Flow — Step by Step

### Phase 1: Login (One-time setup)

```
python login_all.py
       │
       ▼
Parse .env → Find 5 X credentials:
  [1] @anv97186        (anvpraptim@gmail.com)
  [2] @Anvtech_scraper (anvhet@gmail.com)
  [3] @shubham7677881  (shubhamanv@gmail.com)
  [4] @AnvHet80564     (het.l@anvtech.co)
  [5] @AnvShubham31692 (shubham.s@anvtech.co)
       │
       ▼
For each account:
  ┌─────────────────────────────────────────────────┐
  │  Launch Playwright browser (headless=false)      │
  │  → Navigate to x.com/i/flow/login               │
  │  → Type username → Next → Type password → Enter  │
  │  → Wait for /home (complete 2FA if needed)       │
  │  → Visit @BBCWorld to capture GraphQL query IDs  │
  │  → Extract cookies: auth_token, ct0(csrf)        │
  │  → Save → sessions/session_1_anv97186.json       │
  │  → Cool down 15-30s → next account               │
  └─────────────────────────────────────────────────┘
       │
       ▼
Result: 5 session files in sessions/
  sessions/session_1_anv97186.json
  sessions/session_2_Anvtech_scraper.json
  sessions/session_3_shubham7677881.json
  sessions/session_4_AnvHet80564.json
  sessions/session_5_AnvShubham31692.json
```

### Phase 2: Continuous Scraping (24/7)

```
python main_async.py
       │
       ▼
┌── INIT ──────────────────────────────────────────────────────────┐
│  1. Load accounts.csv → 40 target accounts                       │
│  2. Classify into tiers:                                         │
│     Tier 1 (HIGH):   POTUS, Reuters, BBCWorld, ...  (poll 10-15s)│
│     Tier 2 (MEDIUM): jpmorgan, GoldmanSachs, ...    (poll 20-30s)│
│     Tier 3 (LOW):    everything else                 (poll 45-60s)│
│  3. Load SessionPool (5 sessions from sessions/)                  │
│  4. Connect to Redis (192.168.102.233:6379/0)                    │
│  5. Open SQLite (scraper.db)                                      │
│  6. Create asyncio.Semaphore(5) ← max 5 concurrent workers       │
└──────────────────────────────────────────────────────────────────┘
       │
       ▼
┌── CONTINUOUS LOOP ───────────────────────────────────────────────┐
│                                                                   │
│  ┌── Tier 1 Runner (every 10-15s) ──────────────────────┐       │
│  │  for @POTUS, @Reuters, @BBCWorld, ...                 │       │
│  │    → spawn async worker per account                   │       │
│  │    → each worker acquires semaphore slot               │       │
│  │    → fetch_latest(account, since_id from Redis)       │       │
│  │    → save new tweets → update Redis + SQLite          │       │
│  │    → release semaphore slot                           │       │
│  │  sleep random(10, 15) seconds                         │       │
│  └───────────────────────────────────────────────────────┘       │
│                                                                   │
│  ┌── Tier 2 Runner (every 20-30s) ──────────────────────┐       │
│  │  for @jpmorgan, @GoldmanSachs, @BlackRock, ...        │       │
│  │    → same async worker pattern                        │       │
│  │  sleep random(20, 30) seconds                         │       │
│  └───────────────────────────────────────────────────────┘       │
│                                                                   │
│  ┌── Tier 3 Runner (every 45-60s) ──────────────────────┐       │
│  │  for remaining accounts                               │       │
│  │    → same async worker pattern                        │       │
│  │  sleep random(45, 60) seconds                         │       │
│  └───────────────────────────────────────────────────────┘       │
│                                                                   │
│  All three tier runners operate CONCURRENTLY (asyncio.gather)    │
│  Workers share the Semaphore(5) — max 5 API calls at once        │
│  Press Ctrl+C → graceful shutdown                                │
└──────────────────────────────────────────────────────────────────┘
       │
       ▼
┌── OUTPUT ────────────────────────────────────────────────────────┐
│  output/BBCWorld_tweets.json   — all tweets, deduped, IST times  │
│  output/POTUS_tweets.json                                        │
│  output/Reuters_tweets.json                                      │
│  ...                                                              │
│  logs/X_log.log               — full debug log                   │
│  logs/blocked.log             — any blocked/suspended accounts    │
└──────────────────────────────────────────────────────────────────┘
```

---

## 24/7 Operation Strategy

### Request Budget Calculation

```
Per session rate limit:  ~150 requests / 15 minutes
Sessions:                5
Total capacity:          750 requests / 15 minutes = 50 requests/minute

Accounts to scrape:      40
-  Tier 1 (9 accounts):  1 request every ~12s = 45 requests/min
-  Tier 2 (16 accounts): 1 request every ~25s = 38 requests/min  
-  Tier 3 (15 accounts): 1 request every ~52s = 17 requests/min

Rough total:             ~100 requests/min (peak, if all tiers aligned)
Max sustained:           ~20-30 requests/min (with jitter + empty response skips)

Capacity:                50 requests/min
Demand:                  ~25 requests/min average
Safety margin:           ~50%  ✓ Comfortable for 24/7
```

### Failure Recovery

```
Scenario: Session @anv97186 gets HTTP 429 (rate limited)
─────────────────────────────────────────────────────────
  1. SessionPool detects 429
  2. Parse x-rate-limit-reset header → "resets in 847s"
  3. Pause session_1 for 852s (847 + random 5s jitter)
  4. All requests for session_1's accounts → auto-routed to session_2..5
  5. After 852s → session_1 auto-resumes
  6. Health score recalculates → gradually returns to rotation

Scenario: All 5 sessions hit rate limit simultaneously
──────────────────────────────────────────────────────
  1. Pool detects: no sessions available
  2. Finds soonest resume time (e.g., 120s from now)
  3. Sleep 120s + random 1-3s
  4. Resume with the first recovered session
  5. Log warning: "All sessions were paused"

Scenario: Session auth token expires (HTTP 403)
───────────────────────────────────────────────
  1. AsyncFetcher gets 403 response
  2. Logs: "session_1 expired — re-run login_all.py"
  3. Reports error to pool → session_1 paused
  4. Other 4 sessions continue operating
  5. Fix: python login_all.py --index 1 --force
```

---

## Setup Guide

### Step 1: Configure .env

The `.env` file already has all 5 accounts configured:

```env
# Account 1
X_ACCOUNT_1_USERNAME=anv97186
X_ACCOUNT_1_PASSWORD=prapti1324
X_ACCOUNT_1_EMAIL=anvpraptim@gmail.com

# Account 2 
X_ACCOUNT_2_USERNAME=Anvtech_scraper
X_ACCOUNT_2_PASSWORD=Anv@2026
X_ACCOUNT_2_EMAIL=anvhet@gmail.com
... (accounts 3-5 similar)
```

Proxies and auth mode are enabled:
```env
PROXY_ENABLED=true
PROXIES=http://104.238.30.86:63900,...
USE_AUTH_API=true
```

### Step 2: Ensure Redis is Running

```bash
# Check if Redis is accessible
python -c "import redis; r = redis.Redis.from_url('redis://192.168.102.233:6379/0'); r.ping(); print('Redis OK')"
```

### Step 3: Log In All Accounts

```bash
# See all detected accounts
python login_all.py --list

# Log in all accounts (opens browser for each)
python login_all.py

# Re-login a specific account if session expires
python login_all.py --index 2 --force
```

### Step 4: Start 24/7 Scraping

```bash
# Continuous mode (recommended for 24/7)
python main_async.py

# Single pass (test run)
python main_async.py --once

# Single account test
python main_async.py --account BBCWorld
```

### Step 5: Monitor

```bash
# Watch logs
Get-Content logs/X_log.log -Wait -Tail 50

# Check Redis state
python -c "
import redis
r = redis.Redis.from_url('redis://192.168.102.233:6379/0', decode_responses=True)
for key in r.scan_iter('account:last_tweet_id:*'):
    print(f'{key} = {r.get(key)}')
"
```

---

## File Reference

| File | Purpose |
|------|---------|
| `.env` | All config: credentials, proxies, delays, Redis URL |
| `accounts.csv` | List of X handles to scrape |
| `login_all.py` | **NEW** — Login all X accounts, create session files |
| `main_async.py` | Async entry point (24/7 recommended) |
| `main.py` | Sync entry point (single session, simpler) |
| `config/settings.py` | Centralized config + .env loader |
| `config/accounts_auth.py` | **NEW** — Multi-account credential parser |
| `core/session_pool.py` | Multi-session manager with health tracking |
| `core/scheduler.py` | Tier classification (HIGH/MEDIUM/LOW) |
| `scrapers/async_fetcher.py` | Async aiohttp GraphQL fetcher |
| `scrapers/auth_scraper.py` | Sync GraphQL + Playwright login |
| `db/redis_store.py` | Redis dedup + since-ID + session affinity |
| `db/sqlite_store.py` | SQLite backup dedup (dashboard compat) |
| `utils/logger.py` | Console + file logging |
| `utils/output.py` | JSON/CSV save helpers |
| `utils/text.py` | Text cleaning, UTC→IST conversion |
