BEGIN;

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

COMMIT;
