from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.auth import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    create_anon_csrf_token,
    ensure_default_password,
    generate_csrf_token,
    login_rate_limiter,
)
from app.config import Settings
from app.database import get_connection, init_db
from app.main import app
from app.models import create_user


class CsrfTestClient(TestClient):
    """TestClient that automatically attaches CSRF tokens unless auto_csrf is False."""

    auto_csrf: bool = True

    def request(self, method: str, url: Any, **kwargs: Any) -> Any:
        if self.auto_csrf and method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            headers = dict(kwargs.pop("headers", None) or {})
            if CSRF_HEADER_NAME not in headers and CSRF_HEADER_NAME.lower() not in headers:
                if str(url).split("?", 1)[0] == "/login":
                    anon_tok = create_anon_csrf_token()
                    self.cookies.set(CSRF_COOKIE_NAME, anon_tok)
                    headers[CSRF_HEADER_NAME] = anon_tok
                else:
                    session_tok = self.cookies.get(SESSION_COOKIE_NAME)
                    if session_tok:
                        headers[CSRF_HEADER_NAME] = generate_csrf_token(session_tok)
            kwargs["headers"] = headers
        return super().request(method, url, **kwargs)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    login_rate_limiter.reset()
    db_file = str(tmp_path / "test_dicomdb.db")
    test_settings = Settings(
        host="127.0.0.1",
        port=8000,
        db_path=db_file,
        secret_key="test-secret-key",
        username="pacsadmin",
        default_password="changeme",
        calling_aet="DICOMDB",
    )
    monkeypatch.setattr("app.config.settings", test_settings)
    monkeypatch.setattr("app.auth.settings", test_settings)
    monkeypatch.setattr("app.deps.settings", test_settings)
    monkeypatch.setattr("app.main.settings", test_settings)
    monkeypatch.setattr("app.routes.modality_routes.settings", test_settings)
    monkeypatch.setattr("app.routes.backup_routes.settings", test_settings)
    monkeypatch.setattr("app.routes.auth_routes.settings", test_settings)
    monkeypatch.setattr("app.routes.import_routes.settings", test_settings)
    monkeypatch.setattr("app.routes.export_routes.settings", test_settings)

    init_db(db_file)
    conn = get_connection(db_file)
    ensure_default_password(conn)
    conn.close()

    with CsrfTestClient(app) as c:
        yield c


@pytest.fixture()
def admin_client(client: TestClient) -> TestClient:
    resp = client.post(
        "/login",
        data={"username": "pacsadmin", "password": "changeme"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    return client


@pytest.fixture()
def authed_client(client: TestClient) -> TestClient:
    import app.config as app_config

    conn = get_connection(app_config.settings.db_path)
    try:
        create_user(conn, "testuser", "testpass", "pacsadmin")
    finally:
        conn.close()

    resp = client.post(
        "/login",
        data={"username": "testuser", "password": "testpass"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    return client
