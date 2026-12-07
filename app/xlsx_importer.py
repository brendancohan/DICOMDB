import io
import re
import sqlite3
from typing import Any, Optional

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from app.dicom_utils import validate_ae_title
from app.models import MODALITY_STATUSES, get_modality, record_audit, save_modality

CORE_TARGET_FIELDS: list[tuple[str, str]] = [
    ("device_name", "Device Name *"),
    ("modality_type", "Modality Type"),
    ("manufacturer", "Manufacturer"),
    ("model", "Model"),
    ("location", "Location"),
    ("ip_address", "Primary IP"),
    ("status", "Status"),
    ("notes", "Notes"),
    ("ae_title", "AE Title(s)"),
    ("ae_role", "AE Role"),
    ("ae_ip", "AE IP Override"),
    ("ae_port", "AE Port"),
]

_SYNONYMS: dict[str, set[str]] = {
    "device_name": {"device name", "device", "modality name", "name", "station name", "equipment", "hostname"},
    "modality_type": {"modality type", "type", "modality", "mod type", "mod"},
    "manufacturer": {"manufacturer", "vendor", "make", "mfr"},
    "model": {"model", "model name", "device model"},
    "location": {"location", "site", "room", "department", "dept", "facility", "building"},
    "ip_address": {"primary ip", "ip", "ip address", "ip addr", "host ip"},
    "status": {"status", "state", "active"},
    "notes": {"notes", "note", "comments", "comment", "description", "remarks"},
    "ae_title": {"ae title", "ae titles", "aet", "ae", "called ae", "station ae", "dicom ae"},
    "ae_role": {"ae role", "role", "role label", "service"},
    "ae_ip": {"ae ip", "ae ip override", "ip override"},
    "ae_port": {"ae port", "port", "dicom port", "tcp port"},
}

_AE_EXPORT_RE = re.compile(
    r"^\s*([^\s(\[]+?)"
    r"(?:\s*\(([^)]*)\))?"
    r"(?:\s*\[([^\]]*)\])?"
    r"\s*$"
)


def _cell_to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _normalize_header(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _read_sheet_rows(
    file_bytes: bytes,
    sheet_name: Optional[str] = None,
    header_row: int = 1,
) -> tuple[list[str], str, list[dict[str, Any]], list[list[str]]]:
    if header_row < 1:
        raise ValueError("Header row must be 1 or greater.")

    wb = load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=False)
    if not wb.sheetnames:
        raise ValueError("Workbook contains no sheets.")

    if sheet_name:
        if sheet_name not in wb.sheetnames:
            raise ValueError(f"Sheet '{sheet_name}' not found in workbook.")
        selected_sheet = sheet_name
    else:
        selected_sheet = "Modalities" if "Modalities" in wb.sheetnames else wb.sheetnames[0]

    ws = wb[selected_sheet]
    raw_rows = [
        [_cell_to_str(c) for c in row]
        for row in ws.iter_rows(values_only=True)
    ]

    if header_row > len(raw_rows):
        raise ValueError(f"Header row {header_row} exceeds sheet row count ({len(raw_rows)}).")

    raw_header = raw_rows[header_row - 1]
    last_non_empty = -1
    for idx, val in enumerate(raw_header):
        if val:
            last_non_empty = idx
    if last_non_empty < 0:
        raise ValueError(f"Header row {header_row} in sheet '{selected_sheet}' is empty.")

    col_count = last_non_empty + 1
    data_rows: list[list[str]] = []
    for row in raw_rows[header_row:]:
        padded = (row + [""] * col_count)[:col_count]
        if any(cell != "" for cell in padded):
            data_rows.append(padded)

    headers: list[dict[str, Any]] = []
    for idx in range(col_count):
        name = raw_header[idx] or f"Column {get_column_letter(idx + 1)}"
        sample = next((r[idx] for r in data_rows if r[idx]), "")
        headers.append({"index": idx, "name": name, "sample": sample})

    return wb.sheetnames, selected_sheet, headers, data_rows


def inspect_xlsx_workbook(
    file_bytes: bytes,
    sheet_name: Optional[str] = None,
    header_row: int = 1,
) -> dict[str, Any]:
    """Inspect an .xlsx workbook and return sheet names, headers, row count, and sample rows."""
    sheet_names, selected_sheet, headers, data_rows = _read_sheet_rows(
        file_bytes, sheet_name=sheet_name, header_row=header_row
    )
    return {
        "sheet_names": sheet_names,
        "selected_sheet": selected_sheet,
        "header_row": header_row,
        "headers": headers,
        "total_rows": len(data_rows),
        "sample_rows": data_rows[:5],
    }


