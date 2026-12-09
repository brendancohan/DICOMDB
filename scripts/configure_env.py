"""Cross-platform helper to configure boot/server/TLS/secret settings in .env."""
import argparse
import os
import secrets
from pathlib import Path

DEFAULT_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

BOOT_KEYS = (
    ("DICOMDB_HOST", "0.0.0.0", "Listen host"),  # noqa: S104
    ("DICOMDB_PORT", "8000", "Listen port"),
    ("DICOMDB_DB_PATH", "data/pacs_inventory.db", "SQLite database path"),
    ("DICOMDB_SECRET_KEY", "change-me-in-production", "Session & CSRF signing key"),
    ("DICOMDB_COOKIE_SECURE", "false", "Set true behind HTTPS (also enables HSTS)"),
    ("DICOMDB_PROXY_HEADERS", "false", "Trust X-Forwarded-* headers from reverse proxy"),
    ("DICOMDB_FORWARDED_ALLOW_IPS", "127.0.0.1", "Trusted reverse proxy IP(s)"),
)


def read_env_map(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append key=value pairs in env_path while preserving comments and other keys."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    seen: set[str] = set()
    new_lines: list[str] = []

    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip()
            if key in updates:
                new_lines.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        new_lines.append(raw_line)

    for key, val in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")

    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(env_path, 0o600)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Configure DicomDB boot/server/TLS/secret settings in .env."
    )
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_PATH), help="Path to .env file")
    parser.add_argument("--host", help="DICOMDB_HOST")
    parser.add_argument("--port", help="DICOMDB_PORT")
    parser.add_argument("--db-path", help="DICOMDB_DB_PATH")
    parser.add_argument("--secret-key", help="DICOMDB_SECRET_KEY")
    parser.add_argument(
        "--generate-secret",
        action="store_true",
        help="Generate a random 64-char hex DICOMDB_SECRET_KEY",
    )
    parser.add_argument("--cookie-secure", choices=("true", "false"), help="DICOMDB_COOKIE_SECURE")
    parser.add_argument("--proxy-headers", choices=("true", "false"), help="DICOMDB_PROXY_HEADERS")
    parser.add_argument("--forwarded-allow-ips", help="DICOMDB_FORWARDED_ALLOW_IPS")
    args = parser.parse_args()

    env_path = Path(args.env_file)
    updates: dict[str, str] = {}
    if args.host is not None:
        updates["DICOMDB_HOST"] = args.host
    if args.port is not None:
        updates["DICOMDB_PORT"] = args.port
    if args.db_path is not None:
        updates["DICOMDB_DB_PATH"] = args.db_path
    if args.generate_secret:
        updates["DICOMDB_SECRET_KEY"] = secrets.token_hex(32)
    elif args.secret_key is not None:
        updates["DICOMDB_SECRET_KEY"] = args.secret_key
    if args.cookie_secure is not None:
        updates["DICOMDB_COOKIE_SECURE"] = args.cookie_secure
    if args.proxy_headers is not None:
        updates["DICOMDB_PROXY_HEADERS"] = args.proxy_headers
    if args.forwarded_allow_ips is not None:
        updates["DICOMDB_FORWARDED_ALLOW_IPS"] = args.forwarded_allow_ips

    if updates:
        update_env_file(env_path, updates)
        print(f"Updated {', '.join(updates.keys())} in {env_path}")
        return

    current = read_env_map(env_path)
    print(f"Configuring {env_path} (press Enter to keep current/default value):")
    for key, default, desc in BOOT_KEYS:
        cur_val = current.get(key, default)
        if key == "DICOMDB_SECRET_KEY":
            ans = input(f"  {key} ({desc}) [Enter=keep, 'gen'=generate random]: ").strip()
            if ans.lower() == "gen":
                updates[key] = secrets.token_hex(32)
            elif ans:
                updates[key] = ans
        else:
            ans = input(f"  {key} ({desc}) [{cur_val}]: ").strip()
            if ans:
                updates[key] = ans

    if updates:
        update_env_file(env_path, updates)
        print(f"Saved {len(updates)} setting(s) to {env_path}. Restart DicomDB to apply.")
    else:
        print("No changes made.")


if __name__ == "__main__":
    main()
