import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import app.config as app_config
from app.database import get_connection
from app.models import (
    get_effective_backup_dirs,
    get_effective_backup_keep_days,
    get_effective_metrics_token,
    get_effective_oidc_config,
)


def test_admin_ui_backup_metrics_and_oidc_config(admin_client: TestClient) -> None:
    # 1. Backup destinations & retention
    b_resp = admin_client.post(
        "/backup/backup-config",
        data={"backup_dirs": "backups, /mnt/nas/dicomdb", "backup_keep_days": "45"},
    )
    assert b_resp.status_code == 200
    with get_connection(app_config.settings.db_path) as conn:
        assert get_effective_backup_dirs(conn) == ["backups", "/mnt/nas/dicomdb"]
        assert get_effective_backup_keep_days(conn) == 45

    # 2. Metrics token
    m_resp = admin_client.post(
        "/backup/metrics-config",
        data={"metrics_token": "ui-metrics-tok"},
    )
    assert m_resp.status_code == 200
    with get_connection(app_config.settings.db_path) as conn:
        assert get_effective_metrics_token(conn) == "ui-metrics-tok"

    # Token works immediately on /api/metrics
    api_ok = admin_client.get(
        "/api/metrics", headers={"Authorization": "Bearer ui-metrics-tok"}
    )
    assert api_ok.status_code == 200

    # Clear metrics token
    m_clear = admin_client.post("/backup/metrics-config", data={"clear_token": "1"})
    assert m_clear.status_code == 200
    with get_connection(app_config.settings.db_path) as conn:
        assert get_effective_metrics_token(conn) == ""

    # 3. OIDC config
    o_resp = admin_client.post(
        "/backup/oidc-config",
        data={
            "oidc_enabled": "1",
            "local_login_enabled": "1",
            "oidc_provider_name": "Hospital Entra ID",
            "oidc_issuer": "https://login.example.com/t/v2.0",
            "oidc_client_id": "cid-123",
            "oidc_client_secret": "sec-456",
            "oidc_admin_groups": "PACS-Admins",
            "oidc_viewer_groups": "PACS-Viewers",
        },
    )
    assert o_resp.status_code == 200
    with get_connection(app_config.settings.db_path) as conn:
        cfg = get_effective_oidc_config(conn)
    assert cfg["oidc_enabled"] is True
    assert cfg["oidc_provider_name"] == "Hospital Entra ID"
    assert cfg["oidc_admin_groups"] == ("PACS-Admins",)
    assert cfg["oidc_viewer_groups"] == ("PACS-Viewers",)

    # Login page reflects UI-configured OIDC provider
    admin_client.post("/logout", follow_redirects=False)
    login = admin_client.get("/login")
    assert "Sign in with Hospital Entra ID" in login.text


def test_non_admin_cannot_edit_admin_configs(authed_client: TestClient) -> None:
    assert (
        authed_client.post(
            "/backup/backup-config",
            data={"backup_dirs": "x", "backup_keep_days": "10"},
        ).status_code
        == 403
    )
    assert (
        authed_client.post(
            "/backup/metrics-config", data={"metrics_token": "x"}
        ).status_code
        == 403
    )
    assert (
        authed_client.post(
            "/backup/oidc-config", data={"oidc_enabled": "1"}
        ).status_code
        == 403
    )


def test_configure_env_script_cli(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# Existing comment\nDICOMDB_PORT=8000\nCUSTOM_KEY=keepme\n", encoding="utf-8")

    proc = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "scripts/configure_env.py",
            "--env-file",
            str(env_file),
            "--port",
            "8443",
            "--generate-secret",
            "--cookie-secure",
            "true",
            "--proxy-headers",
            "true",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    content = env_file.read_text(encoding="utf-8")
    assert "# Existing comment" in content
    assert "CUSTOM_KEY=keepme" in content
    assert "DICOMDB_PORT=8443" in content
    assert "DICOMDB_COOKIE_SECURE=true" in content
    assert "DICOMDB_PROXY_HEADERS=true" in content
    assert "DICOMDB_SECRET_KEY=" in content
