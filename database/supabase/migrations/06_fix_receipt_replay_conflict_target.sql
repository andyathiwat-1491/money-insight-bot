-- Keep the existing function signature, ownership and ACLs. No receipt is submitted.
BEGIN;
SET LOCAL lock_timeout = '5s';

-- The SQL Editor's postgres role has ADMIN OPTION, but cannot SET ROLE by default.
-- Add a separate grant made by the current session; keep the original admin grant.
GRANT spending_receipt_owner TO CURRENT_USER
    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE GRANTED BY CURRENT_USER;
GRANT CREATE ON SCHEMA spending_private TO spending_receipt_owner;
SET LOCAL ROLE spending_receipt_owner;

DO $migration$
DECLARE
    target regprocedure := 'spending_private.promote_production_receipt(text,uuid,uuid,timestamptz,numeric,text,text,text,text,text)'::regprocedure;
    definition text;
    old_target constant text := 'ON CONFLICT (owner_id, image_sha256) DO NOTHING';
    new_target constant text := 'ON CONFLICT ON CONSTRAINT production_receipt_replay_pkey DO NOTHING';
BEGIN
    SELECT pg_get_functiondef(target) INTO definition;
    IF position(new_target IN definition) > 0 THEN
        RETURN;
    END IF;
    IF position(old_target IN definition) = 0 THEN
        RAISE EXCEPTION 'Unexpected installed receipt function definition';
    END IF;
    EXECUTE replace(definition, old_target, new_target);
END;
$migration$;

RESET ROLE;
REVOKE CREATE ON SCHEMA spending_private FROM spending_receipt_owner;
REVOKE spending_receipt_owner FROM CURRENT_USER GRANTED BY CURRENT_USER;
COMMIT;
