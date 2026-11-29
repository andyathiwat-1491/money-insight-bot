# Step 5.4 · Supabase TEST concurrency test

Execution pending. Use **ai-spending-behavior-test** only. Keep the Discord bot in preview mode throughout.

## 1. Open and verify two independent sessions

Use two `psql` terminals, A and B. Obtain the endpoint and username from the verified TEST Dashboard Connect dialog. For each terminal, run the following with the existing protected TEST connection profile, or obtain the same connection through the TEST connect instructions. This example assumes the service alias `ai_spending_test` already points to the verified TEST endpoint and uses `sslmode=verify-full` with the trusted CA. Authenticate privately if prompted.

```text
psql -X -v ON_ERROR_STOP=1 "service=ai_spending_test"
```

In both terminals, run `\conninfo` and the following SQL. Independently match each connection to the TEST project reference in the Dashboard. For the direct endpoint, verify the project reference in the host. For the shared session pooler, verify both the endpoint and the project reference in the username. Both projects can use a database named `postgres`. Require distinct backend PIDs and keep both terminals open.

```sql
SELECT pg_backend_pid() AS backend_pid, current_database(), current_user, session_user,
       current_setting('server_version') AS server_version;
```

Expect PostgreSQL 17.12 and `postgres` as both current and session user. Stop if either target is uncertain. Use the direct or shared **session** endpoint. Independent SQL Editor runs may switch database sessions.

## 2. Seed synthetic fixtures in A

The UUIDs, Discord-style IDs, amounts, and example.invalid addresses are synthetic. This setup commits only two fixtures and one temporary membership that allows the TEST administrator to assume the existing restricted writer role. The preflight requires the administrator to have no existing SET or inherited access to that role so cleanup cannot remove access that predated the test.

```sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';

DO $setup$
BEGIN
    IF current_user <> 'postgres' OR session_user <> 'postgres'
        OR pg_has_role(current_user, 'spending_discord_expense_writer', 'SET')
        OR pg_has_role(current_user, 'spending_discord_expense_writer', 'USAGE') THEN
        RAISE EXCEPTION 'Use the expected TEST administrator without existing writer access';
    END IF;
    IF EXISTS (
        SELECT 1 FROM auth.users
        WHERE id IN ('00000000-0000-4000-8000-000000000051', '00000000-0000-4000-8000-000000000052')
           OR email IN ('slash-race-a@example.invalid', 'slash-race-b@example.invalid')
    ) OR EXISTS (
        SELECT 1 FROM public.users WHERE discord_user_id IN ('51', '52')
    ) OR EXISTS (
        SELECT 1 FROM public.transactions
        WHERE discord_application_id = '61' AND discord_interaction_id = '71'
    ) THEN
        RAISE EXCEPTION 'Synthetic identities or event already exist. Stop and inspect';
    END IF;
END;
$setup$;

GRANT spending_discord_expense_writer TO CURRENT_USER
    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE;

INSERT INTO auth.users (id, email) VALUES
    ('00000000-0000-4000-8000-000000000051', 'slash-race-a@example.invalid'),
    ('00000000-0000-4000-8000-000000000052', 'slash-race-b@example.invalid');
INSERT INTO public.users (id, discord_user_id) VALUES
    ('00000000-0000-4000-8000-000000000051', '51'),
    ('00000000-0000-4000-8000-000000000052', '52');
INSERT INTO public.categories (user_id, id, name)
SELECT id, id, 'Synthetic concurrency category'
FROM public.users WHERE discord_user_id IN ('51', '52');
COMMIT;
```

Continue only after the setup reports `COMMIT`. If setup fails, roll it back and stop. If commit is uncertain, inspect the exact fixture IDs and membership from a fresh, verified TEST session before doing cleanup or retrying.

## 3. Race the same event

**A:** Run this block and record `winning_id`. Leave the transaction open.

```sql
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL statement_timeout = '30s';
SET LOCAL idle_in_transaction_session_timeout = '180s';
SET LOCAL ROLE spending_discord_expense_writer;
SELECT spending_private.promote_discord_slash_expense(
    '51', '61', '71', '2026-01-15 17:00:00+00', 12.34,
    '00000000-0000-4000-8000-000000000051'
) AS winning_id;
```

**B:** Run this block. The last statement should wait while A holds the insert.

```sql
BEGIN ISOLATION LEVEL READ COMMITTED;
SET LOCAL statement_timeout = '90s';
SET LOCAL idle_in_transaction_session_timeout = '180s';
SET LOCAL ROLE spending_discord_expense_writer;
SELECT set_config('spending_race_test.replay_id',
    spending_private.promote_discord_slash_expense(
        '51', '61', '71', '2026-01-15 17:00:00+00', 12.34,
        '00000000-0000-4000-8000-000000000051')::text, true
) AS matching_retry_id;
```

**A:** After B is waiting, replace `12345` below with the verified B backend PID. Confirm `true` before running `COMMIT;` in A. If false, repeat the read-only probe while B is waiting. If you cannot observe the block or either session times out, treat the race as inconclusive. Roll back both sessions and inspect TEST state before retrying.

