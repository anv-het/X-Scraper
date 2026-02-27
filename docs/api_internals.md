# Auth API Mode — How It Works (Internals)

The `auth_scraper.py` module bypasses the browser entirely after an initial one-time login.
It calls X's **internal GraphQL API** the same way the official X web app does — using the real session cookies your browser gets when you log in.

---

## The Core Idea

When you visit `x.com/BBCWorld` in a browser, the page JavaScript fires a **GraphQL request** to:
```
https://x.com/i/api/graphql/<queryId>/UserTweets
```
This returns a paginated JSON of tweets. `auth_scraper.py` fires that same request directly using Python `requests` — no browser needed, much faster, and gives access to full tweet history.

---

## Step 1 — One-Time Login (saves session.json)

The first time you run in Auth API mode, Playwright opens a browser for login only:

```
1. Browser → x.com/i/flow/login
2. Intercept all network requests (page.on("request", ...))
   → capture: Bearer token, x-csrf-token (ct0 cookie), auth_token cookie
3. After login, visit @BBCWorld and scroll
   → intercept the UserTweets GraphQL call
   → capture: queryId (a ~24-char string that changes with X deploys)
4. Save all of it to session.json
```

`session.json` structure:
```json
{
  "bearer":     "AAAAAAAAAAAAA...long_public_token...NRILgA",
  "csrf":       "abc123def456...40-char-hex...",
  "auth_token": "xyz789...your-auth-token...",
  "cookies": {
    "auth_token": "xyz789...",
    "ct0":        "abc123...",
    "guest_id":   "v1%3A...",
    ...
  },
  "query_ids": {
    "UserTweets":           "E3opETAFiw7t-Vh8LPEaVA",
    "UserByScreenName":     "G3KGOASz96M-Ob0U0S_UDA",
    "UserTweetsAndReplies": "Tg82Ez_kxVLJZg0SLEMq_A"
  }
}
```

**After this, Playwright is never launched again.** All subsequent scrapes use Python's `requests` library directly.

---

## Step 2 — Resolving User ID from Handle

X's GraphQL API requires a numeric `userId`, not the `@handle`. So first we resolve it:

### Actual Request
```
GET https://x.com/BBCWorld
Headers:
  Cookie: auth_token=xyz789...; ct0=abc123...
  User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...
```

The response HTML contains a JSON blob with the numeric user ID. The code extracts it via regex:
```python
re.search(r'"userId"\s*:\s*"(\d+)"', html)
```

### Equivalent curl
```bash
curl -s "https://x.com/BBCWorld" \
  -H "Cookie: auth_token=YOUR_AUTH_TOKEN; ct0=YOUR_CT0" \
  -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36" \
  | grep -o '"userId":"[0-9]*"'
```

---

## Step 3 — Fetching Tweet Pages (GraphQL)

### Why changing `count` in Postman still gives only ~20 tweets

**`count` is NOT "how many total tweets to fetch". It is the page size — tweets per single request.**

X's API enforces a hard server-side cap: **regardless of what you put in `count`, X returns at most ~20–40 tweets per response**. Sending `count: 200` or `count: 1000` makes no difference — X ignores anything above its internal cap and returns one page.

To get all tweets you must **paginate** — make repeated requests, each time passing the `cursor` value from the previous response, like turning pages in a book. This is exactly what `scrape_account_api()` does in a loop.

```
Request 1: no cursor          → returns tweets 1–20  + cursor_A
Request 2: cursor=cursor_A    → returns tweets 21–40 + cursor_B
Request 3: cursor=cursor_B    → returns tweets 41–60 + cursor_C
...continues until cursor is None (end of timeline)
```

### Where `count` is set in the code

In `auth_scraper.py`, line ~660:
```python
def _fetch_page(
    sess, user_id, screen_name,
    cursor,
    count: int = 40,   # ← page size, default 40
    cfg=None,
):
    variables: dict = {
        "userId": user_id,
        "count": count,          # ← sent to X API here
        ...
    }
```

And in `scrape_account_api()` which calls it:
```python
tweets, cursor = _fetch_page(sess, user_id, account, cursor, count=40, cfg=cfg)
```

