"""Keeping library folders in sync with a Reddit user's posts, on a schedule.

A folder can be linked to a Reddit profile and given a frequency (every 6 hours,
daily or weekly). When a folder is due, its new posts are downloaded through the
normal DownloadManager, so the run shows up in Upload → downloads like any other
Reddit job and reuses the same duplicate checks and per-file indexing.

Runs are kept light for a server with spinning disks:
  * only one scheduled run at a time, with a pause between runs;
  * nothing starts while a library scan (the indexer) is running;
  * after the first run, only posts newer than the last successful run (plus a
    two-day overlap) are fetched, so a run is usually one or two listing pages;
    the folder's .reddit-archive.txt skips anything already downloaded.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from typing import Callable, Optional

import database as db
import reddit_dl
import uploads

logger = logging.getLogger("snapvault.reddit_schedule")

FREQUENCIES = {"6h": 6 * 3600, "daily": 24 * 3600, "weekly": 7 * 24 * 3600}
MEDIA_TYPES = ("all", "videos", "images")

POLL_SECONDS = 60
STARTUP_DELAY_SECONDS = 120     # let the startup scan get going first
PAUSE_BETWEEN_RUNS = 30         # breathing room for the disks between two folders
OVERLAP_DAYS = 2                # re-check this much before the last successful run
RETRY_BUSY_SECONDS = 30 * 60    # folder already downloading by hand: try again later
RETRY_INTERRUPTED_SECONDS = 10 * 60


class ScheduleError(ValueError):
    """A request the user can fix."""


def _iso(ts: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(ts).isoformat() if ts else None


class RedditScheduler:
    def __init__(self, manager: uploads.DownloadManager, is_busy: Callable[[], bool]):
        self._manager = manager
        self._is_busy = is_busy                 # True while a library scan is running
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._running: Optional[tuple[str, uploads.DownloadJob]] = None   # (subscription id, job)
        self._forced: set[str] = set()          # "Run now" requests: don't wait for the scan
        self._last_finished = 0.0
        self._startup_until = 0.0
        self._thread: Optional[threading.Thread] = None

    # ── lifecycle ──

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._wake.clear()
        now = time.time()
        self._startup_until = now + STARTUP_DELAY_SECONDS
        # A run that was going when the server stopped never recorded its result
        for sub in db.list_reddit_subscriptions():
            if sub.get("last_status") == "running":
                db.update_reddit_subscription(
                    sub["id"], last_status="interrupted", last_error="The server restarted during the run",
                    next_run_at=now + STARTUP_DELAY_SECONDS + RETRY_INTERRUPTED_SECONDS,
                )
        self._thread = threading.Thread(target=self._loop, name="reddit-schedule", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=timeout)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.tick()
            except Exception:
                logger.exception("Reddit schedule check failed")
            if self._stop.is_set():
                break
            # Look again soon while a run is going, to record it and move on to the next folder
            self._wake.wait(5 if self._running else POLL_SECONDS)

    # ── scheduling ──

    def tick(self, now: Optional[float] = None) -> None:
        """Record a finished run, then start the most overdue folder if nothing is running."""
        now = now or time.time()
        with self._lock:
            self._collect_finished()
            if self._running:
                return

            due = [s for s in db.list_reddit_subscriptions()
                   if s["enabled"] and (s["id"] in self._forced or (s["next_run_at"] or 0) <= now)]
            if not due:
                return
            forced = [s for s in due if s["id"] in self._forced]
            if not forced:
                if (
                    now < self._startup_until
                    or self._is_busy()
                    or now - self._last_finished < PAUSE_BETWEEN_RUNS
                ):
                    return
            sub = (forced or sorted(due, key=lambda s: s["next_run_at"] or 0))[0]
            self._forced.discard(sub["id"])
            self._start_run(sub, now)

    def _collect_finished(self) -> None:
        """Record the result of the current run once its job has ended (lock held)."""
        if self._running and self._running[1].finished:
            self._record_result(*self._running)
            self._running = None
            self._last_finished = time.time()

    def _start_run(self, sub: dict, now: float) -> None:
        interval = FREQUENCIES.get(sub["frequency"], FREQUENCIES["daily"])
        if sub["last_success_at"]:
            max_age = max(float(OVERLAP_DAYS), (now - sub["last_success_at"]) / 86400 + OVERLAP_DAYS)
        else:
            max_age = sub["initial_max_age_days"]    # first run: what the user chose (None = all posts)
        try:
            job = self._manager.start_reddit(
                sub["reddit_user"], sub["folder"], max_age_days=max_age,
                media_type=sub["media_type"], subscription_id=sub["id"],
            )
        except uploads.UploadError as e:
            busy = isinstance(e, uploads.FolderBusyError)
            db.update_reddit_subscription(
                sub["id"], last_run_at=now, last_status="skipped" if busy else "error", last_error=str(e),
                next_run_at=now + (RETRY_BUSY_SECONDS if busy else interval),
            )
            logger.warning(f"Scheduled Reddit run for {sub['folder']} not started: {e}")
            return
        db.update_reddit_subscription(sub["id"], last_run_at=now, last_status="running",
                                      last_error=None, next_run_at=now + interval)
        self._running = (sub["id"], job)
        logger.info(f"Scheduled Reddit run: u/{sub['reddit_user']} → {sub['folder']} "
                    f"({'all posts' if max_age is None else f'last {max_age:.1f} days'})")

    def _record_result(self, sub_id: str, job: uploads.DownloadJob) -> None:
        sub = db.get_reddit_subscription(sub_id)
        if not sub:
            return   # removed while it ran
        stats = job.reddit.stats if job.reddit else {}
        fields = {
            "last_status": job.status,
            "last_error": job.error,
            "last_files": stats.get("files", 0),
        }
        if job.status == "done":
            fields["last_success_at"] = job.created
        # next_run_at was set to start + interval when the run began; a run that took
        # longer than that still gets a minute's rest
        fields["next_run_at"] = max(sub["next_run_at"] or 0, (job.finished or time.time()) + 60)
        db.update_reddit_subscription(sub_id, **fields)

    def running_job(self, sub_id: str) -> Optional[uploads.DownloadJob]:
        with self._lock:
            if self._running and self._running[0] == sub_id and not self._running[1].finished:
                return self._running[1]
        return None

    # ── API ──

    def to_dict(self, sub: dict) -> dict:
        with self._lock:
            job = (
                self._running[1]
                if self._running and self._running[0] == sub["id"] and not self._running[1].finished
                else None
            )
            queued = sub["id"] in self._forced
        return {
            "id": sub["id"],
            "folder": sub["folder"],
            "user": sub["reddit_user"],
            "frequency": sub["frequency"],
            "mediaType": sub["media_type"],
            "initialMaxAgeDays": sub["initial_max_age_days"],
            "enabled": bool(sub["enabled"]),
            "createdAt": _iso(sub["created_at"]),
            "nextRunAt": _iso(sub["next_run_at"]) if sub["enabled"] else None,
            "lastRunAt": _iso(sub["last_run_at"]),
            "lastSuccessAt": _iso(sub["last_success_at"]),
            "lastStatus": "running" if job else ("queued" if queued else sub["last_status"]),
            "lastError": sub["last_error"],
            "lastFiles": sub["last_files"],
            "jobId": job.id if job else None,
        }

    def list(self) -> list[dict]:
        with self._lock:
            self._collect_finished()
        return [self.to_dict(s) for s in db.list_reddit_subscriptions()]

    def create(self, user: str, folder: Optional[str], user_subfolder: bool, frequency: str,
               media_type: str = "all", initial_max_age_days: Optional[int] = None,
               run_now: bool = True) -> dict:
        try:
            user = reddit_dl.parse_user(user or "")
        except ValueError:
            raise ScheduleError("Enter a Reddit username (u/name) or a link to their profile")
        _check_options(frequency, media_type)
        if initial_max_age_days is not None and not (1 <= initial_max_age_days <= 36500):
            raise ScheduleError("Recent days must be between 1 and 36500")
        try:
            if user_subfolder:
                _, rel = self._manager.reddit_folder(folder, user)
            else:
                _, rel = uploads.resolve_folder(folder)
        except uploads.UploadError as e:
            raise ScheduleError(str(e))
        existing = db.get_reddit_subscription_by_folder(rel)
        if existing:
            raise ScheduleError(f"“{rel or 'Root'}” is already linked to u/{existing['reddit_user']}")
        now = time.time()
        try:
            sub = db.create_reddit_subscription({
                "id": uuid.uuid4().hex[:12], "folder": rel, "reddit_user": user, "frequency": frequency,
                "media_type": media_type, "initial_max_age_days": initial_max_age_days, "enabled": 1,
                "created_at": now, "next_run_at": now + FREQUENCIES[frequency],
            })
        except sqlite3.IntegrityError:
            existing = db.get_reddit_subscription_by_folder(rel)
            owner = f"u/{existing['reddit_user']}" if existing else "another user"
            raise ScheduleError(f"“{rel or 'Root'}” is already linked to {owner}")
        logger.info(f"Linked {rel or 'Root'} to u/{user} ({frequency})")
        if run_now:
            return self.run_now(sub["id"])
        return self.to_dict(sub)

    def update(self, sub_id: str, frequency: Optional[str] = None, enabled: Optional[bool] = None,
               media_type: Optional[str] = None) -> dict:
        sub = db.get_reddit_subscription(sub_id)
        if not sub:
            raise KeyError(sub_id)
        _check_options(frequency or sub["frequency"], media_type or sub["media_type"])
        fields: dict = {}
        if media_type:
            fields["media_type"] = media_type
        if enabled is not None:
            fields["enabled"] = 1 if enabled else 0
        if frequency and frequency != sub["frequency"]:
            fields["frequency"] = frequency
            base = sub["last_run_at"] or sub["created_at"]
            fields["next_run_at"] = max(base + FREQUENCIES[frequency], time.time())
        if not fields:
            return self.to_dict(sub)
        if enabled is False:
            with self._lock:
                self._forced.discard(sub_id)
        updated = db.update_reddit_subscription(sub_id, **fields)
        if enabled is True or "frequency" in fields:
            self._wake.set()
        return self.to_dict(updated)

    def delete(self, sub_id: str) -> bool:
        with self._lock:
            self._forced.discard(sub_id)
        return db.delete_reddit_subscription(sub_id)

    def run_now(self, sub_id: str) -> dict:
        sub = db.get_reddit_subscription(sub_id)
        if not sub:
            raise KeyError(sub_id)
        if not sub["enabled"]:
            raise ScheduleError("Turn the schedule on first")
        with self._lock:
            self._collect_finished()
            if not self._running:
                self._start_run(sub, time.time())   # start right away, so the job can be shown
            elif self._running[0] != sub_id:
                self._forced.add(sub_id)            # next in line once the current run ends
        self._wake.set()
        return self.to_dict(db.get_reddit_subscription(sub_id))


def _check_options(frequency: str, media_type: str) -> None:
    if frequency not in FREQUENCIES:
        raise ScheduleError("Frequency must be every 6 hours, daily or weekly")
    if media_type not in MEDIA_TYPES:
        raise ScheduleError("Invalid media filter")
