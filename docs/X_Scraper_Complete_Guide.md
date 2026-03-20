# X-Scraper — Complete System Documentation

> **Version**: 2.0 (Async Multi-Account)  
> **Last updated**: February 2026  
> **Entry point**: `python main_async.py`

---

## Table of Contents

1. [System Overview](#1-system-overview)
2. [Architecture Diagram](#2-architecture-diagram)
3. [Login Flow (Playwright + Real Chrome)](#3-login-flow-playwright--real-chrome)
4. [Multi-Account Session Management](#4-multi-account-session-management)
5. [3-Tier Priority Scheduling](#5-3-tier-priority-scheduling)
6. [GraphQL API (X Internal Endpoints)](#6-graphql-api-x-internal-endpoints)
7. [Async Fetcher & Request Pipeline](#7-async-fetcher--request-pipeline)
8. [Redis — Dedup, Since-ID & Session Affinity](#8-redis--dedup-since-id--session-affinity)
9. [SQLite — Backup Dedup & Dashboard Source](#9-sqlite--backup-dedup--dashboard-source)
10. [Proxy Rotation & Health Tracking](#10-proxy-rotation--health-tracking)
11. [Rate Limit Handling](#11-rate-limit-handling)
12. [Dashboard (HTML)](#12-dashboard-html)
13. [Output Format](#13-output-format)
14. [Configuration Reference (.env)](#14-configuration-reference-env)
15. [File Map](#15-file-map)
16. [Troubleshooting & Known Issues](#16-troubleshooting--known-issues)
17. [Operational Runbook](#17-operational-runbook)

---

## 1. System Overview

X-Scraper is a production-grade Python 3.11 async scraping system that continuously polls **42 X (Twitter) accounts** for new tweets using **5 authenticated sessions**, **5 rotating proxies**, and a **3-tier priority scheduler**.

### Key numbers

| Metric | Value |
|--------|-------|
| Target accounts | 42 (13 HIGH, 16 MEDIUM, 13 LOW) |
| Auth sessions | 5 (one per X login account) |
| Proxies | 5 (US-based, HTTP, paired 1:1 with sessions) |
| Concurrency | 5 async workers (semaphore) |
| First cycle speed | **~134 tweets in under 60 seconds** |
| Dedup backend | Redis (primary) + SQLite (backup) |
| Dashboard | Auto-generated self-contained HTML |

### How it runs

```
python main_async.py          # continuous polling (default)
python main_async.py --once   # single pass then exit
```

---

## 2. Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────┐
│                        main_async.py                                │
│                                                                     │
│  load_accounts()  →  group_by_tier()  →  3× tier_runner tasks      │
│                                                                     │
│  ┌──────────┐   ┌──────────┐   ┌──────────┐                       │
│  │ TIER 1   │   │ TIER 2   │   │ TIER 3   │                       │
│  │ HIGH     │   │ MEDIUM   │   │ LOW      │                       │
│  │ 10-15s   │   │ 20-30s   │   │ 45-60s   │                       │
│  │ 13 accts │   │ 16 accts │   │ 13 accts │                       │
│  └────┬─────┘   └────┬─────┘   └────┬─────┘                       │
│       │              │              │                               │
│       └──────────────┼──────────────┘                               │
│                      ▼                                              │
│            ┌──────────────────┐                                     │
│            │  AsyncFetcher    │  ←  aiohttp + DummyCookieJar       │
│            │  (Semaphore=5)   │                                     │
│            └────────┬─────────┘                                     │
│                     ▼                                               │
│            ┌──────────────────┐                                     │
│            │  SessionPool     │  ←  5 sessions, health scoring     │
│            │  (asyncio.Lock)  │                                     │
│            └────────┬─────────┘                                     │
│                     │                                               │
│        ┌────────────┼────────────┐                                  │
│        ▼            ▼            ▼                                  │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐                           │
│  │Session 1 │ │Session 2 │ │Session 3 │  ... (5 total)             │
│  │+Proxy 1  │ │+Proxy 2  │ │+Proxy 3  │                           │
│  └──────────┘ └──────────┘ └──────────┘                           │
│        │            │            │                                  │
│        └────────────┼────────────┘                                  │
│                     ▼                                               │
│    ┌──────────────────────────────────────────┐                    │
│    │        X GraphQL API (x.com)              │                    │
│    │  UserByScreenName → resolve user ID       │                    │
│    │  UserTweets       → fetch tweet pages     │                    │
│    └──────────────────────────────────────────┘                    │
│                     │                                               │
│                     ▼                                               │
│  ┌────────────────────────────────────────────────────┐            │
│  │                    Data Pipeline                    │            │
│  │                                                    │            │
│  │  1. Parse tweets from GraphQL JSON                 │            │
│  │  2. Filter by since_id (skip already-seen)         │            │
│  │  3. Clean text + convert UTC→IST                   │            │
│  │  4. Dedup: Redis mark_seen_bulk() + SQLite insert  │            │
│  │  5. Save to output/<account>_tweets.json           │            │
│  │  6. Regenerate dashboard HTML                      │            │
│  └────────────────────────────────────────────────────┘            │
│                     │                                               │
│        ┌────────────┼────────────┐                                  │
│        ▼            ▼            ▼                                  │
│   ┌─────────┐ ┌──────────┐ ┌───────────┐                          │
│   │  Redis  │ │  SQLite  │ │  JSON/CSV │                          │
│   │ dedup + │ │ backup   │ │  output   │                          │
│   │since-ID │ │ dedup    │ │  files    │                          │
│   └─────────┘ └──────────┘ └───────────┘                          │
└─────────────────────────────────────────────────────────────────────┘
```

---

## 3. Login Flow (Playwright + Real Chrome)

### Why Real Chrome?

Twitter/X has aggressive anti-bot detection. Playwright's **bundled Chromium** is fingerprinted and blocked — login pages hang forever on the username step. The solution: use the **real Chrome installation** via Playwright's `channel="chrome"` option.

**Critical**: `playwright-stealth` is installed but **DISABLED** — it interferes with real Chrome.

### Login process (`login_all.py` → `auth_scraper.py`)

```
login_all.py
  │
  ▼
For each of 5 accounts (with 15-30s cooldown between):
  │
  ├── 1. Launch Playwright with channel="chrome" (real Chrome)
  │      - headless=False (X detects headless)
  │      - viewport 1920×1080
  │      - No stealth patches (real Chrome doesn't need them)
  │
  ├── 2. Navigate to https://x.com/i/flow/login
  │
  ├── 3. Type username via page.keyboard.type() (human-like)
  │      - NOT page.fill() — X detects programmatic input
  │      - Press Enter to submit (NOT button click)
  │
  ├── 4. Wait for password field (45s polling loop)
  │      - Handles "unusual activity" challenge if shown
  │      - Types email if verification is requested
  │
  ├── 5. Type password via page.keyboard.type()
  │      - Press Enter to submit
  │
  ├── 6. Detect successful login (45s polling loop)
  │      - Checks for: [data-testid="primaryColumn"], /home URL, compose button
  │      - Screenshots on failure for debugging
  │
  ├── 7. Capture auth tokens from cookies:
  │      - bearer token (from intercepted network requests)
  │      - csrf / ct0 cookie
  │      - auth_token cookie
  │      - All other cookies
  │
  ├── 8. Discover GraphQL query IDs:
  │      - Primary: intercept network GraphQL URLs → extract queryId
  │      - Fallback: scan JS bundles (abs.twimg.com) for queryId patterns
  │      - Captures: UserTweets, UserByScreenName, UserTweetsAndReplies
  │
  └── 9. Save to sessions/session_N_<username>.json
         {
           "bearer": "AAAA...NRILgA",
           "csrf": "abc123...",
           "auth_token": "xyz789...",
           "cookies": { "auth_token": "...", "ct0": "...", ... },
           "query_ids": {
             "UserTweets": "_9v58axugmURcAmrOi7nxw",
             "UserByScreenName": "pLsOiyHJ1eFwPJlNmLp4Bg"
           }
         }
```

### Session files

| File | Account |
|------|---------|
| `sessions/session_1_anv97186.json` | anv97186 |
| `sessions/session_2_Anvtech_scraper.json` | Anvtech_scraper |
| `sessions/session_3_shubham7677881.json` | shubham7677881 |
| `sessions/session_4_AnvHet80564.json` | AnvHet80564 |
| `sessions/session_5_AnvShubham31692.json` | AnvShubham31692 |

### When to re-login

- Session cookies expire (usually 30+ days)
- `HTTP 403` errors on all sessions → `python login_all.py --force`
- X changes query IDs (re-login captures new ones automatically)

---

## 4. Multi-Account Session Management

### SessionPool (`core/session_pool.py`)

The pool manages 5 `SessionState` objects, each representing one authenticated X account.

#### SessionState fields

| Field | Type | Purpose |
|-------|------|---------|
| `name` | str | Session identifier (e.g., `session_1_anv97186`) |
| `bearer` | str | Bearer token for Authorization header |
| `csrf` | str | x-csrf-token (ct0 cookie value) |
| `auth_token` | str | auth_token cookie |
| `cookies` | dict | All cookies from the login session |
| `query_ids` | dict | GraphQL operation → queryId mapping |
| `proxy` | str\|None | Paired proxy URL |
| `rate_remaining` | int | Requests left in current 15-min window |
| `rate_reset_at` | float | Unix timestamp when rate window resets |
| `is_paused` | bool | Whether session is temporarily paused |
| `pause_until` | float | Unix timestamp when session resumes |
| `total_requests` | int | Lifetime request count |
| `total_errors` | int | Lifetime error count |
| `health_score()` | float | Composite score: rate_remaining − recency penalty − error penalty |

#### Session selection algorithm

```python
async def get_session(preferred_name=None):
    # 1. Filter to available sessions (not paused, or pause expired)
    available = [s for s in sessions if s.is_available()]
    
    # 2. If none available → return None immediately (don't block!)
    if not available:
        return None
    
    # 3. Try sticky/preferred session first
    if preferred_name:
        for s in available:
            if s.name == preferred_name:
                return s
    
    # 4. Sort by health_score (descending) → pick best
    available.sort(key=lambda s: s.health_score(), reverse=True)
    return available[0]
```

#### Health score formula

```
score = rate_remaining
      − 50      (if used in last 5 seconds)
      − error_rate × 100
```

This naturally avoids sessions that are nearly rate-limited or error-prone, and spreads load evenly.

#### Auto-pause triggers

| Trigger | Pause Duration | Why |
|---------|---------------|-----|
| HTTP 429 | `max(rate_reset_wait, 60s) + 5-15s jitter` | Rate limit hit |
| 5 consecutive empty responses | 120-300s | Possible soft-block |
| Error rate > 50% (after 10+ requests) | 300-600s | Session may be compromised |

---

## 5. 3-Tier Priority Scheduling

### How tiers work

All 42 target accounts are classified into 3 priority tiers **by role**. Each tier runs as an **independent asyncio task** with its own polling interval.

| Tier | Role | Interval | Why |
|------|------|----------|-----|
| **TIER 1 — HIGH** | Government decision-makers | 10-15s | A single tweet from POTUS or the Secretary of State can move markets, shift policy, or trigger international response. Must be captured within seconds. |
| **TIER 2 — MEDIUM** | Major news wires & finance | 20-30s | Reuters / BBC / Bloomberg report on TIER 1 actors; banks like JPMorgan signal market direction. Important but 20-30s delay is acceptable. |
| **TIER 3 — LOW** | Support / regional / advisory | 45-60s | Government sub-departments, ambassadors, advisors, regional sources. Valuable for context but rarely time-critical. |

```
                    ┌──────────────────────────────────────────┐
                    │  TIER 1 — HIGH (Government Leaders)       │
                    │  Interval: 10-15 seconds                  │
                    │  13 accounts                              │
                    │                                           │
                    │  POTUS          VP          realDonaldTrump│
                    │  SecRubio       PeteHegseth AGPamBondi     │
                    │  SecScottBessent howardlutnick SecWar      │
                    │  DNIGabbard     TulsiGabbard              │
                    │  CIADirector    DCIARatcliffe             │
                    └──────────────────────────────────────────┘
                                    │
                    ┌──────────────────────────────────────────┐
                    │  TIER 2 — MEDIUM (News & Finance)         │
                    │  Interval: 20-30 seconds                  │
                    │  16 accounts                              │
                    │                                           │
                    │  Reuters       BBCWorld     BBCNews       │
                    │  BBCBreaking   Channel4News ABC           │
                    │  ReutersPolitics ReutersAsia              │
                    │  bpolitics     business     markets       │
                    │  economics     jpmorgan     GoldmanSachs  │
                    │  BlackRock     BankofAmerica              │
                    └──────────────────────────────────────────┘
                                    │
                    ┌──────────────────────────────────────────┐
                    │  TIER 3 — LOW (Support & Regional)        │
                    │  Interval: 45-60 seconds                  │
                    │  13 accounts                              │
                    │                                           │
                    │  DeptofWar     CommerceGov  USAmbIndia    │
                    │  SergioGor     AshwiniVaishnaw            │
                    │  mkratsios47   WHOSTP47     jacobhelberg  │
                    │  SteveDaines   REDBOXINDIA  ZeeBusiness   │
                    │  moneycontrolcom csresearch               │
                    └──────────────────────────────────────────┘
```

### Tier assignment (from `.env`)

Tiers are configured in `.env` as comma-separated lists:

```env
# TIER 1: Government Leaders — heads of state, cabinet, intelligence chiefs
TIER_1_HIGH=POTUS,VP,realDonaldTrump,SecRubio,PeteHegseth,AGPamBondi,SecScottBessent,DNIGabbard,TulsiGabbard,CIADirector,DCIARatcliffe,SecWar,howardlutnick

# TIER 2: News & Finance — wire services, networks, banks
TIER_2_MEDIUM=Reuters,BBCWorld,BBCNews,BBCBreaking,Channel4News,ABC,ReutersPolitics,ReutersAsia,bpolitics,business,markets,economics,jpmorgan,GoldmanSachs,BlackRock,BankofAmerica

# TIER 3: Everything NOT listed above → auto-assigned LOW
# DeptofWar, CommerceGov, USAmbIndia, SergioGor, AshwiniVaishnaw,
# mkratsios47, WHOSTP47, jacobhelberg, SteveDaines, REDBOXINDIA,
# ZeeBusiness, moneycontrolcom, csresearch

TIER_1_INTERVAL=10,15
TIER_2_INTERVAL=20,30
TIER_3_INTERVAL=45,60
```

Any account NOT in TIER_1 or TIER_2 automatically falls to TIER_3.

### Classification logic (`core/scheduler.py`)

```python
def classify_tier(account: str) -> int:
    if account in TIER_1_ACCOUNTS: return 1    # HIGH
    if account in TIER_2_ACCOUNTS: return 2    # MEDIUM
    return 3                                    # LOW
```

### Tier runner loop (`main_async.py`)

Each tier runs this cycle independently:

```
1. Check if all sessions are paused
   → If yes: wait for earliest resume (cancellable by Ctrl+C)
   
2. Shuffle accounts (randomize order each cycle)

3. Create async tasks for all accounts in this tier
   → Each task calls process_account() which:
      a. Get since_id from Redis
      b. Fetch tweets via AsyncFetcher
      c. Filter new tweets (since_id comparison)
      d. Mark new tweets in Redis + SQLite
      e. Save to JSON file

4. Wait for all tasks to complete (timeout = 3× interval_max)

5. If any new tweets found → regenerate dashboard HTML

6. Sleep for interval_min to interval_max seconds
   → 10% chance of extra 3-8s jitter (anti-pattern detection)

7. Repeat from step 1
```

---

## 6. GraphQL API (X Internal Endpoints)

### Endpoint 1: UserByScreenName (resolve @handle → user ID)

```
GET https://x.com/i/api/graphql/<queryId>/UserByScreenName
    ?variables={"screen_name":"BBCWorld","withSafetyModeUserFields":true}
    &features={...user_features...}

Response → data.user.result.rest_id = "123456789"
```

- **queryId**: `pLsOiyHJ1eFwPJlNmLp4Bg` (changes with X deploys)
- Results are **cached in memory** — each handle is resolved only once per run
- On 429: switches to another session and retries
- On error: returns None (account skipped for this cycle)

### Endpoint 2: UserTweets (fetch tweets)

```
GET https://x.com/i/api/graphql/<queryId>/UserTweets
    ?variables={"userId":"123456789","count":5,...}
    &features={...30+ feature flags...}
```

- **queryId**: `_9v58axugmURcAmrOi7nxw` (auto-discovered during login)
- **count=5**: Small payload per request — fast, less suspicious
- **Pagination**: cursor-bottom value → pass as `cursor` in next request
- **Since-ID filtering**: Stop paginating when we hit a tweet ID ≤ last seen

### Required headers (built from SessionState)

```http
Authorization: Bearer AAAAAAAAAAAAAAAAAAAAANRILgA...
x-csrf-token: <ct0 cookie value>
x-twitter-auth-type: OAuth2Session
x-twitter-client-language: en
x-twitter-active-user: yes
Content-Type: application/json
Cookie: auth_token=...; ct0=...; guest_id=...
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...
Referer: https://x.com/
Origin: https://x.com
```

### Response parsing (`_parse_timeline`)

```
GraphQL JSON → data.user.result.timeline_v2.timeline.instructions
  → TimelineAddEntries → entries[]
    → tweet entries: entryId starts with "tweet-"
      → content.itemContent.tweet_results.result.legacy
        → full_text, created_at, id_str, entities
    → cursor entries: entryId starts with "cursor-bottom"
      → content.value = next page cursor
```

### Query ID auto-discovery

Query IDs change with every X frontend deployment. The scraper handles this:

1. **During login**: Network requests are intercepted → GraphQL URLs extracted → queryIds parsed
2. **Fallback**: JS bundles from `abs.twimg.com` are scanned with regex:  
   `queryId:"([^"]+)","operationName":"UserTweets"`
3. **Stored in**: `session_N.json → query_ids` dict

---

## 7. Async Fetcher & Request Pipeline

### AsyncFetcher (`scrapers/async_fetcher.py`)

The fetcher is the core HTTP engine. It uses `aiohttp` with a **DummyCookieJar**.

#### Why DummyCookieJar?

aiohttp's default cookie jar intercepts `Set-Cookie` headers from responses and automatically sends them on subsequent requests. This **corrupts our auth cookies** because:

- We manually manage cookies via the `Cookie:` header (from session files)
- aiohttp would merge/overwrite them with whatever X sends back
- Result: 403 errors on the 2nd+ request

`DummyCookieJar` disables all automatic cookie handling. We're in full control.

#### Request flow for one account

```
process_account("BBCWorld")
│
├── 1. rstore.get_last_tweet_id("BBCWorld") → "1893456789"
│
├── 2. fetcher.resolve_user_id("BBCWorld")
│      └── GET /UserByScreenName → userId="123456"
│          (cached after first call)
│
├── 3. fetcher.fetch_latest("BBCWorld", since_id="1893456789")
│      │
│      ├── pool.get_session() → pick healthiest session
│      │
│      ├── _fetch_page(session, userId, cursor=None)
│      │   └── GET /UserTweets?variables={userId, count=5}
│      │       ├── 200 → parse tweets + cursor
│      │       ├── 429 → report_rate_limit() → retry with another session
│      │       ├── 403 → report_error() → session expired warning
│      │       └── 5xx → wait 5-15s → retry
│      │
│      ├── For each tweet:
│      │   ├── Check if tweet_id > since_id (skip old ones)
│      │   ├── clean_text() → decode HTML entities, normalize Unicode
│      │   └── utc_twitter_to_ist() → convert "Mon Feb 24 08:08:46 +0000 2026"
│      │
│      └── Return list of new tweet dicts
│
├── 4. rstore.set_last_tweet_id("BBCWorld", <highest_id>)
│
├── 5. rstore.mark_seen_bulk([(url, account), ...])
│      + mark_url_scraped(sqlite_conn, url, account)
│
└── 6. Save to output/BBCWorld_tweets.json
       (merge new tweets with existing, newest first)
```

---

## 8. Redis — Dedup, Since-ID & Session Affinity

### Connection

```
redis://192.168.102.233:6379/0
```

### Key schema

| Key Pattern | Type | TTL | Purpose |
|-------------|------|-----|---------|
| `tweet:seen:<url>` | STRING "1" | 30 days | Dedup — has this tweet URL been scraped? |
| `account:last_tweet_id:<handle>` | STRING | None | Highest tweet ID seen for this account |
| `account:last_checked:<handle>` | STRING (unix timestamp) | None | When was this account last polled? |
| `account:session_map:<handle>` | STRING (session name) | None | Sticky session affinity |
| `stats:fetches:<session>:<date>` | COUNTER | 48 hours | Per-session daily fetch count |
| `stats:blocks:<session>` | LIST (last 100) | 7 days | Block event log per session |

### Operations

#### Dedup (`is_seen` / `mark_seen_bulk`)

```python
# Check (O(1)):
def is_seen(url, account):
    return self._r.exists(f"tweet:seen:{url}")

# Mark bulk (pipeline, O(N)):
def mark_seen_bulk(items):
    pipe = self._r.pipeline()
    for url, account in items:
        pipe.set(f"tweet:seen:{url}", "1", ex=30*86400)  # 30-day TTL
    pipe.execute()
```

#### Since-ID tracking

```python
# Get last seen tweet ID:
def get_last_tweet_id(account):
    return self._r.get(f"account:last_tweet_id:{account}")
    # Returns: "1893456789" or None

# Update (only if newer):
def set_last_tweet_id(account, tweet_id):
    current = self._r.get(f"account:last_tweet_id:{account}")
    if current is None or int(tweet_id) > int(current):
        self._r.set(f"account:last_tweet_id:{account}", tweet_id)
```

This ensures we only fetch tweets **newer than the last one we saw**, making subsequent polls very fast (usually 0-2 new tweets per cycle).

#### Session affinity

```python
# Pin an account to a specific session:
rstore.set_sticky_session("BBCWorld", "session_1_anv97186")

# Look up:
preferred = rstore.get_sticky_session("BBCWorld")
session = await pool.get_session(preferred_name=preferred)
```

---

## 9. SQLite — Backup Dedup & Dashboard Source

### Database: `scraper.db`

```sql
CREATE TABLE scraped_tweets (
    tweet_url   TEXT PRIMARY KEY,
    account     TEXT,
    scraped_at  TEXT    -- UTC ISO timestamp
);
-- WAL mode enabled for concurrent reads
```

### Why both Redis AND SQLite?

| | Redis | SQLite |
|-|-------|--------|
| Speed | O(1) in-memory | Fast but disk-based |
| Persistence | Configurable (AOF/RDB) | Always persistent |
| Concurrent access | Native | WAL mode needed |
| Dashboard reads | Not directly | Yes — `generate_summary.py` reads it |
| Recovery | May lose data on restart | Always safe |

Redis is the **hot-path dedup** (every request). SQLite is the **durable backup** and the source for the HTML dashboard's tweet counts.

---

## 10. Proxy Rotation & Health Tracking

### Current proxies (5 active)

| # | Proxy | Paired Session |
|---|-------|---------------|
| 1 | `http://104.238.30.86:63900` | session_1_anv97186 |
| 2 | `http://72.56.59.62:63133` | session_2_Anvtech_scraper |
| 3 | `http://104.238.30.58:63744` | session_3_shubham7677881 |
| 4 | `http://104.238.30.38:59741` | session_4_AnvHet80564 |
| 5 | `http://72.56.50.17:59787` | session_5_AnvShubham31692 |

### Pairing logic

Proxies are assigned in round-robin during `load_from_directory()`:

```python
proxy = proxy_list[idx % len(proxy_list)] if proxy_list else None
```

Session 1 always gets Proxy 1, Session 2 gets Proxy 2, etc. This keeps each session's IP stable (important for X's fingerprinting).

### How proxy is used

The aiohttp request passes the proxy directly:

```python
proxy = session.proxy if session.proxy else None
async with self._http.get(url, headers=session.headers(), proxy=proxy) as resp:
    ...
```

### Proxy failure handling

- If a proxy returns 403: the error is logged and reported to the session pool
- If a session accumulates too many errors (>50% error rate after 10+ requests): it gets auto-paused for 5-10 minutes
- The system does NOT fail over to direct connections — each session stays with its paired proxy

### Checking proxy health

```bash
python check_proxies.py
```

This tests each proxy against `httpbin.org` and `x.com`.

---

## 11. Rate Limit Handling

### X's rate limit structure

- Each authenticated session gets **~50 requests per 15-minute window** for UserTweets
- Headers on every response:
  - `x-rate-limit-remaining`: requests left
  - `x-rate-limit-reset`: unix timestamp when window resets

### How the scraper handles it

```
1. BEFORE each request:
   _respect_rate_limit(session)
   → If session.rate_remaining ≤ 2:
     → Calculate wait time from rate_reset_at
     → Log: "[rate] Session nearly exhausted (2 left) — sleeping Ns"
     → Sleep until window resets

2. AFTER each response:
   session.update_rate_headers(resp.headers)
   → Update rate_remaining and rate_reset_at

3. ON HTTP 429:
   → Parse x-rate-limit-reset header
   → report_rate_limit(session, wait_seconds)
   → Session gets PAUSED for wait + 5-15s jitter
   → Request retries with a different session

4. WHEN ALL sessions are paused:
   → tier_runner detects pool.soonest_resume() > 0
   → Waits for earliest resume (cancellable via Ctrl+C)
   → Resumes automatically when a session's pause expires
```

### Typical timeline

```
00:00 - 03:00   All 5 sessions active, fetching at full speed
03:00 - 05:00   Sessions 3,4,5 hit rate limits, auto-pause ~600-700s
05:00 - 15:00   Only sessions 1,2 active (slower throughput)
15:00           Rate windows reset, all sessions resume
```

---

## 12. Dashboard (HTML)

### Generation

```bash
python -m dashboard.generate_summary
# or auto-generated after each scrape cycle with new tweets
```

### Features

| Feature | Description |
|---------|-------------|
| **Search** | Real-time text search across all accounts |
| **Time filters** | Last 1h, 6h, 24h, 7d, or All |
| **Sort** | By newest, oldest, most tweets, alphabetical |
| **Tier badges** | HIGH (red), MEDIUM (orange), LOW (gray) |
| **Relative time** | "2 minutes ago", "1 hour ago", etc. |
| **IST clock** | Live clock in header |
| **Theme toggle** | Dark / Light mode (persisted in localStorage) |
| **Auto-refresh** | Reloads every 30 seconds |
| **Pagination** | 50 accounts per page |
| **Self-contained** | Single HTML file, no external dependencies |

### Auto-refresh integration

After each tier cycle that finds new tweets, `main_async.py` calls:

```python
def _refresh_dashboard():
    from dashboard.generate_summary import generate_summary
    generate_summary()
```

---

## 13. Output Format

### JSON (`output/<account>_tweets.json`)

```json
{
  "account": "BBCWorld",
  "updated_at": "27-Feb-2026 05:44:32 PM IST",
  "total_tweets": 347,
  "date_range": "27-Feb-2026 → 01-Jan-2024",
  "tweets": [
    {
      "text": "Breaking: Parliament votes to...",
      "date": "27-Feb-2026",
      "time": "05:30:12 PM IST",
      "displayTime": "Feb 27",
      "tweetUrl": "https://x.com/BBCWorld/status/1893456789",
      "scraped_at": "27-Feb-2026 05:44:30 PM IST",
      "tweet_id": "1893456789"
    }
  ]
}
```

### Key behaviours

- **Merge on save**: New tweets are prepended to existing file (newest first)
- **No duplicates**: Redis + SQLite dedup ensures no tweet appears twice
- **Date range**: Auto-calculated from oldest to newest tweet in file
- **IST timestamps**: All times converted from UTC to India Standard Time

---

## 14. Configuration Reference (.env)

### Multi-Account Credentials

```env
# Account 1
X_ACCOUNT_1_USERNAME=anv97186
X_ACCOUNT_1_PASSWORD=your_password
X_ACCOUNT_1_EMAIL=email@example.com

# Account 2
X_ACCOUNT_2_USERNAME=Anvtech_scraper
X_ACCOUNT_2_PASSWORD=your_password
X_ACCOUNT_2_EMAIL=email@example.com

# ... up to Account 5
```

### Target accounts

```env
ACCOUNTS=POTUS,VP,realDonaldTrump,SecRubio,PeteHegseth,...(42 total)
```

### Tier configuration

```env
# TIER 1: Government Leaders (13 accounts)
TIER_1_HIGH=POTUS,VP,realDonaldTrump,SecRubio,PeteHegseth,AGPamBondi,SecScottBessent,DNIGabbard,TulsiGabbard,CIADirector,DCIARatcliffe,SecWar,howardlutnick

# TIER 2: News & Finance (16 accounts)
TIER_2_MEDIUM=Reuters,BBCWorld,BBCNews,BBCBreaking,Channel4News,ABC,ReutersPolitics,ReutersAsia,bpolitics,business,markets,economics,jpmorgan,GoldmanSachs,BlackRock,BankofAmerica

# TIER 3: auto-assigned (13 accounts — everything not in TIER 1/2)
TIER_1_INTERVAL=10,15
TIER_2_INTERVAL=20,30
TIER_3_INTERVAL=45,60
```

### Proxies

```env
PROXY_ENABLED=true
PROXIES=http://104.238.30.86:63900,http://72.56.59.62:63133,...
```

### Redis

```env
REDIS_URL=redis://192.168.102.233:6379/0
```

### Async settings

| Key | Default | Description |
|-----|---------|-------------|
| `ASYNC_MAX_CONCURRENCY` | `5` | Max parallel workers (semaphore) |
| `ASYNC_TWEET_COUNT` | `5` | Tweets per API request |
| `ASYNC_MAX_POLL_PAGES` | `1` | Pages per account per cycle (1 for real-time) |

### Logging

```env
LOG_LEVEL=INFO
```

Log files: `logs/X_log_YYYY-MM-DD.log` (date-based, rotated daily)

---

## 15. File Map

```
X-Scraper/
├── .env                           ← ALL configuration (accounts, tiers, proxies, Redis)
├── main_async.py                  ← MAIN entry point (async tier scheduler)
├── main.py                        ← Legacy sync entry point
├── login_all.py                   ← CLI tool to log in all 5 accounts
├── check_proxies.py               ← Proxy health checker
├── accounts.csv                   ← Fallback account list (if ACCOUNTS env not set)
├── requirements.txt               ← Python dependencies
│
├── config/
│   ├── settings.py                ← Centralised Config class, ROOT_DIR, env helpers
│   └── accounts_auth.py           ← Parse X_ACCOUNT_N_* from .env
│
├── core/
│   ├── session_pool.py            ← SessionPool + SessionState (health, rotation)
│   └── scheduler.py               ← Tier definitions, classify_tier(), group_by_tier()
│
├── scrapers/
│   ├── async_fetcher.py           ← AsyncFetcher (aiohttp + DummyCookieJar)
│   ├── auth_scraper.py            ← Sync GraphQL scraper + Playwright login flow
│   └── dom_scraper.py             ← Guest DOM mode (Playwright browser)
│
├── db/
│   ├── redis_store.py             ← Redis dedup + since-ID + session affinity + stats
│   └── sqlite_store.py            ← SQLite dedup (init_db, mark_url_scraped)
│
├── utils/
│   ├── logger.py                  ← Date-based logging (X_log_YYYY-MM-DD.log)
│   ├── output.py                  ← JSON/CSV save/load helpers
│   └── text.py                    ← clean_text(), UTC→IST conversion
│
├── dashboard/
│   ├── generate_summary.py        ← HTML dashboard generator
│   └── summary.html               ← Generated dashboard (auto-refresh)
│
├── sessions/                      ← Auth session files (one per account)
│   ├── session_1_anv97186.json
│   ├── session_2_Anvtech_scraper.json
│   ├── session_3_shubham7677881.json
│   ├── session_4_AnvHet80564.json
│   └── session_5_AnvShubham31692.json
│
├── output/                        ← Per-account tweet JSON/CSV files
│   ├── BBCWorld_tweets.json
│   ├── POTUS_tweets.json
│   └── ... (42 accounts)
│
├── logs/                          ← Runtime logs
│   └── X_log_2026-02-27.log
│
├── docs/                          ← Documentation
│   ├── X_Scraper_Complete_Guide.md  ← THIS FILE
│   ├── architecture.md
│   ├── configuration.md
│   ├── api_internals.md
│   └── README.md
│
└── scraper.db                     ← SQLite dedup database
```

---

## 16. Troubleshooting & Known Issues

### Error: `'SessionPool' object has no attribute 'total_requests'`

**Status**: FIXED  
**Root cause**: `session_pool.py:report_error()` used `self.total_requests` instead of `session.total_requests`  
**Fix**: Changed to `session.total_requests`

### Error: Empty fetch error messages (`@Reuters fetch error:`)

**Status**: FIXED  
**Root cause**: Some exceptions have empty `str()` (e.g., `TimeoutError`)  
**Fix**: Changed to log `type(e).__name__: {e}` so the exception class always shows

### Error: `403 Forbidden` from proxy

**Symptom**: `ClientHttpProxyError: 403, message='Forbidden', url='http://72.56.59.62:63133'`  
**Cause**: X intermittently blocks proxy IPs. Not permanent — the proxy works again later.  
**Action**: No action needed. The session pool rotates to another session. If persistent, remove the proxy from `.env`.

### Error: `TimeoutError` on `UserByScreenName`

**Symptom**: `UserByScreenName(@POTUS) error: TimeoutError`  
**Cause**: Network timeout (20s default). Intermittent.  
**Action**: Auto-retried next cycle. Increase `ASYNC_HTTP_TIMEOUT` if frequent.

### Rate limit exhaustion after ~3 minutes

**Symptom**: All sessions paused, sleeping 600-700s  
**Cause**: 5 sessions × ~50 requests each = ~250 requests. With 42 accounts across 3 tiers, rate limits are hit in 3-5 minutes.  
**Expected behaviour**: Sessions auto-resume when windows reset (15 min). This is normal.

### Login fails / hangs on username step

**Cause**: Using Playwright's bundled Chromium (fingerprinted by X)  
**Fix**: Ensure `channel="chrome"` is set in Playwright launch options. Must have real Google Chrome installed.

### Login fails with "unusual activity" challenge

**Cause**: X detected suspicious login (new IP, too many logins)  
**Fix**: The login flow handles this automatically by typing the email when the verification field appears. If it still fails, wait 1-2 hours and retry.

---

## 17. Operational Runbook

### First-time setup

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Install Playwright browsers (for login only)
playwright install chrome

# 3. Configure .env (accounts, proxies, tiers, Redis URL)

# 4. Start Redis server (must be running before scraping)

# 5. Log in all accounts
python login_all.py
# → Creates session files in sessions/

# 6. Start scraping
python main_async.py
```

### Daily operations

```bash
# Start scraper (runs forever, Ctrl+C to stop)
python main_async.py

# Single pass (scrape once then exit)
python main_async.py --once

# Regenerate dashboard manually
python -m dashboard.generate_summary

# Check proxy health
python check_proxies.py
```

### Re-login (when sessions expire)

```bash
# Re-login all accounts
python login_all.py --force

# Re-login specific account
python login_all.py --index 3

# List accounts without logging in
python login_all.py --list
```

### Monitoring

- **Logs**: `logs/X_log_YYYY-MM-DD.log`  
- **Dashboard**: `dashboard/summary.html` (open in browser)
- **Redis keys**: `redis-cli -h 192.168.102.233 keys "account:*"`  
- **Session status**: Logged at INFO level every cycle

### Graceful shutdown

- **First Ctrl+C**: Cancels all tasks, waits for completion, saves state
- **Second Ctrl+C**: Force exit immediately

---

## End-to-End Flow Summary

```
1. STARTUP
   main_async.py loads .env → reads ACCOUNTS (42 handles)
   → group_by_tier() splits into 3 tier buckets
   → SessionPool loads 5 session files + pairs 5 proxies
   → RedisStore connects to Redis
   → SQLite init_db() creates/opens scraper.db
   → AsyncFetcher opens aiohttp session (DummyCookieJar)

2. SCHEDULING
   3 async tier_runner tasks launch:
     Tier 1 (HIGH):   polls 13 accounts every 10-15s
     Tier 2 (MEDIUM): polls 16 accounts every 20-30s
     Tier 3 (LOW):    polls 13 accounts every 45-60s

3. PER-ACCOUNT FETCH
   process_account("BBCWorld"):
     a. Redis: get since_id → "1893456789"
     b. AsyncFetcher: resolve @BBCWorld → userId (cached)
     c. AsyncFetcher: GET /UserTweets (count=5, via best session + proxy)
     d. Parse tweets, filter by since_id, clean text, convert IST
     e. Redis: mark_seen_bulk() + set_last_tweet_id()
     f. SQLite: mark_url_scraped()
     g. Save output/BBCWorld_tweets.json

4. RATE LIMIT CYCLE
   After ~250 requests (3-5 minutes):
     → Sessions hit rate limits → auto-pause 600-700s
     → tier_runner waits for soonest_resume()
     → Sessions auto-unpause when 15-min window resets
     → Cycle continues

5. DASHBOARD
   After each cycle with new tweets:
     → generate_summary() regenerates summary.html
     → Auto-refreshes in browser every 30s

6. SHUTDOWN (Ctrl+C)
   → stop_event.set() → all tier_runners break
   → Tasks cancelled → aiohttp session closed
   → Redis + SQLite connections closed
```
