-- Requires baseline 01/02 and migration 03. Apply only after deployment review.
BEGIN;
SET LOCAL lock_timeout = '5s';

GRANT CREATE ON SCHEMA spending_private TO spending_discord_expense_owner;
GRANT spending_discord_expense_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
SET LOCAL ROLE spending_discord_expense_owner;

CREATE TABLE spending_private.production_discord_replay (
    application_id text NOT NULL,
    interaction_id text NOT NULL,
    event_digest text NOT NULL CHECK (event_digest ~ '^[0-9a-f]{64}$'),
    transaction_id uuid,
    PRIMARY KEY (application_id, interaction_id)
);

REVOKE ALL ON spending_private.production_discord_replay
    FROM PUBLIC, anon, authenticated, service_role, spending_discord_expense_writer;

CREATE FUNCTION spending_private.promote_production_discord_expense(
    actor_discord_id text, application_id text, interaction_id text,
    event_time timestamptz, expense_amount numeric, expense_category_id uuid,
    expected_owner uuid, event_digest text
) RETURNS uuid
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $function$
DECLARE
    linked_owner uuid;
    previous_digest text;
    saved_id uuid;
BEGIN
    SELECT u.id INTO linked_owner
    FROM public.users AS u WHERE u.discord_user_id = actor_discord_id FOR SHARE;
    IF linked_owner IS NULL OR linked_owner IS DISTINCT FROM expected_owner THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid owner binding.';
    END IF;

    SELECT r.event_digest, r.transaction_id INTO previous_digest, saved_id
    FROM spending_private.production_discord_replay AS r
    WHERE (r.application_id, r.interaction_id) = ($2, $3);
    IF FOUND THEN
        IF previous_digest IS DISTINCT FROM $8 OR saved_id IS NULL THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Conflicting Discord event.';
        END IF;
        RETURN saved_id;
    END IF;

    IF event_time IS NULL OR event_time < clock_timestamp() - interval '7 days'
        OR event_time > clock_timestamp() + interval '2 minutes' THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Expired Discord event.';
    END IF;

    INSERT INTO spending_private.production_discord_replay (application_id, interaction_id, event_digest)
    VALUES ($2, $3, $8)
    ON CONFLICT ON CONSTRAINT production_discord_replay_pkey DO NOTHING;
    IF NOT FOUND THEN
        SELECT r.event_digest, r.transaction_id INTO previous_digest, saved_id
        FROM spending_private.production_discord_replay AS r
        WHERE (r.application_id, r.interaction_id) = ($2, $3);
        IF previous_digest IS DISTINCT FROM $8 OR saved_id IS NULL THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Conflicting Discord event.';
        END IF;
        RETURN saved_id;
    END IF;

    saved_id := spending_private.promote_discord_slash_expense($1, $2, $3, $4, $5, $6);
    UPDATE spending_private.production_discord_replay AS r
    SET transaction_id = saved_id
    WHERE (r.application_id, r.interaction_id) = ($2, $3);
    RETURN saved_id;
END;
$function$;

REVOKE ALL ON FUNCTION spending_private.promote_production_discord_expense(
    text,text,text,timestamptz,numeric,uuid,uuid,text
) FROM PUBLIC, anon, authenticated, service_role, authenticator;
GRANT EXECUTE ON FUNCTION spending_private.promote_production_discord_expense(
    text,text,text,timestamptz,numeric,uuid,uuid,text
) TO spending_discord_expense_writer;
REVOKE EXECUTE ON FUNCTION spending_private.promote_discord_slash_expense(
    text,text,text,timestamptz,numeric,uuid
) FROM spending_discord_expense_writer;

RESET ROLE;
REVOKE spending_discord_expense_owner FROM CURRENT_USER;
REVOKE CREATE ON SCHEMA spending_private FROM spending_discord_expense_owner;
COMMIT;
