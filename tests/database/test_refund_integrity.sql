-- Dedicated development/test database only. See tests/database/README.md.
-- Run the entire batch as postgres. Every fixture is rolled back.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $refund_integrity$
DECLARE
    owner_a constant uuid := gen_random_uuid();
    owner_b constant uuid := gen_random_uuid();
    expense_a constant uuid := gen_random_uuid();
    expense_b constant uuid := gen_random_uuid();
    income_a constant uuid := gen_random_uuid();
    partial_refund constant uuid := gen_random_uuid();
    balance_refund constant uuid := gen_random_uuid();
    excess_refund constant uuid := gen_random_uuid();
    replacement_refund constant uuid := gen_random_uuid();
    fixture_time constant timestamptz := TIMESTAMPTZ '2026-01-15 12:00:00+07';
    test_case record;
    observed_state text;
    observed_error text;
    observed_status text;
    observed_total numeric;
    affected_rows bigint;
BEGIN
    IF current_user <> 'postgres' THEN
        RAISE EXCEPTION 'FAIL: run this test as postgres';
    END IF;

    INSERT INTO auth.users (id, email)
    VALUES (owner_a, 'refund-a-' || owner_a::text || '@example.invalid'),
           (owner_b, 'refund-b-' || owner_b::text || '@example.invalid');
    INSERT INTO public.users (id) VALUES (owner_a), (owner_b);
    INSERT INTO public.categories (user_id, id, name)
    VALUES (owner_a, owner_a, 'Synthetic refund test'),
           (owner_b, owner_b, 'Synthetic refund test');

    INSERT INTO public.transactions (
        user_id, id, occurred_at, amount, currency, transaction_type, category_id,
        source, mongo_source_id, discord_message_id, processing_status, verification_status
    )
    VALUES
        (owner_a, expense_a, fixture_time, 100, 'THB', 'expense', owner_a,
         'manual_text', repeat('0', 24), '0', 'processed', 'verified'),
        (owner_b, expense_b, fixture_time, 100, 'THB', 'expense', owner_b,
         'manual_text', repeat('0', 24), '0', 'processed', 'verified'),
        (owner_a, income_a, fixture_time, 100, 'THB', 'income', NULL,
         'manual_text', repeat('0', 24), '1', 'processed', 'verified');

    -- Constraint failures roll back only the tested operation in the exception block.
    -- Invalid links use pending refunds so the foreign key is tested independently
    -- of the verified-only counter trigger.
    FOR test_case IN
        SELECT * FROM (VALUES
            (1, 'valid partial refund', 'insert', partial_refund, expense_a,
             25.25, 'THB', 'verified', NULL, 25.25, 'verified'),
            (2, 'pending refund contributes zero', 'insert', balance_refund, expense_a,
             74.75, 'THB', 'pending', NULL, 25.25, 'pending'),
            (3, 'multiple verified refunds reach the exact expense amount', 'status',
             balance_refund, NULL, NULL, NULL, 'verified', NULL, 100, 'verified'),
            (4, 'excess candidate stays pending', 'insert', excess_refund, expense_a,
             0.01, 'THB', 'pending', NULL, 100, 'pending'),
            (5, 'approval above the expense amount is rejected', 'status',
             excess_refund, NULL, NULL, NULL, 'verified', '23514', 100, 'pending'),
            (6, 'verified refund amount increase above the cap is rejected', 'amount',
             partial_refund, NULL, 25.26, NULL, NULL, '23514', 100, 'verified'),
            (7, 'cross-owner target is rejected', 'insert', gen_random_uuid(), expense_b,
             1, 'THB', 'pending', '23503', 100, NULL),
            (8, 'non-expense target is rejected', 'insert', gen_random_uuid(), income_a,
             1, 'THB', 'pending', '23503', 100, NULL),
            (9, 'currency mismatch is rejected', 'insert', gen_random_uuid(), expense_a,
             1, 'USD', 'pending', '23503', 100, NULL),
            (10, 'expense amount cannot be lowered below verified refunds', 'amount',
             expense_a, NULL, 99.99, NULL, NULL, '23514', 100, 'verified'),
            (11, 'linked expense currency cannot change', 'currency',
             expense_a, NULL, NULL, 'USD', NULL, '23503', 100, 'verified'),
            (12, 'linked expense cannot become unverified', 'status',
             expense_a, NULL, NULL, NULL, 'pending', '23503', 100, 'verified'),
            (13, 'linked expense cannot change type', 'type',
             expense_a, NULL, NULL, NULL, NULL, '23514', 100, 'verified'),
            (14, 'reversal releases the verified refund amount', 'status',
             partial_refund, NULL, NULL, NULL, 'reversed', NULL, 74.75, 'reversed'),
            (15, 'released capacity can be reused', 'insert', replacement_refund, expense_a,
             25.25, 'THB', 'verified', NULL, 100, 'verified')
        ) AS cases(step, label, operation, row_id, target_id, amount, currency,
                   requested_status, expected_state, expected_total, expected_status)
        ORDER BY step
    LOOP
        observed_state := NULL;
        observed_error := NULL;
        BEGIN
            CASE test_case.operation
                WHEN 'insert' THEN
                    INSERT INTO public.transactions (
                        user_id, id, occurred_at, amount, currency, transaction_type,
                        source, mongo_source_id, discord_message_id, processing_status,
                        verification_status, refunded_transaction_id
                    )
                    VALUES (
                        owner_a, test_case.row_id, fixture_time, test_case.amount,
                        test_case.currency, 'refund', 'manual_text', repeat('0', 24),
                        (test_case.step + 10)::text, 'processed',
                        test_case.requested_status, test_case.target_id
                    );
                WHEN 'status' THEN
                    UPDATE public.transactions SET verification_status = test_case.requested_status
                    WHERE user_id = owner_a AND id = test_case.row_id;
                WHEN 'amount' THEN
                    UPDATE public.transactions SET amount = test_case.amount
                    WHERE user_id = owner_a AND id = test_case.row_id;
                WHEN 'currency' THEN
                    UPDATE public.transactions SET currency = test_case.currency
                    WHERE user_id = owner_a AND id = test_case.row_id;
                WHEN 'type' THEN
                    UPDATE public.transactions SET transaction_type = 'income'
                    WHERE user_id = owner_a AND id = test_case.row_id;
            END CASE;
            GET DIAGNOSTICS affected_rows = ROW_COUNT;
            IF affected_rows <> 1 THEN
                RAISE EXCEPTION 'FAIL: % affected % rows; expected one',
                    test_case.label, affected_rows;
            END IF;
        EXCEPTION
            WHEN check_violation OR foreign_key_violation THEN
                GET STACKED DIAGNOSTICS
                    observed_state = RETURNED_SQLSTATE,
                    observed_error = MESSAGE_TEXT;
        END;

        IF observed_state IS DISTINCT FROM test_case.expected_state THEN
            RAISE EXCEPTION 'FAIL: % expected %, got % (%)', test_case.label,
                coalesce(test_case.expected_state, 'success'),
                coalesce(observed_state, 'success'), coalesce(observed_error, 'no error');
        END IF;

        SELECT verification_status INTO observed_status FROM public.transactions
        WHERE user_id = owner_a AND id = test_case.row_id;
        IF observed_status IS DISTINCT FROM test_case.expected_status THEN
            RAISE EXCEPTION 'FAIL: % expected row status %, got %',
                test_case.label, test_case.expected_status, observed_status;
        END IF;

        SELECT verified_refund_total INTO STRICT observed_total FROM public.transactions
        WHERE user_id = owner_a AND id = expense_a;
        IF observed_total IS DISTINCT FROM test_case.expected_total THEN
            RAISE EXCEPTION 'FAIL: % expected refund counter %, got %',
                test_case.label, test_case.expected_total, observed_total;
        END IF;

        -- Independently recompute each fixture row's counter from its verified children.
        IF EXISTS (
            SELECT 1
            FROM public.transactions AS parent
            WHERE parent.user_id IN (owner_a, owner_b)
              AND parent.verified_refund_total IS DISTINCT FROM (
                  SELECT coalesce(sum(child.amount), 0)
                  FROM public.transactions AS child
                  WHERE child.user_id = parent.user_id
                    AND child.refunded_transaction_id = parent.id
                    AND child.transaction_type = 'refund'
                    AND child.verification_status = 'verified'
              )
        ) THEN
            RAISE EXCEPTION 'FAIL: % left a counter inconsistent with verified refund rows',
                test_case.label;
        END IF;

        RAISE NOTICE 'PASS: % (refund counter %)', test_case.label, observed_total;
    END LOOP;

    RAISE NOTICE 'PASS: all refund integrity assertions';
END;
$refund_integrity$;

ROLLBACK;
