import sqlite3
import os
import hashlib
from typing import Optional

DB_PATH = os.environ.get("DB_PATH", "/data/db/snapvault.db")


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_db()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS photos (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            path TEXT NOT NULL UNIQUE,
            folder TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'image',
            width INTEGER DEFAULT 0,
            height INTEGER DEFAULT 0,
            file_size INTEGER DEFAULT 0,
            duration REAL,
            date_taken TEXT,
            location TEXT,
            camera TEXT,
            lens TEXT,
            iso INTEGER,
            aperture TEXT,
            shutter_speed TEXT,
            gps_lat REAL,
            gps_lng REAL,
            thumbnail_path TEXT,
            file_hash TEXT,
            phash TEXT,
            indexed_at TEXT DEFAULT (datetime('now')),
            file_modified_at TEXT,
            file_mtime_ns INTEGER,
            file_inode INTEGER
        );

        CREATE INDEX IF NOT EXISTS idx_photos_folder ON photos(folder);
        CREATE INDEX IF NOT EXISTS idx_photos_date ON photos(date_taken);
        CREATE INDEX IF NOT EXISTS idx_photos_location ON photos(location);
        CREATE INDEX IF NOT EXISTS idx_photos_camera ON photos(camera);
        CREATE INDEX IF NOT EXISTS idx_photos_type ON photos(type);
        CREATE INDEX IF NOT EXISTS idx_photos_path ON photos(path);
        CREATE INDEX IF NOT EXISTS idx_photos_file_hash ON photos(file_hash);

        CREATE TABLE IF NOT EXISTS trash (
            id TEXT PRIMARY KEY,
            filename TEXT NOT NULL,
            original_path TEXT NOT NULL,
            trash_path TEXT NOT NULL,
            folder TEXT NOT NULL,
            type TEXT NOT NULL DEFAULT 'image',
            width INTEGER DEFAULT 0,
            height INTEGER DEFAULT 0,
            file_size INTEGER DEFAULT 0,
            duration REAL,
            date_taken TEXT,
            location TEXT,
            camera TEXT,
            lens TEXT,
            iso INTEGER,
            aperture TEXT,
            shutter_speed TEXT,
            gps_lat REAL,
            gps_lng REAL,
            thumbnail_path TEXT,
            file_hash TEXT,
            file_modified_at TEXT,
            deleted_at TEXT DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_trash_deleted_at ON trash(deleted_at);
    """)
    # Add columns if missing (migration for existing DBs)
    # file_mtime_ns / file_inode let the incremental scan skip unchanged files with a
    # stat() alone. Rows indexed before they existed are filled in by the next scan.
    for col, col_type in [("duration", "REAL"), ("phash", "TEXT"), ("country", "TEXT"), ("city", "TEXT"),
                          ("file_mtime_ns", "INTEGER"), ("file_inode", "INTEGER")]:
        try:
            conn.execute(f"ALTER TABLE photos ADD COLUMN {col} {col_type}")
        except Exception:
            pass
    for col, col_type in [("duration", "REAL"), ("phash", "TEXT"), ("country", "TEXT"), ("city", "TEXT")]:
        try:
            conn.execute(f"ALTER TABLE trash ADD COLUMN {col} {col_type}")
        except Exception:
            pass
    conn.execute("CREATE INDEX IF NOT EXISTS idx_photos_phash ON photos(phash)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_photos_country ON photos(country)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_photos_city ON photos(city)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_photos_indexed_at ON photos(indexed_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_photos_file_size ON photos(file_size)")

    # Albums tables
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS albums (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            cover_photo_id TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS album_photos (
            album_id TEXT NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
            photo_id TEXT NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
            added_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (album_id, photo_id)
        );

        CREATE INDEX IF NOT EXISTS idx_album_photos_album ON album_photos(album_id);
        CREATE INDEX IF NOT EXISTS idx_album_photos_photo ON album_photos(photo_id);
    """)

    # Settings table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    # Folders kept in sync with a Reddit user's posts on a schedule
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reddit_subscriptions (
            id TEXT PRIMARY KEY,
            folder TEXT NOT NULL UNIQUE,
            reddit_user TEXT NOT NULL,
            frequency TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'all',
            initial_max_age_days INTEGER,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL,
            next_run_at REAL,
            last_run_at REAL,
            last_success_at REAL,
            last_status TEXT,
            last_error TEXT,
            last_files INTEGER
        )
    """)

    conn.commit()
    conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key: str, value: str):
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()


def get_all_settings() -> dict:
    conn = get_db()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {row["key"]: row["value"] for row in rows}


_UPSERT_SQL = """
    INSERT INTO photos (id, filename, path, folder, type, width, height,
        file_size, duration, date_taken, location, camera, lens, iso, aperture,
        shutter_speed, gps_lat, gps_lng, thumbnail_path, file_hash, phash,
        country, city, file_modified_at, file_mtime_ns, file_inode)
    VALUES (:id, :filename, :path, :folder, :type, :width, :height,
        :file_size, :duration, :date_taken, :location, :camera, :lens, :iso, :aperture,
        :shutter_speed, :gps_lat, :gps_lng, :thumbnail_path, :file_hash, :phash,
        :country, :city, :file_modified_at, :file_mtime_ns, :file_inode)
    ON CONFLICT(path) DO UPDATE SET
        filename=:filename, folder=:folder, type=:type, width=:width, height=:height,
        file_size=:file_size, duration=:duration, date_taken=:date_taken, location=:location, camera=:camera,
        lens=:lens, iso=:iso, aperture=:aperture, shutter_speed=:shutter_speed,
        gps_lat=:gps_lat, gps_lng=:gps_lng, thumbnail_path=:thumbnail_path,
        file_hash=:file_hash, phash=:phash, country=:country, city=:city,
        file_modified_at=:file_modified_at, file_mtime_ns=:file_mtime_ns, file_inode=:file_inode,
        indexed_at=datetime('now')
