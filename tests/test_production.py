import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from pymongo.errors import DuplicateKeyError

from services.mvp import DuplicateReceiptError, Expense, StoreError, open_store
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

    def test_explicit_expense_date_uses_bangkok_booking_day_and_a_fresh_interaction(self):
        from datetime import date, time, timedelta

        from services.expense import parse_expense_date
        from services.production import DISCORD_EPOCH_MS
        from services.spending import BANGKOK

        self.assertEqual(parse_expense_date(29, 2, 2567, date(2026, 12, 2)), date(2024, 2, 29))
        for parts in ((29, 2, 2569), (3, 12, 2569)):
            with self.assertRaises(ValueError):
                parse_expense_date(*parts, date(2026, 12, 2))

        store = open_store(self.settings)
        received = datetime.now(timezone.utc)
        booked = datetime.combine((received.astimezone(BANGKOK) - timedelta(days=45)).date(), time.min, BANGKOK)
        interaction = (int(received.timestamp() * 1000) - DISCORD_EPOCH_MS) << 22
        expense = replace(self.expense, occurred_at=booked, interaction=interaction)
        with self.assertRaises(StoreError):
            store.event(expense)
        store.supports_dated_expenses = True
        self.assertEqual(datetime.fromisoformat(store.event(expense)["occurred_at"]).astimezone(BANGKOK), booked)
        with self.assertRaises(StoreError):
            store.event(replace(expense, interaction=1))

    def test_production_bot_exposes_only_cloud_ingress_and_help(self):
        from discord_bot.bot import MoneyInsightBot

        store = open_store(self.settings)
        bot = MoneyInsightBot(store.guild, store, store.actor)
        self.assertEqual({command.name for command in bot.tree.get_commands(guild=bot.development_guild)},
                         {"help", "expense"})
        self.assertEqual(bot.tree.get_commands(), [])
        self.assertFalse(bot.intents.dm_messages)
        self.assertFalse(bot.recover_pending.is_running())

    def test_opt_in_receipt_preview_reads_ten_images_without_financial_writes(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from discord_bot.bot import MoneyInsightBot

        store = open_store(self.settings)
        bot = MoneyInsightBot(store.guild, store, store.actor, production_receipt_preview=True)
        commands = {command.name for command in bot.tree.get_commands(guild=bot.development_guild)}
        self.assertEqual(commands, {"help", "expense", "receipt"})
        interaction = SimpleNamespace(
            guild_id=store.guild, user=SimpleNamespace(id=store.actor),
            application_id=store.application, id=1,
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            edit_original_response=AsyncMock(),
        )
        images = [bytes([index]) for index in range(10)]
        draft = SimpleNamespace(amount=Decimal("1.00"), day=None, local_time=None)
        with patch("discord_bot.bot.read_receipt_image", new=AsyncMock(side_effect=images)) as download, \
                patch("discord_bot.bot.recognize_receipt", return_value=draft) as recognize, \
                patch.object(store, "save") as save:
            asyncio.run(bot.submit_receipts(interaction, images))
            self.assertEqual(download.await_count, 10)
            self.assertEqual(recognize.call_count, 10)
            self.assertTrue(all(call.kwargs == {"fields_only": True} for call in recognize.call_args_list))
            interaction.edit_original_response.assert_awaited_once()
            save.assert_not_called()

            interaction.guild_id += 1
            asyncio.run(bot.submit_receipts(interaction, images))
            self.assertEqual(download.await_count, 10)
            interaction.response.send_message.assert_awaited_once()

    def test_receipt_writer_allows_only_the_owner_in_the_bots_dm(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        import discord

        from discord_bot.bot import MoneyInsightBot
        from discord_bot.production_receipt import ProductionReceiptReview

        async def check():
            bot = SimpleNamespace(
                production_commands={"receipt"}, production_receipt_settings=self.settings,
                owner=11, development_guild=discord.Object(id=22), application_id=21,
            )
            review = ProductionReceiptReview(self.settings, {}, owner=11, guild=22,
                                             application=21, message=41, dm_channel=31)
            interaction = SimpleNamespace(
                guild_id=None, channel=MagicMock(spec=discord.DMChannel), channel_id=31,
                user=SimpleNamespace(id=11), application_id=21,
                response=SimpleNamespace(send_message=AsyncMock()),
            )
            authorize = MoneyInsightBot.authorize_receipt_preview
            self.assertTrue(await authorize(bot, interaction))
            self.assertTrue(await review.interaction_check(interaction))
            interaction.channel_id = 32
            self.assertFalse(await review.interaction_check(interaction))
            interaction.channel_id = 31
            interaction.application_id = 23
            self.assertFalse(await authorize(bot, interaction))
            self.assertFalse(await review.interaction_check(interaction))
            interaction.application_id = 21
            interaction.user.id = 12
            self.assertFalse(await authorize(bot, interaction))
            self.assertFalse(await review.interaction_check(interaction))
            interaction.user.id = 11
            interaction.channel = MagicMock(spec=discord.GroupChannel)
            self.assertFalse(await authorize(bot, interaction))
            interaction.channel = MagicMock(spec=discord.DMChannel)
            bot.production_receipt_settings = None
            self.assertFalse(await authorize(bot, interaction))

        asyncio.run(check())

    def test_receipt_batch_saves_each_category_and_retries_only_failed_rows(self):
        import asyncio
        from datetime import date, time
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from uuid import UUID

        from discord_bot.production_receipt import ProductionReceiptReview, ReceiptReviewItem
        from services.receipt import parse_receipt

        async def check():
            categories = {label: str(UUID(int=index)) for index, label in enumerate(("Food", "Coffee"), 1)}
            draft = replace(parse_receipt("Total: 50.00 THB"), amount=Decimal("50.00"),
                            day=date(2026, 11, 25), local_time=time(14, 5))
            items = tuple(ReceiptReviewItem(number, draft, 70 + number, f"{number:064x}")
                          for number in range(1, 11))
            review = ProductionReceiptReview(self.settings, categories, owner=11, guild=22,
                                             application=21, message=41, dm_channel=31, items=items)
            interaction = SimpleNamespace(
                response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), edit_message=AsyncMock()),
                edit_original_response=AsyncMock(),
            )
            with patch("discord_bot.production_receipt.save_production_receipt") as save:
                await review.save_batch.callback(interaction)
                save.assert_not_called()
                for page in range(4):
                    self.assertLessEqual(len(review.to_components()), 5)
                    for select in [item for item in review.children if item.row in {0, 1, 2}]:
                        category = categories["Coffee" if select.item.number % 2 else "Food"]
                        with patch.object(type(select), "values", [category]):
                            await select.callback(interaction)
                    if page < 3:
                        await review.next_page.callback(interaction)
                save.side_effect = [None, StoreError("temporary failure"), DuplicateReceiptError(), *([None] * 7), None]
                await review.save_batch.callback(interaction)
                self.assertEqual(save.call_count, 10)
                self.assertEqual(review.failed, {2})
                self.assertEqual(len(review.saved), 8)
                self.assertEqual(review.duplicates, {3})
                self.assertEqual(save.call_args_list[0].args[1].category, UUID(categories["Coffee"]))
                self.assertEqual(save.call_args_list[1].args[1].category, UUID(categories["Food"]))
                await review.save_batch.callback(interaction)
                self.assertEqual(save.call_count, 11)
                self.assertEqual(save.call_args.args[1].attachment_id, 72)
                self.assertTrue(review.save_batch.disabled)

        asyncio.run(check())

    def test_committed_receipt_distinguishes_same_request_from_new_upload(self):
        from uuid import UUID

        from services.production_receipt import ConfirmedReceipt, receipt_digest, save_production_receipt

        booked_at = datetime.now(timezone.utc)
        category = UUID(int=12)
        receipt = ConfirmedReceipt(11, 21, 22, 31, 41, "a" * 64, booked_at, Decimal("60.00"), category)
        event = {
            "owner": self.settings["SUPABASE_PROD_OWNER_UUID"], "image_sha256": receipt.image_sha256,
            "actor": "11", "application": "21", "guild": "22", "message_id": "31", "attachment_id": "41",
            "booked_at": booked_at.isoformat(), "amount": "60.00", "category": str(category),
        }
        transaction_id = str(UUID(int=51))
        settings = {**self.settings, "SPENDING_PROD_RECEIPT_WRITES_ENABLED": "1",
                    "SUPABASE_PROD_RECEIPT_DB_PASSWORD": "fixture", "MONGODB_PROD_RECEIPT_URI": self.settings["MONGODB_PROD_URI"]}
        with patch("services.production_receipt.atlas_client") as atlas, patch("psycopg.connect") as postgres:
            queue = atlas.return_value.__enter__.return_value.__getitem__.return_value.__getitem__.return_value
            queue.find_one_and_update.return_value = {
                **event, "digest": receipt_digest(event), "status": "committed", "transaction_id": transaction_id,
            }
            self.assertEqual(save_production_receipt(settings, receipt), transaction_id)
            with self.assertRaises(DuplicateReceiptError):
                save_production_receipt(settings, replace(receipt, message_id=32, attachment_id=42))
            postgres.assert_not_called()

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
