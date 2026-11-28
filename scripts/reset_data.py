"""Delete ALL investment data from MongoDB so you can start fresh.

    python scripts/reset_data.py            # keeps settings + Zerodha login
    python scripts/reset_data.py --all      # also clears settings, Zerodha login, wizard state
Tip: run `python scripts/backup.py` first if you might want the data back.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.database.connection import db_manager  # noqa: E402
from backend.app.services.reset import reset_data  # noqa: E402


async def main() -> None:
    db = await db_manager.connect()
    if db_manager.is_memory_fallback:
        print("MongoDB isn't connected (check MONGODB_URI) - nothing to reset.")
        return
    print(f"This will permanently delete data in database '{db.name}'.")
    if input("Type RESET to continue: ").strip() != "RESET":
        print("Cancelled.")
        return
    counts = await reset_data(db, include_settings="--all" in sys.argv)
    print({k: v for k, v in counts.items() if v} or "Already empty.")
    await db_manager.close()


asyncio.run(main())
