import hashlib
import hmac
import os
import sqlite3
import threading
import time
from typing import Any

from fastapi import Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import settings

SESSION_COOKIE_NAME = "dicomdb_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12 hours
CSRF_COOKIE_NAME = "dicomdb_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_ANON_MAX_AGE = 60 * 60 * 4  # 4 hours
DEFAULT_SECRET_KEY = "change-me-in-production"  # noqa: S105
DEFAULT_ADMIN_PASSWORD = "changeme"  # noqa: S105
MIN_SECRET_KEY_LENGTH = 32

_default_pw_cache: dict[str, bool] = {}


def hash_password(password: str) -> str:
    """Hash a password using stdlib scrypt with a 16-byte random salt."""
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored salt$hash string."""
    if "$" not in stored_hash:
        return False
    salt_hex, hash_hex = stored_hash.split("$", 1)
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)
    return hmac.compare_digest(dk, expected)


def is_breakglass_admin(username: str | None) -> bool:
    """Return True if username is the local break-glass administrator account (pacsadmin)."""
    return bool(username and username.strip().lower() == settings.username.strip().lower())


def is_admin_user(username: str | None) -> bool:
    """Return True if username is the sole local break-glass administrator account."""
    return is_breakglass_admin(username)


def is_user_admin(conn: sqlite3.Connection, username: str | None) -> bool:
    """Return True if username is break-glass admin or an active admin user in the DB."""
    if not username:
        return False
    if is_breakglass_admin(username):
        return True
    row = conn.execute(
        "SELECT is_admin FROM users WHERE username = ? COLLATE NOCASE AND is_active = 1",
        (username.strip(),),
    ).fetchone()
    return bool(row and row["is_admin"])


def get_user_role(conn: sqlite3.Connection, username: str | None) -> str:
    """Return the effective role ('admin', 'editor', or 'viewer') for a user."""
    if not username:
        return "viewer"
    if is_breakglass_admin(username):
        return "admin"
    row = conn.execute(
        "SELECT is_admin, role FROM users WHERE username = ? COLLATE NOCASE AND is_active = 1",
        (username.strip(),),
    ).fetchone()
    if not row:
        return "viewer"
    if row["is_admin"]:
        return "admin"
    role = str(row["role"] or "editor").strip().lower()
    return role if role in ("admin", "editor", "viewer") else "editor"


def ensure_default_password(conn: sqlite3.Connection) -> None:
    """Seed the pacsadmin account in users on first startup, migrating any legacy hash."""
    row = conn.execute(
        "SELECT id, is_admin, is_active FROM users WHERE username = ? COLLATE NOCASE",
        (settings.username,),
    ).fetchone()
    if row is None:
        legacy = conn.execute(
            "SELECT value FROM settings WHERE key = 'password_hash'"
        ).fetchone()
        hashed = legacy["value"] if legacy else hash_password(settings.default_password)
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, is_active) VALUES (?, ?, 1, 1)",
            (settings.username, hashed),
        )
        conn.commit()
    elif not row["is_admin"] or not row["is_active"]:
        conn.execute(
            "UPDATE users SET is_admin = 1, is_active = 1 WHERE id = ?",
            (row["id"],),
        )
        conn.commit()


def set_password(
    conn: sqlite3.Connection, new_password: str, username: str | None = None
) -> None:
    """Update a local user's password hash (defaults to pacsadmin)."""
    target = (username or settings.username).strip()
    if is_admin_user(target):
        ensure_default_password(conn)
    hashed = hash_password(new_password)
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE username = ? COLLATE NOCASE",
        (hashed, target),
    )
    conn.commit()


def authenticate_user(
    conn: sqlite3.Connection, username: str, password: str
) -> dict[str, Any] | None:
    """Verify username and password against active local user accounts."""
    row = conn.execute(
        "SELECT id, username, password_hash, is_admin, is_active, auth_provider "
        "FROM users WHERE username = ? COLLATE NOCASE",
        (username.strip(),),
    ).fetchone()
    if row is None or not row["is_active"] or row["auth_provider"] != "local":
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return dict(row)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt="dicomdb-session")


def create_session_token(username: str) -> str:
    return _serializer().dumps({"u": username})


def verify_session_token(token: str) -> str | None:
    try:
        data = _serializer().loads(token, max_age=SESSION_MAX_AGE)
        return data.get("u")
    except (BadSignature, SignatureExpired):
        return None


def get_current_user(request: Request) -> str | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    return verify_session_token(token)


def get_active_user(conn: sqlite3.Connection, request: Request) -> str | None:
    """Return the authenticated username if the account still exists and is active."""
    username = get_current_user(request)
    if not username:
        return None
    row = conn.execute(
        "SELECT username FROM users WHERE username = ? COLLATE NOCASE AND is_active = 1",
        (username,),
    ).fetchone()
    return row["username"] if row else None


def get_editor_label(request: Request, form_editor: str | None = None) -> str:
    """Return the authenticated username for automatic audit attribution."""
    return get_current_user(request) or settings.username


# ---------------------------------------------------------------------------
# Insecure Default Detection
# ---------------------------------------------------------------------------