"""

# Columns callers may leave out (e.g. a row rebuilt from the trash table).
_UPSERT_OPTIONAL = ("file_mtime_ns", "file_inode")


def _upsert_params(photo: dict) -> dict:
    params = dict(photo)
    for key in _UPSERT_OPTIONAL:
        params.setdefault(key, None)
    return params


def upsert_photo(photo: dict):
    conn = get_db()
    conn.execute(_UPSERT_SQL, _upsert_params(photo))
    conn.commit()
    conn.close()


def upsert_photos_batch(photos: list[dict]):
    """Insert/update multiple photos in a single transaction."""
    if not photos:
        return
    conn = get_db()
    conn.executemany(_UPSERT_SQL, [_upsert_params(p) for p in photos])
    conn.commit()
    conn.close()


def remove_missing_photos(existing_paths: set[str]):
    """Remove DB entries for files that no longer exist on disk. Returns list of removed (path, id, thumbnail_path)."""
    conn = get_db()
    cursor = conn.execute("SELECT path, id, thumbnail_path FROM photos")
    db_entries = {row["path"]: (row["id"], row["thumbnail_path"]) for row in cursor.fetchall()}
    removed_paths = set(db_entries.keys()) - existing_paths
    removed_info = []
    if removed_paths:
        for p in removed_paths:
            photo_id, thumb = db_entries[p]
            removed_info.append({"path": p, "id": photo_id, "thumbnail_path": thumb})
        conn.executemany("DELETE FROM photos WHERE path = ?", [(p,) for p in removed_paths])
        conn.commit()
    conn.close()
    return removed_info


_SQL_CHUNK = 900


def _folder_condition(folder: str) -> tuple[str, list[str]]:
    """Match an exact folder or its subfolders without matching sibling prefixes like '2024_backup'."""
    escaped = folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "(folder = ? OR folder LIKE ? ESCAPE '\\')", [folder, f"{escaped}/%"]


def remove_photos_by_paths(paths: list[str]):
    """Remove specific DB entries by path. Returns list of removed (path, id, thumbnail_path)."""
    if not paths:
        return []

    unique_paths = list(dict.fromkeys(paths))
    removed_info = []

    conn = get_db()
    try:
        for i in range(0, len(unique_paths), _SQL_CHUNK):
            part = unique_paths[i:i + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in part)
            rows = conn.execute(
                f"SELECT path, id, thumbnail_path FROM photos WHERE path IN ({placeholders})",
                part,
            ).fetchall()
            removed_info.extend(
                {"path": row["path"], "id": row["id"], "thumbnail_path": row["thumbnail_path"]}
                for row in rows
            )

        if removed_info:
            conn.executemany("DELETE FROM photos WHERE path = ?", [(row["path"],) for row in removed_info])
            conn.commit()
    finally:
        conn.close()
    return removed_info


# Sort options exposed by /api/photos. Keys are what the frontend sends;
# values are the SQL expressions used. Only these are ever put into a query,
# so user input never reaches the SQL directly.
SORT_COLUMNS = {
    "date": "date_taken",              # EXIF date, falling back to filename date / file mtime (see indexer)
    "modified": "file_modified_at",
    "name": "filename COLLATE NOCASE",
    "size": "file_size",
    "duration": "duration",            # videos only; NULL for photos
}
DEFAULT_SORT = "date"


def _seeded_rank(photo_id: str, seed: str) -> int:
    """Deterministic pseudo-random rank so 'random' order is stable across pages."""
    digest = hashlib.md5(f"{seed}:{photo_id}".encode()).hexdigest()
    return int(digest[:12], 16)


def search_photos(
    query: Optional[str] = None,
    folder: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    photo_type: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    sort: Optional[str] = None,
    order: Optional[str] = None,
    seed: Optional[str] = None,
) -> tuple[list[dict], int]:
    conn = get_db()
    conditions = []
    params = []

    if query:
        conditions.append(
            "(filename LIKE ? OR location LIKE ? OR camera LIKE ? OR folder LIKE ?)"
        )
        q = f"%{query}%"
        params.extend([q, q, q, q])

    if folder:
        fcond, fparams = _folder_condition(folder)
        conditions.append(fcond)
        params.extend(fparams)

    if date_from:
        conditions.append("date_taken >= ?")
        params.append(date_from)

    if date_to:
        conditions.append("date_taken <= ?")
        params.append(date_to)

    if photo_type:
        conditions.append("type = ?")
        params.append(photo_type)

    where = " AND ".join(conditions) if conditions else "1=1"

    # Get total count
    count_row = conn.execute(f"SELECT COUNT(*) as cnt FROM photos WHERE {where}", params).fetchone()
    total = count_row["cnt"]

    # Build ORDER BY from the whitelist only
    direction = "ASC" if (order or "").lower() == "asc" else "DESC"
    if sort == "random":
        conn.create_function("seeded_rank", 2, _seeded_rank, deterministic=True)
        order_by = "seeded_rank(id, ?), id"
        order_params = [seed or "0"]
    else:
        col = SORT_COLUMNS.get(sort or DEFAULT_SORT, SORT_COLUMNS[DEFAULT_SORT])
        # Missing values (e.g. photos with no duration) always go last; id breaks ties
        # so pagination never repeats or skips items with equal values.
        order_by = f"({col.split()[0]} IS NULL), {col} {direction}, id {direction}"
        order_params = []

    # Get page
    rows = conn.execute(
        f"SELECT * FROM photos WHERE {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
        params + order_params + [limit, offset],
    ).fetchall()

    conn.close()
    return [dict(r) for r in rows], total


def get_folder_tree() -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        "SELECT folder, COUNT(*) as count FROM photos GROUP BY folder ORDER BY folder"
    ).fetchall()
    conn.close()

    # Build tree structure
    tree: dict = {}
    for row in rows:
        parts = row["folder"].split("/")
        current = tree
        for part in parts:
            if part not in current:
                current[part] = {"_count": 0, "_children": {}}
            current[part]["_count"] += row["count"]
            current = current[part]["_children"]

    def build_nodes(subtree: dict, prefix: str = "") -> list[dict]:
        nodes = []
        for name, data in sorted(subtree.items()):
            path = f"{prefix}/{name}" if prefix else name
            nodes.append({
                "path": path,
                "name": name,
                "photoCount": data["_count"],
                "children": build_nodes(data["_children"], path),
            })
        return nodes

    return build_nodes(tree)


def get_photo_by_id(photo_id: str) -> Optional[dict]:
    conn = get_db()
    row = conn.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_indexed_file_state() -> dict[str, dict]:
    """Return {path: {...}} with what the incremental scan needs to decide whether a file changed."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT path, file_hash, thumbnail_path, file_size, file_modified_at, file_mtime_ns, file_inode "
            "FROM photos"
        ).fetchall()
        return {row["path"]: dict(row) for row in rows}
    finally:
        conn.close()


