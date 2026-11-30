# Production operations

## Verified scope

- **PASS** One isolated TEST owner submitted one THB 1.00 Food expense through Discord. Atlas retained one committed event; the PostgreSQL ledger and transaction each contained one matching row. The already authorized replay of the original event returned the same result, and MAIN expense count and total stayed unchanged. Independent Auth sessions passed the bidirectional isolation check.
- **PASS** The TEST dashboard's owner-scoped read returned the expense. A live rendered TEST view requires separate observation.
- **NOT VERIFIED** Production delivery at 23:59 Asia/Bangkok. The checked-in n8n workflow targets a local summary endpoint without a Production data adapter. Do not schedule that workflow for Production. An owner-authenticated Production reporting path and observed delivery to an approved private destination are release gates.
- **NOT VERIFIED** Refund-adjusted dashboard reporting. The dashboard currently shows gross verified, processed THB expenses. It excludes transfers, savings, wallet top-ups and refunds from that gross figure. The schema separately enforces refund integrity. A refund belongs to its own Bangkok booking date.

The Discord description is retained in the private Atlas event and contributes to the replay digest. The current SQL wrapper does not copy it into a transaction description. Leave the identified TEST transaction and replay entry intact. The queue applies its configured TTL to the raw event.

## Starting and stopping

1. Use Python 3.13 and the checked-in requirements. Keep `SPENDING_PROD_WRITES_ENABLED=disabled` in persistent configuration. Configure the pinned Supabase API, Session Pooler, and absolute CA path. Use the publishable key for the dashboard and keep Auth passwords in the user's own session. Keep the Discord token and Atlas/PostgreSQL runtime credentials in private local storage. On Windows, use the current user's DPAPI store and load the values into only the intended child process. Never pass secrets on the command line.
2. Start the dashboard with `python -m streamlit run dashboard/app.py` and retain its loopback binding. Sign in with the intended owner's Supabase Auth account. Verify the page shows that owner's categories and the Bangkok reporting period. Use separate browser sessions for two-owner checks.
3. Run `python -m services.mvp_cli preflight` with the writer and queue credentials and the gate disabled. Verify application, guild, owner binding and owned category separately. Run only one `python -m discord_bot.bot` process per token, using one reviewed owner configuration. The commands are guild-scoped; restrict access to the approved actor. Start ingestion only after explicit authorization for the intended write scope.
4. Python promotes the event during slash-command handling. When writes are authorized, the same bot process schedules queue recovery every five minutes. Avoid starting a second recovery process while it runs. For an unclear result, first stop writes, inspect the original event key and reconcile Atlas status with the committed ledger and transaction. Use `python -m services.mvp_cli recover` only within separately authorized scope. Never submit a second slash command as a retry.
5. Stop the bot with Ctrl+C, confirm the bot and its recovery loop exited, and leave the persistent gate disabled. Stop Streamlit separately if needed. Before restarting, recheck process count, credential scope, pending events, and the write authorization. The one-event smoke guard is in memory, so never automatically restart an approved smoke process.

## Recovery and resource monitoring

Keep restricted logical backups and restore evidence outside Git and outside synced folders. Use compatible PostgreSQL 17 and MongoDB tools, verified TLS and authorized backup accounts. Restore into isolated local instances and check counts, constraints, functions, grants, RLS and queue indexes. A rescue action against Production requires separate approval after its impact has been reviewed.

Monitor the existing Atlas M0 and Supabase Free dashboards. The most recent observed sizes were 324 KB of 512 MB on Atlas and 0.027 GB of 0.5 GB on Supabase. Review storage, queue TTL, egress, logs and Auth quotas before increasing use. Keep the retry batch bounded and follow the existing free plans.
