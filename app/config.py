import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a .env file into os.environ if not already set."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_BASE_DIR = Path(__file__).resolve().parent.parent
_load_dotenv(_BASE_DIR / ".env")


def _parse_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_csv(name: str) -> tuple[str, ...]:
    raw = os.getenv(name, "")
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    host: str = os.getenv("DICOMDB_HOST", "0.0.0.0")  # noqa: S104
    port: int = int(os.getenv("DICOMDB_PORT", "8000"))
    db_path: str = os.getenv("DICOMDB_DB_PATH", str(_BASE_DIR / "data" / "pacs_inventory.db"))
    secret_key: str = os.getenv("DICOMDB_SECRET_KEY", "change-me-in-production")
    username: str = os.getenv("DICOMDB_USERNAME", "pacsadmin")
    default_password: str = os.getenv("DICOMDB_DEFAULT_PASSWORD", "changeme")
    calling_aet: str = os.getenv("DICOMDB_CALLING_AET", "DICOMDB")
    cookie_secure: bool = _parse_bool("DICOMDB_COOKIE_SECURE", False)
    proxy_headers: bool = _parse_bool("DICOMDB_PROXY_HEADERS", False)
    forwarded_allow_ips: str = os.getenv("DICOMDB_FORWARDED_ALLOW_IPS", "127.0.0.1")
    oidc_enabled: bool = _parse_bool("DICOMDB_OIDC_ENABLED", False)
    oidc_provider_name: str = os.getenv("DICOMDB_OIDC_PROVIDER_NAME", "Single Sign-On")
    oidc_issuer: str = os.getenv("DICOMDB_OIDC_ISSUER", "")
    oidc_client_id: str = os.getenv("DICOMDB_OIDC_CLIENT_ID", "")
    oidc_client_secret: str = os.getenv("DICOMDB_OIDC_CLIENT_SECRET", "")
    oidc_redirect_uri: str = os.getenv("DICOMDB_OIDC_REDIRECT_URI", "")
    oidc_scopes: str = os.getenv("DICOMDB_OIDC_SCOPES", "openid profile email")
    oidc_username_claim: str = os.getenv("DICOMDB_OIDC_USERNAME_CLAIM", "preferred_username")
    oidc_groups_claim: str = os.getenv("DICOMDB_OIDC_GROUPS_CLAIM", "groups")
    oidc_admin_groups: tuple[str, ...] = _parse_csv("DICOMDB_OIDC_ADMIN_GROUPS")
    oidc_editor_groups: tuple[str, ...] = _parse_csv("DICOMDB_OIDC_EDITOR_GROUPS")
    oidc_viewer_groups: tuple[str, ...] = _parse_csv("DICOMDB_OIDC_VIEWER_GROUPS")
    oidc_allowed_groups: tuple[str, ...] = _parse_csv("DICOMDB_OIDC_ALLOWED_GROUPS")
    local_login_enabled: bool = _parse_bool("DICOMDB_LOCAL_LOGIN_ENABLED", True)
    echo_schedule_minutes: int = int(os.getenv("DICOMDB_ECHO_SCHEDULE_MINUTES", "0"))
    metrics_token: str = os.getenv("DICOMDB_METRICS_TOKEN", "")
    backup_dirs: tuple[str, ...] = _parse_csv("DICOMDB_BACKUP_DIRS") or ("backups",)
    backup_keep_days: int = int(os.getenv("DICOMDB_BACKUP_KEEP_DAYS", "30"))


settings = Settings()
