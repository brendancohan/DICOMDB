import io
import re
import sqlite3
import zipfile
from pathlib import Path
from typing import Any, Optional

from openpyxl import load_workbook

from app.dicom_utils import validate_ae_title
from app.models import (
    create_field_definition,
    get_modality,
    list_destinations,
    list_field_definitions,
    record_audit,
    save_destination,
    save_modality,
)

_TYPE_ALIASES: dict[str, str] = {
    "MRI": "MR",
    "PET": "PT",
    "MAMMO": "MG",
    "DEXA": "DX",
}

_EXTRA_FIELD_SPECS: dict[str, tuple[str, str]] = {
    "subnet": ("Subnet", "Network"),
    "gateway": ("Gateway", "Network"),
    "address": ("Site Address", "General"),
    "serial_number": ("Serial Number", "General"),
    "mac_address": ("MAC Address", "Network"),
    "switch_port": ("Switch Port", "Network"),
    "wall_jack": ("Wall Jack", "Network"),
}

_GENERIC_FOLDERS = {"all templates", "templates", "template"}


def _cell_to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def extract_xlsx_files_from_uploads(uploads: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """Extract (source_path, file_bytes) pairs from uploaded .xlsx and/or .zip files."""
    extracted: list[tuple[str, bytes]] = []
    for filename, content in uploads:
        lower = (filename or "").lower()
        if lower.endswith(".xlsx"):
            if not Path(filename).name.startswith("~$"):
                extracted.append((filename, content))
        elif lower.endswith(".zip"):
            try:
                zf = zipfile.ZipFile(io.BytesIO(content))
            except zipfile.BadZipFile as exc:
                raise ValueError(f"Invalid .zip archive '{filename}': {exc}") from exc
            with zf:
                for member in sorted(zf.namelist()):
                    if member.endswith("/") or "__MACOSX/" in member:
                        continue
                    base = Path(member).name
                    if base.startswith("~$"):
                        continue
                    if member.lower().endswith(".xlsx"):
                        extracted.append((member, zf.read(member)))
    if not extracted:
        raise ValueError("No .xlsx files found in the uploaded file(s).")
    return extracted


def _normalize_modality_type(raw_type: str, modality_types: list[str]) -> tuple[str, Optional[str]]:
    cleaned = raw_type.strip()
    if not cleaned:
        return "OTHER", None

    type_lookup = {t.strip().lower(): t.strip() for t in modality_types if t.strip()}
    if cleaned.lower() in type_lookup:
        return type_lookup[cleaned.lower()], None

    stripped = re.sub(r"\d+$", "", cleaned).strip()
    if stripped.lower() in type_lookup:
        return type_lookup[stripped.lower()], None

    alias = _TYPE_ALIASES.get(stripped.upper())
    if alias and alias.lower() in type_lookup:
        return type_lookup[alias.lower()], None

    return "OTHER", f"Unknown type '{cleaned}', defaulted to OTHER"


def _split_make_model(raw: str) -> tuple[str, str]:
    cleaned = raw.strip()
    if not cleaned:
        return "", ""
    parts = cleaned.split(None, 1)
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1]


def _derive_device_name_and_location(source_path: str) -> tuple[str, str]:
    p = Path(source_path)
    device_name = p.stem.strip()
    parent_name = p.parent.name.strip() if p.parent and p.parent.name else ""
    if parent_name.lower() in _GENERIC_FOLDERS or parent_name in (".", ""):
        location = ""
    else:
        location = parent_name
    return device_name, location


def _classify_destination(label: str, is_worklist: bool = False) -> tuple[str, str]:
    if is_worklist or "worklist" in label.lower():
        return "Worklist", "MWL"
    lower = label.lower()
    if "icad" in lower or "volpara" in lower or "ai" in lower:
        return "AI", "Send"
    if "primary" in lower or "secondary" in lower or "pacs" in lower:
        return "PACS", "Send"
    return "Other", "Send"


