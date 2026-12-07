import io
import re
import zipfile

from fastapi.testclient import TestClient
from openpyxl import Workbook

import app.config as app_config
from app.config_sheet_importer import parse_config_sheet_xlsx
from app.database import DEFAULT_MODALITY_TYPES, get_connection
from app.models import list_destinations, list_modalities


def _make_ais_xlsx(
    mod_type: str = "CT",
    ae_title: str = "CAMDRCT01",
    ip: str = "10.28.45.75",
    port: int = 104,
    subnet: str = "255.255.255.192",
    gateway: str = "10.28.45.65",
    make_model: str = "Make/Model",
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["CA - SimonMed (AIS)"])
    ws.append([])
    ws.append([])
    ws.append(["", make_model, "", "", "Address"])
    ws.append([])
    ws.append(["Modality Info"])
    ws.append([mod_type, "AE Title:", ae_title])
    ws.append(["", "IP Address:", ip])
    ws.append(["", "Subnet:", subnet])
    ws.append(["", "Gateway:", gateway])
    ws.append(["", "Port:", port])
    ws.append(["PACS Destination Info"])
    ws.append(["Primary Send", "AE Title:", "AISEXTMOD3"])
    ws.append(["", "IP Address:", "10.46.3.90"])
    ws.append(["", "Port:", 5000])
    ws.append([])
    ws.append(["Worklist Info"])
    ws.append(["", "AE Title:", "CAMDRCTWL"])
    ws.append(["", "IP Address:", "10.46.4.170"])
    ws.append(["", "Port:", 5010])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_exa_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "MRI Template"
    ws.append(["", "", "", "EXA Site Name Here."])
    ws.append([])
    ws.append([])
    ws.append(["LOCAL CONFIGURATION"])
    ws.append(["", "Site Name:", "", "Scottsdale", "Modality AE Title:", "", "AZSCMR01", "", "Subnet:", "", "255.255.255.192"])
    ws.append(["", "Site Code:", "", "SCT", "Modality IP:", "", "10.10.20.30", "", "Gateway:", "", "10.10.20.1"])
    ws.append(["", "Serial Number:", "", "SN12345", "Modality Port:", "", 104])
    ws.append([])
    ws.append(["DEVICE INFORMATION"])
    ws.append(["", "Make / Model:", "", "Siemens Verio", "", "", "MAC Address", "", "AA:BB:CC:DD:EE:FF"])
    ws.append(["", "Location / Room:", "", "MRI 1"])
    ws.append([])
    ws.append([])
    ws.append(["DESTINATION CONFIGURATION"])
    ws.append(["PRIMARY PACS"])
    ws.append(["", "AE Title", "AISEXTMOD3"])
    ws.append(["", "IP Address", "10.46.3.90"])
    ws.append(["", "Port", 5000])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_ais_and_exa_config_sheets() -> None:
    ais_bytes = _make_ais_xlsx(mod_type="PET01", make_model="Siemens Symbia")
    ais = parse_config_sheet_xlsx(
        ais_bytes,
        "California/SimonMed Central CA Madera/CA - Madera (MDR) PET 01.xlsx",
        list(DEFAULT_MODALITY_TYPES),
    )
    assert ais["layout"] == "ais"
    assert ais["modality_type"] == "PT"
    assert ais["manufacturer"] == "Siemens"
    assert ais["model"] == "Symbia"
    assert ais["location"] == "SimonMed Central CA Madera"
    assert ais["extras"]["subnet"] == "255.255.255.192"
    assert len(ais["destinations"]) == 2
    assert ais["is_template"] is False

    exa = parse_config_sheet_xlsx(
        _make_exa_xlsx(),
        "Arizona/AZ - Scottsdale MRI 01.xlsx",
        list(DEFAULT_MODALITY_TYPES),
    )
    assert exa["layout"] == "exa"
    assert exa["modality_type"] == "MR"
    assert exa["ae_title"] == "AZSCMR01"
    assert exa["ip_address"] == "10.10.20.30"
    assert exa["manufacturer"] == "Siemens"
    assert exa["extras"]["serial_number"] == "SN12345"
    assert len(exa["destinations"]) == 1


def test_config_sheets_admin_forbidden(admin_client: TestClient) -> None:
    resp = admin_client.get("/import/config-sheets")
    assert resp.status_code == 403


def test_config_sheets_zip_batch_preview_commit_and_idempotency(authed_client: TestClient) -> None:
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("CA/Site A/CA - Site A CT 01.xlsx", _make_ais_xlsx())
        zf.writestr("CA/Templates/CA - Template CT 01.xlsx", _make_ais_xlsx(ae_title="", ip=""))
    zip_bytes = zip_buf.getvalue()

    prev = authed_client.post(
        "/import/config-sheets/preview",
        files=[("files", ("batch.zip", zip_bytes, "application/zip"))],
        data={"match_mode": "update_by_name", "skip_templates": "1", "auto_create_fields": "1"},
    )
    assert prev.status_code == 200
    assert "Create: 1" in prev.text
    assert "Skip: 1" in prev.text
    token = re.search(r'name="token" value="([0-9a-f]{32})"', prev.text).group(1)

    commit = authed_client.post(
        "/import/config-sheets/commit",
        data={
            "token": token,
            "source_name": "batch.zip",
            "match_mode": "update_by_name",
            "skip_templates": "1",
            "auto_create_fields": "1",
        },
    )
    assert commit.status_code == 200
    assert "Created: 1" in commit.text
    assert "Destinations Created: 2" in commit.text

    conn = get_connection(app_config.settings.db_path)
    try:
        mods = list_modalities(conn)
        assert len(mods) == 1
        m = mods[0]
        assert m["device_name"] == "CA - Site A CT 01"
        assert m["custom_fields"]["subnet"] == "255.255.255.192"
        assert len(m["routes"]) == 2
        assert len(list_destinations(conn)) == 2
    finally:
        conn.close()

    # Re-import same zip with update_by_name -> 0 new destinations, 0 duplicate routes
    prev2 = authed_client.post(
        "/import/config-sheets/preview",
        files=[("files", ("batch.zip", zip_bytes, "application/zip"))],
        data={"match_mode": "update_by_name", "skip_templates": "1", "auto_create_fields": "1"},
    )
    token2 = re.search(r'name="token" value="([0-9a-f]{32})"', prev2.text).group(1)
    commit2 = authed_client.post(
        "/import/config-sheets/commit",
        data={
            "token": token2,
            "source_name": "batch.zip",
            "match_mode": "update_by_name",
            "skip_templates": "1",
            "auto_create_fields": "1",
        },
    )
    assert commit2.status_code == 200
    assert "Updated: 1" in commit2.text
    assert "Destinations Created: 0" in commit2.text
