"""Run the schema auto-fix with the OWNER database login (Data Security Checklist C2, 2026-12-05).

Use when the app runs as the restricted oxypc_app login (deploy/db_least_privilege.sql)
and a deploy added tables / columns / stage values:

    OXYPC_OWNER_DATABASE_URL=postgresql+asyncpg://oxypc:<pw>@localhost:5432/oxypc_db \
        python scripts/schema_fix_as_owner.py

Additive only (creates, never drops) — the same fix the app runs at start-up.
Then re-run the GRANT block of deploy/db_least_privilege.sql for the new tables.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


async def main():
    url = os.environ.get("OXYPC_OWNER_DATABASE_URL")
    if not url:
        sys.exit("Set OXYPC_OWNER_DATABASE_URL to the owner login URL.")
    from sqlalchemy.ext.asyncio import create_async_engine
    from db_validator import validate_and_fix
    engine = create_async_engine(url)
    try:
        report = await validate_and_fix(engine, auto_fix=True)
        print(report)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
