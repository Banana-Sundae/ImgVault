"""Uploading media into the library: safe paths, folder creation and URL downloads.

Files are written straight into PHOTOS_DIR, in the same folder structure the
indexer reads, so an upload is just another file in the library. URL downloads
use yt-dlp (the maintained fork of youtube-dl) and run as background jobs that
the frontend polls for progress. A link to a Reddit profile becomes a job that
downloads everything that user has posted (see reddit_dl.py).
"""
import os
import re
import json
import time
import uuid
import shutil
import socket
import logging
import tempfile
import ipaddress
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Callable, Optional

import reddit_dl
from indexer import PHOTOS_DIR, ALL_EXTENSIONS

logger = logging.getLogger("snapvault.uploads")

# Downloads land here first and are moved into the library once complete, so the
# indexer never sees half-written files. Defaults to a folder in the transcode
# cache volume, which already exists in every install.
UPLOAD_TMP_DIR = os.environ.get(
    "UPLOAD_TMP_DIR",
    os.path.join(os.environ.get("TRANSCODE_DIR", "/data/transcoded"), "_downloads"),
)
MAX_CONCURRENT_DOWNLOADS = int(os.environ.get("IMGVAULT_MAX_DOWNLOADS", "2"))

_INVALID_NAME_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
_name_lock = threading.Lock()   # picking a free filename + renaming must not interleave


class UploadError(ValueError):
    """A request the user can fix (bad folder, unsupported file, ...)."""


class FolderBusyError(UploadError):
    """A Reddit profile is already being downloaded into the target folder."""


def _reject_local_host(hostname: str) -> None:
    """Block loopback/link-local/unspecified hosts to prevent SSRF against local services."""
    host = (hostname or "").strip().lower().rstrip(".")
    if not host or host in ("localhost", "ip6-localhost", "ip6-loopback"):
        raise UploadError("Downloads from local addresses are not allowed")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            raise UploadError("Downloads from local addresses are not allowed")
        return
    except ValueError:
        pass
    try:
        for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
                raise UploadError("Downloads from local addresses are not allowed")
    except socket.gaierror:
        pass


# ── Paths ─────────────────────────────────────────────────────────

def _photos_root() -> str:
    return os.path.realpath(PHOTOS_DIR)


def _clean_part(part: str) -> str:
    part = _INVALID_NAME_CHARS.sub("", part).strip()
    if not part or part in (".", "..") or part.startswith("."):
        raise UploadError(f"Invalid folder name: {part!r}")
    if len(part) > 120:
        raise UploadError("Folder name is too long")
    return part


def normalize_folder(folder: Optional[str]) -> str:
    """Turn a folder as the UI knows it into a clean path relative to PHOTOS_DIR.

    "", None and "Root" (what the indexer calls the top level) all mean the root.
    """
    if not folder or folder.strip() in ("", "/", "Root"):
        return ""
    parts = [p for p in folder.replace("\\", "/").split("/") if p.strip()]
    return "/".join(_clean_part(p) for p in parts)


def resolve_folder(folder: Optional[str], create: bool = False) -> tuple[str, str]:
    """Return (absolute path, relative path) for a library folder, refusing anything
    that would end up outside PHOTOS_DIR (including through symlinks)."""
    rel = normalize_folder(folder)
    root = _photos_root()
    target = os.path.realpath(os.path.join(root, rel)) if rel else root
    if os.path.commonpath([root, target]) != root:
        raise UploadError("Folder is outside the library")
    if create:
        os.makedirs(target, exist_ok=True)
    elif not os.path.isdir(target):
        raise UploadError(f"Folder does not exist: {rel or '/'}")
    return target, rel


def sanitize_filename(name: str) -> str:
    name = os.path.basename((name or "").replace("\\", "/"))
    name = _INVALID_NAME_CHARS.sub("_", name).strip().lstrip(".")
    if not name:
        raise UploadError("Missing file name")
    stem, ext = os.path.splitext(name)
    if ext.lower() not in ALL_EXTENSIONS:
        raise UploadError(f"Unsupported file type: {ext or 'no extension'}")
    return stem[:180].strip() + ext   # keep within filesystem limits


