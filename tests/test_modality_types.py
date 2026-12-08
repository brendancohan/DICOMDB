import io

from docx import Document
from fastapi.testclient import TestClient

import app.config as app_config
from app.database import DEFAULT_MODALITY_TYPES, get_connection
from app.models import list_audit_logs


def _get_type_id(name: str) -> int:
    conn = get_connection(app_config.settings.db_path)
    try:
        row = conn.execute("SELECT id FROM modality_types WHERE name = ?", (name,)).fetchone()
        assert row is not None
        return row["id"]
    finally:
        conn.close()


def test_default_modality_types_seeded(authed_client: TestClient):
    for url in ("/", "/modalities/new", "/backup"):
        resp = authed_client.get(url)
        assert resp.status_code == 200
        for t in DEFAULT_MODALITY_TYPES:
            assert t in resp.text


def test_add_rename_move_delete_modality_type(authed_client: TestClient):
    # Add a new modality type
    resp = authed_client.post(
        "/backup/modality-types",
        data={"name": "DEXA", "editor_label": "AT"},
    )
    assert resp.status_code == 200
    assert "Modality type &#39;DEXA&#39; added." in resp.text or "DEXA" in resp.text

    # Appears in new modality form and inventory filter
    assert "DEXA" in authed_client.get("/modalities/new").text
    assert "DEXA" in authed_client.get("/").text

    # Duplicate (case-insensitive) and blank rejected
    dup_resp = authed_client.post("/backup/modality-types", data={"name": "dexa"})
    assert dup_resp.status_code == 400
    blank_resp = authed_client.post("/backup/modality-types", data={"name": "   "})
    assert blank_resp.status_code == 400

    # Create a modality using the new type
    create_resp = authed_client.post(
        "/modalities/new",
        data={
            "device_name": "Bone Density 1",
            "modality_type": "DEXA",
            "status": "Active",
            "ae_title": ["DEXA_1"],
            "ae_role_label": ["Store"],
            "ae_ip_address": [""],
            "ae_port": ["104"],
            "ae_notes": [""],
        },
        follow_redirects=False,
    )
    assert create_resp.status_code == 303
    mod_url = create_resp.headers["location"]

    # Deleting in-use type fails
    dexa_id = _get_type_id("DEXA")
    del_in_use = authed_client.post(f"/backup/modality-types/{dexa_id}/delete")
    assert del_in_use.status_code == 400
    assert "currently use it" in del_in_use.text

    # Rename DEXA -> BMD and verify existing modality updates
    rename_resp = authed_client.post(
        f"/backup/modality-types/{dexa_id}/update",
        data={"name": "BMD", "editor_label": "AT"},
    )
    assert rename_resp.status_code == 200
    assert "updated 1 modality" in rename_resp.text
    assert "BMD" in authed_client.get(mod_url).text
    assert "BMD" in authed_client.get("/modalities/new").text

    # Move BMD up and verify order changes
    move_resp = authed_client.post(
        f"/backup/modality-types/{dexa_id}/move",
        data={"direction": "up"},
        follow_redirects=False,
    )
    assert move_resp.status_code == 303

    # Add an unused type and delete it
    authed_client.post("/backup/modality-types", data={"name": "TEMP_TYPE", "editor_label": "AT"})
    temp_id = _get_type_id("TEMP_TYPE")
    del_resp = authed_client.post(
        f"/backup/modality-types/{temp_id}/delete",
        data={"editor_label": "AT"},
    )
    assert del_resp.status_code == 200
    assert "TEMP_TYPE" not in authed_client.get("/modalities/new").text

    # Verify audit log entries for modality_type
    conn = get_connection(app_config.settings.db_path)
    try:
        logs = list_audit_logs(conn, entity_type="modality_type", limit=20)
        actions = {(log["entity_name"], log["action"]) for log in logs}
        assert ("DEXA", "create") in actions
        assert ("BMD", "update") in actions
        assert ("TEMP_TYPE", "delete") in actions
    finally:
        conn.close()


def test_docx_import_uses_custom_modality_types(authed_client: TestClient):
    authed_client.post("/backup/modality-types", data={"name": "BMD"})

    doc = Document()
    doc.add_paragraph("New BMD Scanner")
    doc.add_paragraph("IP: 10.20.30.40 Port: 104")
    buf = io.BytesIO()
    doc.save(buf)

    resp = authed_client.post(
        "/import/parse",
        files={
            "file": (
                "bmd_scanner.docx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert resp.status_code == 200
    assert '<option value="BMD" selected>BMD</option>' in resp.text
