# DicomDB TODO & Backlog

## Identity Provider (IdP) Integration
- [ ] Choose protocol/provider (OIDC such as Microsoft Entra ID / Okta / Authentik / Keycloak, LDAP/Active Directory, SAML, or reverse-proxy header auth like `Remote-User` / `X-Forwarded-User`).
- [ ] Design account auto-provisioning in the `users` table on first login and IdP group/claim mapping to admin vs. standard user roles.
- [ ] Keep `pacsadmin` as a local break-glass administrator account.
- [ ] Support configurable local username/password login fallback alongside SSO (e.g., via `.env` flags).
- [ ] Ensure IdP usernames/identities flow cleanly into `audit_log` attribution.

## Security & Access Control Hardening
- [x] Restrict admin-only backup/restore routes in `app/routes/backup_routes.py` (`/backup/download`, `/backup/safety/{filename}`, `/backup/restore`) to `require_admin` and align UI visibility in `app/templates/backup.html` (keeping `/backup/settings` and `/backup/modality-types*` editable by standard staff).
- [x] Add a startup warning in `app/main.py` / `app/auth.py` (plus UI banner for `pacsadmin`) if `DICOMDB_SECRET_KEY` or `pacsadmin`'s password remain at their insecure defaults (`change-me-in-production` / `changeme`).
- [x] Add login brute-force rate limiting / temporary lockout on `POST /login` in `app/routes/auth_routes.py`.
- [x] Add CSRF token protection on state-changing `POST` forms (in addition to `SameSite=Lax`).

## Documentation & Cleanup
- [x] Update `AGENTS.md` to reflect local user accounts (instead of shared password) and document newer modules (`backup_routes.py`, `backup_utils.py`, `xlsx_importer.py`, `config_sheet_importer.py`) and scripts (`setup_linux.sh`, `install_linux_service.sh`, `backup_db.py`).
- [x] Update `README.md` (line 13) to replace outdated mentions of "optional staff initials" and "change shared password" with the current local user account behavior.
- [x] Remove unused `editor_label` form parameters in `app/routes/backup_routes.py` and `app/routes/modality_routes.py` that are ignored by `get_editor_label()` in `app/auth.py`.
- [x] Add a CI workflow (`.github/workflows/ci.yml`) to run `ruff`, `pytest`, `pip-audit`, and `shellcheck` on pushes and PRs.

## Optional / Next-Phase Features
- [x] Add pagination to the inventory (`app/routes/modality_routes.py`) and audit log (`app/routes/audit_routes.py`) views.
- [ ] Persist last TCP / `C-ECHO` connectivity check results and timestamps per AE Title and display status in the inventory table.
- [ ] Add bulk inventory actions (multi-select for status updates, route assignments, or fleet-wide `C-ECHO` sweeps).
