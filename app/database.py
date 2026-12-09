import sqlite3
from pathlib import Path

DEFAULT_MODALITY_TYPES = ("CT", "MR", "US", "DX", "CR", "MG", "XA", "NM", "PT", "RF", "OTHER")


def get_connection(db_path: str) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode, foreign keys, and Row factory."""
    path = Path(db_path)
    if str(db_path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    role TEXT NOT NULL DEFAULT 'editor',
    auth_provider TEXT NOT NULL DEFAULT 'local',
    external_subject TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS modalities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_name TEXT NOT NULL,
    modality_type TEXT NOT NULL DEFAULT 'OTHER',
    manufacturer TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'Active',
    notes TEXT NOT NULL DEFAULT '',
    custom_fields TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS modality_ae_titles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    modality_id INTEGER NOT NULL REFERENCES modalities(id) ON DELETE CASCADE,
    ae_title TEXT NOT NULL,
    role_label TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    port INTEGER,
    notes TEXT NOT NULL DEFAULT '',
    display_order INTEGER NOT NULL DEFAULT 0,
    last_check_kind TEXT NOT NULL DEFAULT '',
    last_check_ok INTEGER,
    last_check_message TEXT NOT NULL DEFAULT '',
    last_check_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS destinations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    dest_type TEXT NOT NULL DEFAULT 'PACS',
    ae_title TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    port INTEGER,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS modality_routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    modality_id INTEGER NOT NULL REFERENCES modalities(id) ON DELETE CASCADE,
    ae_title_id INTEGER REFERENCES modality_ae_titles(id) ON DELETE SET NULL,
    destination_id INTEGER NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    direction TEXT NOT NULL DEFAULT 'Send',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS field_definitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    field_type TEXT NOT NULL DEFAULT 'text',
    options_json TEXT NOT NULL DEFAULT '[]',
    section TEXT NOT NULL DEFAULT 'General',
    show_in_table INTEGER NOT NULL DEFAULT 0,
    is_required INTEGER NOT NULL DEFAULT 0,
    display_order INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER,
    entity_name TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    editor_label TEXT NOT NULL DEFAULT '',
    changes_json TEXT NOT NULL DEFAULT '{}',
    timestamp TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS modality_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS modality_attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    modality_id INTEGER NOT NULL REFERENCES modalities(id) ON DELETE CASCADE,
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL UNIQUE,
    content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    uploaded_by TEXT NOT NULL DEFAULT '',
    uploaded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_ae_title ON modality_ae_titles(ae_title);
CREATE INDEX IF NOT EXISTS idx_ae_modality ON modality_ae_titles(modality_id);
CREATE INDEX IF NOT EXISTS idx_routes_modality ON modality_routes(modality_id);
CREATE INDEX IF NOT EXISTS idx_routes_destination ON modality_routes(destination_id);
CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_attachments_modality ON modality_attachments(modality_id);
"""


def init_db(db_path: str) -> None:
    """Initialize the database schema, indexes, and default modality types."""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        user_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        for col_name, col_def in (
            ("role", "TEXT NOT NULL DEFAULT 'editor'"),
            ("auth_provider", "TEXT NOT NULL DEFAULT 'local'"),
            ("external_subject", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in user_cols:
                conn.execute(
                    f"ALTER TABLE users ADD COLUMN {col_name} {col_def}"  # noqa: S608
                )
        conn.execute(
            "UPDATE users SET role = 'admin' WHERE is_admin = 1 AND role != 'admin'"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_provider_sub "
            "ON users(auth_provider, external_subject)"
        )
        ae_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(modality_ae_titles)").fetchall()
        }
        for col_name, col_def in (
            ("last_check_kind", "TEXT NOT NULL DEFAULT ''"),
            ("last_check_ok", "INTEGER"),
            ("last_check_message", "TEXT NOT NULL DEFAULT ''"),
            ("last_check_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in ae_cols:
                conn.execute(
                    f"ALTER TABLE modality_ae_titles ADD COLUMN {col_name} {col_def}"  # noqa: S608
                )
        count = conn.execute("SELECT COUNT(*) FROM modality_types").fetchone()[0]
        if count == 0:
            for idx, name in enumerate(DEFAULT_MODALITY_TYPES, start=1):
                conn.execute(
                    "INSERT OR IGNORE INTO modality_types (name, display_order) VALUES (?, ?)",
                    (name, idx),
                )
        next_order = conn.execute("SELECT COALESCE(MAX(display_order), 0) FROM modality_types").fetchone()[0]
        existing_rows = conn.execute(
            "SELECT DISTINCT modality_type FROM modalities WHERE TRIM(modality_type) != '' ORDER BY modality_type ASC"
        ).fetchall()
        for row in existing_rows:
            next_order += 1
            conn.execute(
                "INSERT OR IGNORE INTO modality_types (name, display_order) VALUES (?, ?)",
                (row["modality_type"].strip(), next_order),
            )
        conn.commit()
    finally:
        conn.close()
