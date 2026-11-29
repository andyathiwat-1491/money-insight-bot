# Database design

Supabase PostgreSQL stores normalized transactions and report data. MongoDB holds incoming Discord messages, receipt OCR results, and processing outcomes. The design covers spending activity without account balances.

## PostgreSQL relationships

In the diagram, PK means primary key and FK means foreign key. A crow's foot means many. Each Auth user can have one project profile. Every transaction, category, summary, and suggestion belongs to one profile.

```mermaid
erDiagram
    AUTH_USERS ||--o| USERS : "has a profile"
    USERS ||--o{ CATEGORIES : owns
    USERS ||--o{ TRANSACTIONS : records
    USERS ||--o{ DAILY_SUMMARIES : receives
    USERS ||--o{ SPENDING_INSIGHTS : receives
    USERS ||--o{ REPORT_REBUILD_STATE : tracks
    CATEGORIES o|--o{ TRANSACTIONS : classifies
    TRANSACTIONS o|--o{ TRANSACTIONS : "is refunded by"
    DAILY_SUMMARIES o|--o| SPENDING_INSIGHTS : "provides evidence for"

    USERS {
        uuid id PK,FK
        text discord_user_id UK
    }
    CATEGORIES {
        uuid user_id PK,FK
        uuid id PK
        text name
    }
    TRANSACTIONS {
        uuid user_id PK,FK
        uuid id PK
        uuid category_id FK
        uuid refunded_transaction_id FK
        timestamptz occurred_at
        date bangkok_date
        numeric amount
        text currency
        text transaction_type
        text mongo_source_id
    }
    DAILY_SUMMARIES {
        uuid user_id PK,FK
        date report_date PK
        text currency PK
        numeric net_spending
    }
    SPENDING_INSIGHTS {
        uuid user_id PK,FK
        date report_date PK,FK
        text evidence_currency FK
        text suggestion
        text evidence
    }
    REPORT_REBUILD_STATE {
        uuid user_id PK,FK
        date report_date PK
        bigint revision
        bigint built_revision
    }
```

Composite foreign keys keep category, refund, and summary references within the same owner. Each summary covers one currency on one Bangkok date. The insight's primary key allows one suggestion per owner and date, including on days with no transaction activity.

## From Discord to a transaction

| Raw record or input | PostgreSQL mapping |
| --- | --- |
| Verified Discord author ID | Look up `users.discord_user_id` to resolve `transactions.user_id`. |
| `raw_discord_messages` with text | Use source `manual_text` and the message's ObjectId as 24 lowercase hexadecimal characters in `mongo_source_id`. Copy `discord_message_id`. Assign stable zero-based indexes to parsed items. |
| `raw_receipt_extractions` candidate | Use source `receipt` and the extraction's ObjectId in `mongo_source_id`. Copy the Discord message ID, attachment ID, and candidate item index. |
| Parsed transaction time | Convert the resolved time to a timestamp with an offset. Interpret clearly local Thai times in Asia/Bangkok when the source context supports that assumption. PostgreSQL derives `bangkok_date` from the instant. |
| Parsed monetary fields | Convert Decimal128 or parsed text directly to Decimal and bind it as NUMERIC. Support THB, USD, and EUR with two decimal places and JPY with zero. Accept amounts greater than zero through 1,000,000,000 major units. Reject excess fractional digits, nonfinite values, and unsupported currencies. SQL uses NUMERIC without a scale modifier so its checks see the original numeric value. |
| Merchant or recipient, type, category | Store the counterparty and normalized type. Resolve the category hint against the owner's categories. |
| Transaction reference | Store an issuer-normalized reference and its namespace only where the namespace is known. A namespace must capture the issuer's reference scope, such as issuer and payment rail, with no raw account identifiers. |
| Processing outcome | Use the SQL processing status for normalization and the verification status for acceptance into reports. Keep attempts and unresolved raw fields in MongoDB. |
| Validated image bytes | Copy the backend-computed SHA-256 from the extraction to `source_image_sha256` for receipt rows. |

### Promotion contract

The centralized writer resolves the owner from a verified Discord sender, authenticated Supabase session, or a trusted server job tied to a previously verified owner. Read MongoDB by both that owner and the source ID. For a receipt, verify that the extraction points to a message with the same owner and Discord message ID, that the attachment ID appears on that message, and that the source hash was computed by the backend from that attachment's validated bytes. Fail closed on missing, expired, or mismatched provenance before a new promotion. The SQL source link can outlive the raw record after promotion.

