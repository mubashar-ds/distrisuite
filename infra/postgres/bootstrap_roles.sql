-- DistriSuite local PostgreSQL bootstrap.
-- Initial provisioning only.
-- Execute through the reviewed provisioning workflow.
-- Credentials and login activation are handled separately.

DO $bootstrap$
BEGIN
    IF current_database() <> 'distrisuite' OR current_user <> 'postgres'
       OR session_user <> 'postgres' THEN
        RAISE EXCEPTION 'Unexpected database or administrator';
    END IF;

    CREATE ROLE distrisuite_owner NOLOGIN;
    CREATE ROLE distrisuite_migrator NOLOGIN NOINHERIT;
    CREATE ROLE distrisuite_app NOLOGIN NOINHERIT;

    GRANT distrisuite_owner TO distrisuite_migrator
        WITH INHERIT FALSE, SET TRUE, ADMIN FALSE;

    CREATE SCHEMA distri AUTHORIZATION distrisuite_owner;
    CREATE SCHEMA distri_meta AUTHORIZATION distrisuite_owner;
    REVOKE ALL ON SCHEMA distri, distri_meta FROM PUBLIC;

    REVOKE CONNECT, TEMPORARY ON DATABASE distrisuite FROM PUBLIC;
    GRANT CONNECT ON DATABASE distrisuite TO distrisuite_app, distrisuite_migrator;
    GRANT USAGE ON SCHEMA distri TO distrisuite_app;
END
$bootstrap$;
