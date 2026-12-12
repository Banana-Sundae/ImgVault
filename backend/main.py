import os
import shutil
import time
import logging
import threading
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
from contextlib import asynccontextmanager

from pydantic import BaseModel
from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

import auth
import uploads
import reddit_dl
import reddit_schedule

from database import (
    init_db, upsert_photo, upsert_photos_batch, search_photos, get_folder_tree, get_photo_by_id,
    get_stats, remove_missing_photos, get_indexed_file_state, get_indexed_paths, remove_photos_by_paths,
    update_file_stat_batch,
    get_map_photos, get_map_clusters, get_map_countries, get_map_cities,
    get_duplicate_photos, delete_photos_by_ids, get_paths_by_size,
    add_to_trash, get_trash_items, get_trash_item_by_id, remove_from_trash, purge_expired_trash,
    get_cleanup_data,
    create_album, get_albums, get_album_by_id, update_album, delete_album,
    add_photos_to_album, remove_photos_from_album, get_album_photos, get_recent_photos,
    get_setting, set_setting, get_all_settings,
)
from indexer import (
    PHOTOS_DIR, THUMB_DIR, ALL_EXTENSIONS, generate_thumbnail, generate_video_thumbnail,
    INDEX_THREADS, INDEX_LOW_PRIORITY, INDEX_ON_STARTUP, INDEX_INTERVAL_HOURS,
    legacy_modified_at, stat_unchanged, lower_io_priority,
)

logger = logging.getLogger("snapvault")


class _QuietAuthPings(logging.Filter):
    """Open tabs check in about once a minute; keep that out of the access log."""
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return "/api/auth/activity" not in msg and "/api/auth/status" not in msg


logging.getLogger("uvicorn.access").addFilter(_QuietAuthPings())
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# Track indexing state
indexing_status = {"running": False, "progress": 0, "total": 0, "last_run": None}
_indexing_lock = threading.Lock()

TRANSCODE_DIR = os.environ.get("TRANSCODE_DIR", "/data/transcoded")
os.makedirs(TRANSCODE_DIR, exist_ok=True)

CONVERT_DIR = os.environ.get("CONVERT_DIR", "/data/converted")
os.makedirs(CONVERT_DIR, exist_ok=True)

TRASH_DIR = os.environ.get("TRASH_DIR", "/data/trash")
os.makedirs(TRASH_DIR, exist_ok=True)

# Extensions that need transcoding for browser compatibility
NEEDS_TRANSCODE = {".mov", ".avi", ".mkv", ".wmv", ".flv", ".m4v"}
# Image formats that browsers can't display natively — convert to JPEG
NEEDS_IMAGE_CONVERT = {".heic", ".heif", ".tiff", ".tif", ".bmp", ".avif"}


BATCH_SIZE = 50  # Commit every N photos
WORKER_THREADS = INDEX_THREADS  # Parallel file processing threads (INDEX_THREADS, default 1)


def _thumbnail_ok(entry: dict) -> bool:
    """False only when the DB names a thumbnail that is missing from disk (e.g. the cache was wiped)."""
    thumb = entry.get("thumbnail_path")
    return not thumb or os.path.exists(os.path.join(THUMB_DIR, thumb))


def _stat_fields(st: os.stat_result) -> dict:
    return {
        "file_size": st.st_size,
        "file_modified_at": legacy_modified_at(st.st_mtime),
        "file_mtime_ns": st.st_mtime_ns,
        "file_inode": st.st_ino,
    }


def _process_single_file(args):
    """Process a single file: extract EXIF, thumbnail, pHash, geocode. Runs in thread pool.

    `known` maps relative paths to their DB state (see get_indexed_file_state). Returns
    None when nothing needs saving, {"_stat_only": True, ...} when the content hash is
    unchanged and only size/mtime/inode need recording, or a full photo row.
    """
    filepath_str, photos_dir, known, geocode_lang = args
    # Re-use scan logic but for a single file
    from indexer import (
        file_hash, extract_exif, generate_thumbnail_and_phash,
        generate_video_thumbnail, get_video_duration, compute_video_phash, reverse_geocode,
        date_from_filename,
        IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, THUMB_DIR,
    )

    from pathlib import Path
    import hashlib as _hashlib
    from datetime import datetime as _dt

    filepath = Path(filepath_str)
    photos_path = Path(photos_dir)
    ext = filepath.suffix.lower()
    rel_path = str(filepath.relative_to(photos_path))

    try:
        file_stat = filepath.stat()
    except OSError:
        return None

    fhash = file_hash(str(filepath))

    photo_id = _hashlib.md5(rel_path.encode()).hexdigest()[:16]

    # Same content as indexed (e.g. only the mtime changed, or a row from before mtimes
    # were stored): record the new stat so the next scan skips it without reading.
    known_entry = known.get(rel_path)
    if known_entry and known_entry.get("file_hash") == fhash and _thumbnail_ok(known_entry):
        return {"_stat_only": True, "path": rel_path, **_stat_fields(file_stat)}

    folder = str(filepath.parent.relative_to(photos_path))
    if folder == ".":
        folder = "Root"

    is_video = ext in VIDEO_EXTENSIONS

    meta = {}
    if not is_video:
        meta = extract_exif(str(filepath))

    if not meta.get("date_taken"):
        # Try parsing the filename first (e.g. 20230101_120000_iOS.png)
        fname_date = date_from_filename(filepath.name)
        if fname_date:
            meta["date_taken"] = fname_date
        else:
            # Prefer mtime (usually preserved when copying) over birthtime/ctime
            ts = file_stat.st_mtime or getattr(file_stat, "st_birthtime", None) or file_stat.st_ctime
            meta["date_taken"] = _dt.fromtimestamp(ts).isoformat()


    thumb_path = None
    duration = None
    phash = None
    if is_video:
        thumb_path = generate_video_thumbnail(str(filepath), photo_id)
        duration = get_video_duration(str(filepath))
        phash = compute_video_phash(str(filepath), duration=duration, thumb_rel_path=thumb_path)
    else:
        thumb_path, phash = generate_thumbnail_and_phash(str(filepath), photo_id)

    # Reverse geocode GPS coordinates
    geo = {"country": None, "city": None, "location_name": None}
    gps_lat = meta.get("gps_lat")
    gps_lng = meta.get("gps_lng")
    if gps_lat is not None and gps_lng is not None:
        from geocoder import reverse_geocode
        geo = reverse_geocode(gps_lat, gps_lng, lang=geocode_lang)

    location = geo.get("location_name") or meta.get("location")

    return {
        "id": photo_id,
        "filename": filepath.name,
        "path": rel_path,
        "folder": folder,
        "type": "video" if is_video else "image",
        "width": meta.get("width", 0),
        "height": meta.get("height", 0),
        "file_size": file_stat.st_size,
        "duration": duration,
        "date_taken": meta.get("date_taken"),
        "location": location,
        "camera": meta.get("camera"),
        "lens": meta.get("lens"),
        "iso": meta.get("iso"),
        "aperture": meta.get("aperture"),
        "shutter_speed": meta.get("shutter_speed"),
        "gps_lat": gps_lat,
        "gps_lng": gps_lng,
        "thumbnail_path": thumb_path,
        "file_hash": fhash,
        "phash": phash,
        "country": geo.get("country"),
        "city": geo.get("city"),
        **_stat_fields(file_stat),
    }