Build inserts from an explicit allowlist. Candidate values may populate `occurred_at`, `amount`, `currency`, `counterparty`, `transaction_type`, and `transaction_reference` after validation. The writer supplies owner, category ID, reference namespace, source metadata, item index, both statuses, and the refund link after independent checks. Never accept model-supplied owner IDs, status overrides, hashes, or foreign keys. Keep raw text, OCR output, storage keys, model payloads, and error details in the raw tier. Use decimal arithmetic throughout, including report aggregation.

Keep unresolved candidates in MongoDB and use sanitized processing outcome codes. On retry, look up the existing SQL submission key before demanding a new raw record. An already-committed write can be acknowledged after raw expiration using the same authenticated owner and trusted submission identifiers. A missing SQL row still requires full source validation. Retry transient failures and deadlocks with the same item identity. If SQL commits and the MongoDB outcome update fails, reconcile the log on retry without inserting a second row. Treat validation errors and uniqueness conflicts from independent submissions as review outcomes, using a new transaction after rollback.

## Double counting and report rules

1. Retry a submission against the unique SQL key made from owner, Discord message ID, attachment ID if present, and stable item index. Preserve the index across retries and assign the same index to successive OCR passes over the same receipt item. When a retry finds an existing row, preserve verified values and resolve disagreements through review.
2. For resubmissions with a trustworthy issuer reference, the partial unique index allows only one verified row per owner, namespace, and reference. Normalize reference values consistently. If a reference is shared by multiple distinct events, use the namespace only when the issuer supplies a stable event-level discriminator. A uniqueness conflict during verification leaves the existing canonical row in place.
3. Look up the SHA-256 within the same owner in MongoDB and SQL. Matching hashes identify exact-byte reuploads, including across Discord messages or after raw data expires if the original reached SQL. Compare the individual items when one image contains multiple transactions. Cropped or re-encoded images can have different hashes.
4. Hold exact-reupload candidates and uncertain matches pending until compared with their counterparts, including captions that restate an attached receipt. Use currency, amount, time, type, and counterparty to find candidates and preserve independently verified purchases. Mark confirmed duplicate items `duplicate` and keep one verified row. Under READ COMMITTED, the single writer locks the user profile with `FOR NO KEY UPDATE` before candidate checks and keeps the lock through approval so concurrent submissions see earlier decisions.

Only processed and verified rows enter the report.

| Transaction type | Report treatment |
| --- | --- |
| `expense` | Adds to gross spending and the corresponding category chart. |
| `income` | Adds to the separate income total. |
| `savings` | Money set aside. Excluded from expense and income totals. |
| `internal_transfer` | Movement between the user's own accounts. Excluded from expense and income totals. |
| `refund` | Adds to the refund total on its own Bangkok date. Net spending equals expenses minus refunds and can be negative. |
| `wallet_top_up` | Movement into a wallet. Count the later purchase as the expense. An explicit fee can be entered as a distinct expense. |

### Refund lifecycle

Resolve the original verified expense before promoting a refund from MongoDB. The composite foreign key requires a same-owner, same-currency verified expense. In the same transaction as approval, the refund trigger updates and locks the original expense row. Its counter check rejects any approval that would bring the verified refund total above the expense amount. A failed approval rolls back both the status change and the counter update. The transaction writer cannot set this counter directly.

The same check blocks lowering the original amount below its verified refund total. The foreign key also protects the original type, currency, and verification status for as long as any linked refund record remains, including rejected and reversed records. To correct those original attributes, use a privileged, audited repair that resolves its dependent records first. Ordinary corrections can still change independent fields.

Rejected or duplicate refunds contribute zero. To void a previously verified refund, mark that row `reversed` with an audit outcome and recalculate its affected booking date. The trigger releases the original expense's refundable amount. A reversal here corrects the original record. It creates no negative refund or second spending entry. Charts show gross category spending and refunds separately, grouped by currency.

### Report snapshots and recalculation

At 23:59 Asia/Bangkok, publish an as-of snapshot of the current Bangkok date and label it with the actual calculation cutoff. Preserve the generated payload privately under a stable delivery key before delivery so retries reuse the same snapshot. The summary and insight tables hold the latest revision and are mutable. Later arrivals update those tables. An already delivered snapshot remains accurate for its original cutoff. Hold future-dated entries pending until their timestamp arrives.

