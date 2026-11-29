BEGIN;

CREATE SCHEMA spending_private;
REVOKE ALL ON SCHEMA spending_private FROM PUBLIC, anon, authenticated, service_role;

CREATE TABLE public.users (
    id uuid PRIMARY KEY REFERENCES auth.users (id) ON DELETE CASCADE,
    discord_user_id text UNIQUE
        CHECK (discord_user_id ~ '^[0-9]{1,20}$'),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE public.categories (
    user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (name <> '' AND name = btrim(name)),
    PRIMARY KEY (user_id, id)
);

CREATE UNIQUE INDEX categories_owner_name_idx
    ON public.categories (user_id, lower(name));

CREATE TABLE public.transactions (
    user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    occurred_at timestamptz NOT NULL CHECK (isfinite(occurred_at)),
    bangkok_date date GENERATED ALWAYS AS
        ((occurred_at AT TIME ZONE 'Asia/Bangkok')::date) STORED,
    amount numeric NOT NULL CHECK (amount > 0 AND amount <= 1000000000),
    currency text NOT NULL CHECK (currency IN ('THB', 'USD', 'EUR', 'JPY')),
    counterparty text CHECK (btrim(counterparty) <> ''),
    transaction_type text NOT NULL CHECK (transaction_type IN (
        'expense', 'income', 'savings', 'internal_transfer', 'refund', 'wallet_top_up'
    )),
    category_id uuid,
    source text NOT NULL CHECK (source IN ('receipt', 'manual_text')),
    mongo_source_id text NOT NULL CHECK (mongo_source_id ~ '^[0-9a-f]{24}$'),
    discord_message_id text NOT NULL CHECK (discord_message_id ~ '^[0-9]{1,20}$'),
    discord_attachment_id text CHECK (discord_attachment_id ~ '^[0-9]{1,20}$'),
    source_image_sha256 text CHECK (source_image_sha256 ~ '^[0-9a-f]{64}$'),
    source_item_index integer NOT NULL DEFAULT 0 CHECK (source_item_index >= 0),
    reference_namespace text CHECK (btrim(reference_namespace) <> ''),
    transaction_reference text CHECK (btrim(transaction_reference) <> ''),
    processing_status text NOT NULL DEFAULT 'pending'
        CHECK (processing_status IN ('pending', 'processed', 'failed')),
    verification_status text NOT NULL DEFAULT 'pending'
        CHECK (verification_status IN ('pending', 'verified', 'rejected', 'duplicate', 'reversed')),
    refunded_transaction_id uuid,
    -- These generated keys make the refund FK require a verified expense.
    refund_target_type text GENERATED ALWAYS AS
        (CASE WHEN refunded_transaction_id IS NOT NULL THEN 'expense'::text END) STORED,
    refund_target_status text GENERATED ALWAYS AS
        (CASE WHEN refunded_transaction_id IS NOT NULL THEN 'verified'::text END) STORED,
    verified_refund_total numeric NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, id),
    FOREIGN KEY (user_id, category_id) REFERENCES public.categories (user_id, id),
    UNIQUE (user_id, id, currency, transaction_type, verification_status),
    FOREIGN KEY (user_id, refunded_transaction_id, currency, refund_target_type, refund_target_status)
        REFERENCES public.transactions (user_id, id, currency, transaction_type, verification_status),
    CHECK (amount = trunc(amount, CASE WHEN currency = 'JPY' THEN 0 ELSE 2 END)),
    CHECK ((source = 'receipt') = (discord_attachment_id IS NOT NULL)),
    CHECK ((source = 'receipt') = (source_image_sha256 IS NOT NULL)),
    CHECK (reference_namespace IS NULL OR transaction_reference IS NOT NULL),
    CHECK (verification_status <> 'verified' OR processing_status = 'processed'),
    CHECK (verification_status <> 'verified' OR transaction_type <> 'expense'
        OR category_id IS NOT NULL),
    CHECK ((transaction_type = 'refund') = (refunded_transaction_id IS NOT NULL)),
    CHECK (refunded_transaction_id IS NULL OR refunded_transaction_id <> id),
    CHECK (verification_status <> 'reversed' OR transaction_type = 'refund'),
    CHECK (verified_refund_total BETWEEN 0 AND amount),
    CHECK (verified_refund_total = 0 OR transaction_type = 'expense')
);

CREATE UNIQUE INDEX transactions_submission_item_idx
    ON public.transactions (
        user_id, discord_message_id, (coalesce(discord_attachment_id, '')), source_item_index
    );

CREATE UNIQUE INDEX transactions_verified_reference_idx
    ON public.transactions (user_id, reference_namespace, transaction_reference)
    WHERE verification_status = 'verified' AND reference_namespace IS NOT NULL;

CREATE INDEX transactions_verified_report_idx
    ON public.transactions (user_id, bangkok_date, currency)
    WHERE verification_status = 'verified' AND processing_status = 'processed';

CREATE INDEX transactions_category_idx ON public.transactions (user_id, category_id);
CREATE INDEX transactions_refund_idx ON public.transactions (user_id, refunded_transaction_id);
CREATE INDEX transactions_source_idx ON public.transactions (user_id, source, mongo_source_id);
CREATE INDEX transactions_image_hash_idx ON public.transactions (user_id, source_image_sha256)
    WHERE source_image_sha256 IS NOT NULL;