def _start_indexer_thread(force_full: bool = False, quick: bool = False) -> bool:
    """Atomically mark indexing as running and launch the background thread. Returns False if already running."""
    with _indexing_lock:
        if indexing_status["running"]:
            return False
        indexing_status["running"] = True
        indexing_status["progress"] = 0
        indexing_status["total"] = 0
    thread = threading.Thread(
        target=run_indexer,
        kwargs={"force_full": force_full, "quick": quick},
        daemon=True,
    )
    thread.start()
    return True


def run_indexer(force_full: bool = False, quick: bool = False):
    """Background indexing task with parallel processing and batch DB commits.

    Modes:
      - force_full=True: reprocess every file from scratch (slow)
      - quick=True: only scan files whose path is not yet in the DB (fast — for new photos)
      - default: incremental — stat() every file and skip it when size and mtime match
        the DB; only new or changed files are opened
    """
    with _indexing_lock:
        indexing_status["running"] = True
        indexing_status["progress"] = 0
        indexing_status["total"] = 0
    mode_label = "full" if force_full else ("quick" if quick else "incremental")
    logger.info(f"Starting {mode_label} index scan of {PHOTOS_DIR}...")
    started = time.monotonic()
    if INDEX_LOW_PRIORITY:
        # Applies to this thread and everything it starts (workers, ffmpeg)
        lower_io_priority()

    try:
        # Auto-purge expired trash items (>30 days)
        expired = purge_expired_trash(30)
        for entry in expired:
            trash_file = os.path.join(TRASH_DIR, entry["trash_path"])
            if os.path.exists(trash_file):
                os.remove(trash_file)
            _cleanup_cached_files(entry["id"], entry.get("thumbnail_path"))
        if expired:
            logger.info(f"Purged {len(expired)} expired trash items")

        # Load existing indexed data appropriate for the chosen mode
        if force_full:
            known = {}
            known_paths = set()
            logger.info("Running full reindex; all files will be reprocessed")
        elif quick:
            known = {}  # not needed — we filter purely by path
            known_paths = get_indexed_paths()
            logger.info(f"Quick mode: {len(known_paths)} files already indexed; only new files will be processed")
        else:
            known = get_indexed_file_state()
            known_paths = set()
            logger.info(f"Found {len(known)} already-indexed files in DB")

        # Collect file paths to process in a single walk (skipping hidden dirs/files)
        root_dir = os.path.realpath(PHOTOS_DIR)
        all_files = []
        seen_paths = set()
        unchanged = 0
        stat_backfill = []  # unchanged rows from before mtimes were stored
        for dirpath, dirnames, files in os.walk(root_dir):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for filename in files:
                if filename.startswith("."):
                    continue
                if os.path.splitext(filename)[1].lower() not in ALL_EXTENSIONS:
                    continue
                full_path = os.path.join(dirpath, filename)
                rel = os.path.relpath(full_path, root_dir)
                seen_paths.add(rel)
                if quick:
                    if rel in known_paths:
                        continue
                elif known:
                    # Incremental: decide from stat() alone; never open an unchanged file
                    entry = known.get(rel)
                    if entry is not None:
                        try:
                            st = os.stat(full_path)
                        except OSError:
                            continue
                        if stat_unchanged(entry, st) and _thumbnail_ok(entry):
                            unchanged += 1
                            if entry.get("file_mtime_ns") is None:
                                stat_backfill.append({"path": rel, **_stat_fields(st)})
                                if len(stat_backfill) >= 500:
                                    update_file_stat_batch(stat_backfill)
                                    stat_backfill = []
                            continue
                all_files.append(full_path)
        update_file_stat_batch(stat_backfill)

        indexing_status["total"] = len(all_files)
        if not force_full and not quick:
            logger.info(f"{unchanged} files unchanged (size/mtime match), skipped without reading")
        logger.info(f"Processing {len(all_files)} files with {WORKER_THREADS} threads...")

        geocode_lang = get_setting("geocode_language", "en")
        count = 0
        skipped = 0
        batch = []
        stat_batch = []

        with ThreadPoolExecutor(max_workers=WORKER_THREADS) as executor:
            futures = {
                executor.submit(_process_single_file, (fp, root_dir, known, geocode_lang)): fp
                for fp in all_files
            }

            for future in as_completed(futures):
                try:
                    result = future.result()
                except Exception as e:
                    logger.warning(f"Processing failed for {futures[future]}: {e}")
                    skipped += 1
                    indexing_status["progress"] = count + skipped
                    continue

                if result is None or result.get("_stat_only"):
                    if result is not None:
                        result.pop("_stat_only")
                        stat_batch.append(result)
                        if len(stat_batch) >= BATCH_SIZE:
                            update_file_stat_batch(stat_batch)
                            stat_batch = []
                    skipped += 1
                    indexing_status["progress"] = count + skipped
                    continue

                batch.append(result)
                count += 1
                indexing_status["progress"] = count + skipped

                # Flush batch
                if len(batch) >= BATCH_SIZE:
                    upsert_photos_batch(batch)
                    batch = []
                    if count % 200 == 0:
                        logger.info(f"Indexed {count} new/changed files ({skipped} skipped)...")

        # Flush remaining
        if batch:
            upsert_photos_batch(batch)
        update_file_stat_batch(stat_batch)

        # Clean up removed files. Rows not seen by the walk may belong to files uploaded
        # or downloaded while this scan was running, so only drop those whose file is
        # really gone (one stat() each, instead of walking the whole library again).
        current_paths = seen_paths | {
            p for p in get_indexed_paths() - seen_paths
            if os.path.exists(os.path.join(root_dir, p))
        }
        removed = remove_missing_photos(current_paths)
        if removed:
            for entry in removed:
                _cleanup_cached_files(entry["id"], entry.get("thumbnail_path"))
            logger.info(f"Removed {len(removed)} entries + files for deleted photos")

        indexing_status["last_run"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        logger.info(
            f"Indexing complete in {time.monotonic() - started:.1f}s: {count} new/changed, "
            f"{skipped + unchanged} unchanged/skipped"
        )

    except Exception as e:
        logger.error(f"Indexing failed: {e}")
    finally:
        with _indexing_lock:
            indexing_status["running"] = False


def _cleanup_cached_files(photo_id: str, thumbnail_path: Optional[str] = None):
    """Remove thumbnail, transcode, and convert cache for a photo."""
    if thumbnail_path:
        thumb_file = os.path.join(THUMB_DIR, thumbnail_path)
        if os.path.exists(thumb_file):
            os.remove(thumb_file)
    transcode_file = os.path.join(TRANSCODE_DIR, f"{photo_id}.mp4")
    if os.path.exists(transcode_file):
        os.remove(transcode_file)
    convert_file = os.path.join(CONVERT_DIR, f"{photo_id}.jpg")
    if os.path.exists(convert_file):
        os.remove(convert_file)


def purge_stale_photos(paths: list[str]) -> list[dict]:
    """Delete stale DB rows and cached files for media paths that no longer exist."""
    removed = remove_photos_by_paths(paths)
    for entry in removed:
        _cleanup_cached_files(entry["id"], entry.get("thumbnail_path"))
    return removed


def _scheduled_scans(hours: int, stop_event: threading.Event):
    """Run an incremental scan every `hours` hours (INDEX_INTERVAL_HOURS)."""
    while not stop_event.wait(hours * 3600):
        if not _start_indexer_thread():
            logger.info("Scheduled index scan skipped: a scan is already running")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: init DB and run initial index
    init_db()
    uploads.cleanup_stale_temp_files()
    if INDEX_ON_STARTUP:
        _start_indexer_thread()
    else:
        logger.info("Startup index scan disabled (INDEX_ON_STARTUP=0); use Settings to rescan")
    stop_event = threading.Event()
    if INDEX_INTERVAL_HOURS > 0:
        threading.Thread(
            target=_scheduled_scans, args=(INDEX_INTERVAL_HOURS, stop_event), daemon=True
        ).start()
    reddit_scheduler.start()
    yield
    stop_event.set()
    reddit_scheduler.stop()


app = FastAPI(title="SnapVault API", version="1.0.0", lifespan=lifespan)

# No CORS middleware: the frontend is served from the same address as the API,
# so cross-site access is not needed (and with a login it should not be allowed).

@app.middleware("http")
async def require_login(request: Request, call_next):
    """Reject any /api/ request without a valid session cookie (when a login is set up)."""
    if auth.auth_enabled() and not auth.is_public_path(request.url.path):
        if not auth.verify_session(request.cookies.get(auth.COOKIE_NAME)):
            return JSONResponse({"detail": "Not logged in"}, status_code=401)
    return await call_next(request)


def _client_address(request: Request) -> str:
    # nginx passes the real address in X-Real-IP; fall back to the direct peer
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


def _with_session(body: dict, request: Request, token: str) -> JSONResponse:
    response = JSONResponse(body)
    session = auth.read_session(token)
    # "Keep me signed in" → the cookie outlives the browser; otherwise it goes when the browser closes
    max_age = int(session.expires - time.time()) if (session and session.remember) else None
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
    )
    response.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=max_age,
        httponly=True,       # not readable by page scripts
        samesite="lax",      # not sent on cross-site requests
        secure=is_https,
        path="/",
    )
    return response


