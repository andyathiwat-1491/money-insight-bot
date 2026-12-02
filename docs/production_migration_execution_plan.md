# Production migrations 03 and 04

This is the operator procedure for a later approved deployment. Keep `SPENDING_PROD_WRITES_ENABLED=disabled` and stop Discord ingestion and recovery workers throughout the change. Do not run the TEST owner-linking script against Production.

## Owner onboarding evidence

The approved Production transaction committed one profile for the confirmed Auth owner, bound the verified Discord account, and inserted one owner-scoped `Food` category. The operator checked the verified foreign keys and uniqueness rules. Before commit and in a new read-only transaction afterward, the authenticated owner could see the expected profile and category and an authenticated session with a different subject UUID could see neither. No existing profile or category was updated.

The next approval is for migration 03 only. Before execution, recheck the live baseline, confirm the planned maintenance window and retain the verified recovery archive. Verify migration 03 after commit before requesting migration 04 approval. Keep the runtime login and write gate unchanged during both migration approval gates.

## Migration 03 preflight evidence

The live read-only catalog matched the verified backup. Counts matched the archived baseline plus one approved owner profile and one category. Required API roles, existing source constraint, RLS, owner uniqueness, refund trigger and report invalidation trigger passed. The operator could manage roles and the relevant objects. No conflicting migration columns, roles, policies, functions or indexes were present. No other session held locks on the affected application tables at inspection, and there were no prepared transactions. Recheck immediately before executing DDL because the observations are point-in-time.

The reviewed migration file matched the Git baseline. Its SHA-256 for the reviewed Windows copy is `0b729b1e80fee1f16aa71494d547d6a5dde2a1870a48708d1099055abe7bb0d0`.

## Migration 03 deployment evidence

The explicitly approved Migration 03 committed on Production after a new read-only application backup captured the completed owner onboarding. The isolated restore matched the Production data and catalog. The same Migration 03 statements passed the audit on the restore target, and rollback restored the baseline. The new backup checksum and owner-only access were verified.

Production post-commit read-only verification passed for the constraints, indexes, function owner and grants, RLS policies, existing triggers, and all application row fingerprints. The approved owner binding and category were unchanged. The authenticated owner could see the expected profile and category. An authenticated context with a different subject UUID could see neither. Migration 04 was not executed and application writes stayed disabled. The next approval gate is Migration 04 only.

## Gates before execution

1. Confirm the exact Production project, the pinned Session Pooler with `verify-full`, and the verified application archive and isolated restore. Record the baseline catalog checks, the caller's ability to manage roles and own the affected objects, and the absence of naming collisions.
2. Confirm the approved Discord user ID with the account owner and confirm the Auth UUID through that person's authenticated Supabase account or the Production Auth directory. Presence of both records alone does not prove common ownership. Use private operator input for IDs and category configuration.
3. Obtain explicit approval for Production DDL and for the specific owner-binding change. Establish a quiet maintenance window, close open writer sessions, and retain the verified backup and a sanitized baseline record.

## Deployment sequence

1. Run migration 03 as the verified operator in one session with `psql -X -v ON_ERROR_STOP=1` and the official TLS connection settings. The file opens its own transaction with a lock timeout. It adds nullable event columns, a provenance constraint that preserves existing receipt and manual-text requirements, a partial unique index, restricted roles and narrowly scoped policies. It does not rewrite existing transaction values or disable RLS.
2. From a fresh read-only session, verify the two NOLOGIN/NOINHERIT roles, policies, constraint and index validity, fixed function search path and effective grants. Compare the existing table owners, triggers and RLS policies with the baseline. Confirm that API roles cannot run the function or assume privileged roles and that the writer has no direct app-table access.
3. Only after those checks pass, apply migration 04 with the same stop-on-error procedure. Verify the restricted wrapper, unique replay key and private ledger, and confirm the writer lost direct execution of migration 03's function. Review role memberships again, including admin, inheritance and SET options.
4. Provision a dedicated `spending_discord_bot_prod` login only after both migrations verify. Create it initially with `NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`. Give it only the required database CONNECT and grant the writer role with `ADMIN FALSE, INHERIT FALSE, SET TRUE`. Set its password through psql's hidden `\password` prompt in the approved TLS session, then enable LOGIN. Store the password in a user-bound secret store and inject `SUPABASE_PROD_DB_PASSWORD` only into the runtime process. Verify its real Session Pooler login as `spending_discord_bot_prod.<project-ref>`. The operator account stays separate.
5. Link only the approved Auth UUID to the approved Discord ID in a separate reviewed transaction. Check that the Auth identity exists, the Discord ID is unclaimed by another profile and the profile has no different binding. Insert a missing profile or populate an empty link using parameterized SQL with the checks repeated inside the transaction. Require exactly one matching final binding, relying on the unique Discord ID constraint to reject competing claims. Verify every configured category UUID belongs to that Auth owner. Keep all IDs in protected runtime configuration.
6. Run the read-only Production runtime preflight with writes disabled and verify the owner's Supabase Auth session and cross-owner isolation. The smoke test stays gated on explicit authorization and isolation from genuine reports.

## Failure and recovery