An eligible transaction change increments the rebuild revision for each affected date in the same SQL transaction. A date correction marks the old and new Bangkok dates. A reversal or removal marks the date that previously contributed to reports.

The report worker uses one READ COMMITTED transaction per owner and date. Ensure the rebuild-state row exists, including at 23:59 for a day with no transactions. Lock that row with `FOR UPDATE` before reading or calculating any report data. Read the current revision under that lock. For an ordinary rebuild, skip if the revision is already built. For the scheduled snapshot, calculate as of the current read even when the date is clean. In one consistent transaction-data read, aggregate eligible events through the cutoff. Write all currency summaries and the one insight, remove stale summaries after fixing the insight reference, and set `built_revision` to the locked revision before committing. A concurrent transaction change that waits on the queue lock increments the revision after the rebuild, leaving the day pending again. Workers discard payloads calculated outside the lock. Publish only after commit.

Use one suggestion citing the relevant spending figure or pattern. On a day with insufficient data, use a data-collection suggestion grounded in the observed gap and leave its summary reference empty when there is no applicable currency.

## Access model

The schema enables RLS before granting dashboard access. Authenticated users can select only their own dashboard rows and have no rebuild-state access. Anonymous users have no grants. Route privileged writes from Discord, n8n, and the dashboard through one trusted backend. Keep its credential off clients, the model, and n8n. Scope every write by server-derived owner because `service_role` bypasses RLS. Service grants exclude direct edits to source identity, the refund counter, and the dirty revision. Ordinary transaction corrections update or reverse records instead of hard-deleting them. Restrict MongoDB access to the backend. [Supabase Row Level Security](https://supabase.com/docs/guides/database/postgres/row-level-security)

## Supabase test results

Results were reported on **22 November 2026 (Asia/Bangkok)**. The exact execution date was not supplied separately.

| Check | Observed result in the dedicated Supabase test project |
| --- | --- |
| PostgreSQL schema deployment | Passed. `01_schema.sql` and `02_row_level_security.sql` were deployed successfully. |
| Row Level Security integration tests | Passed. The test verified owner-only reads, cross-user isolation, anonymous access denial, and restrictions on direct writes and rebuild-state access. |
| Refund integrity tests | Passed all 15 single-session scenarios, including the refund cap, invalid links, protected expense edits, reversals, and counter consistency. |
| Concurrent refund testing | Pending. The two-session test has not been executed. |

Both integration test scripts used synthetic fixtures within transactions that ended in rollback. No test fixture data was retained.

## Test scenarios for implementation

Apply `01_schema.sql` before `02_row_level_security.sql` in an authorized test environment. Use synthetic fixtures.

| Scenario | Expected result |
| --- | --- |
| Excessive refunds | With a THB 100 expense and a THB 70 verified refund, approving another THB 40 fails. Reducing the expense to THB 60 or changing its currency or verified status fails. Reversing the THB 70 refund restores capacity. |
| Concurrent refunds | Have two independent SQL sessions approve THB 60 refunds against one THB 100 expense. Commit the first before releasing the second. Only one approval persists and the original's verified refund total is THB 60. |
| Refund target and status | Reject a cross-user, cross-currency, unverified or non-expense target. A valid linked pending or rejected refund contributes zero. |
| Duplicate receipts | Replay one Discord attachment, then upload identical bytes under a new message. The replay preserves one SQL item and the new upload is flagged for review. Similar independent purchases can both be verified. An identical hash from another owner is outside the lookup. |
| Internal transfers and savings | A THB 250 transfer and a THB 100 savings movement contribute zero to gross spending and income. |
| Wallet top-ups | A THB 500 top-up followed by a THB 120 purchase contributes THB 120 to gross spending. |
| Late arrival and date correction | Publish the 23:59 snapshot. Add a late transaction dated that day, then move it across Bangkok midnight. Verify both dates are marked, summaries are rebuilt, and the delivered snapshot is unchanged. Race two rebuild workers against a new correction and verify the latest revision remains pending or is reflected in the stored report. |
| Unauthorized cross-user access | An authenticated user cannot select another owner's rows or mutate financial data. Reject a cross-owner category or refund link, mismatched Mongo owner or attachment, and an attempted model-supplied owner override. |
| Monetary precision and midnight | Accept THB 12.34 and JPY 12. Reject THB 12.345, JPY 12.50, unsupported currency, nonfinite values, and amounts outside the range. A UTC instant of 17:00 falls on the next Bangkok date. Keep mixed currencies separate. |