def update_file_stat_batch(entries: list[dict]):
    """Record size/mtime/inode for files whose content is unchanged (no other columns touched)."""
    if not entries:
        return
    conn = get_db()
    try:
        conn.executemany(
            "UPDATE photos SET file_size=:file_size, file_modified_at=:file_modified_at, "
            "file_mtime_ns=:file_mtime_ns, file_inode=:file_inode "
            "WHERE path=:path",
            entries,
        )
        conn.commit()
    finally:
        conn.close()


def get_paths_by_size(size: int) -> list[str]:
    """Paths of indexed files with exactly this size (candidates for a duplicate check)."""
    conn = get_db()
    rows = conn.execute("SELECT path FROM photos WHERE file_size = ?", (size,)).fetchall()
    conn.close()
    return [row["path"] for row in rows]


def get_indexed_paths() -> set[str]:
    """Return a set of all indexed photo paths (fast — no hashes)."""
    conn = get_db()
    rows = conn.execute("SELECT path FROM photos").fetchall()
    conn.close()
    return {row["path"] for row in rows}


def get_stats() -> dict:
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) as cnt FROM photos").fetchone()["cnt"]
    images = conn.execute("SELECT COUNT(*) as cnt FROM photos WHERE type='image'").fetchone()["cnt"]
    videos = conn.execute("SELECT COUNT(*) as cnt FROM photos WHERE type='video'").fetchone()["cnt"]
    total_size = conn.execute("SELECT COALESCE(SUM(file_size), 0) as s FROM photos").fetchone()["s"]
    locations = conn.execute("SELECT COUNT(DISTINCT location) as cnt FROM photos WHERE location IS NOT NULL").fetchone()["cnt"]

    by_camera = [dict(r) for r in conn.execute(
        "SELECT camera as name, COUNT(*) as count FROM photos WHERE camera IS NOT NULL GROUP BY camera ORDER BY count DESC"
    ).fetchall()]

    by_location = [dict(r) for r in conn.execute(
        "SELECT location as name, COUNT(*) as count FROM photos WHERE location IS NOT NULL GROUP BY location ORDER BY count DESC"
    ).fetchall()]

    by_year = [dict(r) for r in conn.execute(
        "SELECT strftime('%Y', date_taken) as name, COUNT(*) as count FROM photos WHERE date_taken IS NOT NULL GROUP BY name ORDER BY name"
    ).fetchall()]

    by_country = [dict(r) for r in conn.execute(
        "SELECT country as name, COUNT(*) as count FROM photos WHERE country IS NOT NULL GROUP BY country ORDER BY count DESC"
    ).fetchall()]

    by_city = [dict(r) for r in conn.execute(
        "SELECT city as name, COUNT(*) as count FROM photos WHERE city IS NOT NULL GROUP BY city ORDER BY count DESC"
    ).fetchall()]

    conn.close()
    return {
        "total": total,
        "images": images,
        "videos": videos,
        "totalSize": total_size,
        "locations": locations,
        "byCamera": by_camera,
        "byLocation": by_location,
        "byYear": by_year,
        "byCountry": by_country,
        "byCity": by_city,
    }