def get_security_warnings(conn: sqlite3.Connection) -> list[str]:
    """Return human-readable warnings if insecure default credentials or keys are active."""
    warnings: list[str] = []
    if (
        settings.secret_key == DEFAULT_SECRET_KEY
        or len(settings.secret_key) < MIN_SECRET_KEY_LENGTH
    ):
        warnings.append(
            "DICOMDB_SECRET_KEY is using the insecure default or is shorter than 32 characters. "
            "Set a strong random DICOMDB_SECRET_KEY in .env and restart."
        )

    row = conn.execute(
        "SELECT password_hash FROM users WHERE username = ? COLLATE NOCASE",
        (settings.username,),
    ).fetchone()
    if row is not None:
        pw_hash = str(row["password_hash"])
        is_default = _default_pw_cache.get(pw_hash)
        if is_default is None:
            is_default = verify_password(DEFAULT_ADMIN_PASSWORD, pw_hash)
            _default_pw_cache[pw_hash] = is_default
        if is_default:
            warnings.append(
                f"The '{settings.username}' administrator account is still using the default "
                "password ('changeme'). Change it under Admin / Backup."
            )
    return warnings


# ---------------------------------------------------------------------------
# Login Brute-Force Rate Limiting
# ---------------------------------------------------------------------------

class LoginRateLimiter:
    """In-memory sliding-window rate limiter for POST /login."""

    def __init__(
        self,
        max_user_attempts: int = 5,
        max_ip_attempts: int = 30,
        window_seconds: int = 300,
        lockout_seconds: int = 300,
    ) -> None:
        self.max_user_attempts = max_user_attempts
        self.max_ip_attempts = max_ip_attempts
        self.window_seconds = window_seconds
        self.lockout_seconds = lockout_seconds
        self._lock = threading.Lock()
        self._user_failures: dict[tuple[str, str], list[float]] = {}
        self._ip_failures: dict[str, list[float]] = {}
        self._user_locked_until: dict[tuple[str, str], float] = {}
        self._ip_locked_until: dict[str, float] = {}

    def _prune(self, timestamps: list[float], now: float) -> list[float]:
        cutoff = now - self.window_seconds
        return [t for t in timestamps if t > cutoff]

    def check_locked(self, ip: str, username: str) -> int:
        now = time.monotonic()
        user_key = (ip, username.strip().lower())
        with self._lock:
            u_until = self._user_locked_until.get(user_key, 0.0)
            ip_until = self._ip_locked_until.get(ip, 0.0)
            until = max(u_until, ip_until)
            if until > now:
                return max(1, int(until - now))
            if u_until:
                self._user_locked_until.pop(user_key, None)
            if ip_until:
                self._ip_locked_until.pop(ip, None)
            return 0

    def record_failure(self, ip: str, username: str) -> int:
        now = time.monotonic()
        user_key = (ip, username.strip().lower())
        with self._lock:
            u_list = self._prune(self._user_failures.get(user_key, []), now)
            u_list.append(now)
            self._user_failures[user_key] = u_list

            ip_list = self._prune(self._ip_failures.get(ip, []), now)
            ip_list.append(now)
            self._ip_failures[ip] = ip_list

            locked_for = 0
            if len(u_list) >= self.max_user_attempts:
                self._user_locked_until[user_key] = now + self.lockout_seconds
                locked_for = self.lockout_seconds
            if len(ip_list) >= self.max_ip_attempts:
                self._ip_locked_until[ip] = now + self.lockout_seconds
                locked_for = self.lockout_seconds
            return locked_for

    def record_success(self, ip: str, username: str) -> None:
        user_key = (ip, username.strip().lower())
        with self._lock:
            self._user_failures.pop(user_key, None)
            self._user_locked_until.pop(user_key, None)

    def reset(self) -> None:
        with self._lock:
            self._user_failures.clear()
            self._ip_failures.clear()
            self._user_locked_until.clear()
            self._ip_locked_until.clear()


login_rate_limiter = LoginRateLimiter()


def get_client_ip(request: Request) -> str:
    if settings.proxy_headers:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------------------
# Stateless CSRF Protection
# ---------------------------------------------------------------------------

def generate_csrf_token(session_token: str) -> str:
    return hmac.new(
        settings.secret_key.encode("utf-8"),
        f"csrf:{session_token}".encode(),
        hashlib.sha256,
    ).hexdigest()


def verify_csrf_token(session_token: str, candidate: str) -> bool:
    if not session_token or not candidate:
        return False
    expected = generate_csrf_token(session_token)
    return hmac.compare_digest(expected, candidate)


def _anon_csrf_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt="dicomdb-csrf")


def create_anon_csrf_token() -> str:
    return _anon_csrf_serializer().dumps(os.urandom(16).hex())


def verify_anon_csrf_token(token: str) -> bool:
    if not token:
        return False
    try:
        _anon_csrf_serializer().loads(token, max_age=CSRF_ANON_MAX_AGE)
        return True
    except (BadSignature, SignatureExpired):
        return False


def get_csrf_token(request: Request) -> str:
    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if session_token:
        return generate_csrf_token(session_token)
    return ""
