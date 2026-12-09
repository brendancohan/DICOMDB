"""Pure-Python WAL-safe SQLite + attachments backup script (supports multiple/network destinations)."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.backup_utils import run_redundant_backup
from app.config import settings


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Create WAL-safe DicomDB full .zip backups across one or more directories."
    )
    parser.add_argument("--db", default=settings.db_path, help="Path to source SQLite database")
    parser.add_argument(
        "--backup-dir",
        action="append",
        dest="backup_dirs",
        help="Destination directory (repeatable; defaults to DICOMDB_BACKUP_DIRS)",
    )
    parser.add_argument(
        "--keep-days",
        type=int,
        default=settings.backup_keep_days,
        help="Delete backups older than N days (0 = keep forever)",
    )
    args = parser.parse_args()

    src_path = Path(args.db)
    if not src_path.is_file():
        print(f"Error: database not found at {src_path}", file=sys.stderr)
        sys.exit(1)

    dirs = args.backup_dirs if args.backup_dirs else list(settings.backup_dirs)
    results = run_redundant_backup(str(src_path), dirs, keep_days=args.keep_days)
    ok_count = 0
    for r in results:
        if r["ok"]:
            ok_count += 1
            print(f"Backed up to {r['path']}")
        else:
            print(f"Backup FAILED for {r['dir']}: {r['error']}", file=sys.stderr)

    if ok_count == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