def get_map_photos(
    query: Optional[str] = None,
    folder: Optional[str] = None,
    limit: int = 20000,
) -> list[dict]:
    """Return geotagged photos as server-side clusters grouped by city."""
    conn = get_db()
    conditions = ["gps_lat IS NOT NULL", "gps_lng IS NOT NULL"]
    params = []

    if query:
        conditions.append(
            "(filename LIKE ? OR location LIKE ? OR camera LIKE ? OR folder LIKE ? OR city LIKE ? OR country LIKE ?)"
        )
        q = f"%{query}%"
        params.extend([q, q, q, q, q, q])

    if folder:
        fcond, fparams = _folder_condition(folder)
        conditions.append(fcond)
        params.extend(fparams)

    where = " AND ".join(conditions)

    rows = conn.execute(
        f"""
        SELECT id, filename, path, folder, type, width, height, file_size,
               date_taken, location, camera, lens, iso, aperture,
               shutter_speed, gps_lat, gps_lng, thumbnail_path, file_modified_at,
               country, city
        FROM photos
        WHERE {where}
        ORDER BY date_taken DESC
        LIMIT ?
        """,
        params + [limit],
    ).fetchall()

    conn.close()
    return [dict(r) for r in rows]


def get_map_clusters(
    query: Optional[str] = None,
    folder: Optional[str] = None,
    country: Optional[str] = None,
    city: Optional[str] = None,
) -> list[dict]:
    """Return server-side clustered map data grouped by city (or coordinate grid for uncategorized)."""
    conn = get_db()
    conditions = ["gps_lat IS NOT NULL", "gps_lng IS NOT NULL"]
    params = []

    if query:
        conditions.append(
            "(filename LIKE ? OR location LIKE ? OR camera LIKE ? OR folder LIKE ? OR city LIKE ? OR country LIKE ?)"
        )
        q = f"%{query}%"
        params.extend([q, q, q, q, q, q])

    if folder:
        fcond, fparams = _folder_condition(folder)
        conditions.append(fcond)
        params.extend(fparams)

    if country:
        conditions.append("country = ?")
        params.append(country)

    if city:
        conditions.append("city = ?")
        params.append(city)

    where = " AND ".join(conditions)

    # Cluster by city when available, otherwise by coordinate grid (~10km)
    rows = conn.execute(
        f"""
        SELECT
            COALESCE(city, CAST(ROUND(gps_lat, 1) AS TEXT) || ',' || CAST(ROUND(gps_lng, 1) AS TEXT)) as cluster_key,
            COALESCE(location, city, country, 'Unknown') as label,
            country,
            city,
            AVG(gps_lat) as lat,
            AVG(gps_lng) as lng,
            COUNT(*) as count,
            MIN(id) as sample_id,
            thumbnail_path as sample_thumb
        FROM photos
        WHERE {where}
        GROUP BY cluster_key
        ORDER BY count DESC
        """,
        params,
    ).fetchall()

    conn.close()
    return [dict(r) for r in rows]


