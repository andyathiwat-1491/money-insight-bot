"""Exercise deployed MongoDB validators with disposable synthetic fixtures."""

import hashlib
import logging
import runpy
import secrets
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from bson import ObjectId
from bson.decimal128 import Decimal128
from dotenv import dotenv_values
from pymongo import MongoClient, ReadPreference, WriteConcern
from pymongo.database import Database
from pymongo.errors import ConnectionFailure, OperationFailure

ROOT = Path(__file__).resolve().parents[2]
DATABASE = "spending_behavior"
MESSAGES = "raw_discord_messages"
RECEIPTS = "raw_receipt_extractions"
LOGS = "processing_logs"
SCENARIOS = (
    "Required indexes",
    "Insert valid documents",
    "Read inserted documents",
    "Update allowed processing fields",
    "Reject invalid documents",
    "Reject duplicate message identifier",
    "Delete only test documents and verify cleanup",
)


class TestFailure(Exception):
    """A test assertion with a fixed, non-sensitive description."""


def error_category(error: Exception) -> str:
    if isinstance(error, TestFailure):
        return str(error)
    if isinstance(error, ConnectionFailure):
        return "connection unavailable or timed out"
    if isinstance(error, OperationFailure):
        return {
            13: "insufficient permissions",
            18: "authentication rejected",
            121: "document rejected by validator",
            11000: "duplicate key",
        }.get(error.code, "MongoDB rejected the operation")
    return "unexpected local or driver error"


def synthetic_discord_id() -> str:
    # Above the unsigned 64-bit range used by Discord IDs.
    return str(90_000_000_000_000_000_000 + secrets.randbelow(10**19))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise TestFailure(message)


def verify_indexes(database: Database, setup: dict[str, Any]) -> None:
    for name in (MESSAGES, RECEIPTS, LOGS):
        actual = {index["name"]: index for index in database[name].list_indexes()}
        require(
            list(actual.get("_id_", {}).get("key", {}).items()) == [("_id", 1)],
            f"{name}: missing default ID index",
        )
        for model in setup["COMMON_INDEXES"] + setup["COLLECTION_INDEXES"][name]:
            expected = model.document
            index = actual.get(expected["name"], {})
            require(
                list(index.get("key", {}).items()) == list(expected["key"].items())
                and bool(index.get("unique")) == bool(expected.get("unique"))
                and not index.get("sparse")
                and "partialFilterExpression" not in index,
                f"{name}: missing or mismatched index {expected['name']}",
            )


