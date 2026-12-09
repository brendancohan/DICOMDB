import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.auth import (
    authenticate_user,
    get_current_user,
    get_editor_label,
    is_user_admin,
    set_password,
)
from app.backup_utils import (
    create_backup_bytes,
    create_full_backup_zip_bytes,
    list_safety_backups,
    restore_backup_auto,
    run_redundant_backup,
)
from app.config import settings
from app.deps import (
    base_context,
    get_db,
    require_admin,
    require_editor_or_admin,
    require_user,
    templates,
)
from app.dicom_utils import validate_ae_title
from app.exports import get_config_sheet_template_path
from app.models import (
    USER_ROLES,
    create_modality_type,
    create_user,
    delete_modality_type,
    delete_user,
    get_effective_backup_dirs,
    get_effective_backup_keep_days,
    get_effective_metrics_token,
    get_effective_oidc_config,
    get_setting,
    list_modality_type_records,
    list_users,
    move_modality_type_order,
    record_audit,
    reset_user_password,
    set_setting,
    toggle_user_active,
    update_modality_type,
    update_user_role,
)

router = APIRouter(dependencies=[Depends(require_user)])

_SAFETY_FILENAME_RE = re.compile(r"^pre_restore_\d{8}_\d{6}\.db$")


def _backup_context(
    request: Request,
    conn: sqlite3.Connection,
    message: str = "",
    error: str = "",
) -> dict:
    admin = is_user_admin(conn, get_current_user(request))
    return base_context(
        request,
        conn,
        active_nav="backup",
        safety_backups=list_safety_backups(settings.db_path) if admin else [],
        backup_dirs=get_effective_backup_dirs(conn) if admin else [],
        backup_keep_days=get_effective_backup_keep_days(conn) if admin else 30,
        has_metrics_token=bool(get_effective_metrics_token(conn)) if admin else False,
        oidc_cfg=get_effective_oidc_config(conn) if admin else {},
        has_custom_config_template=get_config_sheet_template_path(settings.db_path).is_file(),
        default_calling_aet=get_setting(conn, "calling_aet", settings.calling_aet),
        echo_schedule_minutes=get_setting(
            conn, "echo_schedule_minutes", str(settings.echo_schedule_minutes)
        ),
        modality_type_records=list_modality_type_records(conn),
        users=list_users(conn) if admin else [],
        user_roles=USER_ROLES,
        message=message,
        error=error,
    )


