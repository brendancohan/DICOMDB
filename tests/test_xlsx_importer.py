import io
import re

from fastapi.testclient import TestClient
from openpyxl import Workbook

import app.config as app_config
from app.database import get_connection
from app.models import create_field_definition, list_modalities, save_destination, save_modality
from app.xlsx_importer import _parse_ae_entries, inspect_xlsx_workbook, suggest_column_mapping


def _make_workbook_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(name)
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_inspect_xlsx_workbook_and_suggest_mapping() -> None:
    data = _make_workbook_bytes(
        {
            "Overview": [["Metadata", "Value"]],
            "Modalities": [
                ["Title Banner", None, None, None],
                ["Device Name", "Type", "IP Address", "AE Title", "Asset Tag", None],
                ["CT-01", "CT", "10.0.1.10", "CT_01_AET", "AT-100", None],
                ["MR-01", "MR", "10.0.1.20", "MR_01_AET", "AT-200", None],
            ],
        }
    )
    info = inspect_xlsx_workbook(data, header_row=2)
    assert info["selected_sheet"] == "Modalities"
    assert info["total_rows"] == 2
    assert [h["name"] for h in info["headers"]] == ["Device Name", "Type", "IP Address", "AE Title", "Asset Tag"]

    mapping = suggest_column_mapping(info["headers"], [{"key": "asset_tag", "label": "Asset Tag"}])
    assert mapping == {
        0: "device_name",
        1: "modality_type",
        2: "ip_address",
        3: "ae_title",
        4: "custom:asset_tag",
    }


def test_parse_ae_entries_formats() -> None:
    entries, warnings = _parse_ae_entries("CT_STORE (Store) [10.0.0.5:104]; CT_MWL (MWL)")
    assert warnings == []
    assert entries == [
        {"ae_title": "CT_STORE", "role_label": "Store", "ip_address": "10.0.0.5", "port": 104, "notes": ""},
        {"ae_title": "CT_MWL", "role_label": "MWL", "ip_address": "", "port": None, "notes": ""},
    ]

    plain_entries, plain_warnings = _parse_ae_entries("US_AET1\nUS_AET2", role_cell="Store", port_cell="4006")
    assert plain_warnings == []
    assert len(plain_entries) == 2
    assert plain_entries[0]["port"] == 4006
    assert plain_entries[1]["role_label"] == "Store"


def test_xlsx_import_admin_forbidden(admin_client: TestClient) -> None:
    resp = admin_client.get("/import/xlsx")
    assert resp.status_code == 403


def test_xlsx_import_validation(authed_client: TestClient) -> None:
    bad_resp = authed_client.post(
        "/import/xlsx/upload",
        files={"file": ("not_excel.txt", b"hello", "text/plain")},
    )
    assert bad_resp.status_code == 400
    assert "valid .xlsx" in bad_resp.text


