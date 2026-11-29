# Money Insight Bot

Money Insight Bot is a DADS5001 project for recording THB expenses from Discord and reviewing owner-scoped spending in Streamlit.

## Architecture and status

| Mode | Storage and purpose |
|---|---|
| Preview | Validate Discord expense input without saving it. |
| Demo | Local SQLite, receipt OCR and Streamlit. Use synthetic data. |
| TEST | Existing restricted MongoDB and Supabase integration for a synthetic owner. |
| Production | Discord slash events enter an Atlas queue. Python promotes them through a restricted PostgreSQL function. Streamlit reads Supabase through the signed-in user's Auth session and RLS. |

Production is scoped to one allowlisted Discord owner, application and guild. Receipt OCR, Discord summaries and scheduled reporting are outside this cloud path. The dashboard is loopback-only. Cloud connectivity has been verified separately by authenticated Atlas ping and a manual Supabase SQL query. The Production runtime login, schema deployment and live cloud write flow still require verification. Keep writes disabled until those checks pass.

On 29 November 2026, an isolated PostgreSQL 17.12 rehearsal passed schema 01 through migration 04, RLS and privilege checks, replay and refund assertions, and a synthetic dump and restore. Production backup and restore verification, Atlas queue and credential provisioning, and live end-to-end testing remain pending. See the [Production readiness runbook](docs/production_readiness.md) for the command, evidence and deployment gates.

The existing Atlas connection passed authenticated TLS checks. A logical backup of the three existing application collections restored locally with matching counts, collection options and indexes. The hosted Production queue is still absent, and its separate runtime login is pending. The pinned Supabase pooler passed TLS certificate verification. Production PostgreSQL login, schema inspection, backup and restore remain pending. [Cloud prerequisite checks](docs/production_readiness.md#cloud-prerequisite-checks)

## Local setup and tests

Use Python 3.13 in a virtual environment. Install `requirements.txt` and copy `.env.example` to a private local `.env`. Start in preview, then configure the chosen mode. Never commit local settings, certificates, receipt images, transaction databases or generated reports.

```powershell
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests
python -m discord_bot.bot
python -m streamlit run dashboard/app.py
```

The Discord bot and dashboard are separate processes. Use the [demo instructions](docs/DEMO_MANUAL_TH.md) for SQLite and the [TEST deployment notes](docs/supabase_test_deployment.md) for isolated TEST setup.

## Dashboard

Explore spending in six views with Bangkok date and category filters, interactive Plotly charts, and a searchable transaction history. The screenshot uses synthetic Demo data. [Dashboard guide](docs/DASHBOARD.md)

![Money Insight overview with synthetic THB expenses](docs/images/dashboard-overview.png)

## Production deployment sequence

1. Keep `SPENDING_PROD_WRITES_ENABLED=disabled`. Obtain the official Production API URL, Session Pooler hostname and CA from the approved Supabase project. The validator pins the reviewed project and pooler. Configure the absolute CA path. The PostgreSQL client enforces `verify-full`.
2. Review the existing baseline against `database/supabase/01_schema.sql` and `02_row_level_security.sql`. Rehearse migrations in a disposable PostgreSQL 17 cluster with synthetic Auth fixtures. Apply migration 03 only after operator approval and run `tests/database/check_discord_slash_deployment.sql` before migrating further. Migration 04 is **Production-only**. It adds the private replay ledger and wrapper and removes the writer's direct access to the older promotion routine. Keep TEST on migration 03. Rehearse the Production wrapper with `tests/database/test_production_discord_replay.sql` in the disposable cluster.
3. Provision `spending_discord_bot_prod` as `LOGIN NOINHERIT`, with database CONNECT as needed and membership in `spending_discord_expense_writer` using `ADMIN FALSE, INHERIT FALSE, SET TRUE`. Verify the login cannot access app tables, assume the definer role or call the underlying migration 03 function. Keep privileged credentials out of the bot and dashboard.
4. Provision the approved Discord actor's link to a Supabase Auth user and at least one owned category. Configure the Auth UUID and category IDs privately. The SQL wrapper locks the actor link and checks it against the expected owner. Drain pending events and review account links before changing the configured owner. Sign in to the dashboard with the user's own Supabase Auth credentials.
5. Provision the separate Atlas collection `spending_behavior.production_discord_events` with its default unique `_id` index, a non-sparse non-partial compound index on `{owner: 1, status: 1, retry_after: 1, _id: 1}`, and a TTL index on `{expires_at: 1}` with `expireAfterSeconds: 0`. Restrict the runtime Atlas user to collection metadata, find, insert and update. Atlas TTL deletion is asynchronous. Keep raw receipt processing outside this path.
6. Run `python -m services.mvp_cli preflight` in Production mode. It checks the PostgreSQL runtime identity and writer permissions and reads Atlas index metadata. Verify RLS with two synthetic Auth identities on an isolated system before enabling a live write. Enable the write gate only after approval, then verify one authorized synthetic expense across Discord, Atlas, Supabase and Streamlit.

## Idempotency and recovery

Atlas uses Discord application and interaction IDs as the event key. SQL uses the same pair as a private replay key and commits its ledger record alongside the structured row. Identical retries return the same transaction ID. Conflicting payloads or an owner mismatch are rejected. The ledger survives deletion of the structured row, so replay cannot recreate it. The ledger keeps the event IDs, a payload digest and a transaction UUID.

If SQL fails, or its commit cannot be confirmed, the Atlas event remains pending. Once writes are authorized, `python -m services.mvp_cli recover` processes a bounded batch and backs off failed events. It can reconcile a prior successful SQL commit if acknowledgment to Atlas failed. New ingress accepts events up to one day old. Uncommitted SQL events expire after seven days. Atlas retains raw events for at most the configured TTL window, plus any TTL processing delay. The work queue needs monitoring before wider rollout.

Use the existing hosted tiers for a small demonstration and check database storage, transfer, connection quotas and inactivity pauses before scheduling it. Plan for separate approval before upgrading or enabling services that incur charges.
