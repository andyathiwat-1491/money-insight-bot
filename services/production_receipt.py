"""Persist explicitly confirmed receipt expenses through a dedicated cloud writer."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from uuid import UUID

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from services.expense import parse_expense_amount
from services.mvp import DuplicateReceiptError, StoreError
from services.production import POOLER_HOST, PROJECT_REF, setting, snowflake
from services.production_queue import DATABASE, atlas_client, validate_atlas_uri


RECEIPT_COLLECTION = "production_receipt_events"


@dataclass(frozen=True)
class ConfirmedReceipt:
    actor: int
    application: int
    guild: int
    message_id: int
    attachment_id: int
    image_sha256: str
    booked_at: datetime
    amount: Decimal
    category: UUID


def save_production_receipt(settings: dict[str, str], receipt: ConfirmedReceipt) -> str:
    """Reserve the owner/image in Atlas, promote it, and acknowledge the SQL commit."""
    if settings.get("SPENDING_PROD_RECEIPT_WRITES_ENABLED") != "1":
        raise StoreError("Production receipt writes are disabled.")
    actor = snowflake(settings, "DISCORD_PROD_OWNER_ID")
    application = snowflake(settings, "DISCORD_PROD_APPLICATION_ID")
    guild = snowflake(settings, "DISCORD_PROD_GUILD_ID")
    if (receipt.actor, receipt.application, receipt.guild) != (actor, application, guild):
        raise StoreError("Receipt source did not match the configured owner and Discord application.")
    if (not re.fullmatch(r"[a-f0-9]{64}", receipt.image_sha256)
            or not all(0 < value < 2**64 for value in (receipt.message_id, receipt.attachment_id))
            or receipt.booked_at.utcoffset() is None):
        raise StoreError("Receipt provenance or booking time is invalid.")
    if receipt.booked_at > datetime.now(timezone.utc) + timedelta(minutes=2):
        raise StoreError("Receipt booking time cannot be in the future.")
    owner = str(UUID(setting(settings, "SUPABASE_PROD_OWNER_UUID")))
    amount = parse_expense_amount(format(receipt.amount, "f"))
    event = {
        "owner": owner,
        "image_sha256": receipt.image_sha256,
        "actor": str(actor),
        "application": str(application),
        "guild": str(guild),
        "message_id": str(receipt.message_id),
        "attachment_id": str(receipt.attachment_id),
        "booked_at": receipt.booked_at.astimezone(timezone.utc).isoformat(),
        "amount": f"{amount:.2f}",
        "category": str(receipt.category),
    }
    digest = receipt_digest(event)
    key = {"owner": owner, "image_sha256": receipt.image_sha256}
    uri = setting(settings, "MONGODB_PROD_RECEIPT_URI")
    validate_atlas_uri(uri, setting(settings, "MONGODB_PROD_HOST"))
    ca = Path(setting(settings, "SUPABASE_PROD_DB_CA"))
    if not ca.is_absolute() or not ca.is_file():
        raise StoreError("Configure the approved Supabase CA.")
    password = setting(settings, "SUPABASE_PROD_RECEIPT_DB_PASSWORD")

    with atlas_client(uri) as client:
        queue = client[DATABASE][RECEIPT_COLLECTION]
        try:
            saved = queue.find_one_and_update(
                key, {"$setOnInsert": {**event, "_id": ObjectId(), "digest": digest, "status": "pending",
                                      "expires_at": datetime.now(timezone.utc) + timedelta(days=8)}},
                upsert=True, return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            saved = queue.find_one(key)
        if not saved:
            raise StoreError("Could not reserve the receipt.")
        original = {name: saved.get(name) for name in event}
        if saved.get("digest") != receipt_digest(original):
            raise StoreError("Could not verify the existing receipt event.")
        new_upload = any(original[name] != event[name] for name in ("message_id", "attachment_id"))
        if saved["status"] == "committed" and new_upload:
            raise DuplicateReceiptError("This receipt image has already been saved.")
        if any(original[name] != event[name] for name in event if name not in {"message_id", "attachment_id"}):
            raise StoreError("This image already has a receipt event with different details.")
        # A re-upload can retry a pending event, but retains the first upload's provenance.
        digest = saved["digest"]
        if saved["status"] == "committed":
            return str(UUID(saved["transaction_id"]))

        import psycopg

        with psycopg.connect(
            host=POOLER_HOST, port=5432, dbname="postgres",
            user=f"spending_receipt_runtime.{PROJECT_REF}", password=password,
            sslmode="verify-full", sslrootcert=str(ca), gssencmode="disable", connect_timeout=5,
        ) as connection:
            connection.execute("SET LOCAL ROLE spending_receipt_writer")
            try:
                result = connection.execute(
                    "SELECT spending_private.promote_production_receipt(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (str(actor), UUID(owner), receipt.category, receipt.booked_at, amount, str(saved["_id"]),
                     original["message_id"], original["attachment_id"], receipt.image_sha256, digest),
                ).fetchone()
            except psycopg.errors.InvalidParameterValue as error:
                if error.diag.message_primary == "Receipt image already saved with different details.":
                    raise DuplicateReceiptError("This receipt image has already been saved.") from None
                raise
            transaction_id = str(UUID(str(result[0])))
        queue.update_one({"_id": saved["_id"], "digest": digest},
                         {"$set": {"status": "committed", "transaction_id": transaction_id}})
        return transaction_id


def receipt_digest(event: dict[str, str | None]) -> str:
    return sha256(json.dumps(event, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
