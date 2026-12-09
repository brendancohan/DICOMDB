import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

import app.config as app_config
from app.backup_utils import run_redundant_backup
from app.config import Settings
from app.database import get_connection
from app.models import (
    create_field_definition,
    get_modality,
    record_ae_check_result,
    save_destination,
    save_modality,
)


def test_prometheus_and_json_metrics(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unauthenticated without token -> 401
    assert client.get("/metrics").status_code == 401
    assert client.get("/api/metrics").status_code == 401

    with get_connection(app_config.settings.db_path) as conn:
        mod_id = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Metrics CT", "modality_type": "CT", "status": "Active"},
            ae_titles=[{"ae_title": "MET_CT", "role_label": "Store", "ip_address": "10.0.0.1", "port": "104", "notes": ""}],
            routes=[],
            editor_label="tester",
        )
        mod = get_modality(conn, mod_id)
        assert mod is not None
        record_ae_check_result(conn, mod["ae_titles"][0]["id"], "echo", False, "Timeout")

    cur = app_config.settings
    new_settings = Settings(
        host=cur.host,
        port=cur.port,
        db_path=cur.db_path,
        secret_key=cur.secret_key,
        username=cur.username,
        default_password=cur.default_password,
        calling_aet=cur.calling_aet,
        cookie_secure=cur.cookie_secure,
        proxy_headers=cur.proxy_headers,
        forwarded_allow_ips=cur.forwarded_allow_ips,
        metrics_token="secret-metrics-token",
    )
    monkeypatch.setattr("app.config.settings", new_settings)
    monkeypatch.setattr("app.main.settings", new_settings)

    prom = client.get("/metrics", headers={"Authorization": "Bearer secret-metrics-token"})
    assert prom.status_code == 200
    assert 'dicomdb_modalities_total{status="Active"} 1' in prom.text
    assert "dicomdb_active_modalities_echo_failed 1" in prom.text

    js = client.get("/api/metrics", headers={"Authorization": "Bearer secret-metrics-token"})
    assert js.status_code == 200
    data = js.json()
    assert data["active_echo_failed"] == 1
    assert data["failing_modalities"][0]["device_name"] == "Metrics CT"


def test_full_zip_backup_redundant_targets_and_restore(
    admin_client: TestClient, tmp_path: Path
) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        mod_id = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Zip CT", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )
    att_dir = Path(app_config.settings.db_path).parent / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    att_file = att_dir / f"{mod_id}_manual.pdf"
    att_file.write_bytes(b"%PDF-1.4 manual")

    # Download full .zip
    dl = admin_client.get("/backup/download-zip")
    assert dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl.content), "r") as zf:
        names = zf.namelist()
        assert "pacs_inventory.db" in names
        assert f"attachments/{mod_id}_manual.pdf" in names

    # Redundant backup to two directories + one invalid path
    dir1 = tmp_path / "b1"
    dir2 = tmp_path / "b2"
    bad_file = tmp_path / "not_a_dir"
    bad_file.write_text("x", encoding="utf-8")
    res = run_redundant_backup(app_config.settings.db_path, [str(dir1), str(dir2), str(bad_file)])
    assert res[0]["ok"] is True and len(list(dir1.glob("dicomdb_backup_*.zip"))) == 1
    assert res[1]["ok"] is True and len(list(dir2.glob("dicomdb_backup_*.zip"))) == 1
    assert res[2]["ok"] is False

    # Delete attachment & modality, then restore from .zip
    att_file.unlink()
    with get_connection(app_config.settings.db_path) as conn:
        conn.execute("DELETE FROM modalities WHERE id = ?", (mod_id,))
        conn.commit()
    assert "Zip CT" not in admin_client.get("/").text

    restored = admin_client.post(
        "/backup/restore",
        files={"file": ("full.zip", dl.content, "application/zip")},
    )
    assert restored.status_code == 200
    assert "Zip CT" in admin_client.get("/").text
    assert att_file.is_file()


def test_individual_modality_config_sheet_builtin_and_custom_template(
    authed_client: TestClient,
) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        create_field_definition(
            conn,
            label="Room Number",
            field_type="text",
            options=[],
            section="General",
            show_in_table=True,
            is_required=False,
            editor_label="tester",
        )
        dest_id = save_destination(
            conn,
            dest_id=None,
            data={"name": "Main PACS", "dest_type": "PACS", "ae_title": "MAIN_PACS"},
            editor_label="tester",
        )
        mod_id = save_modality(
            conn,
            modality_id=None,
            data={
                "device_name": "ED CT 1",
                "modality_type": "CT",
                "ip_address": "10.1.2.3",
                "status": "Active",
                "custom_fields": {"room_number": "ED-101"},
            },
            ae_titles=[{"ae_title": "ED_CT1", "role_label": "Store", "ip_address": "", "port": "104", "notes": ""}],
            routes=[{"destination_id": dest_id, "ae_index": 0, "direction": "Send", "notes": ""}],
            editor_label="tester",
        )

    # 1. Built-in template
    resp = authed_client.get(f"/modalities/{mod_id}/config-sheet")
    assert resp.status_code == 200
    wb = load_workbook(io.BytesIO(resp.content))
    ws = wb.active
    assert ws is not None
    all_text = "\n".join(str(c.value or "") for row in ws.iter_rows() for c in row)
    assert "ED CT 1" in all_text
    assert "ED_CT1" in all_text
    assert "Main PACS" in all_text
    assert "ED-101" in all_text

    # 2. Upload custom template with {{placeholders}}
    tpl_wb = Workbook()
    tpl_ws = tpl_wb.active
    assert tpl_ws is not None
    tpl_ws.append(["Device", "{{device_name}}"])
    tpl_ws.append(["AE", "{{ae_title}}"])
    tpl_ws.append(["Room", "{{cf.room_number}}"])
    tpl_buf = io.BytesIO()
    tpl_wb.save(tpl_buf)

    up = authed_client.post(
        "/backup/config-sheet-template",
        files={
            "file": (
                "template.xlsx",
                tpl_buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert up.status_code == 200

    custom_resp = authed_client.get(f"/modalities/{mod_id}/config-sheet")
    assert custom_resp.status_code == 200
    c_wb = load_workbook(io.BytesIO(custom_resp.content))
    c_ws = c_wb.active
    assert c_ws is not None
    assert c_ws["B1"].value == "ED CT 1"
    assert c_ws["B2"].value == "ED_CT1"
    assert c_ws["B3"].value == "ED-101"

    # 3. Revert to built-in
    del_tpl = authed_client.post("/backup/config-sheet-template/delete")
    assert del_tpl.status_code == 200


def test_dark_mode_toggle_rendered(authed_client: TestClient) -> None:
    home = authed_client.get("/")
    assert home.status_code == 200
    assert 'id="theme-toggle-btn"' in home.text
    assert "dicomdb_theme" in home.text
