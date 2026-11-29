-- Isolated rehearsal only. Requires migrations 01 through 04.
BEGIN;
INSERT INTO auth.users (id, email)
VALUES ('00000000-0000-4000-8000-000000000011', 'production-replay@example.invalid');
INSERT INTO public.users (id, discord_user_id)
VALUES ('00000000-0000-4000-8000-000000000011', '11');
INSERT INTO public.categories (user_id, id, name)
VALUES ('00000000-0000-4000-8000-000000000011', '00000000-0000-4000-8000-000000000012', 'Food');
GRANT spending_discord_expense_writer TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
SET LOCAL ROLE spending_discord_expense_writer;

DO $test$
DECLARE
    saved uuid;
    replayed uuid;
BEGIN
    IF has_function_privilege(current_user,
        'spending_private.promote_discord_slash_expense(text,text,text,timestamptz,numeric,uuid)', 'EXECUTE')
    THEN
        RAISE EXCEPTION 'Writer may bypass replay protection';
    END IF;

    saved := spending_private.promote_production_discord_expense(
        '11','21','31', now(), 1.25, '00000000-0000-4000-8000-000000000012',
        '00000000-0000-4000-8000-000000000011', repeat('a',64));
    replayed := spending_private.promote_production_discord_expense(
        '11','21','31', now(), 1.25, '00000000-0000-4000-8000-000000000012',
        '00000000-0000-4000-8000-000000000011', repeat('a',64));
    IF saved IS NULL OR saved IS DISTINCT FROM replayed THEN
        RAISE EXCEPTION 'Replay must return the original transaction';
    END IF;
    BEGIN
        PERFORM spending_private.promote_production_discord_expense(
            '11','21','31', now(), 1.25, '00000000-0000-4000-8000-000000000012',
            '00000000-0000-4000-8000-000000000011', repeat('b',64));
        RAISE EXCEPTION 'Conflicting digest was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;
    BEGIN
        PERFORM spending_private.promote_production_discord_expense(
            '11','21','32', now(), 1.25, '00000000-0000-4000-8000-000000000012',
            '00000000-0000-4000-8000-000000000099', repeat('a',64));
        RAISE EXCEPTION 'Different owner was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL;
    END;
END;
$test$;

RESET ROLE;
DO $check$
BEGIN
    IF (SELECT count(*) FROM public.transactions WHERE discord_application_id = '21') <> 1
    THEN RAISE EXCEPTION 'Expected one structured event'; END IF;
END;
$check$;
DELETE FROM public.transactions WHERE discord_application_id = '21';

SET LOCAL ROLE spending_discord_expense_writer;
SELECT spending_private.promote_production_discord_expense(
    '11','21','31', now(), 1.25, '00000000-0000-4000-8000-000000000012',
    '00000000-0000-4000-8000-000000000011', repeat('a',64));
RESET ROLE;

DO $check$
BEGIN
    IF EXISTS (SELECT FROM public.transactions WHERE discord_application_id = '21')
    THEN RAISE EXCEPTION 'Deleted transaction was recreated'; END IF;
END;
$check$;
ROLLBACK;
