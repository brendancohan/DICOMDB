import json
import re
import sqlite3
from typing import Any

from app.auth import hash_password, is_admin_user

MODALITY_TYPES = ["CT", "MR", "US", "DX", "CR", "MG", "XA", "NM", "PT", "RF", "OTHER"]
MODALITY_STATUSES = ["Active", "Maintenance", "Decommissioned"]
FIELD_TYPES = ["text", "number", "dropdown", "boolean", "date", "textarea", "url"]
DESTINATION_TYPES = ["PACS", "VNA", "Worklist", "AI", "3D", "Print", "Archive", "Other"]
ROUTE_DIRECTIONS = ["Send", "MWL", "Query/Retrieve", "MPPS", "Print"]


def _slugify_key(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
    return slug or "custom_field"


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def record_audit(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: int | None,
    entity_name: str,
    action: str,
    editor_label: str,
    changes: dict[str, Any],
) -> None:
    conn.execute(
        """
        INSERT INTO audit_log (entity_type, entity_id, entity_name, action, editor_label, changes_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (entity_type, entity_id, entity_name, action, editor_label, json.dumps(changes)),
    )


def _compute_diff(old: dict[str, Any], new: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    diff: dict[str, Any] = {}
    for k in keys:
        if old.get(k) != new.get(k):
            diff[k] = {"old": old.get(k), "new": new.get(k)}
    return diff


# ---------------------------------------------------------------------------
# Field Definitions
# ---------------------------------------------------------------------------

def list_field_definitions(
    conn: sqlite3.Connection, include_archived: bool = False
) -> list[dict[str, Any]]:
    where = "" if include_archived else "WHERE archived = 0"
    rows = conn.execute(
        f"SELECT * FROM field_definitions {where} ORDER BY display_order ASC, id ASC"  # noqa: S608
    ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        try:
            d["options"] = json.loads(d["options_json"] or "[]")
        except json.JSONDecodeError:
            d["options"] = []
        result.append(d)
    return result


def create_field_definition(
    conn: sqlite3.Connection,
    label: str,
    field_type: str,
    options: list[str],
    section: str,
    show_in_table: bool,
    is_required: bool,
    editor_label: str,
) -> dict[str, Any]:
    base_key = _slugify_key(label)
    key = base_key
    suffix = 2
    while conn.execute("SELECT 1 FROM field_definitions WHERE key = ?", (key,)).fetchone():
        key = f"{base_key}_{suffix}"
        suffix += 1

    max_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) FROM field_definitions").fetchone()[0]
    cur = conn.execute(
        """
        INSERT INTO field_definitions
            (key, label, field_type, options_json, section, show_in_table, is_required, display_order)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            key,
            label.strip(),
            field_type if field_type in FIELD_TYPES else "text",
            json.dumps([o.strip() for o in options if o.strip()]),
            section.strip() or "General",
            1 if show_in_table else 0,
            1 if is_required else 0,
            max_order + 1,
        ),
    )
    field_id = cur.lastrowid
    record_audit(
        conn,
        "field_definition",
        field_id,
        label.strip(),
        "create",
        editor_label,
        {"key": key, "field_type": field_type, "section": section},
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM field_definitions WHERE id = ?", (field_id,)).fetchone())


def update_field_definition(
    conn: sqlite3.Connection,
    field_id: int,
    label: str,
    options: list[str],
    section: str,
    show_in_table: bool,
    is_required: bool,
    editor_label: str,
) -> None:
    old_row = conn.execute("SELECT * FROM field_definitions WHERE id = ?", (field_id,)).fetchone()
    if not old_row:
        return
    conn.execute(
        """
        UPDATE field_definitions
        SET label = ?, options_json = ?, section = ?, show_in_table = ?, is_required = ?
        WHERE id = ?
        """,
        (
            label.strip(),
            json.dumps([o.strip() for o in options if o.strip()]),
            section.strip() or "General",
            1 if show_in_table else 0,
            1 if is_required else 0,
            field_id,
        ),
    )
    record_audit(
        conn,
        "field_definition",
        field_id,
        label.strip(),
        "update",
        editor_label,
        {"label": label.strip(), "section": section.strip()},
    )
    conn.commit()


def toggle_archive_field(conn: sqlite3.Connection, field_id: int, editor_label: str) -> None:
    row = conn.execute("SELECT * FROM field_definitions WHERE id = ?", (field_id,)).fetchone()
    if not row:
        return
    new_val = 0 if row["archived"] else 1
    conn.execute("UPDATE field_definitions SET archived = ? WHERE id = ?", (new_val, field_id))
    record_audit(
        conn,
        "field_definition",
        field_id,
        row["label"],
        "archive" if new_val else "restore",
        editor_label,
        {"archived": {"old": bool(row["archived"]), "new": bool(new_val)}},
    )
    conn.commit()


def move_field_order(conn: sqlite3.Connection, field_id: int, direction: str) -> None:
    rows = conn.execute(
        "SELECT id, display_order FROM field_definitions ORDER BY display_order ASC, id ASC"
    ).fetchall()
    idx = next((i for i, r in enumerate(rows) if r["id"] == field_id), None)
    if idx is None:
        return
    swap_idx = idx - 1 if direction == "up" else idx + 1
    if swap_idx < 0 or swap_idx >= len(rows):
        return
    a, b = rows[idx], rows[swap_idx]
    conn.execute("UPDATE field_definitions SET display_order = ? WHERE id = ?", (b["display_order"], a["id"]))
    conn.execute("UPDATE field_definitions SET display_order = ? WHERE id = ?", (a["display_order"], b["id"]))
    conn.commit()


# ---------------------------------------------------------------------------
# Modality Types
# ---------------------------------------------------------------------------

def list_modality_types(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM modality_types ORDER BY display_order ASC, id ASC"
    ).fetchall()
    return [r["name"] for r in rows] if rows else list(MODALITY_TYPES)


def list_modality_type_records(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT mt.id, mt.name, mt.display_order, COUNT(m.id) AS modality_count
        FROM modality_types mt
        LEFT JOIN modalities m ON m.modality_type = mt.name
        GROUP BY mt.id
        ORDER BY mt.display_order ASC, mt.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def create_modality_type(conn: sqlite3.Connection, name: str, editor_label: str) -> dict[str, Any]:
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 32:
        raise ValueError("Modality type name must be between 1 and 32 characters.")
    if conn.execute(
        "SELECT 1 FROM modality_types WHERE name = ? COLLATE NOCASE", (cleaned,)
    ).fetchone():
        raise ValueError(f"Modality type '{cleaned}' already exists.")
    max_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) FROM modality_types").fetchone()[0]
    cur = conn.execute(
        "INSERT INTO modality_types (name, display_order) VALUES (?, ?)",
        (cleaned, max_order + 1),
    )
    type_id = cur.lastrowid
    record_audit(
        conn,
        "modality_type",
        type_id,
        cleaned,
        "create",
        editor_label,
        {"name": cleaned},
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM modality_types WHERE id = ?", (type_id,)).fetchone())


def update_modality_type(
    conn: sqlite3.Connection, type_id: int, new_name: str, editor_label: str
) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM modality_types WHERE id = ?", (type_id,)).fetchone()
    if not row:
        raise ValueError("Modality type not found.")
    cleaned = new_name.strip()
    if not cleaned or len(cleaned) > 32:
        raise ValueError("Modality type name must be between 1 and 32 characters.")
    if conn.execute(
        "SELECT 1 FROM modality_types WHERE name = ? COLLATE NOCASE AND id != ?",
        (cleaned, type_id),
    ).fetchone():
        raise ValueError(f"Modality type '{cleaned}' already exists.")

    old_name = row["name"]
    if old_name == cleaned:
        return {
            "id": type_id,
            "old_name": old_name,
            "name": cleaned,
            "updated_modalities": 0,
            "changed": False,
        }

    conn.execute("UPDATE modality_types SET name = ? WHERE id = ?", (cleaned, type_id))
    cur = conn.execute(
        "UPDATE modalities SET modality_type = ? WHERE modality_type = ?",
        (cleaned, old_name),
    )
    updated_count = cur.rowcount
    record_audit(
        conn,
        "modality_type",
        type_id,
        cleaned,
        "update",
        editor_label,
        {"name": {"old": old_name, "new": cleaned}, "updated_modalities": updated_count},
    )
    conn.commit()
    return {
        "id": type_id,
        "old_name": old_name,
        "name": cleaned,
        "updated_modalities": updated_count,
        "changed": True,
    }


def delete_modality_type(conn: sqlite3.Connection, type_id: int, editor_label: str) -> str:
    row = conn.execute("SELECT * FROM modality_types WHERE id = ?", (type_id,)).fetchone()
    if not row:
        raise ValueError("Modality type not found.")
    total = conn.execute("SELECT COUNT(*) FROM modality_types").fetchone()[0]
    if total <= 1:
        raise ValueError("Cannot delete the last remaining modality type.")
    in_use = conn.execute(
        "SELECT COUNT(*) FROM modalities WHERE modality_type = ?", (row["name"],)
    ).fetchone()[0]
    if in_use > 0:
        raise ValueError(
            f"Cannot delete '{row['name']}' because {in_use} modality(ies) currently use it. "
            "Rename it or reassign those modalities first."
        )
    conn.execute("DELETE FROM modality_types WHERE id = ?", (type_id,))
    record_audit(
        conn,
        "modality_type",
        type_id,
        row["name"],
        "delete",
        editor_label,
        {"deleted": row["name"]},
    )
    conn.commit()
    return row["name"]


def move_modality_type_order(conn: sqlite3.Connection, type_id: int, direction: str) -> None:
    rows = conn.execute(
        "SELECT id, display_order FROM modality_types ORDER BY display_order ASC, id ASC"
    ).fetchall()
    idx = next((i for i, r in enumerate(rows) if r["id"] == type_id), None)
    if idx is None:
        return
    swap_idx = idx - 1 if direction == "up" else idx + 1
    if swap_idx < 0 or swap_idx >= len(rows):
        return
    a, b = rows[idx], rows[swap_idx]
    conn.execute("UPDATE modality_types SET display_order = ? WHERE id = ?", (b["display_order"], a["id"]))
    conn.execute("UPDATE modality_types SET display_order = ? WHERE id = ?", (a["display_order"], b["id"]))
    conn.commit()


# ---------------------------------------------------------------------------
# Modalities, AE Titles, and Routes
# ---------------------------------------------------------------------------

def get_modality(conn: sqlite3.Connection, modality_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM modalities WHERE id = ?", (modality_id,)).fetchone()
    if not row:
        return None
    m = dict(row)
    try:
        m["custom_fields"] = json.loads(m["custom_fields"] or "{}")
    except json.JSONDecodeError:
        m["custom_fields"] = {}

    ae_rows = conn.execute(
        "SELECT * FROM modality_ae_titles WHERE modality_id = ? ORDER BY display_order ASC, id ASC",
        (modality_id,),
    ).fetchall()
    m["ae_titles"] = [dict(r) for r in ae_rows]

    route_rows = conn.execute(
        """
        SELECT r.*, d.name AS destination_name, d.dest_type, d.ae_title AS dest_ae_title,
               d.ip_address AS dest_ip, d.port AS dest_port,
               a.ae_title AS ae_title
        FROM modality_routes r
        JOIN destinations d ON d.id = r.destination_id
        LEFT JOIN modality_ae_titles a ON a.id = r.ae_title_id
        WHERE r.modality_id = ?
        ORDER BY d.name ASC
        """,
        (modality_id,),
    ).fetchall()
    m["routes"] = [dict(r) for r in route_rows]
    return m


def _build_modality_filter_sql(
    q: str = "",
    modality_type: str = "",
    status: str = "",
    location: str = "",
    destination_id: int | None = None,
) -> tuple[str, list[Any]]:
    joins: list[str] = []
    wheres: list[str] = []
    params: list[Any] = []

    if q.strip():
        joins.append("LEFT JOIN modality_ae_titles a ON a.modality_id = m.id")
        like = f"%{q.strip()}%"
        wheres.append(
            "(m.device_name LIKE ? OR m.manufacturer LIKE ? OR m.model LIKE ? "
            "OR m.location LIKE ? OR m.ip_address LIKE ? OR m.notes LIKE ? "
            "OR m.custom_fields LIKE ? OR a.ae_title LIKE ?)"
        )
        params.extend([like] * 8)

    if modality_type:
        wheres.append("m.modality_type = ?")
        params.append(modality_type)
    if status:
        wheres.append("m.status = ?")
        params.append(status)
    if location:
        wheres.append("m.location = ?")
        params.append(location)
    if destination_id:
        joins.append("JOIN modality_routes r ON r.modality_id = m.id")
        wheres.append("r.destination_id = ?")
        params.append(destination_id)

    sql = "FROM modalities m"
    if joins:
        sql += " " + " ".join(joins)
    if wheres:
        sql += " WHERE " + " AND ".join(wheres)
    return sql, params


def count_modalities(
    conn: sqlite3.Connection,
    q: str = "",
    modality_type: str = "",
    status: str = "",
    location: str = "",
    destination_id: int | None = None,
) -> int:
    from_where, params = _build_modality_filter_sql(
        q=q,
        modality_type=modality_type,
        status=status,
        location=location,
        destination_id=destination_id,
    )
    row = conn.execute(f"SELECT COUNT(DISTINCT m.id) {from_where}", params).fetchone()  # noqa: S608
    return int(row[0]) if row else 0


def list_modalities(
    conn: sqlite3.Connection,
    q: str = "",
    modality_type: str = "",
    status: str = "",
    location: str = "",
    destination_id: int | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    from_where, params = _build_modality_filter_sql(
        q=q,
        modality_type=modality_type,
        status=status,
        location=location,
        destination_id=destination_id,
    )
    sql = f"SELECT DISTINCT m.* {from_where} ORDER BY m.device_name ASC"  # noqa: S608
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])

    rows = conn.execute(sql, params).fetchall()
    result = []
    for r in rows:
        m = dict(r)
        try:
            m["custom_fields"] = json.loads(m["custom_fields"] or "{}")
        except json.JSONDecodeError:
            m["custom_fields"] = {}
        m["ae_titles"] = [
            dict(a)
            for a in conn.execute(
                "SELECT * FROM modality_ae_titles WHERE modality_id = ? ORDER BY display_order ASC, id ASC",
                (m["id"],),
            ).fetchall()
        ]
        m["routes"] = [
            dict(rt)
            for rt in conn.execute(
                """
                SELECT r.*, d.name AS destination_name, a.ae_title AS ae_title
                FROM modality_routes r
                JOIN destinations d ON d.id = r.destination_id
                LEFT JOIN modality_ae_titles a ON a.id = r.ae_title_id
                WHERE r.modality_id = ?
                """,
                (m["id"],),
            ).fetchall()
        ]
        result.append(m)
    return result


def list_locations(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT location FROM modalities WHERE location != '' ORDER BY location ASC"
    ).fetchall()
    return [r["location"] for r in rows]


def save_modality(
    conn: sqlite3.Connection,
    modality_id: int | None,
    data: dict[str, Any],
    ae_titles: list[dict[str, Any]],
    routes: list[dict[str, Any]],
    editor_label: str,
) -> int:
    old = get_modality(conn, modality_id) if modality_id else None
    custom_json = json.dumps(data.get("custom_fields") or {})

    if modality_id is None:
        cur = conn.execute(
            """
            INSERT INTO modalities
                (device_name, modality_type, manufacturer, model, location, ip_address, status, notes, custom_fields)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["device_name"].strip(),
                data["modality_type"],
                data.get("manufacturer", "").strip(),
                data.get("model", "").strip(),
                data.get("location", "").strip(),
                data.get("ip_address", "").strip(),
                data.get("status", "Active"),
                data.get("notes", "").strip(),
                custom_json,
            ),
        )
        modality_id = cur.lastrowid
    else:
        conn.execute(
            """
            UPDATE modalities
            SET device_name = ?, modality_type = ?, manufacturer = ?, model = ?,
                location = ?, ip_address = ?, status = ?, notes = ?, custom_fields = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ?
            """,
            (
                data["device_name"].strip(),
                data["modality_type"],
                data.get("manufacturer", "").strip(),
                data.get("model", "").strip(),
                data.get("location", "").strip(),
                data.get("ip_address", "").strip(),
                data.get("status", "Active"),
                data.get("notes", "").strip(),
                custom_json,
                modality_id,
            ),
        )

    # Replace AE titles and map index -> new id for route linking
    prior_checks: dict[tuple[str, str, int | None], tuple[str, int | None, str, str]] = {}
    if old:
        for prev_ae in old.get("ae_titles", []):
            key = (
                (prev_ae.get("ae_title") or "").strip(),
                (prev_ae.get("ip_address") or "").strip(),
                prev_ae.get("port"),
            )
            if prev_ae.get("last_check_ok") is not None:
                prior_checks[key] = (
                    str(prev_ae.get("last_check_kind") or ""),
                    prev_ae.get("last_check_ok"),
                    str(prev_ae.get("last_check_message") or ""),
                    str(prev_ae.get("last_check_at") or ""),
                )

    conn.execute("DELETE FROM modality_ae_titles WHERE modality_id = ?", (modality_id,))
    ae_id_by_index: dict[int, int] = {}
    for idx, ae in enumerate(ae_titles):
        aet = (ae.get("ae_title") or "").strip()
        if not aet:
            continue
        ae_ip = (ae.get("ip_address") or "").strip()
        port_val = int(ae["port"]) if str(ae.get("port") or "").strip().isdigit() else None
        prev_check = prior_checks.get((aet, ae_ip, port_val), ("", None, "", ""))
        cur_ae = conn.execute(
            """
            INSERT INTO modality_ae_titles
                (modality_id, ae_title, role_label, ip_address, port, notes, display_order,
                 last_check_kind, last_check_ok, last_check_message, last_check_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                modality_id,
                aet,
                (ae.get("role_label") or "").strip(),
                ae_ip,
                port_val,
                (ae.get("notes") or "").strip(),
                idx,
                prev_check[0],
                prev_check[1],
                prev_check[2],
                prev_check[3],
            ),
        )
        if cur_ae.lastrowid is None:
            raise RuntimeError("Failed to insert modality AE title")
        ae_id_by_index[idx] = cur_ae.lastrowid

    # Replace routes
    conn.execute("DELETE FROM modality_routes WHERE modality_id = ?", (modality_id,))
    for rt in routes:
        dest_id = rt.get("destination_id")
        if not dest_id:
            continue
        ae_idx = rt.get("ae_index")
        ae_title_id = ae_id_by_index.get(ae_idx) if ae_idx is not None else None
        conn.execute(
            """
            INSERT INTO modality_routes (modality_id, ae_title_id, destination_id, direction, notes)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                modality_id,
                ae_title_id,
                int(dest_id),
                rt.get("direction") or "Send",
                (rt.get("notes") or "").strip(),
            ),
        )

    if modality_id is None:
        raise RuntimeError("Failed to determine modality ID")
    new_state = get_modality(conn, modality_id) or {}
    if old is None:
        record_audit(
            conn,
            "modality",
            modality_id,
            data["device_name"].strip(),
            "create",
            editor_label,
            {"device_name": data["device_name"].strip(), "modality_type": data["modality_type"]},
        )
    else:
        diff = _compute_diff(
            old,
            new_state,
            ["device_name", "modality_type", "manufacturer", "model", "location", "ip_address", "status", "notes", "custom_fields"],
        )
        if len(old.get("ae_titles", [])) != len(new_state.get("ae_titles", [])):
            diff["ae_titles_count"] = {"old": len(old.get("ae_titles", [])), "new": len(new_state.get("ae_titles", []))}
        if len(old.get("routes", [])) != len(new_state.get("routes", [])):
            diff["routes_count"] = {"old": len(old.get("routes", [])), "new": len(new_state.get("routes", []))}
        record_audit(
            conn,
            "modality",
            modality_id,
            data["device_name"].strip(),
            "update",
            editor_label,
            diff or {"updated": True},
        )
    conn.commit()
    return modality_id


def delete_modality(conn: sqlite3.Connection, modality_id: int, editor_label: str) -> None:
    row = conn.execute("SELECT device_name FROM modalities WHERE id = ?", (modality_id,)).fetchone()
    if not row:
        return
    conn.execute("DELETE FROM modalities WHERE id = ?", (modality_id,))
    record_audit(
        conn,
        "modality",
        modality_id,
        row["device_name"],
        "delete",
        editor_label,
        {"deleted": row["device_name"]},
    )
    conn.commit()


def record_ae_check_result(
    conn: sqlite3.Connection,
    ae_title_id: int,
    kind: str,
    ok: bool,
    message: str,
) -> str:
    """Persist the latest TCP or C-ECHO connectivity result for an AE title."""
    conn.execute(
        """
        UPDATE modality_ae_titles
        SET last_check_kind = ?,
            last_check_ok = ?,
            last_check_message = ?,
            last_check_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
        WHERE id = ?
        """,
        (kind, 1 if ok else 0, message, ae_title_id),
    )
    conn.commit()
    row = conn.execute(
        "SELECT last_check_at FROM modality_ae_titles WHERE id = ?",
        (ae_title_id,),
    ).fetchone()
    return str(row["last_check_at"]) if row else ""


def bulk_update_modality_status(
    conn: sqlite3.Connection,
    modality_ids: list[int],
    new_status: str,
    editor_label: str,
) -> int:
    """Update status for multiple modalities and record audit entries."""
    if new_status not in MODALITY_STATUSES:
        raise ValueError(f"Invalid status: {new_status}")
    updated = 0
    for mod_id in dict.fromkeys(modality_ids):
        row = conn.execute(
            "SELECT id, device_name, status FROM modalities WHERE id = ?",
            (mod_id,),
        ).fetchone()
        if not row or row["status"] == new_status:
            continue
        conn.execute(
            "UPDATE modalities SET status = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE id = ?",
            (new_status, mod_id),
        )
        record_audit(
            conn,
            "modality",
            mod_id,
            row["device_name"],
            "update",
            editor_label,
            {"status": {"old": row["status"], "new": new_status}, "bulk": True},
        )
        updated += 1
    conn.commit()
    return updated


def bulk_assign_route(
    conn: sqlite3.Connection,
    modality_ids: list[int],
    destination_id: int,
    direction: str,
    notes: str,
    editor_label: str,
) -> tuple[int, int]:
    """Assign a route to multiple modalities, skipping duplicates. Returns (added, skipped)."""
    dest = conn.execute(
        "SELECT id, name FROM destinations WHERE id = ?",
        (destination_id,),
    ).fetchone()
    if not dest:
        raise ValueError("Destination not found.")
    if direction not in ROUTE_DIRECTIONS:
        raise ValueError(f"Invalid route direction: {direction}")

    added = 0
    skipped = 0
    cleaned_notes = notes.strip()
    for mod_id in dict.fromkeys(modality_ids):
        mod = conn.execute(
            "SELECT id, device_name FROM modalities WHERE id = ?",
            (mod_id,),
        ).fetchone()
        if not mod:
            continue
        existing = conn.execute(
            """
            SELECT 1 FROM modality_routes
            WHERE modality_id = ? AND destination_id = ? AND direction = ?
            """,
            (mod_id, destination_id, direction),
        ).fetchone()
        if existing:
            skipped += 1
            continue
        conn.execute(
            """
            INSERT INTO modality_routes (modality_id, ae_title_id, destination_id, direction, notes)
            VALUES (?, NULL, ?, ?, ?)
            """,
            (mod_id, destination_id, direction, cleaned_notes),
        )
        record_audit(
            conn,
            "modality",
            mod_id,
            mod["device_name"],
            "update",
            editor_label,
            {"bulk_route_added": {"destination": dest["name"], "direction": direction}},
        )
        added += 1
    conn.commit()
    return added, skipped


# ---------------------------------------------------------------------------
# Destinations
# ---------------------------------------------------------------------------

def _build_destination_filter_sql(
    q: str = "",
    dest_type: str = "",
    has_routes: str = "",
) -> tuple[str, list[Any]]:
    wheres: list[str] = []
    params: list[Any] = []

    if q.strip():
        like = f"%{q.strip()}%"
        wheres.append(
            "(d.name LIKE ? OR d.ae_title LIKE ? OR d.ip_address LIKE ? "
            "OR CAST(COALESCE(d.port, '') AS TEXT) LIKE ? OR d.notes LIKE ?)"
        )
        params.extend([like] * 5)

    if dest_type:
        wheres.append("d.dest_type = ?")
        params.append(dest_type)

    sql = "FROM destinations d LEFT JOIN modality_routes r ON r.destination_id = d.id"
    if wheres:
        sql += " WHERE " + " AND ".join(wheres)
    sql += " GROUP BY d.id"
    if has_routes == "yes":
        sql += " HAVING COUNT(DISTINCT r.modality_id) > 0"
    elif has_routes == "no":
        sql += " HAVING COUNT(DISTINCT r.modality_id) = 0"
    return sql, params


def count_destinations(
    conn: sqlite3.Connection,
    q: str = "",
    dest_type: str = "",
    has_routes: str = "",
) -> int:
    from_where_group, params = _build_destination_filter_sql(
        q=q,
        dest_type=dest_type,
        has_routes=has_routes,
    )
    row = conn.execute(
        f"SELECT COUNT(*) FROM (SELECT d.id {from_where_group})",  # noqa: S608
        params,
    ).fetchone()
    return int(row[0]) if row else 0


def list_destinations(
    conn: sqlite3.Connection,
    q: str = "",
    dest_type: str = "",
    has_routes: str = "",
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    from_where_group, params = _build_destination_filter_sql(
        q=q,
        dest_type=dest_type,
        has_routes=has_routes,
    )
    sql = (
        f"SELECT d.*, COUNT(DISTINCT r.modality_id) AS modality_count "  # noqa: S608
        f"{from_where_group} ORDER BY d.name ASC"
    )
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])

    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_destination(conn: sqlite3.Connection, dest_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM destinations WHERE id = ?", (dest_id,)).fetchone()
    return dict(row) if row else None


def get_destination_modalities(conn: sqlite3.Connection, dest_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT m.id, m.device_name, m.modality_type, m.location, m.ip_address, m.status,
               r.direction, r.notes AS route_notes, a.ae_title AS source_ae_title
        FROM modality_routes r
        JOIN modalities m ON m.id = r.modality_id
        LEFT JOIN modality_ae_titles a ON a.id = r.ae_title_id
        WHERE r.destination_id = ?
        ORDER BY m.device_name ASC
        """,
        (dest_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def save_destination(
    conn: sqlite3.Connection,
    dest_id: int | None,
    data: dict[str, Any],
    editor_label: str,
) -> int:
    port_val = int(data["port"]) if str(data.get("port") or "").strip().isdigit() else None
    if dest_id is None:
        cur = conn.execute(
            """
            INSERT INTO destinations (name, dest_type, ae_title, ip_address, port, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                data["name"].strip(),
                data.get("dest_type", "PACS"),
                data.get("ae_title", "").strip(),
                data.get("ip_address", "").strip(),
                port_val,
                data.get("notes", "").strip(),
            ),
        )
        dest_id = cur.lastrowid
        record_audit(conn, "destination", dest_id, data["name"].strip(), "create", editor_label, {"name": data["name"].strip()})
    else:
        conn.execute(
            """
            UPDATE destinations
            SET name = ?, dest_type = ?, ae_title = ?, ip_address = ?, port = ?, notes = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ?
            """,
            (
                data["name"].strip(),
                data.get("dest_type", "PACS"),
                data.get("ae_title", "").strip(),
                data.get("ip_address", "").strip(),
                port_val,
                data.get("notes", "").strip(),
                dest_id,
            ),
        )
        record_audit(conn, "destination", dest_id, data["name"].strip(), "update", editor_label, {"name": data["name"].strip()})
    conn.commit()
    if dest_id is None:
        raise RuntimeError("Failed to determine destination ID")
    return dest_id


def delete_destination(conn: sqlite3.Connection, dest_id: int, editor_label: str) -> None:
    row = conn.execute("SELECT name FROM destinations WHERE id = ?", (dest_id,)).fetchone()
    if not row:
        return
    conn.execute("DELETE FROM destinations WHERE id = ?", (dest_id,))
    record_audit(conn, "destination", dest_id, row["name"], "delete", editor_label, {"deleted": row["name"]})
    conn.commit()


# ---------------------------------------------------------------------------
# Audit Log
# ---------------------------------------------------------------------------

def _build_audit_filter_sql(
    entity_type: str = "",
    action: str = "",
    q: str = "",
    entity_id: int | None = None,
) -> tuple[str, list[Any]]:
    wheres: list[str] = []
    params: list[Any] = []
    if entity_type:
        wheres.append("entity_type = ?")
        params.append(entity_type)
    if entity_id is not None:
        wheres.append("entity_id = ?")
        params.append(entity_id)
    if action:
        wheres.append("action = ?")
        params.append(action)
    if q.strip():
        like = f"%{q.strip()}%"
        wheres.append("(entity_name LIKE ? OR editor_label LIKE ? OR changes_json LIKE ?)")
        params.extend([like, like, like])

    sql = "FROM audit_log"
    if wheres:
        sql += " WHERE " + " AND ".join(wheres)
    return sql, params


def count_audit_logs(
    conn: sqlite3.Connection,
    entity_type: str = "",
    action: str = "",
    q: str = "",
    entity_id: int | None = None,
) -> int:
    from_where, params = _build_audit_filter_sql(
        entity_type=entity_type,
        action=action,
        q=q,
        entity_id=entity_id,
    )
    row = conn.execute(f"SELECT COUNT(*) {from_where}", params).fetchone()  # noqa: S608
    return int(row[0]) if row else 0


def list_audit_logs(
    conn: sqlite3.Connection,
    entity_type: str = "",
    action: str = "",
    q: str = "",
    limit: int = 200,
    offset: int = 0,
    entity_id: int | None = None,
) -> list[dict[str, Any]]:
    from_where, params = _build_audit_filter_sql(
        entity_type=entity_type,
        action=action,
        q=q,
        entity_id=entity_id,
    )
    sql = f"SELECT * {from_where} ORDER BY id DESC LIMIT ? OFFSET ?"  # noqa: S608
    params.extend([limit, offset])

    rows = conn.execute(sql, params).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        try:
            d["changes"] = json.loads(d["changes_json"] or "{}")
        except json.JSONDecodeError:
            d["changes"] = {}
        result.append(d)
    return result


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")


def list_users(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, username, is_admin, is_active, auth_provider, created_at "
        "FROM users ORDER BY is_admin DESC, username ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def provision_oidc_user(
    conn: sqlite3.Connection,
    subject: str,
    username: str,
    is_admin: bool,
) -> dict[str, Any]:
    """Create or update an OIDC-authenticated user and sync its admin role."""
    cleaned_sub = subject.strip()
    cleaned_name = username.strip()[:64] or cleaned_sub[:64]
    existing = conn.execute(
        "SELECT id, username, is_admin, is_active FROM users "
        "WHERE auth_provider = 'oidc' AND external_subject = ?",
        (cleaned_sub,),
    ).fetchone()

    if existing is not None:
        if not existing["is_active"]:
            raise ValueError("This user account has been disabled.")
        new_admin = 1 if is_admin else 0
        target_name = existing["username"]
        if cleaned_name and cleaned_name != existing["username"]:
            collision = conn.execute(
                "SELECT id FROM users WHERE username = ? COLLATE NOCASE AND id != ?",
                (cleaned_name, existing["id"]),
            ).fetchone()
            if not collision:
                target_name = cleaned_name
        if target_name != existing["username"] or new_admin != existing["is_admin"]:
            conn.execute(
                "UPDATE users SET username = ?, is_admin = ? WHERE id = ?",
                (target_name, new_admin, existing["id"]),
            )
            record_audit(
                conn,
                "user",
                existing["id"],
                target_name,
                "update",
                target_name,
                {
                    "auth_provider": "oidc",
                    "is_admin": {"old": bool(existing["is_admin"]), "new": bool(new_admin)},
                },
            )
            conn.commit()
        return dict(
            conn.execute(
                "SELECT id, username, is_admin, is_active, auth_provider, created_at FROM users WHERE id = ?",
                (existing["id"],),
            ).fetchone()
        )

    candidate = cleaned_name
    if is_admin_user(candidate):
        candidate = f"{candidate}_sso"
    suffix = 2
    while conn.execute(
        "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (candidate,)
    ).fetchone():
        candidate = f"{cleaned_name[:58]}_{suffix}"
        suffix += 1

    cur = conn.execute(
        """
        INSERT INTO users (username, password_hash, is_admin, is_active, auth_provider, external_subject)
        VALUES (?, '!oidc', ?, 1, 'oidc', ?)
        """,
        (candidate, 1 if is_admin else 0, cleaned_sub),
    )
    user_id = cur.lastrowid
    record_audit(
        conn,
        "user",
        user_id,
        candidate,
        "create",
        candidate,
        {"auth_provider": "oidc", "is_admin": bool(is_admin)},
    )
    conn.commit()
    return dict(
        conn.execute(
            "SELECT id, username, is_admin, is_active, auth_provider, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    )


def create_user(
    conn: sqlite3.Connection, username: str, password: str, editor_label: str
) -> dict[str, Any]:
    cleaned = username.strip()
    if not USERNAME_RE.match(cleaned):
        raise ValueError(
            "Username must be 2-32 characters using letters, numbers, '.', '_', or '-'."
        )
    if not password:
        raise ValueError("Password cannot be empty.")
    if conn.execute(
        "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (cleaned,)
    ).fetchone():
        raise ValueError(f"User '{cleaned}' already exists.")
    cur = conn.execute(
        "INSERT INTO users (username, password_hash, is_admin, is_active) VALUES (?, ?, 0, 1)",
        (cleaned, hash_password(password)),
    )
    user_id = cur.lastrowid
    record_audit(
        conn,
        "user",
        user_id,
        cleaned,
        "create",
        editor_label,
        {"username": cleaned},
    )
    conn.commit()
    return dict(
        conn.execute(
            "SELECT id, username, is_admin, is_active, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    )


def reset_user_password(
    conn: sqlite3.Connection, user_id: int, new_password: str, editor_label: str
) -> str:
    row = conn.execute("SELECT id, username FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise ValueError("User not found.")
    if not new_password:
        raise ValueError("New password cannot be empty.")
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (hash_password(new_password), user_id),
    )
    record_audit(
        conn,
        "user",
        user_id,
        row["username"],
        "update",
        editor_label,
        {"password": "reset"},
    )
    conn.commit()
    return row["username"]


def toggle_user_active(
    conn: sqlite3.Connection, user_id: int, editor_label: str
) -> tuple[str, bool]:
    row = conn.execute(
        "SELECT id, username, is_active FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if not row:
        raise ValueError("User not found.")
    if is_admin_user(row["username"]):
        raise ValueError("Cannot disable the pacsadmin administrator account.")
    new_active = 0 if row["is_active"] else 1
    conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_active, user_id))
    record_audit(
        conn,
        "user",
        user_id,
        row["username"],
        "update",
        editor_label,
        {"is_active": {"old": bool(row["is_active"]), "new": bool(new_active)}},
    )
    conn.commit()
    return row["username"], bool(new_active)


def delete_user(conn: sqlite3.Connection, user_id: int, editor_label: str) -> str:
    row = conn.execute("SELECT id, username FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise ValueError("User not found.")
    if is_admin_user(row["username"]):
        raise ValueError("Cannot delete the pacsadmin administrator account.")
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    record_audit(
        conn,
        "user",
        user_id,
        row["username"],
        "delete",
        editor_label,
        {"deleted": row["username"]},
    )
    conn.commit()
    return row["username"]