@router.get("/backup", response_class=HTMLResponse)
def backup_page(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    return templates.TemplateResponse(request, "backup.html", _backup_context(request, conn))


@router.get("/backup/download", dependencies=[Depends(require_admin)])
def download_backup() -> Response:
    data = create_backup_bytes(settings.db_path)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    filename = f"dicomdb_backup_{stamp}.db"
    return Response(
        content=data,
        media_type="application/x-sqlite3",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/backup/download-zip", dependencies=[Depends(require_admin)])
def download_full_backup_zip() -> Response:
    data = create_full_backup_zip_bytes(settings.db_path)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    filename = f"dicomdb_full_backup_{stamp}.zip"
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/backup/run-now", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
def run_redundant_backup_now(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    results = run_redundant_backup(
        settings.db_path,
        get_effective_backup_dirs(conn),
        keep_days=get_effective_backup_keep_days(conn),
    )
    ok_dirs = [r["dir"] for r in results if r["ok"]]
    fail_msgs = [f"{r['dir']} ({r['error']})" for r in results if not r["ok"]]
    record_audit(
        conn,
        "database",
        None,
        "redundant_backup",
        "create",
        get_editor_label(request),
        {"ok_dirs": ok_dirs, "failed": fail_msgs},
    )
    conn.commit()
    msg = f"Backup written to: {', '.join(ok_dirs)}." if ok_dirs else ""
    err = f"Backup failed for: {'; '.join(fail_msgs)}" if fail_msgs else ""
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=msg, error=err),
        status_code=200 if ok_dirs else 500,
    )


@router.get("/backup/safety/{filename}", dependencies=[Depends(require_admin)])
def download_safety_backup(filename: str) -> Response:
    if not _SAFETY_FILENAME_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid safety backup filename")
    path = Path(settings.db_path).parent / "pre_restore_backups" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Safety backup not found")
    return Response(
        content=path.read_bytes(),
        media_type="application/x-sqlite3",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/backup/restore", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
async def restore_backup(
    request: Request,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    content = await file.read()
    try:
        safety_name = restore_backup_auto(settings.db_path, content)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )

    record_audit(
        conn,
        "database",
        None,
        file.filename or "backup.db",
        "restore",
        get_editor_label(request),
        {"safety_backup": safety_name},
    )
    conn.commit()

    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(
            request,
            conn,
            message=f"Database restored successfully from '{file.filename}'. Safety snapshot saved as '{safety_name}'.",
        ),
    )


@router.post("/backup/settings", response_class=HTMLResponse, dependencies=[Depends(require_editor_or_admin)])
def update_dicom_settings(
    request: Request,
    calling_aet: str = Form(...),
    echo_schedule_minutes: str = Form("0"),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    aet = calling_aet.strip()
    issues = validate_ae_title(aet)
    if issues:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=f"Invalid Calling AE Title: {' '.join(issues)}"),
            status_code=400,
        )
    sched_min = (
        max(0, int(echo_schedule_minutes.strip()))
        if echo_schedule_minutes.strip().isdigit()
        else 0
    )
    old_aet = get_setting(conn, "calling_aet", settings.calling_aet)
    set_setting(conn, "calling_aet", aet)
    set_setting(conn, "echo_schedule_minutes", str(sched_min))
    record_audit(
        conn,
        "settings",
        None,
        "calling_aet",
        "update",
        get_editor_label(request),
        {"calling_aet": {"old": old_aet, "new": aet}, "echo_schedule_minutes": sched_min},
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(
            request,
            conn,
            message=f"DICOM settings updated (Calling AET: '{aet}', Scheduled C-ECHO: {sched_min} min).",
        ),
    )


@router.post("/backup/password", response_class=HTMLResponse)
def change_own_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    current_user: str = Depends(require_user),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    row = conn.execute(
        "SELECT auth_provider FROM users WHERE username = ? COLLATE NOCASE",
        (current_user,),
    ).fetchone()
    if row and row["auth_provider"] != "local":
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(
                request,
                conn,
                error="Password changes for SSO accounts are managed by your identity provider.",
            ),
            status_code=400,
        )
    if not authenticate_user(conn, current_user, current_password):
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error="Current password is incorrect."),
            status_code=400,
        )
    if not new_password or new_password != confirm_password:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error="New passwords did not match or were empty."),
            status_code=400,
        )
    set_password(conn, new_password, username=current_user)
    record_audit(
        conn,
        "user",
        None,
        current_user,
        "update",
        current_user,
        {"password": "updated"},
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message="Password updated."),
    )


@router.post("/backup/users", response_class=HTMLResponse)
def add_user(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("editor"),
    admin_user: str = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        created = create_user(conn, username, password, admin_user, role=role)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"User '{created['username']}' created."),
    )


@router.post("/backup/users/{user_id}/password", response_class=HTMLResponse)
def admin_reset_password(
    user_id: int,
    request: Request,
    new_password: str = Form(...),
    admin_user: str = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        target_username = reset_user_password(conn, user_id, new_password, admin_user)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"Password reset for user '{target_username}'."),
    )


@router.post("/backup/users/{user_id}/toggle-active", response_class=HTMLResponse)
def admin_toggle_user(
    user_id: int,
    request: Request,
    admin_user: str = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        target_username, is_active = toggle_user_active(conn, user_id, admin_user)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    state = "enabled" if is_active else "disabled"
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"User '{target_username}' {state}."),
    )


