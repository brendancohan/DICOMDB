from fastapi.testclient import TestClient


def test_audit_log_and_exports(authed_client: TestClient) -> None:
    authed_client.post(
        "/modalities/new",
        data={
            "device_name": "Export CT",
            "modality_type": "CT",
            "status": "Active",
            "ae_title": ["EXP_CT"],
            "editor_label": "MK",
        },
        follow_redirects=False,
    )

    audit = authed_client.get("/audit")
    assert audit.status_code == 200
    assert "Export CT" in audit.text
    assert "testuser" in audit.text
    assert "MK" not in audit.text

    csv_resp = authed_client.get("/export/csv")
    assert csv_resp.status_code == 200
    assert "Export CT" in csv_resp.text

    xlsx_resp = authed_client.get("/export/xlsx")
    assert xlsx_resp.status_code == 200
    assert xlsx_resp.content[:2] == b"PK"

    downtime = authed_client.get("/export/downtime")
    assert downtime.status_code == 200
    assert "Export CT" in downtime.text


def test_modality_detail_recent_changes_with_many_other_updates(authed_client: TestClient) -> None:
    import app.config as app_config
    from app.database import get_connection
    from app.models import save_modality

    with get_connection(app_config.settings.db_path) as conn:
        target_id = save_modality(
            conn,
            modality_id=None,
            data={"device_name": "Target CT", "modality_type": "CT", "status": "Active"},
            ae_titles=[],
            routes=[],
            editor_label="tester",
        )
        # Create >50 other modality audit entries so naive LIMIT 50 would miss Target CT
        for i in range(55):
            save_modality(
                conn,
                modality_id=None,
                data={"device_name": f"Other MR {i}", "modality_type": "MR", "status": "Active"},
                ae_titles=[],
                routes=[],
                editor_label="tester",
            )

    detail = authed_client.get(f"/modalities/{target_id}")
    assert detail.status_code == 200
    assert "Recent Changes" in detail.text
    assert f"/audit?entity_type=modality&amp;entity_id={target_id}" in detail.text

    history = authed_client.get(f"/audit?entity_type=modality&entity_id={target_id}")
    assert history.status_code == 200
    assert "Target CT" in history.text
    assert "Other MR 0" not in history.text
    assert f"Filtered to ID #{target_id}" in history.text
