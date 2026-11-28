"""Online, consistent SQLite backup (safe while a crawl is running).

    python scripts/backup_db.py backups/ga_$(date +%F).db
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import DB_PATH, backup  # noqa: E402

if __name__ == "__main__":
    dest = sys.argv[1] if len(sys.argv) > 1 else f"{DB_PATH}.backup"
    print("backed up to", backup(dest))