@router.post("/backup/users/{user_id}/delete", response_class=HTMLResponse)
def admin_delete_user(
    user_id: int,
    request: Request,
    admin_user: str = Depends(require_admin),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        deleted_username = delete_user(conn, user_id, admin_user)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"User '{deleted_username}' deleted."),
    )


@router.post("/backup/users/{user_id}/role", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
def change_user_role(
    user_id: int,
    request: Request,
    role: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        uname = update_user_role(conn, user_id, role, get_editor_label(request))
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"Updated role for '{uname}' to '{role}'."),
    )


@router.post("/backup/modality-types", response_class=HTMLResponse, dependencies=[Depends(require_editor_or_admin)])
def add_modality_type(
    request: Request,
    name: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        created = create_modality_type(conn, name, get_editor_label(request))
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"Modality type '{created['name']}' added."),
    )


@router.post("/backup/modality-types/{type_id}/update", response_class=HTMLResponse, dependencies=[Depends(require_editor_or_admin)])
def edit_modality_type(
    type_id: int,
    request: Request,
    name: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        result = update_modality_type(conn, type_id, name, get_editor_label(request))
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    if not result["changed"]:
        msg = f"Modality type '{result['name']}' unchanged."
    elif result["updated_modalities"] > 0:
        msg = (
            f"Renamed modality type '{result['old_name']}' to '{result['name']}' "
            f"(updated {result['updated_modalities']} modality(ies))."
        )
    else:
        msg = f"Renamed modality type '{result['old_name']}' to '{result['name']}'."
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=msg),
    )


@router.post("/backup/modality-types/{type_id}/delete", response_class=HTMLResponse, dependencies=[Depends(require_editor_or_admin)])
def remove_modality_type(
    type_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        deleted_name = delete_modality_type(conn, type_id, get_editor_label(request))
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=str(exc)),
            status_code=400,
        )
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=f"Modality type '{deleted_name}' deleted."),
    )


