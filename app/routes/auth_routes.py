import sqlite3

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.auth import (
    CSRF_ANON_MAX_AGE,
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE,
    authenticate_user,
    create_anon_csrf_token,
    create_session_token,
    get_active_user,
    get_client_ip,
    login_rate_limiter,
    verify_anon_csrf_token,
)
from app.config import settings
from app.deps import get_db, templates

router = APIRouter()


def _get_or_create_login_csrf(request: Request) -> str:
    existing = request.cookies.get(CSRF_COOKIE_NAME, "")
    if existing and verify_anon_csrf_token(existing):
        return existing
    return create_anon_csrf_token()


@router.get("/login", response_class=HTMLResponse, response_model=None)
def login_page(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    if get_active_user(conn, request):
        return RedirectResponse(url="/", status_code=303)
    csrf_token = _get_or_create_login_csrf(request)
    resp = templates.TemplateResponse(
        request,
        "login.html",
        {"error": "", "csrf_token": csrf_token},
    )
    resp.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=CSRF_ANON_MAX_AGE,
    )
    return resp


@router.post("/login", response_class=HTMLResponse, response_model=None)
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    client_ip = get_client_ip(request)
    csrf_token = _get_or_create_login_csrf(request)

    retry_after = login_rate_limiter.check_locked(client_ip, username)
    if retry_after > 0:
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "error": f"Too many failed login attempts. Please try again in {retry_after} seconds.",
                "csrf_token": csrf_token,
            },
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    user = authenticate_user(conn, username, password)
    if not user:
        locked_for = login_rate_limiter.record_failure(client_ip, username)
        if locked_for > 0:
            return templates.TemplateResponse(
                request,
                "login.html",
                {
                    "error": f"Too many failed login attempts. Please try again in {locked_for} seconds.",
                    "csrf_token": csrf_token,
                },
                status_code=429,
                headers={"Retry-After": str(locked_for)},
            )
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Invalid username or password.", "csrf_token": csrf_token},
            status_code=401,
        )

    login_rate_limiter.record_success(client_ip, username)
    token = create_session_token(user["username"])
    resp = RedirectResponse(url="/", status_code=303)
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=SESSION_MAX_AGE,
    )
    resp.delete_cookie(CSRF_COOKIE_NAME)
    return resp


@router.post("/logout")
def logout() -> RedirectResponse:
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE_NAME)
    return resp
