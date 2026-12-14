"""Test clean-up for rows that newer tables point at (2026-12-14).

Tables added since many tests were written (iqc_snapshots, work_orders,
stage_movements, grn_imports, …) hold foreign keys to devices / sales / lots,
so a test's old "delete from devices / sales" clean-up failed with a foreign
key error. purge_refs() deletes every row that points at the given ids, found
from the database's own foreign keys (two levels deep), so a clean-up keeps
working as tables are added. Used inside the tests' out-of-process scripts:

    from tests.cleanup_helpers import purge_refs
    await purge_refs(db, "devices", [dev.id])     # then delete the devices
"""
from sqlalchemy import text

_FK_SQL = text("""
    SELECT tc.table_name, kcu.column_name
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu
      ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
    JOIN information_schema.constraint_column_usage ccu
      ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema
    WHERE tc.constraint_type = 'FOREIGN KEY' AND ccu.table_name = :t AND ccu.column_name = 'id'
""")


async def purge_refs(db, table, ids, _depth=0):
    """Delete every row (in any table) that references table.id IN ids."""
    ids = [str(i) for i in ids if i is not None]
    if not ids or _depth > 2:
        return
    for child, col in (await db.execute(_FK_SQL, {"t": table})).all():
        if child == table:
            continue
        rows = (await db.execute(text(f'SELECT id FROM "{child}" WHERE "{col}"::text = ANY(:ids)'), {"ids": ids})).scalars().all() \
            if await _has_id(db, child) else []
        if rows:
            await purge_refs(db, child, rows, _depth + 1)
        await db.execute(text(f'DELETE FROM "{child}" WHERE "{col}"::text = ANY(:ids)'), {"ids": ids})


async def _has_id(db, table):
    return (await db.execute(text(
        "SELECT 1 FROM information_schema.columns WHERE table_name = :t AND column_name = 'id'"), {"t": table})).first() is not None