def _reserve_unique(dest_dir: str, filename: str) -> str:
    """Pick 'name.ext', 'name (1).ext', ... that does not exist yet. Call with _name_lock held."""
    stem, ext = os.path.splitext(filename)
    candidate = os.path.join(dest_dir, filename)
    n = 1
    while os.path.exists(candidate):
        candidate = os.path.join(dest_dir, f"{stem} ({n}){ext}")
        n += 1
    return candidate


def place_file(src: str, dest_dir: str, filename: str, mtime: Optional[float] = None) -> str:
    """Move a finished file into the library under a free name; returns its absolute path."""
    with _name_lock:
        final = _reserve_unique(dest_dir, filename)
        # Hold the name with an empty file so a parallel upload can't take it
        open(final, "xb").close()
    staged = None
    try:
        # Cross-filesystem shutil.move copies directly into `final`, which would expose a
        # partially written media file to scans. Stage into a hidden file in dest_dir first.
        if os.stat(src).st_dev != os.stat(dest_dir).st_dev:
            staged = temp_upload_path(dest_dir)
            shutil.copy2(src, staged)
            os.replace(staged, final)
            staged = None
            try:
                os.remove(src)
            except OSError:
                pass
        else:
            os.replace(src, final)
    except Exception:
        for p in (staged, final):
            if p:
                try:
                    os.remove(p)
                except OSError:
                    pass
        raise
    if mtime:
        try:
            os.utime(final, (mtime, mtime))
        except OSError:
            pass
    return final


def temp_upload_path(dest_dir: str) -> str:
    """Hidden, non-media name inside the target folder: the indexer skips it, and the
    final rename is on the same filesystem."""
    return os.path.join(dest_dir, f".imgvault-{uuid.uuid4().hex}.uploading")


def list_library_folders() -> list[str]:
    """Every folder under PHOTOS_DIR (including empty ones), relative, sorted. Hidden ones skipped."""
    root = _photos_root()
    folders: list[str] = []
    if not os.path.isdir(root):
        return folders
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        rel = os.path.relpath(dirpath, root)
        if rel != ".":
            folders.append(rel.replace(os.sep, "/"))
    return sorted(folders, key=str.lower)


def create_library_folder(parent: Optional[str], name: str) -> str:
    parent_abs, parent_rel = resolve_folder(parent)
    clean = _clean_part(name)
    target = os.path.join(parent_abs, clean)
    if os.path.exists(target):
        raise UploadError(f"A folder named “{clean}” already exists here")
    os.makedirs(target)
    return f"{parent_rel}/{clean}" if parent_rel else clean


def cleanup_stale_temp_files(max_age_hours: float = 24) -> None:
    """Remove leftovers of uploads that were interrupted (server restart, crash)."""
    cutoff = time.time() - max_age_hours * 3600
    root = _photos_root()
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in files:
            stale = f.startswith(".imgvault-") and f.endswith(".uploading")
            # interrupted Reddit profile downloads leave "name.jpg.part" next to their archive
            stale = stale or (f.endswith(".part") and reddit_dl.ARCHIVE_NAME in files)
            if stale:
                p = os.path.join(dirpath, f)
                try:
                    if os.path.getmtime(p) < cutoff:
                        os.remove(p)
                except OSError:
                    pass
    if os.path.isdir(UPLOAD_TMP_DIR):
        shutil.rmtree(UPLOAD_TMP_DIR, ignore_errors=True)


# ── Reddit login (browser cookies) ────────────────────────────────

def reddit_cookies_path() -> str:
    """Where the Reddit cookies added in the app are kept: next to the database, like
    auth.json (REDDIT_COOKIES_FILE overrides)."""
    return os.environ.get("REDDIT_COOKIES_FILE") or os.path.join(
        os.path.dirname(os.environ.get("DB_PATH", "/data/db/snapvault.db")), "reddit_cookies.txt")


def _reddit_meta_path() -> str:
    return os.path.join(os.path.dirname(reddit_cookies_path()), "reddit_login.json")


