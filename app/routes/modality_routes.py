import asyncio
import sqlite3
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from app.auth import get_editor_label
from app.config import settings
from app.deps import (
    base_context,
    build_pagination,
    build_sort_url,
    get_db,
    require_standard_user,
    require_user,
    templates,
)
from app.dicom_utils import test_dicom_echo, test_tcp_connection, validate_ae_title
from app.models import (
    MODALITY_STATUSES,
    ROUTE_DIRECTIONS,
    bulk_assign_route,
    bulk_update_modality_status,
    count_modalities,
    create_modality_attachment,
    delete_modality,
    delete_modality_attachment,
    get_modality,
    get_modality_attachment,
    get_setting,
    list_audit_logs,
    list_destinations,
    list_field_definitions,
    list_locations,
    list_modalities,
    list_modality_attachments,
    list_modality_types,
    record_ae_check_result,
    save_modality,
)

router = APIRouter(dependencies=[Depends(require_user)])


class TcpTestRequest(BaseModel):
    host: str
    port: int
    ae_title_id: int | None = None


class EchoTestRequest(BaseModel):
    host: str
    port: int
    called_aet: str
    calling_aet: str | None = None
    ae_title_id: int | None = None


class BulkEchoRequest(BaseModel):
    modality_ids: list[int]
    calling_aet: str | None = None


