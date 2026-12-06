"""Single-user login for ImgVault.

The login is set up from Settings in the app. It is stored in `auth.json` next to
the database (e.g. /mnt/user/appdata/imgvault/db/auth.json on Unraid):

    {"username": "...", "algorithm": "pbkdf2_sha256", "iterations": 600000,
     "salt": "<hex>", "hash": "<hex>"}

Only a salted one-way hash of the password is kept; the password itself is never
written anywhere. Deleting auth.json turns the login off (the way back in if the
password is forgotten).

Sessions are a signed cookie (HMAC-SHA256) holding the username and an expiry
time. The signing key is random, kept in `.session_secret` next to the database,
and mixed with the password hash, so changing the password signs out every device.

Standard library only, so it can be tested without the rest of the backend.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from typing import Optional

COOKIE_NAME = "imgvault_session"

# Idle timeout: a session ends after this long with no activity in the app. Activity
# (clicking, scrolling, typing, a playing video) pushes the deadline back.
IDLE_SECONDS = int(os.environ.get("IMGVAULT_IDLE_MINUTES", "30")) * 60
# "Keep me signed in": the same idea, with a much longer idle limit.
REMEMBER_IDLE_SECONDS = int(os.environ.get("IMGVAULT_REMEMBER_DAYS", "30")) * 24 * 60 * 60

# Hard caps from first sign-in, so activity can't keep a session going for ever.
MAX_SESSION_SECONDS = 24 * 60 * 60            # normal sign-in: 1 day
MAX_REMEMBER_SECONDS = 90 * 24 * 60 * 60      # "keep me signed in": 90 days

PBKDF2_ITERATIONS = 600_000   # OWASP 2023 recommendation for PBKDF2-HMAC-SHA256
MIN_PASSWORD_LENGTH = 8
MAX_USERNAME_LENGTH = 64

# Brute-force protection: after MAX_FAILURES wrong attempts from one address,
# that address is locked out for LOCKOUT_SECONDS.
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60

# API paths reachable without logging in
PUBLIC_PATHS = {"/api/health", "/api/auth/login", "/api/auth/status", "/api/auth/logout"}


class LoginError(ValueError):
    """Invalid username/password supplied when setting up or changing the login."""


def _data_dir() -> str:
    return os.path.dirname(os.environ.get("DB_PATH", "/data/db/snapvault.db"))


def _auth_path() -> str:
    return os.path.join(_data_dir(), "auth.json")


def _secret_path() -> str:
    return os.path.join(_data_dir(), ".session_secret")


def _write_private(path: str, data: bytes):
    """Write a file readable only by its owner, atomically."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


# ---------- stored login ----------

_lock = threading.Lock()
_config_cache: Optional[dict] = None
_config_loaded = False


def _load_config() -> Optional[dict]:
    global _config_cache, _config_loaded
    with _lock:
        if not _config_loaded:
            try:
                with open(_auth_path(), "r") as f:
                    cfg = json.load(f)
                if not (isinstance(cfg, dict) and cfg.get("username") and cfg.get("hash")):
                    raise ValueError("incomplete")
                _config_cache = cfg
            except FileNotFoundError:
                _config_cache = None
            except (OSError, ValueError):
                # Damaged file: stay locked rather than silently switching the login off.
                # Nothing can match this, so nobody gets in until auth.json is deleted.
                logging.getLogger("snapvault").error(
                    "%s is unreadable; login is locked. Delete it and restart to reset.", _auth_path())
                _config_cache = {"username": "", "hash": "", "locked": True}
            _config_loaded = True
        return _config_cache


def reload_config():
    """Forget the cached login so it is re-read from disk."""
    global _config_loaded
    with _lock:
        _config_loaded = False


def auth_enabled() -> bool:
    return _load_config() is not None


def current_username() -> Optional[str]:
    cfg = _load_config()
    return (cfg["username"] or None) if cfg else None


def _hash_password(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)


def verify_password(password: str) -> bool:
    cfg = _load_config()
    if not cfg:
        return False
    try:
        salt = bytes.fromhex(cfg["salt"])
        expected = bytes.fromhex(cfg["hash"])
        iterations = int(cfg.get("iterations", PBKDF2_ITERATIONS))
    except (KeyError, ValueError):
        return False
    return hmac.compare_digest(_hash_password(password, salt, iterations), expected)


def set_login(username: str, password: Optional[str]):
    """Create or update the login. password=None keeps the existing password."""
    global _config_cache, _config_loaded
    username = (username or "").strip()
    if not username:
        raise LoginError("Username can't be empty")
    if len(username) > MAX_USERNAME_LENGTH:
        raise LoginError(f"Username must be {MAX_USERNAME_LENGTH} characters or fewer")
    existing = _load_config()
    if password is None:
        if not existing or existing.get("locked") or not existing.get("hash"):
            raise LoginError("A password is required")
        cfg = dict(existing, username=username)
    else:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise LoginError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
        salt = secrets.token_bytes(16)
        cfg = {
            "username": username,
            "algorithm": "pbkdf2_sha256",
            "iterations": PBKDF2_ITERATIONS,
            "salt": salt.hex(),
            "hash": _hash_password(password, salt, PBKDF2_ITERATIONS).hex(),
        }
    with _lock:
        _write_private(_auth_path(), json.dumps(cfg, indent=2).encode())
        _config_cache, _config_loaded = cfg, True


def remove_login():
    global _config_cache, _config_loaded
    with _lock:
        try:
            os.remove(_auth_path())
        except FileNotFoundError:
            pass
        _config_cache, _config_loaded = None, True


# ---------- sessions ----------

_key_cache: Optional[bytes] = None


