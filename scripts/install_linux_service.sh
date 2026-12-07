#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    echo "Error: Please run this script as root (e.g. sudo $0)." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SERVICE_USER="dicomdb"
SERVICE_NAME="dicomdb"
INSTALL_BACKUP_TIMER="true"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --user)
            SERVICE_USER="${2:-}"
            shift 2
            ;;
        --service)
            SERVICE_NAME="${2:-}"
            shift 2
            ;;
        --app-dir)
            APP_DIR="$(cd "${2:-}" && pwd)"
            shift 2
            ;;
        --no-backup-timer)
            INSTALL_BACKUP_TIMER="false"
            shift
            ;;
        -h|--help)
            echo "Usage: sudo $0 [--user <name>] [--service <name>] [--app-dir <path>] [--no-backup-timer]"
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

PYTHON_EXE="$APP_DIR/.venv/bin/python"
RUN_SCRIPT="$APP_DIR/run.py"

if [[ ! -x "$PYTHON_EXE" ]]; then
    echo "Error: Virtualenv Python not found at $PYTHON_EXE. Run ./scripts/setup_linux.sh first." >&2
    exit 1
fi

if [[ ! -f "$RUN_SCRIPT" ]]; then
    echo "Error: run.py not found at $RUN_SCRIPT." >&2
    exit 1
fi

NOLOGIN="/bin/false"
for shell_path in /usr/sbin/nologin /sbin/nologin; do
    if [[ -x "$shell_path" ]]; then
        NOLOGIN="$shell_path"
        break
    fi
done

if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    echo "Creating system user '$SERVICE_USER'..."
    useradd --system --no-create-home --shell "$NOLOGIN" "$SERVICE_USER"
fi

mkdir -p "$APP_DIR/data" "$APP_DIR/backups"
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/data" "$APP_DIR/backups"
if [[ -f "$APP_DIR/.env" ]]; then
    chown "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/.env"
    chmod 600 "$APP_DIR/.env"
fi

SERVICE_FILE="/etc/systemd/system/${SERVICE_NAME}.service"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=DicomDB PACS Modality Inventory
After=network.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$APP_DIR
ExecStart=$PYTHON_EXE $RUN_SCRIPT
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

if [[ "$INSTALL_BACKUP_TIMER" == "true" ]]; then
    BACKUP_SERVICE="/etc/systemd/system/${SERVICE_NAME}-backup.service"
    BACKUP_TIMER="/etc/systemd/system/${SERVICE_NAME}-backup.timer"

    cat > "$BACKUP_SERVICE" <<EOF
[Unit]
Description=DicomDB Nightly Hot SQLite Backup

[Service]
Type=oneshot
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$APP_DIR
ExecStart=$PYTHON_EXE $APP_DIR/scripts/backup_db.py --backup-dir $APP_DIR/backups
EOF

    cat > "$BACKUP_TIMER" <<EOF
[Unit]
Description=Run DicomDB Nightly Backup at 02:00

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
fi

systemctl daemon-reload
systemctl enable --now "${SERVICE_NAME}.service"

if [[ "$INSTALL_BACKUP_TIMER" == "true" ]]; then
    systemctl enable --now "${SERVICE_NAME}-backup.timer"
fi

echo ""
echo "Service '${SERVICE_NAME}' installed and started."
echo "Useful commands:"
echo "  sudo systemctl status ${SERVICE_NAME}"
echo "  sudo journalctl -u ${SERVICE_NAME} -f"
if [[ "$INSTALL_BACKUP_TIMER" == "true" ]]; then
    echo "  sudo systemctl list-timers ${SERVICE_NAME}-backup.timer"
fi