**To change the page size**: find `count=40` in `scrape_account_api()` and change it — but keep it ≤ 40 since X ignores larger values.

### Understanding how to get ALL tweets(manual pagination)

**Step 1 — First page (no cursor):**
```bash
curl "https://x.com/i/api/graphql/QUERY_ID/UserTweets?variables=%7B%22userId%22%3A%22USER_ID%22%2C%22count%22%3A40%2C%22includePromotedContent%22%3Afalse%2C%22withVoice%22%3Atrue%2C%22withV2Timeline%22%3Atrue%7D&features=FEATURES" \
  -H "Authorization: Bearer PUBLIC_BEARER" \
  -H "x-csrf-token: YOUR_CT0" \
  -H "Cookie: auth_token=YOUR_AUTH_TOKEN; ct0=YOUR_CT0" \
  -H "x-twitter-auth-type: OAuth2Session" \
  -H "x-twitter-active-user: yes"
```

**In the response JSON, find the cursor:**
```json
{
  "entryId": "cursor-bottom",
  "content": {
    "value": "DAABCgABGbz__________xACAAAAAAAAAAAKAAIAAAA...",  ← copy this
    "cursorType": "Bottom"
  }
}
```

**Step 2 — Next page (add cursor to variables):**
```json
{
  "userId": "USER_ID",
  "count": 40,
  "cursor": "DAABCgABGbz__________xACAAAAAAAAAAAKAAIAAAA...",   ← paste here
  "includePromotedContent": false,
  "withVoice": true,
  "withV2Timeline": true
}
```
URL-encode this JSON and send the same request again. Repeat with each new cursor until `cursor-bottom` no longer appears in the response — that means you've reached the oldest tweet.

### Where the pagination loop lives in the code

In `auth_scraper.py`, `scrape_account_api()`:
```python
cursor = None          # first page has no cursor
empty_pages = 0

while True:
    tweets, cursor = _fetch_page(sess, user_id, account, cursor, count=40, cfg=cfg)

    if not tweets:
        empty_pages += 1
        if empty_pages >= cfg.MAX_EMPTY_API_PAGES:   # default 3
            break                                     # end of timeline
    else:
        empty_pages = 0
        # ... save tweets ...

    if cursor is None:
        break     # X returned no next-page cursor → we're at the end
```

**To scrape from start (oldest) to end (newest)**: the API always returns newest-first. The loop fetches newest → oldest automatically. At the end, `save_tweets()` re-sorts everything newest-first before writing to disk.

---

## Endpoint
```
GET https://x.com/i/api/graphql/<queryId>/UserTweets
```
Where `<queryId>` is e.g. `E3opETAFiw7t-Vh8LPEaVA` (captured from session.json, changes per X deploy).

### Query Parameters (URL-encoded JSON)
```
variables = {
  "userId": "123456789",          ← numeric user ID
  "count": 40,                    ← tweets per page
  "cursor": "cursor_string",      ← omit for first page; next page token afterward
  "includePromotedContent": false,
  "withQuickPromoteEligibilityTweetFields": true,
  "withVoice": true,
  "withV2Timeline": true
}

features = {
  "rweb_tipjar_consumption_enabled": true,
  "responsive_web_graphql_timeline_navigation_enabled": true,
  "verified_phone_label_enabled": false,
  ... (30+ feature flags — see auth_scraper.py _FEATURES dict)
}
```

### Required Headers
```
Authorization: Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA
x-csrf-token: abc123def456...  ← your ct0 cookie value
Cookie: auth_token=xyz789...; ct0=abc123...
Content-Type: application/json
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...
x-twitter-auth-type: OAuth2Session
x-twitter-client-language: en
x-twitter-active-user: yes
```

