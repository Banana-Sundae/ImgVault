"""Point the backend at a throwaway data folder before any backend module is imported."""
import atexit
import os
import shutil
import sys
import tempfile

_DATA = tempfile.mkdtemp(prefix="imgvault-test-")
atexit.register(shutil.rmtree, _DATA, True)
for name, sub in [
    ("PHOTOS_DIR", "photos"), ("THUMB_DIR", "thumbnails"), ("TRANSCODE_DIR", "transcoded"),
    ("CONVERT_DIR", "converted"), ("TRASH_DIR", "trash"), ("UPLOAD_TMP_DIR", "transcoded/_downloads"),
]:
    path = os.path.join(_DATA, sub)
    os.makedirs(path, exist_ok=True)
    os.environ[name] = path
os.environ["DB_PATH"] = os.path.join(_DATA, "db", "snapvault.db")
os.environ.setdefault("INDEX_LOW_PRIORITY", "0")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