def get_map_countries() -> list[dict]:
    """Return list of countries with photo counts for map filtering."""
    conn = get_db()
    rows = conn.execute(
        "SELECT country as name, COUNT(*) as count FROM photos WHERE country IS NOT NULL AND gps_lat IS NOT NULL GROUP BY country ORDER BY count DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_map_cities(country: Optional[str] = None) -> list[dict]:
    """Return list of cities with photo counts, optionally filtered by country."""
    conn = get_db()
    conditions = ["city IS NOT NULL", "gps_lat IS NOT NULL"]
    params = []
    if country:
        conditions.append("country = ?")
        params.append(country)
    where = " AND ".join(conditions)
    rows = conn.execute(
        f"SELECT city as name, COUNT(*) as count FROM photos WHERE {where} GROUP BY city ORDER BY count DESC",
        params,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_duplicate_photos() -> list[dict]:
    """Find duplicate photos by file_hash. Returns all photos grouped by hash."""
    conn = get_db()
    try:
        dup_hashes = conn.execute(
            "SELECT file_hash FROM photos WHERE file_hash IS NOT NULL GROUP BY file_hash HAVING COUNT(*) > 1"
        ).fetchall()

        if not dup_hashes:
            return []

        hash_list = [row["file_hash"] for row in dup_hashes]
        result = []
        for i in range(0, len(hash_list), _SQL_CHUNK):
            part = hash_list[i:i + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in part)
            rows = conn.execute(
                f"SELECT * FROM photos WHERE file_hash IN ({placeholders}) ORDER BY file_hash, date_taken DESC",
                part,
            ).fetchall()
            result.extend(dict(r) for r in rows)
        return result
    finally:
        conn.close()


def delete_photos_by_ids(photo_ids: list[str]) -> list[dict]:
    """Delete photos by ID. Returns removed entries with full data for trash."""
    if not photo_ids:
        return []

    unique_ids = list(dict.fromkeys(photo_ids))

    conn = get_db()
    try:
        # Look up in chunks: "Select all" can send more IDs than SQLite allows
        # as bound parameters in a single query.
        removed_info = []
        for i in range(0, len(unique_ids), _SQL_CHUNK):
            part = unique_ids[i:i + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in part)
            rows = conn.execute(
                f"SELECT * FROM photos WHERE id IN ({placeholders})",
                part,
            ).fetchall()
            removed_info.extend(dict(row) for row in rows)

        if removed_info:
            conn.executemany("DELETE FROM photos WHERE id = ?", [(row["id"],) for row in removed_info])
            conn.commit()
        return removed_info
    finally:
        conn.close()


# ── Trash operations ──────────────────────────────────────────────

def add_to_trash(entry: dict):
    """Insert a record into the trash table."""
    conn = get_db()
    try:
        conn.execute("""
            INSERT OR REPLACE INTO trash (id, filename, original_path, trash_path, folder, type,
                width, height, file_size, duration, date_taken, location, camera, lens, iso, aperture,
                shutter_speed, gps_lat, gps_lng, thumbnail_path, file_hash, phash, country, city, file_modified_at)
            VALUES (:id, :filename, :original_path, :trash_path, :folder, :type,
                :width, :height, :file_size, :duration, :date_taken, :location, :camera, :lens, :iso, :aperture,
                :shutter_speed, :gps_lat, :gps_lng, :thumbnail_path, :file_hash, :phash, :country, :city, :file_modified_at)
        """, {
            "phash": None,
            "country": None,
            "city": None,
            **entry,
        })
        conn.commit()
    finally:
        conn.close()


def get_trash_items() -> list[dict]:
    """Get all items in the trash, ordered by deletion date."""
    conn = get_db()
    try:
        rows = conn.execute("SELECT * FROM trash ORDER BY deleted_at DESC").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_trash_item_by_id(item_id: str) -> Optional[dict]:
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM trash WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def remove_from_trash(item_ids: list[str]) -> list[dict]:
    """Remove items from trash table. Returns the removed entries."""
    if not item_ids:
        return []
    unique_ids = list(dict.fromkeys(item_ids))
    conn = get_db()
    try:
        removed = []
        for i in range(0, len(unique_ids), _SQL_CHUNK):
            part = unique_ids[i:i + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in part)
            rows = conn.execute(f"SELECT * FROM trash WHERE id IN ({placeholders})", part).fetchall()
            removed.extend(dict(r) for r in rows)
        if removed:
            conn.executemany("DELETE FROM trash WHERE id = ?", [(r["id"],) for r in removed])
            conn.commit()
        return removed
    finally:
        conn.close()


def purge_expired_trash(days: int = 30) -> list[dict]:
    """Remove trash items older than N days. Returns purged entries."""
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM trash WHERE deleted_at < datetime('now', ?)",
        (f"-{days} days",),
    ).fetchall()
    expired = [dict(r) for r in rows]
    if expired:
        conn.executemany("DELETE FROM trash WHERE id = ?", [(r["id"],) for r in expired])
        conn.commit()
    conn.close()
    return expired


def get_cleanup_data() -> dict:
    """Analyze library for cleanup categories."""
    conn = get_db()

    # Screenshots: filename pattern OR common portrait phone screenshot resolutions with no camera EXIF
    screenshot_resolutions = [
        (1170, 2532), (1284, 2778), (1290, 2796), (1179, 2556), (1242, 2688),
        (1125, 2436), (1080, 1920), (1242, 2208), (750, 1334), (640, 1136),
        (1440, 3200), (1440, 3120), (1440, 3088), (1440, 2960), (1440, 2560),
        (1080, 2400), (1080, 2340), (1080, 2310), (1080, 2280), (1080, 2160),
        (828, 1792),
    ]
    res_conditions = " OR ".join(
        f"(width={w} AND height={h})"
        for w, h in screenshot_resolutions
    )
    screenshots = [dict(r) for r in conn.execute(
        f"""SELECT * FROM photos WHERE type='image' AND (
            LOWER(filename) LIKE '%screenshot%'
            OR LOWER(filename) LIKE '%screen shot%'
            OR LOWER(filename) LIKE '%screen_shot%'
            OR (camera IS NULL AND height > width AND ({res_conditions}))
        ) ORDER BY date_taken DESC"""
    ).fetchall()]

    # Similar photos: group by perceptual hash (hamming distance <= 8)
    # Optimized: group by folder first to avoid O(n²) across entire library
    all_images = [dict(r) for r in conn.execute(
        "SELECT * FROM photos WHERE type='image' AND phash IS NOT NULL ORDER BY folder, date_taken ASC"
    ).fetchall()]

    similar_groups = []
    if all_images:
        # Split into per-folder lists
        from collections import defaultdict
        folder_map = defaultdict(list)
        for photo in all_images:
            folder_map[photo["folder"]].append(photo)

        for folder_photos in folder_map.values():
            if len(folder_photos) < 2:
                continue
            parsed = []
            for p in folder_photos:
                try:
                    parsed.append((p, int(p["phash"], 16)))
                except (TypeError, ValueError):
                    continue
            used = set()
            for i, (photo, ph_i) in enumerate(parsed):
                if i in used:
                    continue
                group = [photo]
                for j in range(i + 1, len(parsed)):
                    if j in used:
                        continue
                    other, ph_j = parsed[j]
                    if (ph_i ^ ph_j).bit_count() <= 8:
                        group.append(other)
                        used.add(j)
                if len(group) >= 2:
                    similar_groups.append(group)
                    used.add(i)

    # Similar videos across ALL folders: compare multi-frame pHashes ('h1:h2:h3')
    # Ordered by file_size DESC so the highest-bitrate / largest copy is first ("KEEP")
    all_videos = [dict(r) for r in conn.execute(
        "SELECT * FROM photos WHERE type='video' AND phash IS NOT NULL ORDER BY file_size DESC, date_taken ASC"
    ).fetchall()]

    similar_video_groups = []
    if len(all_videos) >= 2:
        parsed_videos = []
        for v in all_videos:
            try:
                frames = [int(part, 16) for part in str(v["phash"]).split(":") if part]
                if frames:
                    parsed_videos.append((v, frames, v.get("duration")))
            except (TypeError, ValueError):
                continue

        def _videos_similar(
            frames_a: list[int], dur_a: Optional[float], hash_a: Optional[str],
            frames_b: list[int], dur_b: Optional[float], hash_b: Optional[str],
        ) -> bool:
            # Exact byte-identical copies are already reported in Exact Duplicates
            if hash_a and hash_b and hash_a == hash_b:
                return False
            # Duration guard: allow ±2.5s or ±15% difference (handles container/trim padding)
            if dur_a is not None and dur_b is not None and dur_a > 0 and dur_b > 0:
                diff = abs(dur_a - dur_b)
                if diff > max(2.5, max(dur_a, dur_b) * 0.15):
                    return False
            if len(frames_a) == len(frames_b):
                dists = [(fa ^ fb).bit_count() for fa, fb in zip(frames_a, frames_b)]
                avg_dist = sum(dists) / len(dists)
                return avg_dist <= 10 and max(dists) <= 16
            # Different frame count (e.g. short clip vs multi-frame): compare best matching frames
            best = [min((fa ^ fb).bit_count() for fb in frames_b) for fa in frames_a]
            return (sum(best) / len(best)) <= 9

        used_v = set()
        for i, (video, frames_i, dur_i) in enumerate(parsed_videos):
            if i in used_v:
                continue
            group = [video]
            hash_i = video.get("file_hash")
            for j in range(i + 1, len(parsed_videos)):
                if j in used_v:
                    continue
                other, frames_j, dur_j = parsed_videos[j]
                if _videos_similar(frames_i, dur_i, hash_i, frames_j, dur_j, other.get("file_hash")):
                    group.append(other)
                    used_v.add(j)
            if len(group) >= 2:
                similar_video_groups.append(group)
                used_v.add(i)

    # Short videos (<=3 seconds)
    short_videos = [dict(r) for r in conn.execute(
        "SELECT * FROM photos WHERE type='video' AND duration IS NOT NULL AND duration <= 3 ORDER BY date_taken DESC"
    ).fetchall()]

    # Large videos (>100MB)
    large_videos = [dict(r) for r in conn.execute(
        "SELECT * FROM photos WHERE type='video' AND file_size > 104857600 ORDER BY file_size DESC"
    ).fetchall()]

    # Exact duplicates: files with same hash across ALL folders
    dup_hashes = conn.execute(
        "SELECT file_hash FROM photos WHERE file_hash IS NOT NULL GROUP BY file_hash HAVING COUNT(*) > 1"
    ).fetchall()
    duplicate_groups = []
    if dup_hashes:
        hash_list = [row["file_hash"] for row in dup_hashes]
        groups_map: dict[str, list] = {}
        for i in range(0, len(hash_list), _SQL_CHUNK):
            part = hash_list[i:i + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in part)
            dup_rows = conn.execute(
                f"SELECT * FROM photos WHERE file_hash IN ({placeholders}) ORDER BY file_hash, date_taken DESC",
                part,
            ).fetchall()
            for r in dup_rows:
                h = r["file_hash"]
                groups_map.setdefault(h, []).append(dict(r))
        duplicate_groups = [photos for photos in groups_map.values() if len(photos) >= 2]

    conn.close()

    return {
        "screenshots": screenshots,
        "shortVideos": short_videos,
        "largeVideos": large_videos,
        "similarGroups": similar_groups,
        "similarVideoGroups": similar_video_groups,
        "duplicateGroups": duplicate_groups,
    }


# ── Album operations ──────────────────────────────────────────────

def create_album(album_id: str, name: str, description: str = "") -> dict:
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO albums (id, name, description) VALUES (?, ?, ?)",
            (album_id, name, description),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM albums WHERE id = ?", (album_id,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def get_albums() -> list[dict]:
    conn = get_db()
    try:
        rows = conn.execute("""
            SELECT a.*, COUNT(ap.photo_id) as photo_count,
                   cp.thumbnail_path as explicit_cover_thumb,
                   (SELECT p.thumbnail_path FROM album_photos ap2
                    JOIN photos p ON p.id = ap2.photo_id
                    WHERE ap2.album_id = a.id
                    ORDER BY ap2.added_at DESC LIMIT 1) as cover_thumb
            FROM albums a
            LEFT JOIN photos cp ON cp.id = a.cover_photo_id
            LEFT JOIN album_photos ap ON ap.album_id = a.id
            GROUP BY a.id
            ORDER BY a.updated_at DESC
        """).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_album_by_id(album_id: str) -> Optional[dict]:
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM albums WHERE id = ?", (album_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def update_album(album_id: str, name: str, description: str = "", cover_photo_id: str = None):
    conn = get_db()
    try:
        if cover_photo_id is not None:
            conn.execute(
                "UPDATE albums SET name = ?, description = ?, cover_photo_id = ?, updated_at = datetime('now') WHERE id = ?",
                (name, description, cover_photo_id, album_id),
            )
        else:
            conn.execute(
                "UPDATE albums SET name = ?, description = ?, updated_at = datetime('now') WHERE id = ?",
                (name, description, album_id),
            )
        conn.commit()
    finally:
        conn.close()


def delete_album(album_id: str):
    conn = get_db()
    try:
        conn.execute("DELETE FROM albums WHERE id = ?", (album_id,))
        conn.commit()
    finally:
        conn.close()


def add_photos_to_album(album_id: str, photo_ids: list[str]):
    if not photo_ids:
        return
    conn = get_db()
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO album_photos (album_id, photo_id) VALUES (?, ?)",
            [(album_id, pid) for pid in photo_ids],
        )
        conn.execute("UPDATE albums SET updated_at = datetime('now') WHERE id = ?", (album_id,))
        conn.commit()
    finally:
        conn.close()


