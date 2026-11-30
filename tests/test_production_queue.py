import unittest
from unittest.mock import MagicMock

from database.mongodb.verify_production_queue import verify_queue
from services.mvp import StoreError
from services.production_queue import (
    COLLECTION, DATABASE, PENDING_INDEX, TTL_INDEX, VALIDATOR, validate_atlas_uri, verify_runtime,
)


class ProductionQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.database = MagicMock()
        self.collection = self.database[COLLECTION]
        self.metadata = {"type": "collection", "options": {
            "validator": VALIDATOR, "validationLevel": "strict", "validationAction": "error",
        }}
        self.database.list_collections.return_value = iter([self.metadata])
        self.indexes = [
            {"name": "_id_", "key": {"_id": 1}},
            {"name": "pending", "key": dict(PENDING_INDEX)},
            {"name": "expiry", "key": dict(TTL_INDEX), "expireAfterSeconds": 0},
        ]
        self.collection.list_indexes.return_value = self.indexes

    def test_existing_queue_is_checked_without_mutations(self) -> None:
        verify_queue(self.database, create=True)
        self.database.create_collection.assert_not_called()
        self.collection.create_index.assert_not_called()

    def test_create_only_when_absent_and_only_when_requested(self) -> None:
        self.database.list_collections.return_value = iter([])
        with self.assertRaisesRegex(StoreError, "does not exist"):
            verify_queue(self.database)
        self.database.create_collection.assert_not_called()

        self.database.list_collections.side_effect = [iter([]), iter([self.metadata])]
        self.database.create_collection.return_value = self.collection
        verify_queue(self.database, create=True)
        self.database.create_collection.assert_called_once_with(
            COLLECTION, validator=VALIDATOR, validationLevel="strict", validationAction="error",
        )
        self.assertEqual(self.collection.create_index.call_count, 2)

    def test_conflicting_validation_is_rejected_even_in_create_mode(self) -> None:
        self.metadata["options"]["validationAction"] = "warn"
        with self.assertRaisesRegex(StoreError, "require review"):
            verify_queue(self.database, create=True)
        self.database.create_collection.assert_not_called()
        self.collection.create_index.assert_not_called()

    def test_hidden_pending_index_and_additional_ttl_are_rejected(self) -> None:
        self.indexes[1]["hidden"] = True
        with self.assertRaisesRegex(StoreError, "pending-event index"):
            verify_queue(self.database)
        self.indexes[1].pop("hidden")
        self.indexes.append({"name": "extra", "key": {"another_date": 1}, "expireAfterSeconds": 300})
        self.database.list_collections.return_value = iter([self.metadata])
        with self.assertRaisesRegex(StoreError, "additional expiration"):
            verify_queue(self.database)

    def test_atlas_uri_rejects_duplicate_options_and_unverified_targets(self) -> None:
        host = "fixture.example.mongodb.net"
        uri = f"mongodb+srv://fixture:fixture@{host}"
        validate_atlas_uri(uri + "?retryWrites=true", host)
        for value in (uri + "?w=1&w=majority", uri + "?tlsInsecure=true", uri + "#fragment"):
            with self.assertRaises(StoreError):
                validate_atlas_uri(value, host)

    def test_runtime_requires_exact_collection_permissions(self) -> None:
        privilege = {"resource": {"db": DATABASE, "collection": COLLECTION},
                     "actions": ["find", "insert", "update", "listIndexes"]}
        self.database.client.admin.command.return_value = {"authInfo": {
            "authenticatedUsers": [{}], "authenticatedUserPrivileges": [privilege],
        }}
        verify_runtime(self.database)
        self.collection.list_indexes.assert_called_once_with()
        privilege["resource"]["collection"] = ""
        with self.assertRaisesRegex(StoreError, "queue-only role"):
            verify_runtime(self.database)