@router.post("/backup/modality-types/{type_id}/move", dependencies=[Depends(require_editor_or_admin)])
def move_modality_type(
    type_id: int,
    direction: str = Form(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    move_modality_type_order(conn, type_id, direction)
    return RedirectResponse(url="/backup#modality-types", status_code=303)


@router.post("/backup/config-sheet-template", response_class=HTMLResponse, dependencies=[Depends(require_editor_or_admin)])
async def upload_config_sheet_template(
    request: Request,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    import io

    from openpyxl import load_workbook

    content = await file.read()
    try:
        load_workbook(io.BytesIO(content))
    except Exception as exc:
        return templates.TemplateResponse(
            request,
            "backup.html",
            _backup_context(request, conn, error=f"Invalid .xlsx template: {exc}"),
            status_code=400,
        )
    tpl_path = get_config_sheet_template_path(settings.db_path)
    tpl_path.parent.mkdir(parents=True, exist_ok=True)
    tpl_path.write_bytes(content)
    record_audit(
        conn,
        "settings",
        None,
        "config_sheet_template",
        "update",
        get_editor_label(request),
        {"filename": file.filename or "config_sheet_template.xlsx"},
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message="Custom configuration sheet template uploaded."),
    )


@router.post("/backup/config-sheet-template/delete", response_class=HTMLResponse, dependencies=[Depends(require_editor_or_admin)])
def delete_config_sheet_template(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    tpl_path = get_config_sheet_template_path(settings.db_path)
    if tpl_path.is_file():
        tpl_path.unlink()
    record_audit(
        conn,
        "settings",
        None,
        "config_sheet_template",
        "delete",
        get_editor_label(request),
        {"reverted_to_builtin": True},
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message="Reverted to built-in configuration sheet template."),
    )


@router.post("/backup/backup-config", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
def save_backup_config(
    request: Request,
    backup_dirs: str = Form("backups"),
    backup_keep_days: str = Form("30"),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    dirs = [d.strip() for d in backup_dirs.replace("\r", "\n").replace("\n", ",").split(",") if d.strip()] or ["backups"]
    keep_days = max(0, int(backup_keep_days.strip())) if backup_keep_days.strip().isdigit() else 30
    set_setting(conn, "backup_dirs", ", ".join(dirs))
    set_setting(conn, "backup_keep_days", str(keep_days))
    record_audit(
        conn,
        "settings",
        None,
        "backup_config",
        "update",
        get_editor_label(request),
        {"backup_dirs": dirs, "backup_keep_days": keep_days},
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message="Backup destinations and retention updated."),
    )


@router.post("/backup/metrics-config", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
def save_metrics_config(
    request: Request,
    metrics_token: str = Form(""),
    clear_token: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    if clear_token:
        set_setting(conn, "metrics_token", "")
        msg = "Metrics bearer token cleared (metrics now require an authenticated session)."
    elif metrics_token.strip():
        set_setting(conn, "metrics_token", metrics_token.strip())
        msg = "Metrics bearer token updated."
    else:
        msg = "Metrics bearer token unchanged."
    record_audit(
        conn,
        "settings",
        None,
        "metrics_token",
        "update",
        get_editor_label(request),
        {"cleared": bool(clear_token), "updated": bool(metrics_token.strip() and not clear_token)},
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message=msg),
    )


@router.post("/backup/oidc-config", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
def save_oidc_config(
    request: Request,
    oidc_enabled: str = Form(""),
    oidc_provider_name: str = Form("Single Sign-On"),
    oidc_issuer: str = Form(""),
    oidc_client_id: str = Form(""),
    oidc_client_secret: str = Form(""),
    clear_client_secret: str = Form(""),
    oidc_redirect_uri: str = Form(""),
    oidc_scopes: str = Form("openid profile email"),
    oidc_username_claim: str = Form("preferred_username"),
    oidc_groups_claim: str = Form("groups"),
    oidc_admin_groups: str = Form(""),
    oidc_editor_groups: str = Form(""),
    oidc_viewer_groups: str = Form(""),
    oidc_allowed_groups: str = Form(""),
    local_login_enabled: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    from app.oidc import clear_discovery_cache

    set_setting(conn, "oidc_enabled", "true" if oidc_enabled else "false")
    set_setting(conn, "oidc_provider_name", oidc_provider_name.strip() or "Single Sign-On")
    set_setting(conn, "oidc_issuer", oidc_issuer.strip())
    set_setting(conn, "oidc_client_id", oidc_client_id.strip())
    if clear_client_secret:
        set_setting(conn, "oidc_client_secret", "")
    elif oidc_client_secret.strip():
        set_setting(conn, "oidc_client_secret", oidc_client_secret.strip())
    set_setting(conn, "oidc_redirect_uri", oidc_redirect_uri.strip())
    set_setting(conn, "oidc_scopes", oidc_scopes.strip() or "openid profile email")
    set_setting(conn, "oidc_username_claim", oidc_username_claim.strip() or "preferred_username")
    set_setting(conn, "oidc_groups_claim", oidc_groups_claim.strip() or "groups")
    set_setting(conn, "oidc_admin_groups", oidc_admin_groups.strip())
    set_setting(conn, "oidc_editor_groups", oidc_editor_groups.strip())
    set_setting(conn, "oidc_viewer_groups", oidc_viewer_groups.strip())
    set_setting(conn, "oidc_allowed_groups", oidc_allowed_groups.strip())
    set_setting(conn, "local_login_enabled", "true" if local_login_enabled else "false")
    clear_discovery_cache()

    record_audit(
        conn,
        "settings",
        None,
        "oidc_config",
        "update",
        get_editor_label(request),
        {
            "oidc_enabled": bool(oidc_enabled),
            "oidc_issuer": oidc_issuer.strip(),
            "local_login_enabled": bool(local_login_enabled),
        },
    )
    conn.commit()
    return templates.TemplateResponse(
        request,
        "backup.html",
        _backup_context(request, conn, message="OIDC Single Sign-On settings saved."),
    )
