# Production readiness

## Latest Production status

Migrations 03 and 04 are deployed. The restricted Atlas and PostgreSQL runtime credentials, MAIN/TEST bindings, and bidirectional Production Auth and RLS checks passed. An authorized one-expense TEST run passed across Discord, Atlas, ETL and Supabase, including a replay with the original key. MAIN totals were unchanged. The TEST dashboard data read passed. The bot and recovery process were stopped and the write gate is disabled. See the operations manual for current blockers and historical verification limits. [Production operations](production_operations.md)

The sections below retain earlier rollout and backup chronology. Use the current status above for the release decision.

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
| Isolated MongoDB 8.0.30 | With verified loopback TLS and SCRAM, the setup created and verified the queue. The restricted role listed indexes, inserted a synthetic event and acknowledged its commit. The server rejected malformed documents, duplicate keys, deletes, reads from another collection and index creation by the runtime role. Without the explicit collection-level `listIndexes` action, the runtime index check failed as expected. |
| Cloud rollout | Production-specific connection and provisioning settings were unavailable for this run. The Production backup and restore, remote runtime privileges, Atlas queue, and Discord-to-Streamlit flow remain unverified. |

## Supabase migration and recovery gates

1. Verify the Production server major version, project identity and certificate with the approved TLS endpoint. Inspect the baseline schema, table and function owners, existing grants, role memberships, RLS policies, functions and migration history with a read-only session. Compare them with the checked-in baseline and resolve drift before applying changes.
2. Record a recoverable pre-change backup and the results of a restore on an isolated PostgreSQL 17 target. Verify required Auth bindings, application schema, rows, constraints, policy and role grants, and recovery ownership. Check whether the hosted plan provides the needed recovery coverage. Keep any logical export private and encrypted. Record recovery timing and expected data loss with the operator. The synthetic dump test demonstrates the procedure with fixtures.
3. Establish a maintenance window with no write or recovery workers. Apply only the missing reviewed migrations in order with stop-on-error. Each migration owns its transaction. Verify the schema immediately after each commit. If execution fails or commit status is unclear, inspect live state from a fresh read-only connection before retrying.
4. Verify the Production login over the Session Pooler with `verify-full`. Check that it has only the intended role memberships and can call the wrapper only after switching to the writer role. Check that neither the login nor the writer can read or mutate application tables or the replay ledger. Verify that API roles cannot execute the migration functions or assume either migration role. Confirm RLS is enabled and verify owner visibility with two separate synthetic Auth sessions.
5. If a committed deployment needs recovery, disable writes and stop the bot and recovery worker. Preserve pending Atlas events, the SQL replay ledger and any committed rows. Prefer a forward fix once an event has been promoted. Migration 03 has a guarded rollback procedure. Do not run it while migration 04 is installed. Rehearse and review a dependency-aware restore or forward fix before acting on Production. Reconcile Atlas and SQL by event identity before restarting workers. [Migration 03 rollback procedure](discord_slash_migration_review.md#rollback) · [PostgreSQL backup and restore](https://www.postgresql.org/docs/17/app-pgdump.html)

## Cloud prerequisite checks

- **Supabase access and recovery:** Production PostgreSQL 17.12 authentication passed through the pinned Session Pooler with hostname and CA verification. A read-only logical backup of `public` and `spending_private` restored locally with matching catalog, indexes, constraints, functions, RLS policies, object ACLs and row counts for six application tables. This covered application data and the required Auth dependencies, with a minimal Auth fixture on restore. Managed Auth and effective Production role memberships remain outside this recovery check. The migration 03 and 04 promotion functions were absent in the captured snapshot.
- **Atlas access:** The existing authorized login authenticated over verified TLS against MongoDB 8.0. It could read each of the three application collections. This account has broader access than the queue-only role and is reserved for operator work.
- **Supabase recovery path:** Use PostgreSQL 17 `pg_dump` with a dedicated backup login, the verified Production CA, `verify-full`, and the direct endpoint or verified Session Pooler. Keep archives in protected local storage. Verify the server version and backup scope first. A separate PostgreSQL 17 restore must verify application schema and data, Auth dependencies, counts, constraints, functions, ownership, grants and RLS. Supabase recommends logical exports for Free projects. Its CLI ignores managed schemas such as `auth` by default, so account explicitly for the Auth dependencies of the chosen backup scope. [Supabase backups](https://supabase.com/docs/guides/platform/backups) · [Connection modes](https://supabase.com/docs/guides/database/connecting-to-postgres) · [Supabase CLI dump behavior](https://supabase.com/docs/reference/cli/global-flags)
- **Atlas recovery path:** Use the official Database Tools for a database-scoped logical dump and a compatible isolated local restore. Keep the archive, temporary tool credentials and restored data in access-restricted storage outside Git. Atlas documents an optional billed snapshot subscription for Free clusters in private preview. This project uses the logical backup path and did not enable cloud backup subscriptions. [Atlas backup options](https://www.mongodb.com/docs/atlas/backup-restore-cluster/) · [Free Cluster backups](https://www.mongodb.com/docs/atlas/backup/cloud-backup/free-cluster-backup/)
- **Atlas recovery evidence:** The official MongoDB Database Tools 100.20.1 produced a read-only logical archive of the actual application database. The archive restored into an isolated MongoDB 8.0.30 instance over verified TLS. All three restored collections matched the source document counts, collection options and index specifications. Source counts and metadata were checked before and after the dump. The archive and checksum are in owner-only local storage. The database-scoped logical archive does not provide point-in-time recovery and does not cover the absent Production event queue.
- **Deployment decision:** Migrations 03 and 04 remain on hold. Before Production DDL, review live migration dependencies and effective grants and verify owner and category bindings. Before enabling writes, also verify the hosted queue and a separate queue-only Atlas runtime role.

## Atlas queue and runtime user

Use a separate operator session with `MONGODB_PROD_HOST` set to the approved existing cluster and `MONGODB_PROD_OPERATOR_URI` injected by the private secret store. Keep this URI out of the bot and dashboard environment. The operator needs access to read the collection's metadata and indexes. Only the operator creating a fresh queue needs collection and index creation privileges.

```powershell
python -m database.mongodb.verify_production_queue
```

The default command reads only metadata. Use `--create` only for an absent queue on the approved existing tier, with writes disabled and backup readiness verified. It creates `spending_behavior.production_discord_events` with strict, error-mode validation. The validator requires BSON dates for retry and expiry, restricts the raw payload shape, and requires a structured transaction UUID only for committed events. It keeps `_id_` and creates:

| Key order | Options |
|---|---|
| `owner: 1, status: 1, retry_after: 1, _id: 1` | Ordinary compound index |
| `expires_at: 1` | TTL index with `expireAfterSeconds: 0` |

An existing collection with missing or mismatched metadata stops verification for review. A failed creation can leave a partially prepared collection. Verify its state before resuming and assess the effect of enabling TTL on existing documents. Create a dedicated Atlas database user scoped to the approved cluster and grant a custom role with `find`, `insert`, `update`, and `listIndexes` on this collection alone. The runtime needs the explicit `listIndexes` action for preflight. Verify no inherited or built-in role broadens access, and restrict the Atlas IP access list to the approved runtime. Store the SRV URI in the runtime secret store. Record both the operator validator check and the runtime preflight before enabling writes. [Atlas custom role actions](https://www.mongodb.com/docs/api/doc/atlas-admin-api-v2/operation/operation-creategroupcustomdbrolerole) · [MongoDB schema validation](https://www.mongodb.com/docs/manual/core/schema-validation/)

On 30 November 2026, the project owner confirmed that the existing Atlas cluster is Free/M0. The setup operator authenticated over verified TLS and created the missing Production queue. A read-only check confirmed the strict error-mode validator, unique default `_id` index, pending-event index and TTL index. The three existing collections retained their identities. The setup did not insert any events or change the cluster tier.

The database operator login is separate from the Atlas project identity required to provision database users. In Atlas **Database & Network Access → Custom Roles**, create a role with the four collection actions above and no inherited roles. Under **Database Users**, add a dedicated SCRAM user with that role only and restrict it to the existing Production cluster. Put its SRV URI in the private runtime secret store as `MONGODB_PROD_URI` and configure the corresponding hostname as `MONGODB_PROD_HOST`. The dedicated runtime account and its live privilege check remain pending. [Atlas database user setup](https://www.mongodb.com/docs/atlas/security-add-mongodb-users/)

Use `python -m database.mongodb.verify_production_queue --runtime` with the private runtime URI for a read-only check of its effective queue permissions and indexes. It rejects additional resources and broader privileges.

Recovery takes a bounded batch of pending events with retry times at or before the worker cutoff and expiry times after it. An unsuccessful attempt backs off for five minutes while the event is still pending and has no newer retry time. The SQL replay ledger remains authoritative if the SQL commit succeeded before Atlas acknowledgment.

## Owner binding and dashboard verification

Use the approved production operator session to review the link from the synthetic Discord actor to the Supabase Auth UUID and verify all configured categories belong to that owner. A previously linked actor, existing owner mismatch or category mismatch requires review before changing anything. Keep the mapping values in private configuration and do not use the TEST link script against Production. The runtime PostgreSQL login reaches the binding only through the reviewed wrapper. Verify the application's own Auth session through Streamlit with the publishable key, then verify that a separately signed-in synthetic user cannot see the expense.

## Synthetic end-to-end acceptance

After the privilege, backup and recovery gates pass, run the CLI preflight with the write gate still disabled. The Discord ingestion path currently supports a single allowlisted owner. Before a controlled cloud test, agree on a verified test-transaction exclusion or use an isolated Auth owner whose records are outside the genuine owner's reports. Obtain explicit authorization for the exact expense, approved actor, category and guild before enabling a bounded write window.

- Verify its Atlas event is promoted and exactly one matching THB expense appears through the owner's Streamlit session. Use a second synthetic session to confirm the same expense is absent.
- Check replay with the same event identity and payload. A second slash command generates a new interaction ID. Use the controlled recovery path for an identical replay and verify the structured row count stays at one.
- Rehearse an interruption after the SQL commit and before Atlas acknowledgment on an isolated target. Verify recovery acknowledges the pending event, returns the existing SQL identity and creates no extra row.
- Disable the write gate after the smoke test. Record the step outcomes and versions without publishing receipt data, event IDs, Auth IDs, endpoints, or credentials.
