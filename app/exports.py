import csv
import io
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.styles import Font, PatternFill


def _format_ae_titles(ae_titles: list[dict[str, Any]]) -> str:
    parts = []
    for ae in ae_titles:
        label = f" ({ae['role_label']})" if ae.get("role_label") else ""
        endpoint = ""
        if ae.get("ip_address") or ae.get("port"):
            ip = ae.get("ip_address") or ""
            port = f":{ae['port']}" if ae.get("port") else ""
            endpoint = f" [{ip}{port}]"
        parts.append(f"{ae['ae_title']}{label}{endpoint}")
    return "; ".join(parts)


def _format_routes(routes: list[dict[str, Any]]) -> str:
    parts = []
    for r in routes:
        dest = r.get("destination_name") or ""
        direction = r.get("direction") or "Send"
        parts.append(f"{direction} -> {dest}")
    return "; ".join(parts)


def export_csv(modalities: list[dict[str, Any]], field_defs: list[dict[str, Any]]) -> str:
    """Export modalities, AE titles, routes, and active custom fields to CSV."""
    output = io.StringIO()
    writer = csv.writer(output)

    custom_headers = [f["label"] for f in field_defs]
    writer.writerow(
        [
            "ID",
            "Device Name",
            "Modality Type",
            "Manufacturer",
            "Model",
            "Location",
            "Primary IP",
            "Status",
            "AE Titles",
            "Routes",
            "Notes",
            *custom_headers,
            "Updated At",
        ]
    )

    for m in modalities:
        cf = m.get("custom_fields") or {}
        custom_vals = [cf.get(f["key"], "") for f in field_defs]
        writer.writerow(
            [
                m["id"],
                m["device_name"],
                m["modality_type"],
                m["manufacturer"],
                m["model"],
                m["location"],
                m["ip_address"],
                m["status"],
                _format_ae_titles(m.get("ae_titles", [])),
                _format_routes(m.get("routes", [])),
                m["notes"],
                *custom_vals,
                m["updated_at"],
            ]
        )

    return output.getvalue()


def _style_header(ws: Any) -> None:
    fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
    ws.freeze_panes = "A2"


def _autofit(ws: Any) -> None:
    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val = str(cell.value or "")
            if len(val) > max_len:
                max_len = len(val)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 45)


def export_xlsx(
    modalities: list[dict[str, Any]],
    destinations: list[dict[str, Any]],
    field_defs: list[dict[str, Any]],
) -> bytes:
    """Export a multi-sheet Excel workbook (Modalities, AE Titles, Routes, Destinations)."""
    wb = Workbook()

    # Sheet 1: Modalities
    ws_mod = wb.active
    if ws_mod is None:
        raise RuntimeError("Workbook has no active worksheet")
    ws_mod.title = "Modalities"
    custom_headers = [f["label"] for f in field_defs]
    ws_mod.append(
        [
            "ID",
            "Device Name",
            "Type",
            "Manufacturer",
            "Model",
            "Location",
            "Primary IP",
            "Status",
            "AE Titles",
            "Notes",
            *custom_headers,
            "Updated At",
        ]
    )
    for m in modalities:
        cf = m.get("custom_fields") or {}
        ws_mod.append(
            [
                m["id"],
                m["device_name"],
                m["modality_type"],
                m["manufacturer"],
                m["model"],
                m["location"],
                m["ip_address"],
                m["status"],
                _format_ae_titles(m.get("ae_titles", [])),
                m["notes"],
                *[cf.get(f["key"], "") for f in field_defs],
                m["updated_at"],
            ]
        )
    _style_header(ws_mod)
    _autofit(ws_mod)

    # Sheet 2: AE Titles
    ws_ae = wb.create_sheet("AE Titles")
    ws_ae.append(["Modality ID", "Device Name", "AE Title", "Role", "IP Override", "Port", "Notes"])
    for m in modalities:
        for ae in m.get("ae_titles", []):
            ws_ae.append(
                [
                    m["id"],
                    m["device_name"],
                    ae["ae_title"],
                    ae.get("role_label", ""),
                    ae.get("ip_address", ""),
                    ae.get("port") or "",
                    ae.get("notes", ""),
                ]
            )
    _style_header(ws_ae)
    _autofit(ws_ae)

    # Sheet 3: Routes
    ws_rt = wb.create_sheet("Routes")
    ws_rt.append(["Modality ID", "Device Name", "Source AE Title", "Direction", "Destination", "Notes"])
    for m in modalities:
        for rt in m.get("routes", []):
            ws_rt.append(
                [
                    m["id"],
                    m["device_name"],
                    rt.get("ae_title") or "",
                    rt.get("direction", "Send"),
                    rt.get("destination_name", ""),
                    rt.get("notes", ""),
                ]
            )
    _style_header(ws_rt)
    _autofit(ws_rt)

    # Sheet 4: Destinations
    ws_dst = wb.create_sheet("Destinations")
    ws_dst.append(["ID", "Name", "Type", "AE Title", "IP Address", "Port", "Notes"])
    for d in destinations:
        ws_dst.append(
            [
                d["id"],
                d["name"],
                d["dest_type"],
                d["ae_title"],
                d["ip_address"],
                d["port"] or "",
                d["notes"],
            ]
        )
    _style_header(ws_dst)
    _autofit(ws_dst)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def get_config_sheet_template_path(db_path: str) -> Path:
    return Path(db_path).parent / "config_sheet_template.xlsx"


