import os
import json
import csv
from datetime import datetime
import time
import hashlib

def parse_date(date_str, time_str):
    try:
        clean_time = time_str.replace(' IST', '') if time_str else ''
        dt_str = f"{date_str} {clean_time}".strip()
        dt = datetime.strptime(dt_str, "%d-%b-%Y %I:%M:%S %p")
        return dt.timestamp()
    except Exception:
        return 0

def get_avatar_color(account_name):
    # Hash the account name to get a consistent unique color per account
    hash_object = hashlib.md5(account_name.encode())
    hash_int = int(hash_object.hexdigest(), 16)
    hue = hash_int % 360  # 0-359
    # Keep saturation and lightness high/balanced for vibrant dark-mode avatars
    return f"hsl({hue}, 70%, 55%)"

def generate_html():
    accounts_file = "accounts.csv"
    output_dir = "Output"
    
    accounts = []
    if os.path.exists(accounts_file):
        with open(accounts_file, 'r', encoding='utf-8') as f:
            reader = csv.reader(f)
            header = next(reader, None)
            for row in reader:
                if row and row[0].strip():
                    accounts.append(row[0].strip())
                    
    all_tweets = []
    account_stats = {}  # Store stats per account for the sidebar
    
    total_scraped_accounts = 0
    total_tweets_in_db = 0
    tweets_scraped_today = 0
    latest_update_timestamp = 0
    
    # Get today's date string in the format the scraper uses ("27-Feb-2026")
    today_str = datetime.now().strftime("%d-%b-%Y")
    
    for account in accounts:
        json_file = os.path.join(output_dir, f"{account}_tweets.json")
        account_color = get_avatar_color(account)
        
        # Initialize sidebar stats for this account
        account_stats[account] = {
            'total_tweets': 0,
            'color': account_color,
            'has_data': False
        }
        
        if os.path.exists(json_file):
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
                    
                    # Track latest update to check for blockages
                    upd_str = data.get('updated_at', '')
                    upd_ts = parse_date(upd_str[:11], upd_str[12:]) if upd_str else 0
                    if upd_ts > latest_update_timestamp:
                        latest_update_timestamp = upd_ts
                    
                    for tweet in tweets:
                        # Check if scraped today
                        scraped_date = tweet.get('scraped_at', '')[:11]
                        if scraped_date == today_str:
                            tweets_scraped_today += 1
                            
                        tweet['accountName'] = data.get('account', account)
                        tweet['accountTotalTweets'] = acct_total
                        tweet['accountUpdatedAt'] = upd_str
                        tweet['parsedTimestamp'] = parse_date(tweet.get('date', ''), tweet.get('time', ''))
                        tweet['avatarColor'] = account_color
                        all_tweets.append(tweet)
            except Exception as e:
                print(f"Error reading {json_file}: {e}")

    # Sort newest first (descending)
    all_tweets.sort(key=lambda x: x.get('parsedTimestamp', 0) or parse_date(x.get('scraped_at', '')[:11], x.get('scraped_at', '')[12:]), reverse=True)

    # Determine status
    current_ts = datetime.now().timestamp()
    hours_since_update = (current_ts - latest_update_timestamp) / 3600 if latest_update_timestamp else 999
    
    status_text = "Active & Scraping"
    status_color = "#00ba7c" # Green
    if hours_since_update > 24:
        status_text = "Inactive / Blocked (24h+)"
        status_color = "#f91880" # Red
    elif hours_since_update > 6:
        status_text = "Delayed (>6h)"
        status_color = "#ffd400" # Yellow

    tweets_json_str = json.dumps(all_tweets)
    accounts_json_str = json.dumps(account_stats)
    
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="refresh" content="30">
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
        }}

        /* 3-Column Layout */
        .layout-wrapper {{
            display: flex;
            width: 100%;
            max-width: 1250px;
            height: 100vh;
        }}

        /* Left Sidebar - Accounts */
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
            background: rgba(0,0,0,0.85);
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
        
        .account-item:hover, .account-item.active {{
            background-color: var(--hover-bg);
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

        /* Middle Column - Feed */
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
            background-color: rgba(0, 0, 0, 0.65);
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

        /* Right Sidebar - Stats */
        .right-sidebar {{
            width: 350px;
            padding: 16px;
            display: flex;
            flex-direction: column;
            gap: 16px;
            overflow-y: auto;
        }}

        .stats-card {{
            background: #16181c;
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

        /* Responsive Breakpoints */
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
            <!-- Accounts injected by JS -->
        </div>

        <!-- Middle Column: Main Feed -->
        <div class="main-feed">
            <header>
                <div class="header-top">
                    <h1>Latest Tweets</h1>
                    <div class="refresh-status">
                        <div class="dot" style="background-color: {status_color}"></div>
                        Auto-updating
                    </div>
                </div>
                <div id="current-filter">Showing: All Accounts</div>
            </header>
            
            <div id="feed">
                 <div class="loading">Loading feed...</div>
            </div>
        </div>

        <!-- Right Sidebar: Global Stats -->
        <div class="right-sidebar">
            <div class="stats-card">
                <h2>Global Stats</h2>
                
                <div class="stat-row">
                    <span class="stat-label">System Status</span>
                    <span class="status-badge" style="color: {status_color}; border: 1px solid {status_color}50;">
                        <span style="width:8px;height:8px;border-radius:50%;background:{status_color}"></span>
                        {status_text}
                    </span>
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
        let currentFilter = 'all';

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
            return `${{dateStr}} • ${{timeStr.replace(' IST', '')}}`;
        }}

        function renderAccountsList() {{
            const accountList = document.getElementById('account-list');
            const accounts = Object.keys(accountsData).sort((a,b) => a.localeCompare(b));
            
            let html = '';
            accounts.forEach(acc => {{
                const data = accountsData[acc];
                const avatarLetter = acc[0].toUpperCase();
                // If account has no data, slight opacity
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
            
            // Append after the "All Accounts" item
            accountList.insertAdjacentHTML('beforeend', html);
        }}

        function filterByAccount(accountName) {{
            currentFilter = accountName;
            
            // Update active state in sidebar
            document.querySelectorAll('.account-item').forEach(el => el.classList.remove('active'));
            const activeEl = document.getElementById(accountName === 'all' ? 'acct-all' : `acct-${{accountName}}`);
            if(activeEl) activeEl.classList.add('active');
            
            // Update filter text
            const filterEl = document.getElementById('current-filter');
            if (accountName === 'all') {{
                filterEl.style.display = 'none';
            }} else {{
                filterEl.style.display = 'block';
                filterEl.innerHTML = `Showing tweets from: <strong style="color:var(--text-color)">@${{escapeHTML(accountName)}}</strong>`;
            }}
            
            // Filter and render
            const filteredTweets = accountName === 'all' 
                ? tweetsData 
                : tweetsData.filter(t => t.accountName === accountName);
                
            renderTweets(filteredTweets);
        }}

        function renderTweets(tweets) {{
            const feed = document.getElementById('feed');
            
            if (tweets.length === 0) {{
                feed.innerHTML = '<div class="loading">No tweets found for this filter.</div>';
                return;
            }}

            let html = '';

            tweets.forEach(tweet => {{
                const avatarLetter = (tweet.accountName || 'X')[0].toUpperCase();
                const displayName = tweet.accountName || 'Unknown';
                const handle = `@${{tweet.accountName || 'unknown'}}`;
                const text = escapeHTML(tweet.text);
                const tweetLink = tweet.tweetUrl ? `<a href="${{tweet.tweetUrl}}" target="_blank">View on X</a>` : '';
                
                const scrapedIcon = `<svg viewBox="0 0 24 24"><path d="M12 2C6.486 2 2 6.486 2 12s4.486 10 10 10 10-4.486 10-10S17.514 2 12 2zm0 18c-4.411 0-8-3.589-8-8s3.589-8 8-8 8 3.589 8 8-3.589 8-8 8zm.293-13.707L11 7.586V12a1 1 0 00.293.707l3 3 1.414-1.414L13 11.586V7.707h-.707z"></path></svg>`;

                html += `
                    <div class="tweet" onclick="if('${{tweet.tweetUrl}}') window.open('${{tweet.tweetUrl}}', '_blank')">
                        <div class="account-avatar" style="background-color: ${{tweet.avatarColor}};">
                            ${{avatarLetter}}
                        </div>
                        <div class="tweet-content">
                            <div class="tweet-header">
                                <span class="name">${{escapeHTML(displayName)}}</span>
                                <span class="username">${{escapeHTML(handle)}}</span>
                                <span class="dot-sep">·</span>
                                <span class="time">${{tweet.displayTime || formatDisplayTime(tweet.date, tweet.time)}}</span>
                            </div>
                            <div class="tweet-text">${{text}}</div>
                            
                            <div class="tweet-meta">
                                <div class="meta-item" title="Date Posted">
                                    ${{scrapedIcon}} Posted: ${{tweet.date}} ${{tweet.time}}
                                </div>
                                <div class="meta-item" title="Scraped At">
                                    ${{scrapedIcon}} Scraped: ${{tweet.scraped_at}}
                                </div>
                                ${{tweetLink ? `<div class="meta-item">${{tweetLink}}</div>` : ''}}
                            </div>
                        </div>
                    </div>
                `;
            }});

            feed.innerHTML = html;
        }}

        // Initialization
        renderAccountsList();
        filterByAccount('all'); // Renders all tweets initially
        
    </script>
</body>
</html>"""

    with open("summary.html", "w", encoding='utf-8') as f:
        f.write(html_content)
    print(f"Generated summary.html with {len(all_tweets)} tweets successfully.")

if __name__ == "__main__":
    generate_html()
