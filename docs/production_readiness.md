# Production readiness

Keep `SPENDING_PROD_WRITES_ENABLED=disabled` during preparation and deployment. The recovery command uses the same write gate. Confirm the intended project, free-tier capacity, and scope of the synthetic Discord guild and Auth users before changing cloud resources.

## Isolated PostgreSQL 17 verification

Use a local copy of the PostgreSQL 17 tools and run:

```powershell
python -B scripts/verify_production_postgres.py "<postgresql-17-bin-directory>"
```

The runner initializes a fresh loopback-only cluster with a random SCRAM password. It applies schema 01 through migration 04 using a non-superuser deployment role with CREATEROLE, runs RLS, refund, replay and privilege checks, then restores a synthetic custom-format dump into a second database and reruns the replay and privilege checks. It uses a minimal synthetic Auth schema. Record the server version, migration checks and restore outcome. PostgreSQL 16 results do not satisfy this gate.

### Verification record for 29 November 2026

| Check | Result |
|---|---|
| PostgreSQL 17.12 on Windows | Schema 01 and 02 and migrations 03 and 04 applied with the non-superuser rehearsal deployer. |
| Isolated SQL assertions | RLS, refund integrity, duplicate replay, conflicting payload rejection, incorrect owner binding rejection, and replay after row deletion passed. |
| Isolated privilege audit | Restricted writer role switch passed. Neither the login nor writer had direct table or ledger access. The writer could execute the wrapper. API roles could not execute either promotion function or assume the writer or definer roles. |
| Synthetic recovery | A custom-format dump restored into a separate database in the disposable cluster. The fixture count, replay assertions and privilege audit passed after restore. |
| Cloud rollout | Production-specific connection and provisioning settings were unavailable for this run. The Production backup and restore, remote runtime privileges, Atlas queue, and Discord-to-Streamlit flow remain unverified. |

## Supabase migration and recovery gates

1. Verify the Production server major version, project identity and certificate with the approved TLS endpoint. Inspect the baseline schema, table and function owners, existing grants, role memberships, RLS policies, functions and migration history with a read-only session. Compare them with the checked-in baseline and resolve drift before applying changes.
2. Record a recoverable pre-change backup and the results of a restore on an isolated PostgreSQL 17 target. Verify required Auth bindings, application schema, rows, constraints, policy and role grants, and recovery ownership. Check whether the hosted plan provides the needed recovery coverage. Keep any logical export private and encrypted. Record recovery timing and expected data loss with the operator. The synthetic dump test demonstrates the procedure with fixtures.
3. Establish a maintenance window with no write or recovery workers. Apply only the missing reviewed migrations in order with stop-on-error. Each migration owns its transaction. Verify the schema immediately after each commit. If execution fails or commit status is unclear, inspect live state from a fresh read-only connection before retrying.
4. Verify the Production login over the Session Pooler with `verify-full`. Check that it has only the intended role memberships and can call the wrapper only after switching to the writer role. Check that neither the login nor the writer can read or mutate application tables or the replay ledger. Verify that API roles cannot execute the migration functions or assume either migration role. Confirm RLS is enabled and verify owner visibility with two separate synthetic Auth sessions.
5. If a committed deployment needs recovery, disable writes and stop the bot and recovery worker. Preserve pending Atlas events, the SQL replay ledger and any committed rows. Prefer a forward fix once an event has been promoted. Migration 03 has a guarded rollback procedure. Do not run it while migration 04 is installed. Rehearse and review a dependency-aware restore or forward fix before acting on Production. Reconcile Atlas and SQL by event identity before restarting workers. [Migration 03 rollback procedure](discord_slash_migration_review.md#rollback) · [PostgreSQL backup and restore](https://www.postgresql.org/docs/17/app-pgdump.html)

## Atlas queue and runtime user

In the approved existing Atlas cluster, create `spending_behavior.production_discord_events` with the setup operator account. Inspect existing indexes before creating anything. Preserve `_id_` and create these indexes if an equivalent index is absent:

| Key order | Options |
|---|---|
| `owner: 1, status: 1, retry_after: 1, _id: 1` | Ordinary compound index |
| `expires_at: 1` | TTL index with `expireAfterSeconds: 0` |

If an existing index conflicts, review its role and retention impact before changing it. Create a dedicated Atlas database user scoped to the approved cluster and grant a custom role with `find`, `insert`, and `update` on this collection alone. `find` permits listing this collection's indexes. Verify no inherited or built-in role broadens access, and restrict the Atlas IP access list to the approved runtime. Store the SRV URI in the runtime secret store. Use a separate operator account for collection and index changes. [Atlas custom roles](https://www.mongodb.com/docs/atlas/security-add-mongodb-roles/) · [MongoDB privilege actions](https://www.mongodb.com/docs/manual/reference/privilege-actions/)

## Synthetic end-to-end acceptance

After the privilege, backup and recovery gates pass, run the CLI preflight with the write gate still disabled. Confirm the scope of the approved synthetic user, category and guild, then use a bounded write-enable window to submit one synthetic Discord expense.

- Verify its Atlas event is promoted and exactly one matching THB expense appears through the owner's Streamlit session. Use a second synthetic session to confirm the same expense is absent.
- Check replay with the same event identity and payload. A second slash command generates a new interaction ID. Use the controlled recovery path for an identical replay and verify the structured row count stays at one.
- Rehearse an interruption after the SQL commit and before Atlas acknowledgment on an isolated target. Verify recovery acknowledges the pending event, returns the existing SQL identity and creates no extra row.
- Disable the write gate after the smoke test. Record the step outcomes and versions without publishing receipt data, event IDs, Auth IDs, endpoints, or credentials.
