"""The incremental (startup) scan must only open new or changed files."""
import os
import shutil
import sqlite3
import subprocess
import sys
import threading

import pytest
from PIL import Image

import database
import main

PHOTOS = os.path.realpath(os.environ["PHOTOS_DIR"])
THUMBS = os.environ["THUMB_DIR"]
HAVE_FFMPEG = shutil.which("ffmpeg") is not None


# ── Record every file the backend opens under the library ─────────

class _OpenTracker:
    def __init__(self):
        self.active = False
        self.opened: list[str] = []
        self.lock = threading.Lock()

    def hook(self, event, args):
        if not self.active:
            return
        path = None
        if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
            path = os.fsdecode(args[0])
        elif event == "subprocess.Popen":  # ffmpeg / ffprobe reading a video
            path = " ".join(os.fsdecode(a) for a in (args[1] or []) if isinstance(a, (str, bytes, os.PathLike)))
        if path and PHOTOS in (os.path.realpath(path) if event == "open" else path):
            with self.lock:
                self.opened.append(path)


_tracker = _OpenTracker()
sys.addaudithook(_tracker.hook)


@pytest.fixture
def track_opens():
    _tracker.opened = []
    _tracker.active = True
    yield _tracker.opened
    _tracker.active = False


# ── Library helpers ───────────────────────────────────────────────

@pytest.fixture(autouse=True)
def fresh_library():
    for d in (PHOTOS, THUMBS):
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
    if os.path.exists(database.DB_PATH):
        os.remove(database.DB_PATH)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(database.DB_PATH + suffix):
            os.remove(database.DB_PATH + suffix)
    database.init_db()
    yield


def make_image(rel: str, color=(200, 30, 30), size=(64, 48)) -> str:
    path = os.path.join(PHOTOS, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Image.new("RGB", size, color).save(path, "JPEG")
    return path


def make_video(rel: str) -> str:
    path = os.path.join(PHOTOS, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=5",
         "-t", "2", "-pix_fmt", "yuv420p", path],
        check=True,
    )
    return path


def scan():
    main.run_indexer()
    assert main.indexing_status["running"] is False


def rows() -> dict[str, dict]:
    conn = sqlite3.connect(database.DB_PATH)
    conn.row_factory = sqlite3.Row
    out = {r["path"]: dict(r) for r in conn.execute("SELECT * FROM photos")}
    conn.close()
    return out


def build_library():
    make_image("2024/a.jpg", (255, 0, 0))
    make_image("2024/b.jpg", (0, 255, 0))
    make_image("2025/c.jpg", (0, 0, 255))
    if HAVE_FFMPEG:
        make_video("videos/clip_source.mp4")


# ── Tests ─────────────────────────────────────────────────────────

def test_first_scan_stores_size_and_mtime():
    build_library()
    scan()
    indexed = rows()
    assert set(indexed) >= {"2024/a.jpg", "2024/b.jpg", "2025/c.jpg"}
    for rel, row in indexed.items():
        st = os.stat(os.path.join(PHOTOS, rel))
        assert row["file_size"] == st.st_size
        assert row["file_mtime_ns"] == st.st_mtime_ns
        assert row["file_inode"] == st.st_ino
        assert row["file_hash"]


def test_second_scan_of_unchanged_library_opens_no_media_files(track_opens):
    build_library()
    _tracker.active = False
    scan()
    before = rows()

    _tracker.opened.clear()
    _tracker.active = True
    scan()

    assert track_opens == []
    after = rows()
    assert {p: r["indexed_at"] for p, r in after.items()} == {p: r["indexed_at"] for p, r in before.items()}
    assert main.indexing_status["total"] == 0  # nothing was queued for processing