def run(database: Database, setup: dict[str, Any]) -> int:
    owner = str(uuid4())
    created_at = datetime.now(timezone.utc)
    base = {"user_id": owner, "created_at": created_at}
    message = {
        **base, "_id": ObjectId(), "discord_message_id": synthetic_discord_id(),
        "text": "Synthetic CRUD fixture", "attachments": [{"attachment_id": synthetic_discord_id()}],
    }
    receipt = {
        **base, "_id": ObjectId(), "message_id": message["_id"],
        "discord_message_id": message["discord_message_id"],
        "attachment_id": message["attachments"][0]["attachment_id"],
        "source_image_sha256": hashlib.sha256(owner.encode()).hexdigest(),
        "status": "pending", "candidates": [],
    }
    log = {
        **base, "_id": ObjectId(), "source_collection": RECEIPTS,
        "source_id": receipt["_id"], "stage": "ocr", "attempt": 1, "status": "needs_review",
    }
    fixtures = {MESSAGES: message, RECEIPTS: receipt, LOGS: log}
    tracked: dict[str, list[ObjectId]] = {name: [] for name in fixtures}

    def selector(document: dict[str, Any]) -> dict[str, Any]:
        return {"_id": document["_id"], "user_id": owner}

    def insert(name: str, document: dict[str, Any]) -> None:
        # Track before issuing the write in case the response is lost.
        tracked[name].append(document["_id"])
        database[name].insert_one(document)

    def expect_rejection(name: str, document: dict[str, Any], code: int) -> None:
        try:
            insert(name, document)
        except OperationFailure as error:
            if error.code != code:
                raise
        else:
            raise TestFailure(f"{name}: expected rejection did not occur")

    def insert_valid() -> None:
        for name, document in fixtures.items():
            insert(name, document)

    def read_valid() -> None:
        for name, document in fixtures.items():
            stored = database[name].find_one(selector(document))
            require(
                stored is not None
                and {key: stored.get(key) for key in document if key != "created_at"}
                == {key: value for key, value in document.items() if key != "created_at"},
                f"{name}: synthetic fixture missing or different",
            )

    def update_processing() -> None:
        updates = {
            RECEIPTS: {
                "status": "extracted",
                "candidates": [{"item_index": 0, "amount": Decimal128("1.25"), "currency": "THB"}],
            },
            LOGS: {"status": "succeeded"},
        }
        for name, fields in updates.items():
            query = selector(fixtures[name])
            result = database[name].update_one(query, {"$set": fields})
            stored = database[name].find_one(query)
            require(
                result.matched_count == result.modified_count == 1
                and stored is not None and all(stored.get(key) == value for key, value in fields.items()),
                f"{name}: processing update was not persisted",
            )

    def reject_invalid() -> None:
        invalid = {
            MESSAGES: {
                **message, "_id": ObjectId(), "discord_message_id": synthetic_discord_id(),
                "text": " ", "attachments": [],
            },
            RECEIPTS: {
                **receipt, "_id": ObjectId(), "attachment_id": synthetic_discord_id(),
                "status": "invalid-status",
            },
            LOGS: {**log, "_id": ObjectId(), "attempt": 0},
        }
        for name, document in invalid.items():
            expect_rejection(name, document, 121)

    def reject_duplicate() -> None:
        require(
            database[MESSAGES].find_one(selector(message), {"_id": 1}) is not None,
            "original synthetic message missing",
        )
        expect_rejection(MESSAGES, {**message, "_id": ObjectId()}, 11000)

    def cleanup() -> bool:
        verified = True
        for name, ids in reversed(list(tracked.items())):
            if not ids:
                continue
            query = {"user_id": owner, "_id": {"$in": ids}}
            try:
                database[name].delete_many(query)
            except Exception as error:
                # Still check which test IDs are present; a lost reply can mask a delete.
                print(f"Cleanup delete for {name}: {error_category(error)}")
            try:
                remaining = [item["_id"] for item in database[name].find(query, {"_id": 1})]
            except Exception:
                verified = False
                print(f"Cleanup unverified for {name}; synthetic IDs: {', '.join(map(str, ids))}")
            else:
                if remaining:
                    verified = False
                    print(f"Remaining synthetic IDs in {name}: {', '.join(map(str, remaining))}")
        return verified

    checks = (
        lambda: verify_indexes(database, setup),
        insert_valid,
        read_valid,
        update_processing,
        reject_invalid,
        reject_duplicate,
    )
    passed = True
    try:
        if not fixtures.keys() <= set(database.list_collection_names()):
            raise TestFailure("required collections are missing")
        for scenario, check in zip(SCENARIOS[:-1], checks, strict=True):
            try:
                check()
            except Exception as error:
                passed = False
                print(f"FAIL: {scenario} ({error_category(error)})")
            else:
                print(f"PASS: {scenario}")
    finally:
        cleaned = cleanup()
        print(f"{'PASS' if cleaned else 'FAIL'}: {SCENARIOS[-1]}")
    return 0 if passed and cleaned else 1


def main() -> int:
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    try:
        config = dotenv_values(ROOT / ".env", interpolate=False)
        uri = config.get("MONGODB_URI") or ""
        require(
            config.get("MONGODB_DATABASE") == DATABASE
            and uri.startswith(("mongodb+srv://", "mongodb://")),
            "invalid local MongoDB configuration",
        )
        setup = runpy.run_path(str(ROOT / "database" / "mongodb" / "setup_collections.py"))
        with MongoClient(
            uri, tls=True, tlsAllowInvalidCertificates=False, tlsAllowInvalidHostnames=False,
            connectTimeoutMS=5_000, serverSelectionTimeoutMS=5_000, timeoutMS=10_000,
        ) as client:
            database = client.get_database(
                DATABASE, read_preference=ReadPreference.PRIMARY,
                write_concern=WriteConcern(w="majority"),
            )
            return run(database, setup)
    except Exception as error:
        for scenario in SCENARIOS[:-1]:
            print(f"FAIL: {scenario} (could not start: {error_category(error)})")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
