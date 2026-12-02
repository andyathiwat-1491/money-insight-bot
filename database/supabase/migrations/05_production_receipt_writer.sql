-- Receipt-only writer. Provision its dedicated runtime login separately.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE ROLE spending_receipt_owner NOLOGIN NOINHERIT;
CREATE ROLE spending_receipt_writer NOLOGIN NOINHERIT;
GRANT spending_receipt_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
GRANT USAGE, CREATE ON SCHEMA spending_private TO spending_receipt_owner;
GRANT USAGE ON SCHEMA public TO spending_receipt_owner;
GRANT SELECT (id, discord_user_id) ON public.users TO spending_receipt_owner;
GRANT SELECT (id, user_id) ON public.categories TO spending_receipt_owner;
GRANT INSERT (
    id, user_id, occurred_at, amount, currency, category_id, transaction_type, source,
    mongo_source_id, discord_message_id, discord_attachment_id, source_image_sha256,
    source_item_index, processing_status, verification_status
) ON public.transactions TO spending_receipt_owner;

CREATE POLICY receipt_owner_read_profile ON public.users
    FOR SELECT TO spending_receipt_owner USING (true);
CREATE POLICY receipt_owner_read_category ON public.categories
    FOR SELECT TO spending_receipt_owner USING (true);
CREATE POLICY receipt_owner_insert ON public.transactions
    FOR INSERT TO spending_receipt_owner WITH CHECK (
        source = 'receipt' AND transaction_type = 'expense' AND currency = 'THB'
        AND processing_status = 'processed' AND verification_status = 'verified'
        AND category_id IS NOT NULL
    );

SET LOCAL ROLE spending_receipt_owner;
CREATE TABLE spending_private.production_receipt_replay (
    owner_id uuid NOT NULL,
    image_sha256 text NOT NULL CHECK (image_sha256 ~ '^[a-f0-9]{64}$'),
    event_digest text NOT NULL CHECK (event_digest ~ '^[a-f0-9]{64}$'),
    transaction_id uuid NOT NULL,
    PRIMARY KEY (owner_id, image_sha256)
);

CREATE FUNCTION spending_private.promote_production_receipt(
    actor_discord_id text, expected_owner uuid, category uuid, booked_at timestamptz,
    confirmed_amount numeric, mongo_id text, message_id text, attachment_id text,
    image_sha256 text, event_digest text
) RETURNS uuid
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $receipt$
DECLARE
    proposed_id uuid := gen_random_uuid();
    saved_id uuid;
    saved_digest text;
BEGIN
    IF NOT EXISTS (SELECT FROM public.users u WHERE u.id = $2 AND u.discord_user_id = $1)
        OR NOT EXISTS (SELECT FROM public.categories c WHERE c.user_id = $2 AND c.id = $3) THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid receipt owner or category.';
    END IF;
    IF $4 IS NULL OR NOT isfinite($4) OR $4 > clock_timestamp() + interval '2 minutes'
        OR $5 IS NULL OR $5 <= 0 OR $5 > 1000000000 OR $5 <> trunc($5, 2) THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid receipt date or amount.';
    END IF;

    INSERT INTO spending_private.production_receipt_replay
        (owner_id, image_sha256, event_digest, transaction_id)
    VALUES ($2, $9, $10, proposed_id)
    ON CONFLICT (owner_id, image_sha256) DO NOTHING;
    IF NOT FOUND THEN
        SELECT r.transaction_id, r.event_digest INTO saved_id, saved_digest
        FROM spending_private.production_receipt_replay r
        WHERE r.owner_id = $2 AND r.image_sha256 = $9;
        IF saved_digest IS DISTINCT FROM $10 OR saved_id IS NULL THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Receipt image already saved with different details.';
        END IF;
        RETURN saved_id;
    END IF;

    INSERT INTO public.transactions (
        id, user_id, occurred_at, amount, currency, category_id, transaction_type, source,
        mongo_source_id, discord_message_id, discord_attachment_id, source_image_sha256,
        source_item_index, processing_status, verification_status
    ) VALUES (proposed_id, $2, $4, $5, 'THB', $3, 'expense', 'receipt',
        $6, $7, $8, $9, 0, 'processed', 'verified');
    RETURN proposed_id;
END;
$receipt$;

REVOKE ALL ON FUNCTION spending_private.promote_production_receipt(
    text, uuid, uuid, timestamptz, numeric, text, text, text, text, text
) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION spending_private.promote_production_receipt(
    text, uuid, uuid, timestamptz, numeric, text, text, text, text, text
) TO spending_receipt_writer;
RESET ROLE;
GRANT USAGE ON SCHEMA spending_private TO spending_receipt_writer;
REVOKE CREATE ON SCHEMA spending_private FROM spending_receipt_owner;
REVOKE spending_receipt_owner FROM CURRENT_USER;
COMMIT;
