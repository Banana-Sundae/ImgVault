#!/usr/bin/env python3
"""Download every photo and video a Reddit user has posted.

Used by the upload portal (paste a profile link under "From link") and by the
command-line wrapper scripts/reddit_download.py:

    python scripts/reddit_download.py USERNAME [-o OUTPUT_DIR] [options]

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

Duplicates: crossposts and repeat posts of the same upload or link are downloaded
once, and a file whose exact content is already in the output folder (in ImgVault:
anywhere in the library) is not kept.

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
from typing import Callable, Iterator, Optional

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
    key: str = ""               # identifies the media itself, whichever post links to it

    def __post_init__(self):
        if not self.key:
            self.key = media_key(self.url)


_TRACKING_PARAMS = re.compile(r"^(utm_\w+|ref|ref_src|ref_source|si|share_id|feature)$", re.I)


def media_key(url: str) -> str:
    """A stable name for the file behind a link, so a crosspost or repost of the same
    upload is recognised: i.redd.it/abc.jpg, preview.redd.it/abc.jpg?width=… → reddit:abc."""
    u = urllib.parse.urlparse(url)
    host = re.sub(r"^(www|old|new|m|i|preview|external-preview)\.", "", u.netloc.lower())
    stem = os.path.splitext(u.path.rstrip("/").split("/")[-1])[0]
    if host == "redd.it" and stem:
        return f"reddit:{stem}"
    if host == "v.redd.it" and stem:
        return f"vreddit:{stem}"
    if host == "imgur.com" and stem and re.fullmatch(r"\w{5,8}", stem) and "/" not in u.path.strip("/"):
        return f"imgur:{stem}"
    query = urllib.parse.urlencode(sorted(
        (k, v) for k, v in urllib.parse.parse_qsl(u.query) if not _TRACKING_PARAMS.match(k)
    ))
    return f"url:{host}{u.path.rstrip('/')}" + (f"?{query}" if query else "")


def _reddit_video_id(post: dict) -> str:
    for url in (post.get("url_overridden_by_dest"), post.get("url"),
                ((post.get("secure_media") or post.get("media") or {}).get("reddit_video") or {}).get("fallback_url")):
        m = re.search(r"v\.redd\.it/(\w+)", url or "")
        if m:
            return m.group(1)
    return post.get("id", "")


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
        return [Media(permalink, via_ytdlp=True, key=f"vreddit:{_reddit_video_id(post)}")]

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
                items.append(Media(url, via_ytdlp=False, key=f"reddit:{media_id}"))
        elif kind == "RedditVideo":
            url = m.get("hlsUrl") or m.get("dashUrl")
            if url:
                items.append(Media(url, via_ytdlp=True, allow_generic=True, key=f"reddit:{media_id}"))
    return items


def _ext_of(url: str) -> str:
    return os.path.splitext(urllib.parse.urlparse(url).path)[1].lower()




def reddit_from_env(verbose: bool = False) -> Reddit:
    """Anonymous, or signed in with the app credentials in REDDIT_CLIENT_ID / _SECRET (etc.)."""
    return Reddit(os.environ.get("REDDIT_CLIENT_ID", ""), os.environ.get("REDDIT_CLIENT_SECRET", ""),
                  os.environ.get("REDDIT_USERNAME", ""), os.environ.get("REDDIT_PASSWORD", ""),
                  verbose=verbose)


# ── Downloading ──────────────────────────────────────────────────

class SkipMedia(Exception):
    """Nothing to download here and nothing to retry (unsupported link, removed image)."""


class Cancelled(Exception):
    pass


@dataclass
class Options:
    images: bool = True
    videos: bool = True
    generic: bool = False        # let yt-dlp try any web page, not just sites it knows
    update: bool = False         # stop at the first post that was already downloaded
    limit: int = 0               # stop after this many posts (0 = all)
    sort: str = "new"
    time_filter: str = "all"
    pause: float = 1.0           # seconds between Reddit page requests
    cookies: Optional[str] = None
    cookies_from_browser: Optional[str] = None
    verbose: bool = False
    dry_run: bool = False
    # Where yt-dlp assembles files before they are moved into place. Default: a hidden
    # folder inside the output folder. ImgVault passes its own temp dir, so the indexer
    # never sees half-merged videos.
    work_dir: Optional[str] = None


class _QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


class ProfileDownloader:
    """Walks a user's submissions and saves their media into out_dir.

    Progress is readable while it runs: .stats, .current (title of the post being
    downloaded) and .files (paths saved so far). Hooks:
      log(msg, is_error)   – one line of progress text
      on_file(path)        – a finished file is in place (ImgVault indexes it here)
      should_cancel()      – checked between and during downloads
      find_duplicate(path) – extra place to look for a file with exactly the same content
                             (ImgVault checks the whole library); out_dir itself is
                             always checked. A duplicate new file is deleted.

    Duplicates are avoided twice over: media already downloaded through another post
    (crossposts, the same link posted again) is skipped before downloading, and a file
    whose content is already there (re-uploads) is deleted right after.
    """

    def __init__(self, user: str, out_dir: str, opts: Optional[Options] = None, *,
                 reddit: Optional[Reddit] = None,
                 log: Optional[Callable[[str, bool], None]] = None,
                 on_file: Optional[Callable[[str], None]] = None,
                 should_cancel: Optional[Callable[[], bool]] = None,
                 find_duplicate: Optional[Callable[[str], Optional[str]]] = None):
        self.user = user
        self.out_dir = out_dir
        self.opts = opts or Options()
        self._reddit = reddit
        self._log = log or (lambda msg, err=False: None)
        self._on_file = on_file or (lambda path: None)
        self._should_cancel = should_cancel or (lambda: False)
        self._folder_index = FolderContentIndex(out_dir)
        self._find_elsewhere = find_duplicate
        self.archive_path = os.path.join(out_dir, ARCHIVE_NAME)
        self.stats = {"posts": 0, "files": 0, "skipped": 0, "failed": 0, "already": 0, "duplicates": 0}
        self.current: Optional[str] = None
        self.files: list[str] = []

    def _check_cancel(self) -> None:
        if self._should_cancel():
            raise Cancelled()

    def run(self) -> dict:
        """Download everything; returns the stats. Raises RedditError or Cancelled."""
        o = self.opts
        if not o.dry_run:
            os.makedirs(self.out_dir, exist_ok=True)
        archive = self._archive = load_archive(self.archive_path)
        reddit = self._reddit or reddit_from_env(o.verbose)
        seen: set[str] = set()

        for post in reddit.submissions(self.user, o.sort, o.time_filter, o.pause):
            self._check_cancel()
            if o.limit and self.stats["posts"] >= o.limit:
                break
            post_id = post["id"]
            if post_id in seen:
                continue
            seen.add(post_id)
            self.stats["posts"] += 1

            if post_id in archive:
                self.stats["already"] += 1
                if o.update:
                    self._log("Reached posts that were already downloaded; stopping.", False)
                    break
                continue

            media = media_in_post(post)
            if not o.images:
                media = [m for m in media if m.via_ytdlp or _ext_of(m.url) in VIDEO_EXTS]
            if not o.videos:
                media = [m for m in media if not m.via_ytdlp and _ext_of(m.url) not in VIDEO_EXTS]
            if not media:
                continue

            title = (post.get("title") or "")[:70]
            self.current = title or post_id
            self._log(f"[{post_id}] {title}  ({len(media)} item{'s' if len(media) != 1 else ''})", False)
            if o.dry_run:
                for m in media:
                    self._log(f"    {'yt-dlp' if m.via_ytdlp else 'direct'}  {m.url}", False)
                continue

            if self._download_post(post, media):   # failed posts are retried on the next run
                self._remember(post_id)

        self.current = None
        return self.stats

    def _download_post(self, post: dict, media: list[Media]) -> bool:
        ok = True
        mtime = float(post.get("created_utc") or 0)
        for i, m in enumerate(media, 1):
            self._check_cancel()
            if f"m:{m.key}" in self._archive:
                self.stats["duplicates"] += 1
                self._log(f"    already downloaded through another post: {m.url}", False)
                continue
            base = file_base(post, self.out_dir, i if len(media) > 1 else None)
            try:
                files = self._download_ytdlp(m, base) if m.via_ytdlp else self._download_direct(m.url, base)
            except SkipMedia as e:
                self.stats["skipped"] += 1
                self._log(f"    skipped {m.url}: {e}", False)
                continue
            except (Cancelled, KeyboardInterrupt):
                raise
            except Exception as e:
                ok = False
                self.stats["failed"] += 1
                self._log(f"    FAILED {m.url}: {_clean_error(e)}", True)
                continue
            for f in files:
                existing = None
                try:
                    existing = self._folder_index.find(f) or (
                        self._find_elsewhere(f) if self._find_elsewhere else None)
                except Exception as e:
                    self._log(f"    duplicate check failed for {os.path.basename(f)}: {e}", True)
                if existing:
                    os.remove(f)
                    self.stats["duplicates"] += 1
                    self._log(f"    duplicate of {existing}, not kept", False)
                    continue
                if mtime:
                    try:
                        os.utime(f, (mtime, mtime))
                    except OSError:
                        pass
                self.stats["files"] += 1
                self.files.append(f)
                self._folder_index.add(f)
                self._log(f"    saved {os.path.basename(f)}", False)
                self._on_file(f)
            self._remember(f"m:{m.key}")
        return ok

    def _remember(self, entry: str) -> None:
        if entry not in self._archive:
            add_to_archive(self.archive_path, entry)
            self._archive.add(entry)

    def _download_direct(self, url: str, dest_base: str) -> list[str]:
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
            part = dest + ".part"   # not a media extension, so the indexer ignores it
            try:
                with open(part, "wb") as out:
                    while True:
                        self._check_cancel()
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
            except BaseException:
                try:
                    os.remove(part)
                except OSError:
                    pass
                raise
        os.replace(part, dest)
        return [dest]

    def _download_ytdlp(self, media: Media, dest_base: str) -> list[str]:
        import yt_dlp
        from yt_dlp.utils import DownloadError

        o = self.opts
        parent = o.work_dir or os.path.dirname(dest_base)
        os.makedirs(parent, exist_ok=True)
        work = tempfile.mkdtemp(prefix=".ytdlp-", dir=parent)

        def hook(_d: dict) -> None:
            if self._should_cancel():
                raise Cancelled()

        opts = {
            "outtmpl": os.path.join(work, "%(autonumber)03d.%(ext)s"),
            "quiet": not o.verbose,
            "no_warnings": not o.verbose,
            "noprogress": not o.verbose,
            # Prefer H.264 + AAC in MP4 so the file plays in every browser without transcoding
            "format": "bv*+ba/b",
            "format_sort": ["vcodec:h264", "res", "acodec:aac"],
            "merge_output_format": "mp4",
            "retries": 3,
            "socket_timeout": 30,
            "progress_hooks": [hook],
            "postprocessor_hooks": [hook],
        }
        if "redd" in media.url:
            opts["http_headers"] = {"User-Agent": USER_AGENT}
        if not o.verbose:
            opts["logger"] = _QuietLogger()   # errors are reported by us instead
        if not (media.allow_generic or o.generic):
            # The catch-all extractor would grab random embeds from news articles etc.
            opts["allowed_extractors"] = ["default", "-generic"]
        if o.cookies:
            opts["cookiefile"] = o.cookies
        if o.cookies_from_browser:
            opts["cookiesfrombrowser"] = (o.cookies_from_browser,)

        try:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([media.url])
            except DownloadError as e:
                self._check_cancel()   # yt-dlp may wrap the exception our hook raised
                msg = _clean_error(e)
                if "Unsupported URL" in msg or "No video formats found" in msg or "no suitable" in msg.lower():
                    raise SkipMedia("no video found at the link") from e
                if re.search(r"HTTP Error (404|410)|has been removed|not available|deleted", msg, re.I):
                    raise SkipMedia(msg[:200]) from e
                raise

            names = sorted(f for f in os.listdir(work)
                           if not f.endswith((".part", ".ytdl")) and _ext_of(f) in MEDIA_EXTS)
            if not names:
                raise SkipMedia("yt-dlp finished but produced no photo or video")
            out = []
            for i, name in enumerate(names, 1):
                suffix = f"_{i:02d}" if len(names) > 1 else ""
                dest = dest_base + suffix + _ext_of(name)
                shutil.move(os.path.join(work, name), dest)   # work dir may be on another disk
                out.append(dest)
            return out
        finally:
            shutil.rmtree(work, ignore_errors=True)


def _clean_error(e: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e))
    return re.sub(r"^ERROR:\s*", "", msg).strip() or e.__class__.__name__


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


class FolderContentIndex:
    """Finds a file in a folder with exactly the same content as a new one. Only file sizes
    are read up front; contents are compared only when sizes match."""

    def __init__(self, folder: str):
        self.folder = folder
        self._by_size: Optional[dict[int, list[str]]] = None

    def _load(self) -> dict[int, list[str]]:
        if self._by_size is None:
            self._by_size = {}
            if os.path.isdir(self.folder):
                for entry in os.scandir(self.folder):
                    if entry.is_file() and _ext_of(entry.name) in MEDIA_EXTS:
                        self._by_size.setdefault(entry.stat().st_size, []).append(entry.path)
        return self._by_size

    def add(self, path: str) -> None:
        bucket = self._load().setdefault(os.path.getsize(path), [])
        if path not in bucket:
            bucket.append(path)

    def find(self, path: str) -> Optional[str]:
        for other in self._load().get(os.path.getsize(path), []):
            if other != path and os.path.exists(other) and same_content(path, other):
                return os.path.basename(other)
        return None


def same_content(a: str, b: str) -> bool:
    import filecmp
    return filecmp.cmp(a, b, shallow=False)


# The archive is a text file with one entry per line: a post id for each finished post,
# and "m:<media key>" for each photo/video handled (so other posts linking it are skipped).
def load_archive(path: str) -> set[str]:
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def add_to_archive(path: str, post_id: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(post_id + "\n")


_PROFILE_URL = re.compile(
    r"^(?:https?://)?(?:[\w-]+\.)?reddit\.com/(?:u|user)/([\w-]{2,30})/?(?:(?:submitted|posts|overview)/?)?(?:[?#].*)?$",
    re.I,
)


def profile_user_from_url(url: str) -> Optional[str]:
    """The username if url is a link to a Reddit profile (not to a single post), else None."""
    m = _PROFILE_URL.match((url or "").strip())
    return m.group(1) if m else None


def parse_user(value: str) -> str:
    value = value.strip()
    m = re.search(r"reddit\.com/(?:u|user)/([\w-]+)", value, re.I)
    if m:
        return m.group(1)
    value = re.sub(r"^/?u/", "", value, flags=re.I)
    if not re.fullmatch(r"[\w-]{2,30}", value):
        raise ValueError(f"Not a Reddit username or profile link: {value!r}")
    return value


# ── Command line ─────────────────────────────────────────────────

def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="reddit_download.py",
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

    try:
        user = parse_user(args.user)
    except ValueError as e:
        p.error(str(e))
    out_dir = os.path.abspath(args.output or os.path.join("reddit", user))

    if not args.no_videos and not args.dry_run:
        try:
            import yt_dlp  # noqa: F401
        except ImportError:
            print("yt-dlp isn't installed: run `pip install yt-dlp` (or use --no-videos).", file=sys.stderr)
            return 2
        if not shutil.which("ffmpeg"):
            print("Warning: ffmpeg not found; Reddit videos will be saved without sound.", file=sys.stderr)

    opts = Options(
        images=not args.no_images, videos=not args.no_videos, generic=args.generic,
        update=args.update, limit=args.limit, sort=args.sort, time_filter=args.time,
        pause=args.pause, cookies=args.cookies, cookies_from_browser=args.cookies_from_browser,
        verbose=args.verbose, dry_run=args.dry_run,
    )

    def log(msg: str, is_error: bool = False) -> None:
        print(msg, file=sys.stderr if is_error else sys.stdout, flush=True)

    print(f"Downloading media posted by u/{user} into {out_dir}")
    dl = ProfileDownloader(user, out_dir, opts, log=log)
    try:
        stats = dl.run()
    except RedditError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130

    print(f"\nDone: {stats['posts']} posts checked, {stats['files']} files saved, "
          f"{stats['already']} already downloaded, {stats['duplicates']} duplicates skipped, "
          f"{stats['skipped']} unavailable, {stats['failed']} failed.")
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
