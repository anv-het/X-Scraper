"""
dashboard/generate_summary.py
=============================
Build a self-contained HTML dashboard (summary.html) from per-account
tweet JSON files produced by the scraper.

Usage:
    python -m dashboard.generate_summary      (from project root)
    python dashboard/generate_summary.py      (standalone)
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

# Allow running as a standalone script or as a package import
try:
    from config.settings import ROOT_DIR
except ImportError:
    ROOT_DIR = Path(__file__).resolve().parent.parent

ACCOUNTS_FILE = ROOT_DIR / "accounts.csv"
OUTPUT_DIR = ROOT_DIR / "output"
RANKED_FILE = ROOT_DIR / "ranked.json"
SUMMARY_FILE = ROOT_DIR / "dashboard" / "summary.html"


def parse_date(date_str, time_str):
    try:
        clean_time = time_str.replace(' IST', '') if time_str else ''
        dt_str = f"{date_str} {clean_time}".strip()
        dt = datetime.strptime(dt_str, "%d-%b-%Y %I:%M:%S %p")
        return dt.timestamp()
    except Exception:
        return 0

def get_avatar_color(account_name):
    hash_object = hashlib.md5(account_name.encode())
    hash_int = int(hash_object.hexdigest(), 16)
    hue = hash_int % 360
    return f"hsl({hue}, 70%, 55%)"

def load_ranked_data():
    """Load ranking data from ranked.json if available."""
    rankings = {}
    ranking_enabled = False

    if RANKED_FILE.exists():
        try:
            with open(RANKED_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                ranking_enabled = True
                for tweet in data.get('tweets', []):
                    url = tweet.get('tweetUrl', '')
                    if url:
                        rankings[url] = {
                            'top_score': tweet.get('top_score', 0),
                            'account': tweet.get('account', '')
                        }
        except Exception as e:
            print(f"Warning: Could not load ranked.json: {e}")

    return rankings, ranking_enabled

def generate_html():
    accounts = []
    # Priority 1: ACCOUNTS env var
    import os
    accounts_env = os.environ.get("ACCOUNTS", "")
    if accounts_env.strip():
        accounts = [h.strip().lstrip("@") for h in accounts_env.split(",") if h.strip()]
    # Priority 2: accounts.csv fallback
    if not accounts and ACCOUNTS_FILE.exists():
        with open(ACCOUNTS_FILE, 'r', encoding='utf-8-sig') as f:
            reader = csv.reader(f)
            header = next(reader, None)
            for row in reader:
                if row and row[0].strip():
                    accounts.append(row[0].strip())

    # Load ranking data
    rankings, ranking_enabled = load_ranked_data()

    all_tweets = []
    account_stats = {}
    
    total_scraped_accounts = 0
    total_tweets_in_db = 0
    tweets_scraped_today = 0
    latest_update_timestamp = 0
    
    today_str = datetime.now().strftime("%d-%b-%Y")
    
    for account in accounts:
        json_file = OUTPUT_DIR / f"{account}_tweets.json"
        account_color = get_avatar_color(account)
        
        account_stats[account] = {
            'total_tweets': 0,
            'color': account_color,
            'has_data': False
        }
        
        if json_file.exists():
            try:
                with open(json_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    
                tweets = data.get('tweets', [])
                account_stats[account]['has_data'] = bool(tweets)
                
                if tweets:
                    total_scraped_accounts += 1
                    acct_total = data.get('total_tweets', len(tweets))
                    total_tweets_in_db += acct_total
                    account_stats[account]['total_tweets'] = acct_total
                    
                    upd_str = data.get('updated_at', '')
                    upd_ts = parse_date(upd_str[:11], upd_str[12:]) if upd_str else 0
                    if upd_ts > latest_update_timestamp:
                        latest_update_timestamp = upd_ts
                    
                    for tweet in tweets:
                        scraped_date = tweet.get('scraped_at', '')[:11]
                        if scraped_date == today_str:
                            tweets_scraped_today += 1

                        tweet['accountName'] = data.get('account', account)
                        tweet['accountTotalTweets'] = acct_total
                        tweet['accountUpdatedAt'] = upd_str
                        tweet['parsedTimestamp'] = parse_date(tweet.get('date', ''), tweet.get('time', ''))
                        tweet['avatarColor'] = account_color

                        # Add ranking data if available
                        tweet_url = tweet.get('tweetUrl', '')
                        if tweet_url in rankings:
                            rank_data = rankings[tweet_url]
                            tweet['topScore'] = rank_data.get('top_score', 0)
                            tweet['topRank'] = rank_data.get('top_rank', 0)
                        else:
                            tweet['topScore'] = 0
                            tweet['topRank'] = 0

                        all_tweets.append(tweet)
            except Exception as e:
                print(f"Error reading {json_file}: {e}")

    all_tweets.sort(key=lambda x: x.get('parsedTimestamp', 0) or parse_date(x.get('scraped_at', '')[:11], x.get('scraped_at', '')[12:]), reverse=True)

    current_ts = datetime.now().timestamp()
    hours_since_update = (current_ts - latest_update_timestamp) / 3600 if latest_update_timestamp else 999
    
    status_text = "Active & Scraping"
    status_color = "#00ba7c"
    if hours_since_update > 24:
        status_text = "Inactive / Blocked (24h+)"
        status_color = "#f91880"
    elif hours_since_update > 6:
        status_text = "Delayed (>6h)"
        status_color = "#ffd400"

    latestUpdateMs = int(latest_update_timestamp * 1000) if latest_update_timestamp else 0
    tweets_json_str = json.dumps(all_tweets)
    accounts_json_str = json.dumps(account_stats)
    ranking_enabled_str = "true" if ranking_enabled else "false"
    
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="refresh" content="30">
    <link rel="icon" type="image/png" href="twitter.png">
    <title>X Scraper Dashboard</title>
    <style>
        :root {{
            --bg-color: #000000;
            --text-color: #e7e9ea;
            --dim-text: #71767b;
            --border-color: #2f3336;
            --accent-color: #1d9bf0;
            --hover-bg: rgba(255, 255, 255, 0.03);
            --sidebar-bg: #000000;
            --card-bg: #16181c;
            --header-bg: rgba(0, 0, 0, 0.85);
            --header-feed-bg: rgba(0, 0, 0, 0.65);
            --active-item-bg: rgba(29, 155, 240, 0.12);
        }}

        body.light-theme {{
            --bg-color: #ffffff;
            --text-color: #0f1419;
            --dim-text: #536471;
            --border-color: #eff3f4;
            --hover-bg: rgba(0, 0, 0, 0.03);
            --sidebar-bg: #ffffff;
            --card-bg: #f7f9f9;
            --header-bg: rgba(255, 255, 255, 0.85);
            --header-feed-bg: rgba(255, 255, 255, 0.85);
            --active-item-bg: rgba(29, 155, 240, 0.1);
        }}

        body {{
            background-color: var(--bg-color);
            color: var(--text-color);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            margin: 0;
            padding: 0;
            display: flex;
            justify-content: center;
            height: 100vh;
            overflow: hidden;
            transition: background-color 0.3s, color 0.3s;
        }}

        .layout-wrapper {{
            display: flex;
            width: 100%;
            max-width: 1250px;
            height: 100vh;
        }}

        .left-sidebar {{
            width: 275px;
            border-right: 1px solid var(--border-color);
            display: flex;
            flex-direction: column;
            overflow-y: auto;
            flex-shrink: 0;
        }}

        .left-sidebar::-webkit-scrollbar {{ width: 8px; }}
        .left-sidebar::-webkit-scrollbar-thumb {{ background: var(--border-color); border-radius: 4px; }}

        .sidebar-header {{
            padding: 16px;
            font-size: 20px;
            font-weight: 700;
            position: sticky;
            top: 0;
            background: var(--header-bg);
            backdrop-filter: blur(12px);
            z-index: 10;
            border-bottom: 1px solid var(--border-color);
        }}

        .account-item {{
            padding: 12px 16px;
            display: flex;
            align-items: center;
            gap: 12px;
            cursor: pointer;
            transition: background 0.2s;
        }}
        
        .account-item:hover {{
            background-color: var(--hover-bg);
        }}
        .account-item.active {{
            background-color: var(--active-item-bg);
            border-left: 3px solid var(--accent-color);
        }}

        .account-avatar {{
            width: 40px;
            height: 40px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-weight: bold;
            font-size: 18px;
            color: #fff;
            flex-shrink: 0;
        }}

        .account-info {{
            flex: 1;
            min-width: 0;
        }}

        .account-name {{
            font-weight: 700;
            font-size: 15px;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}

        .account-meta {{
            font-size: 13px;
            color: var(--dim-text);
        }}

        .main-feed {{
            flex: 1;
            min-width: 600px;
            max-width: 600px;
            border-right: 1px solid var(--border-color);
            display: flex;
            flex-direction: column;
            overflow-y: auto;
        }}
        
        .main-feed::-webkit-scrollbar {{ width: 0px; }}

        header {{
            position: sticky;
            top: 0;
            background-color: var(--header-feed-bg);
            backdrop-filter: blur(12px);
            border-bottom: 1px solid var(--border-color);
            padding: 12px 16px;
            z-index: 10;
            display: flex;
            flex-direction: column;
            gap: 4px;
        }}

        .header-top {{
            display: flex;
            justify-content: space-between;
            align-items: center;
        }}

        header h1 {{
            font-size: 20px;
            font-weight: 700;
            margin: 0;
        }}
        
        #current-filter {{
            font-size: 13px;
            color: var(--dim-text);
            display: none;
        }}

        .refresh-status {{
            font-size: 13px;
            color: var(--dim-text);
            display: flex;
            align-items: center;
            gap: 6px;
        }}

        .dot {{
            width: 8px;
            height: 8px;
            border-radius: 50%;
            animation: pulse 2s infinite;
        }}

        @keyframes pulse {{
            0% {{ opacity: 1; }}
            50% {{ opacity: 0.3; }}
            100% {{ opacity: 1; }}
        }}

        .tweet {{
            padding: 12px 16px;
            border-bottom: 1px solid var(--border-color);
            display: flex;
            gap: 12px;
            transition: background-color 0.2s;
            cursor: pointer;
        }}

        .tweet:hover {{
            background-color: var(--hover-bg);
        }}

        .tweet-content {{
            flex: 1;
            min-width: 0;
        }}

        .tweet-header {{
            display: flex;
            align-items: baseline;
            gap: 4px;
            margin-bottom: 4px;
            flex-wrap: wrap;
        }}

        .name {{
            font-weight: 700;
            font-size: 15px;
            color: var(--text-color);
        }}

        .username {{
            color: var(--dim-text);
            font-size: 15px;
        }}

        .dot-sep {{
            color: var(--dim-text);
            padding: 0 4px;
        }}

        .time {{
            color: var(--dim-text);
            font-size: 15px;
        }}

        .time-ago {{
            color: var(--accent-color);
            font-size: 13px;
            font-weight: 500;
            margin-left: 6px;
            white-space: nowrap;
        }}

        .tweet-text {{
            font-size: 15px;
            line-height: 20px;
            word-wrap: break-word;
            white-space: pre-wrap;
            margin-bottom: 12px;
        }}

        .tweet-meta {{
            font-size: 13px;
            color: var(--dim-text);
            display: flex;
            flex-wrap: wrap;
            gap: 12px;
            margin-top: 8px;
            padding-top: 8px;
            border-top: 1px solid rgba(47, 51, 54, 0.5);
        }}

        .meta-item {{
            display: flex;
            align-items: center;
            gap: 4px;
        }}

        .meta-item svg {{
            width: 16px;
            height: 16px;
            fill: var(--dim-text);
        }}

        a {{
            color: var(--accent-color);
            text-decoration: none;
        }}

        a:hover {{
            text-decoration: underline;
        }}

        .loading {{
            padding: 32px;
            text-align: center;
            color: var(--accent-color);
            font-weight: bold;
        }}

        /* Search & Filter Bar */
        .search-filter-bar {{
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 8px 0 4px 0;
            position: relative;
        }}
        .search-input-wrapper {{
            flex: 1;
            position: relative;
            display: flex;
            align-items: center;
        }}
        .search-input-wrapper svg {{
            position: absolute;
            left: 12px;
            width: 16px;
            height: 16px;
            fill: var(--dim-text);
            pointer-events: none;
        }}
        .search-input {{
            width: 100%;
            padding: 10px 12px 10px 36px;
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            color: var(--text-color);
            border-radius: 9999px;
            box-sizing: border-box;
            font-size: 14px;
            outline: none;
            transition: border-color 0.2s;
        }}
        .search-input:focus {{
            border-color: var(--accent-color);
        }}
        .search-input::placeholder {{
            color: var(--dim-text);
        }}
        .filter-select {{
            padding: 8px 28px 8px 12px;
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            color: var(--text-color);
            border-radius: 9999px;
            font-size: 13px;
            cursor: pointer;
            outline: none;
            white-space: nowrap;
            -webkit-appearance: none;
            -moz-appearance: none;
            appearance: none;
            background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath fill='%2371767b' d='M6 8.825L1.175 4 2.238 2.938 6 6.7 9.763 2.938 10.825 4z'/%3E%3C/svg%3E");
            background-repeat: no-repeat;
            background-position: right 10px center;
            transition: border-color 0.2s;
        }}
        .filter-select:focus {{
            border-color: var(--accent-color);
        }}
        .date-range-popup {{
            display: none;
            position: absolute;
            top: 100%;
            left: 0;
            right: 0;
            background: var(--card-bg);
            border: 1px solid var(--border-color);
            border-radius: 12px;
            padding: 12px;
            margin-top: 8px;
            z-index: 100;
            box-shadow: 0 4px 12px rgba(0,0,0,0.3);
            flex-wrap: wrap;
            gap: 8px;
            align-items: center;
        }}
        .date-range-popup.show {{
            display: flex;
        }}
        .date-input {{
            flex: 1;
            min-width: 120px;
            padding: 8px 12px;
            background: var(--bg-color);
            border: 1px solid var(--border-color);
            color: var(--text-color);
            border-radius: 8px;
            font-size: 13px;
            outline: none;
        }}
        .date-input:focus {{
            border-color: var(--accent-color);
        }}
        .date-apply-btn {{
            padding: 8px 16px;
            background: var(--accent-color);
            color: #fff;
            border: none;
            border-radius: 9999px;
            font-size: 13px;
            font-weight: 700;
            cursor: pointer;
            transition: opacity 0.2s;
        }}
        .date-apply-btn:hover {{
            opacity: 0.85;
        }}

        .load-more-btn {{
            width: 100%;
            padding: 16px;
            background: transparent;
            border: none;
            color: var(--accent-color);
            font-size: 15px;
            font-weight: 700;
            cursor: pointer;
            border-bottom: 1px solid var(--border-color);
            transition: background 0.2s;
        }}
        .load-more-btn:hover {{ background: var(--hover-bg); }}
        .theme-toggle {{
            background: none;
            border: 1px solid var(--border-color);
            color: var(--text-color);
            padding: 4px 12px;
            border-radius: 9999px;
            cursor: pointer;
            font-size: 13px;
            font-weight: bold;
            transition: background 0.2s;
        }}
        .theme-toggle:hover {{ background: var(--hover-bg); }}
        .clock {{ font-size: 13px; color: var(--dim-text); font-variant-numeric: tabular-nums; }}
        
        .right-sidebar {{
            width: 350px;
            padding: 16px;
            display: flex;
            flex-direction: column;
            gap: 16px;
            overflow-y: auto;
        }}

        .stats-card {{
            background: var(--card-bg);
            border-radius: 16px;
            padding: 16px;
            border: 1px solid var(--border-color);
        }}

        .stats-card h2 {{
            font-size: 20px;
            font-weight: 800;
            margin: 0 0 16px 0;
        }}

        .stat-row {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 12px 0;
            border-bottom: 1px solid var(--border-color);
        }}

        .stat-row:last-child {{
            border-bottom: none;
            padding-bottom: 0;
        }}

        .stat-label {{
            font-size: 15px;
            color: var(--dim-text);
        }}

        .stat-value {{
            font-size: 15px;
            font-weight: 700;
        }}
        
        .status-badge {{
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 4px 10px;
            border-radius: 9999px;
            font-size: 13px;
            font-weight: 700;
            background: rgba(255,255,255,0.1);
        }}

        @media (max-width: 1090px) {{
            .right-sidebar {{ display: none; }}
        }}
        @media (max-width: 800px) {{
            .left-sidebar {{ width: 80px; }}
            .account-name, .account-meta {{ display: none; }}
            .sidebar-header {{ font-size: 14px; text-align: center; }}
        }}
    </style>
</head>
<body>

    <div class="layout-wrapper">
        <!-- Left Sidebar: Accounts List -->
        <div class="left-sidebar" id="account-list">
            <div class="sidebar-header">Tracking</div>
            <div class="account-item active" onclick="filterByAccount('all')" id="acct-all">
                <div class="account-avatar" style="background-color: var(--accent-color);">
                    <svg viewBox="0 0 24 24" style="width: 20px; fill: white;"><path d="M12 2C6.486 2 2 6.486 2 12s4.486 10 10 10 10-4.486 10-10S17.514 2 12 2zm0 18c-4.411 0-8-3.589-8-8s3.589-8 8-8 8 3.589 8 8-3.589 8-8 8zm4.707-10.707l-2-2a.999.999 0 00-1.414 0L12 8.586 10.707 7.293a.999.999 0 10-1.414 1.414l2 2a.999.999 0 001.414 0l3-3a.999.999 0 000-1.414z"></path></svg>
                </div>
                <div class="account-info">
                    <div class="account-name">All Accounts</div>
                    <div class="account-meta">{len(accounts)} Accounts</div>
                </div>
            </div>
        </div>

        <!-- Middle Column: Main Feed -->
        <div class="main-feed">
            <header>
                <div class="header-top">
                    <h1>Latest Tweets</h1>
                    <div style="display: flex; align-items: center; gap: 12px;">
                        <div class="clock" id="ist-clock">--:--</div>
                        <button class="theme-toggle" onclick="toggleTheme()" id="theme-btn">Light Mode</button>
                        <div class="refresh-status" id="auto-refresh-status" title="Auto-refresh pauses if you interact">
                            <div class="dot" style="background-color: #00ba7c" id="refresh-dot"></div>
                            Auto
                        </div>
                    </div>
                </div>
                <div id="current-filter">Showing: All Accounts</div>
                <div class="search-filter-bar">
                    <div class="search-input-wrapper">
                        <svg viewBox="0 0 24 24"><path d="M10.25 3.75a6.5 6.5 0 100 13 6.5 6.5 0 000-13zm-8.5 6.5a8.5 8.5 0 1115.176 5.262l4.531 4.53-1.414 1.415-4.531-4.531A8.5 8.5 0 011.75 10.25z"></path></svg>
                        <input type="text" id="search-input" class="search-input" placeholder="Search tweets..." oninput="onSearchInput()">
                    </div>
                    <select id="time-filter" class="filter-select" onchange="onTimeFilterChange()">
                        <option value="all">All Time</option>
                        <option value="1h">Last 1 Hour</option>
                        <option value="2h">Last 2 Hours</option>
                        <option value="6h">Last 6 Hours</option>
                        <option value="12h">Last 12 Hours</option>
                        <option value="24h">Last 24 Hours</option>
                        <option value="yesterday">Yesterday</option>
                        <option value="week">This Week</option>
                        <option value="month">This Month</option>
                        <option value="custom">Custom Date</option>
                    </select>
                    <select id="sort-select" class="filter-select" onchange="onSortChange()">
                        <option value="desc">Newest First</option>
                        <option value="asc">Oldest First</option>
                        <option value="top">Top Tweets</option>
                    </select>
                    <div class="date-range-popup" id="date-range-popup">
                        <input type="date" id="date-from" class="date-input">
                        <span style="color: var(--dim-text); font-size: 13px;">to</span>
                        <input type="date" id="date-to" class="date-input">
                        <button class="date-apply-btn" onclick="applyDateRange()">Apply</button>
                    </div>
                </div>
            </header>
            
            <div id="feed">
                 <div class="loading">Loading feed...</div>
            </div>
            <button id="load-more-btn" class="load-more-btn" style="display: none;" onclick="loadMore()">Load More</button>
        </div>

        <!-- Right Sidebar: Global Stats -->
        <div class="right-sidebar">
            <div class="stats-card">
                <h2>Global Stats</h2>
                
                <div class="stat-row">
                    <span class="stat-label">System Status</span>
                    <span class="status-badge" id="system-status-badge" style="color: #71767b; border: 1px solid #71767b50;">
                        <span id="status-dot" style="width:8px;height:8px;border-radius:50%;background:#71767b"></span>
                        <span id="status-text">Checking...</span>
                    </span>
                </div>
                
                <div class="stat-row">
                    <span class="stat-label">Last Update</span>
                    <span class="stat-value" id="last-update-time">--</span>
                </div>
                <div class="stat-row">
                    <span class="stat-label">Last Refresh</span>
                    <span class="stat-value" id="last-refresh-time">--</span>
                </div>
                <div class="stat-row">
                    <span class="stat-label">Scraped Today</span>
                    <span class="stat-value" style="color: var(--accent-color); font-size: 24px;">+{tweets_scraped_today:,}</span>
                </div>
                
                <div class="stat-row">
                    <span class="stat-label">Total Tweets Indexed</span>
                    <span class="stat-value">{total_tweets_in_db:,}</span>
                </div>
                
                <div class="stat-row">
                    <span class="stat-label">Accounts Tracked</span>
                    <span class="stat-value">{len(accounts)}</span>
                </div>
                
                <div class="stat-row">
                    <span class="stat-label">Accounts with Data</span>
                    <span class="stat-value">{total_scraped_accounts}</span>
                </div>
            </div>
        </div>
    </div>

    <script>
        const tweetsData = {tweets_json_str};
        const accountsData = {accounts_json_str};
        const latestUpdateMs = {latestUpdateMs};
        const rankingEnabled = {ranking_enabled_str};
        
        let activeAccountFilter = 'all';
        let searchQuery = '';
        let sortOrder = 'desc';
        let timeFilter = 'all';
        let customDateFrom = null;
        let customDateTo = null;
        let filteredData = [];
        let currentPage = 1;
        const itemsPerPage = 50;
        let autoRefreshEnabled = true;
        let refreshTimeout;

        function escapeHTML(str) {{
            if (!str) return '';
            return str.replace(/[&<>'"]/g, 
                tag => ({{
                    '&': '&amp;',
                    '<': '&lt;',
                    '>': '&gt;',
                    "'": '&#39;',
                    '"': '&quot;'
                }}[tag] || tag)
            );
        }}

        function formatDisplayTime(dateStr, timeStr) {{
            return `${{dateStr}} \\u00b7 ${{timeStr.replace(' IST', '')}}`;
        }}

        function renderAccountsList() {{
            const accountList = document.getElementById('account-list');
            const accounts = Object.keys(accountsData).sort((a,b) => a.localeCompare(b));
            
            let html = '';
            accounts.forEach(acc => {{
                const data = accountsData[acc];
                const avatarLetter = acc[0].toUpperCase();
                const opacity = data.has_data ? "1" : "0.5";
                
                html += `
                    <div class="account-item" id="acct-${{acc}}" onclick="filterByAccount('${{acc}}')" style="opacity: ${{opacity}}">
                        <div class="account-avatar" style="background-color: ${{data.color}};">
                            ${{avatarLetter}}
                        </div>
                        <div class="account-info">
                            <div class="account-name">${{escapeHTML(acc)}}</div>
                            <div class="account-meta">${{data.total_tweets.toLocaleString()}} tweets</div>
                        </div>
                    </div>
                `;
            }});
            
            accountList.insertAdjacentHTML('beforeend', html);
        }}

        function getRelativeTimeString(timestampMs) {{
            if (!timestampMs) return 'Never';
            const rtf = new Intl.RelativeTimeFormat('en', {{ numeric: 'auto' }});
            const now = Date.now();
            const daysDifference = Math.round((timestampMs - now) / (1000 * 60 * 60 * 24));
            const hoursDifference = Math.round((timestampMs - now) / (1000 * 60 * 60));
            const minutesDifference = Math.round((timestampMs - now) / (1000 * 60));
            
            if (Math.abs(daysDifference) > 0) return rtf.format(daysDifference, 'day');
            if (Math.abs(hoursDifference) > 0) return rtf.format(hoursDifference, 'hour');
            if (Math.abs(minutesDifference) > 0) return rtf.format(minutesDifference, 'minute');
            return 'Just now';
        }}

        function updateClocks() {{
            const now = new Date();
            const istTime = now.toLocaleTimeString("en-US", {{ timeZone: "Asia/Kolkata", hour: '2-digit', minute:'2-digit', second:'2-digit' }});
            document.getElementById('ist-clock').textContent = istTime + ' IST';
            document.getElementById('last-refresh-time').textContent = 'Just now'; 
            document.getElementById('last-update-time').textContent = getRelativeTimeString(latestUpdateMs);
        }}

        function toggleTheme() {{
            const body = document.body;
            const isLight = body.classList.toggle('light-theme');
            document.getElementById('theme-btn').textContent = isLight ? 'Dark Mode' : 'Light Mode';
            localStorage.setItem('theme', isLight ? 'light' : 'dark');
        }}

        function setupTheme() {{
            if (localStorage.getItem('theme') === 'light') {{
                document.body.classList.add('light-theme');
                document.getElementById('theme-btn').textContent = 'Dark Mode';
            }}
        }}

        function filterByAccount(accountName) {{
            activeAccountFilter = accountName;
            document.querySelectorAll('.account-item').forEach(el => el.classList.remove('active'));
            const activeEl = document.getElementById(accountName === 'all' ? 'acct-all' : `acct-${{accountName}}`);
            if(activeEl) activeEl.classList.add('active');
            
            const filterEl = document.getElementById('current-filter');
            if (accountName === 'all') {{
                filterEl.style.display = 'none';
            }} else {{
                filterEl.style.display = 'block';
                filterEl.innerHTML = `Showing tweets from: <strong style="color:var(--text-color)">@${{escapeHTML(accountName)}}</strong>`;
            }}
            applyFilters();
        }}

        function onSearchInput() {{
            searchQuery = document.getElementById('search-input').value.toLowerCase();
            disableAutoRefresh();
            applyFilters();
        }}

        function onSortChange() {{
            sortOrder = document.getElementById('sort-select').value;
            applyFilters();
        }}

        function onTimeFilterChange() {{
            timeFilter = document.getElementById('time-filter').value;
            const popup = document.getElementById('date-range-popup');
            if (timeFilter === 'custom') {{
                popup.classList.add('show');
                return;
            }}
            popup.classList.remove('show');
            customDateFrom = null;
            customDateTo = null;
            disableAutoRefresh();
            applyFilters();
        }}

        function applyDateRange() {{
            const fromVal = document.getElementById('date-from').value;
            const toVal = document.getElementById('date-to').value;
            if (fromVal) customDateFrom = new Date(fromVal);
            if (toVal) {{
                customDateTo = new Date(toVal);
                customDateTo.setHours(23, 59, 59, 999);
            }}
            document.getElementById('date-range-popup').classList.remove('show');
            disableAutoRefresh();
            applyFilters();
        }}

        function getTimeFilterCutoff() {{
            const now = Date.now() / 1000;
            switch(timeFilter) {{
                case '1h': return now - 3600;
                case '2h': return now - 7200;
                case '6h': return now - 21600;
                case '12h': return now - 43200;
                case '24h': return now - 86400;
                case 'yesterday': {{
                    const today = new Date();
                    today.setHours(0, 0, 0, 0);
                    const yesterday = new Date(today);
                    yesterday.setDate(yesterday.getDate() - 1);
                    return {{ from: yesterday.getTime() / 1000, to: today.getTime() / 1000 }};
                }}
                case 'week': {{
                    const d = new Date();
                    d.setDate(d.getDate() - 7);
                    return d.getTime() / 1000;
                }}
                case 'month': {{
                    const d = new Date();
                    d.setMonth(d.getMonth() - 1);
                    return d.getTime() / 1000;
                }}
                case 'custom': {{
                    if (customDateFrom || customDateTo) {{
                        return {{
                            from: customDateFrom ? customDateFrom.getTime() / 1000 : 0,
                            to: customDateTo ? customDateTo.getTime() / 1000 : now
                        }};
                    }}
                    return null;
                }}
                default: return null;
            }}
        }}

        function applyFilters() {{
            let res = tweetsData;
            if (activeAccountFilter !== 'all') {{
                res = res.filter(t => t.accountName === activeAccountFilter);
            }}
            if (searchQuery.trim() !== '') {{
                res = res.filter(t => 
                    (t.text && t.text.toLowerCase().includes(searchQuery)) ||
                    (t.accountName && t.accountName.toLowerCase().includes(searchQuery))
                );
            }}
            const cutoff = getTimeFilterCutoff();
            if (cutoff !== null) {{
                if (typeof cutoff === 'object' && cutoff.from !== undefined) {{
                    res = res.filter(t => {{
                        const ts = t.parsedTimestamp || 0;
                        return ts >= cutoff.from && ts <= cutoff.to;
                    }});
                }} else {{
                    res = res.filter(t => (t.parsedTimestamp || 0) >= cutoff);
                }}
            }}
            res.sort((a, b) => {{
                if (sortOrder === 'top') {{
                    // Sort by top score descending
                    const sa = a.topScore || 0;
                    const sb = b.topScore || 0;
                    if (sb !== sa) return sb - sa;
                    // Tie-breaker: newest first
                    return (b.parsedTimestamp || 0) - (a.parsedTimestamp || 0);
                }}
                const ta = a.parsedTimestamp || 0;
                const tb = b.parsedTimestamp || 0;
                return sortOrder === 'desc' ? (tb - ta) : (ta - tb);
            }});
            filteredData = res;
            currentPage = 1;
            renderTweets(true);
        }}

        function loadMore() {{
            currentPage++;
            disableAutoRefresh();
            renderTweets(false);
        }}

        function disableAutoRefresh() {{
            if (autoRefreshEnabled) {{
                autoRefreshEnabled = false;
                clearTimeout(refreshTimeout);
                document.getElementById('refresh-dot').style.animation = 'none';
                document.getElementById('refresh-dot').style.opacity = '0.3';
                document.getElementById('auto-refresh-status').innerHTML = '<div class="dot" style="background-color: #71767b; animation: none; opacity: 0.5;"></div>Paused';
            }}
        }}

        function setupAutoRefresh() {{
            refreshTimeout = setTimeout(() => {{
                if (autoRefreshEnabled) {{
                    window.location.reload();
                }}
            }}, 30000);
            
            const feedScroll = document.querySelector('.main-feed');
            if(feedScroll) {{
                feedScroll.addEventListener('scroll', (e) => {{
                    if (e.target.scrollTop > 200) disableAutoRefresh();
                }});
            }}
        }}

        function timeAgo(ts) {{
            if (!ts) return '';
            const diff = Math.floor(Date.now() / 1000) - ts;
            if (diff < 0) return 'just now';
            if (diff < 60) return 'just now';
            if (diff < 3600) {{
                const m = Math.floor(diff / 60);
                return m + (m === 1 ? ' min ago' : ' mins ago');
            }}
            if (diff < 86400) {{
                const h = Math.floor(diff / 3600);
                return h + (h === 1 ? ' hr ago' : ' hrs ago');
            }}
            if (diff < 604800) {{
                const d = Math.floor(diff / 86400);
                return d + (d === 1 ? ' day ago' : ' days ago');
            }}
            const w = Math.floor(diff / 604800);
            return w + (w === 1 ? ' week ago' : ' weeks ago');
        }}

        function updateTimeAgos() {{
            document.querySelectorAll('.time-ago').forEach(el => {{
                const ts = parseFloat(el.dataset.ts);
                if (ts) el.textContent = timeAgo(ts);
            }});
        }}

        function renderTweets(reset) {{
            const feed = document.getElementById('feed');
            const loadMoreBtn = document.getElementById('load-more-btn');
            
            if (filteredData.length === 0) {{
                feed.innerHTML = '<div class="loading">No tweets found for this filter.</div>';
                loadMoreBtn.style.display = 'none';
                return;
            }}

            const startIndex = (currentPage - 1) * itemsPerPage;
            const endIndex = startIndex + itemsPerPage;
            const toRender = filteredData.slice(startIndex, endIndex);

            let html = '';
            toRender.forEach((tweet, idx) => {{
                const avatarLetter = (tweet.accountName || 'X')[0].toUpperCase();
                const displayName = tweet.accountName || 'Unknown';
                const handle = `@${{tweet.accountName || 'unknown'}}`;
                const text = escapeHTML(tweet.text);
                const tweetLink = tweet.tweetUrl ? `<a href="${{tweet.tweetUrl}}" target="_blank">View on X</a>` : '';
                const scrapedIcon = `<svg viewBox="0 0 24 24"><path d="M12 2C6.486 2 2 6.486 2 12s4.486 10 10 10 10-4.486 10-10S17.514 2 12 2zm0 18c-4.411 0-8-3.589-8-8s3.589-8 8-8 8 3.589 8 8-3.589 8-8 8zm.293-13.707L11 7.586V12a1 1 0 00.293.707l3 3 1.414-1.414L13 11.586V7.707h-.707z"></path></svg>`;

                // Score badge (only show if ranking enabled and score > 0)
                let scoreBadge = '';
                if (rankingEnabled && tweet.topScore > 0) {{
                    const scoreColor = tweet.topScore >= 70 ? '#00ba7c' : tweet.topScore >= 40 ? '#ffd400' : '#71767b';
                    const rankDisplay = tweet.topRank > 0 ? `#${{tweet.topRank}}` : '';
                    scoreBadge = `<span class="score-badge" style="background-color: ${{scoreColor}}20; color: ${{scoreColor}}; border: 1px solid ${{scoreColor}}50; padding: 2px 8px; border-radius: 12px; font-size: 12px; font-weight: 700; margin-left: 8px;" title="Relevance Score: ${{tweet.topScore.toFixed(1)}}">
                        ${{rankDisplay ? rankDisplay + ' · ' : ''}}${{tweet.topScore.toFixed(0)}}
                    </span>`;
                }}

                html += `
                    <div class="tweet" onclick="if('${{tweet.tweetUrl}}') window.open('${{tweet.tweetUrl}}', '_blank')">
                        <div class="account-avatar" style="background-color: ${{tweet.avatarColor}};">${{avatarLetter}}</div>
                        <div class="tweet-content">
                            <div class="tweet-header">
                                <span class="name">${{escapeHTML(displayName)}}</span>
                                <span class="username">${{escapeHTML(handle)}}</span>
                                <span class="dot-sep">\\u00b7</span>
                                <span class="time">${{tweet.displayTime || formatDisplayTime(tweet.date, tweet.time)}}</span>
                                <span class="time-ago" data-ts="${{tweet.parsedTimestamp || 0}}">${{timeAgo(tweet.parsedTimestamp)}}</span>
                                ${{scoreBadge}}
                            </div>
                            <div class="tweet-text">${{text}}</div>
                            <div class="tweet-meta">
                                <div class="meta-item" title="Date Posted">${{scrapedIcon}} Posted: ${{tweet.date}} ${{tweet.time}}</div>
                                <div class="meta-item" title="Scraped At">${{scrapedIcon}} Scraped: ${{tweet.scraped_at}}</div>
                                ${{tweetLink ? `<div class="meta-item">${{tweetLink}}</div>` : ''}}
                            </div>
                        </div>
                    </div>
                `;
            }});

            if (reset) {{
                feed.innerHTML = html;
            }} else {{
                feed.insertAdjacentHTML('beforeend', html);
            }}

            if (endIndex < filteredData.length) {{
                loadMoreBtn.style.display = 'block';
            }} else {{
                loadMoreBtn.style.display = 'none';
            }}
        }}

        function updateSystemStatus() {{
            const badge = document.getElementById('system-status-badge');
            const dot = document.getElementById('status-dot');
            const text = document.getElementById('status-text');
            if (!latestUpdateMs) {{
                text.textContent = 'No Data';
                dot.style.background = '#71767b';
                badge.style.color = '#71767b';
                badge.style.border = '1px solid #71767b50';
                return;
            }}
            const hoursAgo = (Date.now() - latestUpdateMs) / (1000 * 60 * 60);
            let statusText, statusColor;
            if (hoursAgo > 24) {{
                statusText = 'Inactive (24h+)';
                statusColor = '#f91880';
            }} else if (hoursAgo > 6) {{
                statusText = 'Delayed (>6h)';
                statusColor = '#ffd400';
            }} else if (hoursAgo > 1) {{
                statusText = 'Idle';
                statusColor = '#71767b';
            }} else {{
                statusText = 'Active & Scraping';
                statusColor = '#00ba7c';
            }}
            text.textContent = statusText;
            dot.style.background = statusColor;
            badge.style.color = statusColor;
            badge.style.border = '1px solid ' + statusColor + '50';
        }}

        // Initialization
        setupTheme();
        renderAccountsList();
        applyFilters(); 
        updateClocks();
        updateSystemStatus();
        setInterval(updateClocks, 1000);
        setInterval(updateTimeAgos, 30000);
        setInterval(updateSystemStatus, 30000);
        setupAutoRefresh();
        
    </script>
</body>
</html>"""

    SUMMARY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SUMMARY_FILE, "w", encoding='utf-8') as f:
        f.write(html_content)
    print(f"Generated {SUMMARY_FILE} with {len(all_tweets)} tweets successfully.")

if __name__ == "__main__":
    generate_html()
