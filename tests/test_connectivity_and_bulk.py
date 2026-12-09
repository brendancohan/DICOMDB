from fastapi.testclient import TestClient

import app.config as app_config
from app.database import get_connection
from app.models import get_modality, save_destination, save_modality


def test_persisted_tcp_and_echo_results(authed_client: TestClient, monkeypatch) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        mod_id = save_modality(
            conn,
            modality_id=None,
            data={
                "device_name": "Conn CT 1",
                "modality_type": "CT",
                "ip_address": "10.10.1.10",
                "status": "Active",
            },
            ae_titles=[
                {
                    "ae_title": "CONN_CT1",
                    "role_label": "Store",
                    "ip_address": "",
                    "port": "104",
                    "notes": "",
                }
            ],
            routes=[],
            editor_label="tester",
        )
        mod = get_modality(conn, mod_id)
        assert mod is not None
        ae_id = mod["ae_titles"][0]["id"]

    monkeypatch.setattr(
        "app.routes.modality_routes.test_tcp_connection",
        lambda host, port: {"ok": True, "latency_ms": 4.2, "message": "TCP OK (4.2 ms)"},
    )
    tcp_resp = authed_client.post(
        "/api/test-tcp",
        json={"host": "10.10.1.10", "port": 104, "ae_title_id": ae_id},
    )
    assert tcp_resp.status_code == 200
    assert tcp_resp.json()["checked_at"]

    detail = authed_client.get(f"/modalities/{mod_id}")
    assert detail.status_code == 200
    assert "TCP: TCP OK (4.2 ms)" in detail.text

    inv = authed_client.get("/")
    assert inv.status_code == 200
    assert "OK" in inv.text
    assert 'data-col="core:connectivity"' in inv.text

    # Editing unrelated modality field preserves persisted check
    with get_connection(app_config.settings.db_path) as conn:
        save_modality(
            conn,
            modality_id=mod_id,
            data={
                "device_name": "Conn CT 1",
                "modality_type": "CT",
                "ip_address": "10.10.1.10",
                "location": "Room 2",
                "status": "Active",
            },
            ae_titles=[
                {
                    "ae_title": "CONN_CT1",
                    "role_label": "Store",
                    "ip_address": "",
                    "port": "104",
                    "notes": "",
                }
            ],
            routes=[],
            editor_label="tester",
        )
        mod_after = get_modality(conn, mod_id)
        assert mod_after is not None
        assert mod_after["ae_titles"][0]["last_check_ok"] == 1


def test_bulk_status_and_route_assignment(authed_client: TestClient) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        m1 = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Bulk CT 1", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )
        m2 = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Bulk CT 2", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )
        dest_id = save_destination(
            conn,
            dest_id=None,
            data={"name": "Bulk PACS", "dest_type": "PACS"},
            editor_label="tester",
        )

    status_resp = authed_client.post(
        "/modalities/bulk-status",
        data={"modality_ids": [str(m1), str(m2)], "status": "Maintenance"},
        follow_redirects=False,
    )
    assert status_resp.status_code == 303

    route_resp = authed_client.post(
        "/modalities/bulk-route",
        data={
            "modality_ids": [str(m1), str(m2)],
            "destination_id": str(dest_id),
            "direction": "Send",
        },
        follow_redirects=False,
    )
    assert route_resp.status_code == 303

    # Duplicate route assignment skips cleanly
    dup_resp = authed_client.post(
        "/modalities/bulk-route",
        data={
            "modality_ids": [str(m1)],
            "destination_id": str(dest_id),
            "direction": "Send",
        },
        follow_redirects=False,
    )
    assert dup_resp.status_code == 303
    assert "0+modality" in dup_resp.headers["location"]

    with get_connection(app_config.settings.db_path) as conn:
        mod1 = get_modality(conn, m1)
        mod2 = get_modality(conn, m2)
        assert mod1 is not None and mod1["status"] == "Maintenance"
        assert mod2 is not None and mod2["status"] == "Maintenance"
        assert len(mod1["routes"]) == 1
        assert len(mod2["routes"]) == 1


def test_bulk_actions_admin_forbidden_for_mutations(admin_client: TestClient) -> None:
    assert (
        admin_client.post(
            "/modalities/bulk-status",
            data={"modality_ids": ["1"], "status": "Maintenance"},
        ).status_code
        == 403
    )
    assert (
        admin_client.post(
            "/modalities/bulk-route",
            data={"modality_ids": ["1"], "destination_id": "1", "direction": "Send"},
        ).status_code
        == 403
    )


def test_bulk_echo_sweep_persists_results(authed_client: TestClient, monkeypatch) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        m1 = save_modality(
            conn,
            modality_id=None,
            data={
                "device_name": "Sweep OK",
                "modality_type": "CT",
                "ip_address": "10.0.0.1",
                "status": "Active",
            },
            ae_titles=[{"ae_title": "SWEEP_OK", "role_label": "Store", "ip_address": "", "port": "104", "notes": ""}],
            routes=[],
            editor_label="tester",
        )
        m2 = save_modality(
            conn,
            modality_id=None,
            data={
                "device_name": "Sweep Fail",
                "modality_type": "MR",
                "ip_address": "10.0.0.2",
                "status": "Active",
            },
            ae_titles=[{"ae_title": "SWEEP_FAIL", "role_label": "Store", "ip_address": "", "port": "104", "notes": ""}],
            routes=[],
            editor_label="tester",
        )
        m3 = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Sweep Skip", "modality_type": "US", "status": "Active"},
            ae_titles=[{"ae_title": "SWEEP_SKIP", "role_label": "Store", "ip_address": "", "port": "", "notes": ""}],
            routes=[],
            editor_label="tester",
        )

    def _fake_echo(host: str, port: int, called_aet: str, calling_aet: str) -> dict:
        if called_aet == "SWEEP_OK":
            return {"ok": True, "status": "0x0000", "latency_ms": 5.0, "message": "C-ECHO Success (5.0 ms)"}
        return {"ok": False, "status": None, "latency_ms": None, "message": "Connection refused"}

    monkeypatch.setattr("app.routes.modality_routes.test_dicom_echo", _fake_echo)

    resp = authed_client.post("/api/bulk-echo", json={"modality_ids": [m1, m2, m3]})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["ok_count"] == 1
    assert data["fail_count"] == 1
    assert data["skipped_count"] == 1

    with get_connection(app_config.settings.db_path) as conn:
        mod1 = get_modality(conn, m1)
        mod2 = get_modality(conn, m2)
        assert mod1 is not None and mod1["ae_titles"][0]["last_check_ok"] == 1
        assert mod2 is not None and mod2["ae_titles"][0]["last_check_ok"] == 0
