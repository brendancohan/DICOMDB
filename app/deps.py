import sqlite3
from pathlib import Path
from typing import Generator

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from app.auth import get_active_user, get_current_user, is_admin_user
from app.config import settings
from app.database import get_connection
from app.dicom_utils import find_conflicts

BASE_APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_APP_DIR / "templates"))


class RedirectToLogin(Exception):
    pass


def get_db() -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def require_user(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> str:
    user = get_active_user(conn, request)
    if not user:
        if request.url.path.startswith("/api/"):
            raise HTTPException(status_code=401, detail="Authentication required")
        raise RedirectToLogin()
    return user


def require_admin(user: str = Depends(require_user)) -> str:
    if not is_admin_user(user):
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def require_standard_user(user: str = Depends(require_user)) -> str:
    if is_admin_user(user):
        raise HTTPException(
            status_code=403,
            detail="The pacsadmin account is read-only for inventory and documentation. Sign in with a named user account to make changes.",
        )
    return user


def base_context(
    request: Request,
    conn: sqlite3.Connection,
    active_nav: str = "inventory",
    **extra: object,
) -> dict:
    conflicts = find_conflicts(conn)
    current_user = get_current_user(request) or settings.username
    return {
        "request": request,
        "active_nav": active_nav,
        "conflict_count": conflicts["total_count"],
        "username": current_user,
        "is_admin": is_admin_user(current_user),
        **extra,
    }