def test_xlsx_import_upload_preview_commit_and_upsert(authed_client: TestClient) -> None:
    conn = get_connection(app_config.settings.db_path)
    try:
        create_field_definition(conn, "Asset Tag", "text", [], "General", True, False, "testuser")
        create_field_definition(conn, "Room Notes", "text", [], "General", False, False, "testuser")
        dest_id = save_destination(
            conn,
            None,
            {"name": "Main PACS", "dest_type": "PACS", "ae_title": "MAINPACS", "ip_address": "10.1.1.5", "port": 104, "notes": ""},
            "testuser",
        )
        existing_id = save_modality(
            conn,
            None,
            {
                "device_name": "CT-Existing",
                "modality_type": "CT",
                "manufacturer": "GE",
                "model": "Revolution",
                "location": "ER",
                "ip_address": "10.0.0.50",
                "status": "Active",
                "notes": "Original",
                "custom_fields": {"room_notes": "Keep me"},
            },
            [{"ae_title": "CT_EXIST_AE", "role_label": "Store", "ip_address": "", "port": 104, "notes": ""}],
            [{"destination_id": dest_id, "ae_index": 0, "direction": "Send", "notes": "Primary"}],
            "testuser",
        )
    finally:
        conn.close()

    wb_bytes = _make_workbook_bytes(
        {
            "Modalities": [
                ["Device Name", "Type", "IP Address", "AE Title", "Asset Tag"],
                ["CT-Existing", "CT", "10.0.0.51", "CT_EXIST_AE (Store) [10.0.0.51:104]", "AT-001"],
                ["MR-New", "MR", "10.0.0.60", "MR_NEW_AE", "AT-002"],
            ]
        }
    )

    up_resp = authed_client.post(
        "/import/xlsx/upload",
        files={"file": ("sharepoint_modalities.xlsx", wb_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up_resp.status_code == 200
    token_match = re.search(r'name="token" value="([0-9a-f]{32})"', up_resp.text)
    assert token_match is not None
    token = token_match.group(1)

    form_data = {
        "token": token,
        "filename": "sharepoint_modalities.xlsx",
        "sheet_name": "Modalities",
        "header_row": "1",
        "match_mode": "update_by_name",
        "col_0": "device_name",
        "col_1": "modality_type",
        "col_2": "ip_address",
        "col_3": "ae_title",
        "col_4": "custom:asset_tag",
    }
    prev_resp = authed_client.post("/import/xlsx/preview", data=form_data)
    assert prev_resp.status_code == 200
    assert "Create: 1" in prev_resp.text
    assert "Update: 1" in prev_resp.text

    commit_resp = authed_client.post("/import/xlsx/commit", data=form_data)
    assert commit_resp.status_code == 200
    assert "Created: 1" in commit_resp.text
    assert "Updated: 1" in commit_resp.text

    conn = get_connection(app_config.settings.db_path)
    try:
        mods = list_modalities(conn)
        by_name = {m["device_name"]: m for m in mods}
        assert set(by_name.keys()) == {"CT-Existing", "MR-New"}

        updated = by_name["CT-Existing"]
        assert updated["id"] == existing_id
        assert updated["ip_address"] == "10.0.0.51"
        assert updated["custom_fields"]["asset_tag"] == "AT-001"
        assert updated["custom_fields"]["room_notes"] == "Keep me"
        assert len(updated["routes"]) == 1
        assert updated["routes"][0]["ae_title"] == "CT_EXIST_AE"

        created = by_name["MR-New"]
        assert created["modality_type"] == "MR"
        assert created["ae_titles"][0]["ae_title"] == "MR_NEW_AE"

        audit_row = conn.execute(
            "SELECT * FROM audit_log WHERE entity_type = 'xlsx_import' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert audit_row is not None
        assert audit_row["editor_label"] == "testuser"
    finally:
        conn.close()

    # Re-import with skip_existing
    up_resp2 = authed_client.post(
        "/import/xlsx/upload",
        files={"file": ("sharepoint_modalities.xlsx", wb_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    token2 = re.search(r'name="token" value="([0-9a-f]{32})"', up_resp2.text).group(1)
    skip_resp = authed_client.post(
        "/import/xlsx/preview",
        data={
            "token": token2,
            "filename": "sharepoint_modalities.xlsx",
            "sheet_name": "Modalities",
            "header_row": "1",
            "match_mode": "skip_existing",
            "col_0": "device_name",
        },
    )
    assert skip_resp.status_code == 200
    assert "Skip: 2" in skip_resp.text


def test_xlsx_export_import_roundtrip(authed_client: TestClient) -> None:
    wb_bytes = _make_workbook_bytes(
        {
            "Modalities": [
                ["Device Name", "Type", "IP Address", "AE Title"],
                ["US-Roundtrip", "US", "10.2.3.4", "US_RT_AE (Store) [10.2.3.4:104]"],
            ]
        }
    )
    up = authed_client.post(
        "/import/xlsx/upload",
        files={"file": ("init.xlsx", wb_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    token = re.search(r'name="token" value="([0-9a-f]{32})"', up.text).group(1)
    authed_client.post(
        "/import/xlsx/commit",
        data={
            "token": token,
            "filename": "init.xlsx",
            "sheet_name": "Modalities",
            "header_row": "1",
            "match_mode": "update_by_name",
            "col_0": "device_name",
            "col_1": "modality_type",
            "col_2": "ip_address",
            "col_3": "ae_title",
        },
    )

    export_resp = authed_client.get("/export/xlsx")
    assert export_resp.status_code == 200
    info = inspect_xlsx_workbook(export_resp.content)
    assert info["selected_sheet"] == "Modalities"
    assert info["total_rows"] == 1
    assert info["sample_rows"][0][1] == "US-Roundtrip"
