# 📸 ImgVault

A self-hosted photo and video management application designed for **Unraid** and Docker environments. ImgVault automatically indexes your media library, extracts metadata, generates thumbnails, and provides a fast, modern web UI for browsing, searching, and organizing your photos and videos.

**All-in-one:** everything (FastAPI backend, SQLite database, Nginx, React frontend) runs inside a single container. No external database, Redis, or sidecar containers required — all metadata and thumbnails are stored locally on your array.

![ImgVault library view](screenshots/imgvault-library.png)

---

## ✨ Features

- **Automatic Indexing** — Parallel multithreaded scan of your photo directory, indexes new/changed files in the background
- **Quick Reindex** — Skip-hashing scan that picks up only newly added files (seconds instead of hours on large libraries); full reindex still available for metadata refresh
- **EXIF Metadata Extraction** — Camera, lens, ISO, aperture, shutter speed, GPS coordinates
- **Reverse Geocoding** — Language-aware resolution of GPS coordinates to country, city, and location names (via Nominatim) with persistent SQLite cache
- **WebP Thumbnails** — Generates optimized WebP thumbnails for fast grid loading (~30% smaller than JPEG)
- **Video Support** — Indexes MP4, MOV, AVI, MKV, WebM and more; extracts duration, generates 1-second frame thumbnails via ffmpeg, on-the-fly transcoding for MOV/HEVC, HTTP Range streaming
- **HEIC/HEIF Support** — Full support for Apple HEIC/HEIF formats with automatic JPEG conversion for browser display
- **Smart Cleanup** — Finds exact duplicates (by file hash), similar photos (by pHash hamming distance), plus short and oversized videos
- **Map View** — Browse photos by location on an interactive map with server-side clustering and language-aware location names
- **Virtual Albums** — Group photos and videos into custom albums without moving files on disk
- **Statistics Dashboard** — Storage breakdown, camera usage, timeline, and location stats by country/city
- **Folder Browsing** — Navigate your library by folder structure
- **Timeline Slider** — Filter photos by date range
- **Search** — Full-text search across filenames, locations, cameras, and folders
- **Photo Viewer** — Pinch-to-zoom on mobile, scroll-wheel and double-click zoom on desktop, persistent thumbnail strip, swipe navigation, videos loop
- **Fullscreen** — The whole viewer goes fullscreen (button, `F` key, or double-click a video), so you can keep browsing: swipe left/right on touch screens, or use the on-screen arrows / arrow keys with a mouse. Controls fade out when idle; swipe down or `Esc` leaves fullscreen
- **Settings Hub** — Centralized view for theme, language, reindexing, stats, cleanup and trash
- **Trash / Recycle Bin** — Soft-delete with auto-purge after 30 days
- **Upload** — Add photos and videos from any device straight into your library folders (drag & drop, any file size, streamed to disk), pick the destination folder or create a new one; files are indexed immediately
- **Download from a link** — Paste a YouTube link (or one from the many other sites [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports, or a direct link to a photo/video) and it is downloaded as MP4 into the folder you choose, with live progress
- **Download a Reddit profile** — Paste a Reddit profile link into Upload → From link and every photo and video that user has posted (galleries, Reddit videos, Imgur, Redgifs, YouTube and other links via yt-dlp) is saved into a folder named after them (or straight into a folder you choose); crossposts, reposts and anything already in your library are skipped, and running it again gets only new posts. Also available as a command-line script — see [Downloading a Reddit profile](#downloading-a-reddit-profile)
- **PWA Support** — Installable as a Progressive Web App with offline thumbnail caching via Service Worker
- **Mobile Friendly** — Responsive minimalist dark theme with bottom navigation and iOS-aware layout

---

## 🏗️ Architecture

ImgVault is a single-container application with three components:

| Component | Technology | Description |
|-----------|------------|-------------|
| **Frontend** | React 18, TypeScript, Vite, Tailwind CSS, shadcn/ui | SPA with TanStack Query for data fetching |
| **Backend** | Python 3.12, FastAPI, Uvicorn | REST API for indexing, search, and media serving |
| **Database** | SQLite (WAL mode) | Metadata storage with full-text search indexes |
| **Proxy** | Nginx | Serves static frontend, proxies `/api/` to backend |
| **Process Manager** | Supervisor | Manages nginx + uvicorn processes |

```
┌─────────────────────────────────────┐
│           Docker Container          │
│                                     │
│  ┌──────────┐    ┌───────────────┐  │
│  │  Nginx   │───▶│  FastAPI      │  │
│  │  :8080   │    │  :3001        │  │
│  │          │    │               │  │
│  │ Static   │    │ /api/*        │  │
│  │ Files    │    │ Indexer       │  │
│  └──────────┘    │ Geocoder      │  │
│                  │ SQLite DB     │  │
│                  └───────────────┘  │
└─────────────────────────────────────┘
```

---

## 🚀 Installation

### Docker Compose (Recommended)

```yaml
version: "3.8"
services:
  imgvault:
    image: imgvault:latest
    build: .
    container_name: imgvault
    ports:
      - "8180:8080"
    volumes:
      - /path/to/your/photos:/data/photos:rw
      - imgvault_db:/data/db
      - imgvault_thumbs:/data/thumbnails
      - imgvault_transcoded:/data/transcoded
      - imgvault_converted:/data/converted
      - imgvault_trash:/data/trash
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/api/health"]
      interval: 30s
      timeout: 5s
      start_period: 60s

volumes:
  imgvault_db:
  imgvault_thumbs:
  imgvault_transcoded:
  imgvault_converted:
  imgvault_trash:
```

### Unraid (Community Applications)

The easiest way to install on Unraid is via the bundled CA template.

1. In Unraid, open the **Apps** tab → **Install from URL** (or paste this template URL into a new container):
   ```
   https://raw.githubusercontent.com/Tjindarr/ImgVault/main/templates/imgvault.xml
   ```
2. Defaults are already set:

   | Field | Value |
   |---|---|
   | **Repository** | `ghcr.io/tjindarr/imgvault:latest` |
   | **WebUI Port** | Host `8180` → Container `8080` |
   | **Photos** | `/mnt/user/Pictures` → `/data/photos` |
   | **Appdata** | `/mnt/user/appdata/imgvault/*` → `/data/db,thumbnails,transcoded,converted,trash` |

3. Adjust the **Photos** path to point at your media library, then click **Apply**. The UI is available at `http://<UNRAID_IP>:8180`.

Manual volume mappings (if not using the template):

| Container Path | Host Path | Description |
|---------------|-----------|-------------|
| `/data/photos` | `/mnt/user/Pictures` | Source media (read-write) |
| `/data/db` | `/mnt/user/appdata/imgvault/db` | SQLite database |
| `/data/thumbnails` | `/mnt/user/appdata/imgvault/thumbs` | Thumbnail cache |
| `/data/transcoded` | `/mnt/user/appdata/imgvault/transcoded` | Video transcode cache |
| `/data/converted` | `/mnt/user/appdata/imgvault/converted` | Image conversion cache |
| `/data/trash` | `/mnt/user/appdata/imgvault/trash` | Recycle bin |

**Port:** `8180` → `8080`

### Building from Source

```bash
# Clone the repository
git clone https://github.com/Tjindarr/ImgVault.git
cd imgvault

# Build the Docker image
docker build -t imgvault .

# Run it
docker run -d \
  --name imgvault \
  -p 8180:8080 \
  -v /path/to/photos:/data/photos \
  -v imgvault_db:/data/db \
  -v imgvault_thumbs:/data/thumbnails \
  -v imgvault_transcoded:/data/transcoded \
  -v imgvault_converted:/data/converted \
  -v imgvault_trash:/data/trash \
  imgvault
```

---

## ⚙️ Configuration

All configuration is done via environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `PHOTOS_DIR` | `/data/photos` | Root directory to scan for media |
| `THUMB_DIR` | `/data/thumbnails` | Thumbnail storage directory |
| `DB_PATH` | `/data/db/snapvault.db` | SQLite database file path |
| `TRANSCODE_DIR` | `/data/transcoded` | Transcoded video cache directory |
| `CONVERT_DIR` | `/data/converted` | Converted image cache directory |
| `TRASH_DIR` | `/data/trash` | Trash/recycle bin directory |
| `UPLOAD_TMP_DIR` | `/data/transcoded/_downloads` | Where link downloads are assembled before being moved into the library |
| `IMGVAULT_MAX_DOWNLOADS` | `2` | How many link downloads run at the same time (a Reddit profile counts as one) |
| `REDDIT_COOKIES_FILE` | `reddit_cookies.txt` in the database folder | Where the Reddit login added in the app is kept |
| `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` | – | Optional Reddit API app credentials (new apps need Reddit's approval); used instead of the cookies |
| `REDDIT_USERNAME` / `REDDIT_PASSWORD` | – | Optional, with the above: see NSFW posts as your account does |
| `IMGVAULT_IDLE_MINUTES` | `30` | Sign-in ends after this long without using the app |
| `IMGVAULT_REMEMBER_DAYS` | `30` | The same, when "Keep me signed in" is ticked |
| `INDEX_THREADS` | `1` | Files the indexer processes at the same time. Keep 1 for a library on spinning disks (parallel reads make the drive seek); raise it for SSD/NVMe |
| `INDEX_LOW_PRIORITY` | `1` | Run the indexer at nice 19 and idle I/O priority (like `ionice -c3`) so the app and the server come first. `0` turns it off |
| `INDEX_ON_STARTUP` | `1` | Run an incremental scan when the container starts. `0` turns it off; use Settings → Quick Scan, or `INDEX_INTERVAL_HOURS` |
| `INDEX_INTERVAL_HOURS` | `0` | Run an incremental scan every N hours (`0` = never) |
| `INDEX_CHECK_INODE` | `0` | Also treat a changed inode number as a changed file. Off by default because Unraid's `/mnt/user` share doesn't keep inode numbers across restarts |

### Login

Login is off by default. Turn it on from **Settings → General → Account** by choosing a username and password.

- Only a salted PBKDF2-SHA256 hash of the password is stored, in `auth.json` in the database folder (e.g. `/mnt/user/appdata/imgvault/db/auth.json` on Unraid). The password itself is never saved.
- You stay signed in while you're using the app (clicking, scrolling, typing, or a video playing). After 30 minutes without that, ImgVault asks for the password again; an open tab switches to the login page by itself, and a tab you come back to checks straight away.
- Tick **Keep me signed in** on a personal device to stretch that to 30 days. Leave it unticked on shared devices; the sign-in then also ends when the browser closes.
- Every sign-in ends after 1 day (90 days with Keep me signed in), however much it's used.
- Logging out ends the session on the server too, so a copied cookie stops working.
- Changing the password signs out every other device.
- Five wrong attempts from one device lock it out for 60 seconds.
- **Forgot the password?** Delete `auth.json` from the database folder and restart the container. Login will be off again and you can set a new one.
- Traffic on your local network is plain HTTP, so don't reuse an important password.

### Uploading

Click **Upload** in the top bar. The destination defaults to the folder you're viewing; pick any other folder or create a new one with the folder **+** button.

- **Files** — drag & drop or browse. Files of any size are streamed straight to disk (no size limit in the bundled nginx). A name that's already taken gets ` (1)`, ` (2)`, … added; nothing is ever overwritten. The file's own modified date is kept, so photos without EXIF dates still land on the right day in the timeline.
- **From link** — paste a link and ImgVault downloads it with yt-dlp, preferring H.264/AAC MP4 so it plays in every browser. The file gets the video's publish date. Downloads continue if you close the window.
- **Reddit profile** — paste a profile link (`reddit.com/user/name`) under **From link** to download everything that user has posted; see below.
- The photos folder (`/data/photos`) must be mapped **read-write** for uploads.
- Sites like YouTube change often and yt-dlp is updated to keep up; it isn't pinned, so rebuilding / pulling a new image picks up the latest version. If YouTube downloads start failing, update the container first.

### Downloading a Reddit profile

ImgVault can download every photo and video a Reddit user has submitted. Images and galleries are fetched directly at original quality; Reddit-hosted videos and links to other sites (Redgifs, Imgur albums, YouTube, Streamable, …) are handed to yt-dlp, which also merges Reddit's separate audio track. Text posts and links to articles are skipped.

**In the app:** open **Upload → From link**, pick a folder and paste the profile link (`https://www.reddit.com/user/SomeUser`). The button changes to **Download all**. Everything goes into a `SomeUser` folder inside the folder you picked (an existing folder for that user is reused, whatever its capitals); untick **Put them in a folder named after the user** to save straight into the folder you picked instead, e.g. one you've set up yourself. Each file shows up in the library as soon as it's saved. The job lists files saved and posts checked as it goes; you can close the dialog, or stop the job and continue later. Download the same profile into the same folder again to pick up only new posts.

**Duplicates** are kept out in three ways:

- **Posts already downloaded** into that folder are skipped. Each folder keeps a hidden `.reddit-archive.txt` listing what it has.
- **Crossposts and repeat posts** of the same upload or link are downloaded only once, even across different users saved into the same folder.
- **Files already in your library** are not kept: after each download, the file is compared byte for byte with every library file of the same size (and with the destination folder). A match is deleted at once and counted as a duplicate. This also catches the same picture uploaded again in a new post. Only exact copies count; re-compressed or resized versions still come through, and the **Similar Photos** section of Cleanup finds those.

**Keeping a folder updated automatically:** in the download prompt, pick **Every 6 hours**, **Daily** or **Weekly** under **Keep this folder updated** (or add one under **Settings → General → Reddit auto-downloads → Link a folder**). The folder is linked to that profile: the first download starts straight away, and after that ImgVault checks for new posts on the schedule. The settings section lists every linked folder with its last result and next check, and lets you change the frequency or media type, check now, pause, or unlink (downloaded files stay). To stay light on spinning disks, scheduled checks run one folder at a time with a short pause between them, wait while the library is being scanned, and only walk posts newer than the last successful check (plus two days' overlap). Runs appear in Upload → From link like any other download, marked *auto*.

**From the command line:** `scripts/reddit_download.py` does the same with more options. It's included in the image, so on Unraid you can save straight into the library:

```bash
docker exec -it imgvault python /app/scripts/reddit_download.py SomeUser -o /data/photos/Reddit/SomeUser
```

Then run a **Quick Reindex** to see the files (the app does this for you). Outside Docker you need Python 3.9+, `pip install yt-dlp` and ffmpeg.

- Accepts `SomeUser`, `u/SomeUser` or a profile link.
- Files are named `YYYY-MM-DD_Title_postid.ext` (galleries get `_01`, `_02`, …) and dated to the post, so they land on the right day in the timeline.
- The script writes straight into the `-o` folder and skips duplicates the same way, except that it compares new files with that folder only, not the whole library.
- Finished posts are recorded in `.reddit-archive.txt` in the output folder, so running it again only downloads new posts. Add `--update` to stop at the first post already downloaded (handy for a scheduled User Script); posts that failed are retried next time.
- Other options: `--dry-run` (just list the media), `--limit N`, `--no-images`, `--no-videos`, `--sort top --time all` (Reddit only lists about 1000 posts per sort order, so this reaches older ones), `--cookies FILE` for age-restricted videos, `-v` for yt-dlp output. See `--help`.
- The script signs in with `--reddit-cookies FILE` (or `REDDIT_COOKIES_FILE`); inside the container it doesn't pick up the login added in the app unless you pass that file, e.g. `--reddit-cookies /data/db/reddit_cookies.txt`.

#### Signing in to Reddit

Reddit blocks most downloads without a login, and new API apps now need Reddit's approval, so ImgVault signs in with the cookies of your own browser session.

**Simplest: type them in under Settings → General → Reddit.** In your browser, go to reddit.com while signed in and open Developer Tools (Cmd + Option + I on a Mac, F12 elsewhere). In the **Application** tab (Firefox: **Storage**), open **Cookies → https://www.reddit.com**, copy the value of `reddit_session` (and `token_v2` if there is one), paste them into the Reddit section of ImgVault's settings and click **Save login**. ImgVault checks them with Reddit and shows the account name. The same section shows who you're signed in as, and lets you change or remove the login, or paste a full cookie export instead.

The other ways to hand the login over:

**From a computer, in one command (no extension needed).** `scripts/reddit_login.py` reads the Reddit login straight from your browser and sends it to ImgVault. Copy that one file to the computer you browse Reddit on, install yt-dlp (`pip install yt-dlp`), sign in on reddit.com, then run:

```bash
python reddit_login.py --browser firefox --imgvault http://tower:8180
```

- Works with Firefox on every system, and with Chrome, Edge, Brave and friends on macOS and Linux. On Windows, recent Chrome-based browsers lock their cookies so they can't be read; use Firefox there.
- If ImgVault has a login, the script asks for its password (or reads `IMGVAULT_USER` / `IMGVAULT_PASSWORD`), and signs out again afterwards.
- Run it on a schedule (Task Scheduler, cron) to keep the login fresh. `--profile` picks a browser profile; `--output FILE` saves the cookies to a file instead.

**From Android (or any browser), by pasting.** Install **Cookie-Editor** (Firefox for Android runs it too), open reddit.com while signed in, and use **Export → JSON**, which copies the cookies. Then in ImgVault open **Upload → From link**, paste a profile link, click **Paste** under the Reddit options, paste and **Save login**. On an iPhone, do this once from a computer instead; the login lasts until it expires or you sign out of Reddit.

**From a file.** Export with **Get cookies.txt LOCALLY** or Cookie-Editor to a file and click **Sign in…** instead of **Paste**.

The cookies are checked with Reddit, then only the reddit.com ones are kept, in `reddit_cookies.txt` next to the database (readable only by the container's user, never sent back to the browser). They're used for the profile listing and for Reddit videos, and refreshed cookies from Reddit are saved back so the login lasts. The window shows which account is signed in; **Remove** deletes them.

- The file is a login to your Reddit account: delete the exported copy from your computer afterwards. Signing out on reddit.com ends the session, after which you'll need to sign in again with a fresh export.
- If a download says Reddit **refused your login cookies**, they've expired: export fresh ones and click **Change**.
- If you have Reddit API access, setting `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` (plus `REDDIT_USERNAME` / `REDDIT_PASSWORD`) on the container uses that instead.

---

## 📡 API Reference

All endpoints are prefixed with `/api/`.

### Health & Status

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/health` | Health check |
| `GET` | `/api/index/status` | Current indexing status and progress |

### Indexing

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/index/run` | Trigger a full reindex (re-hashes and re-reads metadata for all files) |
| `POST` | `/api/index/run?quick=true` | Quick scan — only indexes new files, skips hashing existing ones |

### Photos

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/photos` | Search/browse photos (paginated) |
| `GET` | `/api/photos/{id}` | Get single photo metadata |
| `GET` | `/api/photos/{id}/file` | Serve original photo file |
| `GET` | `/api/thumbnails/{path}` | Serve thumbnail image |

### Folders

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/folders` | Get folder tree with counts |

### Statistics

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/stats` | Library statistics (counts, storage, cameras, etc.) |

### Map

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/map-clusters` | Server-side clustered map data |
| `GET` | `/api/map-countries` | List of countries with photo counts |
| `GET` | `/api/map-cities` | List of cities with photo counts |

### Cleanup

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/cleanup` | Get duplicate and similar photo groups |
| `GET` | `/api/duplicates` | Get exact duplicate file groups |

### Upload

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/upload/folders` | All folders in the library on disk, including empty ones |
| `POST` | `/api/upload/folders` | Create a folder (`{"parent": "Trips", "name": "Summer"}`) |
| `POST` | `/api/upload?filename=…&folder=…&last_modified=…` | Upload one file; the request body is the raw file |
| `POST` | `/api/upload/url` | Download from a link with yt-dlp (`{"url": "…", "folder": "…"}`); returns a job. A Reddit profile link downloads everything the user posted into `folder/username`, or into `folder` itself with `"user_subfolder": false` (job has `kind: "reddit"` and live counts in `reddit`) |
| `GET` | `/api/upload/jobs` | List link downloads and their progress |
| `GET` | `/api/upload/jobs/{id}` | One download's progress |
| `DELETE` | `/api/upload/jobs/{id}` | Cancel a running download, or dismiss a finished one |
| `GET` | `/api/reddit/login` | Whether a Reddit login is saved, and as which account (never the cookies) |
| `POST` | `/api/reddit/login` | Save a Reddit login; the body is a browser cookie export (`cookies.txt` or JSON) |
| `DELETE` | `/api/reddit/login` | Remove the saved Reddit login |

### Trash

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/trash` | Move photos to trash |
| `GET` | `/api/trash` | List trashed items |
| `POST` | `/api/trash/restore` | Restore items from trash |
| `DELETE` | `/api/trash/purge` | Permanently delete expired trash |

---

## 🗂️ Supported Formats

### Images
`.jpg` `.jpeg` `.png` `.gif` `.bmp` `.webp` `.tiff` `.tif` `.heic` `.heif` `.avif`

### Videos
`.mp4` `.mov` `.avi` `.mkv` `.webm` `.m4v` `.wmv` `.flv`

> **Note:** HEIC/HEIF, TIFF, BMP, and AVIF images are automatically converted to JPEG for browser display. MOV, AVI, MKV, WMV, and FLV videos are transcoded to MP4 on first play.

---

## 🧠 Technical Details

### Indexing Pipeline

1. **File Discovery** — Recursively scans `PHOTOS_DIR` for supported media files
2. **Change Detection** — The incremental scan (at startup and on a schedule) only `stat()`s each file and skips it when its size and mtime match the database, so an unchanged library is rescanned in seconds without reading any file. New or changed files are opened and hashed; a file whose content hash is unchanged (e.g. only touched) just has its new mtime recorded. Quick mode skips even that and only processes paths not yet in the database; Full Reindex reprocesses everything
3. **Worker Pool** — `INDEX_THREADS` workers (default 1) extract metadata and generate thumbnails at low CPU and I/O priority
4. **Metadata Extraction** — EXIF data via `exifread` (JPEG/TIFF) or Pillow (HEIC/PNG/WebP)
5. **Thumbnail Generation** — WebP thumbnails at 400×400 max using Pillow (images) or ffmpeg 1-second frame extraction (videos)
6. **Perceptual Hashing** — Computes pHash via `imagehash` for content-based similarity detection
7. **Reverse Geocoding** — GPS coordinates → country/city/location via Nominatim API with SQLite-backed cache (~1km grid)
8. **Database Upsert** — Stores all metadata in SQLite with WAL mode for concurrent reads

### Similarity Detection

- **Exact Duplicates**: Matched by `file_hash` (identical file content)
- **Similar Photos**: Matched by pHash hamming distance ≤ 10 (configurable), detecting visually similar images regardless of resolution, format, or minor edits

### Performance Optimizations

- **SQLite WAL mode** for concurrent read/write
- **Composite indexes** on `(country, city)`, `(folder)`, `(date_taken)`, `(phash)`
- **Server-side map clustering** — Groups thousands of markers into clusters via SQL aggregation
- **Persistent geocode cache** — Avoids redundant Nominatim API calls across reindexes
- **Service Worker caching** — Thumbnails cached for 30 days (up to 5,000 entries), API metadata cached for 5 minutes
- **WebP thumbnails** — ~30% smaller than JPEG equivalents

---

## 🛠️ Development

### Prerequisites

- Node.js 20+
- Python 3.12+
- ffmpeg / ffprobe

### Frontend

```bash
npm install
npm run dev
```

The dev server runs on `http://localhost:8080` and proxies `/api/` requests to the backend at `:3001`.

### Backend

```bash
cd backend
pip install -r requirements.txt
export PHOTOS_DIR=/path/to/your/photos
export THUMB_DIR=/tmp/thumbs
export DB_PATH=/tmp/snapvault.db
python -m uvicorn main:app --host 0.0.0.0 --port 3001 --reload
```

### Running Tests

```bash
npm run test          # Unit tests (Vitest)
npx playwright test   # E2E tests (Playwright)
```

---

## 📄 License

MIT — see [LICENSE](LICENSE).