def _write_private(path: str, data: bytes) -> None:
    """Write a file readable only by its owner, atomically (the cookies are a login)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def reddit_login_status() -> dict:
    path = reddit_cookies_path()
    meta = {}
    try:
        with open(_reddit_meta_path(), encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        pass
    return {
        "signedIn": os.path.isfile(path),
        "user": meta.get("user"),
        "savedAt": meta.get("savedAt"),
        # App credentials in the environment take precedence over cookies
        "usingApiApp": bool(os.environ.get("REDDIT_CLIENT_ID") and os.environ.get("REDDIT_CLIENT_SECRET")),
    }


def save_reddit_cookies(text: str) -> dict:
    """Check an uploaded cookie export and keep it. Raises UploadError with what to fix."""
    try:
        jar = reddit_dl.parse_cookies(text)
    except reddit_dl.CookieError as e:
        raise UploadError(str(e))
    if not reddit_dl.has_login_cookie(jar):
        raise UploadError("These cookies don't include a Reddit login. Sign in on reddit.com "
                          "in your browser first, then export the cookies again.")
    user = None
    try:
        user = reddit_dl.Reddit(cookies=jar).whoami()
        if user is None:
            raise UploadError("Reddit says these cookies aren't signed in (they may have expired). "
                              "Sign in on reddit.com again, then export the cookies again.")
    except UploadError:
        raise
    except Exception as e:   # Reddit unreachable right now: keep them, they're checked on use
        logger.warning(f"Could not check the Reddit login: {e}")

    reddit_dl.save_cookie_jar_atomic(jar, reddit_cookies_path())
    _write_private(_reddit_meta_path(), json.dumps(
        {"user": user, "savedAt": datetime.now().isoformat(timespec="seconds")}).encode())
    logger.info(f"Reddit login saved{f' (u/{user})' if user else ''}")
    return reddit_login_status()


def remove_reddit_cookies() -> None:
    with reddit_dl._cookie_file_lock:
        for path in (reddit_cookies_path(), _reddit_meta_path()):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass


# ── URL download jobs ─────────────────────────────────────────────

class _Cancelled(Exception):
    pass


class DownloadJob:
    def __init__(
        self,
        url: str,
        folder_abs: str,
        folder_rel: str,
        reddit_user: Optional[str] = None,
        max_age_days: Optional[float] = None,
        media_type: str = "all",
        subscription_id: Optional[str] = None,
    ):
        self.id = uuid.uuid4().hex[:12]
        # Set when the job was started by a folder's Reddit schedule rather than by hand
        self.subscription_id = subscription_id
        self.url = url
        self.kind = "reddit" if reddit_user else "link"
        self.reddit_user = reddit_user
        self.max_age_days = max_age_days
        self.media_type = media_type
        self.reddit: Optional[reddit_dl.ProfileDownloader] = None   # live progress of a profile job
        self.folder_abs = folder_abs
        self.folder = folder_rel
        self.status = "queued"           # queued | downloading | processing | done | error | cancelled
        self.progress = 0.0               # 0..1
        self.downloaded_bytes = 0
        self.total_bytes: Optional[int] = None
        self.speed: Optional[float] = None
        self.eta: Optional[int] = None
        self.title: Optional[str] = None
        self.error: Optional[str] = None
        self.photo_ids: list[str] = []
        self.files: list[str] = []
        self.created = time.time()
        self.finished: Optional[float] = None
        self.cancel_requested = False

    def to_dict(self) -> dict:
        reddit = None
        if self.kind == "reddit":
            stats = self.reddit.stats if self.reddit else {}
            reddit = {
                "user": self.reddit_user,
                "postsChecked": stats.get("posts", 0),
                "filesSaved": stats.get("files", 0),
                "alreadyDownloaded": stats.get("already", 0),
                "skipped": stats.get("skipped", 0),
                "failed": stats.get("failed", 0),
                "duplicates": stats.get("duplicates", 0),
                "current": self.reddit.current if self.reddit else None,
                "maxAgeDays": self.max_age_days,
                "mediaType": self.media_type,
                "scheduled": bool(self.subscription_id),
            }
        return {
            "id": self.id,
            "kind": self.kind,
            "reddit": reddit,
            "url": self.url,
            "folder": self.folder,
            "status": self.status,
            "progress": round(self.progress, 4),
            "downloadedBytes": self.downloaded_bytes,
            "totalBytes": self.total_bytes,
            "speed": self.speed,
            "eta": self.eta,
            "title": self.title,
            "error": self.error,
            # A profile can bring thousands of files; the list only needs the latest
            "photoIds": self.photo_ids[-50:],
            "files": self.files[-50:],
            "createdAt": datetime.fromtimestamp(self.created).isoformat(),
        }


class DownloadManager:
    """Runs yt-dlp downloads in a small thread pool and keeps their status for polling."""

    def __init__(self, on_file_ready: Callable[[str], Optional[str]],
                 find_library_copy: Optional[Callable[[str], Optional[str]]] = None):
        # on_file_ready(abs_path) indexes the file and returns its photo id
        self._on_file_ready = on_file_ready
        # find_library_copy(abs_path) → library path of a file with the same content, or None
        self._find_library_copy = find_library_copy
        self._jobs: dict[str, DownloadJob] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_DOWNLOADS, thread_name_prefix="download")

    def start(
        self,
        url: str,
        folder: Optional[str],
        user_subfolder: bool = True,
        max_age_days: Optional[int] = None,
        media_type: str = "all",
    ) -> DownloadJob:
        url = (url or "").strip()
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise UploadError("Enter a full http:// or https:// link")
        _reject_local_host(parsed.hostname or "")
        if media_type not in ("all", "videos", "images"):
            raise UploadError("Invalid media filter")
        if max_age_days is not None and (max_age_days < 1 or max_age_days > 36500):
            raise UploadError("Recent days filter must be between 1 and 36500")
        reddit_user = reddit_dl.profile_user_from_url(url)
        if reddit_user:
            folder_abs, folder_rel = (self.reddit_folder(folder, reddit_user) if user_subfolder
                                      else resolve_folder(folder))
            return self._submit(DownloadJob(url, folder_abs, folder_rel, reddit_user,
                                            max_age_days=max_age_days, media_type=media_type))
        folder_abs, folder_rel = resolve_folder(folder)
        return self._submit(DownloadJob(url, folder_abs, folder_rel))

    def start_reddit(self, user: str, folder: str, max_age_days: Optional[float] = None,
                     media_type: str = "all", subscription_id: Optional[str] = None) -> DownloadJob:
        """Download a Reddit user's posts straight into an existing library folder (used by
        the per-folder schedules). Shows up in the jobs list like any other download."""
        folder_abs, folder_rel = resolve_folder(folder)
        return self._submit(DownloadJob(
            f"https://www.reddit.com/user/{user}/", folder_abs, folder_rel, user,
            max_age_days=max_age_days, media_type=media_type, subscription_id=subscription_id,
        ))

    def _submit(self, job: DownloadJob) -> DownloadJob:
        with self._lock:
            self._prune()
            if job.kind == "reddit" and any(
                j.kind == "reddit" and j.folder_abs == job.folder_abs and not j.finished
                for j in self._jobs.values()
            ):
                raise FolderBusyError("A Reddit profile is already being downloaded into that folder")
            self._jobs[job.id] = job
        self._pool.submit(self._run, job)
        return job

    @staticmethod
    def reddit_folder(folder: Optional[str], user: str) -> tuple[str, str]:
        """A profile goes into a folder named after the user, inside the chosen folder
        (or the chosen folder itself if it already is that user's folder)."""
        parent_abs, parent_rel = resolve_folder(folder)
        if parent_rel and parent_rel.split("/")[-1].lower() == user.lower():
            return parent_abs, parent_rel
        # Reuse an existing folder for this user whatever its case, so re-runs only add new posts
        name = user
        for entry in os.listdir(parent_abs):
            if entry.lower() == user.lower() and os.path.isdir(os.path.join(parent_abs, entry)):
                name = entry
                break
        rel = f"{parent_rel}/{name}" if parent_rel else name
        return resolve_folder(rel, create=True)

    def get(self, job_id: str) -> Optional[DownloadJob]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self) -> "list[DownloadJob]":
        with self._lock:
            self._prune()
            return sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)

    def cancel_or_dismiss(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            if job.status in ("queued", "downloading", "processing"):
                job.cancel_requested = True
                if job.status == "queued":
                    job.status = "cancelled"
                    job.finished = time.time()
            else:
                self._jobs.pop(job_id, None)
            return True

    def _prune(self) -> None:
        """Forget finished jobs after an hour."""
        cutoff = time.time() - 3600
        for jid in [j.id for j in self._jobs.values() if j.finished and j.finished < cutoff]:
            self._jobs.pop(jid, None)

    # -- worker --

    def _run(self, job: DownloadJob) -> None:
        with self._lock:
            if job.cancel_requested:
                job.status = "cancelled"
                job.finished = job.finished or time.time()
                return
            job.status = "downloading"
        os.makedirs(UPLOAD_TMP_DIR, exist_ok=True)
        work_dir = tempfile.mkdtemp(prefix=f"{job.id}-", dir=UPLOAD_TMP_DIR)
        if job.kind == "reddit":
            try:
                self._run_reddit(job, work_dir)
            finally:
                job.finished = time.time()
                shutil.rmtree(work_dir, ignore_errors=True)
            return
        try:
            files, info = self._download(job, work_dir)
            if job.cancel_requested:
                raise _Cancelled()
            job.status = "processing"
            mtime = _info_timestamp(info)
            for path in files:
                final = place_file(path, job.folder_abs, _library_name(path, info), mtime)
                rel = os.path.relpath(final, _photos_root()).replace(os.sep, "/")
                job.files.append(rel)
                try:
                    photo_id = self._on_file_ready(final)
                    if photo_id:
                        job.photo_ids.append(photo_id)
                except Exception as e:   # file is in the library; the next scan will pick it up
                    logger.warning(f"Indexing downloaded file failed for {rel}: {e}")
            job.progress = 1.0
            job.status = "done"
            logger.info(f"Downloaded {job.url} → {', '.join(job.files)}")
        except _Cancelled:
            job.status = "cancelled"
        except UploadError as e:
            job.status, job.error = "error", str(e)
        except Exception as e:
            job.status, job.error = "error", _friendly_error(e)
            logger.warning(f"Download failed for {job.url}: {e}")
        finally:
            job.finished = time.time()
            shutil.rmtree(work_dir, ignore_errors=True)

    def _run_reddit(self, job: DownloadJob, work_dir: str) -> None:
        """Download every photo/video the user has posted, indexing each file as it lands.
        Posts already downloaded into this folder (listed in its .reddit-archive.txt) are skipped."""
        job.title = f"u/{job.reddit_user}"

        def on_file(path: str) -> None:
            job.files.append(os.path.relpath(path, _photos_root()).replace(os.sep, "/"))
            try:
                photo_id = self._on_file_ready(path)
                if photo_id:
                    job.photo_ids.append(photo_id)
            except Exception as e:   # the file is in the library; the next scan picks it up
                logger.warning(f"Indexing downloaded file failed for {path}: {e}")

        def log(msg: str, is_error: bool = False) -> None:
            if is_error:
                logger.warning(f"Reddit u/{job.reddit_user}: {msg.strip()}")

        job.reddit = reddit_dl.ProfileDownloader(
            job.reddit_user, job.folder_abs,
            reddit_dl.Options(
                images=job.media_type in ("all", "images"),
                videos=job.media_type in ("all", "videos"),
                max_age_days=job.max_age_days,
                work_dir=work_dir,
                reddit_cookies=reddit_cookies_path() if os.path.isfile(reddit_cookies_path()) else None,
            ),
            log=log, on_file=on_file, should_cancel=lambda: job.cancel_requested,
            find_duplicate=self._library_copy,
        )
        try:
            stats = job.reddit.run()
            job.progress = 1.0
            if stats["files"] == 0 and stats["failed"] and not stats["already"]:
                job.status, job.error = "error", "Nothing could be downloaded; check the server log"
            else:
                job.status = "done"
            logger.info(f"Reddit u/{job.reddit_user} → {job.folder}: {stats}")
        except reddit_dl.Cancelled:
            job.status = "cancelled"
        except reddit_dl.RedditError as e:
            job.status, job.error = "error", str(e)
        except Exception as e:
            job.status, job.error = "error", _friendly_error(e)
            logger.warning(f"Reddit download failed for u/{job.reddit_user}: {e}")

    def _library_copy(self, path: str) -> Optional[str]:
        return self._find_library_copy(path) if self._find_library_copy else None

    def _download(self, job: DownloadJob, work_dir: str) -> tuple[list[str], dict]:
        import yt_dlp
        from yt_dlp.utils import DownloadError, UnsupportedError

        def progress_hook(d: dict) -> None:
            if job.cancel_requested:
                raise _Cancelled()
            if d.get("status") == "downloading":
                done = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                job.downloaded_bytes = done
                job.total_bytes = int(total) if total else None
                job.speed = d.get("speed")
                job.eta = d.get("eta")
                if total:
                    # Separate video + audio streams are downloaded one after another;
                    # never let the bar go backwards.
                    job.progress = max(job.progress, min(done / total, 0.99))
            elif d.get("status") == "finished":
                job.progress = max(job.progress, 0.99)

        def postprocessor_hook(d: dict) -> None:
            if job.cancel_requested:
                raise _Cancelled()
            if d.get("status") == "started":
                job.status = "processing"

        opts = {
            "outtmpl": os.path.join(work_dir, "%(title).150B [%(id)s].%(ext)s"),
            "windowsfilenames": True,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            # Prefer H.264 + AAC in MP4 so the file plays in every browser without transcoding
            "format": "bv*+ba/b",
            "format_sort": ["vcodec:h264", "res", "acodec:aac"],
            "merge_output_format": "mp4",
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "socket_timeout": 30,
            "retries": 3,
        }

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(job.url, download=True) or {}
                job.title = info.get("title")
        except _Cancelled:
            raise
        except (DownloadError, UnsupportedError):
            if job.cancel_requested:   # yt-dlp may wrap the exception our hook raised
                raise _Cancelled()
            # yt-dlp doesn't handle plain links to images; fetch those directly
            if _looks_like_direct_media(job.url):
                return [self._direct_download(job, work_dir)], {}
            raise

        files = [
            os.path.join(work_dir, f) for f in sorted(os.listdir(work_dir))
            if os.path.splitext(f)[1].lower() in ALL_EXTENSIONS
        ]
        if not files:
            raise UploadError("The download finished, but it isn't a photo or video format ImgVault supports")
        return files, info

    def _direct_download(self, job: DownloadJob, work_dir: str) -> str:
        name = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(job.url).path))
        name = sanitize_filename(name)
        dest = os.path.join(work_dir, name)
        req = urllib.request.Request(job.url, headers={"User-Agent": "Mozilla/5.0 (ImgVault)"})
        with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as out:
            total = resp.headers.get("Content-Length")
            job.total_bytes = int(total) if total and total.isdigit() else None
            job.title = name
            while True:
                if job.cancel_requested:
                    raise _Cancelled()
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                job.downloaded_bytes += len(chunk)
                if job.total_bytes:
                    job.progress = min(job.downloaded_bytes / job.total_bytes, 0.99)
        return dest