def _locked_response(address: str):
    wait = auth.seconds_locked(address)
    if wait:
        return JSONResponse({"detail": f"Too many attempts. Try again in {wait} seconds."}, status_code=429)
    return None


class LoginRequest(BaseModel):
    username: str
    password: str
    remember: bool = False   # "Keep me signed in"


class SetupLoginRequest(BaseModel):
    username: str
    password: str


class ChangeLoginRequest(BaseModel):
    current_password: str
    username: str
    new_password: Optional[str] = None   # omit to keep the current password


class DisableLoginRequest(BaseModel):
    current_password: str


@app.get("/api/auth/status")
def auth_status(request: Request):
    enabled = auth.auth_enabled()
    authenticated = (not enabled) or auth.verify_session(request.cookies.get(auth.COOKIE_NAME))
    return {
        "enabled": enabled,
        "authenticated": authenticated,
        "username": auth.current_username() if (enabled and authenticated) else None,
    }


@app.post("/api/auth/login")
def auth_login(body: LoginRequest, request: Request):
    if not auth.auth_enabled():
        return {"ok": True}
    address = _client_address(request)
    if (locked := _locked_response(address)):
        return locked
    if not auth.check_credentials(address, body.username, body.password):
        time.sleep(1)  # slow down guessing
        return JSONResponse({"detail": "Incorrect username or password"}, status_code=401)
    return _with_session({"ok": True}, request, auth.create_session(remember=body.remember))


@app.post("/api/auth/activity")
def auth_activity(request: Request):
    """Sent by an open tab about once a minute while you're using it. Pushes the idle
    deadline back. Only reached with a valid session (the login check above)."""
    token = auth.refresh_session(request.cookies.get(auth.COOKIE_NAME))
    if not token:
        return JSONResponse({"detail": "Not logged in"}, status_code=401)
    return _with_session({"ok": True}, request, token)


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    auth.revoke_session(request.cookies.get(auth.COOKIE_NAME))   # a copied cookie stops working too
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


@app.post("/api/auth/setup")
def auth_setup(body: SetupLoginRequest, request: Request):
    """Turn the login on. Only allowed while no login exists."""
    if auth.auth_enabled():
        raise HTTPException(409, "A login is already set up")
    try:
        auth.set_login(body.username, body.password)
    except auth.LoginError as e:
        raise HTTPException(400, str(e))
    logger.info("Login set up for user '%s'", auth.current_username())
    return _with_session({"ok": True}, request, auth.create_session())


@app.put("/api/auth/credentials")
def auth_change(body: ChangeLoginRequest, request: Request):
    """Change username and/or password. Needs the current password. Signs out other devices
    when the password changes; this device gets a fresh session."""
    if not auth.auth_enabled():
        raise HTTPException(409, "No login is set up")
    address = _client_address(request)
    if (locked := _locked_response(address)):
        return locked
    current = auth.read_session(request.cookies.get(auth.COOKIE_NAME))
    remember = bool(current and current.remember)
    if not auth.check_current_password(address, body.current_password):
        time.sleep(1)
        return JSONResponse({"detail": "Current password is incorrect"}, status_code=403)
    try:
        auth.set_login(body.username, body.new_password or None)
    except auth.LoginError as e:
        raise HTTPException(400, str(e))
    logger.info("Login updated for user '%s'", auth.current_username())
    return _with_session({"ok": True}, request, auth.create_session(remember=remember))


@app.post("/api/auth/disable")
def auth_disable(body: DisableLoginRequest, request: Request):
    """Turn the login off. Needs the current password."""
    if not auth.auth_enabled():
        return {"ok": True}
    address = _client_address(request)
    if (locked := _locked_response(address)):
        return locked
    if not auth.check_current_password(address, body.current_password):
        time.sleep(1)
        return JSONResponse({"detail": "Current password is incorrect"}, status_code=403)
    auth.remove_login()
    logger.warning("Login turned off")
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


