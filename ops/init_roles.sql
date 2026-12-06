-- RentMate database role bootstrap (one-time privileged step).
--
-- Run as a superuser (or a role with CREATEROLE and ownership of the target
-- tables) against each database, for example:
--
--   psql -U rentmate -d rentmate \
--     -v db_name=rentmate \
--     -v app_password='<secret>' \
--     -v migrator_password='<secret>' \
--     -f ops/init_roles.sql
--
-- This script creates/normalizes the application and migration roles, grants
-- schema access, and transfers ownership of existing public objects to the
-- migration role.  It deliberately does NOT grant table DML: Alembic revision
-- 0016_role_grants owns the least-privilege table/sequence grants.
--
-- Passwords are supplied as psql variables and are never stored in this file.

\set ON_ERROR_STOP on

-- Required psql variables: db_name, app_password, migrator_password.
-- Missing variables cause the following statements to fail; do not run with
-- empty passwords.

-- Create the roles when absent; never make them superusers or role creators.
SELECT 'CREATE ROLE rentmate_app LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rentmate_app')
\gexec
SELECT 'CREATE ROLE rentmate_migrator LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rentmate_migrator')
\gexec

ALTER ROLE rentmate_app
  LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE rentmate_migrator
  LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

ALTER ROLE rentmate_app PASSWORD :'app_password';
ALTER ROLE rentmate_migrator PASSWORD :'migrator_password';

GRANT CONNECT ON DATABASE :"db_name" TO rentmate_app, rentmate_migrator;
GRANT USAGE ON SCHEMA public TO rentmate_app;
GRANT USAGE, CREATE ON SCHEMA public TO rentmate_migrator;

-- The new owner must have CREATE on the schema before an ownership transfer.
DO $$
DECLARE
  object_row record;
BEGIN
  -- Transfer tables first.  A serial/identity sequence is linked to its
  -- table and cannot be re-owned directly; ALTER TABLE moves that linkage.
  FOR object_row IN
    SELECT c.relname, c.relkind
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p')
    ORDER BY c.relname
  LOOP
    EXECUTE format(
      'ALTER TABLE public.%I OWNER TO rentmate_migrator',
      object_row.relname
    );
  END LOOP;
  -- Only standalone sequences need an explicit owner change.
  FOR object_row IN
    SELECT c.relname
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind = 'S'
      AND NOT EXISTS (
        SELECT 1 FROM pg_depend d
        WHERE d.objid = c.oid
          AND d.classid = 'pg_class'::regclass
          AND d.refclassid = 'pg_class'::regclass
          AND d.deptype IN ('a', 'i')
      )
    ORDER BY c.relname
  LOOP
    EXECUTE format(
      'ALTER SEQUENCE public.%I OWNER TO rentmate_migrator',
      object_row.relname
    );
  END LOOP;
END
$$;

-- 0016_role_grants is applied next by the migrator connection.
