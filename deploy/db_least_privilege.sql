-- App database login with fewer rights (Data Security Checklist C2 / D4, 2026-12-05)
--
-- Today the app logs in as the user that OWNS the tables, so one bad query or a
-- stolen app password can DROP them. After this script:
--   * oxypc_owner (your current app user) keeps owning everything and is used
--     ONLY for upgrades: schema fix (/admin/system/schema-fix), migrate_*.py, db_validator.py.
--   * oxypc_app is the login the running app uses: read / add / change / delete
--     rows, nothing else — no DROP, ALTER, TRUNCATE, CREATE.
--
-- Run as the postgres superuser on the database server, ONE TIME:
--   sudo -u postgres psql -d oxypc_db -v owner=oxypc -v app_pw="'choose-a-long-password'" -f deploy/db_least_privilege.sql
-- (owner = the user the app uses today; check OXYPC_DATABASE_URL.)
--
-- Then on the server:
--   1. OXYPC_DATABASE_URL  -> postgresql+asyncpg://oxypc_app:<app_pw>@<host>:5432/oxypc_db
--   2. OXYPC_AUTO_FIX=0    -> the app no longer tries schema changes at start-up
--   3. restart; open /admin/system/health — schema_in_sync must stay true.
-- After every deploy that adds tables/columns/stage values, run the schema fix
-- with the OWNER login:
--   OXYPC_OWNER_DATABASE_URL=<owner url> python scripts/schema_fix_as_owner.py
-- then re-run the GRANT block at the bottom so oxypc_app can use the new tables.
-- (Start-up "[Master] step failed" lines about ALTER TABLE are expected with
-- oxypc_app when nothing needs changing.)
-- Undo: point OXYPC_DATABASE_URL back to the owner URL and restart.

\set ON_ERROR_STOP on
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'oxypc_app') THEN
    CREATE ROLE oxypc_app LOGIN;
  END IF;
END $$;
ALTER ROLE oxypc_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :app_pw;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE oxypc_db TO oxypc_app;
GRANT USAGE ON SCHEMA public TO oxypc_app;

-- re-runnable GRANT block (run again after new tables are added)
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO oxypc_app;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO oxypc_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO oxypc_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :owner IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO oxypc_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :owner IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO oxypc_app;
ALTER DEFAULT PRIVILEGES FOR ROLE :owner IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO oxypc_app;
