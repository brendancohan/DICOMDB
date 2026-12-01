from pathlib import Path

from fastapi.testclient import TestClient

import app.config as app_config
from app.auth import authenticate_user, ensure_default_password, hash_password
from app.database import get_connection, init_db
from app.models import list_audit_logs


def _get_user_id(username: str) -> int:
    conn = get_connection(app_config.settings.db_path)
    try:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        assert row is not None
        return row["id"]
    finally:
        conn.close()


def test_local_users_admin_and_auto_audit(admin_client: TestClient) -> None:
    # pacsadmin sees User Accounts section
    backup_page = admin_client.get("/backup")
    assert backup_page.status_code == 200
    assert "User Accounts (Admin Only)" in backup_page.text

    # pacsadmin creates user jdoe
    create_resp = admin_client.post(
        "/backup/users",
        data={"username": "jdoe", "password": "userpass1"},
    )
    assert create_resp.status_code == 200
    assert "jdoe" in create_resp.text

    # Logout pacsadmin, log in as jdoe
    admin_client.post("/logout", follow_redirects=False)
    login_resp = admin_client.post(
        "/login",
        data={"username": "jdoe", "password": "userpass1"},
        follow_redirects=False,
    )
    assert login_resp.status_code == 303

    # jdoe creates a modality; audit log automatically records jdoe (ignoring any editor_label)
    admin_client.post(
        "/modalities/new",
        data={
            "device_name": "JDoe CT",
            "modality_type": "CT",
            "status": "Active",
            "ae_title": ["JDOE_CT"],
            "editor_label": "SPOOF",
        },
        follow_redirects=False,
    )
    audit_text = admin_client.get("/audit").text
    assert "JDoe CT" in audit_text
    assert "jdoe" in audit_text
    assert "SPOOF" not in audit_text

    # jdoe can change their own password
    pw_resp = admin_client.post(
        "/backup/password",
        data={
            "current_password": "userpass1",
            "new_password": "userpass2",
            "confirm_password": "userpass2",
        },
    )
    assert pw_resp.status_code == 200
    assert "Password updated." in pw_resp.text

    # jdoe does not see User Accounts admin card and gets 403 on admin user endpoints
    jdoe_backup = admin_client.get("/backup")
    assert jdoe_backup.status_code == 200
    assert "User Accounts (Admin Only)" not in jdoe_backup.text

    jdoe_id = _get_user_id("jdoe")
    assert admin_client.post("/backup/users", data={"username": "bob", "password": "x"}).status_code == 403
    assert admin_client.post(f"/backup/users/{jdoe_id}/password", data={"new_password": "x"}).status_code == 403
    assert admin_client.post(f"/backup/users/{jdoe_id}/toggle-active").status_code == 403
    assert admin_client.post(f"/backup/users/{jdoe_id}/delete").status_code == 403

    # Log back in as pacsadmin, disable jdoe, and verify jdoe cannot log in
    admin_client.post("/logout", follow_redirects=False)
    admin_client.post("/login", data={"username": "pacsadmin", "password": "changeme"}, follow_redirects=False)

    disable_resp = admin_client.post(f"/backup/users/{jdoe_id}/toggle-active")
    assert disable_resp.status_code == 200
    assert "disabled" in disable_resp.text

    admin_client.post("/logout", follow_redirects=False)
    blocked_login = admin_client.post(
        "/login",
        data={"username": "jdoe", "password": "userpass2"},
    )
    assert blocked_login.status_code == 401

    # pacsadmin re-enables, resets password, and deletes jdoe
    admin_client.post("/login", data={"username": "pacsadmin", "password": "changeme"}, follow_redirects=False)
    assert admin_client.post(f"/backup/users/{jdoe_id}/toggle-active").status_code == 200
    assert admin_client.post(f"/backup/users/{jdoe_id}/password", data={"new_password": "userpass3"}).status_code == 200
    assert admin_client.post(f"/backup/users/{jdoe_id}/delete").status_code == 200

    # pacsadmin cannot disable or delete itself
    admin_id = _get_user_id("pacsadmin")
    assert admin_client.post(f"/backup/users/{admin_id}/toggle-active").status_code == 400
    assert admin_client.post(f"/backup/users/{admin_id}/delete").status_code == 400

    # Historical audit log for JDoe CT is preserved
    conn = get_connection(app_config.settings.db_path)
    try:
        logs = list_audit_logs(conn, q="JDoe CT")
        assert len(logs) == 1
        assert logs[0]["editor_label"] == "jdoe"
    finally:
        conn.close()


def test_legacy_settings_password_migrates_to_users(tmp_path: Path) -> None:
    db_file = str(tmp_path / "legacy.db")
    init_db(db_file)
    conn = get_connection(db_file)
    try:
        legacy_hash = hash_password("legacysecret")
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('password_hash', ?)",
            (legacy_hash,),
        )
        conn.commit()
        ensure_default_password(conn)
        assert authenticate_user(conn, "pacsadmin", "legacysecret") is not None
    finally:
        conn.close()


def test_pacsadmin_read_only_on_inventory_and_docs(admin_client: TestClient) -> None:
    # pacsadmin can view all read-only pages and exports
    for url in ("/", "/destinations", "/fields", "/conflicts", "/audit", "/backup", "/export/csv"):
        resp = admin_client.get(url)
        assert resp.status_code == 200

    inv_text = admin_client.get("/").text
    assert "read-only view" in inv_text
    assert "+ Add Modality" not in inv_text
    assert "Import .docx" not in inv_text

    # pacsadmin is blocked (403) from all inventory/documentation write & import routes
    assert admin_client.get("/modalities/new").status_code == 403
    assert admin_client.post("/modalities/new", data={"device_name": "X"}).status_code == 403
    assert admin_client.get("/modalities/1/edit").status_code == 403
    assert admin_client.post("/modalities/1/edit", data={"device_name": "X"}).status_code == 403
    assert admin_client.get("/modalities/1/clone").status_code == 403
    assert admin_client.post("/modalities/1/delete").status_code == 403

    assert admin_client.post("/destinations", data={"name": "PACS"}).status_code == 403
    assert admin_client.post("/destinations/1/edit", data={"name": "PACS"}).status_code == 403
    assert admin_client.post("/destinations/1/delete").status_code == 403

    assert admin_client.post("/fields", data={"label": "VLAN"}).status_code == 403
    assert admin_client.post("/fields/1/update", data={"label": "VLAN"}).status_code == 403
    assert admin_client.post("/fields/1/toggle-archive").status_code == 403
    assert admin_client.post("/fields/1/move", data={"direction": "up"}).status_code == 403

    assert admin_client.get("/import").status_code == 403
    assert admin_client.post("/import/parse").status_code == 403
