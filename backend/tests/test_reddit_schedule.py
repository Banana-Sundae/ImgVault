"""Unit tests for scheduled Reddit folder downloads (backend/reddit_schedule.py)."""
from __future__ import annotations

import atexit
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

# Allow running standalone on branches without conftest.py as well as alongside it.
_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

if "DB_PATH" not in os.environ:
    _DATA = tempfile.mkdtemp(prefix="imgvault-reddit-test-")
    atexit.register(shutil.rmtree, _DATA, True)
    for _name, _sub in [
        ("PHOTOS_DIR", "photos"), ("THUMB_DIR", "thumbnails"), ("TRANSCODE_DIR", "transcoded"),
        ("CONVERT_DIR", "converted"), ("TRASH_DIR", "trash"), ("UPLOAD_TMP_DIR", "transcoded/_downloads"),
    ]:
        _p = os.path.join(_DATA, _sub)
        os.makedirs(_p, exist_ok=True)
        os.environ[_name] = _p
    os.environ["DB_PATH"] = os.path.join(_DATA, "db", "snapvault.db")

import database as db
import reddit_schedule
import uploads


class FakeJob:
    def __init__(self, job_id: str, user: str, folder: str, max_age_days, media_type, subscription_id):
        self.id = job_id
        self.user = user
        self.folder = folder
        self.max_age_days = max_age_days
        self.media_type = media_type
        self.subscription_id = subscription_id
        self.status = "downloading"
        self.error = None
        self.created = time.time()
        self.finished = None
        self.reddit = SimpleNamespace(stats={"files": 0})

    def finish(self, status: str = "done", files: int = 0, error: str | None = None, at: float | None = None):
        self.status = status
        self.error = error
        self.reddit.stats["files"] = files
        self.finished = at or time.time()


class FakeDownloadManager:
    def __init__(self):
        self.started: list[FakeJob] = []
        self.busy_folders: set[str] = set()
        self._seq = 0

    def reddit_folder(self, folder: str | None, user: str) -> tuple[str, str]:
        return uploads.DownloadManager.reddit_folder(folder, user)

    def start_reddit(self, user: str, folder: str, max_age_days=None, media_type="all", subscription_id=None):
        uploads.resolve_folder(folder)
        if folder in self.busy_folders:
            raise uploads.FolderBusyError("A Reddit profile is already being downloaded into that folder")
        self._seq += 1
        job = FakeJob(f"job-{self._seq}", user, folder, max_age_days, media_type, subscription_id)
        self.started.append(job)
        return job


@pytest.fixture(autouse=True)
def fresh_env():
    photos = os.environ["PHOTOS_DIR"]
    # This fixture deletes the database and the photos folder: never let it touch a real library
    # (e.g. if run inside the container, where DB_PATH / PHOTOS_DIR point at /data)
    tmp = os.path.realpath(tempfile.gettempdir())
    for path in (db.DB_PATH, photos, uploads.PHOTOS_DIR):
        assert os.path.realpath(path).startswith(tmp + os.sep), f"refusing to wipe non-temporary path {path}"
    shutil.rmtree(photos, ignore_errors=True)
    os.makedirs(photos, exist_ok=True)
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db.DB_PATH + suffix):
            os.remove(db.DB_PATH + suffix)
    db.init_db()
    yield


@pytest.fixture
def env():
    mgr = FakeDownloadManager()
    busy = {"scanning": False}
    sched = reddit_schedule.RedditScheduler(mgr, is_busy=lambda: busy["scanning"])
    yield sched, mgr, busy
    sched.stop()


def test_create_validation_and_duplicate_folder(env):
    sched, _, _ = env
    with pytest.raises(reddit_schedule.ScheduleError):
        sched.create("not a valid user!!!", "", True, "daily")
    with pytest.raises(reddit_schedule.ScheduleError):
        sched.create("alice", "", True, "hourly")
    with pytest.raises(reddit_schedule.ScheduleError):
        sched.create("alice", "", True, "daily", media_type="audio")
    with pytest.raises(reddit_schedule.ScheduleError):
        sched.create("alice", "", True, "daily", initial_max_age_days=0)

    first = sched.create("u/alice", "", True, "daily", run_now=False)
    assert first["folder"] == "alice"
    assert first["user"] == "alice"
    assert first["lastStatus"] is None

    with pytest.raises(reddit_schedule.ScheduleError, match="already linked"):
        sched.create("bob", "alice", False, "weekly", run_now=False)


def test_create_handles_concurrent_integrity_error(env, monkeypatch):
    sched, _, _ = env
    sched.create("alice", "", True, "daily", run_now=False)
    # Simulate a race where the pre-check returns None before INSERT hits UNIQUE constraint
    monkeypatch.setattr(db, "get_reddit_subscription_by_folder", lambda _rel: None)
    with pytest.raises(reddit_schedule.ScheduleError, match="already linked"):
        sched.create("bob", "alice", False, "daily", run_now=False)


