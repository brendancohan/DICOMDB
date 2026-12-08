from fastapi.testclient import TestClient

import app.config
from app.database import get_connection
from app.models import create_field_definition, save_destination, save_modality


def test_inventory_pagination_and_filter_preservation(authed_client: TestClient) -> None:
    with get_connection(app.config.settings.db_path) as conn:
        for i in range(1, 31):
            save_modality(
                conn,
                modality_id=None,
                data={
                    "device_name": f"CT Scanner {i:02d}",
                    "modality_type": "CT" if i <= 27 else "MR",
                    "status": "Active",
                },
                ae_titles=[],
                routes=[],
                editor_label="tester",
            )

    page1 = authed_client.get("/?modality_type=CT")
    assert page1.status_code == 200
    assert "Showing 1&ndash;25 of 27" in page1.text
    assert "CT Scanner 01" in page1.text
    assert "CT Scanner 25" in page1.text
    assert "CT Scanner 26" not in page1.text
    assert "modality_type=CT" in page1.text
    assert "page=2" in page1.text

    page2 = authed_client.get("/?modality_type=CT&page=2&per_page=25")
    assert page2.status_code == 200
    assert "Showing 26&ndash;27 of 27" in page2.text
    assert "CT Scanner 26" in page2.text
    assert "CT Scanner 27" in page2.text
    assert "CT Scanner 01" not in page2.text

    # Invalid page / per_page clamp cleanly
    clamped = authed_client.get("/?modality_type=CT&page=999&per_page=999")
    assert clamped.status_code == 200
    assert "Showing 26&ndash;27 of 27" in clamped.text

    per_50 = authed_client.get("/?modality_type=CT&per_page=50")
    assert per_50.status_code == 200
    assert "Showing 1&ndash;27 of 27" in per_50.text


def test_inventory_show_hide_all_columns(authed_client: TestClient) -> None:
    # Even with zero custom fields, Show/Hide Columns is rendered with all built-in columns
    resp = authed_client.get("/")
    assert resp.status_code == 200
    assert "Show/Hide Columns" in resp.text
    assert "cols-show-all" in resp.text
    assert "cols-reset-defaults" in resp.text
    for col in (
        "core:device_name",
        "core:modality_type",
        "core:location",
        "core:ip_address",
        "core:ae_titles",
        "core:routes",
        "core:status",
        "core:actions",
    ):
        assert f'data-col="{col}"' in resp.text
        assert f'data-col-cell="{col}"' in resp.text

    # Custom fields appear alongside built-in columns
    with get_connection(app.config.settings.db_path) as conn:
        create_field_definition(
            conn,
            label="Room Number",
            field_type="text",
            options=[],
            section="General",
            show_in_table=False,
            is_required=False,
            editor_label="tester",
        )
    with_custom = authed_client.get("/")
    assert with_custom.status_code == 200
    assert 'data-col="room_number"' in with_custom.text
    assert 'data-default-visible="0"' in with_custom.text


def test_inventory_show_hide_columns_admin(admin_client: TestClient) -> None:
    admin_resp = admin_client.get("/")
    assert admin_resp.status_code == 200
    assert 'data-col="core:device_name"' in admin_resp.text
    assert 'data-col="core:actions"' not in admin_resp.text


def test_audit_log_pagination(authed_client: TestClient) -> None:
    with get_connection(app.config.settings.db_path) as conn:
        for i in range(1, 31):
            save_modality(
                conn,
                modality_id=None,
                data={"device_name": f"AuditMod {i:02d}", "modality_type": "US", "status": "Active"},
                ae_titles=[],
                routes=[],
                editor_label="tester",
            )

    page1 = authed_client.get("/audit?entity_type=modality&per_page=25&page=1")
    assert page1.status_code == 200
    assert "Showing 1&ndash;25 of 30" in page1.text
    assert "AuditMod 30" in page1.text
    assert "AuditMod 05" not in page1.text

    page2 = authed_client.get("/audit?entity_type=modality&per_page=25&page=2")
    assert page2.status_code == 200
    assert "Showing 26&ndash;30 of 30" in page2.text
    assert "AuditMod 05" in page2.text


def test_destinations_filtering_and_pagination(authed_client: TestClient) -> None:
    with get_connection(app.config.settings.db_path) as conn:
        dest1 = save_destination(
            conn,
            dest_id=None,
            data={
                "name": "Alpha PACS",
                "dest_type": "PACS",
                "ae_title": "ALPHA_AE",
                "ip_address": "10.10.0.1",
                "port": "104",
                "notes": "Primary archive",
            },
            editor_label="tester",
        )
        save_modality(
            conn,
            modality_id=None,
            data={"device_name": "CT Routed", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[{"destination_id": dest1, "ae_index": None, "direction": "Send", "notes": ""}],
            editor_label="tester",
        )
        for i in range(1, 28):
            save_destination(
                conn,
                dest_id=None,
                data={
                    "name": f"Unrouted VNA {i:02d}",
                    "dest_type": "VNA",
                    "ae_title": f"VNA_{i:02d}",
                    "ip_address": f"10.20.0.{i}",
                    "port": "11112",
                    "notes": "Secondary",
                },
                editor_label="tester",
            )

    # Filter by query (port / notes / AE title)
    by_q = authed_client.get("/destinations?q=ALPHA_AE")
    assert by_q.status_code == 200
    assert "Alpha PACS" in by_q.text
    assert "Unrouted VNA 01" not in by_q.text

    # Filter by type + has_routes
    routed_only = authed_client.get("/destinations?has_routes=yes")
    assert routed_only.status_code == 200
    assert "Alpha PACS" in routed_only.text
    assert "Unrouted VNA 01" not in routed_only.text

    unrouted_vna_p1 = authed_client.get("/destinations?dest_type=VNA&has_routes=no&page=1&per_page=25")
    assert unrouted_vna_p1.status_code == 200
    assert "Showing 1&ndash;25 of 27" in unrouted_vna_p1.text
    assert "Unrouted VNA 01" in unrouted_vna_p1.text
    assert "Unrouted VNA 26" not in unrouted_vna_p1.text

    unrouted_vna_p2 = authed_client.get("/destinations?dest_type=VNA&has_routes=no&page=2&per_page=25")
    assert unrouted_vna_p2.status_code == 200
    assert "Showing 26&ndash;27 of 27" in unrouted_vna_p2.text
    assert "Unrouted VNA 26" in unrouted_vna_p2.text
    assert "Unrouted VNA 27" in unrouted_vna_p2.text