CREATE FUNCTION spending_private.sync_verified_refund_total() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        IF OLD.transaction_type = 'refund' AND OLD.verification_status = 'verified' THEN
            -- UPDATE takes a row lock on the original expense until commit.
            UPDATE public.transactions
            SET verified_refund_total = verified_refund_total - OLD.amount
            WHERE user_id = OLD.user_id AND id = OLD.refunded_transaction_id;
        END IF;
    END IF;

    IF TG_OP <> 'DELETE' THEN
        IF NEW.transaction_type = 'refund' AND NEW.verification_status = 'verified' THEN
            UPDATE public.transactions
            SET verified_refund_total = verified_refund_total + NEW.amount
            WHERE user_id = NEW.user_id AND id = NEW.refunded_transaction_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Original expense is required for verification';
            END IF;
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION spending_private.sync_verified_refund_total()
    FROM PUBLIC, anon, authenticated, service_role;

CREATE TRIGGER sync_verified_refund_total
AFTER INSERT OR DELETE OR UPDATE OF transaction_type, verification_status, amount, refunded_transaction_id
ON public.transactions FOR EACH ROW
EXECUTE FUNCTION spending_private.sync_verified_refund_total();

CREATE TABLE public.daily_summaries (
    user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
    report_date date NOT NULL CHECK (isfinite(report_date)),
    currency text NOT NULL CHECK (currency IN ('THB', 'USD', 'EUR', 'JPY')),
    expense_total numeric NOT NULL CHECK (expense_total BETWEEN 0 AND 999999999999999999.99),
    income_total numeric NOT NULL CHECK (income_total BETWEEN 0 AND 999999999999999999.99),
    refund_total numeric NOT NULL CHECK (refund_total BETWEEN 0 AND 999999999999999999.99),
    net_spending numeric GENERATED ALWAYS AS (expense_total - refund_total) STORED,
    calculated_through timestamptz NOT NULL CHECK (isfinite(calculated_through)),
    PRIMARY KEY (user_id, report_date, currency),
    CHECK (expense_total = trunc(expense_total, CASE WHEN currency = 'JPY' THEN 0 ELSE 2 END)),
    CHECK (income_total = trunc(income_total, CASE WHEN currency = 'JPY' THEN 0 ELSE 2 END)),
    CHECK (refund_total = trunc(refund_total, CASE WHEN currency = 'JPY' THEN 0 ELSE 2 END))
);

CREATE TABLE public.spending_insights (
    user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
    report_date date NOT NULL CHECK (isfinite(report_date)),
    evidence_currency text,
    suggestion text NOT NULL CHECK (btrim(suggestion) <> ''),
    evidence text NOT NULL CHECK (btrim(evidence) <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, report_date),
    FOREIGN KEY (user_id, report_date, evidence_currency)
        REFERENCES public.daily_summaries (user_id, report_date, currency)
);

CREATE TABLE public.report_rebuild_state (
    user_id uuid NOT NULL REFERENCES public.users (id) ON DELETE CASCADE,
    report_date date NOT NULL CHECK (isfinite(report_date)),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision >= 1),
    built_revision bigint NOT NULL DEFAULT 0 CHECK (built_revision BETWEEN 0 AND revision),
    PRIMARY KEY (user_id, report_date)
);

CREATE INDEX report_rebuild_pending_idx ON public.report_rebuild_state (report_date, user_id)
    WHERE built_revision < revision;

CREATE FUNCTION spending_private.mark_report_dates_dirty() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $$
DECLARE
    owner_id uuid;
    previous_date date;
    current_date_to_rebuild date;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        owner_id := OLD.user_id;
        IF OLD.processing_status = 'processed' AND OLD.verification_status = 'verified' THEN
            previous_date := OLD.bangkok_date;
        END IF;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        owner_id := NEW.user_id;
        IF NEW.processing_status = 'processed' AND NEW.verification_status = 'verified' THEN
            current_date_to_rebuild := NEW.bangkok_date;
        END IF;
    END IF;

    -- A cascading profile deletion removes reports and their rebuild state.
    INSERT INTO public.report_rebuild_state AS state (user_id, report_date)
    SELECT profile.id, affected.report_date
    FROM public.users AS profile
    CROSS JOIN (
        SELECT previous_date AS report_date
        UNION
        SELECT current_date_to_rebuild
    ) AS affected
    WHERE profile.id = owner_id AND affected.report_date IS NOT NULL
    ORDER BY affected.report_date
    ON CONFLICT (user_id, report_date) DO UPDATE
    SET revision = state.revision + 1;
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION spending_private.mark_report_dates_dirty()
    FROM PUBLIC, anon, authenticated, service_role;

CREATE TRIGGER mark_report_dates_dirty
AFTER INSERT OR DELETE OR UPDATE OF occurred_at, amount, currency, category_id,
    transaction_type, counterparty, processing_status, verification_status, refunded_transaction_id
ON public.transactions FOR EACH ROW
EXECUTE FUNCTION spending_private.mark_report_dates_dirty();

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.categories ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.daily_summaries ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.spending_insights ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.report_rebuild_state ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.users, public.categories, public.transactions,
    public.daily_summaries, public.spending_insights, public.report_rebuild_state
    FROM PUBLIC, anon, authenticated, service_role;

COMMIT;
