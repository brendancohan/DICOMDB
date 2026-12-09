import base64
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import app.config as app_config
from app.config import Settings
from app.database import get_connection
from app.models import create_user
from app.oidc import clear_discovery_cache


def _make_id_token(claims: dict) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
    payload = (
        base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    return f"{header}.{payload}.fakesig"


def _patch_oidc_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    local_login_enabled: bool = True,
    admin_groups: tuple[str, ...] = ("PACS-Admins",),
    allowed_groups: tuple[str, ...] = (),
) -> Settings:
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
        oidc_provider_name="Microsoft Entra ID",
        oidc_issuer="https://login.example.com/tenant/v2.0",
        oidc_client_id="dicomdb-client",
        oidc_client_secret="client-secret",
        oidc_admin_groups=admin_groups,
        oidc_allowed_groups=allowed_groups,
        local_login_enabled=local_login_enabled,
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
    return new_settings


def test_login_page_sso_and_local_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_oidc_settings(monkeypatch, local_login_enabled=False)
    with get_connection(app_config.settings.db_path) as conn:
        create_user(conn, "localstaff", "staffpass", "pacsadmin")

    page = client.get("/login")
    assert page.status_code == 200
    assert "Sign in with Microsoft Entra ID" in page.text
    assert 'name="password"' not in page.text
    assert "/login?local=1" in page.text

    # Non-break-glass local login is blocked when local_login_enabled=False
    blocked = client.post(
        "/login",
        data={"username": "localstaff", "password": "staffpass"},
        follow_redirects=False,
    )
    assert blocked.status_code == 403

    # Break-glass pacsadmin login still works
    local_page = client.get("/login?local=1")
    assert 'name="password"' in local_page.text
    ok = client.post(
        "/login",
        data={"username": "pacsadmin", "password": "changeme"},
        follow_redirects=False,
    )
    assert ok.status_code == 303


def test_oidc_pkce_flow_standard_and_admin_role_sync(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_oidc_settings(monkeypatch, local_login_enabled=True)
    discovery_doc = {
        "authorization_endpoint": "https://login.example.com/authorize",
        "token_endpoint": "https://login.example.com/token",
        "userinfo_endpoint": "https://login.example.com/userinfo",
    }
    monkeypatch.setattr("app.routes.auth_routes.fetch_discovery", lambda issuer: discovery_doc)

    # 1. Start OIDC login
    start = client.get("/auth/oidc/login", follow_redirects=False)
    assert start.status_code == 302
    parsed = urlparse(start.headers["location"])
    qs = parse_qs(parsed.query)
    state = qs["state"][0]
    nonce = qs["nonce"][0]
    assert qs["code_challenge_method"] == ["S256"]

    # 2. Mock token exchange for standard OIDC user
    monkeypatch.setattr(
        "app.routes.auth_routes.exchange_code_for_tokens",
        lambda disc, code, redir, verifier: {
            "id_token": _make_id_token(
                {
                    "iss": "https://login.example.com/tenant/v2.0",
                    "aud": "dicomdb-client",
                    "exp": int(time.time()) + 300,
                    "nonce": nonce,
                    "sub": "sub-alice-1",
                    "preferred_username": "alice@hospital.org",
                    "groups": ["Radiology-Staff"],
                }
            ),
            "access_token": "tok-1",
        },
    )
    monkeypatch.setattr("app.routes.auth_routes.fetch_userinfo", lambda disc, tok: {})

    cb = client.get(
        f"/auth/oidc/callback?code=auth-code-1&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 303
    assert cb.headers["location"] == "/"

    # Standard OIDC user can edit inventory, cannot download backups, and is attributed in audit_log
    assert client.get("/backup/download").status_code == 403
    mod_resp = client.post(
        "/modalities/new",
        data={"device_name": "OIDC CT 1", "modality_type": "CT", "status": "Active"},
        follow_redirects=False,
    )
    assert mod_resp.status_code == 303
    assert "alice@hospital.org" in client.get("/audit").text

    # 3. Re-login with admin group -> promoted to admin AND can still edit inventory
    client.post("/logout", follow_redirects=False)
    start2 = client.get("/auth/oidc/login", follow_redirects=False)
    qs2 = parse_qs(urlparse(start2.headers["location"]).query)
    monkeypatch.setattr(
        "app.routes.auth_routes.exchange_code_for_tokens",
        lambda disc, code, redir, verifier: {
            "id_token": _make_id_token(
                {
                    "iss": "https://login.example.com/tenant/v2.0",
                    "aud": "dicomdb-client",
                    "exp": int(time.time()) + 300,
                    "nonce": qs2["nonce"][0],
                    "sub": "sub-alice-1",
                    "preferred_username": "alice@hospital.org",
                    "groups": ["PACS-Admins"],
                }
            ),
            "access_token": "tok-2",
        },
    )
    cb2 = client.get(
        f"/auth/oidc/callback?code=auth-code-2&state={qs2['state'][0]}",
        follow_redirects=False,
    )
    assert cb2.status_code == 303
    assert client.get("/backup/download").status_code == 200
    assert (
        client.post(
            "/modalities/new",
            data={"device_name": "OIDC Admin CT", "modality_type": "CT", "status": "Active"},
            follow_redirects=False,
        ).status_code
        == 303
    )


def test_oidc_allowed_groups_and_invalid_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_oidc_settings(monkeypatch, allowed_groups=("Allowed-Group",))
    discovery_doc = {
        "authorization_endpoint": "https://login.example.com/authorize",
        "token_endpoint": "https://login.example.com/token",
    }
    monkeypatch.setattr("app.routes.auth_routes.fetch_discovery", lambda issuer: discovery_doc)

    # Invalid state -> 400
    bad_state = client.get("/auth/oidc/callback?code=c&state=wrong", follow_redirects=False)
    assert bad_state.status_code == 400

    # Unauthorized group -> 403
    start = client.get("/auth/oidc/login", follow_redirects=False)
    qs = parse_qs(urlparse(start.headers["location"]).query)
    monkeypatch.setattr(
        "app.routes.auth_routes.exchange_code_for_tokens",
        lambda disc, code, redir, verifier: {
            "id_token": _make_id_token(
                {
                    "iss": "https://login.example.com/tenant/v2.0",
                    "aud": "dicomdb-client",
                    "exp": int(time.time()) + 300,
                    "nonce": qs["nonce"][0],
                    "sub": "sub-bob-1",
                    "preferred_username": "bob@hospital.org",
                    "groups": ["Other-Group"],
                }
            ),
        },
    )
    monkeypatch.setattr("app.routes.auth_routes.fetch_userinfo", lambda disc, tok: {})
    denied = client.get(
        f"/auth/oidc/callback?code=c&state={qs['state'][0]}",
        follow_redirects=False,
    )
    assert denied.status_code == 403
