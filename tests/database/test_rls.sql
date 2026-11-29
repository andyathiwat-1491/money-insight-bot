-- Dedicated development/test database only. Check tests/database/README.md first.
-- Run the entire file as postgres in the Supabase SQL Editor.
-- Fixture inserts, role switches, and claims are scoped to this transaction.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
SET LOCAL row_security = on;

DO $fixtures$
DECLARE
    user_a uuid := gen_random_uuid();
    user_b uuid := gen_random_uuid();
    report_day constant date := DATE '2026-01-15';
    event_time constant timestamptz := TIMESTAMPTZ '2026-01-15 12:00:00+07';
BEGIN
    IF current_user <> 'postgres' THEN
        RAISE EXCEPTION 'Run the complete test as postgres';
    END IF;

    PERFORM set_config('spending_rls_test.user_a', user_a::text, true);
    PERFORM set_config('spending_rls_test.user_b', user_b::text, true);

    -- Minimal Auth fixtures for foreign keys and simulated claims only.
    INSERT INTO auth.users (id, email)
    VALUES
        (user_a, 'rls-a-' || user_a::text || '@example.invalid'),
        (user_b, 'rls-b-' || user_b::text || '@example.invalid');

    INSERT INTO public.users (id) VALUES (user_a), (user_b);

    -- Reuse each synthetic owner UUID as its category and transaction UUID.
    INSERT INTO public.categories (user_id, id, name)
    VALUES (user_a, user_a, 'RLS fixture'), (user_b, user_b, 'RLS fixture');

    INSERT INTO public.transactions (
        user_id, id, occurred_at, amount, currency, transaction_type,
        category_id, source, mongo_source_id, discord_message_id,
        processing_status, verification_status
    )
    SELECT owner_id, owner_id, event_time, 1, 'THB', 'expense',
           owner_id, 'manual_text', repeat('0', 24), '0', 'processed', 'verified'
    FROM unnest(ARRAY[user_a, user_b]) AS fixture(owner_id);

    INSERT INTO public.daily_summaries (
        user_id, report_date, currency, expense_total, income_total,
        refund_total, calculated_through
    )
    SELECT owner_id, report_day, 'THB', 1, 0, 0, event_time
    FROM unnest(ARRAY[user_a, user_b]) AS fixture(owner_id);

    INSERT INTO public.spending_insights (
        user_id, report_date, evidence_currency, suggestion, evidence
    )
    SELECT owner_id, report_day, 'THB', 'Synthetic suggestion', 'Synthetic evidence'
    FROM unnest(ARRAY[user_a, user_b]) AS fixture(owner_id);

    IF (SELECT count(*) FROM public.report_rebuild_state
        WHERE user_id IN (user_a, user_b) AND report_date = report_day) <> 2 THEN
        RAISE EXCEPTION 'Expected one rebuild-state fixture per synthetic owner';
    END IF;
END;
$fixtures$;

SET LOCAL ROLE authenticated;

DO $authenticated$
DECLARE
    user_a constant uuid := current_setting('spending_rls_test.user_a')::uuid;
    user_b constant uuid := current_setting('spending_rls_test.user_b')::uuid;
    test_user uuid;
    other_user uuid;
    fixture_table record;
    own_count bigint;
    other_count bigint;
    probe record;