@pytest.mark.parametrize("change", ["size", "mtime"])
def test_changed_file_is_reprocessed(change, track_opens):
    build_library()
    _tracker.active = False
    scan()
    old = rows()["2024/a.jpg"]
    target = os.path.join(PHOTOS, "2024/a.jpg")

    if change == "size":
        make_image("2024/a.jpg", (10, 10, 10), size=(120, 90))
    else:
        # Same size, new content and a different mtime
        make_image("2024/a.jpg", (10, 10, 10))
        with open(target, "r+b") as f:
            data = f.read()
            if len(data) < old["file_size"]:
                f.write(b"\x00" * (old["file_size"] - len(data)))
            elif len(data) > old["file_size"]:
                # Ensure identical size by padding the original smaller image wouldn't apply; fail clearly
                assert len(data) == old["file_size"]
        st = os.stat(target)
        assert st.st_size == old["file_size"]
        os.utime(target, ns=(st.st_atime_ns, old["file_mtime_ns"] + 5_000_000_000))

    _tracker.opened.clear()
    _tracker.active = True
    scan()

    opened = {os.path.relpath(os.path.realpath(p), PHOTOS) for p in track_opens if PHOTOS in p}
    assert opened == {"2024/a.jpg"}
    new = rows()["2024/a.jpg"]
    st = os.stat(target)
    assert new["file_mtime_ns"] == st.st_mtime_ns
    assert new["file_size"] == st.st_size
    assert new["file_hash"] != old["file_hash"]
    if change == "size":
        assert (new["width"], new["height"]) == (120, 90)


def test_touched_file_with_same_content_is_read_once_then_skipped(track_opens):
    import indexer
    build_library()
    _tracker.active = False
    scan()
    target = os.path.join(PHOTOS, "2024/b.jpg")
    old = rows()["2024/b.jpg"]
    os.utime(target, ns=(old["file_mtime_ns"], old["file_mtime_ns"] + 1_000_000_000))

    _tracker.opened.clear()
    _tracker.active = True
    scan()
    assert track_opens  # hashed once to confirm the content
    st = os.stat(target)
    row = rows()["2024/b.jpg"]
    assert row["file_mtime_ns"] == st.st_mtime_ns
    assert row["file_modified_at"] == indexer.legacy_modified_at(st.st_mtime)
    assert row["indexed_at"] == old["indexed_at"]  # not reprocessed, only stat recorded

    _tracker.opened.clear()
    scan()
    assert track_opens == []


def test_new_file_is_added(track_opens):
    build_library()
    _tracker.active = False
    scan()
    make_image("2025/new.jpg", (1, 2, 3))

    _tracker.opened.clear()
    _tracker.active = True
    scan()

    assert "2025/new.jpg" in rows()
    opened = {os.path.relpath(os.path.realpath(p), PHOTOS) for p in track_opens if PHOTOS in p}
    assert opened == {"2025/new.jpg"}


def test_rows_from_before_the_migration_are_backfilled_without_reading(track_opens):
    """Existing databases have file_size + file_modified_at but no file_mtime_ns yet."""
    build_library()
    _tracker.active = False
    scan()
    conn = sqlite3.connect(database.DB_PATH)
    conn.execute("UPDATE photos SET file_mtime_ns = NULL, file_inode = NULL")
    conn.commit()
    conn.close()

    _tracker.opened.clear()
    _tracker.active = True
    scan()

    assert track_opens == []
    for rel, row in rows().items():
        assert row["file_mtime_ns"] == os.stat(os.path.join(PHOTOS, rel)).st_mtime_ns


