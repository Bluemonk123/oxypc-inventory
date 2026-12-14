"""2026-12-14: selling needs the seller's own entity to match the tag's
(routers/sales.py _check_sellable) — a user with no entity on their profile
can't sell. Sale tests give their throwaway user the tag's entity first."""
import pathlib
import subprocess
import sys

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


def set_user_entity(username, entity):
    src = f"""
import asyncio, sys
sys.path.insert(0, r"{ROOT}")
from sqlalchemy import text
from database import AsyncSessionLocal
async def main():
    async with AsyncSessionLocal() as db:
        await db.execute(text("update users set entity = :e where username = :u"), {{"e": {entity!r}, "u": {username!r}}})
        await db.commit()
asyncio.run(main())
"""
    r = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True, cwd=ROOT, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
