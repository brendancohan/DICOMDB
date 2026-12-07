import io
import re
import sqlite3
import time
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse

from app.auth import get_editor_label
from app.config import settings
from app.config_sheet_importer import (
    commit_config_sheet_batch,
    extract_xlsx_files_from_uploads,
    preview_config_sheet_batch,
)
from app.deps import base_context, get_db, require_standard_user, templates
from app.docx_importer import extract_docx_data
from app.models import (
    MODALITY_STATUSES,
    ROUTE_DIRECTIONS,
    list_destinations,
    list_field_definitions,
    list_modality_types,
)
from app.xlsx_importer import (
    CORE_TARGET_FIELDS,
    commit_xlsx_import,
    inspect_xlsx_workbook,
    preview_xlsx_import,
    suggest_column_mapping,
)

router = APIRouter(dependencies=[Depends(require_standard_user)])


@router.get("/import", response_class=HTMLResponse)
def import_page(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "import_docx.html",
        base_context(request, conn, active_nav="import", extracted=None, error=""),
    )


@router.post("/import/parse", response_class=HTMLResponse)
async def import_parse(
    request: Request,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    if not file.filename or not file.filename.lower().endswith(".docx"):
        return templates.TemplateResponse(
            request,
            "import_docx.html",
            base_context(
                request,
                conn,
                active_nav="import",
                extracted=None,
                error="Please upload a valid .docx Word document.",
            ),
            status_code=400,
        )

    modality_types = list_modality_types(conn)
    content = await file.read()
    try:
        extracted = extract_docx_data(content, filename=file.filename, modality_types=modality_types)
    except Exception as exc:
        return templates.TemplateResponse(
            request,
            "import_docx.html",
            base_context(
                request,
                conn,
                active_nav="import",
                extracted=None,
                error=f"Could not parse .docx file: {exc}",
            ),
            status_code=400,
        )

    sugg = extracted["suggestions"]
    ports = sugg["ports"]
    ae_titles = [
        {"ae_title": aet, "role_label": "", "ip_address": "", "port": ports[0] if ports else "", "notes": ""}
        for aet in sugg["ae_titles"]
    ]
    if not ae_titles:
        ae_titles = [{"ae_title": "", "role_label": "Store", "ip_address": "", "port": ports[0] if ports else "", "notes": ""}]

    modality_prefill = {
        "id": None,
        "device_name": sugg["device_name"],
        "modality_type": sugg["modality_type"],
        "manufacturer": "",
        "model": "",
        "location": "",
        "ip_address": sugg["ip_address"],
        "status": "Active",
        "notes": f"Imported from {file.filename}",
        "custom_fields": {},
        "ae_titles": ae_titles,
        "routes": [],
    }

    return templates.TemplateResponse(
        request,
        "import_docx.html",
        base_context(
            request,
            conn,
            active_nav="import",
            extracted=extracted,
            error="",
            modality=modality_prefill,
            field_defs=list_field_definitions(conn),
            destinations=list_destinations(conn),
            modality_types=modality_types,
            modality_statuses=MODALITY_STATUSES,
            route_directions=ROUTE_DIRECTIONS,
        ),
    )


_TOKEN_RE = re.compile(r"^[0-9a-f]{32}$")
_STAGING_TTL_SECONDS = 7200


def _staging_dir() -> Path:
    d = Path(settings.db_path).parent / "import_staging"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_staged_xlsx(content: bytes) -> str:
    staging = _staging_dir()
    cutoff = time.time() - _STAGING_TTL_SECONDS
    for old_file in staging.glob("*.xlsx"):
        if old_file.stat().st_mtime < cutoff:
            old_file.unlink(missing_ok=True)
    token = uuid.uuid4().hex
    (staging / f"{token}.xlsx").write_bytes(content)
    return token


def _load_staged_xlsx(token: str) -> bytes:
    if not _TOKEN_RE.match(token):
        raise ValueError("Invalid import session token.")
    path = _staging_dir() / f"{token}.xlsx"
    if not path.is_file():
        raise ValueError("Import session expired or not found. Please re-upload the .xlsx file.")
    return path.read_bytes()


def _delete_staged_xlsx(token: str) -> None:
    if _TOKEN_RE.match(token):
        (_staging_dir() / f"{token}.xlsx").unlink(missing_ok=True)


def _target_field_options(field_defs: list[dict]) -> list[tuple[str, str]]:
    options = list(CORE_TARGET_FIELDS)
    for fd in field_defs:
        options.append((f"custom:{fd['key']}", f"Custom: {fd['label']}"))
    return options


async def _extract_col_mapping(request: Request) -> dict[int, str]:
    form = await request.form()
    mapping: dict[int, str] = {}
    for key, val in form.items():
        if key.startswith("col_"):
            idx_str = key[4:]
            if idx_str.isdigit() and isinstance(val, str) and val.strip():
                mapping[int(idx_str)] = val.strip()
    return mapping


@router.get("/import/xlsx", response_class=HTMLResponse)
def import_xlsx_page(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "import_xlsx.html",
        base_context(request, conn, active_nav="import", step="upload", error=""),
    )


@router.post("/import/xlsx/upload", response_class=HTMLResponse)
async def import_xlsx_upload(
    request: Request,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(
                request,
                conn,
                active_nav="import",
                step="upload",
                error="Please upload a valid .xlsx Excel workbook.",
            ),
            status_code=400,
        )

    content = await file.read()
    try:
        info = inspect_xlsx_workbook(content)
    except Exception as exc:
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(
                request,
                conn,
                active_nav="import",
                step="upload",
                error=f"Could not parse .xlsx file: {exc}",
            ),
            status_code=400,
        )

    token = _save_staged_xlsx(content)
    field_defs = list_field_definitions(conn)
    suggested = suggest_column_mapping(info["headers"], field_defs)

    return templates.TemplateResponse(
        request,
        "import_xlsx.html",
        base_context(
            request,
            conn,
            active_nav="import",
            step="map",
            error="",
            token=token,
            filename=file.filename,
            info=info,
            mapping=suggested,
            match_mode="update_by_name",
            target_options=_target_field_options(field_defs),
        ),
    )


