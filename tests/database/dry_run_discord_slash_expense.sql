-- TEST ONLY: ai-spending-behavior-test. Run the entire file in one SQL Editor action.
-- Read docs/supabase_test_dry_run.md first. Never run migration 03 itself for this rehearsal.
-- After checking the TEST project reference in the Dashboard, replace the confirmation
-- token inside $preflight$ with ai-spending-behavior-test. SQL cannot verify that label.
-- The migration and integration test bodies below share one transaction and one rollback.
BEGIN ISOLATION LEVEL READ COMMITTED;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '60s';

DO $preflight$
BEGIN
    IF 'REPLACE_AFTER_VERIFYING_TEST_PROJECT' <> 'ai-spending-behavior-test' THEN
        RAISE EXCEPTION 'Verify the TEST project in the Dashboard and replace the confirmation token';
    END IF;

    IF current_user <> 'postgres' OR session_user <> 'postgres'
        OR current_setting('server_version_num')::integer < 160000
        OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND rolcreaterole) THEN
        RAISE EXCEPTION 'Expected PostgreSQL 16+ and a postgres session with CREATEROLE';
    END IF;
END;
$preflight$;

-- Check baseline and fixture availability before changing anything.
DO $clean$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname IN ('spending_discord_expense_writer', 'spending_discord_expense_owner')
    ) OR pg_catalog.to_regprocedure(
        'spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)'
    ) IS NOT NULL
    OR pg_catalog.to_regclass('public.transactions_discord_slash_event_idx') IS NOT NULL
    OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_policies
        WHERE schemaname = 'public' AND policyname IN (
            'discord_expense_owner_read_link', 'discord_expense_owner_lock_link',
            'discord_expense_owner_read_category', 'discord_expense_owner_read_slash',
            'discord_expense_owner_insert_slash'
        )
    ) OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_attribute
        WHERE attrelid = 'public.transactions'::regclass AND NOT attisdropped
          AND attname IN ('discord_application_id', 'discord_interaction_id')
    ) OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.transactions'::regclass
          AND conname = 'transactions_source_provenance_check'
    ) OR (SELECT count(*) FROM pg_catalog.pg_attribute
        WHERE attrelid = 'public.transactions'::regclass AND NOT attisdropped AND attnotnull
          AND attname IN ('discord_message_id', 'mongo_source_id')) <> 2
    OR NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.transactions'::regclass AND conname = 'transactions_source_check'
          AND pg_catalog.strpos(pg_catalog.pg_get_constraintdef(oid), 'discord_slash') = 0
    ) THEN
        RAISE EXCEPTION 'Expected baseline state with no migration 03 objects or roles';
    END IF;

    IF EXISTS (
        SELECT 1 FROM auth.users WHERE id IN (
            '00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000002'
        ) OR email IN ('slash-a@example.invalid', 'slash-b@example.invalid')
    ) OR EXISTS (
        SELECT 1 FROM public.users WHERE discord_user_id IN ('11', '12', '13')
    ) THEN
        RAISE EXCEPTION 'Expected synthetic fixture identities and links to be absent';
    END IF;
END;
$clean$;

-- Migration 03 body. Its transaction boundaries were removed.
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.transactions
    DROP CONSTRAINT transactions_source_check,
    ALTER COLUMN discord_message_id DROP NOT NULL,
    ALTER COLUMN mongo_source_id DROP NOT NULL,
    ADD COLUMN discord_application_id text,
    ADD COLUMN discord_interaction_id text,
    ADD CONSTRAINT transactions_source_check
        CHECK (source IN ('receipt', 'manual_text', 'discord_slash')),
    ADD CONSTRAINT transactions_source_provenance_check CHECK (
        CASE WHEN source = 'discord_slash' THEN
            discord_application_id IS NOT NULL
            AND discord_interaction_id IS NOT NULL
            AND discord_application_id ~ '^[1-9][0-9]{0,19}$'
            AND discord_interaction_id ~ '^[1-9][0-9]{0,19}$'
            AND (length(discord_application_id) < 20
                 OR discord_application_id COLLATE pg_catalog."C" <= '18446744073709551615')
            AND (length(discord_interaction_id) < 20
                 OR discord_interaction_id COLLATE pg_catalog."C" <= '18446744073709551615')
            AND discord_message_id IS NULL
            AND source_item_index = 0
            AND transaction_type = 'expense'
            AND currency = 'THB'
        ELSE
            discord_application_id IS NULL
            AND discord_interaction_id IS NULL
            AND discord_message_id IS NOT NULL
            AND mongo_source_id IS NOT NULL
        END
    );