@app.get("/api/photos")
def list_photos(
    q: str = Query(None, description="Search query"),
    folder: str = Query(None, description="Filter by folder path"),
    date_from: str = Query(None, description="Filter from date (ISO format)"),
    date_to: str = Query(None, description="Filter to date (ISO format)"),
    type: str = Query(None, description="Filter by type: image or video"),
    limit: int = Query(200, ge=1, le=50000),
    offset: int = Query(0, ge=0),
    sort: str = Query("date", pattern="^(date|modified|name|size|duration|random)$",
                      description="Sort field"),
    order: str = Query("desc", pattern="^(asc|desc)$", description="Sort direction"),
    seed: str = Query(None, max_length=64, description="Seed for random sort (keeps order stable across pages)"),
):
    photos, total = search_photos(
        query=q, folder=folder, date_from=date_from, date_to=date_to,
        photo_type=type, limit=limit, offset=offset,
        sort=sort, order=order, seed=seed,
    )

    items = [_format_photo(p) for p in photos]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@app.get("/api/folders")
def list_folders():
    return get_folder_tree()


@app.get("/api/map-photos")
def list_map_photos(
    q: str = Query(None, description="Search query"),
    folder: str = Query(None, description="Filter by folder path"),
    limit: int = Query(20000, ge=1, le=100000),
):
    photos = get_map_photos(query=q, folder=folder, limit=limit)
    items = [_format_photo(p) for p in photos]
    return {"items": items, "total": len(items)}


@app.get("/api/map-clusters")
def list_map_clusters(
    q: str = Query(None),
    folder: str = Query(None),
    country: str = Query(None),
    city: str = Query(None),
):
    """Return pre-clustered map data for fast rendering."""
    clusters = get_map_clusters(query=q, folder=folder, country=country, city=city)
    return {
        "clusters": [
            {
                "id": c["cluster_key"],
                "label": c["label"],
                "country": c["country"],
                "city": c["city"],
                "lat": c["lat"],
                "lng": c["lng"],
                "count": c["count"],
                "thumbnailUrl": f"/api/thumbnails/{c['sample_id']}" if c.get("sample_thumb") else None,
            }
            for c in clusters
        ],
        "total": sum(c["count"] for c in clusters),
    }


@app.get("/api/map-countries")
def list_map_countries():
    return get_map_countries()


@app.get("/api/map-cities")
def list_map_cities(country: str = Query(None)):
    return get_map_cities(country=country)


