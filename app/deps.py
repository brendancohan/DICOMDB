import hmac
import json
import math
import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates

from app.auth import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    get_active_user,
    get_csrf_token,
    get_current_user,
    get_security_warnings,
    get_user_role,
    is_breakglass_admin,
    is_user_admin,
    verify_anon_csrf_token,
    verify_csrf_token,
)
from app.config import settings
from app.database import get_connection
from app.dicom_utils import find_conflicts

BASE_APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_APP_DIR / "templates"))


def format_audit_changes(changes: Any) -> list[str]:
    """Format an audit_log changes dict into human-readable lines."""
    if isinstance(changes, str):
        try:
            changes = json.loads(changes)
        except json.JSONDecodeError:
            return [changes] if changes else []
    if not isinstance(changes, dict):
        return [str(changes)] if changes else []
    lines: list[str] = []
    for k, v in changes.items():
        if isinstance(v, dict) and "old" in v and "new" in v:
            lines.append(f"{k}: {v['old']!s} -> {v['new']!s}")
        elif isinstance(v, dict):
            inner = ", ".join(f"{ik}={iv}" for ik, iv in v.items())
            lines.append(f"{k}: {inner}")
        else:
            lines.append(f"{k}: {v}")
    return lines


templates.env.filters["format_audit_changes"] = format_audit_changes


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


def require_admin(
    user: str = Depends(require_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> str:
    if not is_user_admin(conn, user):
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def require_standard_user(
    user: str = Depends(require_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> str:
    if is_breakglass_admin(user):
        raise HTTPException(
            status_code=403,
            detail="The pacsadmin account is read-only for inventory and documentation. Sign in with a named user account to make changes.",
        )
    if get_user_role(conn, user) == "viewer":
        raise HTTPException(
            status_code=403,
            detail="Read-only Viewer accounts cannot modify inventory or documentation.",
        )
    return user


def require_editor_or_admin(
    user: str = Depends(require_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> str:
    if get_user_role(conn, user) == "viewer":
        raise HTTPException(
            status_code=403,
            detail="Read-only Viewer accounts cannot modify settings.",
        )
    return user


async def verify_csrf(request: Request) -> None:
    """Validate CSRF token on state-changing requests."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return

    candidate = request.headers.get(CSRF_HEADER_NAME.lower(), "")
    if not candidate:
        content_type = request.headers.get("content-type", "").lower()
        if content_type.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
            form = await request.form()
            candidate = str(form.get("csrf_token") or "")

    if request.url.path == "/login":
        cookie_tok = request.cookies.get(CSRF_COOKIE_NAME, "")
        if (
            not cookie_tok
            or not candidate
            or not hmac.compare_digest(cookie_tok, candidate)
            or not verify_anon_csrf_token(candidate)
        ):
            raise HTTPException(status_code=403, detail="Invalid or missing CSRF token")
        return

    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_token:
        return
    if not verify_csrf_token(session_token, candidate):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token")


def base_context(
    request: Request,
    conn: sqlite3.Connection,
    active_nav: str = "inventory",
    **extra: object,
) -> dict:
    from app.models import count_failed_active_modalities

    conflicts = find_conflicts(conn)
    current_user = get_current_user(request) or settings.username
    is_admin = is_user_admin(conn, current_user)
    is_readonly_admin = is_breakglass_admin(current_user)
    user_role = get_user_role(conn, current_user)
    is_viewer = user_role == "viewer"
    return {
        "request": request,
        "active_nav": active_nav,
        "conflict_count": conflicts["total_count"],
        "failed_echo_count": count_failed_active_modalities(conn),
        "username": current_user,
        "user_role": user_role,
        "is_admin": is_admin,
        "is_readonly_admin": is_readonly_admin,
        "is_viewer": is_viewer,
        "can_edit_inventory": not is_readonly_admin and not is_viewer,
        "can_edit_settings": not is_viewer,
        "csrf_token": get_csrf_token(request),
        "security_warnings": get_security_warnings(conn) if is_admin else [],
        **extra,
    }


def build_sort_url(
    base_path: str,
    query_params: dict[str, Any],
    col: str,
    current_sort: str,
    current_dir: str,
    default_dir: str = "asc",
) -> str:
    next_dir = (
        ("desc" if current_dir == "asc" else "asc")
        if current_sort == col
        else default_dir
    )
    clean: dict[str, str] = {}
    for k, v in query_params.items():
        if v is not None and str(v) != "":
            clean[k] = str(v)
    clean["sort_by"] = col
    clean["sort_dir"] = next_dir
    clean["page"] = "1"
    return f"{base_path}?{urlencode(clean)}"


PER_PAGE_OPTIONS = (25, 50, 100)


def build_pagination(
    total: int,
    page_raw: str | int = 1,
    per_page_raw: str | int = 25,
    default_per_page: int = 25,
    allowed_per_page: tuple[int, ...] = PER_PAGE_OPTIONS,
    base_path: str = "/",
    query_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    per_page = default_per_page
    if isinstance(per_page_raw, int):
        if per_page_raw in allowed_per_page:
            per_page = per_page_raw
    elif isinstance(per_page_raw, str) and per_page_raw.strip().isdigit():
        parsed_pp = int(per_page_raw.strip())
        if parsed_pp in allowed_per_page:
            per_page = parsed_pp

    total_pages = max(1, math.ceil(total / per_page)) if total > 0 else 1

    page = 1
    if isinstance(page_raw, int):
        page = min(max(1, page_raw), total_pages)
    elif isinstance(page_raw, str) and page_raw.strip().isdigit():
        page = min(max(1, int(page_raw.strip())), total_pages)

    offset = (page - 1) * per_page
    start_item = offset + 1 if total > 0 else 0
    end_item = min(offset + per_page, total)

    if total_pages <= 7:
        page_numbers: list[int | None] = list(range(1, total_pages + 1))
    else:
        window = {1, total_pages}
        for p in range(max(1, page - 1), min(total_pages, page + 1) + 1):
            window.add(p)
        sorted_pages = sorted(window)
        page_numbers = []
        prev_p: int | None = None
        for p in sorted_pages:
            if prev_p is not None and p - prev_p > 1:
                page_numbers.append(None)
            page_numbers.append(p)
            prev_p = p

    clean_params: dict[str, str] = {}
    if query_params:
        for k, v in query_params.items():
            if v is not None and str(v) != "":
                clean_params[k] = str(v)

    def url_for_page(target_page: int, target_per_page: int | None = None) -> str:
        params = dict(clean_params)
        params["page"] = str(max(1, target_page))
        params["per_page"] = str(target_per_page if target_per_page is not None else per_page)
        return f"{base_path}?{urlencode(params)}"

    return {
        "total": total,
        "page": page,
        "per_page": per_page,
        "per_page_options": list(allowed_per_page),
        "total_pages": total_pages,
        "offset": offset,
        "start_item": start_item,
        "end_item": end_item,
        "has_prev": page > 1,
        "has_next": page < total_pages,
        "prev_page": max(1, page - 1),
        "next_page": min(total_pages, page + 1),
        "page_numbers": page_numbers,
        "url_for_page": url_for_page,
    }
