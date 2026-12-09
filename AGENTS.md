# DicomDB

## Overview
- **Purpose:** Lightweight internal PACS modality inventory and configuration web database replacing unstandardized Word documents. Supports dynamic user-defined fields, modular multi-AE-title devices, routing/reverse-lookup, DICOM validation and persisted/scheduled `C-ECHO` monitoring, audit logging, `.docx`/`.xlsx`/config-sheet import assistance, per-modality config sheet & attachment exports, redundant `.zip` backups, and Prometheus/JSON metrics.
- **Primary Stack:** Python 3.11+, FastAPI, Uvicorn, Jinja2, SQLite (WAL mode), `pynetdicom`, `python-docx`, `openpyxl`, and local-only CSS/JS. Targeted for Linux (`systemd`) and Windows Server (NSSM) deployment.

## Commands
- **Install / Setup (Linux/dev):** `uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"`
- **Install / Setup (Windows Server):** `python -m venv .venv && .\.venv\Scripts\python.exe -m pip install -e .`
- **Run / Dev:** `.venv/bin/python run.py` (or `.\.venv\Scripts\python.exe run.py` on Windows; configure port via `DICOMDB_PORT` in `.env`)
- **Set Admin Password (`pacsadmin`):** `.venv/bin/python scripts/set_password.py`
- **Test:** `.venv/bin/pytest -v --cov=app --cov-report=term-missing`
- **Lint:** `.venv/bin/ruff check .`
- **Type Check:** `.venv/bin/basedpyright app/`
- **Dependency Audit:** `.venv/bin/pip-audit -r requirements.txt`

## Repository Layout
- `run.py` — Uvicorn entry point reading host/port from `app/config.py`.
- `app/` — Core backend: `config.py`, `database.py` (SQLite WAL schema), `auth.py` (`scrypt` + signed session cookie, CSRF, rate limiting, `admin`/`editor`/`viewer` roles + `pacsadmin` break-glass account), `oidc.py` (stdlib PKCE SSO client), `scheduler.py` (background `C-ECHO` monitor), `models.py` (CRUD, dynamic fields, attachments, audit diffs, metrics), `dicom_utils.py`, `docx_importer.py`, `xlsx_importer.py`, `config_sheet_importer.py`, `backup_utils.py` (DB + `.zip` redundant backups), `exports.py` (CSV, `.xlsx`, config sheets), `deps.py`, `main.py` (security headers, `/metrics`, `/api/metrics`).
- `app/routes/` — FastAPI routers (`auth_routes.py`, `modality_routes.py`, `field_routes.py`, `destination_routes.py`, `conflict_routes.py`, `audit_routes.py`, `import_routes.py`, `export_routes.py`, `backup_routes.py`).
- `app/templates/` & `app/static/` — Jinja2 HTML templates and local-only `app.css` / `app.js`.
- `scripts/` — Linux & Windows Server helpers (`setup_linux.sh`, `install_linux_service.sh`, `setup_windows.ps1`, `install_windows_service.ps1`, `set_password.py`, `configure_env.py`, `backup_db.py`, `backup_db.ps1`).
- `tests/` — Pytest suite using isolated temporary SQLite databases (`conftest.py`).
- `TODO.md` — Tracked backlog of planned features, security hardening, and future work (including Identity Provider integration).

## Project-Specific Conventions & Guardrails
- **Offline / Intranet Ready:** Keep all CSS/JS local under `app/static/`—never add external CDN links.
- **Windows Server Portability:** Prefer Python stdlib (e.g., `hashlib.scrypt`) and wheel-backed dependencies; avoid native build requirements.
- **Dynamic Fields:** Store custom values in `modalities.custom_fields` JSON governed by `field_definitions`. Archive fields rather than hard-deleting them so historical data is preserved.
- **DICOM & Connectivity:** Validate AE Titles (≤ 16 printable ASCII chars, no `\`). Run blocking TCP/`C-ECHO` checks via `asyncio.to_thread()` with short timeouts. Never store PHI in the database or repo.
- **Audit Trail:** Every create/update/delete/archive mutation must record an `audit_log` entry via `record_audit()`.
- **Do Not Commit:** `.env`, `data/`, `*.db*`, or `.venv/` (all ignored in `.gitignore`).
- **Verification:** Run `.venv/bin/pytest -v` after changes; tests must use isolated temp SQLite fixtures and never touch `data/pacs_inventory.db`.
