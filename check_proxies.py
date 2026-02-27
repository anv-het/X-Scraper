"""
check_proxies.py
================
Quick health-check for all configured proxy IPs.

Tests each proxy by making a request to httpbin.org and x.com.
Reports latency, working status, and public IP seen by target.

Usage:
    python check_proxies.py
"""

from __future__ import annotations

import time
import requests
from config.settings import load_dotenv, env

load_dotenv()
PROXIES = [p.strip() for p in env("PROXIES", "").split(",") if p.strip()]

TIMEOUT = 15  # seconds per request
TEST_URLS = [
    ("httpbin.org", "http://httpbin.org/ip"),
    ("x.com",       "https://x.com/"),
]

def check_proxy(proxy_url: str) -> dict:
    """Test a single proxy against multiple targets."""
    results = {"proxy": proxy_url, "tests": []}
    proxy_dict = {"http": proxy_url, "https": proxy_url}
    for label, url in TEST_URLS:
        start = time.time()
        try:
            resp = requests.get(url, proxies=proxy_dict, timeout=TIMEOUT)
            elapsed_ms = int((time.time() - start) * 1000)
            ip = ""
            if "httpbin" in url:
                try:
                    ip = resp.json().get("origin", "")
                except Exception:
                    pass
            results["tests"].append({
                "target": label,
                "status": resp.status_code,
                "latency_ms": elapsed_ms,
                "ip": ip,
                "ok": 200 <= resp.status_code < 500,
            })
        except Exception as e:
            elapsed_ms = int((time.time() - start) * 1000)
            results["tests"].append({
                "target": label,
                "status": 0,
                "latency_ms": elapsed_ms,
                "ip": "",
                "ok": False,
                "error": str(e)[:120],
            })
    return results


def main():
    if not PROXIES:
        print("No proxies configured in .env (PROXIES=...)")
        return

    print(f"\n{'='*70}")
    print(f"  PROXY HEALTH CHECK — {len(PROXIES)} proxies")
    print(f"{'='*70}\n")

    working = 0
    failed = 0
    for i, proxy in enumerate(PROXIES, 1):
        print(f"  [{i}/{len(PROXIES)}] {proxy}")
        result = check_proxy(proxy)
        all_ok = True
        for t in result["tests"]:
            status = "✓" if t["ok"] else "✗"
            extra = f"  IP: {t['ip']}" if t.get("ip") else ""
            err = f"  ERR: {t.get('error', '')}" if t.get("error") else ""
            print(f"    {status} {t['target']:15s} — HTTP {t['status']:>3d}  {t['latency_ms']:>5d}ms{extra}{err}")
            if not t["ok"]:
                all_ok = False
        if all_ok:
            working += 1
        else:
            failed += 1
        print()

    print(f"{'='*70}")
    print(f"  RESULT: {working} working, {failed} failed, {len(PROXIES)} total")
    print(f"{'='*70}\n")


if __name__ == "__main__":
    main()
