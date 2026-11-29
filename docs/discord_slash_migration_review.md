# Discord slash expense migration review

Step 4.6.4 prepares the PostgreSQL-only synthetic slice. The migration and tests are pending approval and execution.

For managed PostgreSQL, follow the [Supabase TEST compatibility checklist](supabase_test_deployment.md) before applying this migration.

## Static review

| Result | Check | Finding |
| --- | --- | --- |
| PASS | Slash provenance | The new source requires canonical application and interaction snowflakes. The partial unique index covers the event pair across all owners. Slash rows omit message provenance. They may omit MongoDB provenance for this slice. |
| PASS | Legacy compatibility | Receipt and manual-text rows still require both original provenance IDs and cannot carry slash IDs. Existing format and attachment checks, legacy uniqueness, foreign keys, refund protections, report triggers, and RLS policies stay in place. |
| PASS | Owner and category | The function resolves the owner from the stored Discord link, locks the profile against concurrent unlinking, and checks that the category belongs to that owner. It accepts no owner UUID. |
| PASS | Retry design | A single insert competes on the unique index. Under READ COMMITTED, a matching replay returns the original UUID. Cross-owner or conflicting replays fail without returning a transaction UUID. |
| PASS | Writer grants | The NOLOGIN writer has private schema usage and function execution only. The separate NOLOGIN definer has column-scoped grants and RLS policies. The profile locking policy denies data changes. Browser and existing application roles receive no writer execute grant. |
| WARNING | Trusted backend | PostgreSQL trusts the caller to supply actor and event metadata from the verified Gateway interaction. The bot and test-account provisioning are separate work. Use a dedicated backend login with only the new role and verify its effective grants. |
| WARNING | Deployment | The migration takes a table lock, validates constraints, and builds an index in one transaction. Confirm that the target is the isolated Test database and that its migration administrator can create roles and owns the relevant table or has equivalent rights. Check the existing source constraint name and role availability before deploying. |
| WARNING | Replay lifecycle | The row is the idempotency record. Deleting it removes the key. This slice has no durable replay ledger, link generations, or MongoDB recovery. Keep the synthetic write path closed to group users. |
| WARNING | Runtime evidence | SQL execution, effective role access, and concurrent behavior remain unverified. |
| FAIL | Deployment readiness | The existing bot still previews expenses. A verified Gateway adapter and successful isolated SQL tests are required before enabling writes. |

### Baseline compatibility

- A promoted row is a categorized, verified and processed THB expense with a finite timestamp and a bounded two-decimal amount. The owner and composite category foreign keys remain active. Expense rows leave attachment, image, counterparty, reference, and refund fields unset. The generated refund keys and default zero total still satisfy the refund checks. Verified same-owner, same-currency refunds can target a slash expense through the existing foreign key.
- The primary key and refund-target unique constraint still identify rows. The legacy submission index allows multiple slash rows because message IDs are null and the baseline index treats nulls as distinct. The slash-specific index deduplicates those rows. Slash inserts have no reference namespace or image hash, so they are outside those partial indexes. The verified-report index includes them. Category, refund, and source indexes keep their existing definitions, and slash rows without a MongoDB source have a null source ID.
- The existing refund trigger ignores the initial expense insert. The report trigger marks the generated Bangkok date dirty once per committed insertion. Matching replays use `DO NOTHING`, so they do not run a second row-level insert or dirty the report again.

## Safety and rollout

Apply only after approval to an isolated PostgreSQL 16+ development or Supabase Test database with the baseline schema and RLS scripts already applied. The migration administrator must own the affected tables and schemas or have equivalent rights, and must be able to create roles and grant role membership. Check the baseline constraint name and role names. The migration rolls back as a unit on error, uses a five-second lock timeout, and backfills no business data.

