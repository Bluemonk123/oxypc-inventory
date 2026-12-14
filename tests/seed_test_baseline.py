"""Baseline rows some tests expect a database to already have (2026-12-14).

The dev / staging databases have them; an empty database (a fresh CI or
container setup) does not, so those tests failed with "need at least one
active l1_engineer", "fixture DB needs at least 2 active StorageLocations",
"no part to edit", "Need at least 1 CRMContact". Each block only adds rows
when the table has fewer than needed, so on a real database it changes
nothing. Every row is named "ITest Seed …" so it is easy to spot.

Run by tests/conftest.py once per session (set OXYPC_TEST_SEED=0 to skip),
or by hand: python -m tests.seed_test_baseline
"""
import asyncio
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select  # noqa: E402

import models  # noqa: E402,F401  (every model, for FK resolution)
from database import AsyncSessionLocal  # noqa: E402


async def _count(db, stmt):
    return (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0


async def main():
    from auth.dependencies import hash_password
    from models.user import User, UserRole
    from models.lot import Lot
    from models.location import StorageLocation, ZoneType, UnitType
    from models.spare_parts import SparePart
    from models.crm import CRMContact

    added = []
    async with AsyncSessionLocal() as db:
        if not await _count(db, select(Lot.id).where(Lot.is_trashed.isnot(True))):
            db.add(Lot(lot_number="ITSEED-LOT-1", supplier_name="ITest Seed Supplier"))
            added.append("lot")
        pw = None
        for role in ("l1_engineer", "l2_engineer", "l3_engineer", "qc_inspector", "iqc_inspector",
                     "sales", "inventory_manager", "spare_parts_manager"):
            need = 2 - await _count(db, select(User.id).where(User.role == UserRole(role), User.status.is_(True)))
            for n in range(max(need, 0)):
                pw = pw or hash_password(uuid.uuid4().hex)       # nobody signs in as these
                db.add(User(username=f"itseed_{role}_{n}", full_name=f"ITest Seed {role} {n}",
                            password_hash=pw, role=UserRole(role), status=True))
                added.append(f"user {role}")
        need = 2 - await _count(db, select(StorageLocation.id).where(StorageLocation.is_active.is_(True)))
        for n in range(max(need, 0)):
            db.add(StorageLocation(zone=ZoneType.warehouse, unit_type=UnitType.rack,
                                   unit_id=f"ITSEED-RACK-{n + 1}", description="ITest Seed", is_active=True))
            added.append("storage location")
        need = 2 - await _count(db, select(SparePart.id).where(SparePart.is_trashed.isnot(True)))
        for n in range(max(need, 0)):
            db.add(SparePart(part_code=f"ITSEEDP{n + 1}", name=f"ITest Seed Part {n + 1}", category="RAM",
                             unit_price=100, qty_in_stock=10))
            added.append("spare part")
        need = 2 - await _count(db, select(CRMContact.id).where(CRMContact.is_trashed.isnot(True)))
        for n in range(max(need, 0)):
            db.add(CRMContact(contact_code=f"ITSEED{n + 1}", company_name=f"ITest Seed Account {n + 1}",
                              gstin=f"29ITSEED{n + 1:04d}Z5"[:15]))
            added.append("crm contact")
        # Master Data lists a fresh install gets from setup_db.py (entities,
        # brands, payment modes, …) — only categories that have no rows at all.
        from models.master import MasterData, MASTER_SEED
        have = set((await db.execute(select(MasterData.category).distinct())).scalars().all())
        extra = {"spare_part_brand": ["Dell", "Lenovo", "HP"]}   # empty in MASTER_SEED; Part Master's Make list
        for cat, values in list(MASTER_SEED.items()) + list(extra.items()):
            if cat in have or not values:
                continue
            have.add(cat)
            for i, v in enumerate(values):
                db.add(MasterData(category=cat, value=v, display_order=i, is_active=True))
            added.append(f"master {cat}")
        await db.commit()
    print("seeded: " + (", ".join(added) if added else "nothing needed"))


if __name__ == "__main__":
    asyncio.run(main())