@router.post("/import/xlsx/preview", response_class=HTMLResponse)
async def import_xlsx_preview(
    request: Request,
    token: str = Form(...),
    filename: str = Form(""),
    sheet_name: str = Form(""),
    header_row: int = Form(1),
    match_mode: str = Form("update_by_name"),
    reload_sheet: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        content = _load_staged_xlsx(token)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(request, conn, active_nav="import", step="upload", error=str(exc)),
            status_code=400,
        )

    field_defs = list_field_definitions(conn)
    target_options = _target_field_options(field_defs)

    try:
        info = inspect_xlsx_workbook(content, sheet_name=sheet_name or None, header_row=header_row)
    except Exception as exc:
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(request, conn, active_nav="import", step="upload", error=str(exc)),
            status_code=400,
        )

    if reload_sheet:
        suggested = suggest_column_mapping(info["headers"], field_defs)
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(
                request,
                conn,
                active_nav="import",
                step="map",
                error="",
                token=token,
                filename=filename,
                info=info,
                mapping=suggested,
                match_mode=match_mode,
                target_options=target_options,
            ),
        )

    col_mapping = await _extract_col_mapping(request)
    if "device_name" not in col_mapping.values():
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(
                request,
                conn,
                active_nav="import",
                step="map",
                error="Please map at least one column to 'Device Name *'.",
                token=token,
                filename=filename,
                info=info,
                mapping=col_mapping,
                match_mode=match_mode,
                target_options=target_options,
            ),
            status_code=400,
        )

    modality_types = list_modality_types(conn)
    preview = preview_xlsx_import(
        conn,
        content,
        sheet_name=info["selected_sheet"],
        header_row=header_row,
        col_mapping=col_mapping,
        match_mode=match_mode,
        modality_types=modality_types,
        field_defs=field_defs,
    )

    return templates.TemplateResponse(
        request,
        "import_xlsx.html",
        base_context(
            request,
            conn,
            active_nav="import",
            step="preview",
            error="",
            token=token,
            filename=filename,
            sheet_name=info["selected_sheet"],
            header_row=header_row,
            match_mode=match_mode,
            col_mapping=col_mapping,
            preview=preview,
        ),
    )


@router.post("/import/xlsx/commit", response_class=HTMLResponse)
async def import_xlsx_commit(
    request: Request,
    token: str = Form(...),
    filename: str = Form(""),
    sheet_name: str = Form(""),
    header_row: int = Form(1),
    match_mode: str = Form("update_by_name"),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        content = _load_staged_xlsx(token)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "import_xlsx.html",
            base_context(request, conn, active_nav="import", step="upload", error=str(exc)),
            status_code=400,
        )

    col_mapping = await _extract_col_mapping(request)
    field_defs = list_field_definitions(conn)
    modality_types = list_modality_types(conn)

    preview = preview_xlsx_import(
        conn,
        content,
        sheet_name=sheet_name,
        header_row=header_row,
        col_mapping=col_mapping,
        match_mode=match_mode,
        modality_types=modality_types,
        field_defs=field_defs,
    )
    counts = commit_xlsx_import(
        conn,
        preview,
        editor_label=get_editor_label(request),
        filename=filename or "import.xlsx",
    )
    _delete_staged_xlsx(token)

    return templates.TemplateResponse(
        request,
        "import_xlsx.html",
        base_context(
            request,
            conn,
            active_nav="import",
            step="done",
            error="",
            filename=filename,
            counts=counts,
        ),
    )


