"""Wait until the configured database is reachable (used by Compose before migrations)."""
import sys
import time

from sqlalchemy import text

from app.core.database import get_engine

MAX_RETRIES = 30
DELAY = 2


def main() -> None:
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            print("database ready")
            return
        except Exception as exc:
            print(f"database not ready ({attempt}/{MAX_RETRIES}): {exc}", flush=True)
            if attempt == MAX_RETRIES:
                raise SystemExit("database unreachable after retries") from exc
            time.sleep(DELAY)


if __name__ == "__main__":
    sys.exit(main())