def remove_photos_from_album(album_id: str, photo_ids: list[str]):
    if not photo_ids:
        return
    unique_ids = list(dict.fromkeys(photo_ids))
    conn = get_db()
    try:
        for i in range(0, len(unique_ids), _SQL_CHUNK):
            part = unique_ids[i:i + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in part)
            conn.execute(
                f"DELETE FROM album_photos WHERE album_id = ? AND photo_id IN ({placeholders})",
                [album_id] + part,
            )
        conn.execute("UPDATE albums SET updated_at = datetime('now') WHERE id = ?", (album_id,))
        conn.commit()
    finally:
        conn.close()


def get_album_photos(album_id: str, limit: int = 500, offset: int = 0) -> tuple[list[dict], int]:
    conn = get_db()
    total = conn.execute(
        "SELECT COUNT(*) as cnt FROM album_photos WHERE album_id = ?", (album_id,)
    ).fetchone()["cnt"]
    rows = conn.execute(
        """SELECT p.* FROM photos p
           JOIN album_photos ap ON ap.photo_id = p.id
           WHERE ap.album_id = ?
           ORDER BY ap.added_at DESC
           LIMIT ? OFFSET ?""",
        (album_id, limit, offset),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


def get_recent_photos(limit: int = 200) -> tuple[list[dict], int]:
    """Get most recently indexed photos."""
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) as cnt FROM photos").fetchone()["cnt"]
    rows = conn.execute(
        "SELECT * FROM photos ORDER BY indexed_at DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows], total


# ── Scheduled Reddit downloads ────────────────────────────────────

_SUB_COLUMNS = {"reddit_user", "frequency", "media_type", "initial_max_age_days", "enabled",
                "next_run_at", "last_run_at", "last_success_at", "last_status", "last_error", "last_files"}


def list_reddit_subscriptions() -> list[dict]:
    conn = get_db()
    try:
        rows = conn.execute("SELECT * FROM reddit_subscriptions ORDER BY folder COLLATE NOCASE").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_reddit_subscription(sub_id: str) -> Optional[dict]:
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM reddit_subscriptions WHERE id = ?", (sub_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_reddit_subscription_by_folder(folder: str) -> Optional[dict]:
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM reddit_subscriptions WHERE folder = ?", (folder,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_reddit_subscription(sub: dict) -> dict:
    conn = get_db()
    try:
        conn.execute(
            """INSERT INTO reddit_subscriptions
               (id, folder, reddit_user, frequency, media_type, initial_max_age_days, enabled, created_at, next_run_at)
               VALUES (:id, :folder, :reddit_user, :frequency, :media_type, :initial_max_age_days, :enabled,
                       :created_at, :next_run_at)""",
            sub,
        )
        conn.commit()
    finally:
        conn.close()
    return get_reddit_subscription(sub["id"])


def update_reddit_subscription(sub_id: str, **fields) -> Optional[dict]:
    fields = {k: v for k, v in fields.items() if k in _SUB_COLUMNS}
    if fields:
        conn = get_db()
        try:
            assignments = ", ".join(f"{k} = :{k}" for k in fields)
            conn.execute(f"UPDATE reddit_subscriptions SET {assignments} WHERE id = :id", {**fields, "id": sub_id})
            conn.commit()
        finally:
            conn.close()
    return get_reddit_subscription(sub_id)


def delete_reddit_subscription(sub_id: str) -> bool:
    conn = get_db()
    try:
        cur = conn.execute("DELETE FROM reddit_subscriptions WHERE id = ?", (sub_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