def _parse_ais_sheet(
    rows: list[list[str]],
    source_path: str,
    modality_types: list[str],
) -> dict[str, Any]:
    device_name, location = _derive_device_name_and_location(source_path)
    manufacturer = ""
    model = ""
    extras: dict[str, str] = {}

    if len(rows) >= 4:
        r4 = rows[3]
        if len(r4) > 1 and r4[1] and r4[1].lower() != "make/model":
            manufacturer, model = _split_make_model(r4[1])
        if len(r4) > 4 and r4[4] and r4[4].lower() != "address":
            extras["address"] = r4[4]

    section = ""
    raw_modality_type = ""
    ae_title = ""
    ip_address = ""
    port: Optional[int] = None
    destinations: list[dict[str, Any]] = []
    current_dest: Optional[dict[str, Any]] = None

    def _flush_dest() -> None:
        nonlocal current_dest
        if current_dest and current_dest.get("ae_title"):
            destinations.append(current_dest)
        current_dest = None

    for r in rows:
        c0 = r[0] if len(r) > 0 else ""
        c1 = r[1] if len(r) > 1 else ""
        c2 = r[2] if len(r) > 2 else ""

        if c0 == "Modality Info":
            _flush_dest()
            section = "modality"
            continue
        if c0 == "PACS Destination Info":
            _flush_dest()
            section = "destination"
            continue
        if c0 == "Worklist Info":
            _flush_dest()
            section = "worklist"
            dest_type, direction = _classify_destination("Worklist", is_worklist=True)
            current_dest = {
                "label": "Worklist",
                "dest_type": dest_type,
                "direction": direction,
                "ae_title": "",
                "ip_address": "",
                "port": None,
            }
            continue

        if section == "modality":
            if c0 and not raw_modality_type and c1.lower().startswith("ae title"):
                raw_modality_type = c0
            label_l = c1.lower().rstrip(":")
            if label_l == "ae title":
                ae_title = c2
            elif label_l == "ip address":
                ip_address = c2
            elif label_l == "port" and c2.isdigit():
                port = int(c2)
            elif label_l == "subnet" and c2:
                extras["subnet"] = c2
            elif label_l == "gateway" and c2:
                extras["gateway"] = c2

        elif section in ("destination", "worklist"):
            if section == "destination" and c0 and c0.lower() != "ct only":
                _flush_dest()
                dest_type, direction = _classify_destination(c0, is_worklist=False)
                current_dest = {
                    "label": c0,
                    "dest_type": dest_type,
                    "direction": direction,
                    "ae_title": "",
                    "ip_address": "",
                    "port": None,
                }
            if current_dest is not None:
                label_l = c1.lower().rstrip(":")
                if label_l == "ae title":
                    current_dest["ae_title"] = c2
                elif label_l == "ip address":
                    current_dest["ip_address"] = c2
                elif label_l == "port" and c2.isdigit():
                    current_dest["port"] = int(c2)

    _flush_dest()

    norm_type, type_warn = _normalize_modality_type(raw_modality_type, modality_types)
    warnings: list[str] = []
    if type_warn:
        warnings.append(type_warn)

    return {
        "layout": "ais",
        "device_name": device_name,
        "location": location,
        "modality_type": norm_type,
        "manufacturer": manufacturer,
        "model": model,
        "ip_address": ip_address,
        "ae_title": ae_title,
        "port": port,
        "extras": extras,
        "destinations": destinations,
        "warnings": warnings,
        "error": "",
    }


def _find_value_right(row: list[str], start_col: int, stop_labels: set[str]) -> str:
    for idx in range(start_col + 1, len(row)):
        val = row[idx]
        if not val:
            continue
        if val.lower().rstrip(":") in stop_labels:
            return ""
        return val
    return ""


