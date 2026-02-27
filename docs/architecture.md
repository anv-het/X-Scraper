# Architecture & Data Flow

## Folder Structure

```
X-Scraper/
├── .env                      ← All config (mode, credentials, delays, proxies)
├── .gitignore
├── accounts.csv              ← List of X handles to scrape
├── main.py                   ← Sync entry point (Guest DOM + Auth API)
├── main_async.py             ← Async entry point (Redis + session pool + tiers)
├── requirements.txt          ← Python dependencies
├── README.md
│
├── config/
│   ├── __init__.py
│   └── settings.py           ← Centralised Config class, env helpers, ROOT_DIR
│
├── scrapers/
│   ├── __init__.py
│   ├── dom_scraper.py        ← Playwright DOM scraper (Guest mode)
│   ├── auth_scraper.py       ← Authenticated GraphQL API scraper
│   └── async_fetcher.py      ← Async aiohttp fetcher (DummyCookieJar)
│
├── core/
│   ├── __init__.py
│   ├── session_pool.py       ← Multi-session pool with health tracking
│   └── scheduler.py          ← Tier definitions & classification
│
├── db/
│   ├── __init__.py
│   ├── sqlite_store.py       ← SQLite dedup layer (init_db, mark_url_scraped)
│   └── redis_store.py        ← Redis since-ID & seen-URL store
│
├── utils/
│   ├── __init__.py
│   ├── logger.py             ← Logging setup (console + file + blocked.log)
│   ├── text.py               ← Text cleaning, UTC→IST conversion
│   └── output.py             ← JSON/CSV save, load, path helpers
│
├── dashboard/
│   ├── __init__.py
│   ├── generate_summary.py   ← Build self-contained HTML dashboard
│   └── summary.html          ← Generated dashboard (auto-refresh 30s)
│
├── sessions/
│   └── session.json          ← Saved auth cookies (Auth API mode)
│
├── output/                   ← Per-account JSON/CSV tweet files
│   ├── BBCWorld_tweets.json
│   └── ...
│
├── logs/                     ← Runtime logs
│   ├── X_log.log
│   └── blocked.log
│
├── docs/                     ← Documentation
│   ├── README.md
│   ├── architecture.md
│   ├── configuration.md
│   └── api_internals.md
│
├── scraper.db                ← SQLite DB (all scraped tweet URLs)
└── _old/                     ← Backup of pre-restructure files
```

---

## Module Dependency Map

### Sync mode (`main.py`)

```
main.py
  ├── imports → config.settings     (CFG, ROOT_DIR, ACCOUNTS_CSV, DB_PATH, IST)
  ├── imports → utils.logger        (setup_logging, get_logger, log_block)
  ├── imports → utils.output        (output_path, load_existing_tweets, save_tweets)
  ├── imports → db.sqlite_store     (init_db, get_scraped_urls)
  ├── reads   → accounts.csv
  │
  ├── [GUEST DOM mode]
  │     └── imports → scrapers.dom_scraper
  │           ├── create_browser_context()
  │           ├── navigate_to_profile()
  │           ├── scrape_account()
  │           └── detect_block()
  │
  └── [AUTH API mode]
        └── imports → scrapers.auth_scraper
              ├── ensure_session()
              ├── scrape_account_api()
              └── RateLimitError
```

### Async mode (`main_async.py`)

```
main_async.py
  ├── imports → config.settings     (ROOT_DIR, ACCOUNTS_CSV, IST, env helpers)
  ├── imports → utils.logger        (setup_logging, get_logger)
  ├── imports → utils.output        (output_path, load_existing_tweets, save_tweets)
  ├── imports → core.session_pool   (SessionPool)
  ├── imports → core.scheduler      (classify_tier, group_by_tier, TIER_*)
  ├── imports → db.redis_store      (RedisStore)
  ├── imports → db.sqlite_store     (init_db, mark_url_scraped, get_scraped_urls)
  │
  └── imports → scrapers.async_fetcher  (AsyncFetcher)
        └── uses aiohttp with DummyCookieJar (prevents 403 auth corruption)
```

---

## Full Execution Flow — Guest DOM Mode

```
python main.py
     │
     ▼
main.py: load .env → build Config → load accounts.csv
     │
     ▼
init_db() → open/create scraper.db (SQLite WAL mode)
     │
     ▼
create_browser_context()
  → pw.chromium.launch(headless=True/False)
  → new_context(viewport, user_agent, locale, timezone)
  → add_init_script("navigator.webdriver = undefined")  ← stealth patch
  → new_page()
     │
     ▼
 ┌── FOR each account in accounts.csv ──────────────────────────────┐
 │                                                                   │
 │  navigate_to_profile()                                            │
 │    → page.goto("https://x.com/<account>")                        │
 │    → dismiss_popups() / handle_login_wall()                      │
 │    → wait_for_selector('article[data-testid="tweet"]')           │
 │                                                                   │
 │  detect_block() → if blocked: log to blocked.log, skip           │
 │                                                                   │
 │  get_scraped_urls(conn, account) → load already-seen URLs         │
 │                                                                   │
 │  scrape_account() ──── scroll loop ──────────────────────────┐   │
 │    │                                                          │   │
 │    │  extract_tweets_from_page()                              │   │
 │    │    → page.evaluate(JS)                                   │   │
 │    │    → finds all article[data-testid="tweet"]              │   │
 │    │    → extracts: text, timestamp, tweetUrl, displayTime    │   │
 │    │                                                          │   │
 │    │  for each raw tweet:                                     │   │
 │    │    skip if URL already in scraped_urls set               │   │
 │    │    _format_tweet() → convert UTC → IST, clean text       │   │
 │    │    mark_url_scraped(conn, url, account) → INSERT DB      │   │
 │    │                                                          │   │
 │    │  on_batch() callback → save_tweets() → write JSON+CSV    │   │
 │    │    (incremental save — data safe even if crash)          │   │
 │    │                                                          │   │
 │    │  human_* helpers:                                        │   │
 │    │    random scroll (300–2000px), mouse jitter,             │   │
 │    │    read pause, hover on tweet, occasional scroll-up      │   │
 │    │                                                          │   │
 │    │  window.scrollBy(0, N) → load more tweets                │   │
 │    │                                                          │   │
 │    └── stop when MAX_CONSECUTIVE_EMPTY scrolls with no new   ─┘   │
 │                                                                   │
 │  save_tweets() → output/<account>_tweets.json + .csv              │
 └───────────────────────────────────────────────────────────────────┘
     │
     ▼
browser.close() → conn.close()
```

