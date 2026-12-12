"""Keep the Assistant warm (2026-12-13, Pankaj: "first question is slow").

The first question after a server start, or after the Assistant's word lists
went stale, waited while those lists were rebuilt from the database (device
brands and models, dealer and contact names, part names) and while the
database read the tables it had not touched for a while. This does that work
in the background: 25 seconds after start-up, then every 10 minutes it
rebuilds the lists and answers the Assistant's own suggested questions as an
active admin. Nothing is written (questions asked here are not logged) and a
failure only logs a line and is tried again next time.
"""
import asyncio
import logging
import time

INTERVAL = 600      # seconds between warm-ups
FIRST_DELAY = 25    # let start-up (and the dashboard warm-up) go first

log = logging.getLogger(__name__)


async def warm_once():
    from sqlalchemy import select
    from database import AsyncSessionLocal
    from models.user import User
    from services import assistant as A
    from services import assistant_learn as L
    from models.role_permissions import get_cached_module_hidden
    if get_cached_module_hidden("assistant"):     # Assistant switched off: nothing to warm
        return 0
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(select(User).where(User.status == True)  # noqa: E712
                                  .where(User.role == "admin").limit(1))).scalar_one_or_none()
        if not admin:
            return 0
        db.expunge(admin)                # keep its loaded fields through the rollbacks below
        await A._brands(db, force=True)
        await L.vocab(db, force=True)
        await L.learned_pairs(db)
        await A.set_scope(db, admin)
        start = await A.ask(db, admin, text="")
        asked = 0
        for q in (start.get("chips") or [])[:8]:
            if not isinstance(q, str) or not q.strip():
                continue
            try:
                await L.smart_ask(db, A, admin, q[:300], "")
                asked += 1
            except Exception as e:      # one bad question must not stop the rest
                log.warning(f"  [AssistantWarmup] '{q}' failed: {e}")
            await db.rollback()          # nothing is kept
            await asyncio.sleep(0.2)     # give real users the server between questions
        return asked


async def loop():
    await asyncio.sleep(FIRST_DELAY)
    while True:
        try:
            t0 = time.perf_counter()
            n = await warm_once()
            log.info(f"  [AssistantWarmup] Assistant warmed ({n} questions) in {time.perf_counter() - t0:.1f}s")
        except Exception as e:           # never break the app
            log.warning(f"  [AssistantWarmup] Warm-up failed (will retry): {e}")
        await asyncio.sleep(INTERVAL)
