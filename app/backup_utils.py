import io
import sqlite3
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.auth import ensure_default_password
from app.database import get_connection, init_db

SQLITE_MAGIC = b"SQLite format 3\x00"
REQUIRED_TABLES = {
    "settings",
    "modalities",
    "modality_ae_titles",
    "destinations",
    "modality_routes",
    "field_definitions",
    "audit_log",
}


def create_backup_bytes(db_path: str) -> bytes:
    """Create a consistent SQLite backup using the online backup API and return its bytes."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        src = get_connection(db_path)
        dst = sqlite3.connect(str(tmp_path))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def validate_backup_file(path: Path) -> None:
    """Validate that path is a healthy SQLite database containing all DicomDB tables."""
    if not path.is_file() or path.stat().st_size < len(SQLITE_MAGIC):
        raise ValueError("Uploaded file is empty or too small to be a SQLite database.")

    with path.open("rb") as f:
        header = f.read(len(SQLITE_MAGIC))
    if header != SQLITE_MAGIC:
        raise ValueError("Uploaded file is not a valid SQLite database.")

    conn = sqlite3.connect(str(path))
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise ValueError("Database failed SQLite integrity check.")

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        missing = sorted(REQUIRED_TABLES - tables)
        if missing:
            raise ValueError(
                f"Database is missing required DicomDB tables: {', '.join(missing)}"
            )
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Invalid SQLite database: {exc}") from exc
    finally:
        conn.close()


def restore_database_from_bytes(db_path: str, file_bytes: bytes) -> str:
    """Validate uploaded DB, save a pre-restore safety snapshot, and restore in-place."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp.write(file_bytes)
        tmp_path = Path(tmp.name)

    try:
        validate_backup_file(tmp_path)

        db_file = Path(db_path)
        safety_dir = db_file.parent / "pre_restore_backups"
        safety_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        safety_name = f"pre_restore_{stamp}.db"
        safety_path = safety_dir / safety_name

        # Save automatic pre-restore safety backup of current live DB
        live_conn = get_connection(db_path)
        safety_conn = sqlite3.connect(str(safety_path))
        try:
            live_conn.backup(safety_conn)
        finally:
            safety_conn.close()
            live_conn.close()

        # Restore uploaded DB into live DB using online backup API (WAL/Windows safe)
        src_conn = sqlite3.connect(str(tmp_path))
        dst_conn = get_connection(db_path)
        try:
            src_conn.backup(dst_conn)
            dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            src_conn.close()
            dst_conn.close()

        # Ensure schema & default password integrity
        init_db(db_path)
        conn = get_connection(db_path)
        try:
            ensure_default_password(conn)
        finally:
            conn.close()

        return safety_name
    finally:
        tmp_path.unlink(missing_ok=True)


def list_safety_backups(db_path: str) -> list[dict[str, Any]]:
    """List pre-restore safety backups sorted newest first."""
    safety_dir = Path(db_path).parent / "pre_restore_backups"
    if not safety_dir.is_dir():
        return []

    items: list[dict[str, Any]] = []
    for p in sorted(safety_dir.glob("pre_restore_*.db"), reverse=True):
        stat = p.stat()
        items.append(
            {
                "name": p.name,
                "size_kb": round(stat.st_size / 1024, 1),
                "modified": datetime.fromtimestamp(stat.st_mtime, tz=UTC).strftime(
                    "%Y-%m-%d %H:%M:%S UTC"
                ),
            }
        )
    return items


def create_full_backup_zip_bytes(db_path: str) -> bytes:
    """Create a ZIP containing a WAL-safe SQLite snapshot and all uploaded attachments."""
    db_bytes = create_backup_bytes(db_path)
    attachments_dir = Path(db_path).parent / "attachments"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pacs_inventory.db", db_bytes)
        if attachments_dir.is_dir():
            for p in sorted(attachments_dir.iterdir()):
                if p.is_file():
                    zf.write(p, arcname=f"attachments/{p.name}")
    return buf.getvalue()


def restore_full_backup_zip_bytes(db_path: str, zip_bytes: bytes) -> str:
    """Restore both SQLite DB and attachments from a full DicomDB .zip backup."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Uploaded file is not a valid ZIP archive.") from exc

    with zf:
        if "pacs_inventory.db" not in zf.namelist():
            raise ValueError("ZIP archive is missing 'pacs_inventory.db'.")
        db_bytes = zf.read("pacs_inventory.db")
        safety_name = restore_database_from_bytes(db_path, db_bytes)

        attachments_dir = Path(db_path).parent / "attachments"
        attachments_dir.mkdir(parents=True, exist_ok=True)
        for member in zf.namelist():
            if not member.startswith("attachments/") or member.endswith("/"):
                continue
            safe_name = Path(member).name
            if not safe_name:
                continue
            (attachments_dir / safe_name).write_bytes(zf.read(member))
    return safety_name


def restore_backup_auto(db_path: str, file_bytes: bytes) -> str:
    """Restore from either a .zip full backup or a raw .db SQLite backup."""
    if file_bytes[:4] == b"PK\x03\x04":
        return restore_full_backup_zip_bytes(db_path, file_bytes)
    return restore_database_from_bytes(db_path, file_bytes)


def run_redundant_backup(
    db_path: str,
    backup_dirs: tuple[str, ...] | list[str],
    keep_days: int = 30,
) -> list[dict[str, Any]]:
    """Write timestamped full .zip backups to one or more local/network directories."""
    zip_bytes = create_full_backup_zip_bytes(db_path)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    filename = f"dicomdb_backup_{stamp}.zip"
    cutoff = time.time() - (keep_days * 86400) if keep_days > 0 else None

    results: list[dict[str, Any]] = []
    for raw_dir in backup_dirs:
        dir_str = str(raw_dir).strip()
        if not dir_str:
            continue
        target_dir = Path(dir_str)
        dest_path = target_dir / filename
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = target_dir / f".{filename}.tmp"
            tmp_path.write_bytes(zip_bytes)
            tmp_path.replace(dest_path)

            if cutoff is not None:
                for pattern in ("dicomdb_backup_*.zip", "pacs_inventory_*.db"):
                    for old_file in target_dir.glob(pattern):
                        if old_file.is_file() and old_file.stat().st_mtime < cutoff:
                            old_file.unlink(missing_ok=True)

            results.append({"dir": dir_str, "ok": True, "path": str(dest_path), "error": ""})
        except OSError as exc:
            results.append({"dir": dir_str, "ok": False, "path": "", "error": str(exc)})
    return results
