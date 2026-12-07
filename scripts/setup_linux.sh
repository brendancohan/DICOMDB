#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$APP_DIR"

WHEELHOUSE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --wheelhouse)
            WHEELHOUSE="${2:-}"
            if [[ -z "$WHEELHOUSE" ]]; then
                echo "Error: --wheelhouse requires a directory path." >&2
                exit 1
            fi
            shift 2
            ;;
        -h|--help)
            echo "Usage: $0 [--wheelhouse <dir>]"
            echo "  --wheelhouse <dir>  Install Python packages offline from a local wheelhouse directory."
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

echo "=== DicomDB Linux Setup ==="

PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >/dev/null 2>&1; then
            PYTHON_BIN="$candidate"
            break
        fi
    fi
done

if [[ -z "$PYTHON_BIN" ]]; then
    echo "Error: Python 3.11+ is required but was not found." >&2
    echo "Install Python 3.11+ and venv support for your distribution:" >&2
    echo "  Debian/Ubuntu:       sudo apt update && sudo apt install -y python3 python3-venv python3-pip" >&2
    echo "  RHEL/Rocky/Alma/Fed: sudo dnf install -y python3.11 python3.11-pip" >&2
    echo "  openSUSE:            sudo zypper install -y python311 python311-pip" >&2
    exit 1
fi

echo "Using Python: $($PYTHON_BIN --version) ($PYTHON_BIN)"

if [[ ! -d ".venv" ]]; then
    echo "Creating Python virtual environment (.venv)..."
    if ! "$PYTHON_BIN" -m venv .venv; then
        echo "Error: Failed to create virtual environment. Ensure python3-venv is installed." >&2
        echo "  Debian/Ubuntu: sudo apt install -y python3-venv" >&2
        exit 1
    fi
fi

if [[ -n "$WHEELHOUSE" ]]; then
    if [[ ! -d "$WHEELHOUSE" ]]; then
        echo "Error: Wheelhouse directory not found: $WHEELHOUSE" >&2
        exit 1
    fi
    echo "Installing dependencies offline from wheelhouse: $WHEELHOUSE..."
    .venv/bin/python -m pip install --no-index --find-links="$WHEELHOUSE" -r requirements.txt
else
    echo "Installing dependencies from requirements.txt..."
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -r requirements.txt
fi

ENV_FILE="$APP_DIR/.env"
if [[ ! -f "$ENV_FILE" ]]; then
    read -r -p "Will DicomDB run behind an HTTPS reverse proxy (Nginx/Caddy/Apache)? (y/N): " BEHIND_PROXY
    if [[ "$BEHIND_PROXY" =~ ^[Yy]$ ]]; then
        DEFAULT_HOST="127.0.0.1"
        PROXY_HEADERS="true"
        COOKIE_SECURE="true"
    else
        DEFAULT_HOST="0.0.0.0"
        PROXY_HEADERS="false"
        COOKIE_SECURE="false"
    fi

    read -r -p "HTTP Port [8000]: " PORT_INPUT
    PORT="${PORT_INPUT:-8000}"

    read -r -p "Default Calling AE Title for C-ECHO [DICOMDB]: " AET_INPUT
    CALLING_AET="${AET_INPUT:-DICOMDB}"

    SECRET_KEY="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"

    cat > "$ENV_FILE" <<EOF
DICOMDB_HOST=$DEFAULT_HOST
DICOMDB_PORT=$PORT
DICOMDB_DB_PATH=data/pacs_inventory.db
DICOMDB_SECRET_KEY=$SECRET_KEY
DICOMDB_USERNAME=pacsadmin
DICOMDB_DEFAULT_PASSWORD=changeme
DICOMDB_CALLING_AET=$CALLING_AET
DICOMDB_COOKIE_SECURE=$COOKIE_SECURE
DICOMDB_PROXY_HEADERS=$PROXY_HEADERS
DICOMDB_FORWARDED_ALLOW_IPS=127.0.0.1
EOF
    chmod 600 "$ENV_FILE"
    echo "Created .env with generated secret key (permissions 600)."
else
    echo ".env already exists; leaving it unchanged."
fi

read -r -p "Set the pacsadmin password now? (y/N): " SET_PW
if [[ "$SET_PW" =~ ^[Yy]$ ]]; then
    .venv/bin/python scripts/set_password.py
fi

echo ""
echo "Setup complete! Next steps:"
echo "  Run directly:          ./.venv/bin/python run.py"
echo "  Install systemd unit:  sudo ./scripts/install_linux_service.sh"
