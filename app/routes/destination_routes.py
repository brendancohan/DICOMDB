import sqlite3

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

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
from app.models import (
    DESTINATION_TYPES,
    count_destinations,
    delete_destination,
    get_destination,
    get_destination_modalities,
    get_setting,
    list_destinations,
    save_destination,
)

router = APIRouter(dependencies=[Depends(require_user)])


@router.get("/destinations", response_class=HTMLResponse)
def destinations_page(
    request: Request,
    q: str = "",
    dest_type: str = "",
    has_routes: str = "",
    sort_by: str = "",
    sort_dir: str = "",
    page: str = "1",
    per_page: str = "25",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    query_params = {
        "q": q,
        "dest_type": dest_type,
        "has_routes": has_routes,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
    }
    total = count_destinations(conn, q=q, dest_type=dest_type, has_routes=has_routes)
    pagination = build_pagination(
        total=total,
        page_raw=page,
        per_page_raw=per_page,
        default_per_page=25,
        base_path="/destinations",
        query_params=query_params,
    )
    destinations = list_destinations(
        conn,
        q=q,
        dest_type=dest_type,
        has_routes=has_routes,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=pagination["per_page"],
        offset=pagination["offset"],
    )
    active_sort = sort_by or "name"
    active_dir = sort_dir.lower() if sort_dir.lower() in ("asc", "desc") else "asc"
    return templates.TemplateResponse(
        request,
        "destinations.html",
        base_context(
            request,
            conn,
            active_nav="destinations",
            destinations=destinations,
            pagination=pagination,
            dest_types=DESTINATION_TYPES,
            sort_by=active_sort,
            sort_dir=active_dir,
            sort_url=lambda col, default_dir="asc": build_sort_url(
                "/destinations",
                {**query_params, "per_page": pagination["per_page"]},
                col,
                active_sort,
                active_dir,
                default_dir=default_dir,
            ),
            filters={"q": q, "dest_type": dest_type, "has_routes": has_routes},
        ),
    )


@router.post("/destinations", dependencies=[Depends(require_standard_user)])
def create_destination(
    request: Request,
    name: str = Form(...),
    dest_type: str = Form("PACS"),
    ae_title: str = Form(""),
    ip_address: str = Form(""),
    port: str = Form(""),
    notes: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    save_destination(
        conn,
        dest_id=None,
        data={
            "name": name,
            "dest_type": dest_type,
            "ae_title": ae_title,
            "ip_address": ip_address,
            "port": port,
            "notes": notes,
        },
        editor_label=get_editor_label(request),
    )
    return RedirectResponse(url="/destinations", status_code=303)


@router.get("/destinations/{dest_id}", response_class=HTMLResponse)
def destination_detail(
    dest_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    dest = get_destination(conn, dest_id)
    if not dest:
        raise HTTPException(status_code=404, detail="Destination not found")
    routed_modalities = get_destination_modalities(conn, dest_id)
    return templates.TemplateResponse(
        request,
        "destination_detail.html",
        base_context(
            request,
            conn,
            active_nav="destinations",
            dest=dest,
            routed_modalities=routed_modalities,
            dest_types=DESTINATION_TYPES,
            default_calling_aet=get_setting(conn, "calling_aet", settings.calling_aet),
        ),
    )


@router.post("/destinations/{dest_id}/edit", dependencies=[Depends(require_standard_user)])
def edit_destination(
    dest_id: int,
    request: Request,
    name: str = Form(...),
    dest_type: str = Form("PACS"),
    ae_title: str = Form(""),
    ip_address: str = Form(""),
    port: str = Form(""),
    notes: str = Form(""),
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    save_destination(
        conn,
        dest_id=dest_id,
        data={
            "name": name,
            "dest_type": dest_type,
            "ae_title": ae_title,
            "ip_address": ip_address,
            "port": port,
            "notes": notes,
        },
        editor_label=get_editor_label(request),
    )
    return RedirectResponse(url=f"/destinations/{dest_id}", status_code=303)


@router.post("/destinations/{dest_id}/delete", dependencies=[Depends(require_standard_user)])
def remove_destination(
    dest_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> RedirectResponse:
    delete_destination(conn, dest_id, get_editor_label(request))
    return RedirectResponse(url="/destinations", status_code=303)
