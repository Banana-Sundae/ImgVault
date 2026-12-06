#!/usr/bin/env python3
"""Download every photo and video a Reddit user has posted.

    python reddit_download.py USERNAME [-o OUTPUT_DIR] [options]

USERNAME can be a bare name, "u/name" or a profile link. Everything the user has
submitted is walked page by page; for each post:

  * images (i.redd.it, i.imgur.com, any direct link to a picture) and Reddit
    galleries are downloaded directly, at original quality;
  * videos (Reddit-hosted v.redd.it, Redgifs, Imgur albums, YouTube, Streamable
    and the rest of the sites yt-dlp supports) are passed to yt-dlp, which also
    merges Reddit's separate audio track (needs ffmpeg);
  * text posts and links to articles are skipped.

Files are named "YYYY-MM-DD_Title_postid[_NN].ext" and dated to the post, so they
sort properly in ImgVault's timeline. Finished posts are listed in
".reddit-archive.txt" in the output folder, so running the script again only
fetches what's new (add --update to stop at the first post already downloaded).

Reddit limits a listing to about 1000 posts; use --sort top/controversial with
--time all to reach older posts beyond that.

Reddit blocks some anonymous requests. If you get "403 Blocked", create a free
"script" app at https://www.reddit.com/prefs/apps and set REDDIT_CLIENT_ID and
REDDIT_CLIENT_SECRET (plus REDDIT_USERNAME / REDDIT_PASSWORD to see NSFW posts
the way your account does).

Requires Python 3.9+, yt-dlp (`pip install yt-dlp`) and ffmpeg.
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator, Optional

USER_AGENT = "script:imgvault-reddit-downloader:v1.0 (personal archiving tool)"
ARCHIVE_NAME = ".reddit-archive.txt"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".heic", ".bmp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".m4v"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS
MIME_EXTS = {"image/jpg": ".jpg", "image/jpeg": ".jpg", "image/png": ".png",
             "image/gif": ".gif", "image/webp": ".webp", "video/mp4": ".mp4"}

# Links that point at other Reddit pages rather than media
REDDIT_HOSTS = ("reddit.com", "redd.it", "reddit.app.link")


class RedditError(RuntimeError):
    pass


# ── Reddit API ────────────────────────────────────────────────────

class Reddit:
    """Reads listings from Reddit's JSON API, anonymously or with an app's OAuth token."""

    def __init__(self, client_id: str = "", client_secret: str = "",
                 username: str = "", password: str = "", verbose: bool = False):
        self.verbose = verbose
        self.token: Optional[str] = None
        if client_id and client_secret:
            self.token = self._get_token(client_id, client_secret, username, password)

    def _get_token(self, cid: str, secret: str, username: str, password: str) -> str:
        if username and password:
            data = {"grant_type": "password", "username": username, "password": password}
        else:
            data = {"grant_type": "client_credentials"}
        auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        req = urllib.request.Request(
            "https://www.reddit.com/api/v1/access_token",
            data=urllib.parse.urlencode(data).encode(),
            headers={"User-Agent": USER_AGENT, "Authorization": f"Basic {auth}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = json.load(resp)
        except urllib.error.HTTPError as e:
            raise RedditError(f"Reddit sign-in failed (HTTP {e.code}); check the app id and secret") from e
        if "access_token" not in body:
            raise RedditError(f"Reddit sign-in failed: {body.get('error', body)}")
        return body["access_token"]

    def get(self, path: str, params: dict) -> dict:
        params = {**params, "raw_json": 1}   # raw_json: URLs without &amp; escaping
        if self.token:
            url = f"https://oauth.reddit.com{path}?{urllib.parse.urlencode(params)}"
            headers = {"User-Agent": USER_AGENT, "Authorization": f"Bearer {self.token}"}
        else:
            url = f"https://www.reddit.com{path}.json?{urllib.parse.urlencode(params)}"
            headers = {"User-Agent": USER_AGENT, "Cookie": "over18=1"}

        for attempt in range(6):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    self._respect_rate_limit(resp.headers)
                    return json.load(resp)
            except urllib.error.HTTPError as e:
                if e.code == 429 or e.code >= 500:
                    wait = _retry_after(e.headers, default=5 * (attempt + 1))
                    print(f"  Reddit says slow down (HTTP {e.code}); waiting {wait:.0f}s…", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if e.code == 404:
                    raise RedditError("User not found (or the account is suspended / deleted)") from e
                if e.code == 403:
                    hint = "" if self.token else (
                        " Reddit may be blocking anonymous access: set REDDIT_CLIENT_ID and "
                        "REDDIT_CLIENT_SECRET (see the top of this script)."
                    )
                    raise RedditError(f"Access denied (HTTP 403).{hint}") from e
                raise RedditError(f"Reddit returned HTTP {e.code} for {path}") from e
            except urllib.error.URLError as e:
                if attempt == 5:
                    raise RedditError(f"Could not reach Reddit: {e.reason}") from e
                time.sleep(5)
        raise RedditError("Reddit kept refusing requests; try again later")

    @staticmethod
    def _respect_rate_limit(headers) -> None:
        try:
            remaining = float(headers.get("x-ratelimit-remaining", "10"))
            reset = float(headers.get("x-ratelimit-reset", "0"))
        except ValueError:
            return
        if remaining < 2 and reset > 0:
            print(f"  Rate limit reached; waiting {reset:.0f}s…", file=sys.stderr)
            time.sleep(reset + 1)

    def submissions(self, user: str, sort: str = "new", time_filter: str = "all",
                    pause: float = 1.0) -> Iterator[dict]:
        after = None
        while True:
            params = {"limit": 100, "sort": sort, "t": time_filter}
            if after:
                params["after"] = after
            listing = self.get(f"/user/{user}/submitted", params)
            data = listing.get("data") or {}
            for child in data.get("children") or []:
                if child.get("kind") == "t3":
                    yield child["data"]
            after = data.get("after")
            if not after:
                return
            time.sleep(pause)


def _retry_after(headers, default: float) -> float:
    for key in ("retry-after", "x-ratelimit-reset"):
        try:
            return max(float(headers.get(key)), 1.0)
        except (TypeError, ValueError):
            pass
    return default


# ── Finding the media in a post ──────────────────────────────────

@dataclass
class Media:
    url: str
    via_ytdlp: bool             # False: plain file download
    allow_generic: bool = False  # let yt-dlp's catch-all extractor handle it (e.g. raw HLS links)


def media_in_post(post: dict) -> list[Media]:
    """Every photo/video in a post, in order. Empty for text posts and article links."""
    # A crosspost carries its media on the original post
    if post.get("crosspost_parent_list"):
        post = post["crosspost_parent_list"][0]

    items = _gallery_media(post)
    if items:
        return items

    permalink = "https://www.reddit.com" + post.get("permalink", "")
    url = post.get("url_overridden_by_dest") or post.get("url") or ""
    host = urllib.parse.urlparse(url).netloc.lower()

    # Reddit-hosted video: yt-dlp fetches the best stream and merges the audio track
    if post.get("is_video") or host == "v.redd.it" or (post.get("secure_media") or {}).get("reddit_video"):
        return [Media(permalink, via_ytdlp=True)]

    if post.get("is_self") or not url:
        return []

    # Imgur ".gifv" is really an MP4
    if host.endswith("imgur.com") and url.lower().split("?")[0].endswith(".gifv"):
        return [Media(re.sub(r"\.gifv(\?.*)?$", ".mp4", url, flags=re.I), via_ytdlp=False)]

    if _ext_of(url) in MEDIA_EXTS or host == "i.redd.it":
        return [Media(url, via_ytdlp=False)]

    if any(host == h or host.endswith("." + h) for h in REDDIT_HOSTS):
        return []   # link to another Reddit thread

    # Everything else (Redgifs, YouTube, Imgur albums, Streamable, …): ask yt-dlp
    return [Media(url, via_ytdlp=True)]


def _gallery_media(post: dict) -> list[Media]:
    """Gallery posts, and images embedded in text posts, list their media in media_metadata."""
    meta = post.get("media_metadata") or {}
    if not meta:
        return []
    if post.get("gallery_data"):
        order = [it.get("media_id") for it in post["gallery_data"].get("items") or []]
    elif post.get("is_self") or post.get("is_gallery"):
        order = list(meta)
    else:
        return []

    items = []
    for media_id in order:
        m = meta.get(media_id) or {}
        if m.get("status") != "valid":
            continue   # removed / still processing
        kind, source = m.get("e"), m.get("s") or {}
        if kind == "Image":
            ext = MIME_EXTS.get(m.get("m", ""), "") or _ext_of(source.get("u", "")) or ".jpg"
            # i.redd.it serves the original upload; s.u is a recompressed preview
            items.append(Media(f"https://i.redd.it/{media_id}{ext}", via_ytdlp=False))
        elif kind == "AnimatedImage":
            url = source.get("mp4") or source.get("gif")
            if url:
                items.append(Media(url, via_ytdlp=False))
        elif kind == "RedditVideo":
            url = m.get("hlsUrl") or m.get("dashUrl")
            if url:
                items.append(Media(url, via_ytdlp=True, allow_generic=True))
    return items


def _ext_of(url: str) -> str:
    return os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()


# ── Downloading ──────────────────────────────────────────────────

class SkipMedia(Exception):
    """Nothing to download here and nothing to retry (unsupported link, removed image)."""


def download_direct(url: str, dest_base: str) -> list[str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code in (403, 404, 410):
            raise SkipMedia(f"gone (HTTP {e.code})") from e
        raise
    with resp:
        final_url = resp.geturl()
        if "removed.png" in final_url or final_url.rstrip("/").endswith("imgur.com"):
            raise SkipMedia("removed from Imgur")
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = _ext_of(final_url) or _ext_of(url)
        if ext not in MEDIA_EXTS:
            ext = MIME_EXTS.get(ctype) or mimetypes.guess_extension(ctype) or ""
        if ext == ".jpe":
            ext = ".jpg"
        if not (ctype.startswith(("image/", "video/")) or ext in MEDIA_EXTS):
            raise SkipMedia(f"not a photo or video ({ctype or 'unknown type'})")
        dest = dest_base + ext
        part = dest + ".part"
        with open(part, "wb") as out:
            shutil.copyfileobj(resp, out, 1024 * 1024)
    os.replace(part, dest)
    return [dest]


def download_ytdlp(media: Media, dest_base: str, args: argparse.Namespace) -> list[str]:
    import yt_dlp
    from yt_dlp.utils import DownloadError

    work = tempfile.mkdtemp(prefix=".ytdlp-", dir=os.path.dirname(dest_base))
    opts = {
        "outtmpl": os.path.join(work, "%(autonumber)03d.%(ext)s"),
        "quiet": not args.verbose,
        "no_warnings": not args.verbose,
        "noprogress": not args.verbose,
        # Prefer H.264 + AAC in MP4 so the file plays in every browser without transcoding
        "format": "bv*+ba/b",
        "format_sort": ["vcodec:h264", "res", "acodec:aac"],
        "merge_output_format": "mp4",
        "retries": 3,
        "socket_timeout": 30,
        "http_headers": {"User-Agent": USER_AGENT} if "redd" in media.url else {},
    }
    if not args.verbose:
        opts["logger"] = _QuietLogger()   # errors are reported by this script instead
    if not (media.allow_generic or args.generic):
        # The catch-all extractor would grab random embeds from news articles etc.
        opts["allowed_extractors"] = ["default", "-generic"]
    if args.cookies:
        opts["cookiefile"] = args.cookies
    if args.cookies_from_browser:
        opts["cookiesfrombrowser"] = (args.cookies_from_browser,)
    if not opts["http_headers"]:
        del opts["http_headers"]

    try:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([media.url])
        except DownloadError as e:
            msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
            if "Unsupported URL" in msg or "No video formats found" in msg or "no suitable" in msg.lower():
                raise SkipMedia("no video found at the link") from e
            if re.search(r"HTTP Error (404|410)|has been removed|not available|deleted", msg, re.I):
                raise SkipMedia(re.sub(r"^ERROR:\s*", "", msg)[:200]) from e
            raise

        files = sorted(f for f in os.listdir(work)
                       if not f.endswith((".part", ".ytdl")) and _ext_of(f) in MEDIA_EXTS)
        if not files:
            raise SkipMedia("yt-dlp finished but produced no photo or video")
        out = []
        for i, name in enumerate(files, 1):
            suffix = f"_{i:02d}" if len(files) > 1 else ""
            dest = dest_base + suffix + _ext_of(name)
            os.replace(os.path.join(work, name), dest)
            out.append(dest)
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


class _QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


# ── Naming & bookkeeping ─────────────────────────────────────────

def file_base(post: dict, out_dir: str, index: Optional[int]) -> str:
    date = datetime.fromtimestamp(post.get("created_utc", 0), tz=timezone.utc).strftime("%Y-%m-%d")
    title = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "", post.get("title") or "")
    title = re.sub(r"\s+", " ", title).strip().rstrip(".")
    title = title[:80].rstrip() or "untitled"
    name = f"{date}_{title}_{post['id']}"
    if index is not None:
        name += f"_{index:02d}"
    return os.path.join(out_dir, name)


def load_archive(path: str) -> set[str]:
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def add_to_archive(path: str, post_id: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(post_id + "\n")


def parse_user(value: str) -> str:
    value = value.strip()
    m = re.search(r"reddit\.com/(?:u|user)/([\w-]+)", value, re.I)
    if m:
        return m.group(1)
    value = re.sub(r"^/?u/", "", value, flags=re.I)
    if not re.fullmatch(r"[\w-]{2,30}", value):
        raise SystemExit(f"Not a Reddit username or profile link: {value!r}")
    return value


# ── Main ─────────────────────────────────────────────────────────

def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(
        description="Download every photo and video a Reddit user has posted.",
        epilog="Set REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET (and optionally REDDIT_USERNAME / "
               "REDDIT_PASSWORD) to use the official API if anonymous access is blocked.",
    )
    p.add_argument("user", help="username, u/username or profile link")
    p.add_argument("-o", "--output", help="folder to save into (default: ./reddit/USERNAME)")
    p.add_argument("--sort", default="new", choices=["new", "top", "hot", "controversial"],
                   help="order to walk the posts in (default: new)")
    p.add_argument("--time", default="all", choices=["hour", "day", "week", "month", "year", "all"],
                   help="time window for --sort top/controversial (default: all)")
    p.add_argument("--limit", type=int, default=0, help="stop after this many posts (default: all)")
    p.add_argument("--update", action="store_true",
                   help="stop at the first post that was already downloaded (for regular re-runs)")
    p.add_argument("--no-images", action="store_true", help="skip photos")
    p.add_argument("--no-videos", action="store_true", help="skip anything that goes through yt-dlp")
    p.add_argument("--generic", action="store_true",
                   help="let yt-dlp try any web page, not just sites it knows (can grab unrelated embeds)")
    p.add_argument("--cookies", metavar="FILE", help="cookies.txt for yt-dlp (age-restricted / private videos)")
    p.add_argument("--cookies-from-browser", metavar="BROWSER", help="let yt-dlp read cookies from a browser")
    p.add_argument("--dry-run", action="store_true", help="list what would be downloaded, download nothing")
    p.add_argument("--pause", type=float, default=1.0, help="seconds between Reddit page requests (default: 1)")
    p.add_argument("-v", "--verbose", action="store_true", help="show yt-dlp output")
    args = p.parse_args(argv)

    user = parse_user(args.user)
    out_dir = os.path.abspath(args.output or os.path.join("reddit", user))
    archive_path = os.path.join(out_dir, ARCHIVE_NAME)

    if not args.no_videos and not args.dry_run:
        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            print("yt-dlp isn't installed: run `pip install yt-dlp` (or use --no-videos).", file=sys.stderr)
            return 2
        if not shutil.which("ffmpeg"):
            print("Warning: ffmpeg not found; Reddit videos will be saved without sound.", file=sys.stderr)

    if not args.dry_run:
        os.makedirs(out_dir, exist_ok=True)
    archive = load_archive(archive_path)

    try:
        reddit = Reddit(os.environ.get("REDDIT_CLIENT_ID", ""), os.environ.get("REDDIT_CLIENT_SECRET", ""),
                        os.environ.get("REDDIT_USERNAME", ""), os.environ.get("REDDIT_PASSWORD", ""),
                        verbose=args.verbose)
    except RedditError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    print(f"Downloading media posted by u/{user} into {out_dir}")
    stats = {"posts": 0, "files": 0, "skipped": 0, "failed": 0, "already": 0}
    seen_ids: set[str] = set()

    try:
        for post in reddit.submissions(user, args.sort, args.time, args.pause):
            if args.limit and stats["posts"] >= args.limit:
                break
            post_id = post["id"]
            if post_id in seen_ids:
                continue
            seen_ids.add(post_id)
            stats["posts"] += 1

            if post_id in archive:
                stats["already"] += 1
                if args.update:
                    print("Reached posts that were already downloaded; stopping (--update).")
                    break
                continue

            media = media_in_post(post)
            if args.no_images:
                media = [m for m in media if m.via_ytdlp or _ext_of(m.url) in VIDEO_EXTS]
            if args.no_videos:
                media = [m for m in media if not m.via_ytdlp and _ext_of(m.url) not in VIDEO_EXTS]
            if not media:
                continue

            title = (post.get("title") or "")[:70]
            print(f"[{post_id}] {title}  ({len(media)} item{'s' if len(media) != 1 else ''})")
            if args.dry_run:
                for m in media:
                    print(f"    {'yt-dlp' if m.via_ytdlp else 'direct'}  {m.url}")
                continue

            ok = True
            mtime = float(post.get("created_utc") or 0)
            for i, m in enumerate(media, 1):
                base = file_base(post, out_dir, i if len(media) > 1 else None)
                try:
                    files = download_ytdlp(m, base, args) if m.via_ytdlp else download_direct(m.url, base)
                except SkipMedia as e:
                    stats["skipped"] += 1
                    print(f"    skipped {m.url}: {e}")
                    continue
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    ok = False
                    stats["failed"] += 1
                    print(f"    FAILED {m.url}: {e}", file=sys.stderr)
                    continue
                for f in files:
                    if mtime:
                        os.utime(f, (mtime, mtime))
                    stats["files"] += 1
                    print(f"    saved {os.path.basename(f)}")
            if ok:   # failed posts are retried on the next run
                add_to_archive(archive_path, post_id)
                archive.add(post_id)
    except RedditError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130

    print(f"\nDone: {stats['posts']} posts checked, {stats['files']} files saved, "
          f"{stats['already']} already downloaded, {stats['skipped']} skipped, {stats['failed']} failed.")
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
