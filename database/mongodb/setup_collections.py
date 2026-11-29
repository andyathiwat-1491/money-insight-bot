"""Provision the raw-data collections in the configured development database."""

import logging
import warnings
from pathlib import Path
from typing import Any

from bson.decimal128 import Decimal128
from dotenv import dotenv_values
from pymongo import ASCENDING, DESCENDING, IndexModel, MongoClient
from pymongo.database import Database
from pymongo.errors import ConfigurationError, ConnectionFailure, OperationFailure

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
DATABASE_NAME = "spending_behavior"
DISCORD_ID = {"bsonType": "string", "pattern": r"\A[0-9]{1,20}\z"}
OBJECT_ID = {"bsonType": "objectId"}
DATE = {"bsonType": "date"}
TEXT = {"bsonType": "string"}
BASE_FIELDS = {
    "_id": OBJECT_ID,
    "user_id": {
        "bsonType": "string",
        "pattern": r"\A[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\z",
    },
    "created_at": DATE,
}


def object_schema(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {
        "bsonType": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": list(required),
    }


def distinct_item_field(array_field: str, item_field: str) -> dict[str, Any]:
    array = f"${array_field}"
    return {
        "$expr": {
            "$cond": [
                {"$isArray": array},
                {
                    "$eq": [
                        {"$size": array},
                        {
                            "$size": {
                                "$setUnion": [
                                    {
                                        "$map": {
                                            "input": array,
                                            "as": "item",
                                            "in": f"$$item.{item_field}",
                                        }
                                    },
                                    [],
                                ]
                            }
                        },
                    ]
                },
                False,
            ]
        }
    }


ATTACHMENT = object_schema({"attachment_id": DISCORD_ID, "storage_key": TEXT}, "attachment_id")
CANDIDATE = object_schema(
    {
        "item_index": {"bsonType": "int", "minimum": 0},
        "occurred_at": DATE,
        "date_text": TEXT,
        "amount": {
            "bsonType": "decimal",
            "minimum": Decimal128("0"),
            "exclusiveMinimum": True,
            "maximum": Decimal128("9." + "9" * 33 + "E+6144"),
        },
        "currency": {"bsonType": "string", "pattern": r"\A[A-Z]{3}\z"},
        "counterparty": TEXT,
        "transaction_type": TEXT,
        "category_hint": TEXT,
        "transaction_reference": TEXT,
    },
    "item_index",
)

MESSAGE_SCHEMA = object_schema(
    {
        **BASE_FIELDS,
        "expires_at": DATE,
        "discord_message_id": DISCORD_ID,
        "text": TEXT,
        "attachments": {"bsonType": "array", "items": ATTACHMENT},
    },
    *BASE_FIELDS,
    "discord_message_id",
    "attachments",
)
MESSAGE_SCHEMA["anyOf"] = [
    {"required": ["text"], "properties": {"text": {"pattern": r"\S"}}},
    {"properties": {"attachments": {"minItems": 1}}},
]

VALIDATORS = {
    "raw_discord_messages": {
        "$and": [{"$jsonSchema": MESSAGE_SCHEMA}, distinct_item_field("attachments", "attachment_id")]
    },
    "raw_receipt_extractions": {
        "$and": [
            {
                "$jsonSchema": object_schema(
                    {
                        **BASE_FIELDS,
                        "expires_at": DATE,
                        "message_id": OBJECT_ID,
                        "discord_message_id": DISCORD_ID,
                        "attachment_id": DISCORD_ID,
                        "source_image_sha256": {"bsonType": "string", "pattern": r"\A[0-9a-f]{64}\z"},
                        "status": {"enum": ["pending", "extracted", "needs_review", "failed"]},
                        "ocr_text": TEXT,
                        "candidates": {"bsonType": "array", "items": CANDIDATE},
                    },
                    *BASE_FIELDS,
                    "message_id", "discord_message_id", "attachment_id",
                    "source_image_sha256", "status", "candidates",
                )
            },
            distinct_item_field("candidates", "item_index"),
        ]
    },
    "processing_logs": {
        "$jsonSchema": object_schema(
            {
                **BASE_FIELDS,
                "expires_at": DATE,
                "source_collection": {"enum": ["raw_discord_messages", "raw_receipt_extractions"]},
                "source_id": OBJECT_ID,
                "stage": {"enum": ["intake", "ocr", "parse", "categorize", "persist"]},
                "attempt": {"bsonType": "int", "minimum": 1},
                "status": {"enum": ["succeeded", "needs_review", "failed"]},
                "error_code": {
                    "enum": [
                        "INVALID_ATTACHMENT", "SOURCE_MISMATCH", "OCR_FAILED", "PARSE_FAILED",
                        "CATEGORY_UNCERTAIN", "DUPLICATE_CANDIDATE", "PERSIST_FAILED",
                    ]
                },
            },
            *BASE_FIELDS,
            "source_collection", "source_id", "stage", "attempt", "status",
        )
    },
}

COMMON_INDEXES = [
    IndexModel([("user_id", ASCENDING), ("created_at", DESCENDING)], name="owner_history"),
]
LOG_TTL_INDEX = IndexModel([("expires_at", ASCENDING)], name="document_expiry", expireAfterSeconds=0)
COLLECTION_INDEXES = {
    "raw_discord_messages": [
        IndexModel([("discord_message_id", ASCENDING)], name="discord_message_unique", unique=True),
    ],
    "raw_receipt_extractions": [
        IndexModel(["user_id", "discord_message_id", "attachment_id"],
                   name="owner_message_attachment_unique", unique=True),
        IndexModel(["user_id", "message_id"], name="owner_parent_message"),
        IndexModel(["user_id", "source_image_sha256"], name="owner_image_hash"),
        IndexModel([("user_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)],
                   name="owner_status_history"),
    ],
    "processing_logs": [
        IndexModel(["user_id", "source_collection", "source_id", "stage", "attempt"],
                   name="owner_source_stage_attempt_unique", unique=True),
        IndexModel([("user_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)],
                   name="owner_status_history"),
    ],
}


class RetentionConflict(Exception):
    """Existing automatic expiration is outside the configured retention policy."""


def inspect_collection(database: Database, name: str, allow_log_ttl: bool) -> dict[str, Any] | None:
    info = next(database.list_collections(filter={"name": name}), None)
    if info is None:
        return None
    if info["type"] != "collection":
        raise ValueError("Unexpected namespace type")
    if "expireAfterSeconds" in info.get("options", {}):
        raise RetentionConflict(name)
    for index in database[name].list_indexes():
        if "expireAfterSeconds" not in index:
            continue
        if not (
            allow_log_ttl
            and name == "processing_logs"
            and index["name"] == "document_expiry"
            and list(index["key"].items()) == [("expires_at", ASCENDING)]
            and index["expireAfterSeconds"] == 0
            and "partialFilterExpression" not in index
        ):
            raise RetentionConflict(name)
    return info


def setup_collection(
    database: Database, name: str, info: dict[str, Any] | None, allow_log_ttl: bool
) -> None:
    settings = {
        "validator": VALIDATORS[name],
        "validationLevel": "strict",
        "validationAction": "error",
    }
    if info is None:
        try:
            database.command("create", name, **settings)
        except OperationFailure as error:
            if error.code != 48:  # NamespaceExists after a concurrent create.
                raise
            info = inspect_collection(database, name, allow_log_ttl)
            if info is None:
                raise

    if info is not None:
        options = info.get("options", {})
        if any(options.get(key) != value for key, value in settings.items()):
            database.command("collMod", name, **settings)

    indexes = COMMON_INDEXES + COLLECTION_INDEXES[name]
    if allow_log_ttl and name == "processing_logs":
        indexes.append(LOG_TTL_INDEX)
    database[name].create_indexes(indexes)


def main() -> int:
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    try:
        config = dotenv_values(ENV_FILE, interpolate=False)
        uri = config.get("MONGODB_URI") or ""
        log_ttl = config.get("MONGODB_PROCESSING_LOG_TTL", "false")
        if log_ttl not in {"true", "false"}:
            print("Setup failed: processing log TTL must be set to true or false.")
            return 1
        allow_log_ttl = log_ttl == "true"
        if config.get("MONGODB_DATABASE") != DATABASE_NAME or not uri.startswith(
            ("mongodb+srv://", "mongodb://")
        ):
            print("Setup failed: local MongoDB configuration is missing or invalid.")
            return 1

        with MongoClient(
            uri,
            tls=True,
            tlsAllowInvalidCertificates=False,
            tlsAllowInvalidHostnames=False,
            connectTimeoutMS=5_000,
            serverSelectionTimeoutMS=5_000,
        ) as client:
            database = client[DATABASE_NAME]
            existing = {name: inspect_collection(database, name, allow_log_ttl) for name in VALIDATORS}
            for name, info in existing.items():
                setup_collection(database, name, info, allow_log_ttl)
                print(f"Ready: {name}")
    except RetentionConflict as error:
        print(f"Setup stopped: unexpected TTL on {error.args[0]}. Existing expiration remains active.")
        return 1
    except OperationFailure as error:
        category = {
            13: "insufficient setup permissions",
            18: "authentication rejected",
            85: "index options conflict",
            86: "index specification conflict",
            11000: "duplicate keys prevent unique index creation",
        }.get(error.code, "server rejected the setup operation")
        print(f"Setup failed: {category}.")
        return 1
    except (ConfigurationError, ConnectionFailure, OSError, ValueError):
        print("Setup failed: connection, configuration, or namespace error.")
        return 1
    except Exception:
        print("Setup failed: unexpected setup error.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
