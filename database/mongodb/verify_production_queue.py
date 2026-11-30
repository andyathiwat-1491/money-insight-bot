"""Verify Atlas queue metadata using an operator account, or create a fresh queue."""

import argparse

from pymongo.database import Database
from pymongo.errors import PyMongoError

from services.mvp import StoreError, config
from services.production import setting
from services.production_queue import (
    COLLECTION, DATABASE, PENDING_INDEX, TTL_INDEX, VALIDATOR, atlas_client,
    validate_atlas_uri, verify_indexes, verify_runtime,
)


def verify_queue(database: Database, *, create: bool = False) -> None:
    metadata = next(database.list_collections(filter={"name": COLLECTION}), None)
    if metadata is None:
        if not create:
            raise StoreError("Production Atlas queue does not exist.")
        collection = database.create_collection(
            COLLECTION, validator=VALIDATOR, validationLevel="strict", validationAction="error",
        )
        collection.create_index(list(PENDING_INDEX), name="production_pending")
        collection.create_index(list(TTL_INDEX), name="production_expiry", expireAfterSeconds=0)
        metadata = next(database.list_collections(filter={"name": COLLECTION}), None)
    options = (metadata or {}).get("options", {})
    if ((metadata or {}).get("type") != "collection" or options.get("validator") != VALIDATOR
            or options.get("validationLevel", "strict") != "strict"
            or options.get("validationAction", "error") != "error"
            or options.get("capped") or options.get("collation", {}).get("locale", "simple") != "simple"):
        raise StoreError("Production Atlas queue validation or collection options require review.")
    verify_indexes(database[COLLECTION])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--create", action="store_true", help="Create only if the queue is absent")
    action.add_argument("--runtime", action="store_true", help="Read-only check of runtime privileges and indexes")
    args = parser.parse_args()
    try:
        settings = config()
        if settings.get("SPENDING_PROD_WRITES_ENABLED", "disabled") != "disabled":
            raise StoreError("Keep Production writes disabled during Atlas queue verification.")
        uri = setting(settings, "MONGODB_PROD_URI" if args.runtime else "MONGODB_PROD_OPERATOR_URI")
        validate_atlas_uri(uri, setting(settings, "MONGODB_PROD_HOST"))
        other = "MONGODB_PROD_OPERATOR_URI" if args.runtime else "MONGODB_PROD_URI"
        if uri in (settings.get(other), settings.get("MONGODB_TEST_URI")):
            raise StoreError("Use separate Atlas operator, Production runtime, and TEST credentials.")
        with atlas_client(uri) as client:
            if args.runtime:
                verify_runtime(client[DATABASE])
            else:
                verify_queue(client[DATABASE], create=args.create)
        print("Production Atlas runtime privileges and indexes verified." if args.runtime
              else "Production Atlas queue validator and indexes verified.")
        return 0
    except StoreError as error:
        print(str(error))
    except (PyMongoError, OSError, ValueError):
        print("Could not verify the Production Atlas queue. Check operator access and queue state.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
