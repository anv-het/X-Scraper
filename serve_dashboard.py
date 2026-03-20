"""
serve_dashboard.py
==================
Serve the X Scraper Dashboard over the local network.

Run this alongside main_async.py (in a separate terminal):
    python serve_dashboard.py

Then open on ANY device on the same Wi-Fi / LAN:
    http://192.168.119.183:8080/dashboard/summary.html

The dashboard auto-refreshes every 30 seconds, so all devices
stay live as the scraper keeps collecting new tweets.

Usage:
    python serve_dashboard.py                # default port 8080
    python serve_dashboard.py --port 9090    # custom port
    python serve_dashboard.py --no-browser   # don't open browser
"""

from __future__ import annotations

import argparse
import http.server
import io
import os
import socket
import socketserver
import sys
import threading
import webbrowser
from pathlib import Path

# Fix Windows console encoding so the startup banner prints correctly
if sys.platform == 'win32':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

# ── Project root ──────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent

DASHBOARD_PAGE = "dashboard/summary.html"
DEFAULT_PORT = 8080


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    """Standard file server — serves project root. Suppresses per-request logs."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def log_message(self, fmt, *args):
        # Only show errors, not every GET request
        if args and len(args) >= 2 and str(args[1]).startswith(("4", "5")):
            print(f"  [!] {fmt % args}")

    def end_headers(self):
        # Add no-cache headers so refreshed dashboard always shows latest data
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()


def get_local_ip() -> str:
    """Get the machine's LAN IP address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def main():
    parser = argparse.ArgumentParser(
        description="Serve the X Scraper Dashboard on the local network."
    )
    parser.add_argument(
        "--port", "-p", type=int, default=DEFAULT_PORT,
        help=f"Port to listen on (default: {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--no-browser", action="store_true",
        help="Don't open the browser automatically",
    )
    args = parser.parse_args()

    # Verify dashboard exists
    dashboard_path = ROOT_DIR / DASHBOARD_PAGE
    if not dashboard_path.exists():
        print(f"\n  [!] Dashboard not generated yet: {dashboard_path}")
        print("      Run the scraper first:  python main_async.py --once")
        print("      Or generate manually:   python -m dashboard.generate_summary")
        print("      Continuing anyway — the server will serve it once it appears.\n")

    lan_ip = get_local_ip()
    url_local = f"http://localhost:{args.port}/{DASHBOARD_PAGE}"
    url_lan   = f"http://{lan_ip}:{args.port}/{DASHBOARD_PAGE}"

    print()
    print("=" * 60)
    print("  X SCRAPER DASHBOARD SERVER")
    print("=" * 60)
    print(f"  Serving from : {ROOT_DIR}")
    print(f"  Port         : {args.port}")
    print()
    print("  -- Access URLs ------------------------------------")
    print(f"  This PC  :  {url_local}")
    print(f"  Network  :  {url_lan}    <- share this")
    print("  --------------------------------------------------")
    print()
    print("  Dashboard auto-refreshes every 30 seconds.")
    print("  Keep main_async.py running to collect new tweets.")
    print()
    print("  Press Ctrl+C to stop the server.")
    print("=" * 60)
    print()

    # Open browser on this PC (unless --no-browser)
    if not args.no_browser:
        def _open():
            import time
            time.sleep(0.8)
            webbrowser.open(url_local)
        threading.Thread(target=_open, daemon=True).start()

    # Start server (bound to 0.0.0.0 so LAN devices can reach it)
    # ThreadingTCPServer handles multiple browsers / devices simultaneously
    os.chdir(ROOT_DIR)

    class _Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    try:
        with _Server(("0.0.0.0", args.port), QuietHandler) as httpd:
            httpd.serve_forever()
    except OSError as e:
        if "10048" in str(e) or "Address already in use" in str(e):
            print(f"\n  [!] Port {args.port} is already in use.")
            print(f"      Try a different port:  python serve_dashboard.py --port 8081\n")
        else:
            print(f"\n  [!] Server error: {e}\n")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n\n  Server stopped.\n")


if __name__ == "__main__":
    main()
