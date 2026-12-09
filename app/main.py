import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.auth import ensure_default_password, get_security_warnings
from app.config import settings
from app.database import get_connection, init_db
from app.deps import RedirectToLogin, verify_csrf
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
