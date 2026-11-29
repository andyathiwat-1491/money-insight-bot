"""Synthetic tests for the persisted MVP workflow."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import UUID

from pymongo.errors import DuplicateKeyError

from discord_bot.bot import MoneyInsightBot
from services.mvp import DemoStore, Expense, StoreError, daily_report
from services.supabase_test import PREFLIGHT_SETTINGS, SupabaseTestStore, require_preflight_settings


class MVPTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = DemoStore(Path(directory.name) / "synthetic.sqlite3")
        self.expense = Expense(101, 202, 303, datetime(2026, 11, 23, 17, tzinfo=timezone.utc),
                               Decimal("125.50"), "Food", "Synthetic lunch")

    def test_retry_is_idempotent_and_conflicting_retry_is_rejected(self) -> None:
        self.store.save(self.expense)
        self.store.save(self.expense)
        with self.assertRaises(StoreError):
            self.store.save(replace(self.expense, note="Changed note"))
        with self.assertRaises(StoreError):
            self.store.save(replace(self.expense, actor=102))
        self.assertEqual(len(self.store.list_expenses(101)), 1)
        self.assertEqual(self.store.list_expenses(102), [])

    def test_daily_report_uses_bangkok_boundary_and_owner(self) -> None:
        self.store.save(self.expense)
        self.store.save(replace(self.expense, interaction=304, actor=102))
        self.store.save(replace(self.expense, interaction=305,
                                occurred_at=self.expense.occurred_at.replace(hour=16, minute=59)))
        report = daily_report(self.store.list_expenses(101), date(2026, 11, 24))
        self.assertIn("125.50 THB across 1 expense", report)
        self.assertEqual(report.count("Suggestion:"), 1)

    def test_discord_command_persists_and_validates_before_writing(self) -> None:
        bot = MoneyInsightBot(555, self.store, self.expense.actor)
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=self.expense.actor),
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
            application_id=self.expense.application,
            id=self.expense.interaction,
            created_at=self.expense.occurred_at,
        )
        asyncio.run(bot.record_expense(interaction, "-5", "Food"))
        interaction.response.send_message.assert_awaited_once()
        self.assertEqual(self.store.list_expenses(self.expense.actor), [])
        asyncio.run(bot.record_expense(interaction, "125.50", "Food", "Synthetic lunch"))
        interaction.followup.send.assert_awaited_once()
        self.assertIn("Expense saved", interaction.followup.send.call_args.args[0])
        self.assertEqual(self.store.list_expenses(self.expense.actor)[0].amount, Decimal("125.50"))
        interaction.user.id = 102
        asyncio.run(bot.record_expense(interaction, "125.50", "Food"))
        self.assertEqual(self.store.list_expenses(102), [])

    def test_test_target_and_write_gate_fail_before_network_access(self) -> None:
        reference = "abcdefghijklmnopqrst"
        settings = {
            "SPENDING_OWNER_DISCORD_ID": str(self.expense.actor),
            "SUPABASE_TEST_PROJECT_REF": reference,
            "SUPABASE_TEST_URL": "https://mismatched.supabase.co",
            "SUPABASE_TEST_PUBLISHABLE_KEY": "sb_publishable_synthetic",
            "SUPABASE_TEST_OWNER_EMAIL": "synthetic@example.invalid",
            "SUPABASE_TEST_OWNER_PASSWORD": "synthetic-password",
        }
        with self.assertRaises(StoreError):
            SupabaseTestStore(settings)
        store = SupabaseTestStore({**settings, "SUPABASE_TEST_URL": f"https://{reference}.supabase.co"})
        store.http = Mock()
        with self.assertRaises(StoreError):
            store.save(self.expense)
        with self.assertRaises(StoreError):
            store.list_expenses(102)
        store.http.open.assert_not_called()

    def test_preflight_lists_missing_names_without_printing_configured_values(self) -> None:
        settings = {"SUPABASE_TEST_OWNER_PASSWORD": "synthetic-password", "SUPABASE_TEST_URL": "<url>"}
        with self.assertRaises(StoreError) as error:
            require_preflight_settings(settings)
        missing = str(error.exception).removeprefix("Missing TEST settings: ").split(", ")
        self.assertEqual(set(missing), set(PREFLIGHT_SETTINGS) - {"SUPABASE_TEST_OWNER_PASSWORD"})
        self.assertNotIn("synthetic-password", str(error.exception))

    def test_test_store_replays_raw_event_before_structured_promotion(self) -> None:
        reference = "abcdefghijklmnopqrst"
        store = SupabaseTestStore({
            "SPENDING_OWNER_DISCORD_ID": str(self.expense.actor),
            "SUPABASE_TEST_PROJECT_REF": reference,
            "SUPABASE_TEST_URL": f"https://{reference}.supabase.co",
            "SUPABASE_TEST_PUBLISHABLE_KEY": "sb_publishable_synthetic",
            "SUPABASE_TEST_OWNER_EMAIL": "synthetic@example.invalid",
            "SUPABASE_TEST_OWNER_PASSWORD": "synthetic-password",
            "SPENDING_TEST_WRITES": "verified",
            "DISCORD_TEST_APPLICATION_ID": str(self.expense.application),
        })
        owner = "00000000-0000-4000-8000-000000000001"
        category = "00000000-0000-4000-8000-000000000002"
        store.authenticated_owner = Mock(return_value=("synthetic-token", owner))
        store.categories = Mock(return_value={category: "Food"})
        postgres = MagicMock()
        store.postgres = Mock(return_value=postgres)
        connection = postgres.__enter__.return_value
        store.check_writer = Mock()
        store.mongo = MagicMock()
        collection = Mock()
        store.raw_collection = Mock(return_value=collection)
        collection.insert_one.side_effect = [None, DuplicateKeyError("synthetic duplicate"), DuplicateKeyError("synthetic duplicate")]
        collection.find_one.return_value = {"text": self.expense.payload}
        operations = Mock()
        operations.attach_mock(collection.insert_one, "raw")
        operations.attach_mock(connection.execute, "promote")

        store.save(self.expense)
        store.save(self.expense)
        with self.assertRaises(StoreError):
            store.save(replace(self.expense, note="Changed note"))
        self.assertEqual([call[0] for call in operations.mock_calls],
                         ["raw", "promote", "promote().fetchone", "raw", "promote", "promote().fetchone", "raw"])
        collection.find_one.assert_called_with(
            {"user_id": owner, "discord_message_id": str(self.expense.interaction)}, {"text": 1}
        )
        self.assertEqual(connection.execute.call_args.args[1][-1], UUID(category))