def test_create_with_run_now_returns_fresh_running_and_busy_states(env):
    sched, mgr, _ = env
    sub = sched.create("alice", "", True, "daily", initial_max_age_days=14, run_now=True)
    assert sub["lastStatus"] == "running"
    assert sub["lastRunAt"] is not None
    assert sub["jobId"] == "job-1"
    assert mgr.started[0].max_age_days == 14

    # Finish first job so scheduler is free, then simulate a manual download occupying bob's folder
    mgr.started[0].finish("done", files=3)
    os.makedirs(os.path.join(os.environ["PHOTOS_DIR"], "bob"), exist_ok=True)
    mgr.busy_folders.add("bob")
    skipped = sched.create("bob", "bob", False, "daily", run_now=True)
    assert skipped["lastStatus"] == "skipped"
    assert skipped["lastError"] and "already being downloaded" in skipped["lastError"]
    assert skipped["jobId"] is None


def test_due_run_waits_for_scanner_startup_delay_and_cooldown(env):
    sched, mgr, busy = env
    sub = sched.create("alice", "", True, "6h", run_now=False)
    past = time.time() - 3600
    db.update_reddit_subscription(sub["id"], next_run_at=past)

    # 1. Blocked during startup delay
    sched._startup_until = time.time() + 120
    sched.tick()
    assert mgr.started == []

    # 2. Startup delay elapsed, but indexer is running
    sched._startup_until = 0.0
    busy["scanning"] = True
    sched.tick()
    assert mgr.started == []

    # 3. Scanner idle, but within PAUSE_BETWEEN_RUNS cooldown
    busy["scanning"] = False
    sched._last_finished = time.time()
    sched.tick()
    assert mgr.started == []

    # 4. Cooldown elapsed -> starts!
    sched._last_finished = time.time() - reddit_schedule.PAUSE_BETWEEN_RUNS - 1
    sched.tick()
    assert len(mgr.started) == 1


def test_forced_run_bypasses_scanner_and_queues_second_forced_run(env):
    sched, mgr, busy = env
    busy["scanning"] = True
    sched._startup_until = time.time() + 300

    a = sched.create("alice", "", True, "daily", run_now=False)
    b = sched.create("bob", "", True, "daily", run_now=False)

    res_a = sched.run_now(a["id"])
    assert res_a["lastStatus"] == "running"
    assert len(mgr.started) == 1

    res_b = sched.run_now(b["id"])
    assert res_b["lastStatus"] == "queued"
    assert len(mgr.started) == 1

    mgr.started[0].finish("done", files=5)
    sched.tick()
    assert len(mgr.started) == 2
    assert mgr.started[1].user == "bob"


def test_incremental_window_after_success_and_clock_skew(env):
    sched, mgr, _ = env
    sub = sched.create("alice", "", True, "daily", initial_max_age_days=30, run_now=True)
    first_job = mgr.started[0]
    assert first_job.max_age_days == 30

    t0 = time.time()
    first_job.created = t0 - 3 * 86400  # 3 days ago
    first_job.finish("done", files=2, at=t0 - 3 * 86400 + 10)
    sched.tick(now=t0)
    # Next run should use elapsed (~3d) + OVERLAP_DAYS (2d) = ~5d
    db.update_reddit_subscription(sub["id"], next_run_at=t0 - 1)
    sched._last_finished = 0.0
    sched.tick(now=t0)
    assert len(mgr.started) == 2
    assert pytest.approx(mgr.started[1].max_age_days, abs=0.05) == 3 + reddit_schedule.OVERLAP_DAYS

    # Backward clock skew still clamps to at least OVERLAP_DAYS
    mgr.started[1].created = t0 + 10 * 86400
    mgr.started[1].finish("done", files=0, at=t0)
    sched.tick(now=t0)
    db.update_reddit_subscription(sub["id"], next_run_at=t0 - 1)
    sched._last_finished = 0.0
    sched.tick(now=t0)
    assert mgr.started[2].max_age_days == float(reddit_schedule.OVERLAP_DAYS)


def test_update_pause_resume_and_delete(env):
    sched, mgr, _ = env
    sub = sched.create("alice", "", True, "weekly", media_type="all", run_now=False)

    paused = sched.update(sub["id"], enabled=False, media_type="videos")
    assert paused["enabled"] is False
    assert paused["nextRunAt"] is None
    assert paused["mediaType"] == "videos"

    with pytest.raises(reddit_schedule.ScheduleError, match="Turn the schedule on"):
        sched.run_now(sub["id"])

    resumed = sched.update(sub["id"], enabled=True, frequency="6h")
    assert resumed["enabled"] is True
    assert resumed["frequency"] == "6h"
    assert resumed["nextRunAt"] is not None

    assert sched.delete(sub["id"]) is True
    assert sched.delete(sub["id"]) is False


def test_start_recovers_interrupted_runs_and_stop_terminates_thread(env):
    sched, _, _ = env
    sub = sched.create("alice", "", True, "daily", run_now=False)
    db.update_reddit_subscription(sub["id"], last_status="running")

    sched.start()
    try:
        assert sched._thread is not None and sched._thread.is_alive()
        recovered = db.get_reddit_subscription(sub["id"])
        assert recovered["last_status"] == "interrupted"
        assert recovered["next_run_at"] > time.time()
    finally:
        sched.stop()
    assert sched._thread is None
