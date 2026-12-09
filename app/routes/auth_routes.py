import asyncio
import secrets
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
    is_breakglass_admin,
    login_rate_limiter,
    verify_anon_csrf_token,
)
from app.config import settings
from app.deps import get_db, templates
from app.models import get_effective_oidc_config, provision_oidc_user
from app.oidc import (
    OIDC_STATE_COOKIE_NAME,
    OIDC_STATE_MAX_AGE,
    OIDCError,
    build_authorization_url,
    create_oidc_state_cookie,
    decode_jwt_payload,
    exchange_code_for_tokens,
    extract_oidc_identity,
    fetch_discovery,
    fetch_userinfo,
    generate_pkce_pair,
    read_oidc_state_cookie,
    validate_id_token_claims,
)

router = APIRouter()


def _get_or_create_login_csrf(request: Request) -> str:
    existing = request.cookies.get(CSRF_COOKIE_NAME, "")
    if existing and verify_anon_csrf_token(existing):
        return existing
    return create_anon_csrf_token()


def _login_context(
    csrf_token: str,
    oidc_cfg: dict,
    error: str = "",
    force_local: bool = False,
) -> dict:
    oidc_enabled = bool(oidc_cfg["oidc_enabled"])
    local_enabled = bool(oidc_cfg["local_login_enabled"])
    show_local = local_enabled or not oidc_enabled or force_local
    return {
        "error": error,
        "csrf_token": csrf_token,
        "oidc_enabled": oidc_enabled,
        "oidc_provider_name": str(oidc_cfg["oidc_provider_name"]),
        "local_login_enabled": local_enabled,
        "show_local_form": show_local,
    }


@router.get("/login", response_class=HTMLResponse, response_model=None)
def login_page(
    request: Request,
    local: str = "",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    if get_active_user(conn, request):
        return RedirectResponse(url="/", status_code=303)
    csrf_token = _get_or_create_login_csrf(request)
    oidc_cfg = get_effective_oidc_config(conn)
    resp = templates.TemplateResponse(
        request,
        "login.html",
        _login_context(csrf_token, oidc_cfg, force_local=(local == "1")),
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
    oidc_cfg = get_effective_oidc_config(conn)

    if (
        oidc_cfg["oidc_enabled"]
        and not oidc_cfg["local_login_enabled"]
        and not is_breakglass_admin(username)
    ):
        return templates.TemplateResponse(
            request,
            "login.html",
            _login_context(
                csrf_token,
                oidc_cfg,
                error="Local password login is disabled. Please sign in with SSO.",
                force_local=True,
            ),
            status_code=403,
        )

    retry_after = login_rate_limiter.check_locked(client_ip, username)
    if retry_after > 0:
        return templates.TemplateResponse(
            request,
            "login.html",
            _login_context(
                csrf_token,
                oidc_cfg,
                error=f"Too many failed login attempts. Please try again in {retry_after} seconds.",
                force_local=True,
            ),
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
                _login_context(
                    csrf_token,
                    oidc_cfg,
                    error=f"Too many failed login attempts. Please try again in {locked_for} seconds.",
                    force_local=True,
                ),
                status_code=429,
                headers={"Retry-After": str(locked_for)},
            )
        return templates.TemplateResponse(
            request,
            "login.html",
            _login_context(
                csrf_token,
                oidc_cfg,
                error="Invalid username or password.",
                force_local=True,
            ),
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


@router.get("/auth/oidc/login", response_class=HTMLResponse, response_model=None)
async def oidc_login(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    csrf_token = _get_or_create_login_csrf(request)
    oidc_cfg = get_effective_oidc_config(conn)
    if not oidc_cfg["oidc_enabled"] or not oidc_cfg["oidc_issuer"] or not oidc_cfg["oidc_client_id"]:
        return templates.TemplateResponse(
            request,
            "login.html",
            _login_context(csrf_token, oidc_cfg, error="OIDC Single Sign-On is not configured."),
            status_code=400,
        )
    try:
        discovery = await asyncio.to_thread(fetch_discovery, str(oidc_cfg["oidc_issuer"]))
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier, code_challenge = generate_pkce_pair()
        redirect_uri = str(oidc_cfg["oidc_redirect_uri"]).strip() or str(
            request.url_for("oidc_callback")
        )
        auth_url = build_authorization_url(
            discovery, redirect_uri, state, nonce, code_challenge, oidc_cfg=oidc_cfg
        )
    except OIDCError as exc:
        return templates.TemplateResponse(
            request,
            "login.html",
            _login_context(csrf_token, oidc_cfg, error=str(exc)),
            status_code=502,
        )

    resp = RedirectResponse(url=auth_url, status_code=302)
    resp.set_cookie(
        key=OIDC_STATE_COOKIE_NAME,
        value=create_oidc_state_cookie(state, nonce, code_verifier, redirect_uri),
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=OIDC_STATE_MAX_AGE,
    )
    return resp


@router.get("/auth/oidc/callback", name="oidc_callback", response_class=HTMLResponse, response_model=None)
async def oidc_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    error_description: str = "",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    csrf_token = _get_or_create_login_csrf(request)
    oidc_cfg = get_effective_oidc_config(conn)
    if error:
        msg = f"SSO sign-in failed: {error_description or error}"
        return templates.TemplateResponse(
            request, "login.html", _login_context(csrf_token, oidc_cfg, error=msg), status_code=401
        )

    state_data = read_oidc_state_cookie(request.cookies.get(OIDC_STATE_COOKIE_NAME, ""))
    if (
        not state_data
        or not code
        or not state
        or not secrets.compare_digest(state_data.get("state", ""), state)
    ):
        return templates.TemplateResponse(
            request,
            "login.html",
            _login_context(csrf_token, oidc_cfg, error="Invalid or expired SSO state. Please try again."),
            status_code=400,
        )

    try:
        discovery = await asyncio.to_thread(fetch_discovery, str(oidc_cfg["oidc_issuer"]))
        tokens = await asyncio.to_thread(
            exchange_code_for_tokens,
            discovery,
            code,
            state_data["redirect_uri"],
            state_data["code_verifier"],
            10.0,
            oidc_cfg,
        )
        claims = decode_jwt_payload(str(tokens["id_token"]))
        validate_id_token_claims(
            claims,
            expected_issuer=str(oidc_cfg["oidc_issuer"]),
            expected_client_id=str(oidc_cfg["oidc_client_id"]),
            expected_nonce=state_data["nonce"],
        )
        access_token = str(tokens.get("access_token") or "")
        userinfo = await asyncio.to_thread(fetch_userinfo, discovery, access_token)
        identity = extract_oidc_identity(claims, userinfo, oidc_cfg=oidc_cfg)
        user = provision_oidc_user(
            conn,
            subject=identity["sub"],
            username=identity["username"],
            is_admin=bool(identity["is_admin"]),
            role=str(identity.get("role") or "editor"),
        )
    except OIDCError as exc:
        status = 403 if "not authorized" in str(exc).lower() else 401
        return templates.TemplateResponse(
            request, "login.html", _login_context(csrf_token, oidc_cfg, error=str(exc)), status_code=status
        )
    except ValueError as exc:
        return templates.TemplateResponse(
            request, "login.html", _login_context(csrf_token, oidc_cfg, error=str(exc)), status_code=403
        )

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
    resp.delete_cookie(OIDC_STATE_COOKIE_NAME)
    resp.delete_cookie(CSRF_COOKIE_NAME)
    return resp