def _library_name(path: str, info: dict) -> str:
    """'Title [id].mp4' — or just 'name.mp4' for a plain file link, where title and id are the same."""
    name = os.path.basename(path)
    vid = info.get("id")
    if vid and info.get("title") == vid:
        name = name.replace(f" [{vid}]", "", 1)
    return sanitize_filename(name)


def _looks_like_direct_media(url: str) -> bool:
    path = urllib.parse.urlparse(url).path
    return os.path.splitext(path)[1].lower() in ALL_EXTENSIONS


def _info_timestamp(info: dict) -> Optional[float]:
    """Give the file the date the media was published, so it sorts sensibly in the timeline."""
    ts = info.get("timestamp") or info.get("release_timestamp")
    if ts:
        return float(ts)
    for key in ("upload_date", "release_date"):
        val = info.get(key)
        if val and len(str(val)) == 8:
            try:
                return datetime.strptime(str(val), "%Y%m%d").timestamp()
            except ValueError:
                pass
    return None


def _friendly_error(e: Exception) -> str:
    msg = str(e)
    msg = re.sub(r"\x1b\[[0-9;]*m", "", msg)          # colour codes
    msg = re.sub(r"^ERROR:\s*", "", msg)
    msg = re.sub(r"^\[[\w:]+\] [^:]*: ", "", msg)                  # "[youtube] abc123: "
    msg = re.sub(r";?\s*please report this issue.*$", "", msg, flags=re.S)
    msg = re.sub(r"\s*\(caused by .*\)$", "", msg, flags=re.S)
    if "Unsupported URL" in msg:
        return "This link isn't supported. Try a link to the video's own page."
    return msg[:400] or e.__class__.__name__