If a statement fails, stop before the next migration. Confirm rollback and inspect catalog state from a fresh read-only session if commit status is unclear. After a committed change, preserve the Atlas queue, the replay ledger and existing transactions. Prefer a forward fix when any event may have been promoted. The migration 03 rollback guide is only a starting point for an independently reviewed pre-ingestion rollback when migration 04 is absent and no slash rows exist. Rehearse any committed-state recovery using the protected backup in an isolated environment before considering Production changes. [Existing rollback notes](discord_slash_migration_review.md#rollback)

The latest pre-Migration 03 recovery archive includes the completed owner onboarding. A restore from an earlier archive must preserve or reconcile the approved owner profile, Discord binding and category before resuming service.

## Migration 04 approval scope

The live read-only preflight verified Migration 03 and owner isolation and found no conflicting ledger, wrapper, runtime login, table locks or prepared transactions at inspection. A fresh protected backup captured the post-Migration 03 state. Its isolated restore matched the application data and catalog. On that restore, Migration 04 passed the ledger and grant audits, owner isolation, duplicate identity, conflicting digest, different owner and post-deletion replay checks. Rollback returned the database to the captured Migration 03 baseline.

Use the reviewed Migration 04 file only. The SHA-256 of the reviewed Windows copy is `993e02b483c63ebc6651b372c0cdbac092b19a188ad44d2b9ef6d139f955fe08`. Before the maintenance window, confirm a verified protected backup of the post-Migration 03 state and an isolated rollback to that state. Recheck the checksum, grants, owner binding and current lock and worker state immediately before the approved transaction.

Migration 04 creates a private replay ledger keyed by application and interaction ID, and a wrapper owned by the existing restricted definer. It fixes the function search path, grants the writer only wrapper execution and removes the writer's direct access to the Migration 03 routine. The wrapper validates the expected owner and writes the replay identity and structured expense in one SQL transaction. The ledger's stored digest distinguishes identical retries from conflicting payloads. Keep the existing application RLS policies in force.

Before commit, assert ledger ownership, key and digest constraints, index validity, function ownership and search path, exact EXECUTE grants, owner visibility and cross-owner denial. Compare application row fingerprints, existing policies and triggers. Repeat the read-only checks after commit. Exercise replay only on the isolated target while Production writes remain disabled. If the transaction fails, stop and verify rollback. If a committed change needs recovery, keep ingestion stopped and preserve the ledger and raw queue until reconciliation is complete.

After Migration 04 passes, provision and privately verify the separate PostgreSQL runtime login. Before enabling a bounded live smoke test, verify the restricted login, owner Auth session and runtime configuration, and agree on an expense that is excluded from genuine spending reports. Obtain separate authorization for that smoke test.

## Migration 04 deployment evidence

The approved Migration 04 committed on Production after the post-Migration 03 backup, checksum, live catalog, owner binding and lock checks passed. A fresh read-only transaction verified the empty replay ledger, composite unique primary key and digest constraint, definer ownership, fixed search path and restricted wrapper EXECUTE grants. The writer could no longer call the Migration 03 function directly. Existing application row fingerprints, policies, triggers and owner binding were unchanged, and the authenticated owner isolation check passed. Duplicate, conflicting and wrong-owner event processing was exercised in the isolated rehearsal only. No runtime login was provisioned and no Production ingestion or recovery worker was started.

## Separate runtime login approval

The live read-only writer preflight passed on PostgreSQL 17.12. The login name was unused, the operator could grant membership, the restricted writer and definer had no inherited memberships, and the writer had no direct table or schema creation privileges. The only callable application routine was the intended wrapper. The check distinguished the existing managed RLS event trigger from application routines. The recoverable archive checksum and owner-only permissions were rechecked. A separate Streamlit test using the real Auth endpoint returned HTTP 400 at sign-in, so the dashboard's owner-scoped reads and zero-expense UI remain unverified.

After the read-only role audit and a separate approval, use the existing Production operator to run only the following role changes in one transaction. Install the password using a SCRAM verifier generated locally inside that transaction. Keep the cleartext password in process memory and user-bound Windows DPAPI storage. Do not put either the password or verifier in the command line, repository or diagnostics.

```sql
BEGIN;
CREATE ROLE spending_discord_bot_prod NOLOGIN NOINHERIT
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT CONNECT ON DATABASE postgres TO spending_discord_bot_prod;
GRANT spending_discord_expense_writer TO spending_discord_bot_prod
    WITH ADMIN FALSE, INHERIT FALSE, SET TRUE;
-- Install the locally generated SCRAM verifier through the credential setup code.
ALTER ROLE spending_discord_bot_prod LOGIN;
-- Verify attributes, direct and PUBLIC-derived privileges, membership and the wrapper ACL.
COMMIT;
```

Rollback the transaction if any catalog or privilege assertion fails. After commit, connect as the new runtime login through the Session Pooler using `verify-full`. Check effective privileges before and after SET ROLE in a read-only transaction. Check the real original routine and all application tables are inaccessible, including column grants, and the intended wrapper is executable only after switching to the writer role. Read-only checks must not promote an event. If authentication or permissions fail after commit, leave the write gate disabled, stop, and review role containment before any additional change. Avoid granting database-wide read/write roles or changing shared PUBLIC privileges.

The approved runtime login committed with the exact reviewed role membership. Its user-bound DPAPI credential was reloaded in a separate process and authenticated through verified TLS. The real login and the switched writer were both denied direct application table reads and unauthorized role switches. Effective privileges allowed only the wrapper after switching. The initial verifier could not resolve schema-qualified routine names without schema USAGE. The verifier was repaired to resolve exact routine OIDs through the catalog, with no added grants, and the application writer check passed on the real runtime connection. No expense was submitted or worker started.
