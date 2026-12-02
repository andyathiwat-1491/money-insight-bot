"""Provision the separate receipt collection after Production review."""

import argparse

from pymongo import ASCENDING

from services.mvp import config
from services.production import setting
from services.production_queue import DATABASE, UUID_TEXT, atlas_client, validate_atlas_uri
from services.production_receipt import RECEIPT_COLLECTION


RECEIPT_FIELDS = {
    "_id": {"bsonType": "objectId"},
    "owner": {"bsonType": "string", "pattern": UUID_TEXT},
    "category": {"bsonType": "string", "pattern": UUID_TEXT},
    "amount": {"bsonType": "string", "pattern": r"^[0-9]{1,10}\.[0-9]{2}$"},
    "booked_at": {"bsonType": "string"},
    "expires_at": {"bsonType": "date"},
    "status": {"enum": ["pending", "committed"]},
    "transaction_id": {"bsonType": "string", "pattern": UUID_TEXT},
    **{name: {"bsonType": "string", "pattern": r"^[1-9][0-9]{0,19}$"}
       for name in ("actor", "application", "guild", "message_id", "attachment_id")},
    **{name: {"bsonType": "string", "pattern": r"^[a-f0-9]{64}$"}
       for name in ("image_sha256", "digest")},
}
RECEIPT_VALIDATOR = {"$jsonSchema": {
    "bsonType": "object", "additionalProperties": False,
    "required": [name for name in RECEIPT_FIELDS if name != "transaction_id"], "properties": RECEIPT_FIELDS,
    "oneOf": [
        {"properties": {"status": {"enum": ["pending"]}}, "not": {"required": ["transaction_id"]}},
        {"properties": {"status": {"enum": ["committed"]}}, "required": ["transaction_id"]},
    ],
}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.parse_args()
    settings = config()
    if settings.get("SPENDING_PROD_WRITES_ENABLED", "disabled") != "disabled":
        raise SystemExit("Close Production financial writes before provisioning.")
    uri = setting(settings, "MONGODB_PROD_OPERATOR_URI")
    validate_atlas_uri(uri, setting(settings, "MONGODB_PROD_HOST"))
    try:
        with atlas_client(uri) as client:
            database = client[DATABASE]
            existing = list(database.list_collections(filter={"name": RECEIPT_COLLECTION}))
            if existing and existing[0]["options"].get("validator") != RECEIPT_VALIDATOR:
                raise RuntimeError("Receipt collection already has a different validator.")
            if not existing:
                database.create_collection(RECEIPT_COLLECTION, validator=RECEIPT_VALIDATOR)
            collection = database[RECEIPT_COLLECTION]
            collection.create_index([("owner", ASCENDING), ("image_sha256", ASCENDING)],
                                    name="receipt_owner_image", unique=True)
            collection.create_index("expires_at", name="receipt_event_expiry", expireAfterSeconds=0)
    except Exception:
        raise SystemExit("Receipt provisioning did not complete. Review operator access and existing indexes.") from None
    print("Receipt queue and indexes provisioned. No receipt event was inserted.")


if __name__ == "__main__":
    main()