def _parse_exa_sheet(
    rows: list[list[str]],
    source_path: str,
    modality_types: list[str],
) -> dict[str, Any]:
    device_name, location = _derive_device_name_and_location(source_path)
    manufacturer = ""
    model = ""
    ip_address = ""
    ae_title = ""
    port: Optional[int] = None
    extras: dict[str, str] = {}

    stop_labels = {
        "site name",
        "site code",
        "serial number",
        "modality ae title",
        "modality ip",
        "modality port",
        "subnet",
        "gateway",
        "dns (opt)",
        "make / model",
        "location / room",
        "mac address",
        "switch port",
        "wall jack number",
    }

    for r in rows:
        for idx, cell in enumerate(r):
            norm = cell.lower().rstrip(":")
            if norm == "site name":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    location = val
            elif norm == "location / room":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    location = f"{location} - {val}" if location else val
            elif norm == "make / model":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    manufacturer, model = _split_make_model(val)
            elif norm == "modality ae title":
                ae_title = _find_value_right(r, idx, stop_labels) or ae_title
            elif norm == "modality ip":
                ip_address = _find_value_right(r, idx, stop_labels) or ip_address
            elif norm == "modality port":
                val = _find_value_right(r, idx, stop_labels)
                if val.isdigit():
                    port = int(val)
            elif norm == "subnet":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    extras["subnet"] = val
            elif norm == "gateway":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    extras["gateway"] = val
            elif norm == "serial number":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    extras["serial_number"] = val
            elif norm == "mac address":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    extras["mac_address"] = val
            elif norm == "switch port":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    extras["switch_port"] = val
            elif norm == "wall jack number":
                val = _find_value_right(r, idx, stop_labels)
                if val:
                    extras["wall_jack"] = val

    # Parse destination blocks (AE Title / IP Address / Port triples)
    destinations: list[dict[str, Any]] = []
    for r_idx, r in enumerate(rows):
        for c_idx, cell in enumerate(r):
            if cell.lower().rstrip(":") == "ae title":
                dest_ae = _find_value_right(r, c_idx, {"ae title", "ip address", "port"})
                if not dest_ae:
                    continue
                dest_ip = ""
                dest_port: Optional[int] = None
                if r_idx + 1 < len(rows):
                    dest_ip = _find_value_right(rows[r_idx + 1], c_idx, {"ae title", "ip address", "port"})
                if r_idx + 2 < len(rows):
                    p_val = _find_value_right(rows[r_idx + 2], c_idx, {"ae title", "ip address", "port"})
                    if p_val.isdigit():
                        dest_port = int(p_val)
                label = "Worklist" if c_idx >= 7 and r_idx <= 25 else "PACS Destination"
                dest_type, direction = _classify_destination(label, is_worklist=(label == "Worklist"))
                destinations.append(
                    {
                        "label": label,
                        "dest_type": dest_type,
                        "direction": direction,
                        "ae_title": dest_ae,
                        "ip_address": dest_ip,
                        "port": dest_port,
                    }
                )

    raw_type = ""
    for token in ("CT", "MR", "MRI", "US", "MG", "Mammo", "CR", "DX", "DEXA", "PET", "NM"):
        if re.search(rf"\b{token}\b", device_name, re.IGNORECASE):
            raw_type = token
            break
    norm_type, type_warn = _normalize_modality_type(raw_type, modality_types)
    warnings: list[str] = []
    if type_warn:
        warnings.append(type_warn)

    return {
        "layout": "exa",
        "device_name": device_name,
        "location": location,
        "modality_type": norm_type,
        "manufacturer": manufacturer,
        "model": model,
        "ip_address": ip_address,
        "ae_title": ae_title,
        "port": port,
        "extras": extras,
        "destinations": destinations,
        "warnings": warnings,
        "error": "",
    }


def parse_config_sheet_xlsx(
    file_bytes: bytes,
    source_path: str,
    modality_types: list[str],
) -> dict[str, Any]:
    """Parse a single-device AIS or EXA config sheet .xlsx file."""
    wb = load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=False)
    if not wb.sheetnames:
        return {
            "source_path": source_path,
            "layout": "unknown",
            "device_name": Path(source_path).stem,
            "is_template": False,
            "warnings": [],
            "error": "Workbook contains no sheets.",
        }

    ws = wb[wb.sheetnames[0]]
    rows = [[_cell_to_str(c) for c in row] for row in ws.iter_rows(values_only=True)]
    flat_text = " ".join(c for r in rows for c in r if c)

    if "Modality Info" in flat_text and "PACS Destination Info" in flat_text:
        parsed = _parse_ais_sheet(rows, source_path, modality_types)
    elif "LOCAL CONFIGURATION" in flat_text:
        parsed = _parse_exa_sheet(rows, source_path, modality_types)
    else:
        return {
            "source_path": source_path,
            "layout": "unknown",
            "device_name": Path(source_path).stem,
            "is_template": False,
            "warnings": [],
            "error": "Unrecognized config sheet layout.",
        }

    is_template = ("template" in source_path.lower()) or (
        not parsed["ae_title"] and not parsed["ip_address"]
    )
    if parsed["ae_title"]:
        for err in validate_ae_title(parsed["ae_title"]):
            parsed["warnings"].append(f"AE '{parsed['ae_title']}': {err}")

    parsed["source_path"] = source_path
    parsed["is_template"] = is_template
    return parsed


