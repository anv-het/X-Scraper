# Configuration Reference (.env)

All settings live in the `.env` file in the project root. Restart the scraper after any change.

---

## Scrape Mode

| Key | Default | Description |
|-----|---------|-------------|
| `USE_AUTH_API` | `false` | `false` = Guest DOM mode (Playwright browser, ~2 days history). `true` = Auth API mode (direct GraphQL, full history, no browser per run). |

---

## Authentication (Auth API mode only)

| Key | Default | Description |
|-----|---------|-------------|
| `X_USERNAME` | _(empty)_ | Your X login username / email |
| `X_PASSWORD` | _(empty)_ | Your X login password |
| `X_EMAIL` | _(empty)_ | Email used on X account (needed if X shows "unusual activity" challenge during login) |
| `SESSION_FILE` | `sessions/session.json` | Where to save/load the auth session (relative to project root). Once saved, login is skipped on future runs. |
| `X_TEST_ACCOUNT` | `BBCWorld` | Account visited after login to capture the UserTweets GraphQL query ID |
| `SCRAPE_FROM_YEAR` | `0` | Only keep tweets from this year onwards. `0` = fetch all available history. |

---

## Output

| Key | Default | Description |
|-----|---------|-------------|
| `OUTPUT_DIR` | `output` | Folder where per-account files are saved (relative to project root) |
| `SAVE_JSON` | `true` | Save each account's tweets as `<account>_tweets.json` |
| `SAVE_CSV` | `true` | Also save as `<account>_tweets.csv` |

---

## Browser (Guest DOM mode)

| Key | Default | Description |
|-----|---------|-------------|
| `HEADLESS` | `true` | Run Chrome without a visible window. Set `false` to watch the browser. |
| `VIEWPORT_WIDTH` | `1920` | Browser window width in pixels |
| `VIEWPORT_HEIGHT` | `1080` | Browser window height in pixels |
| `USER_AGENT` | Chrome 124 UA | Browser User-Agent header |
| `BROWSER_LOCALE` | `en-US` | Browser locale |
| `BROWSER_TIMEZONE` | `America/New_York` | Browser timezone |

---

## Continuous Mode

| Key | Default | Description |
|-----|---------|-------------|
| `CONTINUOUS` | `false` | `false` = scrape all accounts once then exit. `true` = keep repeating all accounts in a loop forever. |
| `POLL_INTERVAL` | `60` | Seconds to wait between full scrape cycles in continuous mode |

---

## Scrolling (Guest DOM mode)

| Key | Default | Description |
|-----|---------|-------------|
| `SCROLL_PAUSE_MIN` | `1.5` | Min seconds to pause after each scroll |
| `SCROLL_PAUSE_MAX` | `4.0` | Max seconds to pause after each scroll |
| `MAX_CONSECUTIVE_EMPTY` | `15` | Stop scrolling after this many scrolls in a row with zero new tweets (end of timeline) |

---

## Rate Limiting & Pacing

| Key | Default | Description |
|-----|---------|-------------|
| `ACCOUNT_DELAY_MIN` | `8.0` | Min seconds to wait between accounts (Auth API mode) |
| `ACCOUNT_DELAY_MAX` | `20.0` | Max seconds to wait between accounts (Auth API mode) |
| `RATE_LIMIT_COOLDOWN` | `300` | Seconds to pause the whole run when X returns a persistent 429 through all retries |
| `MAX_EMPTY_API_PAGES` | `3` | Auth API: stop paginating after this many consecutive pages with 0 new tweets |

---

## Human-Like Behaviour (Guest DOM mode)

These settings control how realistic the browser acts to avoid bot detection.

| Key | Default | Description |
|-----|---------|-------------|
| `HUMAN_MODE` | `true` | Enable all human-like behaviour. Set `false` to scrape as fast as possible. |
| `HUMAN_DELAY_MIN` | `0.3` | Min random pause injected between actions (seconds) |
| `HUMAN_DELAY_MAX` | `3.5` | Max random pause injected between actions (seconds) |
| `MOUSE_MOVE_CHANCE` | `0.4` | Probability (0–1) of randomly moving the mouse on each scroll |
| `READ_PAUSE_CHANCE` | `0.6` | Probability of a longer "reading" pause on each scroll |
| `READ_PAUSE_MIN` | `1.0` | Min length of a reading pause (seconds) |
| `READ_PAUSE_MAX` | `8.0` | Max length of a reading pause (seconds) |
| `SCROLL_UP_CHANCE` | `0.28` | Probability of briefly scrolling back up (like re-reading) |
| `HOVER_CHANCE` | `0.55` | Probability of hovering the mouse over a random tweet |
| `HOVER_DURATION_MIN` | `0.5` | Min time to hold hover (seconds) |
| `HOVER_DURATION_MAX` | `2.0` | Max time to hold hover (seconds) |
| `DISTRACTION_CHANCE` | `0.03` | Probability of a long "distraction" pause (user looked away) |
| `DISTRACTION_PAUSE_MIN` | `5.0` | Min distraction pause (seconds) |
| `DISTRACTION_PAUSE_MAX` | `15.0` | Max distraction pause (seconds) |

