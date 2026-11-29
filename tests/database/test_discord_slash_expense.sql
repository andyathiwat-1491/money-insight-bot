-- Run only in an isolated test database after the migration has been reviewed.
-- Use the migration administrator, with permission to grant the writer role.
-- The separate concurrency section in the migration notes needs two sessions.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL row_security = on;

GRANT spending_discord_expense_writer TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;

DO $acl$
DECLARE
    writer_function constant regprocedure :=
        'spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)'::regprocedure;
    tested_role text;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_proc AS routine
        JOIN pg_roles AS owner ON owner.oid = routine.proowner
        WHERE routine.oid = writer_function AND routine.prosecdef
          AND 'search_path=pg_catalog, pg_temp' = ANY (routine.proconfig)
          AND owner.rolname = 'spending_discord_expense_owner'
          AND NOT (owner.rolcanlogin OR owner.rolsuper OR owner.rolbypassrls)
    ) OR has_schema_privilege('spending_discord_expense_owner', 'spending_private', 'CREATE')
      OR has_schema_privilege('spending_discord_expense_writer', 'spending_private', 'CREATE') THEN
        RAISE EXCEPTION 'Unexpected definer ownership or schema privileges';
    END IF;

    FOREACH tested_role IN ARRAY ARRAY['anon', 'authenticated', 'service_role', 'authenticator'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = tested_role) THEN
            IF has_function_privilege(tested_role, writer_function::oid, 'EXECUTE')
                OR pg_has_role(tested_role, 'spending_discord_expense_writer', 'SET')
                OR pg_has_role(tested_role, 'spending_discord_expense_owner', 'SET') THEN
                RAISE EXCEPTION 'Unexpected writer access for role %', tested_role;
            END IF;
        END IF;
    END LOOP;

    IF pg_has_role('spending_discord_expense_writer', 'spending_discord_expense_owner', 'MEMBER') THEN
        RAISE EXCEPTION 'The writer can assume the definer role';
    END IF;
END;
$acl$;

INSERT INTO auth.users (id, email) VALUES
    ('00000000-0000-4000-8000-000000000001', 'slash-a@example.invalid'),
    ('00000000-0000-4000-8000-000000000002', 'slash-b@example.invalid');

INSERT INTO public.users (id, discord_user_id) VALUES
    ('00000000-0000-4000-8000-000000000001', '11'),
    ('00000000-0000-4000-8000-000000000002', '12');

INSERT INTO public.categories (user_id, id, name)
SELECT id, id, 'Synthetic category'
FROM public.users WHERE discord_user_id IN ('11', '12');

GRANT spending_discord_expense_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
SET LOCAL ROLE spending_discord_expense_owner;

DO $definer$
BEGIN
    PERFORM 1 FROM public.users WHERE discord_user_id = '11' FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Definer could not lock the linked profile';
    END IF;

    BEGIN
        UPDATE public.users SET discord_user_id = '19' WHERE discord_user_id = '11';
        RAISE EXCEPTION 'Definer could change a profile link';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
END;
$definer$;

RESET ROLE;
SET LOCAL ROLE spending_discord_expense_writer;

DO $writer$
DECLARE
    category_a constant uuid := '00000000-0000-4000-8000-000000000001';
    category_b constant uuid := '00000000-0000-4000-8000-000000000002';
    event_time constant timestamptz := '2026-01-15 17:00:00+00';
    first_id uuid;
    replay_id uuid;
BEGIN
    first_id := spending_private.promote_discord_slash_expense(
        '11', '21', '31', event_time, 12.34, category_a);
    replay_id := spending_private.promote_discord_slash_expense(
        '11', '21', '31', event_time, 12.34, category_a);
    IF first_id IS NULL OR replay_id IS DISTINCT FROM first_id THEN
        RAISE EXCEPTION 'Matching replay must return the original expense ID';
    END IF;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '12', '21', '31', event_time, 12.34, category_b);
        RAISE EXCEPTION 'Cross-owner duplicate was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '11', '21', '32', event_time, 12.34, category_b);
        RAISE EXCEPTION 'Foreign category was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '11', '21', '32', event_time, 12.34, NULL);
        RAISE EXCEPTION 'Missing category was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '11', '21', '32', event_time, 12.34, '00000000-0000-4000-8000-000000000099');
        RAISE EXCEPTION 'Unknown category was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '11', '21', '31', event_time, 23.45, category_a);
        RAISE EXCEPTION 'Conflicting replay was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '13', '21', '32', event_time, 12.34, category_a);
        RAISE EXCEPTION 'Unlinked actor was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;

    IF has_table_privilege(current_user, 'public.transactions', 'SELECT')
        OR has_any_column_privilege(current_user, 'public.transactions', 'INSERT,UPDATE')
        OR has_table_privilege(current_user, 'public.transactions', 'DELETE')
        OR has_any_column_privilege(current_user, 'public.users', 'SELECT,INSERT,UPDATE')
        OR has_any_column_privilege(current_user, 'public.categories', 'SELECT,INSERT,UPDATE') THEN
        RAISE EXCEPTION 'Writer role has direct table access';
    END IF;
