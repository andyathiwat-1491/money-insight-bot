BEGIN;

GRANT SELECT ON TABLE public.users, public.categories, public.transactions,
    public.daily_summaries, public.spending_insights TO authenticated;

-- Privileged grants are for the centralized server-side writer.
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.users, public.categories,
    public.daily_summaries, public.spending_insights TO service_role;

GRANT SELECT ON public.transactions, public.report_rebuild_state TO service_role;
GRANT INSERT (user_id, occurred_at, amount, currency, counterparty, transaction_type,
    category_id, source, mongo_source_id, discord_message_id, discord_attachment_id,
    source_image_sha256, source_item_index, reference_namespace, transaction_reference,
    processing_status, verification_status, refunded_transaction_id)
ON public.transactions TO service_role;
GRANT UPDATE (occurred_at, amount, currency, counterparty, transaction_type, category_id,
    reference_namespace, transaction_reference, processing_status, verification_status,
    refunded_transaction_id)
ON public.transactions TO service_role;

GRANT INSERT (user_id, report_date), UPDATE (built_revision)
ON public.report_rebuild_state TO service_role;

CREATE POLICY users_select_own ON public.users
    FOR SELECT TO authenticated USING (id = (SELECT auth.uid()));

CREATE POLICY categories_select_own ON public.categories
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));

CREATE POLICY transactions_select_own ON public.transactions
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));

CREATE POLICY daily_summaries_select_own ON public.daily_summaries
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));

CREATE POLICY spending_insights_select_own ON public.spending_insights
    FOR SELECT TO authenticated USING (user_id = (SELECT auth.uid()));

COMMIT;
