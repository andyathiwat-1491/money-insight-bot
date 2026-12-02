-- Keep the existing writer signature and ACL. For older booking dates, check
-- the Discord interaction timestamp instead of treating the booked date as its age.
BEGIN;
SET LOCAL lock_timeout = '5s';

GRANT spending_discord_expense_owner TO CURRENT_USER
    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE GRANTED BY CURRENT_USER;
GRANT CREATE ON SCHEMA spending_private TO spending_discord_expense_owner;
SET LOCAL ROLE spending_discord_expense_owner;

DO $migration$
DECLARE
    target regprocedure := 'spending_private.promote_production_discord_expense(text,text,text,timestamptz,numeric,uuid,uuid,text)'::regprocedure;
    definition text := replace(pg_get_functiondef(target), chr(13), '');
    old_guard constant text := $old$    IF event_time IS NULL OR event_time < clock_timestamp() - interval '7 days'
        OR event_time > clock_timestamp() + interval '2 minutes' THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Expired Discord event.';
    END IF;$old$;
    new_guard constant text := $new$    IF event_time IS NULL OR NOT isfinite(event_time)
        OR event_time > clock_timestamp() + interval '2 minutes' THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid expense booking time.';
    END IF;

    IF event_time < clock_timestamp() - interval '7 days' THEN
        IF $3 IS NULL OR $3 !~ '^[1-9][0-9]{0,19}$' THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid Discord interaction.';
        END IF;
        IF $3::numeric >= power(2::numeric, 64) THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid Discord interaction.';
        END IF;
        DECLARE
            submitted_at timestamptz := to_timestamp((floor($3::numeric / 4194304) + 1420070400000) / 1000);
        BEGIN
            IF submitted_at < clock_timestamp() - interval '7 days'
                OR submitted_at > clock_timestamp() + interval '2 minutes' THEN
                RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Expired Discord interaction for booked expense.';
            END IF;
        END;
    END IF;$new$;
BEGIN
    IF strpos(definition, 'Expired Discord interaction for booked expense.') > 0 THEN
        RETURN;
    END IF;
    IF strpos(definition, replace(old_guard, chr(13), '')) = 0 THEN
        RAISE EXCEPTION 'Unexpected installed Discord expense function definition';
    END IF;
    EXECUTE replace(definition, replace(old_guard, chr(13), ''), replace(new_guard, chr(13), ''));
END;
$migration$;

RESET ROLE;
REVOKE CREATE ON SCHEMA spending_private FROM spending_discord_expense_owner;
REVOKE spending_discord_expense_owner FROM CURRENT_USER GRANTED BY CURRENT_USER;
COMMIT;