BEGIN
    IF current_user <> 'authenticated' THEN
        RAISE EXCEPTION 'Authenticated tests ran as %', current_user;
    END IF;

    FOREACH test_user IN ARRAY ARRAY[user_a, user_b] LOOP
        other_user := CASE WHEN test_user = user_a THEN user_b ELSE user_a END;
        PERFORM set_config('request.jwt.claim.sub', test_user::text, true);
        PERFORM set_config('request.jwt.claims',
            jsonb_build_object('sub', test_user, 'role', 'authenticated')::text, true);

        IF auth.uid() IS DISTINCT FROM test_user THEN
            RAISE EXCEPTION 'auth.uid() did not resolve to the synthetic owner';
        END IF;

        FOR fixture_table IN
            SELECT * FROM (VALUES
                ('users', 'id'),
                ('categories', 'user_id'),
                ('transactions', 'user_id'),
                ('daily_summaries', 'user_id'),
                ('spending_insights', 'user_id')
            ) AS targets(table_name, owner_column)
        LOOP
            EXECUTE format(
                'SELECT count(*) FILTER (WHERE %1$I = $1),
                        count(*) FILTER (WHERE %1$I = $2)
                 FROM public.%2$I WHERE %1$I IN ($1, $2)',
                fixture_table.owner_column, fixture_table.table_name
            ) INTO own_count, other_count USING test_user, other_user;

            IF own_count <> 1 OR other_count <> 0 THEN
                RAISE EXCEPTION 'public.% visibility: expected own=1, other=0; got own=%, other=%',
                    fixture_table.table_name, own_count, other_count;
            END IF;
        END LOOP;

        FOR probe IN
            SELECT * FROM (VALUES
                ('INSERT transaction', $sql$
                    INSERT INTO public.transactions (
                        user_id, occurred_at, amount, currency, transaction_type,
                        source, mongo_source_id, discord_message_id
                    ) VALUES (
                        $1, TIMESTAMPTZ '2026-01-15 13:00:00+07', 2, 'THB', 'income',
                        'manual_text', repeat('0', 24), '1'
                    )
                $sql$),
                ('UPDATE transaction', $sql$
                    UPDATE public.transactions SET transaction_reference = 'synthetic update'
                    WHERE user_id = $1 AND id = $1
                $sql$),
                ('DELETE transaction', $sql$
                    DELETE FROM public.transactions WHERE user_id = $1 AND id = $1
                $sql$),
                ('SELECT rebuild state', $sql$
                    SELECT revision FROM public.report_rebuild_state WHERE user_id = $1
                $sql$),
                ('INSERT rebuild state', $sql$
                    INSERT INTO public.report_rebuild_state (user_id, report_date)
                    VALUES ($1, DATE '2026-01-16')
                $sql$),
                ('UPDATE rebuild state', $sql$
                    UPDATE public.report_rebuild_state SET built_revision = 1
                    WHERE user_id = $1 AND report_date = DATE '2026-01-15'
                $sql$),
                ('DELETE rebuild state', $sql$
                    DELETE FROM public.report_rebuild_state
                    WHERE user_id = $1 AND report_date = DATE '2026-01-15'
                $sql$)
            ) AS probes(label, sql_text)
        LOOP
            BEGIN
                EXECUTE probe.sql_text USING test_user;
                RAISE EXCEPTION 'Authenticated % unexpectedly succeeded', probe.label;
            EXCEPTION
                WHEN insufficient_privilege THEN
                    NULL; -- Expected SQLSTATE 42501.
            END;
        END LOOP;
    END LOOP;
END;
$authenticated$;

RESET ROLE;
SET LOCAL ROLE anon;
SET LOCAL request.jwt.claim.sub = '';
SET LOCAL request.jwt.claims = '{"role":"anon"}';

DO $anonymous$
DECLARE
    user_a constant uuid := current_setting('spending_rls_test.user_a')::uuid;
    user_b constant uuid := current_setting('spending_rls_test.user_b')::uuid;
    fixture_table record;
BEGIN
    IF current_user <> 'anon' OR auth.uid() IS NOT NULL THEN
        RAISE EXCEPTION 'Expected the anon role with no authenticated identity';
    END IF;

    FOR fixture_table IN
        SELECT * FROM (VALUES
            ('users', 'id'),
            ('categories', 'user_id'),
            ('transactions', 'user_id'),
            ('daily_summaries', 'user_id'),
            ('spending_insights', 'user_id'),
            ('report_rebuild_state', 'user_id')
        ) AS targets(table_name, owner_column)
    LOOP
        BEGIN
            EXECUTE format('SELECT 1 FROM public.%I WHERE %I IN ($1, $2)',
                fixture_table.table_name, fixture_table.owner_column)
                USING user_a, user_b;
            RAISE EXCEPTION 'Anonymous SELECT on public.% unexpectedly succeeded',
                fixture_table.table_name;
        EXCEPTION
            WHEN insufficient_privilege THEN
                NULL; -- Expected SQLSTATE 42501.
        END;
    END LOOP;

    RAISE NOTICE 'PASS: all Supabase RLS integration assertions';
END;
$anonymous$;

ROLLBACK;