@router.get("/", response_class=HTMLResponse)
def inventory_page(
    request: Request,
    q: str = "",
    modality_type: str = "",
    status: str = "",
    location: str = "",
    destination_id: str = "",
    connectivity: str = "",
    sort_by: str = "",
    sort_dir: str = "",
    page: str = "1",
    per_page: str = "25",
    bulk_msg: str = "",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    parsed_destination_id = int(destination_id.strip()) if destination_id.strip().isdigit() else None
    query_params = {
        "q": q,
        "modality_type": modality_type,
        "status": status,
        "location": location,
        "destination_id": str(parsed_destination_id) if parsed_destination_id else "",
        "connectivity": connectivity,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
    }
    total = count_modalities(
        conn,
        q=q,
        modality_type=modality_type,
        status=status,
        location=location,
        destination_id=parsed_destination_id,
        connectivity=connectivity,
    )
    pagination = build_pagination(
        total=total,
        page_raw=page,
        per_page_raw=per_page,
        default_per_page=25,
        base_path="/",
        query_params=query_params,
    )
    modalities = list_modalities(
        conn,
        q=q,
        modality_type=modality_type,
        status=status,
        location=location,
        destination_id=parsed_destination_id,
        connectivity=connectivity,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=pagination["per_page"],
        offset=pagination["offset"],
    )
    field_defs = list_field_definitions(conn)
    destinations = list_destinations(conn)
    locations = list_locations(conn)
    return templates.TemplateResponse(
        request,
        "inventory.html",
        base_context(
            request,
            conn,
            active_nav="inventory",
            modalities=modalities,
            pagination=pagination,
            field_defs=field_defs,
            destinations=destinations,
            locations=locations,
            modality_types=list_modality_types(conn),
            modality_statuses=MODALITY_STATUSES,
            route_directions=ROUTE_DIRECTIONS,
            bulk_msg=bulk_msg,
            sort_by=sort_by or "device_name",
            sort_dir=sort_dir.lower() if sort_dir.lower() in ("asc", "desc") else "asc",
            sort_url=lambda col, default_dir="asc": build_sort_url(
                "/",
                {**query_params, "per_page": pagination["per_page"]},
                col,
                sort_by or "device_name",
                sort_dir.lower() if sort_dir.lower() in ("asc", "desc") else "asc",
                default_dir=default_dir,
            ),
            filters={
                "q": q,
                "modality_type": modality_type,
                "status": status,
                "location": location,
                "destination_id": parsed_destination_id or "",
                "connectivity": connectivity,
            },
        ),
    )


@router.get("/modalities/new", response_class=HTMLResponse, dependencies=[Depends(require_standard_user)])
def new_modality_page(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    modality_types = list_modality_types(conn)
    return templates.TemplateResponse(
        request,
        "modality_form.html",
        base_context(
            request,
            conn,
            active_nav="inventory",
            modality={
                "id": None,
                "device_name": "",
                "modality_type": modality_types[0] if modality_types else "OTHER",
                "manufacturer": "",
                "model": "",
                "location": "",
                "ip_address": "",
                "status": "Active",
                "notes": "",
                "custom_fields": {},
                "ae_titles": [{"ae_title": "", "role_label": "Store", "ip_address": "", "port": "", "notes": ""}],
                "routes": [],
            },
            field_defs=list_field_definitions(conn),
            destinations=list_destinations(conn),
            modality_types=modality_types,
            modality_statuses=MODALITY_STATUSES,
            route_directions=ROUTE_DIRECTIONS,
            warnings=[],
        ),
    )


async def _parse_modality_form(request: Request, field_defs: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    form = await request.form()

    custom_fields: dict[str, Any] = {}
    for f in field_defs:
        key = f["key"]
        raw_val = form.get(f"cf_{key}")
        if f["field_type"] == "boolean":
            custom_fields[key] = bool(raw_val)
        else:
            custom_fields[key] = str(raw_val or "").strip()

    data = {
        "device_name": str(form.get("device_name") or ""),
        "modality_type": str(form.get("modality_type") or "OTHER").strip() or "OTHER",
        "manufacturer": str(form.get("manufacturer") or ""),
        "model": str(form.get("model") or ""),
        "location": str(form.get("location") or ""),
        "ip_address": str(form.get("ip_address") or ""),
        "status": str(form.get("status") or "Active"),
        "notes": str(form.get("notes") or ""),
        "custom_fields": custom_fields,
    }

    ae_titles_list = form.getlist("ae_title")
    ae_roles = form.getlist("ae_role_label")
    ae_ips = form.getlist("ae_ip_address")
    ae_ports = form.getlist("ae_port")
    ae_notes = form.getlist("ae_notes")
    ae_titles = []
    for i, aet in enumerate(ae_titles_list):
        ae_titles.append(
            {
                "ae_title": str(aet),
                "role_label": str(ae_roles[i]) if i < len(ae_roles) else "",
                "ip_address": str(ae_ips[i]) if i < len(ae_ips) else "",
                "port": str(ae_ports[i]) if i < len(ae_ports) else "",
                "notes": str(ae_notes[i]) if i < len(ae_notes) else "",
            }
        )

    rt_dests = form.getlist("route_destination_id")
    rt_ae_idx = form.getlist("route_ae_index")
    rt_dirs = form.getlist("route_direction")
    rt_notes = form.getlist("route_notes")
    routes = []
    for i, dest_id in enumerate(rt_dests):
        if not str(dest_id).strip().isdigit():
            continue
        ae_idx_raw = str(rt_ae_idx[i]).strip() if i < len(rt_ae_idx) else ""
        routes.append(
            {
                "destination_id": int(str(dest_id)),
                "ae_index": int(ae_idx_raw) if ae_idx_raw.isdigit() else None,
                "direction": str(rt_dirs[i]) if i < len(rt_dirs) else "Send",
                "notes": str(rt_notes[i]) if i < len(rt_notes) else "",
            }
        )

    return data, ae_titles, routes


@router.post("/modalities/new", dependencies=[Depends(require_standard_user)])
async def create_modality(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    field_defs = list_field_definitions(conn)
    data, ae_titles, routes = await _parse_modality_form(request, field_defs)
    modality_id = save_modality(
        conn,
        modality_id=None,
        data=data,
        ae_titles=ae_titles,
        routes=routes,
        editor_label=get_editor_label(request),
    )
    return RedirectResponse(url=f"/modalities/{modality_id}", status_code=303)


@router.get("/modalities/{modality_id}", response_class=HTMLResponse)
def modality_detail(
    modality_id: int,
    request: Request,
    attachment_msg: str = "",
    attachment_err: str = "",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    modality = get_modality(conn, modality_id)
    if not modality:
        raise HTTPException(status_code=404, detail="Modality not found")
    field_defs = list_field_definitions(conn)
    sections: dict[str, list[dict[str, Any]]] = {}
    for f in field_defs:
        sections.setdefault(f["section"] or "General", []).append(f)

    ae_warnings = {}
    for ae in modality["ae_titles"]:
        issues = validate_ae_title(ae["ae_title"])
        if issues:
            ae_warnings[ae["id"]] = issues

    recent_audit = list_audit_logs(
        conn, entity_type="modality", entity_id=modality_id, limit=10
    )

    return templates.TemplateResponse(
        request,
        "modality_detail.html",
        base_context(
            request,
            conn,
            active_nav="inventory",
            modality=modality,
            sections=sections,
            ae_warnings=ae_warnings,
            recent_audit=recent_audit,
            attachments=list_modality_attachments(conn, modality_id),
            attachment_msg=attachment_msg,
            attachment_err=attachment_err,
            default_calling_aet=get_setting(conn, "calling_aet", settings.calling_aet),
        ),
    )


_ALLOWED_ATTACHMENT_EXTS = {
    ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".csv",
    ".txt", ".md", ".png", ".jpg", ".jpeg", ".svg", ".zip",
}
_MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024


def _attachments_dir() -> Path:
    d = Path(settings.db_path).parent / "attachments"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.post("/modalities/{modality_id}/attachments", dependencies=[Depends(require_standard_user)])
async def upload_modality_attachment(
    modality_id: int,
    request: Request,
    file: UploadFile = File(...),
    description: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    modality = get_modality(conn, modality_id)
    if not modality:
        raise HTTPException(status_code=404, detail="Modality not found")

    orig_name = Path(file.filename or "attachment").name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_ATTACHMENT_EXTS:
        return RedirectResponse(
            url=f"/modalities/{modality_id}?attachment_err={quote_plus('Unsupported file type. Allowed: PDF, Office, CSV, TXT, PNG/JPG/SVG, ZIP.')}#attachments",
            status_code=303,
        )

    content = await file.read()
    if not content:
        return RedirectResponse(
            url=f"/modalities/{modality_id}?attachment_err={quote_plus('Uploaded file is empty.')}#attachments",
            status_code=303,
        )
    if len(content) > _MAX_ATTACHMENT_BYTES:
        return RedirectResponse(
            url=f"/modalities/{modality_id}?attachment_err={quote_plus('File exceeds 15 MB limit.')}#attachments",
            status_code=303,
        )

    stored_name = f"{modality_id}_{uuid.uuid4().hex}{ext}"
    (_attachments_dir() / stored_name).write_bytes(content)
    create_modality_attachment(
        conn,
        modality_id=modality_id,
        modality_name=str(modality["device_name"]),
        original_filename=orig_name,
        stored_filename=stored_name,
        content_type=file.content_type or "application/octet-stream",
        size_bytes=len(content),
        description=description,
        editor_label=get_editor_label(request),
    )
    return RedirectResponse(
        url=f"/modalities/{modality_id}?attachment_msg={quote_plus(f'Uploaded {orig_name}.')}#attachments",
        status_code=303,
    )


@router.get("/modalities/{modality_id}/attachments/{attachment_id}")
def download_modality_attachment(
    modality_id: int,
    attachment_id: int,
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    att = get_modality_attachment(conn, attachment_id)
    if not att or att["modality_id"] != modality_id:
        raise HTTPException(status_code=404, detail="Attachment not found")
    path = _attachments_dir() / att["stored_filename"]
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Attachment file missing on disk")
    safe_name = att["original_filename"].replace('"', "_")
    return Response(
        content=path.read_bytes(),
        media_type=att["content_type"] or "application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/modalities/{modality_id}/attachments/{attachment_id}/delete", dependencies=[Depends(require_standard_user)])
def remove_modality_attachment(
    modality_id: int,
    attachment_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    modality = get_modality(conn, modality_id)
    if not modality:
        raise HTTPException(status_code=404, detail="Modality not found")
    att = get_modality_attachment(conn, attachment_id)
    if not att or att["modality_id"] != modality_id:
        raise HTTPException(status_code=404, detail="Attachment not found")
    stored = delete_modality_attachment(
        conn,
        attachment_id=attachment_id,
        modality_name=str(modality["device_name"]),
        editor_label=get_editor_label(request),
    )
    if stored:
        path = _attachments_dir() / stored
        if path.is_file():
            path.unlink()
    return RedirectResponse(
        url=f"/modalities/{modality_id}?attachment_msg={quote_plus('Attachment deleted.')}#attachments",
        status_code=303,
    )


@router.get("/modalities/{modality_id}/clone", response_class=HTMLResponse, dependencies=[Depends(require_standard_user)])
def clone_modality_page(
    modality_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    modality = get_modality(conn, modality_id)
    if not modality:
        raise HTTPException(status_code=404, detail="Modality not found")
    modality["id"] = None
    modality["device_name"] = f"{modality['device_name']} (Copy)"
    modality["ip_address"] = ""
    modality["ae_titles"] = [
        {
            "ae_title": "",
            "role_label": ae.get("role_label", ""),
            "ip_address": "",
            "port": ae.get("port") or "",
            "notes": ae.get("notes", ""),
        }
        for ae in modality["ae_titles"]
    ] or [{"ae_title": "", "role_label": "Store", "ip_address": "", "port": "", "notes": ""}]
    modality_types = list_modality_types(conn)
    if modality["modality_type"] and modality["modality_type"] not in modality_types:
        modality_types.append(modality["modality_type"])
    return templates.TemplateResponse(
        request,
        "modality_form.html",
        base_context(
            request,
            conn,
            active_nav="inventory",
            modality=modality,
            field_defs=list_field_definitions(conn),
            destinations=list_destinations(conn),
            modality_types=modality_types,
            modality_statuses=MODALITY_STATUSES,
            route_directions=ROUTE_DIRECTIONS,
            warnings=[],
        ),
    )


@router.get("/modalities/{modality_id}/edit", response_class=HTMLResponse, dependencies=[Depends(require_standard_user)])
def edit_modality_page(
    modality_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    modality = get_modality(conn, modality_id)
    if not modality:
        raise HTTPException(status_code=404, detail="Modality not found")
    if not modality["ae_titles"]:
        modality["ae_titles"] = [{"ae_title": "", "role_label": "Store", "ip_address": "", "port": "", "notes": ""}]
    modality_types = list_modality_types(conn)
    if modality["modality_type"] and modality["modality_type"] not in modality_types:
        modality_types.append(modality["modality_type"])
    return templates.TemplateResponse(
        request,
        "modality_form.html",
        base_context(
            request,
            conn,
            active_nav="inventory",
            modality=modality,
            field_defs=list_field_definitions(conn),
            destinations=list_destinations(conn),
            modality_types=modality_types,
            modality_statuses=MODALITY_STATUSES,
            route_directions=ROUTE_DIRECTIONS,
            warnings=[],
        ),
    )


@router.post("/modalities/{modality_id}/edit", dependencies=[Depends(require_standard_user)])
async def update_modality(
    modality_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    if not get_modality(conn, modality_id):
        raise HTTPException(status_code=404, detail="Modality not found")
    field_defs = list_field_definitions(conn)
    data, ae_titles, routes = await _parse_modality_form(request, field_defs)
    save_modality(
        conn,
        modality_id=modality_id,
        data=data,
        ae_titles=ae_titles,
        routes=routes,
        editor_label=get_editor_label(request),
    )
    return RedirectResponse(url=f"/modalities/{modality_id}", status_code=303)


@router.post("/modalities/{modality_id}/delete", dependencies=[Depends(require_standard_user)])
def remove_modality(
    modality_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    delete_modality(conn, modality_id, get_editor_label(request))
    return RedirectResponse(url="/", status_code=303)


@router.post("/modalities/bulk-status", dependencies=[Depends(require_standard_user)])
async def bulk_status_update(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    form = await request.form()
    modality_ids = [int(str(x)) for x in form.getlist("modality_ids") if str(x).strip().isdigit()]
    new_status = str(form.get("status") or "").strip()
    if not modality_ids:
        return RedirectResponse(url="/?bulk_msg=No+modalities+selected.", status_code=303)
    try:
        updated = bulk_update_modality_status(conn, modality_ids, new_status, get_editor_label(request))
        msg = f"Updated status to '{new_status}' for {updated} modality(ies)."
    except ValueError as exc:
        msg = str(exc)
    return RedirectResponse(url=f"/?bulk_msg={quote_plus(msg)}", status_code=303)


@router.post("/modalities/bulk-route", dependencies=[Depends(require_standard_user)])
async def bulk_route_assign(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    form = await request.form()
    modality_ids = [int(str(x)) for x in form.getlist("modality_ids") if str(x).strip().isdigit()]
    dest_raw = str(form.get("destination_id") or "").strip()
    direction = str(form.get("direction") or "Send").strip()
    notes = str(form.get("notes") or "")
    if not modality_ids or not dest_raw.isdigit():
        return RedirectResponse(
            url="/?bulk_msg=Select+at+least+one+modality+and+a+destination.",
            status_code=303,
        )
    try:
        added, skipped = bulk_assign_route(
            conn,
            modality_ids=modality_ids,
            destination_id=int(dest_raw),
            direction=direction,
            notes=notes,
            editor_label=get_editor_label(request),
        )
        msg = f"Assigned route to {added} modality(ies) ({skipped} already had this route)."
    except ValueError as exc:
        msg = str(exc)
    return RedirectResponse(url=f"/?bulk_msg={quote_plus(msg)}", status_code=303)


@router.post("/api/test-tcp")
async def api_test_tcp(
    payload: TcpTestRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    result = await asyncio.to_thread(test_tcp_connection, payload.host, payload.port)
    if payload.ae_title_id is not None:
        checked_at = record_ae_check_result(
            conn,
            payload.ae_title_id,
            "tcp",
            bool(result.get("ok")),
            str(result.get("message") or ""),
        )
        result["checked_at"] = checked_at
    return JSONResponse(result)


@router.post("/api/test-echo")
async def api_test_echo(
    payload: EchoTestRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    calling_aet = (payload.calling_aet or "").strip() or get_setting(
        conn, "calling_aet", settings.calling_aet
    )
    issues = validate_ae_title(calling_aet)
    if issues:
        return JSONResponse(
            {"ok": False, "status": None, "latency_ms": None, "message": f"Invalid Calling AET: {' '.join(issues)}"}
        )
    result = await asyncio.to_thread(
        test_dicom_echo,
        payload.host,
        payload.port,
        payload.called_aet,
        calling_aet,
    )
    if payload.ae_title_id is not None:
        checked_at = record_ae_check_result(
            conn,
            payload.ae_title_id,
            "echo",
            bool(result.get("ok")),
            str(result.get("message") or ""),
        )
        result["checked_at"] = checked_at
    return JSONResponse(result)


@router.post("/api/bulk-echo")
async def api_bulk_echo(
    payload: BulkEchoRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> JSONResponse:
    calling_aet = (payload.calling_aet or "").strip() or get_setting(
        conn, "calling_aet", settings.calling_aet
    )
    issues = validate_ae_title(calling_aet)
    if issues:
        return JSONResponse(
            {"ok": False, "message": f"Invalid Calling AET: {' '.join(issues)}"},
            status_code=400,
        )

    targets: list[tuple[int, int, str, str, int]] = []
    skipped_count = 0
    for mod_id in dict.fromkeys(payload.modality_ids):
        mod = get_modality(conn, mod_id)
        if not mod:
            continue
        for ae in mod["ae_titles"]:
            eff_ip = (ae.get("ip_address") or mod.get("ip_address") or "").strip()
            port = ae.get("port")
            if not eff_ip or not port:
                skipped_count += 1
                continue
            targets.append((mod_id, int(ae["id"]), str(ae["ae_title"]), eff_ip, int(port)))

    sem = asyncio.Semaphore(10)

    async def _run_one(target: tuple[int, int, str, str, int]) -> dict[str, Any]:
        mod_id, ae_id, called_aet, host, port = target
        async with sem:
            res = await asyncio.to_thread(test_dicom_echo, host, port, called_aet, calling_aet)
        return {
            "modality_id": mod_id,
            "ae_title_id": ae_id,
            "ae_title": called_aet,
            "ok": bool(res.get("ok")),
            "message": str(res.get("message") or ""),
        }

    results = list(await asyncio.gather(*[_run_one(t) for t in targets]))
    ok_count = 0
    fail_count = 0
    for item in results:
        checked_at = record_ae_check_result(
            conn,
            int(item["ae_title_id"]),
            "echo",
            bool(item["ok"]),
            str(item["message"]),
        )
        item["checked_at"] = checked_at
        if item["ok"]:
            ok_count += 1
        else:
            fail_count += 1

    return JSONResponse(
        {
            "ok": True,
            "ok_count": ok_count,
            "fail_count": fail_count,
            "skipped_count": skipped_count,
            "results": results,
        }
    )
