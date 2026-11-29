# Discord expense persistence

Step 4.6.2 design for review. The bot continues to preview expenses until the persistence path is approved and deployed.

## What the repository supports today

| Component | Existing support and gaps |
| --- | --- |
| Discord | [The bot](../discord_bot/bot.py) registers `/help` and `/expense` in the development guild. `/expense` validates decimal text with [the expense service](../services/expense.py), accepts a free-text category, and replies ephemerally. It has no account linking or persistence. |
| PostgreSQL | [The schema](../database/supabase/01_schema.sql) already maps a unique nullable `public.users.discord_user_id` to a profile UUID backed by `auth.users.id`. Categories belong to an owner. The composite foreign key on transactions enforces that ownership. Transaction provenance currently requires a message ID and accepts only `receipt` or `manual_text`. There is no expense description column. |
| RLS | [Existing policies and grants](../database/supabase/02_row_level_security.sql) give authenticated users owner-scoped read access via `auth.uid()`. Transaction insert grants are column-scoped for the centralized service role, which can bypass RLS. |
| MongoDB | [Strict validators](../database/mongodb/setup_collections.py) require a lowercase owner UUID. Raw messages require a unique message ID, an attachment array, and either text or an attachment. A slash interaction needs its own collection and provenance type. Processing logs also restrict the source collection to the two existing raw collections. |

## Identity and account linking

Use the Supabase Auth UUID as the canonical owner in both databases. Keep the Discord user snowflake as a canonical digit string in `public.users.discord_user_id`. Check its unsigned 64-bit range and canonical form. Never convert it to, or accept it in place of, an Auth UUID. One dashboard account may link one Discord account and each Discord account may link only one dashboard account.

1. A signed-in dashboard user starts linking. The backend verifies the Supabase session and derives the UUID from it. Require recent authentication for linking, unlinking, and replacement. Create an opaque, single-use, short-lived challenge bound to that UUID and dashboard session, and store only its hash. Protect the dashboard flow against CSRF and rate-limit attempts.
2. The user submits the challenge through an ephemeral-response `/link` command in the allowlisted guild. The backend obtains the Discord actor from the authenticated interaction and records it against the challenge. Keep the challenge out of logs and raw-event storage. Reject expired or previously claimed challenges.
3. Show the Discord account to the initiating dashboard session and require explicit confirmation. In one PostgreSQL transaction, consume the challenge, enforce the one-to-one mapping, and write the link. Reject conflicts instead of transferring a link. Record a new opaque link generation on each successful link or unlink.
4. On unlink or account deletion, cancel pending work for the revoked link and clean up raw records per retention rules. Completed expenses remain owned by the account that submitted them, subject to account erasure. A relink requires a fresh challenge. Workers never assign an old event to a new owner. Serialize link revocation and expense promotion on the profile row and recheck the generation under lock before inserting.

## Centralized writer

- Keep the existing Discord Gateway transport. Run the bot adapter and writer in the same trusted backend process for beta. Build the internal event only from the gateway-delivered interaction. Check the expected application, allowlisted guild, command, and non-bot actor. Take the actor, interaction ID, and timestamp from Discord interaction metadata. Never accept a client-supplied owner UUID or expose a public writer endpoint. Future process separation requires authenticated service transport and replay protection.
- Resolve the active link server-side. Reject unlinked users with an ephemeral linking prompt. Validate the amount with the existing exact-decimal rules, from 0.01 through 999,999,999.99 THB with at most two decimal places. Set currency and transaction type server-side. Use owner-scoped autocomplete and revalidate the selected category UUID against the owner during promotion. Reject missing or foreign categories uniformly. Trim and cap descriptions at 200 characters and treat them as plain text.
- Insert a minimized raw event into a private MongoDB interaction collection after intake validation. Store original bounded command options, application and interaction IDs, guild ID, resolved owner UUID, link generation, server receipt time, Discord event time, and processing state. A trusted actor identifier may be retained only if needed for revalidation. Exclude interaction tokens, full envelopes, and unrelated profile metadata. Keep replay metadata separate from raw financial text where retention requires it. Apply rate limits and log only sanitized outcome codes and aggregate metrics.
- Key MongoDB intake uniquely by application and interaction ID. Use the same key in a private PostgreSQL promotion ledger with a unique constraint across owners. PostgreSQL claims the key and inserts the transaction in one database transaction. Use the durable MongoDB ObjectId as provenance, the Discord event time as a timezone-aware `occurred_at`, and `processed` and `verified` for accepted expenses. The existing generated Bangkok date and report trigger then apply.
- Bind the event key to the original owner, link generation, and immutable input. A retry for the same event reuses its original record and result. Conflicting metadata fails closed without revealing an existing owner's data. Different interaction IDs represent separate submissions even when the amounts and descriptions match.

## Sequence

