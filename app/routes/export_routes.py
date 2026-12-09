import re
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from app.config import settings
from app.deps import base_context, get_db, require_user, templates
from app.exports import (
    export_csv,
    export_modality_config_sheet,
    export_xlsx,
    get_config_sheet_template_path,
)
from app.models import (
    get_modality,
    list_destinations,
    list_field_definitions,
    list_modalities,
)

router = APIRouter(dependencies=[Depends(require_user)])


@router.get("/export/csv")
def download_csv(conn: sqlite3.Connection = Depends(get_db)) -> Response:
    modalities = list_modalities(conn)
    field_defs = list_field_definitions(conn)
    csv_data = export_csv(modalities, field_defs)
    return Response(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="dicomdb_inventory.csv"'},
    )


@router.get("/export/xlsx")
def download_xlsx(conn: sqlite3.Connection = Depends(get_db)) -> Response:
    modalities = list_modalities(conn)
    destinations = list_destinations(conn)
    field_defs = list_field_definitions(conn)
    xlsx_bytes = export_xlsx(modalities, destinations, field_defs)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="dicomdb_inventory.xlsx"'},
    )


@router.get("/export/downtime", response_class=HTMLResponse)
def downtime_binder(
    request: Request,
    conn: sqlite3.Connection = Depends(get_db),
) -> HTMLResponse:
    modalities = list_modalities(conn, status="Active")
    destinations = list_destinations(conn)
    field_defs = list_field_definitions(conn)
    return templates.TemplateResponse(
        request,
        "downtime_print.html",
        base_context(
            request,
            conn,
            active_nav="inventory",
            modalities=modalities,
            destinations=destinations,
            field_defs=field_defs,
        ),
    )


@router.get("/modalities/{modality_id}/config-sheet")
def download_modality_config_sheet(
    modality_id: int,
    conn: sqlite3.Connection = Depends(get_db),
) -> Response:
    modality = get_modality(conn, modality_id)
    if not modality:
        raise HTTPException(status_code=404, detail="Modality not found")
    field_defs = list_field_definitions(conn)
    tpl_path = get_config_sheet_template_path(settings.db_path)
    xlsx_bytes = export_modality_config_sheet(modality, field_defs, template_path=tpl_path)
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(modality["device_name"])).strip("_") or f"modality_{modality_id}"
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_config_sheet.xlsx"'},
    )