```sql
SELECT pg_backend_pid() = ANY (pg_blocking_pids(12345)) AS a_is_blocking_b;
```

```sql
COMMIT;
```

**B:** After A commits, compare the returned `matching_retry_id` with A's `winning_id`. In B's still-open transaction, run:

```sql
RESET ROLE;
DO $winner$
DECLARE
    row_count bigint;
    matching_count bigint;
BEGIN
    SELECT count(*), count(*) FILTER (
        WHERE id = current_setting('spending_race_test.replay_id')::uuid
          AND user_id = '00000000-0000-4000-8000-000000000051'
          AND amount = 12.34 AND source = 'discord_slash'
    ) INTO row_count, matching_count
    FROM public.transactions
    WHERE discord_application_id = '61' AND discord_interaction_id = '71';
    IF row_count <> 1 THEN
        RAISE EXCEPTION 'Expected exactly one transaction for the event';
    END IF;
    RAISE NOTICE 'PASS: one transaction inserted';
    IF matching_count <> 1 THEN
        RAISE EXCEPTION 'Matching retry did not resolve to the committed winner';
    END IF;
    RAISE NOTICE 'PASS: matching retry returned the committed winner';
END;
$winner$;

SET LOCAL ROLE spending_discord_expense_writer;
DO $rejections$
BEGIN
    BEGIN
        PERFORM spending_private.promote_discord_slash_expense(
            '51', '61', '71', '2026-01-15 17:00:00+00', 23.45,
            '00000000-0000-4000-8000-000000000051');
        RAISE EXCEPTION 'Conflicting retry was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN
        IF SQLERRM <> 'Invalid slash expense.' THEN RAISE; END IF;
        RAISE NOTICE 'PASS: conflicting retry rejected (22023)';
    END;

    BEGIN
        -- Owner B uses its own valid category so the event collision is tested.
        PERFORM spending_private.promote_discord_slash_expense(
            '52', '61', '71', '2026-01-15 17:00:00+00', 12.34,
            '00000000-0000-4000-8000-000000000052');
        RAISE EXCEPTION 'Cross-owner retry was accepted';
    EXCEPTION WHEN invalid_parameter_value THEN
        IF SQLERRM <> 'Invalid slash expense.' THEN RAISE; END IF;
        RAISE NOTICE 'PASS: cross-owner retry rejected (22023)';
    END;
END;
$rejections$;
ROLLBACK;
```

Record each notice separately. A notice cannot certify a test that reported an earlier error. Record the actual block observation and both returned UUIDs before cleanup. B rolls back its transaction even though A's winner is committed.

## 4. Clean up in verified TEST

Run this only if this run committed the setup. Close or roll back any unfinished race transactions first. Use A or a fresh verified TEST administrator session. The guarded deletion targets the two synthetic Auth users and their cascaded rows. Unexpected transactions on either fixture cause a rollback instead of deletion.

```sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $cleanup$
DECLARE
    removed integer;
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.transactions
        WHERE user_id IN ('00000000-0000-4000-8000-000000000051', '00000000-0000-4000-8000-000000000052')
          AND (source <> 'discord_slash' OR discord_application_id IS DISTINCT FROM '61'
               OR discord_interaction_id IS DISTINCT FROM '71')
    ) THEN
        RAISE EXCEPTION 'Unexpected transaction on a fixture. Stop and inspect';
    END IF;
    DELETE FROM auth.users
    WHERE (id, email) IN (
        ('00000000-0000-4000-8000-000000000051'::uuid, 'slash-race-a@example.invalid'),
        ('00000000-0000-4000-8000-000000000052'::uuid, 'slash-race-b@example.invalid')
    );
    GET DIAGNOSTICS removed = ROW_COUNT;
    IF removed <> 2 THEN
        RAISE EXCEPTION 'Expected exactly two matching synthetic Auth users';
    END IF;
END;
$cleanup$;
REVOKE spending_discord_expense_writer FROM CURRENT_USER;
COMMIT;

SELECT NOT EXISTS (
    SELECT 1 FROM auth.users WHERE email IN ('slash-race-a@example.invalid', 'slash-race-b@example.invalid')
) AS auth_fixtures_removed,
NOT EXISTS (
    SELECT 1 FROM public.users WHERE discord_user_id IN ('51', '52')
) AS profile_fixtures_removed,
NOT EXISTS (
    SELECT 1 FROM public.transactions
    WHERE discord_application_id = '61' AND discord_interaction_id = '71'
) AS event_removed,
NOT pg_has_role(current_user, 'spending_discord_expense_writer', 'SET') AS writer_set_access_removed,
NOT pg_has_role(current_user, 'spending_discord_expense_writer', 'USAGE') AS writer_inherited_access_removed;
```

Expect all five cleanup results to be true. The profile foreign keys cascade to the fixture categories and report state. If cleanup fails, keep the bot in preview and inspect the exact fixture and membership state before retrying.