### Full curl Example (first page, no cursor)
```bash
QUERY_ID="E3opETAFiw7t-Vh8LPEaVA"
USER_ID="123456789"
AUTH_TOKEN="YOUR_AUTH_TOKEN"
CT0="YOUR_CT0_CSRF_TOKEN"

VARIABLES=$(python3 -c "
import json, urllib.parse
v = {
  'userId': '$USER_ID',
  'count': 40,
  'includePromotedContent': False,
  'withQuickPromoteEligibilityTweetFields': True,
  'withVoice': True,
  'withV2Timeline': True
}
print(urllib.parse.quote(json.dumps(v)))
")

FEATURES=$(python3 -c "
import json, urllib.parse
f = {
  'rweb_tipjar_consumption_enabled': True,
  'responsive_web_graphql_timeline_navigation_enabled': True,
  'verified_phone_label_enabled': False,
  'creator_subscriptions_tweet_preview_api_enabled': True
}
print(urllib.parse.quote(json.dumps(f)))
")

curl -s "https://x.com/i/api/graphql/$QUERY_ID/UserTweets?variables=$VARIABLES&features=$FEATURES" \
  -H "Authorization: Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA" \
  -H "x-csrf-token: $CT0" \
  -H "Cookie: auth_token=$AUTH_TOKEN; ct0=$CT0" \
  -H "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36" \
  -H "x-twitter-auth-type: OAuth2Session" \
  -H "x-twitter-client-language: en" \
  -H "x-twitter-active-user: yes" \
  -H "Content-Type: application/json"
```

---

## Response Structure

```json
{
  "data": {
    "user": {
      "result": {
        "timeline_v2": {
          "timeline": {
            "instructions": [
              {
                "type": "TimelineAddEntries",
                "entries": [
                  {
                    "entryId": "tweet-1234567890",
                    "content": {
                      "itemContent": {
                        "tweet_results": {
                          "result": {
                            "legacy": {
                              "full_text": "Tweet content here...",
                              "created_at": "Mon Feb 24 08:08:46 +0000 2026",
                              "id_str": "1234567890",
                              "entities": { "urls": [...], "media": [...] }
                            }
                          }
                        }
                      }
                    }
                  },
                  {
                    "entryId": "cursor-bottom",
                    "content": {
                      "value": "NEXT_PAGE_CURSOR_STRING",
                      "cursorType": "Bottom"
                    }
                  }
                ]
              }
            ]
          }
        }
      }
    }
  }
}
```

The `cursor-bottom` entry value is passed as `cursor` in the next request to get the next page.
When there is no more cursor (or MAX_EMPTY_API_PAGES consecutive pages with 0 new tweets), pagination stops.

---

## Rate Limiting

X returns `x-rate-limit-remaining` and `x-rate-limit-reset` headers on every response.

| Header | Meaning |
|--------|---------|
| `x-rate-limit-remaining` | Requests left in this 15-minute window |
| `x-rate-limit-reset` | Unix timestamp when the window resets |

The scraper:
- Tracks these values in memory
- If `remaining <= 2`: sleeps until `reset` before sending the next request
- On HTTP 429: reads `reset`, sleeps exactly that long, then continues
- If wait > 1200s (20 min): raises `RateLimitError` → skips the account — token may be bad

---

## QueryId Discovery

X changes queryIds on every frontend deploy. The scraper handles this automatically:

1. **Network intercept** — during the login browser session, all GraphQL URLs are intercepted and queryIds are extracted from the URL path
2. **JS bundle scan fallback** — if intercept misses it, the rendered page HTML is scanned for `abs.twimg.com/...js` bundle URLs, then each bundle is scanned with regex for `queryId:"...","operationName":"UserTweets"`

This means the scraper never hard-codes queryIds and never breaks on X frontend deployments.

---

## Guest DOM Mode vs Auth API Mode — Summary

| | Guest DOM (`x_scraper.py`) | Auth API (`auth_scraper.py`) |
|-|---------------------------|------------------------------|
| Browser needed per run | Yes (Playwright Chromium) | No (only for initial login) |
| History depth | ~2–3 days | Full history (years) |
| Speed | Slow (real browser scroll) | Fast (direct HTTP request) |
| Login required | No | Yes (once, saves session.json) |
| Rate limit | Browser-level (hard to hit) | API-level (tracked via headers) |
| How tweets are extracted | JavaScript DOM evaluation | JSON parsing of GraphQL response |
| Controlled by | `USE_AUTH_API=false` in .env | `USE_AUTH_API=true` in .env |
