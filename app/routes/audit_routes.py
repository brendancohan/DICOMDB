import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.deps import base_context, build_pagination, get_db, require_user, templates
from app.models import count_audit_logs, list_audit_logs

router = APIRouter(dependencies=[Depends(require_user)])


@router.get("/audit", response_class=HTMLResponse)
def audit_page(
    request: Request,
    entity_type: str = "",
    entity_id: str = "",
    action: str = "",
    q: str = "",
    page: str = "1",
    per_page: str = "50",
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    parsed_entity_id = int(entity_id.strip()) if entity_id.strip().isdigit() else None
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
        query_params={
            "q": q,
            "entity_type": entity_type,
            "entity_id": str(parsed_entity_id) if parsed_entity_id is not None else "",
            "action": action,
        },
    )
    logs = list_audit_logs(
        conn,
        entity_type=entity_type,
        action=action,
        q=q,
        limit=pagination["per_page"],
        offset=pagination["offset"],
        entity_id=parsed_entity_id,
    )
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
        ),
    )