@app.get("/api/photos/{photo_id}")
def get_photo(photo_id: str):
    photo = get_photo_by_id(photo_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")

    filepath = os.path.join(PHOTOS_DIR, photo["path"])
    if not os.path.exists(filepath):
        purge_stale_photos([photo["path"]])
        raise HTTPException(status_code=404, detail="Photo not found")

    return photo


@app.get("/api/thumbnails/{photo_id}")
def get_thumbnail(photo_id: str):
    photo = get_photo_by_id(photo_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")

    filepath = os.path.join(PHOTOS_DIR, photo["path"])
    if not os.path.exists(filepath):
        purge_stale_photos([photo["path"]])
        raise HTTPException(status_code=404, detail="File not found on disk")

    thumb_path = None
    if photo.get("thumbnail_path"):
        thumb_path = os.path.join(THUMB_DIR, photo["thumbnail_path"])

    if not thumb_path or not os.path.exists(thumb_path):
        regenerated_rel = (
            generate_video_thumbnail(filepath, photo_id)
            if photo.get("type") == "video"
            else generate_thumbnail(filepath, photo_id)
        )
        if not regenerated_rel:
            raise HTTPException(status_code=404, detail="Thumbnail file missing")
        thumb_path = os.path.join(THUMB_DIR, regenerated_rel)

    media_type = "image/webp" if thumb_path.endswith(".webp") else "image/jpeg"
    return FileResponse(thumb_path, media_type=media_type, headers={"Cache-Control": "public, max-age=2592000"})


_cache_locks: dict[str, threading.Lock] = {}
_cache_locks_guard = threading.Lock()


def _get_cache_lock(key: str) -> threading.Lock:
    with _cache_locks_guard:
        lock = _cache_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _cache_locks[key] = lock
        return lock


def convert_image_to_jpeg(source: str, photo_id: str) -> Optional[str]:
    """Convert HEIC/TIFF/BMP etc to JPEG for browser compatibility. Cached atomically."""
    out_path = os.path.join(CONVERT_DIR, f"{photo_id}.jpg")
    if os.path.exists(out_path):
        return out_path
    with _get_cache_lock(f"convert:{photo_id}"):
        if os.path.exists(out_path):
            return out_path
        tmp_path = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            from PIL import Image, ImageOps
            from pillow_heif import register_heif_opener
            register_heif_opener()
            with Image.open(source) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB",):
                    img = img.convert("RGB")
                img.save(tmp_path, "JPEG", quality=90, optimize=True)
            os.replace(tmp_path, out_path)
            return out_path
        except Exception as e:
            logger.warning(f"Image conversion failed for {source}: {e}")
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return None


def ranged_file_response(filepath: str, media_type: str, request: Request):
    """Serve a file with HTTP Range support for efficient video streaming."""
    file_size = os.path.getsize(filepath)
    range_header = request.headers.get("range")

    if not range_header or file_size == 0:
        return FileResponse(filepath, media_type=media_type, headers={
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=604800",
        })

    # Parse single byte range: bytes=start-end | bytes=start- | bytes=-suffix
    if not range_header.startswith("bytes="):
        raise HTTPException(status_code=416, detail="Invalid Range header")
    range_spec = range_header[len("bytes="):].strip()
    if "," in range_spec or "-" not in range_spec:
        raise HTTPException(status_code=416, detail="Unsupported Range header")

    start_str, end_str = range_spec.split("-", 1)
    try:
        if start_str == "":
            # Suffix range: last N bytes
            suffix_len = int(end_str)
            if suffix_len <= 0:
                raise ValueError("suffix must be positive")
            start = max(0, file_size - suffix_len)
            end = file_size - 1
        else:
            start = int(start_str)
            end = int(end_str) if end_str else file_size - 1
    except ValueError:
        raise HTTPException(status_code=416, detail="Malformed Range header")

    if start < 0 or start >= file_size or end < start:
        return JSONResponse(
            {"detail": "Range Not Satisfiable"},
            status_code=416,
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    end = min(end, file_size - 1)
    length = end - start + 1

    def file_chunk():
        with open(filepath, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    return StreamingResponse(
        file_chunk(),
        status_code=206,
        media_type=media_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(length),
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=604800",
        },
    )


def transcode_to_mp4(source: str, photo_id: str) -> Optional[str]:
    """Transcode a video to H.264 MP4 for browser compatibility. Returns cached path atomically."""
    out_path = os.path.join(TRANSCODE_DIR, f"{photo_id}.mp4")
    if os.path.exists(out_path):
        return out_path
    with _get_cache_lock(f"transcode:{photo_id}"):
        if os.path.exists(out_path):
            return out_path
        tmp_path = os.path.join(TRANSCODE_DIR, f".{photo_id}.{os.getpid()}.{threading.get_ident()}.tmp.mp4")
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-i", source,
                    "-c:v", "libx264", "-preset", "fast", "-crf", "23",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    "-y", tmp_path,
                ],
                capture_output=True, timeout=600,
            )
            if result.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                os.replace(tmp_path, out_path)
                return out_path
            logger.warning(f"Transcode failed for {source} (rc={result.returncode})")
        except Exception as e:
            logger.warning(f"Transcode failed for {source}: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return None


@app.get("/api/media/{photo_id}")
def get_media(photo_id: str, request: Request):
    photo = get_photo_by_id(photo_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")

    filepath = os.path.join(PHOTOS_DIR, photo["path"])
    if not os.path.exists(filepath):
        purge_stale_photos([photo["path"]])
        raise HTTPException(status_code=404, detail="File not found on disk")

    ext = os.path.splitext(filepath)[1].lower()

    # Convert unsupported image formats to JPEG
    if ext in NEEDS_IMAGE_CONVERT:
        converted = convert_image_to_jpeg(filepath, photo_id)
        if converted:
            return FileResponse(converted, media_type="image/jpeg", headers={
                "Cache-Control": "public, max-age=2592000",
            })

    # Transcode non-MP4 videos to H.264 for browser compatibility
    if ext in NEEDS_TRANSCODE:
        transcoded = transcode_to_mp4(filepath, photo_id)
        if transcoded:
            return ranged_file_response(transcoded, "video/mp4", request)
        # Fall through to serve original if transcode fails

    media_types = {
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
        ".tiff": "image/tiff", ".tif": "image/tiff", ".heic": "image/heic",
        ".avif": "image/avif",
        ".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo",
        ".mkv": "video/x-matroska", ".webm": "video/webm", ".m4v": "video/mp4",
    }

    mt = media_types.get(ext, "application/octet-stream")

    # Use range response for all video files
    if mt.startswith("video/"):
        return ranged_file_response(filepath, mt, request)

    return FileResponse(filepath, media_type=mt, headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/stats")
def stats():
    return get_stats()


def _format_photo(p: dict) -> dict:
    return {
        "id": p["id"],
        "filename": p["filename"],
        "path": p["path"],
        "folder": p["folder"],
        "type": p["type"],
        "width": p["width"],
        "height": p["height"],
        "thumbnailUrl": f"/api/thumbnails/{p['id']}" if p.get("thumbnail_path") else None,
        "fullUrl": f"/api/media/{p['id']}",
        "fileSize": p["file_size"],
        "fileHash": p.get("file_hash"),
        "duration": p.get("duration"),
        "metadata": {
            "dateTaken": p["date_taken"],
            "location": p["location"],
            "camera": p["camera"],
            "lens": p["lens"],
            "iso": p["iso"],
            "aperture": p["aperture"],
            "shutterSpeed": p["shutter_speed"],
            "gpsLat": p["gps_lat"],
            "gpsLng": p["gps_lng"],
            "country": p.get("country"),
            "city": p.get("city"),
        },
        "createdAt": p["date_taken"] or p["file_modified_at"],
    }


def _format_trash_item(p: dict) -> dict:
    return {
        "id": p["id"],
        "filename": p["filename"],
        "originalPath": p["original_path"],
        "folder": p["folder"],
        "type": p["type"],
        "width": p["width"],
        "height": p["height"],
        "thumbnailUrl": f"/api/trash/thumbnails/{p['id']}" if p.get("thumbnail_path") else None,
        "fileSize": p["file_size"],
        "deletedAt": p["deleted_at"],
        "metadata": {
            "dateTaken": p["date_taken"],
            "location": p["location"],
            "camera": p["camera"],
        },
    }


@app.get("/api/duplicates")
def list_duplicates():
    photos = get_duplicate_photos()

    # Purge stale
    stale_paths = [
        p["path"] for p in photos
        if not os.path.exists(os.path.join(PHOTOS_DIR, p["path"]))
    ]
    if stale_paths:
        purge_stale_photos(stale_paths)
        stale_set = set(stale_paths)
        photos = [p for p in photos if p["path"] not in stale_set]

    # Group by file_hash
    groups: dict[str, list] = {}
    for p in photos:
        h = p["file_hash"]
        if h not in groups:
            groups[h] = []
        groups[h].append(_format_photo(p))

    # Only keep groups with 2+ items
    result = [{"hash": h, "photos": items} for h, items in groups.items() if len(items) >= 2]

    total_duplicates = sum(len(g["photos"]) - 1 for g in result)
    return {"groups": result, "totalGroups": len(result), "totalDuplicates": total_duplicates}


class DeletePhotosRequest(BaseModel):
    ids: list[str]


@app.post("/api/photos/delete")
def delete_photos_endpoint(req: DeletePhotosRequest):
    """Delete photos by ID — moves files to trash for 30-day recovery."""
    removed = delete_photos_by_ids(req.ids)
    moved_to_trash = 0

    for entry in removed:
        source_file = os.path.join(PHOTOS_DIR, entry["path"])
        trash_filename = f"{entry['id']}_{entry['filename']}"
        trash_path = os.path.join(TRASH_DIR, trash_filename)

        file_moved = False
        if os.path.exists(source_file):
            try:
                shutil.move(source_file, trash_path)
                file_moved = True
                moved_to_trash += 1
                logger.info(f"Moved to trash: {entry['path']}")
            except OSError as e:
                # Re-insert into photos DB if the move failed so DB stays consistent with disk
                logger.warning(f"Failed to move to trash {entry['path']}: {e}")
                try:
                    upsert_photo(entry)
                except Exception:
                    pass
                continue

        # Add to trash DB table
        add_to_trash({
            "id": entry["id"],
            "filename": entry["filename"],
            "original_path": entry["path"],
            "trash_path": trash_filename if file_moved else "",
            "folder": entry["folder"],
            "type": entry["type"],
            "width": entry["width"],
            "height": entry["height"],
            "file_size": entry["file_size"],
            "duration": entry.get("duration"),
            "date_taken": entry.get("date_taken"),
            "location": entry.get("location"),
            "camera": entry.get("camera"),
            "lens": entry.get("lens"),
            "iso": entry.get("iso"),
            "aperture": entry.get("aperture"),
            "shutter_speed": entry.get("shutter_speed"),
            "gps_lat": entry.get("gps_lat"),
            "gps_lng": entry.get("gps_lng"),
            "thumbnail_path": entry.get("thumbnail_path"),
            "file_hash": entry.get("file_hash"),
            "phash": entry.get("phash"),
            "country": entry.get("country"),
            "city": entry.get("city"),
            "file_modified_at": entry.get("file_modified_at"),
        })

    if removed:
        _cleanup_cache["data"] = None

    return {"deleted": len(removed), "movedToTrash": moved_to_trash, "ids": [r["id"] for r in removed]}


# ── Trash endpoints ───────────────────────────────────────────────

@app.get("/api/trash")
def list_trash():
    """List all items currently in the trash."""
    items = get_trash_items()
    return {
        "items": [_format_trash_item(i) for i in items],
        "total": len(items),
    }


@app.get("/api/trash/thumbnails/{item_id}")
def get_trash_thumbnail(item_id: str):
    """Serve thumbnail for a trashed item (thumbnails are kept until permanent delete)."""
    item = get_trash_item_by_id(item_id)
    if not item or not item.get("thumbnail_path"):
        raise HTTPException(status_code=404, detail="Thumbnail not found")

    thumb_path = os.path.join(THUMB_DIR, item["thumbnail_path"])
    if not os.path.exists(thumb_path):
        raise HTTPException(status_code=404, detail="Thumbnail file missing")

    media_type = "image/webp" if thumb_path.endswith(".webp") else "image/jpeg"
    return FileResponse(thumb_path, media_type=media_type, headers={"Cache-Control": "public, max-age=2592000"})


class RestoreRequest(BaseModel):
    ids: list[str]


@app.post("/api/trash/restore")
def restore_from_trash(req: RestoreRequest):
    """Restore items from trash back to their original location."""
    items = remove_from_trash(req.ids)
    restored = 0

    for item in items:
        trash_file = os.path.join(TRASH_DIR, item["trash_path"]) if item.get("trash_path") else None
        original_path = os.path.join(PHOTOS_DIR, item["original_path"])

        if trash_file and os.path.exists(trash_file):
            try:
                os.makedirs(os.path.dirname(original_path), exist_ok=True)
                shutil.move(trash_file, original_path)
                restored += 1
                logger.info(f"Restored from trash: {item['original_path']}")

                # Re-add to photos DB so it shows up immediately
                upsert_photo({
                    "id": item["id"],
                    "filename": item["filename"],
                    "path": item["original_path"],
                    "folder": item["folder"],
                    "type": item["type"],
                    "width": item["width"],
                    "height": item["height"],
                    "file_size": item["file_size"],
                    "duration": item.get("duration"),
                    "date_taken": item.get("date_taken"),
                    "location": item.get("location"),
                    "camera": item.get("camera"),
                    "lens": item.get("lens"),
                    "iso": item.get("iso"),
                    "aperture": item.get("aperture"),
                    "shutter_speed": item.get("shutter_speed"),
                    "gps_lat": item.get("gps_lat"),
                    "gps_lng": item.get("gps_lng"),
                    "thumbnail_path": item.get("thumbnail_path"),
                    "file_hash": item.get("file_hash"),
                    "phash": item.get("phash"),
                    "country": item.get("country"),
                    "city": item.get("city"),
                    "file_modified_at": item.get("file_modified_at"),
                })
            except OSError as e:
                logger.warning(f"Failed to restore {item['original_path']}: {e}")
                # Put back into trash DB so the trashed file isn't orphaned
                try:
                    add_to_trash(item)
                except Exception:
                    pass

    if restored:
        _cleanup_cache["data"] = None

    return {"restored": restored, "ids": [i["id"] for i in items]}


class EmptyTrashRequest(BaseModel):
    ids: Optional[list[str]] = None  # None = empty all


@app.post("/api/trash/empty")
def empty_trash(req: EmptyTrashRequest):
    """Permanently delete items from trash. Pass ids=null to empty all."""
    if req.ids:
        items = remove_from_trash(req.ids)
    else:
        items = get_trash_items()
        remove_from_trash([i["id"] for i in items])

    deleted = 0
    for item in items:
        # Delete the trashed file
        if item.get("trash_path"):
            trash_file = os.path.join(TRASH_DIR, item["trash_path"])
            if os.path.exists(trash_file):
                try:
                    os.remove(trash_file)
                    deleted += 1
                except OSError as e:
                    logger.warning(f"Failed to permanently delete {trash_file}: {e}")

        # Clean up cached files
        _cleanup_cached_files(item["id"], item.get("thumbnail_path"))

    return {"deleted": deleted}


@app.post("/api/reindex")
def reindex(
    full: bool = Query(True, description="Reprocess all files, even unchanged ones"),
    quick: bool = Query(False, description="Quick mode: only scan files not yet in the database"),
):
    # Quick mode overrides full
    force_full = full and not quick
    if not _start_indexer_thread(force_full=force_full, quick=quick):
        return JSONResponse(
            status_code=409,
            content={"message": "Indexing already in progress", "status": indexing_status},
        )
    return {"message": "Reindexing started", "status": indexing_status, "full": force_full, "quick": quick}


@app.get("/api/index-status")
def index_status():
    return indexing_status


_cleanup_cache = {"data": None, "ts": 0}

@app.get("/api/cleanup")
def cleanup_suggestions():
    """Analyze library for cleanup: screenshots, short videos, large videos, similar groups, duplicates."""
    import time
    now = time.time()
    # Cache for 60 seconds to avoid expensive recomputation
    if _cleanup_cache["data"] is not None and now - _cleanup_cache["ts"] < 60:
        return _cleanup_cache["data"]

    data = get_cleanup_data()

    # Format all items
    result = {
        "screenshots": [_format_photo(p) for p in data["screenshots"]],
        "shortVideos": [_format_photo(p) for p in data["shortVideos"]],
        "largeVideos": [_format_photo(p) for p in data["largeVideos"]],
        "similarGroups": [
            [_format_photo(p) for p in group]
            for group in data["similarGroups"]
        ],
        "similarVideoGroups": [
            [_format_photo(p) for p in group]
            for group in data["similarVideoGroups"]
        ],
        "duplicateGroups": [
            [_format_photo(p) for p in group]
            for group in data["duplicateGroups"]
        ],
    }

    # Summary stats
    result["summary"] = {
        "screenshotCount": len(result["screenshots"]),
        "screenshotSize": sum(p["fileSize"] for p in result["screenshots"]),
        "shortVideoCount": len(result["shortVideos"]),
        "shortVideoSize": sum(p["fileSize"] for p in result["shortVideos"]),
        "largeVideoCount": len(result["largeVideos"]),
        "largeVideoSize": sum(p["fileSize"] for p in result["largeVideos"]),
        "similarGroupCount": len(result["similarGroups"]),
        "similarPhotoCount": sum(len(g) for g in result["similarGroups"]),
        "similarVideoGroupCount": len(result["similarVideoGroups"]),
        "similarVideoCount": sum(len(g) for g in result["similarVideoGroups"]),
        "similarVideoSize": sum(
            sum(p["fileSize"] for p in g[1:])  # wasted size (all but largest)
            for g in result["similarVideoGroups"]
        ),
        "duplicateGroupCount": len(result["duplicateGroups"]),
        "duplicatePhotoCount": sum(len(g) for g in result["duplicateGroups"]),
        "duplicateSize": sum(
            sum(p["fileSize"] for p in g[1:])  # wasted size (all but first)
            for g in result["duplicateGroups"]
        ),
    }

    _cleanup_cache["data"] = result
    _cleanup_cache["ts"] = now
    return result


@app.get("/api/health")
def health():
    return {"status": "ok", "photos_dir": PHOTOS_DIR}


# ── Album endpoints ──────────────────────────────────────────────

class CreateAlbumRequest(BaseModel):
    name: str
    description: str = ""

class UpdateAlbumRequest(BaseModel):
    name: str
    description: str = ""
    cover_photo_id: Optional[str] = None

class AlbumPhotosRequest(BaseModel):
    photo_ids: list[str]


@app.get("/api/albums")
def list_albums():
    albums = get_albums()
    return {
        "items": [
            {
                "id": a["id"],
                "name": a["name"],
                "description": a.get("description", ""),
                "photoCount": a["photo_count"],
                "coverUrl": _album_cover_url(a),
                "createdAt": a["created_at"],
                "updatedAt": a["updated_at"],
            }
            for a in albums
        ]
    }


def _album_cover_url(a: dict) -> Optional[str]:
    """Resolve album cover thumbnail URL: explicit cover_photo_id first, then latest photo."""
    if a.get("cover_photo_id") and a.get("explicit_cover_thumb"):
        return f"/api/thumbnails/{a['cover_photo_id']}"
    if a.get("cover_thumb"):
        # Fallback: latest photo thumbnail
        try:
            thumb = a["cover_thumb"]
            # Extract photo id from thumbnail path
            base = os.path.splitext(os.path.basename(thumb))[0]
            return f"/api/thumbnails/{base}"
        except Exception:
            pass
    return None


@app.post("/api/albums")
def create_album_endpoint(req: CreateAlbumRequest):
    import uuid
    album_id = str(uuid.uuid4())[:8]
    album = create_album(album_id, req.name, req.description)
    return {"id": album["id"], "name": album["name"]}


@app.put("/api/albums/{album_id}")
def update_album_endpoint(album_id: str, req: UpdateAlbumRequest):
    album = get_album_by_id(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    update_album(album_id, req.name, req.description, req.cover_photo_id)
    return {"ok": True}


@app.delete("/api/albums/{album_id}")
def delete_album_endpoint(album_id: str):
    album = get_album_by_id(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    delete_album(album_id)
    return {"ok": True}


@app.get("/api/albums/{album_id}/photos")
def list_album_photos(
    album_id: str,
    limit: int = Query(500, ge=1, le=50000),
    offset: int = Query(0, ge=0),
):
    album = get_album_by_id(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    photos, total = get_album_photos(album_id, limit=limit, offset=offset)
    return {"items": [_format_photo(p) for p in photos], "total": total}


@app.post("/api/albums/{album_id}/photos")
def add_to_album(album_id: str, req: AlbumPhotosRequest):
    album = get_album_by_id(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    add_photos_to_album(album_id, req.photo_ids)
    return {"ok": True, "added": len(req.photo_ids)}


@app.post("/api/albums/{album_id}/photos/remove")
def remove_from_album(album_id: str, req: AlbumPhotosRequest):
    album = get_album_by_id(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    remove_photos_from_album(album_id, req.photo_ids)
    return {"ok": True, "removed": len(req.photo_ids)}


# ── Recently added endpoint ───────────────────────────────────────

@app.get("/api/recent")
def list_recent(limit: int = Query(200, ge=1, le=5000)):
    photos, total = get_recent_photos(limit=limit)
    return {"items": [_format_photo(p) for p in photos], "total": total}


# ── Settings endpoints ────────────────────────────────────────────

class SettingUpdate(BaseModel):
    value: str

@app.get("/api/settings")
def list_settings():
    return get_all_settings()

@app.put("/api/settings/{key}")
def update_setting(key: str, body: SettingUpdate):
    allowed_keys = {"geocode_language"}
    if key not in allowed_keys:
        raise HTTPException(status_code=400, detail=f"Unknown setting: {key}")
    set_setting(key, body.value)
    return {"ok": True, "key": key, "value": body.value}


# ── Upload endpoints ──────────────────────────────────────────────

def _index_uploaded_file(abs_path: str) -> Optional[str]:
    """Index one new file straight away so it shows up without a rescan. Returns its id."""
    root_dir = os.path.realpath(PHOTOS_DIR)
    result = _process_single_file((os.path.realpath(abs_path), root_dir, {}, get_setting("geocode_language", "en")))
    if not result:
        return None
    upsert_photo(result)
    _cleanup_cache["data"] = None   # duplicates / cleanup suggestions may have changed
    return result["id"]


def _find_library_copy(abs_path: str) -> Optional[str]:
    """Path of an indexed file with exactly the same content as abs_path, if there is one.
    Only files of the same size are read, so this stays fast on big libraries."""
    root_dir = os.path.realpath(PHOTOS_DIR)
    rel_self = os.path.relpath(os.path.realpath(abs_path), root_dir).replace(os.sep, "/")
    for rel in get_paths_by_size(os.path.getsize(abs_path)):
        if rel == rel_self:
            continue
        other = os.path.join(root_dir, rel)
        if os.path.isfile(other) and reddit_dl.same_content(abs_path, other):
            return rel
    return None


download_manager = uploads.DownloadManager(
    on_file_ready=_index_uploaded_file, find_library_copy=_find_library_copy,
)
# Folders linked to a Reddit profile and refreshed on a schedule; never while a scan runs
reddit_scheduler = reddit_schedule.RedditScheduler(
    download_manager, is_busy=lambda: bool(indexing_status["running"]),
)


def _bad_request(e: Exception):
    raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/upload/folders")
def upload_folders():
    """Every folder in the library on disk, including empty ones (the sidebar only shows
    folders that already hold media)."""
    return {"folders": uploads.list_library_folders()}


class CreateFolderRequest(BaseModel):
    parent: Optional[str] = None   # "" / null = top level
    name: str


@app.post("/api/upload/folders")
def upload_create_folder(req: CreateFolderRequest):
    try:
        path = uploads.create_library_folder(req.parent, req.name)
    except uploads.UploadError as e:
        _bad_request(e)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Could not create folder: {e.strerror}")
    logger.info(f"Created folder: {path}")
    return {"path": path}


@app.post("/api/upload")
async def upload_file(
    request: Request,
    filename: str = Query(..., max_length=512),
    folder: str = Query("", max_length=1024),
    last_modified: Optional[float] = Query(None, description="File's own modified time, ms since epoch"),
):
    """Upload one photo or video. The request body is the raw file; it is streamed to disk,
    so files of any size work without being held in memory or in /tmp."""
    try:
        dest_dir, _ = uploads.resolve_folder(folder)
        name = uploads.sanitize_filename(filename)
    except uploads.UploadError as e:
        _bad_request(e)

    tmp_path = uploads.temp_upload_path(dest_dir)
    size = 0
    try:
        with open(tmp_path, "wb") as out:
            async for chunk in request.stream():
                if chunk:
                    await run_in_threadpool(out.write, chunk)
                    size += len(chunk)
    except Exception as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        logger.warning(f"Upload of {name} interrupted: {e}")
        raise HTTPException(status_code=400, detail="Upload was interrupted")

    if size == 0:
        os.remove(tmp_path)
        raise HTTPException(status_code=400, detail="The file is empty")

    # Keep the file's own date: it's the fallback when there's no EXIF date
    mtime = last_modified / 1000 if last_modified and last_modified > 0 else None
    try:
        final_path = await run_in_threadpool(uploads.place_file, tmp_path, dest_dir, name, mtime)
    except OSError as e:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise HTTPException(status_code=500, detail=f"Could not save file: {e.strerror}")

    rel_path = os.path.relpath(final_path, os.path.realpath(PHOTOS_DIR)).replace(os.sep, "/")
    logger.info(f"Uploaded: {rel_path} ({size} bytes)")

    photo = None
    try:
        photo_id = await run_in_threadpool(_index_uploaded_file, final_path)
        if photo_id:
            p = get_photo_by_id(photo_id)
            photo = _format_photo(p) if p else None
    except Exception as e:
        logger.warning(f"Indexing uploaded file failed for {rel_path}: {e}")

    return {"path": rel_path, "filename": os.path.basename(final_path), "photo": photo}


class UrlUploadRequest(BaseModel):
    url: str
    folder: Optional[str] = None
    # Reddit profile links only: save into a subfolder named after the user (default),
    # or straight into `folder`
    user_subfolder: bool = True
    # Reddit profile links only: limit to posts from the most recent N days (None = all time)
    max_age_days: Optional[int] = None
    # Reddit profile links only: 'all' (default), 'videos', or 'images'
    media_type: str = "all"


@app.post("/api/upload/url")
def upload_from_url(req: UrlUploadRequest):
    """Download a video (YouTube and the many other sites yt-dlp supports) or a direct
    link to a photo/video into the library. A Reddit profile link downloads every photo
    and video that user has posted, into a subfolder named after them. Returns a job to poll."""
    try:
        job = download_manager.start(
            req.url,
            req.folder,
            user_subfolder=req.user_subfolder,
            max_age_days=req.max_age_days,
            media_type=req.media_type,
        )
    except uploads.UploadError as e:
        _bad_request(e)
    return job.to_dict()


# ── Reddit login (cookies from the user's browser) ─────────────────

@app.get("/api/reddit/login")
def reddit_login_status():
    """Whether Reddit cookies are saved (never returns the cookies themselves)."""
    return uploads.reddit_login_status()


@app.post("/api/reddit/login")
async def reddit_login_save(request: Request):
    """Save cookies exported from a browser signed in to Reddit. Body: the export as text
    (Netscape cookies.txt or a JSON list). Checked with Reddit before it's kept."""
    body = await request.body()
    if len(body) > 1_000_000:
        raise HTTPException(status_code=400, detail="That file is too big to be a cookies export")
    try:
        return await run_in_threadpool(uploads.save_reddit_cookies, body.decode("utf-8", errors="replace"))
    except uploads.UploadError as e:
        _bad_request(e)


@app.delete("/api/reddit/login")
def reddit_login_remove():
    uploads.remove_reddit_cookies()
    return uploads.reddit_login_status()


# ── Folders kept in sync with a Reddit profile ─────────────────────

class RedditSubscriptionCreate(BaseModel):
    user: str                          # username, u/name or profile link
    folder: Optional[str] = None       # "" / null = top level
    user_subfolder: bool = True        # save into a subfolder named after the user
    frequency: str = "daily"           # 6h | daily | weekly
    media_type: str = "all"            # all | videos | images
    initial_max_age_days: Optional[int] = None   # first run only: posts from the last N days (None = all)
    run_now: bool = True


class RedditSubscriptionUpdate(BaseModel):
    frequency: Optional[str] = None
    enabled: Optional[bool] = None
    media_type: Optional[str] = None


@app.get("/api/reddit/subscriptions")
def list_reddit_subscriptions():
    return {"items": reddit_scheduler.list()}


@app.post("/api/reddit/subscriptions")
def create_reddit_subscription(req: RedditSubscriptionCreate):
    """Link a folder to a Reddit user; their new posts are downloaded into it on a schedule."""
    try:
        return reddit_scheduler.create(
            req.user, req.folder, req.user_subfolder, req.frequency, req.media_type,
            req.initial_max_age_days, req.run_now,
        )
    except reddit_schedule.ScheduleError as e:
        _bad_request(e)


@app.patch("/api/reddit/subscriptions/{sub_id}")
def update_reddit_subscription(sub_id: str, req: RedditSubscriptionUpdate):
    try:
        return reddit_scheduler.update(sub_id, req.frequency, req.enabled, req.media_type)
    except KeyError:
        raise HTTPException(status_code=404, detail="Not found")
    except reddit_schedule.ScheduleError as e:
        _bad_request(e)


@app.delete("/api/reddit/subscriptions/{sub_id}")
def delete_reddit_subscription(sub_id: str):
    """Unlink the folder. Files already downloaded stay in the library."""
    if not reddit_scheduler.delete(sub_id):
        raise HTTPException(status_code=404, detail="Not found")
    return {"ok": True}


@app.post("/api/reddit/subscriptions/{sub_id}/run")
def run_reddit_subscription(sub_id: str):
    """Check for new posts now instead of waiting for the schedule."""
    try:
        return reddit_scheduler.run_now(sub_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Not found")
    except reddit_schedule.ScheduleError as e:
        _bad_request(e)


@app.get("/api/upload/jobs")
def list_upload_jobs():
    return {"items": [j.to_dict() for j in download_manager.list_jobs()]}


@app.get("/api/upload/jobs/{job_id}")
def get_upload_job(job_id: str):
    job = download_manager.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job.to_dict()


@app.delete("/api/upload/jobs/{job_id}")
def cancel_upload_job(job_id: str):
    """Cancel a running download, or dismiss a finished one."""
    if not download_manager.cancel_or_dismiss(job_id):
        raise HTTPException(status_code=404, detail="Job not found")
    return {"ok": True}
