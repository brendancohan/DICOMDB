import csv
import io
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from app.deps import base_context, build_pagination, build_sort_url, get_db, require_user, templates
from app.models import count_audit_logs, list_audit_logs

router = APIRouter(dependencies=[Depends(require_user)])


@router.get("/audit", response_class=HTMLResponse)
def audit_page(
    request: Request,
    entity_type: str = "",
    entity_id: str = "",
    action: str = "",
    q: str = "",
    sort_by: str = "",
    sort_dir: str = "",
    page: str = "1",
    per_page: str = "50",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    parsed_entity_id = int(entity_id.strip()) if entity_id.strip().isdigit() else None
    query_params = {
        "q": q,
        "entity_type": entity_type,
        "entity_id": str(parsed_entity_id) if parsed_entity_id is not None else "",
        "action": action,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
    }
    total = count_audit_logs(
        conn,
        entity_type=entity_type,
        action=action,
        q=q,
        entity_id=parsed_entity_id,
    )
    pagination = build_pagination(
        total=total,
        page_raw=page,
        per_page_raw=per_page,
        default_per_page=50,
        base_path="/audit",
        query_params=query_params,
    )
    logs = list_audit_logs(
        conn,
        entity_type=entity_type,
        action=action,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=pagination["per_page"],
        offset=pagination["offset"],
        entity_id=parsed_entity_id,
    )
    active_sort = sort_by or "timestamp"
    active_dir = sort_dir.lower() if sort_dir.lower() in ("asc", "desc") else "desc"
    return templates.TemplateResponse(
        request,
        "audit.html",
        base_context(
            request,
            conn,
            active_nav="audit",
            logs=logs,
            pagination=pagination,
            entity_type=entity_type,
            entity_id=parsed_entity_id,
            action=action,
            q=q,
            sort_by=active_sort,
            sort_dir=active_dir,
            sort_url=lambda col, default_dir="desc": build_sort_url(
                "/audit",
                {**query_params, "per_page": pagination["per_page"]},
                col,
                active_sort,
                active_dir,
                default_dir=default_dir,
            ),
        ),
    )


@router.get("/audit/export")
def export_audit_csv(
    entity_type: str = "",
    entity_id: str = "",
    action: str = "",
    q: str = "",
    sort_by: str = "",
    sort_dir: str = "",
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    parsed_entity_id = int(entity_id.strip()) if entity_id.strip().isdigit() else None
    logs = list_audit_logs(
        conn,
        entity_type=entity_type,
        action=action,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=10000,
        offset=0,
        entity_id=parsed_entity_id,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Timestamp", "User", "Entity Type", "Entity ID", "Entity Name", "Action", "Changes"])
    for log in logs:
        writer.writerow(
            [
                log["timestamp"],
                log["editor_label"],
                log["entity_type"],
                log["entity_id"] or "",
                log["entity_name"],
                log["action"],
                log["changes_json"],
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="dicomdb_audit_log.csv"'},
    )
