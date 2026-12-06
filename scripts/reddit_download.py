#!/usr/bin/env python3
"""Download every photo and video a Reddit user has posted (command-line version).

    python scripts/reddit_download.py USERNAME [-o OUTPUT_DIR] [options]

The same downloader runs in the upload portal when you paste a profile link under
"From link". The code lives in backend/reddit_dl.py; see there (or --help) for details.
Needs Python 3.9+, yt-dlp (`pip install yt-dlp`) and ffmpeg.
"""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
# Repo checkout: ../backend. Docker image: /app/scripts next to /app/backend.
sys.path.insert(0, os.path.join(os.path.dirname(_here), "backend"))

from reddit_dl import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
