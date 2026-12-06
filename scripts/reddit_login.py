#!/usr/bin/env python3
"""Copy your Reddit login from a browser on this computer into ImgVault.

    python reddit_login.py --browser firefox --imgvault http://tower:8180

Reads the reddit.com cookies straight from the browser's cookie store (using
yt-dlp's cookie reader), checks they include a login, and sends them to ImgVault,
which uses them for Reddit profile downloads. Run it again whenever the login
expires, or on a schedule (Task Scheduler / cron) to keep it fresh.

  * Sign in on reddit.com in that browser first.
  * Firefox works on every system. Chrome, Edge, Brave etc. work on macOS and
    Linux; on Windows, recent versions lock their cookies so they can't be read
    (use Firefox there).
  * If the browser has several profiles, pick one with --profile.
  * If ImgVault has a login, you're asked for its password (or set
    IMGVAULT_PASSWORD for unattended runs). The ImgVault session is ended again
    afterwards.
  * --output FILE saves the cookies to a file instead, e.g. for
    scripts/reddit_download.py --reddit-cookies FILE. That file is a login to your
    Reddit account: keep it private.

Needs only Python 3.9+ and yt-dlp (`pip install yt-dlp`). This file is
self-contained: copy just this one to the computer with the browser.
"""
from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Optional

LOGIN_COOKIES = ("reddit_session", "token_v2")


class Quiet:
    """yt-dlp logger that only shows real problems."""

    def __init__(self, verbose: bool):
        self.verbose = verbose

    def debug(self, msg, *a, **k):
        if self.verbose:
            print(msg, file=sys.stderr)

    info = debug

    def warning(self, msg, *a, **k):
        print(f"Warning: {msg}", file=sys.stderr)

    def error(self, msg, *a, **k):
        print(f"Error: {msg}", file=sys.stderr)

    def progress_bar(self):   # no progress bar
        return None


def _is_reddit(domain: str) -> bool:
    d = (domain or "").lower().lstrip(".")
    return d == "reddit.com" or d.endswith(".reddit.com")


def read_browser_cookies(browser: str, profile: Optional[str], verbose: bool) -> list[http.cookiejar.Cookie]:
    try:
        from yt_dlp.cookies import SUPPORTED_BROWSERS, extract_cookies_from_browser
    except ImportError:
        sys.exit("yt-dlp isn't installed: run `pip install yt-dlp`.")
    if browser not in SUPPORTED_BROWSERS:
        sys.exit(f"Unsupported browser {browser!r}. Choose one of: {', '.join(sorted(SUPPORTED_BROWSERS))}")
    try:
        jar = extract_cookies_from_browser(browser, profile, Quiet(verbose))
    except Exception as e:
        msg = str(e)
        hint = ""
        if os.name == "nt" and browser != "firefox":
            hint = ("\nOn Windows, recent Chrome/Edge/Brave lock their cookies. Sign in to reddit.com in "
                    "Firefox and use --browser firefox, or close the browser completely and try again.")
        sys.exit(f"Couldn't read {browser}'s cookies: {msg}{hint}")
    return [c for c in jar if _is_reddit(c.domain)]


def to_netscape(cookies: list[http.cookiejar.Cookie]) -> str:
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        lines.append("\t".join([
            c.domain,
            "TRUE" if c.domain.startswith(".") else "FALSE",
            c.path or "/",
            "TRUE" if c.secure else "FALSE",
            str(int(c.expires)) if c.expires else "0",
            c.name,
            c.value or "",
        ]))
    return "\n".join(lines) + "\n"


class ImgVault:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        if "://" not in self.base:
            self.base = "http://" + self.base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.signed_in = False

    def call(self, method: str, path: str, body: Optional[bytes] = None, ctype: str = "application/json") -> dict:
        req = urllib.request.Request(self.base + path, data=body, method=method,
                                     headers={"Content-Type": ctype} if body is not None else {})
        try:
            with self.opener.open(req, timeout=60) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail")
            except Exception:
                detail = None
            raise ApiError(e.code, detail or f"HTTP {e.code}") from e
        except urllib.error.URLError as e:
            sys.exit(f"Can't reach ImgVault at {self.base}: {e.reason}")
        return json.loads(raw) if raw else {}

    def sign_in_if_needed(self, user: Optional[str], password: Optional[str]) -> None:
        status = self.call("GET", "/api/auth/status")
        if not status.get("enabled") or status.get("authenticated"):
            return
        if not user:
            user = input("ImgVault username: ").strip()
        if not password:
            password = getpass.getpass("ImgVault password: ")
        try:
            self.call("POST", "/api/auth/login",
                      json.dumps({"username": user, "password": password}).encode())
        except ApiError as e:
            sys.exit(f"ImgVault sign-in failed: {e.detail}")
        self.signed_in = True

    def sign_out(self) -> None:
        if self.signed_in:
            try:
                self.call("POST", "/api/auth/logout", b"{}")
            except (ApiError, SystemExit):
                pass


class ApiError(Exception):
    def __init__(self, code: int, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Copy your Reddit login from a browser on this computer into ImgVault.")
    p.add_argument("--browser", "-b", default="firefox",
                   help="browser to read: firefox (default), chrome, edge, brave, chromium, opera, vivaldi, safari")
    p.add_argument("--profile", help="browser profile name or folder, if not the default one")
    p.add_argument("--imgvault", "-i", metavar="URL",
                   default=os.environ.get("IMGVAULT_URL"), help="ImgVault address, e.g. http://tower:8180")
    p.add_argument("--user", "-u", default=os.environ.get("IMGVAULT_USER"),
                   help="ImgVault username, if it has a login (or IMGVAULT_USER)")
    p.add_argument("--output", "-o", metavar="FILE", help="save the cookies to this file instead of sending them")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    if not args.imgvault and not args.output:
        p.error("give --imgvault URL (or IMGVAULT_URL), or --output FILE")

    cookies = read_browser_cookies(args.browser, args.profile, args.verbose)
    if not cookies:
        print(f"No reddit.com cookies in {args.browser}. Open reddit.com there and sign in, then run this again.",
              file=sys.stderr)
        return 1
    if not any(c.name in LOGIN_COOKIES for c in cookies):
        print(f"{args.browser} isn't signed in to Reddit. Sign in on reddit.com there, then run this again.",
              file=sys.stderr)
        return 1
    text = to_netscape(cookies)

    if args.output:
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Saved {len(cookies)} Reddit cookies to {args.output}. Keep this file private: it's a login.")
        return 0

    vault = ImgVault(args.imgvault)
    try:
        vault.sign_in_if_needed(args.user, os.environ.get("IMGVAULT_PASSWORD"))
        try:
            status = vault.call("POST", "/api/reddit/login", text.encode(), "text/plain")
        except ApiError as e:
            if e.code == 404:
                print("This ImgVault doesn't support Reddit logins yet; update the container.", file=sys.stderr)
            else:
                print(f"ImgVault didn't accept the login: {e.detail}", file=sys.stderr)
            return 1
    finally:
        vault.sign_out()

    who = f" as u/{status['user']}" if status.get("user") else ""
    print(f"ImgVault is now signed in to Reddit{who}.")
    if status.get("usingApiApp"):
        print("Note: the container also has REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET set; those are used instead.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
