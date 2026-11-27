"""Export JSON backup of critical MongoDB collections (transactions, instruments, SIPs, alert rules)."""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.database.connection import db_manager


async def export_backup() -> None:
    db = await db_manager.connect()
    out_dir = ROOT_DIR / "backups"
    out_dir.mkdir(exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    out_file = out_dir / f"backup_{ts}.json"

    collections = ["instruments", "transactions", "holdings", "sip_schedules", "watchlists", "alert_rules"]
    payload = {}
    for col in collections:
        docs = await db[col].find({}).to_list(None)
        payload[col] = docs

    out_file.write_text(json.dumps(payload, default=str, indent=2), encoding="utf-8")
    print(f"Backup written to {out_file}")
    await db_manager.close()


if __name__ == "__main__":
    asyncio.run(export_backup())
