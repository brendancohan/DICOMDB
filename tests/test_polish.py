import pytest
from fastapi.testclient import TestClient

import app.config as app_config
from app.config import Settings
from app.database import get_connection
from app.models import bulk_update_modality_status, save_modality


def test_http_security_headers(
    authed_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    resp = authed_client.get("/")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "same-origin"
    assert "camera=()" in resp.headers["permissions-policy"]
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert "strict-transport-security" not in resp.headers

    cur = app_config.settings
    tls_settings = Settings(
        host=cur.host,
        port=cur.port,
        db_path=cur.db_path,
        secret_key=cur.secret_key,
        username=cur.username,
        default_password=cur.default_password,
        calling_aet=cur.calling_aet,
        cookie_secure=True,
        proxy_headers=cur.proxy_headers,
        forwarded_allow_ips=cur.forwarded_allow_ips,
    )
    monkeypatch.setattr("app.main.settings", tls_settings)
    tls_resp = authed_client.get("/")
    assert "max-age=31536000" in tls_resp.headers["strict-transport-security"]


def test_human_readable_audit_diffs_and_csv_export(authed_client: TestClient) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        mod_id = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Diff CT", "modality_type": "CT", "status": "Active"},
            ae_titles=[{"ae_title": "DIFF_CT", "role_label": "Store", "ip_address": "10.0.0.5", "port": "104", "notes": ""}],
            routes=[],
            editor_label="tester",
        )
        bulk_update_modality_status(conn, [mod_id], "Maintenance", "tester")

    audit_page = authed_client.get("/audit?q=Diff+CT")
    assert audit_page.status_code == 200
    assert "status: Active -&gt; Maintenance" in audit_page.text

    detail = authed_client.get(f"/modalities/{mod_id}")
    assert detail.status_code == 200
    assert "status: Active -&gt; Maintenance" in detail.text
    assert "copyText('DIFF_CT', this)" in detail.text

    csv_resp = authed_client.get("/audit/export?entity_type=modality&q=Diff+CT")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "Diff CT" in csv_resp.text
    assert "Timestamp,User,Entity Type" in csv_resp.text


def test_inventory_quick_filter_pills(authed_client: TestClient) -> None:
    home = authed_client.get("/")
    assert home.status_code == 200
    assert "/?status=Active" in home.text
    assert "/?status=Maintenance" in home.text
    assert "/?connectivity=fail" in home.text