The function runs under a dedicated NOLOGIN owner with a fixed path and qualified tables. The owner has RLS-limited slash reads and inserts, link lookup and locking, and category lookup. PostgreSQL requires an UPDATE grant and policy visibility for a profile row lock. The policy rejects actual updates. The migration removes the owner's temporary schema CREATE permission and the administrator's temporary SET grant. Verify effective ACLs, default schema grants, and indirect memberships on the target. [PostgreSQL row security policies](https://www.postgresql.org/docs/16/sql-createpolicy.html)

### Provision the trusted local backend

1. Keep the bot in preview mode until the migration and synthetic tests have passed. Provision one test account link and one owned category through an administrator. Allowlist that actor, guild, application, and command in the local Gateway adapter. Read actor, application, interaction ID, and timestamp from the verified interaction metadata. PostgreSQL trusts those parameters from the authorized backend. Never route HTTP, dashboard, or user-entered identity data into this call.
2. As the database administrator, create a dedicated login for the local process. Set a unique secret using an approved password-provisioning mechanism and store the connection settings in a backend-only secret store or local environment. Give this login only the writer membership shown below and database CONNECT if needed. Verify the login has no inherited table grants, no membership path to the function owner, and no access to administrative or application roles. Keep the private schema outside API exposure. Superusers and administrators with role-management privileges remain trusted.

```sql
CREATE ROLE spending_discord_bot_test LOGIN NOINHERIT;
GRANT spending_discord_expense_writer TO spending_discord_bot_test
    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE;
```

3. Use a direct PostgreSQL connection to Test with Psycopg 3 and certificate verification (`sslmode=verify-full` with the trusted CA configured). Use the dedicated login and keep the role switch local to the same short transaction as the parameterized function call. Pass canonical ID strings, a timezone-aware datetime, a `Decimal` amount, and the category UUID. This is an invocation example for the later adapter.

```python
with psycopg.connect(os.environ["DISCORD_EXPENSE_DATABASE_DSN"], sslmode="verify-full") as connection:
    connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    connection.execute("SET LOCAL ROLE spending_discord_expense_writer")
    saved_id = connection.execute(
        "SELECT spending_private.promote_discord_slash_expense(%s, %s, %s, %s, %s, %s)",
        (actor_id, application_id, interaction_id, event_time, amount, category_id),
    ).fetchone()[0]
# The connection context has committed. The adapter can now confirm the save.
```

Sanitize database failures before logging or displaying them. Retry transient or ambiguous outcomes with the original event and validated options. If a higher isolation level raises a serialization failure, retry the entire transaction. A separate slash invocation has a distinct event key even if every option matches.

### Group beta release gate

The transaction row is the only replay record in this migration. A privileged deletion, including an account cascade, removes that protection. While testing, keep the writer restricted to the synthetic actor. Disable writes and stop retries before deleting the fixture. **Before enabling group beta**, require a private durable ledger with a global unique event key, recorded atomically with promotion. A ledger entry or tombstone must survive transaction and profile deletion for the full accepted replay window. Reject new ingress older than that window and preserve pending events' original owner and link generation. Test deletion followed by replay and unlink followed by relink before enabling writes for additional users.

## Synthetic two-session concurrency test

Run the [single-session integration tests](../tests/database/test_discord_slash_expense.sql) first to verify the writer grants. Use two independent migration administrator connections to the same disposable Test database. The committed setup makes the fixtures and temporary writer membership visible to both. The numeric IDs below are synthetic fixtures.

**Setup in session A**

```sql
BEGIN;
GRANT spending_discord_expense_writer TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
INSERT INTO auth.users (id, email)
VALUES ('00000000-0000-4000-8000-000000000003', 'slash-concurrent@example.invalid');
INSERT INTO public.users (id, discord_user_id)
VALUES ('00000000-0000-4000-8000-000000000003', '13');
INSERT INTO public.categories (user_id, id, name)
VALUES ('00000000-0000-4000-8000-000000000003',
        '00000000-0000-4000-8000-000000000003', 'Synthetic concurrent category');
COMMIT;
```

**Session A** executes this block and leaves the transaction open.

```sql
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL ROLE spending_discord_expense_writer;
SELECT spending_private.promote_discord_slash_expense(
    '13', '21', '33', '2026-01-15 17:00:00+00', 12.34,
    '00000000-0000-4000-8000-000000000003'
) AS winning_id;
-- Leave open until session B attempts the insert.
```

**Session B** executes the following as administrator. Its promotion call should wait while A holds the transaction open. Then commit A. The block in B must finish and confirm that replay returned the committed winner.

```sql
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL statement_timeout = '60s';
SET LOCAL ROLE spending_discord_expense_writer;
SELECT set_config('spending_slash_test.replay_id',
    spending_private.promote_discord_slash_expense(
        '13', '21', '33', '2026-01-15 17:00:00+00', 12.34,
        '00000000-0000-4000-8000-000000000003')::text, true);
RESET ROLE;
DO $concurrency$
BEGIN
    IF (SELECT count(*) FROM public.transactions
        WHERE discord_application_id = '21' AND discord_interaction_id = '33') <> 1
        OR NOT EXISTS (
        SELECT 1 FROM public.transactions WHERE discord_application_id = '21'
        AND discord_interaction_id = '33'
        AND id = current_setting('spending_slash_test.replay_id')::uuid
    ) THEN
        RAISE EXCEPTION 'Concurrent replay must return the single committed winner';
    END IF;
END;
$concurrency$;
ROLLBACK;
```

Clean up the committed synthetic fixture by deleting only the synthetic Auth row as administrator. Cascading foreign keys remove its profile, category, expense, and report state.

```sql
BEGIN;
DELETE FROM auth.users
WHERE id = '00000000-0000-4000-8000-000000000003'
  AND email = 'slash-concurrent@example.invalid';
REVOKE spending_discord_expense_writer FROM CURRENT_USER;
COMMIT;
```

## Rollback

Disable slash persistence and stop new writer transactions. If slash rows exist, prefer a forward fix or a separately approved archival and data-removal plan. Legacy provenance fields cannot represent those rows. The following rollback refuses to proceed while any slash rows remain. Confirm there are no external consumers of the new columns or role first.

```sql
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.transactions IN ACCESS EXCLUSIVE MODE;
DO $rollback$
BEGIN
    IF EXISTS (SELECT 1 FROM public.transactions WHERE source = 'discord_slash') THEN
        RAISE EXCEPTION 'Slash transactions exist. Review data handling before rollback.';
    END IF;
END;
$rollback$;
DROP POLICY discord_expense_owner_read_link ON public.users;
DROP POLICY discord_expense_owner_lock_link ON public.users;
DROP POLICY discord_expense_owner_read_category ON public.categories;
DROP POLICY discord_expense_owner_read_slash ON public.transactions;
DROP POLICY discord_expense_owner_insert_slash ON public.transactions;
GRANT spending_discord_expense_owner TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
SET LOCAL ROLE spending_discord_expense_owner;
DROP FUNCTION spending_private.promote_discord_slash_expense(
    text, text, text, timestamptz, numeric, uuid
);
RESET ROLE;
REVOKE USAGE ON SCHEMA spending_private, public FROM spending_discord_expense_owner;
REVOKE SELECT (id, discord_user_id), UPDATE (discord_user_id)
    ON public.users FROM spending_discord_expense_owner;
REVOKE SELECT (user_id, id) ON public.categories FROM spending_discord_expense_owner;
REVOKE SELECT (id, user_id, source, discord_application_id, discord_interaction_id,
    occurred_at, amount, category_id),
    INSERT (user_id, discord_application_id, discord_interaction_id, occurred_at,
    amount, currency, category_id, transaction_type, source,
    processing_status, verification_status)
    ON public.transactions FROM spending_discord_expense_owner;
DROP ROLE spending_discord_expense_owner;
REVOKE USAGE ON SCHEMA spending_private FROM spending_discord_expense_writer;
DROP ROLE spending_discord_expense_writer;
DROP INDEX public.transactions_discord_slash_event_idx;
ALTER TABLE public.transactions
    DROP CONSTRAINT transactions_source_provenance_check,
    DROP CONSTRAINT transactions_source_check,
    DROP COLUMN discord_application_id,
    DROP COLUMN discord_interaction_id,
    ALTER COLUMN discord_message_id SET NOT NULL,
    ALTER COLUMN mongo_source_id SET NOT NULL,
    ADD CONSTRAINT transactions_source_check CHECK (source IN ('receipt', 'manual_text'));
COMMIT;
```
