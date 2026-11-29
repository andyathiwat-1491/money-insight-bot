# Supabase RLS integration test

Run this test only in a dedicated development or test Supabase project with both project SQL files applied. Before running it, confirm that `auth.users` and all six fixture tables have no custom triggers or integrations that send email, make synchronous network calls, or write to external systems. The project's transaction and report-state triggers write inside the same transaction. Standard Supabase Database Webhooks use `pg_net`, which starts HTTP requests after commit. Custom synchronous side effects can happen before rollback. [Supabase Database Webhooks](https://supabase.com/docs/guides/database/webhooks) · [Supabase pg_net transaction behavior](https://supabase.com/docs/guides/database/extensions/pg_net)

1. Open the project's Supabase SQL Editor and start a new query using the `postgres` database role. That role seeds the synthetic rows in `auth.users` and the application tables, then the script switches to `authenticated` and `anon` for the assertions.
2. Paste the entire [test_rls.sql](test_rls.sql) file. Run it once as a single batch from `BEGIN` through `ROLLBACK`. Keep the rollback in place and run without a selected fragment. No extension or API token is needed.
3. Expect successful execution ending in `ROLLBACK` and, if notices are displayed, `PASS: all Supabase RLS integration assertions`. A failed assertion raises an SQL error and aborts the transaction. If the editor leaves that session in an aborted transaction, issue `ROLLBACK` in the same session before retrying.

## Assertions

| Role | Expected behavior |
| --- | --- |
| Authenticated A and B | Each sees exactly their own fixture and zero of the other user's fixtures in `users`, `categories`, `transactions`, `daily_summaries`, and `spending_insights`. |
| Authenticated A and B | Direct insert, update, and delete against `transactions` return SQLSTATE `42501`, even for their own rows. |
| Authenticated A and B | Direct select, insert, update, and delete against `report_rebuild_state` return SQLSTATE `42501`. |
| Anonymous | Select against each of the six private tables returns SQLSTATE `42501`. |

The script uses the same minimal `auth.users (id, email)` fixture pattern as Supabase's RLS testing guide. Fresh UUIDs and reserved `example.invalid` addresses avoid relying on existing users. The fixture insert bypasses the Auth sign-up flow and can fire database triggers. If the managed Auth schema or a project trigger rejects these fixtures, treat it as a setup failure and check compatibility in the test project. Keep the managed Auth schema and grants intact. The test covers database permissions using synthetic claims, with no sign-up request, JWT issuance, or HTTP API call. [Supabase RLS testing guide](https://supabase.com/docs/guides/database/postgres/testing-row-level-security)

The role and claim checks verify the execution identity before probing access. Denial probes require SQLSTATE `42501`. A successful statement that touches zero rows still fails this test because the deployed contract withholds the relevant grants. Unexpected SQL errors propagate.

## Refund integrity test

Use the same dedicated test project and trigger-safety prerequisites described above. In the SQL Editor, run the complete [test_refund_integrity.sql](test_refund_integrity.sql) batch as `postgres`. It uses two synthetic owners and rolls back all fixture writes. Expect a `PASS` notice for each scenario and `PASS: all refund integrity assertions` before `ROLLBACK`. A failed assertion raises an error and aborts the batch.

| Scenario | Expected result |
| --- | --- |
| Partial refund and exact cap | A THB 25.25 verified refund sets the counter to 25.25. A THB 74.75 pending refund leaves it unchanged until approval brings the total to exactly 100. |
| Excess refund or refund edit | An extra THB 0.01 approval or a THB 0.01 increase to an approved refund fails with check violation `23514`. The counter stays at 100. |
| Invalid refund targets | A cross-owner expense, an income row, and a currency mismatch each fail with foreign-key violation `23503`. |
| Invalid expense edits | Lowering the amount below the approved total or changing the funded expense to income fails with `23514`. Changing its currency or removing verified status fails with `23503`. |
| Reversal and reuse | Reversing the THB 25.25 refund keeps its row and drops the counter to 74.75. A replacement verified refund restores the total to 100. |

After each scenario, the script checks the expected counter and independently recomputes it from verified refund rows. It also checks the affected row's status or confirms that a rejected insert left no row.

This single-session batch checks trigger behavior and statement rollback. To verify inter-session locking separately, use two independent connections and a disposable shared fixture visible to both. In READ COMMITTED, have each session attempt to approve a THB 60 refund against the same THB 100 expense. Hold the first transaction open while the second attempts approval. After the first commits, the second should fail with `23514`, leaving one verified refund and a counter of 60. Discard the disposable fixture environment after that separate check.