-- The key omits user_id so relinking or a different actor cannot create a
-- second row for an already promoted interaction.
CREATE UNIQUE INDEX transactions_discord_slash_event_idx
    ON public.transactions (discord_application_id, discord_interaction_id)
    WHERE source = 'discord_slash';

CREATE ROLE spending_discord_expense_writer NOLOGIN NOINHERIT;
CREATE ROLE spending_discord_expense_owner NOLOGIN NOINHERIT;

GRANT USAGE, CREATE ON SCHEMA spending_private TO spending_discord_expense_owner;
GRANT USAGE ON SCHEMA spending_private TO spending_discord_expense_writer;
GRANT USAGE ON SCHEMA public TO spending_discord_expense_owner;
GRANT SELECT (id, discord_user_id), UPDATE (discord_user_id)
    ON public.users TO spending_discord_expense_owner;
GRANT SELECT (user_id, id) ON public.categories TO spending_discord_expense_owner;
GRANT SELECT (id, user_id, source, discord_application_id, discord_interaction_id,
    occurred_at, amount, category_id)
    ON public.transactions TO spending_discord_expense_owner;
GRANT INSERT (user_id, discord_application_id, discord_interaction_id, occurred_at,
    amount, currency, category_id, transaction_type, source,
    processing_status, verification_status)
    ON public.transactions TO spending_discord_expense_owner;

CREATE POLICY discord_expense_owner_read_link ON public.users
    FOR SELECT TO spending_discord_expense_owner USING (discord_user_id IS NOT NULL);
-- FOR SHARE requires UPDATE permission and policy visibility. The policy
-- permits locking linked profiles and rejects any actual profile update.
CREATE POLICY discord_expense_owner_lock_link ON public.users
    FOR UPDATE TO spending_discord_expense_owner
    USING (discord_user_id IS NOT NULL) WITH CHECK (false);
CREATE POLICY discord_expense_owner_read_category ON public.categories
    FOR SELECT TO spending_discord_expense_owner USING (true);
CREATE POLICY discord_expense_owner_read_slash ON public.transactions
    FOR SELECT TO spending_discord_expense_owner USING (source = 'discord_slash');
CREATE POLICY discord_expense_owner_insert_slash ON public.transactions
    FOR INSERT TO spending_discord_expense_owner WITH CHECK (
        source = 'discord_slash' AND processing_status = 'processed'
        AND verification_status = 'verified'
    );

-- PostgreSQL 16+. Remove the migration administrator's temporary SET grant
-- once the function has been created under its restricted owner.
GRANT spending_discord_expense_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
SET LOCAL ROLE spending_discord_expense_owner;

CREATE FUNCTION spending_private.promote_discord_slash_expense(
    actor_discord_id text,
    application_id text,
    interaction_id text,
    event_time timestamptz,
    expense_amount numeric,
    expense_category_id uuid
) RETURNS uuid
LANGUAGE plpgsql
VOLATILE
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $function$
DECLARE
    owner_uuid uuid;
    saved_id uuid;
