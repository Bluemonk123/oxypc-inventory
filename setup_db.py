"""
OxyPC Inventory — First Run Database Setup
Run this ONCE after installing PostgreSQL to create tables and admin user.
Usage: python setup_db.py
"""
import asyncio
import sys
import getpass
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import text

from config import DATABASE_URL
from database import Base
from models import User, LoginLog, Lot, Device, StageMovement, RepairJob, QCCheck, Sale, Return
from models import SparePart, SparePartPurchase, SparePartConsumption, RAMTracking, MasterData
from models.user import UserRole
from models.master import MASTER_SEED
from auth.dependencies import hash_password


async def create_tables(engine):
    print("Creating database tables...")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    print("  Tables created successfully.")


async def create_admin(session: AsyncSession):
    from sqlalchemy import select
    result = await session.execute(select(User).where(User.role == UserRole.admin))
    if result.scalars().first():
        print("  An admin user already exists. Skipping.")
        return

    # No built-in default password (2026-12-12): every installation, ours or a
    # white-label client's, gets a password chosen at setup. Unattended setup
    # reads OXYPC_SETUP_ADMIN_PASSWORD (and optionally _USERNAME / _FULL_NAME)
    # from the environment and stops if it is missing or too short.
    import os
    env_pw = (os.environ.get("OXYPC_SETUP_ADMIN_PASSWORD") or "").strip()
    try:
        if env_pw:
            raise EOFError
        print("\nCreate admin account:")
        username = input("  Admin username [admin]: ").strip() or "admin"
        full_name = input("  Admin full name [Administrator]: ").strip() or "Administrator"

        while True:
            password = getpass.getpass("  Password (10 characters or more): ").strip()
            if len(password) < 10:
                print("  Too short. Use 10 characters or more.")
                continue
            confirm = getpass.getpass("  Confirm password: ").strip()
            if password == confirm:
                break
            print("  Passwords don't match. Try again.")
    except EOFError:
        if len(env_pw) < 10:
            print("\n  ERROR: no terminal to ask for the admin password. Set OXYPC_SETUP_ADMIN_PASSWORD"
                  " (10 characters or more) and run again. No admin user was created.")
            sys.exit(1)
        print("\n  [Unattended setup] Admin account from OXYPC_SETUP_ADMIN_* settings.")
        username = (os.environ.get("OXYPC_SETUP_ADMIN_USERNAME") or "admin").strip()
        full_name = (os.environ.get("OXYPC_SETUP_ADMIN_FULL_NAME") or "Administrator").strip()
        password = env_pw

    admin = User(
        username=username,
        full_name=full_name,
        password_hash=hash_password(password),
        role=UserRole.admin,
        status=True,
        created_by="setup",
    )
    session.add(admin)
    await session.commit()
    print(f"\n  Admin user '{username}' created.")
    print(f"  Login at: http://localhost:8000")


async def seed_master_data(session: AsyncSession):
    from sqlalchemy import select
    existing = await session.execute(select(MasterData))
    if existing.scalars().first():
        print("  Master data already seeded. Skipping.")
        return
    print("Seeding master data...")
    count = 0
    for category, values in MASTER_SEED.items():
        for i, value in enumerate(values):
            item = MasterData(category=category, value=value, display_order=i)
            session.add(item)
            count += 1
    await session.commit()
    print(f"  {count} master data values seeded.")


async def main():
    print("=" * 50)
    print("  OxyPC Inventory — Database Setup")
    print("=" * 50)
    print(f"\nDatabase: {DATABASE_URL}\n")

    engine = create_async_engine(DATABASE_URL, echo=False)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        print("  Database connection: OK")
    except Exception as e:
        print(f"\nERROR: Cannot connect to database.")
        print(f"  {e}")
        print("\nMake sure PostgreSQL is running and the database exists:")
        print("  psql -U postgres -c \"CREATE USER oxypc WITH PASSWORD '<choose-a-password>';\"")
        print("  psql -U postgres -c \"CREATE DATABASE oxypc_db OWNER oxypc;\"")
        sys.exit(1)

    await create_tables(engine)

    async with SessionLocal() as session:
        await create_admin(session)
        await seed_master_data(session)

    await engine.dispose()
    print("\n" + "=" * 50)
    print("  Setup complete!")
    print("  Run:  python main.py")
    print("  Then open: http://localhost:8000")
    print("=" * 50 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
