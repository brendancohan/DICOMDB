# DicomDB

Lightweight internal PACS modality inventory and configuration database built with **FastAPI**, **SQLite (WAL mode)**, and **Jinja2**.

## Table of Contents
- [Features](#features)
- [Quickstart (Linux)](#quickstart-linux--ubuntu--debian--rhel--rocky--fedora)
- [Quickstart (Windows Server)](#quickstart-windows-server)
- [Windows Server Service & Nightly Backups](#windows-server-service--nightly-backups)
- [Excel (.xlsx) Bulk Import](#excel-xlsx-bulk-import)
- [OIDC Single Sign-On & Roles](#oidc-single-sign-on-microsoft-entra-id--okta--authentik--keycloak)
- [Redundant Backups & Monitoring Metrics](#redundant-backups--monitoring-metrics)
- [Configuration Reference (.env)](#configuration-reference-env)
- [Troubleshooting](#troubleshooting)
- [Running Tests & Verification](#running-tests--troubleshooting-verification)

---

## Features

### Inventory & UI
- **Modality Inventory**: Searchable, filterable, sortable, and paginated table with quick filter pills (`All`, `Active`, `Maintenance`, `Decommissioned`, `Failed C-ECHO`), show/hide toggles for all built-in and custom columns, and one-click **Clone**.
- **Bulk Actions**: Multi-select modalities to update status, assign routes, or run fleet-wide `C-ECHO` sweeps.
- **Dynamic Custom Fields**: Add custom fields (`text`, `number`, `dropdown`, `boolean`, `date`, `textarea`, `url`) from the UI without code changes or database migrations.
- **Productivity & Theme**: One-click **Copy** buttons for AE Titles and IP:Port values, `/` keyboard shortcut to focus search, and a **Dark / Light** mode toggle.

### DICOM & Connectivity
- **Modular Multi-AE-Title Support**: Add unlimited AE Titles, roles (`Store`, `MWL`, `MPPS`, `Print`, etc.), IP overrides, and ports per device.
- **Routing & Reverse Lookup**: Filterable, sortable, and paginated list of PACS, VNA, Worklist, AI, and Print destinations with reverse-lookup showing every modality routed to a given server.
- **Live & Scheduled Connectivity**: Duplicate AE Title / IP:Port conflict detection, live **TCP** and **DICOM C-ECHO** (`pynetdicom`) tests with persisted status/timestamps, optional scheduled background `C-ECHO` monitoring, and a topbar alert badge when Active modalities fail.

### Auth & Security
- **Roles & SSO**: Local accounts + **OIDC Single Sign-On** (Authorization Code + PKCE S256) with **Admin**, **Editor**, and read-only **Viewer** roles, plus `pacsadmin` break-glass access.
- **Hardening**: Stateless HMAC CSRF protection, login brute-force rate limiting, startup/UI warnings for insecure defaults, and HTTP security headers (`nosniff`, `DENY`, `Referrer-Policy`, `CSP`, conditional `HSTS`).

### Import, Export, Backups & Monitoring
- **Imports**: Assisted `.docx` import, bulk `.xlsx` import with interactive column mapping and dry-run preview, and one-device-per-file config sheet / `.zip` import.
- **Exports & Attachments**: **CSV**, **Excel (`.xlsx`)**, printable **Downtime Binder**, per-modality **Config Sheet (`.xlsx`)** export (built-in or custom `{{placeholder}}` template), and per-modality **PHI-free documentation attachments**.
- **Audit Log & Backups**: Human-readable change diffs (`field: old -> new`) with **Audit Log CSV** export, full `.zip` backups (DB + attachments) across multiple local/network directories, and Prometheus (`/metrics`) + JSON (`/api/metrics`) endpoints.

---

## Quickstart (Linux — Ubuntu / Debian / RHEL / Rocky / Fedora)

Requires **Python 3.11+**. If not already installed:
- **Ubuntu / Debian:** `sudo apt update && sudo apt install -y python3 python3-venv python3-pip`
- **RHEL / Rocky / Alma / Fedora:** `sudo dnf install -y python3.11 python3.11-pip`

### Option A: Automated Setup (Recommended)
```bash
chmod +x scripts/setup_linux.sh
./scripts/setup_linux.sh
```
For **air-gapped / offline** servers, download wheels on an internet-connected machine (`pip download -d wheelhouse -r requirements.txt`), copy `wheelhouse/` to the server, and run:
```bash
./scripts/setup_linux.sh --wheelhouse ./wheelhouse
```
Then start the server:
```bash
./.venv/bin/python run.py
```

### Option B: Manual Setup
```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
.venv/bin/python scripts/set_password.py
.venv/bin/python run.py
```

### Linux `systemd` Service & Nightly Hot Backups
Install DicomDB as a `systemd` service running under a dedicated non-root `dicomdb` user, along with a daily 2:00 AM SQLite hot-backup timer:
```bash
sudo ./scripts/install_linux_service.sh
```
Useful `systemd` commands:
```bash
sudo systemctl status dicomdb
sudo journalctl -u dicomdb -f
sudo systemctl list-timers dicomdb-backup.timer
```

### Reverse Proxy & HTTPS (Nginx / Caddy / Apache)
When running behind a TLS-terminating reverse proxy, set these in `.env` and restart DicomDB:
```env
DICOMDB_HOST=127.0.0.1
DICOMDB_PROXY_HEADERS=true
DICOMDB_COOKIE_SECURE=true
DICOMDB_FORWARDED_ALLOW_IPS=127.0.0.1
```

**Nginx:**
```nginx
server {
    listen 443 ssl;
    server_name dicomdb.example.org;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

**Caddy:**
```caddy
dicomdb.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

**Apache (`mod_proxy` + `mod_proxy_http`):**
```apache
<VirtualHost *:443>
    ServerName dicomdb.example.org
    ProxyPreserveHost On
    RequestHeader set X-Forwarded-Proto "https"
    ProxyPass / http://127.0.0.1:8000/
    ProxyPassReverse / http://127.0.0.1:8000/
</VirtualHost>
```

### Linux Firewall & Upgrading
- **Ubuntu / Debian (`ufw`):** `sudo ufw allow 8000/tcp` (or `443/tcp` behind a reverse proxy)
- **RHEL / Rocky / Fedora (`firewalld`):** `sudo firewall-cmd --permanent --add-port=8000/tcp && sudo firewall-cmd --reload`
- **Upgrading:**
```bash
sudo systemctl stop dicomdb
git pull
.venv/bin/python -m pip install -r requirements.txt
sudo systemctl start dicomdb
```

---

## Quickstart (Windows Server)

### Option A: Automated Setup (Recommended)
Run the interactive setup script in PowerShell:
```powershell
.\scripts\setup_windows.ps1
```
Then start the server:
```powershell
.\.venv\Scripts\python.exe run.py
```

### Option B: Manual Setup
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe scripts\set_password.py
.\.venv\Scripts\python.exe run.py
```

Open `http://localhost:8000` (or your configured `DICOMDB_PORT`) and sign in with `pacsadmin` and your password.

---

## Windows Server Service & Nightly Backups

### Run as a Windows Service (NSSM)
```powershell
.\scripts\install_windows_service.ps1 -NssmPath "C:\nssm\nssm.exe"
```

**If PowerShell scripts are disabled on the server**, run NSSM directly from an Administrator Command Prompt (replace `C:\DicomDB` with your actual path):
```cmd
C:\nssm\nssm.exe install DicomDB C:\DicomDB\.venv\Scripts\python.exe C:\DicomDB\run.py
C:\nssm\nssm.exe set DicomDB AppDirectory C:\DicomDB
C:\nssm\nssm.exe set DicomDB DisplayName "DicomDB PACS Inventory"
C:\nssm\nssm.exe set DicomDB Start SERVICE_AUTO_START
C:\nssm\nssm.exe set DicomDB AppStdout C:\DicomDB\data\service_stdout.log
C:\nssm\nssm.exe set DicomDB AppStderr C:\DicomDB\data\service_stderr.log
C:\nssm\nssm.exe start DicomDB
```
*(Or run `C:\nssm\nssm.exe install DicomDB` and enter those three fields in the NSSM GUI.)*

### Schedule Nightly Hot Backups (Task Scheduler)
Uses SQLite's online `.backup()` API (safe with WAL mode).

**Without PowerShell scripts (pure Python):**
Create a daily 2:00 AM task in Task Scheduler (`taskschd.msc`) with:
- **Program/script:** `C:\DicomDB\.venv\Scripts\python.exe`
- **Arguments:** `scripts\backup_db.py`
- **Start in:** `C:\DicomDB`

**Or via PowerShell:**
```powershell
$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File C:\DicomDB\scripts\backup_db.ps1" -WorkingDirectory "C:\DicomDB"
$Trigger = New-ScheduledTaskTrigger -Daily -At 2:00AM
Register-ScheduledTask -TaskName "DicomDB Nightly Backup" -Action $Action -Trigger $Trigger -RunLevel Highest
```

### Upgrading / Patching
Your database (`data/`) and configuration (`.env`) are git-ignored and untouched during upgrades:
```powershell
nssm stop DicomDB
git pull
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
nssm start DicomDB
```

---

## Excel (`.xlsx`) Bulk Import

To bulk-import or update modalities from a SharePoint or Excel `.xlsx` workbook (signed in as an Editor or OIDC Admin):

1. Open **Import -> Excel (.xlsx) Bulk Import** (`/import/xlsx`) and upload your `.xlsx` file.
2. **Map Columns:** Select the worksheet, header row number, and how to handle existing devices (`Update existing by Device Name`, `Skip existing`, or `Always create new`). Auto-suggested mappings cover core fields, AE Title fields, and any active **Dynamic Custom Fields**.
   - **Multi-AE cells:** Separate multiple AE Titles with `;`, `,`, or newlines. DicomDB's export format (`AET (Role) [IP:Port]`) is also parsed automatically for clean export/import roundtrips.
3. **Dry-Run Preview & Commit:** Review the **Create / Update / Skip / Error** summary and any DICOM AE validation warnings before committing. Updating existing devices preserves their configured routes and any unmapped custom fields, and records full entries in the **Audit Log**.

For **one-device-per-file** SharePoint config spreadsheets (AIS vertical config sheets or EXA grid templates), use **Import -> Config Sheets / .zip** (`/import/config-sheets`) to upload individual `.xlsx` files or a `.zip` archive in bulk. It auto-skips blank templates, creates/links PACS and Worklist destinations and routes, and optionally creates `Subnet`/`Gateway` custom fields.

---

## OIDC Single Sign-On (Microsoft Entra ID / Okta / Authentik / Keycloak)

DicomDB supports OIDC **Authorization Code Flow + PKCE (S256)** using Python stdlib (no extra runtime dependencies). Configure it in `.env`:

```env
DICOMDB_OIDC_ENABLED=true
DICOMDB_OIDC_PROVIDER_NAME=Microsoft Entra ID
DICOMDB_OIDC_ISSUER=https://login.microsoftonline.com/<TENANT_ID>/v2.0
DICOMDB_OIDC_CLIENT_ID=<APP_CLIENT_ID>
DICOMDB_OIDC_CLIENT_SECRET=<APP_CLIENT_SECRET>
DICOMDB_OIDC_REDIRECT_URI=https://dicomdb.example.org/auth/oidc/callback
DICOMDB_OIDC_ADMIN_GROUPS=PACS-Admins
DICOMDB_OIDC_EDITOR_GROUPS=PACS-Editors
DICOMDB_OIDC_VIEWER_GROUPS=PACS-Viewers
DICOMDB_OIDC_ALLOWED_GROUPS=
DICOMDB_LOCAL_LOGIN_ENABLED=true
```

- **Auto-provisioning & Role Sync:** OIDC users are automatically provisioned in `users` on first sign-in, and their role (`admin`, `editor`, or `viewer`) is synced from `DICOMDB_OIDC_GROUPS_CLAIM` (`groups` by default) on each login.
- **Break-Glass Access:** Set `DICOMDB_LOCAL_LOGIN_ENABLED=false` to enforce SSO-only for staff while keeping `pacsadmin` break-glass login available at `/login?local=1`.

---

## Redundant Backups & Monitoring Metrics

- **Full `.zip` Backups:** Includes a WAL-safe SQLite snapshot (`pacs_inventory.db`) and all uploaded files in `data/attachments/`. Both `.db` and `.zip` files can be restored from **Admin / Backup**.
- **Multi-Destination Redundancy:** Set `DICOMDB_BACKUP_DIRS=backups,\\fileserver\pacs-backups\dicomdb` (or `/mnt/nfs/dicomdb-backups` on Linux) in `.env`. Each run writes a timestamped `.zip` to every target independently and prunes files older than `DICOMDB_BACKUP_KEEP_DAYS` (default `30`, `0` = keep forever).
- **Prometheus & JSON Metrics:**
  - `GET /metrics` — Prometheus exposition format (`dicomdb_modalities_total`, `dicomdb_conflicts_total`, `dicomdb_active_modalities_echo_ok`, `dicomdb_active_modalities_echo_failed`, etc.).
  - `GET /api/metrics` — JSON summary including the list of currently failing Active modalities.
  - Set `DICOMDB_METRICS_TOKEN` in `.env` for bearer-token scraping (`Authorization: Bearer <token>`), or access with an authenticated session.

---

## Configuration Reference (`.env`)

Backup destinations/retention, the metrics bearer token, and OIDC SSO settings can all be configured either in `.env` or directly in **Admin / Backup** in the Web UI. Boot/server/TLS settings can be configured interactively or via CLI flags with `python scripts/configure_env.py` (e.g. `.venv/bin/python scripts/configure_env.py --generate-secret --cookie-secure true --proxy-headers true`).

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DICOMDB_HOST` / `DICOMDB_PORT` | `0.0.0.0` / `8000` | Listen address and port |
| `DICOMDB_SECRET_KEY` | `change-me-in-production` | Session & CSRF signing key (set ≥32 random chars in prod) |
| `DICOMDB_COOKIE_SECURE` | `false` | Set `true` behind HTTPS (also enables `HSTS`) |
| `DICOMDB_PROXY_HEADERS` | `false` | Trust `X-Forwarded-*` headers from `DICOMDB_FORWARDED_ALLOW_IPS` |
| `DICOMDB_CALLING_AET` | `DICOMDB` | Default Calling AE Title for `C-ECHO` |
| `DICOMDB_ECHO_SCHEDULE_MINUTES` | `0` | Background `C-ECHO` sweep interval in minutes (`0` = off) |
| `DICOMDB_BACKUP_DIRS` | `backups` | Comma-separated local/network backup directories |
| `DICOMDB_BACKUP_KEEP_DAYS` | `30` | Retention window per backup directory (`0` = keep forever) |
| `DICOMDB_METRICS_TOKEN` | `""` | Optional Bearer token for `/metrics` and `/api/metrics` |

---

## Troubleshooting

| Issue | Fix |
| :--- | :--- |
| **Port 8000 already in use** | Set `DICOMDB_PORT=8080` in `.env` and restart. |
| **Staff can't reach the page** | Allow the port in Windows Firewall: `New-NetFirewallRule -DisplayName "DicomDB HTTP" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow` |
| **Corporate SSL / proxy error on `pip install`** | Run `.\.venv\Scripts\python.exe -m pip install --trusted-host pypi.org --trusted-host files.pythonhosted.org -r requirements.txt` |
| **Air-gapped / offline server** | On an internet-connected PC: `pip download -d wheelhouse -r requirements.txt`, copy `wheelhouse\` to the server, then `.\.venv\Scripts\python.exe -m pip install --no-index --find-links=wheelhouse -r requirements.txt` |
| **`C-ECHO` rejected by modality** | Whitelist DicomDB's Calling AE Title on the modality, or set a whitelisted Calling AET under **Admin / Backup -> DICOM Settings** (or inline on the device page). |
| **Health check** | `GET /health` returns `{"status": "ok", "db": "ok"}` without requiring login. |

---

## Running Tests & Troubleshooting Verification

The test suite is **100% safe to run on a production server**—every test uses an isolated temporary SQLite database and never touches `data/pacs_inventory.db`. Run it after a `git pull` upgrade, a Python upgrade, or when troubleshooting.

**Windows Server (PowerShell):**
```powershell
.\.venv\Scripts\python.exe -m pip install pytest httpx
.\.venv\Scripts\pytest.exe -v
```

**Linux / Dev:**
```bash
.venv/bin/pytest -v
```

---

## License

This project is licensed under the [MIT License](LICENSE).