```mermaid
sequenceDiagram
    actor User as Discord user
    participant Bot as Gateway bot
    participant Writer as Central writer
    participant SQL as Supabase PostgreSQL
    participant Mongo as MongoDB
    participant Worker as Recovery worker

    User->>Bot: Submit /expense
    Bot-->>User: Defer ephemeral reply
    Bot->>Writer: Trusted interaction metadata and options
    Writer->>SQL: Resolve active link and owner category
    Writer->>Mongo: Insert or fetch unique raw event
    Mongo-->>Writer: Acknowledge durable intake
    Writer->>SQL: Lock and recheck link, claim key, insert expense
    alt Commit confirmed
        SQL-->>Writer: Committed expense
        Writer->>Mongo: Mark promoted
        Writer-->>Bot: Saved
        Bot-->>User: Ephemeral confirmation
    else Commit failed or outcome unknown
        Writer-->>Bot: Accepted for processing
        Bot-->>User: Ephemeral pending status
        Worker->>Mongo: Lease pending event
        Worker->>SQL: Check ledger and retry same key if needed
        Worker->>Mongo: Reconcile status
    end
```

The pending branch applies to transient or ambiguous failures. A definitive validation or revoked-link rejection returns a sanitized failure and ends processing for that event.

## Partial failures and retention

| Failure | Recovery |
| --- | --- |
| MongoDB write fails or times out | Do not promote until durable intake is confirmed. Re-read by event key or retry the same insert. If intake cannot be confirmed, tell the user the submission status is unknown. Prompting a new command can create a second expense. |
| MongoDB succeeds, then PostgreSQL is unavailable or the worker crashes | Leave the event pending. A worker claims pending or expired leases atomically and retries with backoff. Lease expiry can allow overlapping work. The SQL uniqueness constraint still protects the ledger. |
| PostgreSQL commit response is lost or MongoDB status update fails | Look up the promotion ledger before treating the expense as failed. If committed, reconcile MongoDB without inserting again. Confirm a save only after a SQL commit or matching ledger record is confirmed. |
| Link revoked, account deleted, category removed, or conflicting payload | Fail closed and make the event terminal. If a matching ledger entry already exists, preserve the committed outcome internally and disclose it only to an authorized owner. Retain only sanitized failure metadata needed for operations. |

Separate transient retries from permanent failures. Alert on aged pending records and cap automated attempts before an operator reviews the same event key. If the Discord interaction expires before recovery, the dashboard is the source of truth. Avoid unsolicited follow-ups that expose expense details. Purge raw events on an approved short schedule after reconciliation and erase them on account deletion. Reconcile late intake that races deletion by sweeping orphaned owner UUIDs after the maximum in-flight intake window. Monitor and resolve stalled items before purging. Keep minimal deduplication records through the accepted replay window, including after raw payload erasure where allowed. Enforce a maximum age for new ingress and retain pending work independently of that limit so purging an old key cannot reopen it. Define and test deletion across both stores, including retries and backup retention.

## Permissions and required changes

- Reuse the existing Auth UUID foreign key, unique snowflake mapping, owner-category foreign key, transaction checks, and report trigger. Add private link challenges and link generation. Add dedicated slash provenance with an interaction ID and source type, conditional provenance constraints and uniqueness, and a bounded description column if descriptions are to appear in the dashboard. Preserve existing message provenance and indexes. Add the private promotion ledger and a transactional promotion entry point.
- Keep dashboard requests on the signed-in user's Supabase session so existing `auth.uid()` policies still govern reads. Do not grant authenticated users direct writes to identities, expense intake, or the ledger. The current self-profile policy allows users to read their own Discord ID. Narrow column access later if the dashboard has no use for it.
- Prefer a dedicated backend role with execution permission only on narrowly scoped operations for link lookup, linking, and promotion. If a privileged SQL function is used, use a restricted owner, fixed search path, schema-qualified names, and explicit execution grants. The current server role can cover existing permitted inserts during development, but its RLS bypass and broader grants make it a higher-risk fallback. Keep its credentials out of the browser and any independent bot frontend. Maintain owner checks in the writer even with privileged connections.
- Add the strict MongoDB interaction validator, unique event index, and pending-work index. Extend the processing log source allowlist if the writer uses it. Grant runtime access only to necessary operations on those collections and use a separate role for validator and index setup or retention jobs. Keep both databases private to the backend path.

## Minimal implementation plan

The [PostgreSQL-only proof of concept](discord_slash_migration_review.md) uses an execute-only backend writer and the transaction's unique event key. A durable promotion ledger that survives deletion and a link generation check are release requirements for group beta.

1. Approve link recovery rules, category setup for new beta users, consent and retention windows, and the writer's role before enabling writes.
2. Prepare migrations and validators for linking, slash provenance, and the ledger. Test grants and RLS with two synthetic users, plus anonymous and backend roles.
3. Implement `/link` and the dashboard confirmation flow, then the shared writer and recovery worker. Keep `/expense` in preview mode behind a feature flag until the write path passes tests.
4. Test concurrent duplicate delivery, ambiguous writes in both stores, a crash after SQL commit, category spoofing, unlink and relink races, dashboard isolation, deletion, and Bangkok midnight boundaries. Enable the beta for an allowlisted guild after review.

The principal beta risks are account mislinking, broad service credentials, duplicate user submissions after a pending reply, and raw financial data retained during recovery. Review these alongside the proposed schema and role changes before enabling persistence.