BEGIN
    IF actor_discord_id IS NULL
        OR actor_discord_id !~ '^[1-9][0-9]{0,19}$'
        OR (length(actor_discord_id) = 20
            AND actor_discord_id COLLATE pg_catalog."C" > '18446744073709551615')
        OR application_id IS NULL OR application_id !~ '^[1-9][0-9]{0,19}$'
        OR (length(application_id) = 20
            AND application_id COLLATE pg_catalog."C" > '18446744073709551615')
        OR interaction_id IS NULL OR interaction_id !~ '^[1-9][0-9]{0,19}$'
        OR (length(interaction_id) = 20
            AND interaction_id COLLATE pg_catalog."C" > '18446744073709551615')
        OR event_time IS NULL OR NOT pg_catalog.isfinite(event_time)
        OR expense_amount IS NULL OR expense_amount <= 0
        OR expense_amount > 999999999.99
        OR expense_amount <> pg_catalog.trunc(expense_amount, 2)
        OR expense_category_id IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid slash expense.';
    END IF;

    -- The trusted gateway adapter supplies the actor. No owner UUID is accepted.
    -- Keep the mapping stable until the caller's transaction finishes.
    SELECT profile.id INTO owner_uuid
    FROM public.users AS profile
    WHERE profile.discord_user_id = actor_discord_id
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid slash expense.';
    END IF;

    PERFORM 1 FROM public.categories AS category
    WHERE category.user_id = owner_uuid AND category.id = expense_category_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid slash expense.';
    END IF;

    -- The composite foreign key also covers category deletion after lookup.
    INSERT INTO public.transactions (
        user_id, discord_application_id, discord_interaction_id, occurred_at,
        amount, currency, category_id, transaction_type, source,
        processing_status, verification_status
    ) VALUES (
        owner_uuid, application_id, interaction_id, event_time,
        expense_amount, 'THB', expense_category_id, 'expense', 'discord_slash',
        'processed', 'verified'
    )
    ON CONFLICT (discord_application_id, discord_interaction_id)
        WHERE source = 'discord_slash' DO NOTHING
    RETURNING id INTO saved_id;

    IF FOUND THEN
        RETURN saved_id;
    END IF;

    -- A separate statement can see the winner after waiting on the unique
    -- index at READ COMMITTED. Never reveal a different owner's transaction.
    SELECT saved.id INTO saved_id
    FROM public.transactions AS saved
    WHERE saved.source = 'discord_slash'
      AND saved.discord_application_id = application_id
      AND saved.discord_interaction_id = interaction_id
      AND saved.user_id = owner_uuid
      AND saved.occurred_at = event_time
      AND saved.amount = expense_amount
      AND saved.category_id = expense_category_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid slash expense.';
    END IF;

    RETURN saved_id;
END;
$function$;

REVOKE ALL ON FUNCTION spending_private.promote_discord_slash_expense(
    text, text, text, timestamptz, numeric, uuid
) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION spending_private.promote_discord_slash_expense(
    text, text, text, timestamptz, numeric, uuid
) TO spending_discord_expense_writer;

RESET ROLE;
REVOKE spending_discord_expense_owner FROM CURRENT_USER;
REVOKE CREATE ON SCHEMA spending_private FROM spending_discord_expense_owner;

-- Single-session integration test body. Its transaction boundaries were removed.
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

RESET ROLE;
DO $passed$
BEGIN
    RAISE NOTICE 'PASS: migration 03 and single-session synthetic assertions passed; rolling back';
END;
$passed$;

ROLLBACK;

-- Read-only post-rollback check.
DO $clean$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname IN ('spending_discord_expense_writer', 'spending_discord_expense_owner')
    ) OR pg_catalog.to_regprocedure(
        'spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)'
    ) IS NOT NULL
    OR pg_catalog.to_regclass('public.transactions_discord_slash_event_idx') IS NOT NULL
    OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_policies
        WHERE schemaname = 'public' AND policyname IN (
            'discord_expense_owner_read_link', 'discord_expense_owner_lock_link',
            'discord_expense_owner_read_category', 'discord_expense_owner_read_slash',
            'discord_expense_owner_insert_slash'
        )
    ) OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_attribute
        WHERE attrelid = 'public.transactions'::regclass AND NOT attisdropped
          AND attname IN ('discord_application_id', 'discord_interaction_id')
    ) OR EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.transactions'::regclass
          AND conname = 'transactions_source_provenance_check'
    ) OR (SELECT count(*) FROM pg_catalog.pg_attribute
        WHERE attrelid = 'public.transactions'::regclass AND NOT attisdropped AND attnotnull
          AND attname IN ('discord_message_id', 'mongo_source_id')) <> 2
    OR NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.transactions'::regclass AND conname = 'transactions_source_check'
          AND pg_catalog.strpos(pg_catalog.pg_get_constraintdef(oid), 'discord_slash') = 0
    ) THEN
        RAISE EXCEPTION 'Expected baseline state with no migration 03 objects or roles';
    END IF;

    IF EXISTS (
        SELECT 1 FROM auth.users WHERE id IN (
            '00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000002'
        ) OR email IN ('slash-a@example.invalid', 'slash-b@example.invalid')
    ) OR EXISTS (
        SELECT 1 FROM public.users WHERE discord_user_id IN ('11', '12', '13')
    ) THEN
        RAISE EXCEPTION 'Expected synthetic fixture identities and links to be absent';
    END IF;
END;
$clean$;

SELECT 'PASS: baseline and fixture absence verified after rollback' AS dry_run_cleanup;
