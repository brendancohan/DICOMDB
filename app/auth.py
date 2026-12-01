import hashlib
import hmac
import os
import sqlite3
from typing import Any, Optional

from fastapi import Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import settings

SESSION_COOKIE_NAME = "dicomdb_session"
SESSION_MAX_AGE = 60 * 60 * 12  # 12 hours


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


def is_admin_user(username: Optional[str]) -> bool:
    """Return True if username is the sole administrator account (pacsadmin)."""
    return bool(username and username.strip().lower() == settings.username.strip().lower())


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
    conn: sqlite3.Connection, new_password: str, username: Optional[str] = None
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
) -> Optional[dict[str, Any]]:
    """Verify username and password against active local user accounts."""
    row = conn.execute(
        "SELECT id, username, password_hash, is_admin, is_active FROM users WHERE username = ? COLLATE NOCASE",
        (username.strip(),),
    ).fetchone()
    if row is None or not row["is_active"]:
        return None
    if not verify_password(password, row["password_hash"]):
        return None
    return dict(row)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt="dicomdb-session")


def create_session_token(username: str) -> str:
    return _serializer().dumps({"u": username})


def verify_session_token(token: str) -> Optional[str]:
    try:
        data = _serializer().loads(token, max_age=SESSION_MAX_AGE)
        return data.get("u")
    except (BadSignature, SignatureExpired):
        return None


def get_current_user(request: Request) -> Optional[str]:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    return verify_session_token(token)


def get_active_user(conn: sqlite3.Connection, request: Request) -> Optional[str]:
    """Return the authenticated username if the account still exists and is active."""
    username = get_current_user(request)
    if not username:
        return None
    row = conn.execute(
        "SELECT username FROM users WHERE username = ? COLLATE NOCASE AND is_active = 1",
        (username,),
    ).fetchone()
    return row["username"] if row else None


def get_editor_label(request: Request, form_editor: Optional[str] = None) -> str:
    """Return the authenticated username for automatic audit attribution."""
    return get_current_user(request) or settings.username
