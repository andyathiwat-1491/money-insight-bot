-- TEST only. Run after migration 03 commits, before provisioning the bot login.
BEGIN READ ONLY;

DO $verify$
DECLARE
    writer constant text := 'spending_discord_expense_writer';
    definer constant text := 'spending_discord_expense_owner';
    routine constant regprocedure :=
        'spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)'::regprocedure;
    event_index constant regclass := 'public.transactions_discord_slash_event_idx'::regclass;
    api_role text;
    app_table text;
BEGIN
    IF (SELECT count(*) FROM pg_roles WHERE rolname IN (writer, definer)
        AND NOT (rolcanlogin OR rolinherit OR rolsuper OR rolbypassrls OR rolcreaterole
                 OR rolcreatedb OR rolreplication)) <> 2
        OR EXISTS (
            SELECT 1 FROM pg_auth_members AS membership
            JOIN pg_roles AS granted ON granted.oid = membership.roleid
            JOIN pg_roles AS member ON member.oid = membership.member
            WHERE (member.rolname IN (writer, definer))
               OR (granted.rolname IN (writer, definer)
                   AND (member.rolname <> 'postgres' OR membership.set_option
                        OR membership.inherit_option))
        ) THEN
        RAISE EXCEPTION 'Unexpected Discord role attributes or membership';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_proc AS proc JOIN pg_roles AS owner ON owner.oid = proc.proowner
        WHERE proc.oid = routine::oid AND owner.rolname = definer AND proc.prosecdef
          AND 'search_path=pg_catalog, pg_temp' = ANY (proc.proconfig)
    ) OR EXISTS (
        SELECT 1 FROM pg_proc AS proc
        CROSS JOIN LATERAL aclexplode(coalesce(proc.proacl, acldefault('f', proc.proowner))) AS entry
        WHERE proc.oid = routine::oid AND entry.privilege_type = 'EXECUTE'
          AND (entry.grantee NOT IN (proc.proowner, (SELECT oid FROM pg_roles WHERE rolname = writer))
               OR (entry.grantee <> proc.proowner AND entry.is_grantable))
    ) OR NOT has_function_privilege(writer, routine::oid, 'EXECUTE')
      OR NOT has_schema_privilege(writer, 'spending_private', 'USAGE')
      OR has_schema_privilege(writer, 'spending_private', 'CREATE')
      OR has_schema_privilege(definer, 'spending_private', 'CREATE') THEN
        RAISE EXCEPTION 'Unexpected function owner, search path, or privileges';
    END IF;

    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role', 'authenticator'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            IF has_schema_privilege(api_role, 'spending_private', 'USAGE')
                OR has_function_privilege(api_role, routine::oid, 'EXECUTE')
                OR pg_has_role(api_role, writer, 'SET')
                OR pg_has_role(api_role, definer, 'SET') THEN
                RAISE EXCEPTION 'Unexpected access for %', api_role;
            END IF;
        END IF;
    END LOOP;

    FOREACH app_table IN ARRAY ARRAY[
        'public.users', 'public.categories', 'public.transactions',
        'public.daily_summaries', 'public.spending_insights', 'public.report_rebuild_state'
    ] LOOP
        IF has_any_column_privilege(writer, app_table, 'SELECT, INSERT, UPDATE, REFERENCES')
            OR has_table_privilege(writer, app_table, 'DELETE, TRUNCATE, TRIGGER, MAINTAIN') THEN
            RAISE EXCEPTION 'Writer has direct table privileges on %', app_table;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_class WHERE oid = app_table::regclass AND relrowsecurity
              AND relowner <> (SELECT oid FROM pg_roles WHERE rolname = definer)
        ) THEN
            RAISE EXCEPTION 'RLS disabled or definer owns %', app_table;
        END IF;
    END LOOP;

    IF EXISTS (
        SELECT 1
        FROM (VALUES
            ('users', 'discord_expense_owner_read_link', 'SELECT'),
            ('users', 'discord_expense_owner_lock_link', 'UPDATE'),
            ('categories', 'discord_expense_owner_read_category', 'SELECT'),
            ('transactions', 'discord_expense_owner_read_slash', 'SELECT'),
            ('transactions', 'discord_expense_owner_insert_slash', 'INSERT'),
            ('users', 'users_select_own', 'SELECT'),
            ('categories', 'categories_select_own', 'SELECT'),
            ('transactions', 'transactions_select_own', 'SELECT'),
            ('daily_summaries', 'daily_summaries_select_own', 'SELECT'),
            ('spending_insights', 'spending_insights_select_own', 'SELECT')
        ) AS expected(table_name, policy_name, command)
        WHERE NOT EXISTS (
            SELECT 1 FROM pg_policies AS policy
            WHERE policy.schemaname = 'public' AND policy.tablename = expected.table_name
              AND policy.policyname = expected.policy_name AND policy.cmd = expected.command
              AND policy.roles = ARRAY[
                  CASE WHEN expected.policy_name LIKE 'discord_expense_owner_%'
                      THEN definer ELSE 'authenticated' END
              ]::name[]
        )
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'users'
          AND policyname = 'discord_expense_owner_lock_link' AND with_check = 'false'
    ) THEN
        RAISE EXCEPTION 'Expected writer or dashboard policies are missing or changed';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_index
        WHERE indexrelid = event_index AND indrelid = 'public.transactions'::regclass
          AND indisunique AND indisvalid AND indisready AND indnkeyatts = 2 AND indnatts = 2
          AND pg_get_indexdef(indexrelid, 1, false) = 'discord_application_id'
          AND pg_get_indexdef(indexrelid, 2, false) = 'discord_interaction_id'
          AND pg_get_expr(indpred, indrelid) = '(source = ''discord_slash''::text)'
    ) OR NOT EXISTS (
        SELECT 1 FROM pg_index
        WHERE indexrelid = 'public.transactions_submission_item_idx'::regclass
          AND indrelid = 'public.transactions'::regclass AND indisvalid AND indisunique
    ) THEN
        RAISE EXCEPTION 'Expected slash or legacy uniqueness index is missing or invalid';
    END IF;
END;
$verify$;

-- Review full expressions and any additional policies against baseline 02 and migration 03.
SELECT tablename, policyname, roles, cmd, qual, with_check
FROM pg_policies
WHERE schemaname = 'public'
  AND tablename IN ('users', 'categories', 'transactions', 'daily_summaries', 'spending_insights')
ORDER BY tablename, policyname;

ROLLBACK;
SELECT 'PASS: Migration 03 deployment assertions completed' AS deployment_check;