END;
$writer$;

RESET ROLE;

DO $provenance$
DECLARE
    owner_a constant uuid := '00000000-0000-4000-8000-000000000001';
    event_time constant timestamptz := '2026-01-15 17:00:00+00';
BEGIN
    IF (SELECT count(*) FROM public.transactions
        WHERE discord_application_id = '21' AND discord_interaction_id IN ('31', '32')) <> 1
        OR NOT EXISTS (
            SELECT 1 FROM public.transactions
            WHERE user_id = owner_a AND category_id = owner_a
              AND source = 'discord_slash'
              AND discord_application_id = '21' AND discord_interaction_id = '31'
              AND discord_message_id IS NULL AND mongo_source_id IS NULL
              AND amount = 12.34 AND currency = 'THB' AND transaction_type = 'expense'
              AND processing_status = 'processed' AND verification_status = 'verified'
              AND occurred_at = event_time AND bangkok_date = DATE '2026-01-16'
        ) OR NOT EXISTS (
            SELECT 1 FROM public.report_rebuild_state
            WHERE user_id = owner_a AND report_date = DATE '2026-01-16'
              AND built_revision < revision
        ) THEN
        RAISE EXCEPTION 'Unexpected slash transaction or report rebuild state';
    END IF;

    INSERT INTO public.transactions (
        user_id, occurred_at, amount, currency, transaction_type, source, mongo_source_id,
        discord_message_id, discord_attachment_id, source_image_sha256
    ) VALUES
        (owner_a, event_time, 1, 'THB', 'expense', 'receipt', repeat('0', 24), '41', '51', repeat('a', 64)),
        (owner_a, event_time, 1, 'THB', 'expense', 'manual_text', repeat('0', 24), '42', NULL, NULL);

    BEGIN
        UPDATE public.transactions SET discord_message_id = NULL
        WHERE user_id = owner_a AND discord_message_id = '41';
        RAISE EXCEPTION 'Receipt without message provenance was accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;

    BEGIN
        UPDATE public.transactions SET mongo_source_id = NULL
        WHERE user_id = owner_a AND discord_message_id = '42';
        RAISE EXCEPTION 'Manual entry without MongoDB provenance was accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;

    BEGIN
        UPDATE public.transactions SET discord_attachment_id = NULL
        WHERE user_id = owner_a AND discord_message_id = '41';
        RAISE EXCEPTION 'Receipt without attachment provenance was accepted';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
END;
$provenance$;

SET LOCAL ROLE authenticated;

DO $isolation$
DECLARE
    owner_a constant uuid := '00000000-0000-4000-8000-000000000001';
    owner_b constant uuid := '00000000-0000-4000-8000-000000000002';
    test_owner uuid;
BEGIN
    FOREACH test_owner IN ARRAY ARRAY[owner_a, owner_b] LOOP
        PERFORM set_config('request.jwt.claim.sub', test_owner::text, true);
        PERFORM set_config('request.jwt.claims',
            jsonb_build_object('sub', test_owner, 'role', 'authenticated')::text, true);

        IF auth.uid() IS DISTINCT FROM test_owner
            OR (SELECT count(*) FROM public.transactions
                WHERE discord_application_id = '21' AND discord_interaction_id = '31')
                <> (CASE WHEN test_owner = owner_a THEN 1 ELSE 0 END)
            OR (SELECT count(*) FROM public.categories WHERE user_id IN (owner_a, owner_b)) <> 1
            OR EXISTS (SELECT 1 FROM public.categories
                       WHERE user_id IN (owner_a, owner_b) AND user_id <> test_owner) THEN
            RAISE EXCEPTION 'Unexpected dashboard visibility';
        END IF;
    END LOOP;

    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '11', '21', '32', '2026-01-15 17:00:00+00', 12.34, owner_a);
        RAISE EXCEPTION 'Dashboard user could invoke the writer';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
END;
$isolation$;

ROLLBACK;