def suggest_column_mapping(
    headers: list[dict[str, Any]],
    field_defs: list[dict[str, Any]],
) -> dict[int, str]:
    """Suggest a mapping from column index to DicomDB target field key or custom:<key>."""
    mapping: dict[int, str] = {}
    used_targets: set[str] = set()

    custom_lookup: dict[str, str] = {}
    for fd in field_defs:
        target = f"custom:{fd['key']}"
        custom_lookup[_normalize_header(fd["label"])] = target
        custom_lookup[_normalize_header(fd["key"])] = target

    for h in headers:
        norm = _normalize_header(h["name"])
        if not norm:
            continue
        matched_target: Optional[str] = None
        for key, synonyms in _SYNONYMS.items():
            if norm in synonyms and key not in used_targets:
                matched_target = key
                break
        if not matched_target and norm in custom_lookup:
            candidate = custom_lookup[norm]
            if candidate not in used_targets:
                matched_target = candidate
        if matched_target:
            mapping[h["index"]] = matched_target
            used_targets.add(matched_target)

    return mapping


def _parse_ae_entries(
    ae_cell: str,
    role_cell: str = "",
    ip_cell: str = "",
    port_cell: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse one or more AE Title entries from a cell, supporting DicomDB export format."""
    if not ae_cell.strip():
        return [], []

    tokens = [t.strip() for t in re.split(r"[;,\n]+", ae_cell) if t.strip()]
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []

    for token in tokens:
        m = _AE_EXPORT_RE.match(token)
        if m:
            aet = m.group(1).strip()
            role = (m.group(2) or "").strip() or role_cell.strip()
            endpoint = (m.group(3) or "").strip()
            ep_ip = ip_cell.strip()
            ep_port = port_cell.strip()
            if endpoint:
                if ":" in endpoint:
                    ep_ip, _, ep_port = endpoint.partition(":")
                else:
                    ep_ip = endpoint
            port_val = int(ep_port) if ep_port.strip().isdigit() else None
        else:
            aet = token
            role = role_cell.strip()
            ep_ip = ip_cell.strip()
            port_val = int(port_cell.strip()) if port_cell.strip().isdigit() else None

        ae_errors = validate_ae_title(aet)
        for err in ae_errors:
            warnings.append(f"AE '{aet}': {err}")
        entries.append(
            {
                "ae_title": aet,
                "role_label": role,
                "ip_address": ep_ip.strip(),
                "port": port_val,
                "notes": "",
            }
        )

    return entries, warnings


def preview_xlsx_import(
    conn: sqlite3.Connection,
    file_bytes: bytes,
    sheet_name: str,
    header_row: int,
    col_mapping: dict[int, str],
    match_mode: str,
    modality_types: list[str],
    field_defs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a dry-run preview of all rows to be created, updated, skipped, or errored."""
    if match_mode not in ("update_by_name", "skip_existing", "create_only"):
        match_mode = "update_by_name"

    _, _, _, data_rows = _read_sheet_rows(file_bytes, sheet_name=sheet_name, header_row=header_row)

    existing_rows = conn.execute("SELECT id, device_name FROM modalities").fetchall()
    existing_by_name = {r["device_name"].strip().lower(): r["id"] for r in existing_rows}

    type_lookup = {t.strip().lower(): t.strip() for t in modality_types if t.strip()}
    status_lookup = {s.lower(): s for s in MODALITY_STATUSES}
    valid_custom_keys = {fd["key"] for fd in field_defs}
    mapped_fields = {v for v in col_mapping.values() if v}

    rows_preview: list[dict[str, Any]] = []
    create_count = 0
    update_count = 0
    skip_count = 0
    error_count = 0

    for row_offset, raw_row in enumerate(data_rows, start=header_row + 1):
        core: dict[str, str] = {}
        custom_fields: dict[str, str] = {}

        for col_idx, target in col_mapping.items():
            if not target or col_idx >= len(raw_row):
                continue
            val = raw_row[col_idx].strip()
            if target.startswith("custom:"):
                ckey = target[7:]
                if ckey in valid_custom_keys:
                    custom_fields[ckey] = val
            else:
                core[target] = val

        device_name = core.get("device_name", "").strip()
        if not device_name:
            error_count += 1
            rows_preview.append(
                {
                    "row_num": row_offset,
                    "device_name": "",
                    "action": "error",
                    "error": "Missing Device Name",
                    "warnings": [],
                }
            )
            continue

        warnings: list[str] = []
        raw_type = core.get("modality_type", "").strip()
        if raw_type:
            norm_type = type_lookup.get(raw_type.lower())
            if not norm_type:
                warnings.append(f"Unknown type '{raw_type}', defaulted to OTHER")
                norm_type = "OTHER"
        else:
            norm_type = "OTHER"

        raw_status = core.get("status", "").strip()
        norm_status = status_lookup.get(raw_status.lower(), "Active") if raw_status else "Active"

        ae_entries, ae_warnings = _parse_ae_entries(
            core.get("ae_title", ""),
            core.get("ae_role", ""),
            core.get("ae_ip", ""),
            core.get("ae_port", ""),
        )
        warnings.extend(ae_warnings)

        existing_id = existing_by_name.get(device_name.lower())
        if existing_id is not None and match_mode == "update_by_name":
            action = "update"
            update_count += 1
        elif existing_id is not None and match_mode == "skip_existing":
            action = "skip"
            skip_count += 1
        else:
            action = "create"
            create_count += 1

        rows_preview.append(
            {
                "row_num": row_offset,
                "device_name": device_name,
                "action": action,
                "existing_id": existing_id,
                "error": "",
                "warnings": warnings,
                "data": {
                    "device_name": device_name,
                    "modality_type": norm_type,
                    "manufacturer": core.get("manufacturer", ""),
                    "model": core.get("model", ""),
                    "location": core.get("location", ""),
                    "ip_address": core.get("ip_address", ""),
                    "status": norm_status,
                    "notes": core.get("notes", ""),
                    "custom_fields": custom_fields,
                },
                "ae_titles": ae_entries,
            }
        )

    return {
        "rows": rows_preview,
        "create_count": create_count,
        "update_count": update_count,
        "skip_count": skip_count,
        "error_count": error_count,
        "mapped_fields": mapped_fields,
    }


def commit_xlsx_import(
    conn: sqlite3.Connection,
    preview: dict[str, Any],
    editor_label: str,
    filename: str,
) -> dict[str, int]:
    """Commit a previewed Excel import to the database with audit logging."""
    mapped_fields: set[str] = preview["mapped_fields"]
    created = 0
    updated = 0
    skipped = 0
    errors = 0

    for row in preview["rows"]:
        action = row["action"]
        if action == "error":
            errors += 1
            continue
        if action == "skip":
            skipped += 1
            continue

        if action == "create":
            save_modality(conn, None, row["data"], row["ae_titles"], [], editor_label)
            created += 1
        elif action == "update":
            existing = get_modality(conn, row["existing_id"])
            if not existing:
                save_modality(conn, None, row["data"], row["ae_titles"], [], editor_label)
                created += 1
                continue

            merged_data = {
                "device_name": row["data"]["device_name"],
                "modality_type": (
                    row["data"]["modality_type"]
                    if "modality_type" in mapped_fields
                    else existing["modality_type"]
                ),
                "manufacturer": (
                    row["data"]["manufacturer"]
                    if "manufacturer" in mapped_fields
                    else existing["manufacturer"]
                ),
                "model": (
                    row["data"]["model"]
                    if "model" in mapped_fields
                    else existing["model"]
                ),
                "location": (
                    row["data"]["location"]
                    if "location" in mapped_fields
                    else existing["location"]
                ),
                "ip_address": (
                    row["data"]["ip_address"]
                    if "ip_address" in mapped_fields
                    else existing["ip_address"]
                ),
                "status": (
                    row["data"]["status"]
                    if "status" in mapped_fields
                    else existing["status"]
                ),
                "notes": (
                    row["data"]["notes"]
                    if "notes" in mapped_fields
                    else existing["notes"]
                ),
                "custom_fields": {
                    **(existing.get("custom_fields") or {}),
                    **(row["data"].get("custom_fields") or {}),
                },
            }

            if "ae_title" in mapped_fields and row["ae_titles"]:
                merged_ae_titles = row["ae_titles"]
            else:
                merged_ae_titles = existing.get("ae_titles") or []

            ae_idx_by_id = {
                ae["id"]: idx
                for idx, ae in enumerate(merged_ae_titles)
                if ae.get("id") is not None
            }
            ae_idx_by_name = {
                ae["ae_title"].strip().lower(): idx
                for idx, ae in enumerate(merged_ae_titles)
                if ae.get("ae_title")
            }

            preserved_routes: list[dict[str, Any]] = []
            for rt in existing.get("routes") or []:
                ae_index: Optional[int] = None
                if rt.get("ae_title_id") in ae_idx_by_id:
                    ae_index = ae_idx_by_id[rt["ae_title_id"]]
                elif rt.get("ae_title"):
                    ae_index = ae_idx_by_name.get(rt["ae_title"].strip().lower())
                preserved_routes.append(
                    {
                        "destination_id": rt["destination_id"],
                        "ae_index": ae_index,
                        "direction": rt.get("direction") or "Send",
                        "notes": rt.get("notes") or "",
                    }
                )

            save_modality(
                conn,
                existing["id"],
                merged_data,
                merged_ae_titles,
                preserved_routes,
                editor_label,
            )
            updated += 1

    counts = {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
    }
    record_audit(conn, "xlsx_import", None, filename, "import", editor_label, counts)
    conn.commit()
    return counts
