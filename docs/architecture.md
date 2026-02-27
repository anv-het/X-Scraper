# Architecture & Data Flow

## Folder Structure

```
X-Scraper/
├── .env                  ← All config (mode, credentials, delays, proxies)
├── accounts.csv          ← List of X handles to scrape
├── main.py               ← Entry point & orchestrator
├── x_scraper.py          ← Playwright DOM scraper (Guest mode)
├── auth_scraper.py       ← Authenticated GraphQL API scraper
├── dedup.py              ← SQLite dedup layer
├── logger.py             ← Logging (console + file)
├── session.json          ← Saved auth session (Auth API mode)
├── scraper.db            ← SQLite DB — every scraped tweet URL
├── X_log.log             ← Full run log
├── blocked.log           ← Created only when X blocks/rate-limits
├── docs/                 ← This documentation
└── Output/
    ├── BBCWorld_tweets.json
    ├── BBCWorld_tweets.csv
    └── ...
```

---

## Module Dependency Map

```
main.py
  ├── reads → accounts.csv
  ├── reads → .env (via Config class)
  ├── uses  → logger.py        (setup_logging, get_logger, log_block)
  ├── uses  → dedup.py         (init_db, get_scraped_urls, mark_url_scraped)
  │
  ├── [GUEST DOM mode]
  │     └── uses → x_scraper.py
  │           ├── create_browser_context()  — launches Chrome via Playwright
  │           ├── navigate_to_profile()     — goes to x.com/<account>
  │           ├── scrape_account()          — scrolls + extracts tweets
  │           │     └── calls → extract_tweets_from_page()  (JS injected into browser)
  │           └── detect_block()            — detects rate limits / suspensions
  │
  └── [AUTH API mode]
        └── uses → auth_scraper.py
              ├── ensure_session()          — login or load session.json
              ├── _resolve_user_id()        — GET user ID from handle
              ├── _fetch_page()             — POST GraphQL UserTweets
              └── scrape_account_api()      — paginate all pages → tweet list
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
 │  save_tweets() → Output/<account>_tweets.json + .csv              │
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
  → if session.json exists → load cookies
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

## Deduplication Layer (`dedup.py`)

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

`x_scraper.py` has a full suite of randomised human simulation:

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