---

## Proxy

| Key | Default | Description |
|-----|---------|-------------|
| `PROXY_ENABLED` | `false` | Enable proxy rotation |
| `PROXIES` | _(list)_ | Comma-separated proxy URLs. Example: `http://1.2.3.4:8080,http://5.6.7.8:3128` |

When enabled, a random proxy is picked per account. If a proxy fails, the scraper falls back to the next proxy in the list — and finally to a direct connection.

---

## Limits & Timeouts

| Key | Default | Description |
|-----|---------|-------------|
| `MAX_TWEETS` | `0` | Max tweets to collect per account per run. `0` = no limit. |
| `PAGE_LOAD_TIMEOUT` | `60` | Seconds to wait for a profile page to load before giving up |
| `DEFAULT_TIMEOUT` | `30` | Playwright default selector wait timeout (seconds) |

---

## Logging

| Key | Default | Description |
|-----|---------|-------------|
| `LOG_LEVEL` | `INFO` | Logging verbosity: `DEBUG`, `INFO`, `WARNING`, `ERROR` |

Log files (all in `logs/` directory):
- `logs/X_log.log` — full run log (always created)
- `logs/blocked.log` — only created when X blocks or rate-limits a request

---

## Example .env for Auth API Mode (Full History)

```env
USE_AUTH_API=true
X_USERNAME=your_username
X_PASSWORD=your_password
X_EMAIL=your@email.com
SCRAPE_FROM_YEAR=2024

OUTPUT_DIR=output
SAVE_JSON=true
SAVE_CSV=true
SESSION_FILE=sessions/session.json

ACCOUNT_DELAY_MIN=10
ACCOUNT_DELAY_MAX=25
RATE_LIMIT_COOLDOWN=300
MAX_EMPTY_API_PAGES=3
LOG_LEVEL=INFO
```

## Example .env for Guest DOM Mode (Quick, No Login)

```env
USE_AUTH_API=false

HEADLESS=true
HUMAN_MODE=true
SCROLL_PAUSE_MIN=2.0
SCROLL_PAUSE_MAX=5.0
MAX_CONSECUTIVE_EMPTY=12

OUTPUT_DIR=output
SAVE_JSON=true
SAVE_CSV=false
LOG_LEVEL=INFO
```

## Async Mode Settings (`main_async.py`)

| Key | Default | Description |
|-----|---------|-------------|
| `ASYNC_MAX_CONCURRENCY` | `5` | Max concurrent requests across all workers |
| `ASYNC_TWEET_COUNT` | `5` | Tweets per request (small = fast + safe) |
| `ASYNC_MAX_POLL_PAGES` | `1` | Max API pages per account per poll cycle (1 for real-time, 3+ for catchup) |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection URL for since-ID tracking and fast dedup |

---

## Ranking Relevance Mode (Optional)

Use these settings if tweet ranking is enabled (`ENABLE_RANKING=true`).

| Key | Default | Description |
|-----|---------|-------------|
| `RANK_RELEVANCE_MODE` | `keywords` | Relevance strategy: `keywords`, `embeddings`, or `both` |
| `RANK_USE_EMBEDDINGS` | `false` | Legacy compatibility switch. If mode is unset/invalid and this is `true`, mode falls back to `both` |
| `RANK_EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | Sentence-transformers model name |
| `RANK_EMBEDDING_THRESHOLD` | `0.35` | Minimum similarity required for embedding relevance |
| `RANK_CONTENT_BLEND_KEYWORD` | `0.60` | Keyword blend weight when mode is `both` |
| `RANK_CONTENT_BLEND_EMBEDDING` | `0.40` | Embedding blend weight when mode is `both` |

Install embeddings dependency only if you use `embeddings` or `both` mode:

```bash
pip install sentence-transformers
```
