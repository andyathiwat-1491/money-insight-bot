import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from pymongo.errors import DuplicateKeyError

from services.mvp import Expense, StoreError, open_store
from services.production import API_URL, COLLECTION, DATABASE, POOLER_HOST, PROJECT_REF, ProductionReader


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "SPENDING_MODE": "production",
            "SUPABASE_PROD_PROJECT_REF": PROJECT_REF,
            "SUPABASE_PROD_URL": API_URL,
            "SUPABASE_PROD_PUBLISHABLE_KEY": "sb_publishable_fixture",
            "SUPABASE_PROD_DB_HOST": POOLER_HOST,
            "SUPABASE_PROD_DB_CA": str(Path(__file__).resolve()),
            "SUPABASE_PROD_DB_PASSWORD": "fixture-password",
            "SUPABASE_PROD_OWNER_UUID": "00000000-0000-0000-0000-000000000011",
            "SUPABASE_PROD_CATEGORY_IDS": '{"Food":"00000000-0000-0000-0000-000000000012"}',
            "DISCORD_PROD_OWNER_ID": "11",
            "DISCORD_PROD_APPLICATION_ID": "21",
            "DISCORD_PROD_GUILD_ID": "22",
            "MONGODB_PROD_HOST": "fixture.example.mongodb.net",
            "MONGODB_PROD_URI": "mongodb+srv://fixture:fixture@fixture.example.mongodb.net",
        }
        self.expense = Expense(11, 21, 31, datetime.now(timezone.utc), Decimal("1.25"), "Food")

    def test_default_gate_blocks_before_any_connection(self):
        store = open_store(self.settings)
        with patch.object(store, "mongo") as mongo, patch.object(store, "postgres") as postgres:
            with self.assertRaisesRegex(StoreError, "disabled"):
                store.save(self.expense)
            mongo.assert_not_called()
            postgres.assert_not_called()

    def test_production_bot_exposes_only_cloud_ingress_and_help(self):
        from discord_bot.bot import MoneyInsightBot

        store = open_store(self.settings)
        bot = MoneyInsightBot(store.guild, store, store.actor)
        self.assertEqual({command.name for command in bot.tree.get_commands(guild=bot.development_guild)},
                         {"help", "expense"})
        self.assertEqual(bot.tree.get_commands(), [])
        self.assertFalse(bot.intents.dm_messages)
        self.assertFalse(bot.recover_pending.is_running())

    @patch("discord_bot.bot.config", return_value={"SPENDING_MODE": "demo"})
    @patch("discord_bot.bot.open_store")
    def test_default_bot_entry_rejects_development_settings(self, store, _config):
        from discord_bot.bot import main

        self.assertEqual(main(), 1)
        store.assert_not_called()

    def test_writer_rejects_unverified_postgres_major_before_running_sql(self):
        store = open_store(self.settings)
        connection = MagicMock()
        connection.info.server_version = 160003
        with self.assertRaisesRegex(StoreError, "PostgreSQL 17"):
            store.check_writer(connection)
        connection.execute.assert_not_called()

    def test_wrong_targets_and_tls_overrides_are_rejected(self):
        for key, value in (
            ("SUPABASE_PROD_DB_HOST", "other.pooler.supabase.com"),
            ("SUPABASE_PROD_PROJECT_REF", "wrong"),
            ("MONGODB_PROD_URI", self.settings["MONGODB_PROD_URI"] + "?tlsInsecure=true"),
        ):
            with self.subTest(setting=key), self.assertRaises(StoreError):
                open_store({**self.settings, key: value})

    def test_wrong_actor_or_application_cannot_reach_storage(self):
        store = open_store({**self.settings, "SPENDING_PROD_WRITES_ENABLED": "verified"})
        with patch.object(store, "mongo") as mongo:
            for expense in (replace(self.expense, actor=12), replace(self.expense, application=99)):
                with self.assertRaisesRegex(StoreError, "scope"):
                    store.save(expense)
            mongo.assert_not_called()

    def test_smoke_gate_accepts_one_event_and_limits_recovery_to_its_key(self):
        store = open_store({**self.settings, "SPENDING_PROD_WRITES_ENABLED": "verified",
                            "SPENDING_PROD_SMOKE_ONLY": "1"})
        client = MagicMock()
        client.__enter__.return_value = client
        collection = client[DATABASE][COLLECTION]
        eligible = replace(self.expense, amount=Decimal("1.00"), note="PRODUCTION SMOKE TEST")
        with patch.object(store, "mongo", return_value=client) as mongo, patch.object(store, "promote"):
            self.assertEqual(store.recover(), (0, 0))
            with self.assertRaisesRegex(StoreError, "Only the approved"):
                store.save(self.expense)
            mongo.assert_not_called()
            store.save(eligible)
            with self.assertRaisesRegex(StoreError, "already been accepted"):
                store.save(replace(eligible, interaction=32))
            store.recover()
            collection.insert_one.assert_called_once()
            self.assertEqual(collection.find.call_args.args[0]["_id"], "21:31")

    def test_partial_sql_failure_recovers_same_event_and_rejects_changed_payload(self):
        store = open_store({**self.settings, "SPENDING_PROD_WRITES_ENABLED": "verified"})
        client = MagicMock()
        client.__enter__.return_value = client
        collection = client[DATABASE][COLLECTION]
        pending = store.event(self.expense)
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = ("synthetic-row",)
        with patch.object(store, "mongo", return_value=client), patch.object(
            store, "postgres", side_effect=[OSError, connection]
        ), patch.object(store, "check_writer"):
            with self.assertRaisesRegex(StoreError, "could not be confirmed"):
                store.save(self.expense)
            self.assertEqual(collection.insert_one.call_args.args[0]["status"], "pending")
            collection.update_one.assert_not_called()
            collection.find.return_value.sort.return_value.limit.return_value = [pending]
            self.assertEqual(store.recover(), (1, 0))
            self.assertEqual(collection.update_one.call_args.args[1]["$set"]["status"], "committed")
            collection.insert_one.side_effect = DuplicateKeyError("duplicate")
            collection.find_one.return_value = {**pending, "status": "committed"}
            store.save(self.expense)
            with self.assertRaisesRegex(StoreError, "conflicts"):
                store.save(replace(self.expense, note="changed"))

    def test_reader_scopes_queries_to_owner_resolved_by_auth(self):
        reader = ProductionReader(self.settings)
        reader.session_token = "synthetic-session"
        calls = []

        def read(path, token):
            calls.append((path, token))
            if path == "/auth/v1/user":
                return {"id": self.settings["SUPABASE_PROD_OWNER_UUID"]}
            if "/categories?" in path and "&id=" not in path:
                return [{"id": "synthetic-category", "name": "Food"}]
            return []

        with patch.object(reader, "request", side_effect=read):
            self.assertEqual(reader.expenses_and_categories(0), ([], ("Food",)))
        self.assertEqual(calls[0], ("/auth/v1/user", "synthetic-session"))
        self.assertTrue(all(self.settings["SUPABASE_PROD_OWNER_UUID"] in path for path, _ in calls[1:]))

    def test_recovery_replays_same_sql_event_after_atlas_acknowledgment_fails(self):
        store = open_store({**self.settings, "SPENDING_PROD_WRITES_ENABLED": "verified"})
        client = MagicMock()
        client.__enter__.return_value = client
        collection = client[DATABASE][COLLECTION]
        collection.update_one.side_effect = [OSError, None]
        collection.find.return_value.sort.return_value.limit.return_value = [store.event(self.expense)]
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = ("synthetic-row",)

        with patch.object(store, "mongo", return_value=client), patch.object(
            store, "postgres", return_value=connection
        ), patch.object(store, "check_writer"):
            with self.assertRaisesRegex(StoreError, "could not be confirmed"):
                store.save(self.expense)
            connection.__exit__.assert_called_once_with(None, None, None)
            self.assertEqual(store.recover(), (1, 0))

        first_promotion, replay = connection.execute.call_args_list
        self.assertEqual(first_promotion, replay)
        self.assertEqual(collection.insert_one.call_count, 1)
        self.assertEqual(collection.update_one.call_args.args[1]["$set"]["transaction_id"], "synthetic-row")

    def test_recovery_skips_expired_events_and_preserves_newer_backoff(self):
        store = open_store({**self.settings, "SPENDING_PROD_WRITES_ENABLED": "verified"})
        client = MagicMock()
        client.__enter__.return_value = client
        collection = client[DATABASE][COLLECTION]
        collection.find.return_value.sort.return_value.limit.return_value = [store.event(self.expense)]
        with patch.object(store, "mongo", return_value=client), patch.object(store, "promote", side_effect=OSError):
            self.assertEqual(store.recover(), (0, 1))
        query, = collection.find.call_args.args
        cutoff = query["retry_after"]["$lte"]
        self.assertEqual(query["expires_at"], {"$gt": cutoff})
        match, update = collection.update_one.call_args.args
        self.assertEqual(match["retry_after"], {"$lte": cutoff})
        self.assertGreater(update["$set"]["retry_after"], cutoff)


if __name__ == "__main__":
    unittest.main()
