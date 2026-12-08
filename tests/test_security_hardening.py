import re

from fastapi.testclient import TestClient

import app.config as app_config
from app.auth import get_security_warnings, set_password
from app.database import get_connection


def test_backup_restore_routes_require_admin(authed_client: TestClient) -> None:
    page = authed_client.get("/backup")
    assert page.status_code == 200
    assert "Download Live Backup" not in page.text
    assert "Restore from Backup" not in page.text
    assert "Pre-Restore Safety Snapshots" not in page.text

    assert authed_client.get("/backup/download").status_code == 403
    assert authed_client.get("/backup/safety/pre_restore_20260101_000000.db").status_code == 403
    assert (
        authed_client.post(
            "/backup/restore",
            files={"file": ("b.db", b"not-a-db", "application/octet-stream")},
        ).status_code
        == 403
    )

    # Standard staff can still edit Calling AET and Modality Types
    assert (
        authed_client.post("/backup/settings", data={"calling_aet": "STAFF_AET"}).status_code
        == 200
    )
    assert (
        authed_client.post("/backup/modality-types", data={"name": "STAFF_TYPE"}).status_code
        == 200
    )


def test_insecure_default_warnings_and_banner(
    admin_client: TestClient,
) -> None:
    with get_connection(app_config.settings.db_path) as conn:
        warnings = get_security_warnings(conn)
    assert len(warnings) == 2

    home = admin_client.get("/")
    assert home.status_code == 200
    assert "Security Warning:" in home.text
    assert "DICOMDB_SECRET_KEY" in home.text
    assert "changeme" in home.text

    # Changing pacsadmin password removes the password warning
    with get_connection(app_config.settings.db_path) as conn:
        set_password(conn, "Str0ngP@ss!", "pacsadmin")
        warnings_after = get_security_warnings(conn)
    assert len(warnings_after) == 1
    assert "DICOMDB_SECRET_KEY" in warnings_after[0]


def test_security_banner_hidden_for_standard_user(authed_client: TestClient) -> None:
    home = authed_client.get("/")
    assert home.status_code == 200
    assert "Security Warning:" not in home.text


def test_login_rate_limiting(client: TestClient) -> None:
    for _ in range(4):
        resp = client.post(
            "/login",
            data={"username": "pacsadmin", "password": "wrong"},
            follow_redirects=False,
        )
        assert resp.status_code == 401

    # 5th failure triggers 429 lockout
    locked = client.post(
        "/login",
        data={"username": "pacsadmin", "password": "wrong"},
        follow_redirects=False,
    )
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers

    # Even with the right password, pacsadmin is locked out
    still_locked = client.post(
        "/login",
        data={"username": "pacsadmin", "password": "changeme"},
        follow_redirects=False,
    )
    assert still_locked.status_code == 429

    # Another username on the same IP is NOT locked out
    other = client.post(
        "/login",
        data={"username": "otheruser", "password": "wrong"},
        follow_redirects=False,
    )
    assert other.status_code == 401


def test_csrf_protection_enforced(client: TestClient) -> None:
    client.auto_csrf = False  # type: ignore[attr-defined]

    # Login without CSRF token -> 403
    no_csrf_login = client.post(
        "/login",
        data={"username": "pacsadmin", "password": "changeme"},
        follow_redirects=False,
    )
    assert no_csrf_login.status_code == 403

    # Fetch /login to get valid anon CSRF cookie + hidden input
    login_page = client.get("/login")
    m = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text)
    assert m is not None
    login_csrf = m.group(1)

    ok_login = client.post(
        "/login",
        data={"username": "pacsadmin", "password": "changeme", "csrf_token": login_csrf},
        follow_redirects=False,
    )
    assert ok_login.status_code == 303

    # Authenticated POST without CSRF token -> 403
    no_csrf_api = client.post("/api/test-tcp", json={"host": "127.0.0.1", "port": 104})
    assert no_csrf_api.status_code == 403

    # Authenticated POST with valid CSRF token from HTML meta tag -> 200
    home = client.get("/")
    meta = re.search(r'<meta name="csrf-token" content="([^"]+)"', home.text)
    assert meta is not None
    ok_api = client.post(
        "/api/test-tcp",
        json={"host": "127.0.0.1", "port": 104},
        headers={"X-CSRF-Token": meta.group(1)},
    )
    assert ok_api.status_code == 200
