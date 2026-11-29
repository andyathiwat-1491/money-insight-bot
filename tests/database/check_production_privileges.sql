-- Run only in the disposable rehearsal cluster. The probe login is rolled back.
BEGIN;
CREATE ROLE spending_discord_bot_prod LOGIN NOINHERIT;
GRANT spending_discord_expense_writer TO spending_discord_bot_prod
    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE;

DO $audit$
DECLARE
    wrapper regprocedure := 'spending_private.promote_production_discord_expense(text,text,text,timestamptz,numeric,uuid,uuid,text)';
    original regprocedure := 'spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)';
    writer oid := 'spending_discord_expense_writer'::regrole;
    definer oid := 'spending_discord_expense_owner'::regrole;
    login oid := 'spending_discord_bot_prod'::regrole;
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_proc p WHERE p.oid = wrapper AND p.prosecdef AND p.proowner = definer
            AND 'search_path=pg_catalog, pg_temp' = ANY(p.proconfig)
    ) OR NOT has_function_privilege(writer, wrapper, 'EXECUTE')
      OR has_function_privilege(writer, wrapper, 'EXECUTE WITH GRANT OPTION')
      OR has_function_privilege(writer, original, 'EXECUTE')
      OR has_function_privilege(login, wrapper, 'EXECUTE')
      OR has_function_privilege(login, original, 'EXECUTE')
      OR NOT pg_has_role(login, writer, 'SET')
      OR pg_has_role(login, writer, 'USAGE')
      OR pg_has_role(login, definer, 'MEMBER')
      OR pg_has_role(writer, definer, 'MEMBER')
      OR pg_has_role('rehearsal_deployer', definer, 'SET')
      OR has_schema_privilege(definer, 'spending_private', 'CREATE')
    THEN RAISE EXCEPTION 'Unexpected role or function privileges'; END IF;

    IF EXISTS (
        SELECT FROM pg_roles r
        WHERE (r.oid IN (writer, definer, login) AND
                (r.rolsuper OR r.rolbypassrls OR r.rolreplication OR r.rolcreatedb OR r.rolcreaterole
                 OR r.rolcanlogin <> (r.oid = login)))
           OR (r.rolname IN ('anon', 'authenticated', 'service_role', 'authenticator') AND
                (has_function_privilege(r.oid, wrapper, 'EXECUTE')
                 OR has_function_privilege(r.oid, original, 'EXECUTE')
                 OR pg_has_role(r.oid, writer, 'SET')
                 OR pg_has_role(r.oid, definer, 'SET')))
    ) THEN RAISE EXCEPTION 'Unexpected privileged role attributes'; END IF;

    IF EXISTS (
        SELECT FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r' AND n.nspname IN ('public', 'spending_private')
          AND (has_any_column_privilege(writer, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES')
            OR has_table_privilege(writer, c.oid, 'DELETE,TRUNCATE,TRIGGER,MAINTAIN')
            OR has_any_column_privilege(login, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES')
            OR has_table_privilege(login, c.oid, 'DELETE,TRUNCATE,TRIGGER,MAINTAIN')
            OR (n.nspname = 'public' AND NOT c.relrowsecurity))
    ) THEN RAISE EXCEPTION 'Unexpected table privileges or missing RLS'; END IF;
END;
$audit$;

SET SESSION AUTHORIZATION spending_discord_bot_prod;
SET LOCAL ROLE spending_discord_expense_writer;
DO $identity$
BEGIN
    IF current_user <> 'spending_discord_expense_writer'
       OR session_user <> 'spending_discord_bot_prod'
    THEN RAISE EXCEPTION 'Unexpected session or writer identity'; END IF;
END;
$identity$;
RESET SESSION AUTHORIZATION;
ROLLBACK;