---

## Full Execution Flow — Auth API Mode

```
python main.py   (with USE_AUTH_API=true in .env)
     │
     ▼
ensure_session(cfg)
  → if session.json exists → load cookies (from sessions/)
  → else → Playwright login flow:
      page.goto("https://x.com/i/flow/login")
      type username → Enter → type password → Enter
      wait for home → extract cookies → save session.json
     │
     ▼
 ┌── FOR each account ───────────────────────────────────────────────┐
 │                                                                   │
 │  _resolve_user_id(handle, sess, cfg)                             │
 │    → GET https://x.com/<handle>  (with auth headers)             │
 │    → regex-extract numeric user_id from page HTML                │
 │    → cache result so it's only fetched once per account          │
 │                                                                   │
 │  scrape_account_api() ──── pagination loop ───────────────────┐  │
 │    │                                                          │  │
 │    │  _fetch_page(user_id, cursor, sess, cfg)                 │  │
 │    │    → POST to GraphQL UserTweets endpoint                 │  │
 │    │    → headers include auth_token + ct0 cookies            │  │
 │    │    → returns raw JSON with tweet list + next_cursor      │  │
 │    │                                                          │  │
 │    │  parse each tweet entry:                                 │  │
 │    │    extract full_text, created_at, id_str, entities       │  │
 │    │    _utc_twitter_to_ist() → IST date/time strings         │  │
 │    │    _clean_text() → decode HTML entities, strip Unicode   │  │
 │    │    skip if URL already scraped (dedup)                   │  │
 │    │                                                          │  │
 │    │  on_batch() → incremental save to JSON+CSV               │  │
 │    │                                                          │  │
 │    │  handle rate limits:                                     │  │
 │    │    200 → parse x-rate-limit-remaining header             │  │
 │    │    429 → read x-rate-limit-reset → sleep until reset     │  │
 │    │    > 1200s wait → raise RateLimitError → skip account    │  │
 │    │                                                          │  │
 │    └── stop when cursor is None or MAX_EMPTY_API_PAGES hit   ─┘  │
 │                                                                   │
 └───────────────────────────────────────────────────────────────────┘
```

---

## Deduplication Layer (`db/sqlite_store.py`)

```
scraper.db
└── table: scraped_tweets
      tweet_url   TEXT PRIMARY KEY   ← unique tweet URL
      account     TEXT               ← which account it came from
      scraped_at  TEXT               ← UTC ISO timestamp

Flow:
  1. On startup: get_scraped_urls(conn, account) → load known URLs into a Python set
  2. During scrape: check URL against in-memory set (fast O(1) lookup)
  3. On new tweet: mark_url_scraped() → INSERT OR IGNORE into DB + add to set
  4. Result: same tweet URL NEVER appears in output twice, even across restarts
```

### Redis Dedup (`db/redis_store.py`) — Async mode

```
Redis (192.168.102.233:6379/0)
├── xscrape:last_id:<account>       ← highest tweet ID seen (for since-ID queries)
├── xscrape:seen:<url_hash>         ← SET of seen URL hashes (concurrent-safe)
├── xscrape:sticky:<account>        ← preferred session index for this account
└── xscrape:last_checked:<account>  ← last poll timestamp
```

---

## Output File Format

### JSON (`<account>_tweets.json`)
```json
{
  "account": "BBCWorld",
  "updated_at": "25-Feb-2026 10:30:00 AM IST",
  "total_tweets": 347,
  "date_range": "25-Feb-2026 → 01-Jan-2024",
  "tweets": [ { "text": "...", "date": "...", "time": "...", ... } ]
}
```

### CSV (`<account>_tweets.csv`)
```
text,date,time,displayTime,tweetUrl,scraped_at
"Breaking: ...",25-Feb-2026,09:15:32 AM IST,Feb 25,https://x.com/...,25-Feb-2026 10:29:55 AM IST
```

---

## Human-Like Behaviour (Anti-Detection)

`scrapers/dom_scraper.py` has a full suite of randomised human simulation:

| Helper | What it does | Probability |
|--------|-------------|-------------|
| `human_delay()` | Random pause 0.3–3.5s between actions | Always |
| `human_mouse_jitter()` | Move mouse to random screen position | 40% per scroll |
| `human_read_pause()` | Longer pause 1–8s (simulates reading) | 60% per scroll |
| `human_scroll_up()` | Scroll back up slightly | 28% per scroll |
| `human_hover_tweet()` | Hover mouse over a random tweet | 55% per scroll |
| `human_distraction_pause()` | Very long pause 5–15s | 3% per scroll |
| `human_scroll_distance()` | Varies scroll distance 300–2000px | Always |

Plus: navigator.webdriver is patched to `undefined` on every page.