def preview_config_sheet_batch(
    conn: sqlite3.Connection,
    files: list[tuple[str, bytes]],
    match_mode: str,
    skip_templates: bool,
    modality_types: list[str],
    field_defs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a dry-run preview for a batch of config sheet .xlsx files."""
    if match_mode not in ("update_by_name", "skip_existing", "create_only"):
        match_mode = "update_by_name"

    existing_rows = conn.execute("SELECT id, device_name FROM modalities").fetchall()
    existing_by_name = {r["device_name"].strip().lower(): r["id"] for r in existing_rows}

    existing_dests = {
        (
            (d.get("ae_title") or "").strip().lower(),
            (d.get("ip_address") or "").strip().lower(),
            d.get("port"),
        )
        for d in list_destinations(conn)
    }
    new_dest_keys: set[tuple[str, str, Optional[int]]] = set()

    items: list[dict[str, Any]] = []
    create_count = 0
    update_count = 0
    skip_count = 0
    error_count = 0

    for source_path, file_bytes in files:
        try:
            parsed = parse_config_sheet_xlsx(file_bytes, source_path, modality_types)
        except Exception as exc:
            error_count += 1
            items.append(
                {
                    "source_path": source_path,
                    "layout": "unknown",
                    "device_name": Path(source_path).stem,
                    "action": "error",
                    "existing_id": None,
                    "error": f"Failed to read workbook: {exc}",
                    "warnings": [],
                    "destinations": [],
                }
            )
            continue

        if parsed["error"] or not parsed["device_name"]:
            error_count += 1
            parsed["action"] = "error"
            parsed["existing_id"] = None
            parsed["error"] = parsed["error"] or "Missing Device Name"
            items.append(parsed)
            continue

        if skip_templates and parsed["is_template"]:
            skip_count += 1
            parsed["action"] = "skip"
            parsed["existing_id"] = None
            parsed["skip_reason"] = "Template / blank config"
            items.append(parsed)
            continue

        existing_id = existing_by_name.get(parsed["device_name"].lower())
        if existing_id is not None and match_mode == "skip_existing":
            skip_count += 1
            parsed["action"] = "skip"
            parsed["existing_id"] = existing_id
            parsed["skip_reason"] = "Already exists"
            items.append(parsed)
            continue

        if existing_id is not None and match_mode == "update_by_name":
            update_count += 1
            parsed["action"] = "update"
            parsed["existing_id"] = existing_id
        else:
            create_count += 1
            parsed["action"] = "create"
            parsed["existing_id"] = None

        for d in parsed.get("destinations", []):
            key = (
                d["ae_title"].strip().lower(),
                d["ip_address"].strip().lower(),
                d["port"],
            )
            if key not in existing_dests:
                new_dest_keys.add(key)

        items.append(parsed)

    return {
        "items": items,
        "create_count": create_count,
        "update_count": update_count,
        "skip_count": skip_count,
        "error_count": error_count,
        "new_destinations_count": len(new_dest_keys),
    }


def _resolve_or_create_destination(
    conn: sqlite3.Connection,
    dest: dict[str, Any],
    dest_cache: dict[tuple[str, str, Optional[int]], int],
    used_names: set[str],
    editor_label: str,
) -> tuple[int, bool]:
    key = (
        dest["ae_title"].strip().lower(),
        dest["ip_address"].strip().lower(),
        dest["port"],
    )
    if key in dest_cache:
        return dest_cache[key], False

    base_name = dest["ae_title"].strip()
    name = base_name
    if name.lower() in used_names:
        suffix = dest["ip_address"].strip() or str(dest["port"] or "")
        name = f"{base_name} ({suffix})" if suffix else f"{base_name} ({len(used_names) + 1})"
    idx = 2
    while name.lower() in used_names:
        name = f"{base_name} ({idx})"
        idx += 1

    dest_id = save_destination(
        conn,
        None,
        {
            "name": name,
            "dest_type": dest["dest_type"],
            "ae_title": dest["ae_title"].strip(),
            "ip_address": dest["ip_address"].strip(),
            "port": dest["port"],
            "notes": f"Auto-created from config sheet ({dest['label']})",
        },
        editor_label,
    )
    dest_cache[key] = dest_id
    used_names.add(name.lower())
    return dest_id, True


def commit_config_sheet_batch(
    conn: sqlite3.Connection,
    preview: dict[str, Any],
    editor_label: str,
    source_name: str,
    auto_create_fields: bool = True,
) -> dict[str, int]:
    """Commit a previewed config sheet batch to the database with destinations, routes, and audit log."""
    active_items = [i for i in preview["items"] if i["action"] in ("create", "update")]

    if auto_create_fields and active_items:
        existing_defs = list_field_definitions(conn, include_archived=True)
        existing_keys = {fd["key"] for fd in existing_defs}
        for extra_key, (label, section) in _EXTRA_FIELD_SPECS.items():
            if extra_key in existing_keys:
                continue
            if any(i.get("extras", {}).get(extra_key) for i in active_items):
                create_field_definition(conn, label, "text", [], section, False, False, editor_label)
                existing_keys.add(extra_key)

    field_defs = list_field_definitions(conn)
    valid_custom_keys = {fd["key"] for fd in field_defs}

    all_dests = list_destinations(conn)
    dest_cache: dict[tuple[str, str, Optional[int]], int] = {
        (
            (d.get("ae_title") or "").strip().lower(),
            (d.get("ip_address") or "").strip().lower(),
            d.get("port"),
        ): d["id"]
        for d in all_dests
    }
    used_names = {d["name"].strip().lower() for d in all_dests}

    created = 0
    updated = 0
    skipped = preview["skip_count"]
    errors = preview["error_count"]
    destinations_created = 0

    for item in active_items:
        custom_fields: dict[str, str] = {}
        extra_notes: list[str] = []
        for k, v in (item.get("extras") or {}).items():
            if not v:
                continue
            if k in valid_custom_keys:
                custom_fields[k] = v
            else:
                label = _EXTRA_FIELD_SPECS.get(k, (k, ""))[0]
                extra_notes.append(f"{label}: {v}")

        ae_titles = (
            [
                {
                    "ae_title": item["ae_title"],
                    "role_label": "Store",
                    "ip_address": "",
                    "port": item["port"],
                    "notes": "",
                }
            ]
            if item.get("ae_title")
            else []
        )

        new_routes: list[dict[str, Any]] = []
        for d in item.get("destinations") or []:
            dest_id, was_created = _resolve_or_create_destination(
                conn, d, dest_cache, used_names, editor_label
            )
            if was_created:
                destinations_created += 1
            new_routes.append(
                {
                    "destination_id": dest_id,
                    "ae_index": 0 if ae_titles else None,
                    "direction": d["direction"],
                    "notes": d["label"],
                }
            )

        if item["action"] == "create":
            data = {
                "device_name": item["device_name"],
                "modality_type": item["modality_type"],
                "manufacturer": item["manufacturer"],
                "model": item["model"],
                "location": item["location"],
                "ip_address": item["ip_address"],
                "status": "Active",
                "notes": "\n".join(extra_notes),
                "custom_fields": custom_fields,
            }
            save_modality(conn, None, data, ae_titles, new_routes, editor_label)
            created += 1
        else:
            existing = get_modality(conn, item["existing_id"])
            if not existing:
                continue
            merged_data = {
                "device_name": item["device_name"],
                "modality_type": item["modality_type"] or existing["modality_type"],
                "manufacturer": item["manufacturer"] or existing["manufacturer"],
                "model": item["model"] or existing["model"],
                "location": item["location"] or existing["location"],
                "ip_address": item["ip_address"] or existing["ip_address"],
                "status": existing["status"],
                "notes": existing["notes"] or "\n".join(extra_notes),
                "custom_fields": {
                    **(existing.get("custom_fields") or {}),
                    **custom_fields,
                },
            }
            merged_ae = ae_titles if ae_titles else (existing.get("ae_titles") or [])
            merged_routes: list[dict[str, Any]] = []
            seen_route_keys: set[tuple[int, str]] = set()
            for rt in existing.get("routes") or []:
                rk = (rt["destination_id"], rt.get("direction") or "Send")
                seen_route_keys.add(rk)
                merged_routes.append(
                    {
                        "destination_id": rt["destination_id"],
                        "ae_index": 0 if merged_ae else None,
                        "direction": rk[1],
                        "notes": rt.get("notes") or "",
                    }
                )
            for rt in new_routes:
                rk = (rt["destination_id"], rt["direction"])
                if rk not in seen_route_keys:
                    seen_route_keys.add(rk)
                    merged_routes.append(rt)

            save_modality(conn, existing["id"], merged_data, merged_ae, merged_routes, editor_label)
            updated += 1

    counts = {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "destinations_created": destinations_created,
    }
    record_audit(conn, "config_sheet_import", None, source_name, "import", editor_label, counts)
    conn.commit()
    return counts