def _build_config_placeholders(
    modality: dict[str, Any], field_defs: list[dict[str, Any]]
) -> dict[str, str]:
    ae_titles = modality.get("ae_titles") or []
    routes = modality.get("routes") or []
    primary_ae = ae_titles[0] if ae_titles else {}
    pacs_dest = next(
        (r.get("destination_name", "") for r in routes if "pacs" in str(r.get("dest_type", "")).lower() or r.get("direction") == "Send"),
        "",
    )
    mwl_dest = next(
        (r.get("destination_name", "") for r in routes if r.get("direction") == "MWL"),
        "",
    )
    cf = modality.get("custom_fields") or {}
    mapping: dict[str, str] = {
        "device_name": str(modality.get("device_name") or ""),
        "modality_type": str(modality.get("modality_type") or ""),
        "manufacturer": str(modality.get("manufacturer") or ""),
        "model": str(modality.get("model") or ""),
        "location": str(modality.get("location") or ""),
        "ip_address": str(modality.get("ip_address") or ""),
        "status": str(modality.get("status") or ""),
        "notes": str(modality.get("notes") or ""),
        "ae_title": str(primary_ae.get("ae_title") or ""),
        "port": str(primary_ae.get("port") or ""),
        "ae_titles": _format_ae_titles(ae_titles),
        "routes": _format_routes(routes),
        "pacs_destination": str(pacs_dest),
        "mwl_destination": str(mwl_dest),
        "updated_at": str(modality.get("updated_at") or ""),
    }
    for f in field_defs:
        key = str(f["key"])
        val = cf.get(key, "")
        if f.get("field_type") == "boolean":
            mapping[f"cf.{key}"] = "Yes" if val else "No"
        else:
            mapping[f"cf.{key}"] = str(val or "")
    return mapping


def export_modality_config_sheet(
    modality: dict[str, Any],
    field_defs: list[dict[str, Any]],
    template_path: Path | None = None,
) -> bytes:
    """Export an individual modality configuration sheet (.xlsx), using a custom template if provided."""
    if template_path is not None and template_path.is_file():
        wb = load_workbook(str(template_path))
        placeholders = _build_config_placeholders(modality, field_defs)
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell, Cell) and isinstance(cell.value, str) and "{{" in cell.value:
                        text = cell.value
                        for key, val in placeholders.items():
                            text = text.replace("{{" + key + "}}", val)
                        cell.value = text
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    wb = Workbook()
    ws = wb.active
    if ws is None:
        raise RuntimeError("Workbook has no active worksheet")
    ws.title = "Config Sheet"

    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    section_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=12)
    bold_font = Font(bold=True)

    ws.append([f"DICOM Modality Configuration Sheet — {modality['device_name']}", "", "", "", ""])
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    ws.append([])
    ws.append(["Device Information", ""])
    ws[ws.max_row][0].font = bold_font
    ws[ws.max_row][0].fill = section_fill
    ws[ws.max_row][1].fill = section_fill

    for label, val in (
        ("Device Name", modality.get("device_name", "")),
        ("Modality Type", modality.get("modality_type", "")),
        ("Manufacturer", modality.get("manufacturer", "")),
        ("Model", modality.get("model", "")),
        ("Location", modality.get("location", "")),
        ("Primary IP", modality.get("ip_address", "")),
        ("Status", modality.get("status", "")),
        ("Notes", modality.get("notes", "")),
    ):
        ws.append([label, str(val or "")])
        ws[ws.max_row][0].font = bold_font

    ws.append([])
    ws.append(["DICOM AE Titles", "Role", "Effective IP", "Port", "Notes"])
    for cell in ws[ws.max_row]:
        cell.font = bold_font
        cell.fill = section_fill
    for ae in modality.get("ae_titles") or []:
        eff_ip = ae.get("ip_address") or modality.get("ip_address") or ""
        ws.append(
            [
                ae.get("ae_title", ""),
                ae.get("role_label", ""),
                eff_ip,
                ae.get("port") or "",
                ae.get("notes", ""),
            ]
        )

    ws.append([])
    ws.append(["Routing Direction", "Source AE", "Destination", "Dest AE / Endpoint", "Notes"])
    for cell in ws[ws.max_row]:
        cell.font = bold_font
        cell.fill = section_fill
    for rt in modality.get("routes") or []:
        endpoint = f"{rt.get('dest_ae_title', '')} ({rt.get('dest_ip', '')}:{rt.get('dest_port') or ''})"
        ws.append(
            [
                rt.get("direction", ""),
                rt.get("ae_title") or "Any",
                rt.get("destination_name", ""),
                endpoint,
                rt.get("notes", ""),
            ]
        )

    if field_defs:
        ws.append([])
        ws.append(["Custom Fields", ""])
        ws[ws.max_row][0].font = bold_font
        ws[ws.max_row][0].fill = section_fill
        ws[ws.max_row][1].fill = section_fill
        cf = modality.get("custom_fields") or {}
        for f in field_defs:
            val = cf.get(f["key"], "")
            disp = ("Yes" if val else "No") if f.get("field_type") == "boolean" else str(val or "")
            ws.append([f["label"], disp])
            ws[ws.max_row][0].font = bold_font

    _autofit(ws)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
