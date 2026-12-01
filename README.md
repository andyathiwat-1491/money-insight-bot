# Money Insight Bot

Money Insight Bot records real THB expenses from Discord and presents owner-scoped spending analytics in Streamlit. Discord events enter MongoDB Atlas, Python promotes them through a restricted PostgreSQL function, and the dashboard reads Supabase through the signed-in user's Auth session and RLS.

## Operational status

| Component | Status |
|---|---|
| Atlas database | Authenticated TLS access verified on the existing Free/M0 cluster. The Production queue was created and its validator and indexes verified. The existing three collections passed backup and isolated restore. The dedicated runtime account passed read-only TLS, privilege and index verification. |
| Supabase PostgreSQL | Production PostgreSQL 17.12 authentication, read-only access and application backup and isolated restore passed. Migrations 03/04 passed deployment verification. The restricted runtime login passed TLS, role switching and direct-access denial checks. |
| Discord ingestion | Implemented for one allowlisted Discord owner, application and guild. An isolated TEST owner submitted one real expense. Atlas, ETL, PostgreSQL ledger and transaction verification passed, including same-key replay. The independent read-only reconciliation passed, including zero pending TEST events and the unchanged MAIN baseline. The bot and recovery are stopped, with writes disabled. |
| Streamlit | Production Auth and owner-scoped PostgREST reads work. The live TEST screen is pending access to the mapped TEST Auth account. The last live sign-in resolved to a different owner. |

The Production entry points do not fall back to local or generated transaction data. Keep writes disabled while the rollout gates are pending. Each bot process uses one owner. The proposed one-expense smoke test requires a dedicated owner configuration and explicit approval. [Cloud smoke test](docs/production_cloud_smoke_test.md) [Production readiness runbook](docs/production_readiness.md)

## Install and run

Install with Python 3.13 in a virtual environment. Configure the Production values from `.env.example` in private storage. The Discord bot and dashboard are separate processes. Run preflight before starting ingestion. Keep the dashboard bound to loopback and use the user's own Supabase Auth credentials.

```powershell
python -m pip install -r requirements.txt
python -m services.mvp_cli preflight
# Start ingestion only after separate write approval: python -m discord_bot.bot
python -m streamlit run dashboard/app.py
```

Stop each process with Ctrl+C in its terminal. After writes are authorized, the bot checks the queue every five minutes in bounded batches. Use `python -m services.mvp_cli recover` for an operator-triggered retry after reviewing outstanding work. Recovery logs report counts and status without transaction details. The recovery loop is enabled only when writes are authorized. With writes disabled, stop any running bot process to ensure it cannot continue using older settings. The dashboard shows Bangkok date and category filters, Plotly charts, and searchable expenses. [Dashboard guide](docs/DASHBOARD.md)

The Production dashboard uses verified, processed THB expenses and refunds. Net reports use the refund's Bangkok booking date. Category charts use gross expenses, with refunds listed separately. The Windows daily report runner checks the owner and private recipient binding. Live delivery and an observed 23:59 trigger remain release gates. [Operations and verification](docs/production_operations.md)

Run offline regression tests with `python -B -m unittest discover -s tests`. Integration fixtures remain available for an isolated TEST environment. [TEST setup](docs/supabase_test_deployment.md)

## Production deployment sequence

1. Keep `SPENDING_PROD_WRITES_ENABLED=disabled`. Obtain the official Production API URL, Session Pooler hostname and CA from the approved Supabase project. The validator pins the reviewed project and pooler. Configure the absolute CA path. The PostgreSQL client enforces `verify-full`.
2. Review the existing baseline against `database/supabase/01_schema.sql` and `02_row_level_security.sql`. Rehearse migrations in a disposable PostgreSQL 17 cluster with synthetic Auth fixtures. Apply migration 03 only after operator approval and run `tests/database/check_discord_slash_deployment.sql` before migrating further. Migration 04 is **Production-only**. It adds the private replay ledger and wrapper and removes the writer's direct access to the older promotion routine. Keep TEST on migration 03. Rehearse the Production wrapper with `tests/database/test_production_discord_replay.sql` in the disposable cluster.
3. Provision `spending_discord_bot_prod` as `LOGIN NOINHERIT`, with database CONNECT as needed and membership in `spending_discord_expense_writer` using `ADMIN FALSE, INHERIT FALSE, SET TRUE`. Verify the login cannot access app tables, assume the definer role or call the underlying migration 03 function. Keep privileged credentials out of the bot and dashboard.
4. Provision the approved Discord actor's link to a Supabase Auth user and at least one owned category. Configure the Auth UUID and category IDs privately. The SQL wrapper locks the actor link and checks it against the expected owner. Drain pending events and review account links before changing the configured owner. Sign in to the dashboard with the user's own Supabase Auth credentials.
5. Provision the separate Atlas collection `spending_behavior.production_discord_events` with its default unique `_id` index, a non-sparse non-partial compound index on `{owner: 1, status: 1, retry_after: 1, _id: 1}`, and a TTL index on `{expires_at: 1}` with `expireAfterSeconds: 0`. Restrict the runtime Atlas user to collection-scoped find, insert, update and listIndexes. Atlas TTL deletion is asynchronous. Keep raw receipt processing outside this path.
6. Run `python -m services.mvp_cli preflight` in Production mode. It checks the PostgreSQL runtime identity and writer permissions and reads Atlas index metadata. Verify RLS with two synthetic Auth identities on an isolated system before enabling a live write. Enable the write gate only after approval, then verify one authorized synthetic expense across Discord, Atlas, Supabase and Streamlit.

## Idempotency and recovery

Atlas uses Discord application and interaction IDs as the event key. SQL uses the same pair as a private replay key and commits its ledger record alongside the structured row. Identical retries return the same transaction ID. Conflicting payloads or an owner mismatch are rejected. The ledger survives deletion of the structured row, so replay cannot recreate it. The ledger keeps the event IDs, a payload digest and a transaction UUID.

If SQL fails, or its commit cannot be confirmed, the Atlas event remains pending. Once writes are authorized, `python -m services.mvp_cli recover` processes a bounded batch and backs off failed events. It can reconcile a prior successful SQL commit if acknowledgment to Atlas failed. New ingress accepts events up to one day old. Uncommitted SQL events expire after seven days. Atlas retains raw events for at most the configured TTL window, plus any TTL processing delay. The work queue needs monitoring before wider rollout.

Use the existing Free tiers within verified storage, transfer and connection quotas. A wider rollout requires a separate review of capacity, uptime, account isolation and cost.
