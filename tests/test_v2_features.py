import asyncio
import base64
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import app.config as app_config
from app.config import Settings
from app.database import get_connection
from app.models import (
    create_user,
    get_modality,
    list_modality_attachments,
    save_destination,
    save_modality,
)
from app.oidc import clear_discovery_cache
from app.scheduler import run_active_echo_sweep


def test_sortable_columns_inventory_destinations_audit(authed_client: TestClient) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Alpha CT", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )
        save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Zulu MR", "modality_type": "MR", "status": "Maintenance"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )
        save_destination(
            conn,
            dest_id=None,
            data={"name": "Alpha PACS", "dest_type": "PACS"},
            editor_label="tester",
        )
        save_destination(
            conn,
            dest_id=None,
            data={"name": "Zulu VNA", "dest_type": "VNA"},
            editor_label="tester",
        )

    inv_desc = authed_client.get("/?sort_by=device_name&sort_dir=desc")
    assert inv_desc.status_code == 200
    assert inv_desc.text.index("Zulu MR") < inv_desc.text.index("Alpha CT")

    # Invalid sort_by falls back cleanly
    inv_bad = authed_client.get("/?sort_by=DROP_TABLE&sort_dir=asc")
    assert inv_bad.status_code == 200
    assert inv_bad.text.index("Alpha CT") < inv_bad.text.index("Zulu MR")

    dest_desc = authed_client.get("/destinations?sort_by=name&sort_dir=desc")
    assert dest_desc.status_code == 200
    assert dest_desc.text.index("Zulu VNA") < dest_desc.text.index("Alpha PACS")

    audit_asc = authed_client.get("/audit?sort_by=entity_type&sort_dir=asc")
    assert audit_asc.status_code == 200


def test_viewer_role_local_and_permissions(client: TestClient) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        u = create_user(conn, "viewer1", "viewpass", "pacsadmin", role="viewer")
        assert u["role"] == "viewer"

    login = client.post(
        "/login",
        data={"username": "viewer1", "password": "viewpass"},
        follow_redirects=False,
    )
    assert login.status_code == 303

    home = client.get("/")
    assert home.status_code == 200
    assert "read-only Viewer" in home.text
    assert "+ Add Modality" not in home.text

    # Read-only views & exports work
    for path in ("/destinations", "/fields", "/conflicts", "/audit", "/export/csv"):
        assert client.get(path).status_code == 200

    # Mutations are forbidden (403)
    assert (
        client.post(
            "/modalities/new",
            data={"device_name": "Blocked", "modality_type": "CT", "status": "Active"},
        ).status_code
        == 403
    )
    assert (
        client.post("/backup/settings", data={"calling_aet": "BLOCKED"}).status_code
        == 403
    )
    assert (
        client.post("/backup/modality-types", data={"name": "BLOCKED"}).status_code
        == 403
    )


def test_oidc_viewer_group_mapping(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        oidc_enabled=True,
        oidc_issuer="https://login.example.com/tenant/v2.0",
        oidc_client_id="dicomdb-client",
        oidc_admin_groups=("PACS-Admins",),
        oidc_editor_groups=("PACS-Editors",),
        oidc_viewer_groups=("PACS-Viewers",),
    )
    for mod in (
        "app.config.settings",
        "app.auth.settings",
        "app.deps.settings",
        "app.oidc.settings",
        "app.routes.auth_routes.settings",
    ):
        monkeypatch.setattr(mod, new_settings)
    clear_discovery_cache()

    monkeypatch.setattr(
        "app.routes.auth_routes.fetch_discovery",
        lambda issuer: {
            "authorization_endpoint": "https://login.example.com/authorize",
            "token_endpoint": "https://login.example.com/token",
        },
    )
    start = client.get("/auth/oidc/login", follow_redirects=False)
    qs = parse_qs(urlparse(start.headers["location"]).query)
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "iss": "https://login.example.com/tenant/v2.0",
                    "aud": "dicomdb-client",
                    "exp": int(time.time()) + 300,
                    "nonce": qs["nonce"][0],
                    "sub": "sub-viewer-1",
                    "preferred_username": "helpdesk@hospital.org",
                    "groups": ["PACS-Viewers"],
                }
            ).encode("utf-8")
        )
        .rstrip(b"=")
        .decode("ascii")
    )
    monkeypatch.setattr(
        "app.routes.auth_routes.exchange_code_for_tokens",
        lambda *args, **kwargs: {"id_token": f"{header}.{payload}.sig"},
    )
    monkeypatch.setattr("app.routes.auth_routes.fetch_userinfo", lambda d, t: {})
    cb = client.get(
        f"/auth/oidc/callback?code=c&state={qs['state'][0]}",
        follow_redirects=False,
    )
    assert cb.status_code == 303
    assert "read-only Viewer" in client.get("/").text
    assert (
        client.post(
            "/modalities/new",
            data={"device_name": "X", "modality_type": "CT", "status": "Active"},
        ).status_code
        == 403
    )