def _save_staged_batch(files: list[tuple[str, bytes]]) -> str:
    staging = _staging_dir()
    cutoff = time.time() - _STAGING_TTL_SECONDS
    for old_file in staging.glob("*.zip"):
        if old_file.stat().st_mtime < cutoff:
            old_file.unlink(missing_ok=True)
    token = uuid.uuid4().hex
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, data in files:
            zf.writestr(path, data)
    (staging / f"{token}.zip").write_bytes(buf.getvalue())
    return token


def _load_staged_batch(token: str) -> list[tuple[str, bytes]]:
    if not _TOKEN_RE.match(token):
        raise ValueError("Invalid import session token.")
    path = _staging_dir() / f"{token}.zip"
    if not path.is_file():
        raise ValueError("Import session expired or not found. Please re-upload your files.")
    with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
        return [(name, zf.read(name)) for name in zf.namelist()]


def _delete_staged_batch(token: str) -> None:
    if _TOKEN_RE.match(token):
        (_staging_dir() / f"{token}.zip").unlink(missing_ok=True)


@router.get("/import/config-sheets", response_class=HTMLResponse)
def import_config_sheets_page(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "import_config_sheets.html",
        base_context(request, conn, active_nav="import", step="upload", error=""),
    )


@router.post("/import/config-sheets/preview", response_class=HTMLResponse)
async def import_config_sheets_preview(
    request: Request,
    files: list[UploadFile] = File(...),
    match_mode: str = Form("update_by_name"),
    skip_templates: str = Form("1"),
    auto_create_fields: str = Form("1"),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    uploads: list[tuple[str, bytes]] = []
    for f in files:
        if f.filename:
            uploads.append((f.filename, await f.read()))

    try:
        extracted = extract_xlsx_files_from_uploads(uploads)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "import_config_sheets.html",
            base_context(request, conn, active_nav="import", step="upload", error=str(exc)),
            status_code=400,
        )

    token = _save_staged_batch(extracted)
    source_name = uploads[0][0] if len(uploads) == 1 else f"{len(uploads)} uploaded files"
    preview = preview_config_sheet_batch(
        conn,
        extracted,
        match_mode=match_mode,
        skip_templates=(skip_templates == "1"),
        modality_types=list_modality_types(conn),
        field_defs=list_field_definitions(conn),
    )

    return templates.TemplateResponse(
        request,
        "import_config_sheets.html",
        base_context(
            request,
            conn,
            active_nav="import",
            step="preview",
            error="",
            token=token,
            source_name=source_name,
            match_mode=match_mode,
            skip_templates=(skip_templates == "1"),
            auto_create_fields=(auto_create_fields == "1"),
            preview=preview,
        ),
    )


@router.post("/import/config-sheets/commit", response_class=HTMLResponse)
def import_config_sheets_commit(
    request: Request,
    token: str = Form(...),
    source_name: str = Form("config_sheets"),
    match_mode: str = Form("update_by_name"),
    skip_templates: str = Form("1"),
    auto_create_fields: str = Form("1"),
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    try:
        extracted = _load_staged_batch(token)
    except ValueError as exc:
        return templates.TemplateResponse(
            request,
            "import_config_sheets.html",
            base_context(request, conn, active_nav="import", step="upload", error=str(exc)),
            status_code=400,
        )

    preview = preview_config_sheet_batch(
        conn,
        extracted,
        match_mode=match_mode,
        skip_templates=(skip_templates == "1"),
        modality_types=list_modality_types(conn),
        field_defs=list_field_definitions(conn),
    )
    counts = commit_config_sheet_batch(
        conn,
        preview,
        editor_label=get_editor_label(request),
        source_name=source_name,
        auto_create_fields=(auto_create_fields == "1"),
    )
    _delete_staged_batch(token)

    return templates.TemplateResponse(
        request,
        "import_config_sheets.html",
        base_context(
            request,
            conn,
            active_nav="import",
            step="done",
            error="",
            source_name=source_name,
            counts=counts,
        ),
    )