def test_old_database_schema_is_migrated(tmp_path, monkeypatch):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    # The photos table as it was before file_mtime_ns / file_inode were added
    conn.execute("""CREATE TABLE photos (
        id TEXT PRIMARY KEY, filename TEXT NOT NULL, path TEXT NOT NULL UNIQUE, folder TEXT NOT NULL,
        type TEXT NOT NULL DEFAULT 'image', width INTEGER DEFAULT 0, height INTEGER DEFAULT 0,
        file_size INTEGER DEFAULT 0, duration REAL, date_taken TEXT, location TEXT, camera TEXT,
        lens TEXT, iso INTEGER, aperture TEXT, shutter_speed TEXT, gps_lat REAL, gps_lng REAL,
        thumbnail_path TEXT, file_hash TEXT, phash TEXT, indexed_at TEXT DEFAULT (datetime('now')),
        file_modified_at TEXT)""")
    conn.execute("INSERT INTO photos (id, filename, path, folder, file_size, file_modified_at) "
                 "VALUES ('1', 'a.jpg', 'a.jpg', 'Root', 10, '2024-01-01T00:00:00')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(database, "DB_PATH", str(db))
    database.init_db()
    conn = sqlite3.connect(db)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(photos)")}
    row = conn.execute("SELECT file_size, file_mtime_ns FROM photos").fetchone()
    conn.close()
    assert {"file_mtime_ns", "file_inode"} <= cols
    assert row == (10, None)  # kept; the next scan fills in the mtime


def test_missing_thumbnail_is_regenerated():
    make_image("x.jpg")
    scan()
    row = rows()["x.jpg"]
    os.remove(os.path.join(THUMBS, row["thumbnail_path"]))
    scan()
    assert os.path.exists(os.path.join(THUMBS, rows()["x.jpg"]["thumbnail_path"]))


def test_inode_check_is_opt_in():
    from indexer import stat_unchanged
    path = make_image("i.jpg")
    st = os.stat(path)
    entry = {"file_size": st.st_size, "file_mtime_ns": st.st_mtime_ns, "file_inode": st.st_ino + 1}
    assert stat_unchanged(entry, st, check_inode=False) is True
    assert stat_unchanged(entry, st, check_inode=True) is False
    # Zero inode is still treated as a stored value (not missing)
    zero_entry = {"file_size": st.st_size, "file_mtime_ns": st.st_mtime_ns, "file_inode": 0}
    assert stat_unchanged(zero_entry, st, check_inode=True) is (st.st_ino == 0)


def test_index_threads_default_is_one():
    import indexer
    assert indexer._env_int("INDEX_THREADS_UNSET_FOR_TEST", 1, minimum=1) == 1
    assert main.WORKER_THREADS == int(os.environ.get("INDEX_THREADS", 1))


def test_env_parsers_handle_edge_cases(monkeypatch):
    import indexer
    monkeypatch.setenv("TEST_INT_EMPTY", "")
    monkeypatch.setenv("TEST_INT_BAD", "abc")
    monkeypatch.setenv("TEST_INT_NEG", "-3")
    assert indexer._env_int("TEST_INT_EMPTY", 4, minimum=1) == 4
    assert indexer._env_int("TEST_INT_BAD", 4, minimum=1) == 4
    assert indexer._env_int("TEST_INT_NEG", 4, minimum=1) == 1

    monkeypatch.setenv("TEST_BOOL_EMPTY", "  ")
    monkeypatch.setenv("TEST_BOOL_OFF", "off")
    monkeypatch.setenv("TEST_BOOL_FALSE", "False")
    monkeypatch.setenv("TEST_BOOL_ONE", "1")
    assert indexer._env_bool("TEST_BOOL_EMPTY", True) is True
    assert indexer._env_bool("TEST_BOOL_EMPTY", False) is False
    assert indexer._env_bool("TEST_BOOL_OFF", True) is False
    assert indexer._env_bool("TEST_BOOL_FALSE", True) is False
    assert indexer._env_bool("TEST_BOOL_ONE", False) is True


def test_upsert_photo_allows_omitted_stat_columns():
    """Callers such as trash restore omit file_mtime_ns and file_inode."""
    database.upsert_photo({
        "id": "abc123", "filename": "r.jpg", "path": "r.jpg", "folder": "Root",
        "type": "image", "width": 10, "height": 10, "file_size": 100, "duration": None,
        "date_taken": None, "location": None, "camera": None, "lens": None, "iso": None,
        "aperture": None, "shutter_speed": None, "gps_lat": None, "gps_lng": None,
        "thumbnail_path": None, "file_hash": "deadbeef", "phash": None,
        "country": None, "city": None, "file_modified_at": "2024-01-01T00:00:00",
    })
    row = rows()["r.jpg"]
    assert row["file_mtime_ns"] is None
    assert row["file_inode"] is None


def test_scheduled_scans_stops_on_event():
    stop = threading.Event()
    t = threading.Thread(target=main._scheduled_scans, args=(24, stop), daemon=True)
    t.start()
    stop.set()
    t.join(timeout=2)
    assert not t.is_alive()


def test_file_uploaded_during_scan_is_kept(monkeypatch):
    """A file added (and indexed by the upload path) after the scan walked its folder must survive cleanup."""
    build_library()
    scan()

    real_update = main.update_file_stat_batch
    added = []

    def update_and_upload(entries):
        real_update(entries)
        if not added:  # first call happens right after the directory walk
            path = make_image("2024/uploaded_mid_scan.jpg", (9, 9, 9))
            added.append(main._index_uploaded_file(path))

    monkeypatch.setattr(main, "update_file_stat_batch", update_and_upload)
    scan()

    assert added and added[0]
    assert "2024/uploaded_mid_scan.jpg" in rows()


def test_deleted_file_is_removed():
    build_library()
    scan()
    thumb = rows()["2024/a.jpg"]["thumbnail_path"]
    os.remove(os.path.join(PHOTOS, "2024/a.jpg"))
    scan()
    assert "2024/a.jpg" not in rows()
    assert not os.path.exists(os.path.join(THUMBS, thumb))
