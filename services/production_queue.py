"""Production Atlas connection checks and the raw event queue contract."""

import re
from urllib.parse import parse_qsl, urlsplit

from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from services.expense import MAX_DESCRIPTION_LENGTH
from services.mvp import StoreError

DATABASE = "spending_behavior"
COLLECTION = "production_discord_events"
PENDING_INDEX = (("owner", 1), ("status", 1), ("retry_after", 1), ("_id", 1))
TTL_INDEX = (("expires_at", 1),)
SNOWFLAKE = "[1-9][0-9]{0,19}"
UUID_TEXT = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
PROPERTIES = {
    "_id": {"bsonType": "string", "pattern": f"^{SNOWFLAKE}:{SNOWFLAKE}$"},
    "owner": {"bsonType": "string", "pattern": UUID_TEXT},
    "actor": {"bsonType": "string", "pattern": f"^{SNOWFLAKE}$"},
    "application": {"bsonType": "string", "pattern": f"^{SNOWFLAKE}$"},
    "interaction": {"bsonType": "string", "pattern": f"^{SNOWFLAKE}$"},
    "occurred_at": {
        "bsonType": "string",
        "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?\+00:00$",
    },
    "amount": {"bsonType": "string", "pattern": r"^(0\.(0[1-9]|[1-9][0-9])|[1-9][0-9]{0,8}\.[0-9]{2})$"},
    "category": {"bsonType": "string", "pattern": UUID_TEXT},
    "note": {"bsonType": "string", "maxLength": MAX_DESCRIPTION_LENGTH},
    "status": {"enum": ["pending", "committed"]},
    "retry_after": {"bsonType": "date"},
    "expires_at": {"bsonType": "date"},
    "transaction_id": {"bsonType": "string", "pattern": UUID_TEXT},
}
VALIDATOR = {"$jsonSchema": {
    "bsonType": "object",
    "additionalProperties": False,
    "required": [field for field in PROPERTIES if field != "transaction_id"],
    "properties": PROPERTIES,
    "oneOf": [
        {"properties": {"status": {"enum": ["pending"]}}, "not": {"required": ["transaction_id"]}},
        {"properties": {"status": {"enum": ["committed"]}}, "required": ["transaction_id"]},
    ],
}}


def atlas_client(uri: str) -> MongoClient:
    return MongoClient(
        uri, tls=True, tlsAllowInvalidCertificates=False,
        tlsAllowInvalidHostnames=False, timeoutMS=6000, serverSelectionTimeoutMS=5000,
        tz_aware=True, w="majority",
    )


def validate_atlas_uri(uri: str, atlas_host: str) -> None:
    try:
        parsed = urlsplit(uri)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        options = {key.lower(): value.lower() for key, value in pairs}
        if (parsed.scheme == "mongodb+srv" and parsed.hostname == atlas_host
                and re.fullmatch(r"[a-z0-9.-]+[.]mongodb[.]net", atlas_host)
                and parsed.username and parsed.password and parsed.port is None and not parsed.fragment
                and parsed.path in ("", "/", f"/{DATABASE}")
                and len(options) == len(pairs)
                and set(options) <= {"retrywrites", "w", "appname", "authsource", "authmechanism"}
                and options.get("w", "majority") == "majority"
                and options.get("authmechanism", "default") in ("default", "scram-sha-256", "scram-sha-1")):
            return
    except ValueError:
        pass
    raise StoreError("Invalid Production Atlas connection settings.")


def verify_indexes(collection: Collection) -> None:
    indexes = list(collection.list_indexes())
    if not any(index.get("name") == "_id_" and list(index["key"].items()) == [("_id", 1)]
               for index in indexes):
        raise StoreError("Production Atlas event identity index is missing.")

    ready = [
        index for index in indexes
        if not index.get("sparse") and not index.get("hidden")
        and "partialFilterExpression" not in index and "buildUUID" not in index
    ]
    if not any(tuple(index["key"].items()) == PENDING_INDEX and not index.get("unique")
               and "expireAfterSeconds" not in index and index.get("collation", {}).get("locale", "simple") == "simple"
               for index in ready):
        raise StoreError("Production Atlas pending-event index is missing or unusable.")
    if not any(tuple(index["key"].items()) == TTL_INDEX and index.get("expireAfterSeconds") == 0
               for index in ready):
        raise StoreError("Production Atlas retention index is missing or unusable.")
    if sum("expireAfterSeconds" in index for index in indexes) != 1:
        raise StoreError("Production Atlas queue has additional expiration policies.")


def verify_runtime(database: Database) -> None:
    auth = database.client.admin.command("connectionStatus", showPrivileges=True)["authInfo"]
    resource = {"db": DATABASE, "collection": COLLECTION}
    expected = {"find", "insert", "update", "listIndexes"}
    privileges = auth.get("authenticatedUserPrivileges", [])
    if (len(auth.get("authenticatedUsers", [])) != 1 or not privileges
            or any(entry.get("resource") != resource for entry in privileges)
            or {action for entry in privileges for action in entry.get("actions", [])} != expected):
        raise StoreError("Production Atlas runtime privileges do not match the queue-only role.")
    verify_indexes(database[COLLECTION])
