# MongoDB collection specifications

All collections use an immutable ObjectId `_id` with MongoDB's default unique index. Each document also requires `user_id`, a lowercase UUID string matching the Supabase profile ID, and `created_at` as a BSON date. An optional `expires_at` BSON date is legacy metadata on raw records and is used for automatic deletion only on opted-in disposable processing logs. The backend resolves ownership from a verified Discord account link before storing a message.

Translate the field rules below into strict, error-mode collection validators when deploying. Omit absent optional fields. Treat field names, identifiers, and raw content as private. Use BSON Decimal128 for parsed amounts.

## raw_discord_messages

| Field | BSON type | Rules |
| --- | --- | --- |
| `discord_message_id` | string | Required. Discord ID of 1–20 digits. |
| `text` | string | Optional. Original submitted text. |
| `attachments` | array of documents | Required. Each item has a string Discord `attachment_id` of 1–20 digits and optional private `storage_key` string. Attachment IDs must be distinct within the message. |

Require nonblank text or at least one attachment. Validate attachment size and actual image type before fetching it into private storage for processing. Keep storage keys opaque and avoid persisting signed URLs.

## raw_receipt_extractions

| Field | BSON type | Rules |
| --- | --- | --- |
| `message_id` | ObjectId | Required. References `raw_discord_messages._id` within the same user. |
| `discord_message_id`, `attachment_id` | string | Required. Discord IDs of 1–20 digits. Must match the parent submission. |
| `source_image_sha256` | string | Required. Exactly 64 lowercase hex characters. Compute SHA-256 over the original validated attachment bytes in the backend. |
| `status` | string | Required. One of `pending`, `extracted`, `needs_review`, `failed`. |
| `ocr_text` | string | Optional. Raw OCR output. |
| `candidates` | array of documents | Required. May be empty. Each item requires a distinct, nonnegative BSON int `item_index` that remains stable across retries. |

Optional candidate fields include `occurred_at` (BSON date only when resolved), `date_text` (string), `amount` (finite positive Decimal128), `currency` (three uppercase letters), `counterparty`, `transaction_type`, `category_hint`, and `transaction_reference` (strings). Preserve unresolved items for review. Keep one extraction document per attachment and record processing attempts in the logs. Apply supported currency, minor-unit, and amount limits again at promotion.

## processing_logs

| Field | BSON type | Rules |
| --- | --- | --- |
| `source_collection` | string | Required. One of `raw_discord_messages`, `raw_receipt_extractions`. |
| `source_id` | ObjectId | Required. Logical link to a source document owned by the same user. |
| `stage` | string | Required. One of `intake`, `ocr`, `parse`, `categorize`, `persist`. |
| `attempt` | int | Required. At least 1. |
| `status` | string | Required. One of `succeeded`, `needs_review`, `failed`. |
| `error_code` | string | Optional sanitized code from a controlled vocabulary. |

Record one outcome per stage attempt. Exclude message text, OCR output, account identifiers, and credentials.

Supported error codes are `INVALID_ATTACHMENT`, `SOURCE_MISMATCH`, `OCR_FAILED`, `PARSE_FAILED`, `CATEGORY_UNCERTAIN`, `DUPLICATE_CANDIDATE`, and `PERSIST_FAILED`. Omit the field when no code applies.

## Indexes and retention

| Collection | Index keys in order | Options |
| --- | --- | --- |
| `raw_discord_messages` | `discord_message_id: 1` | Unique |
| `raw_receipt_extractions` | `user_id: 1, discord_message_id: 1, attachment_id: 1` | Unique |
| `raw_receipt_extractions` | `user_id: 1, message_id: 1` | Parent lookup |
| `raw_receipt_extractions` | `user_id: 1, source_image_sha256: 1` | Exact-byte duplicate detection within one owner. Nonunique so every upload can retain its own provenance. |
| `processing_logs` | `user_id: 1, source_collection: 1, source_id: 1, stage: 1, attempt: 1` | Unique |
| `raw_receipt_extractions`, `processing_logs` | `user_id: 1, status: 1, created_at: -1` | Processing status and most recent items by owner |
| All three | `user_id: 1, created_at: -1` | Owner history and cleanup |
| `processing_logs` only | `expires_at: 1` | Optional TTL with `expireAfterSeconds: 0` |

MongoDB links are application-enforced. Query raw records by owner and identifier, and verify ownership and parent attachment membership before linking. Use restricted backend access and a separate retention policy for stored images. Handle raw records and images through the project's explicit erasure process. SQL provenance IDs can outlive erased MongoDB records.

Automatic expiration is off by default. Set `MONGODB_PROCESSING_LOG_TTL=true` in the local `.env` only after confirming that logs with an `expires_at` date are disposable. Existing logs with past dates can become eligible for deletion as soon as the index is created. Logs without an expiry date are retained. TTL deletes asynchronously and does not cascade. [MongoDB TTL indexes](https://www.mongodb.com/docs/manual/core/index-ttl/)

## Setup script

[`setup_collections.py`](setup_collections.py) loads `MONGODB_URI` and `MONGODB_DATABASE` from the workspace's local `.env` and requires the database name `spending_behavior`. The minimum setup actions are `listCollections` on that database and `listIndexes`, `createCollection`, `collMod`, and `createIndex` scoped to the three target collections where supported. Use a dedicated setup role. The script requires no document CRUD or drop privileges. A successful authentication ping establishes neither the effective grants nor their scope. [MongoDB privilege actions](https://www.mongodb.com/docs/manual/reference/privilege-actions/)

Before making changes, the setup checks all three collections for existing TTL settings. It stops if it finds TTL on either raw collection, or if logs have TTL outside the configured policy. A detected TTL policy remains active on the server until separately reviewed and removed. Changing the local opt-in flag alone cannot turn off an existing TTL index.

The setup creates missing collections, reconciles validator settings, and requests stable named indexes. Identical indexes are reused. Index conflicts or duplicate keys stop setup for review. Existing collections and indexes stay in place. The script issues no document writes. Setup can complete partially, so rerun after resolving a conflict. Strict validation applies to future inserts and updates. [MongoDB validator updates](https://www.mongodb.com/docs/manual/core/schema-validation/update-schema-validation/) · [MongoDB createIndexes](https://www.mongodb.com/docs/manual/reference/command/createindexes/)
