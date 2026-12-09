import asyncio
import contextlib
import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.auth import ensure_default_password, get_active_user, get_security_warnings
from app.config import settings
from app.database import get_connection, init_db
from app.deps import RedirectToLogin, verify_csrf
from app.models import collect_metrics, get_effective_metrics_token
from app.routes import (
    audit_routes,
    auth_routes,
    backup_routes,
    conflict_routes,
    destination_routes,
    export_routes,
    field_routes,
    import_routes,
    modality_routes,
)
from app.scheduler import echo_monitor_loop

logger = logging.getLogger("dicomdb")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db(settings.db_path)
    conn = get_connection(settings.db_path)
    try:
        ensure_default_password(conn)
        for warning in get_security_warnings(conn):
            logger.warning("SECURITY WARNING: %s", warning)
    finally:
        conn.close()
    stop_event = asyncio.Event()
    monitor_task = asyncio.create_task(echo_monitor_loop(settings.db_path, stop_event))
    try:
        yield
    finally:
        stop_event.set()
        monitor_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await monitor_task


app = FastAPI(title="DicomDB", lifespan=lifespan, dependencies=[Depends(verify_csrf)])


@app.middleware("http")
async def add_security_headers(request: Request, call_next: Any) -> Any:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    )
    if settings.cookie_secure:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response

static_dir = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.exception_handler(RedirectToLogin)
def _redirect_to_login(_: Request, __: RedirectToLogin) -> RedirectResponse:
    return RedirectResponse(url="/login", status_code=303)


app.include_router(auth_routes.router)
app.include_router(modality_routes.router)
app.include_router(field_routes.router)
app.include_router(destination_routes.router)
app.include_router(conflict_routes.router)
app.include_router(audit_routes.router)
app.include_router(import_routes.router)
app.include_router(export_routes.router)
app.include_router(backup_routes.router)


@app.get("/health")
def health_check() -> dict[str, str]:
    conn = get_connection(settings.db_path)
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {"status": "ok", "db": "ok"}


def _authorize_metrics(request: Request, conn: object) -> None:
    token = get_effective_metrics_token(conn)  # type: ignore[arg-type]
    if token:
        auth = request.headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        query_tok = request.query_params.get("token", "")
        candidate = bearer or query_tok
        if candidate and hmac.compare_digest(candidate, token):
            return
    if get_active_user(conn, request):  # type: ignore[arg-type]
        return
    raise HTTPException(status_code=401, detail="Authentication required for metrics")


@app.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics(request: Request) -> PlainTextResponse:
    conn = get_connection(settings.db_path)
    try:
        _authorize_metrics(request, conn)
        m = collect_metrics(conn)
    finally:
        conn.close()

    lines = [
        "# HELP dicomdb_modalities_total Total modalities by status",
        "# TYPE dicomdb_modalities_total gauge",
    ]
    for status, count in m["modalities_by_status"].items():
        lines.append(f'dicomdb_modalities_total{{status="{status}"}} {count}')
    lines.extend(
        [
            "# HELP dicomdb_ae_titles_total Total configured AE titles",
            "# TYPE dicomdb_ae_titles_total gauge",
            f"dicomdb_ae_titles_total {m['ae_titles_total']}",
            "# HELP dicomdb_destinations_total Total configured routing destinations",
            "# TYPE dicomdb_destinations_total gauge",
            f"dicomdb_destinations_total {m['destinations_total']}",
            "# HELP dicomdb_conflicts_total Total duplicate AE title or IP:Port conflicts",
            "# TYPE dicomdb_conflicts_total gauge",
            f"dicomdb_conflicts_total {m['conflicts_total']}",
            "# HELP dicomdb_active_modalities_echo_ok Active modalities passing connectivity check",
            "# TYPE dicomdb_active_modalities_echo_ok gauge",
            f"dicomdb_active_modalities_echo_ok {m['active_echo_ok']}",
            "# HELP dicomdb_active_modalities_echo_failed Active modalities failing connectivity check",
            "# TYPE dicomdb_active_modalities_echo_failed gauge",
            f"dicomdb_active_modalities_echo_failed {m['active_echo_failed']}",
            "# HELP dicomdb_active_modalities_echo_untested Active modalities with no connectivity check",
            "# TYPE dicomdb_active_modalities_echo_untested gauge",
            f"dicomdb_active_modalities_echo_untested {m['active_echo_untested']}",
        ]
    )
    return PlainTextResponse(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/api/metrics")
def json_metrics(request: Request) -> dict[str, Any]:
    conn = get_connection(settings.db_path)
    try:
        _authorize_metrics(request, conn)
        return collect_metrics(conn)
    finally:
        conn.close()