def _signing_key() -> bytes:
    global _key_cache
    with _lock:
        if _key_cache is None:
            try:
                with open(_secret_path(), "rb") as f:
                    _key_cache = f.read()
            except FileNotFoundError:
                _key_cache = secrets.token_bytes(32)
                _write_private(_secret_path(), _key_cache)
        base = _key_cache
    cfg = _load_config() or {}
    # Mixing in the stored hash means a new password invalidates all old sessions
    return hashlib.sha256(base + b"|" + cfg.get("hash", "").encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Session:
    """What a valid session cookie says."""
    __slots__ = ("sid", "issued", "expires", "remember")

    def __init__(self, sid: str, issued: int, expires: int, remember: bool):
        self.sid, self.issued, self.expires, self.remember = sid, issued, expires, remember


def _idle_limit(remember: bool) -> int:
    return REMEMBER_IDLE_SECONDS if remember else IDLE_SECONDS


def _hard_limit(remember: bool) -> int:
    return MAX_REMEMBER_SECONDS if remember else MAX_SESSION_SECONDS


def create_session(remember: bool = False, now: Optional[float] = None,
                   sid: Optional[str] = None, issued: Optional[int] = None) -> str:
    """Sign a session cookie. Pass sid/issued to extend an existing session (see refresh_session)."""
    now = int(now or time.time())
    sid = sid or secrets.token_hex(8)          # unique per sign-in, kept across refreshes
    issued = issued or now
    expires = min(now + _idle_limit(remember), issued + _hard_limit(remember))
    payload = f"{current_username() or ''}|{sid}|{issued}|{expires}|{int(remember)}".encode()
    sig = hmac.new(_signing_key(), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(sig)}"


def read_session(token: Optional[str], now: Optional[float] = None) -> Optional[Session]:
    """The session in a cookie, or None if it's forged, for another user, expired or logged out."""
    _prune_revoked(now or time.time())
    username_now = current_username()
    if not username_now or not token or "." not in token:
        return None
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        payload = _unb64(payload_b64)
        sig = _unb64(sig_b64)
    except Exception:
        return None
    expected = hmac.new(_signing_key(), payload, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        username, sid, issued, expires, remember = payload.decode().rsplit("|", 4)
        session = Session(sid, int(issued), int(expires), remember == "1")
    except Exception:
        return None
    if not hmac.compare_digest(username.encode(), username_now.encode()):
        return None
    now = now or time.time()
    if now >= session.expires or now >= session.issued + _hard_limit(session.remember):
        return None
    if _is_revoked(session.sid, now):
        return None
    return session


def verify_session(token: Optional[str], now: Optional[float] = None) -> bool:
    return read_session(token, now) is not None


def refresh_session(token: Optional[str], now: Optional[float] = None) -> Optional[str]:
    """Activity: the same session with its idle deadline pushed back (never past the hard cap)."""
    session = read_session(token, now)
    if not session:
        return None
    return create_session(session.remember, now, sid=session.sid, issued=session.issued)


# ---------- logging out ----------
#
# Logged-out sessions are remembered in memory (the server runs as one process) so a copied
# cookie stops working. A restart forgets them, but each one would expire on its own anyway.

_revoked: dict[str, float] = {}   # session id -> when its cookie would have expired at the latest
_revoked_lock = threading.Lock()


def _prune_revoked(now: float):
    with _revoked_lock:
        for old in [k for k, until in _revoked.items() if until < now]:
            del _revoked[old]


def _is_revoked(sid: str, now: float) -> bool:
    with _revoked_lock:
        return sid in _revoked


def revoke_session(token: Optional[str], now: Optional[float] = None):
    session = read_session(token, now)
    if session:
        with _revoked_lock:
            _revoked[session.sid] = session.issued + _hard_limit(session.remember)


# ---------- credential checks with rate limiting ----------

_failures: dict[str, tuple[int, float, float]] = {}  # address -> (failure count, locked until, last seen)
_fail_lock = threading.Lock()
_FAILURE_TTL_SECONDS = 3600


def _prune_failures(now: float):
    for addr in [k for k, (_, locked_until, seen) in _failures.items()
                 if locked_until <= now and now - seen > _FAILURE_TTL_SECONDS]:
        del _failures[addr]


def seconds_locked(address: str, now: Optional[float] = None) -> int:
    now = now or time.time()
    with _fail_lock:
        _prune_failures(now)
        _, locked_until, _ = _failures.get(address, (0, 0.0, 0.0))
    return max(0, int(locked_until - now + 0.999))


def _record(address: str, ok: bool, now: float):
    with _fail_lock:
        _prune_failures(now)
        if ok:
            _failures.pop(address, None)
        else:
            count, _, _ = _failures.get(address, (0, 0.0, 0.0))
            count += 1
            locked_until = now + LOCKOUT_SECONDS if count >= MAX_FAILURES else 0.0
            _failures[address] = (0 if locked_until else count, locked_until, now)


def check_credentials(address: str, username: str, password: str, now: Optional[float] = None) -> bool:
    """Check username + password for logging in, recording failures per address."""
    now = now or time.time()
    stored = current_username() or ""
    ok_user = hmac.compare_digest(username.encode(), stored.encode())
    ok_pass = verify_password(password)   # always run, so timing doesn't reveal the username
    ok = bool(stored) and ok_user and ok_pass
    _record(address, ok, now)
    return ok


def check_current_password(address: str, password: str, now: Optional[float] = None) -> bool:
    """Confirm the current password before changing or removing the login."""
    ok = verify_password(password)
    _record(address, ok, now or time.time())
    return ok


def is_public_path(path: str) -> bool:
    return not path.startswith("/api/") or path in PUBLIC_PATHS