def test_scheduled_echo_sweep_and_topbar_alert(
    authed_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        m_active = save_modality(
            conn,
            modality_id=None,
            data={
                "device_name": "Active Fail CT",
                "modality_type": "CT",
                "ip_address": "10.0.0.1",
                "status": "Active",
            },
            ae_titles=[{"ae_title": "ACT_FAIL", "role_label": "Store", "ip_address": "", "port": "104", "notes": ""}],
            routes=[],
            editor_label="tester",
        )
        m_maint = save_modality(
            conn,
            modality_id=None,
            data={
                "device_name": "Maint CT",
                "modality_type": "CT",
                "ip_address": "10.0.0.2",
                "status": "Maintenance",
            },
            ae_titles=[{"ae_title": "MAINT_AE", "role_label": "Store", "ip_address": "", "port": "104", "notes": ""}],
            routes=[],
            editor_label="tester",
        )

    monkeypatch.setattr(
        "app.scheduler.test_dicom_echo",
        lambda host, port, called_aet, calling_aet: {
            "ok": False,
            "status": None,
            "latency_ms": None,
            "message": "Timed out",
        },
    )
    summary = asyncio.run(run_active_echo_sweep(app_config.settings.db_path))
    assert summary == {"ok_count": 0, "fail_count": 1}

    with get_connection(app_config.settings.db_path) as conn:
        act = get_modality(conn, m_active)
        mnt = get_modality(conn, m_maint)
        assert act is not None and act["ae_titles"][0]["last_check_ok"] == 0
        assert mnt is not None and mnt["ae_titles"][0]["last_check_ok"] is None

    home = authed_client.get("/?connectivity=fail")
    assert home.status_code == 200
    assert "Active modalities with failed connectivity checks" in home.text
    assert "Active Fail CT" in home.text
    assert "Maint CT" not in home.text


def test_modality_attachments_upload_download_delete(authed_client: TestClient) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        mod_id = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Attach CT", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )

    # Disallowed extension rejected
    bad = authed_client.post(
        f"/modalities/{mod_id}/attachments",
        files={"file": ("study.dcm", b"DICM", "application/dicom")},
        data={"description": "PHI"},
        follow_redirects=False,
    )
    assert bad.status_code == 303
    assert "attachment_err=" in bad.headers["location"]

    # Allowed PDF uploaded
    ok = authed_client.post(
        f"/modalities/{mod_id}/attachments",
        files={"file": ("conformance.pdf", b"%PDF-1.4 test", "application/pdf")},
        data={"description": "DICOM Conformance Statement"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert "attachment_msg=" in ok.headers["location"]

    with get_connection(app_config.settings.db_path) as conn:
        atts = list_modality_attachments(conn, mod_id)
    assert len(atts) == 1
    att_id = atts[0]["id"]
    stored_path = Path(app_config.settings.db_path).parent / "attachments" / atts[0]["stored_filename"]
    assert stored_path.is_file()

    dl = authed_client.get(f"/modalities/{mod_id}/attachments/{att_id}")
    assert dl.status_code == 200
    assert dl.content == b"%PDF-1.4 test"
    assert dl.headers["x-content-type-options"] == "nosniff"
    assert "attachment;" in dl.headers["content-disposition"]

    del_resp = authed_client.post(
        f"/modalities/{mod_id}/attachments/{att_id}/delete",
        follow_redirects=False,
    )
    assert del_resp.status_code == 303
    assert not stored_path.exists()
