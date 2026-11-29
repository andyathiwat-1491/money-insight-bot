"""Exercise the isolated demo with synthetic data and local-only HTTP."""

import asyncio
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime
from decimal import Decimal
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Barrier, Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord

from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

from discord_bot.bot import MoneyInsightBot
from services.demo import prepare_demo, reset_demo, verified_demo_store
from services.mvp import DemoStore, DuplicateReceiptError, Expense, ExpiredReceiptError, StoreError, open_store
from services.receipt import parse_receipt
from services.spending import BANGKOK, EXPENSE_CATEGORIES
from services.summary_server import summary_handler


@contextmanager
def local_http(store: DemoStore):
    token = "synthetic-live-demo-preview-token"
    with ThreadingHTTPServer(("127.0.0.1", 0), summary_handler(store, 101, token)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        http = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            yield http, {"Authorization": f"Bearer {token}"}
        finally:
            http.close()
            server.shutdown()
            thread.join()


class LiveDemoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.directory / "Presentation Data" / "test receipts.sqlite3"
        self.settings = {"SPENDING_MODE": "demo", "SPENDING_DEMO_RESET_ALLOWED": "1",
                         "SPENDING_OWNER_DISCORD_ID": "101", "SPENDING_DEMO_DB": str(self.path)}
        self.assertEqual(prepare_demo(self.settings), self.path)
        self.store = verified_demo_store(self.settings)
        self.expense = Expense(101, 200, 300, datetime(2026, 11, 28, 10, tzinfo=BANGKOK),
                               Decimal("65"), EXPENSE_CATEGORIES[1], "Synthetic")

    def reset(self, generation: int = 0) -> int:
        return reset_demo(self.settings, "127.0.0.1", "RESET DEMO", self.store.identity, generation)

    def test_reset_clears_all_three_tables_and_preserves_original_and_ledgers(self) -> None:
        original = DemoStore(self.directory / "original.sqlite3")
        original.save(self.expense, receipt_hash="image")
        original_bytes = original.path.read_bytes()
        ledger = self.path.with_suffix(".deliveries.sqlite3")
        with closing(sqlite3.connect(ledger)) as connection, connection:
            connection.execute("CREATE TABLE sample_ledger (event TEXT)")
            connection.execute("INSERT INTO sample_ledger VALUES ('keep')")
        ledger_bytes = ledger.read_bytes()

        self.store.save(self.expense, receipt_hash="image", receipt_generation=0)
        with self.assertRaises(DuplicateReceiptError):
            self.store.save(self.expense, receipt_hash="image", receipt_generation=0)
        self.assertEqual(prepare_demo(self.settings), self.path)
        self.assertEqual(self.reset(), 1)
        self.assertEqual(original.path.read_bytes(), original_bytes)
        self.assertEqual(ledger.read_bytes(), ledger_bytes)
        with closing(self.store.connect()) as connection:
            for table in ("expenses", "raw_expenses", "confirmed_receipts"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            audit = connection.execute("SELECT * FROM live_demo_resets").fetchone()
        self.assertEqual((audit[0], *audit[2:]), (1, 1, 1, 1))
        self.assertTrue(audit[1].endswith("+07:00"))
        self.assertEqual(self.store.receipt_generation(), 1)
        self.store.save(self.expense, receipt_hash="image", receipt_generation=1)
        self.assertEqual(len(self.store.list_expenses(101)), 1)

    def test_reset_fails_closed_for_missing_main_unmarked_link_and_wrong_owner(self) -> None:
        original = DemoStore(self.directory / "original.sqlite3")
        original.save(self.expense)
        original_bytes = original.path.read_bytes()
        unmarked = self.path.with_name("unmarked.sqlite3")
        unmarked.write_bytes(original_bytes)
        link = self.path.with_name("linked.sqlite3")
        os.link(original.path, link)
        for path in ("", "relative.sqlite3", str(original.path), str(unmarked), str(link),
                     str(self.path.with_name("missing.sqlite3"))):
            with self.subTest(path=path), self.assertRaises(StoreError):
                verified_demo_store({**self.settings, "SPENDING_DEMO_DB": path})
        with self.assertRaises(StoreError):
            prepare_demo({**self.settings, "SPENDING_DEMO_DB": str(unmarked)})
        with self.assertRaises(StoreError):
            verified_demo_store({**self.settings, "SPENDING_OWNER_DISCORD_ID": "102"})
        main_name = original.path.with_name(".spending-demo.sqlite3")
        main_name.write_bytes(self.path.read_bytes())
        with self.assertRaises(StoreError):
            reset_demo({**self.settings, "SPENDING_DEMO_DB": str(main_name)}, "127.0.0.1",
                       "RESET DEMO", self.store.identity, 0)
        self.assertEqual(original.path.read_bytes(), original_bytes)

    def test_original_sqlite_opens_without_presentation_marker_and_cannot_be_reset(self) -> None:
        original = DemoStore(self.directory / "existing project.sqlite3")
        original.save(self.expense)
        before = original.path.read_bytes()
        settings = {**self.settings, "SPENDING_DEMO_DB": str(original.path)}
        store = open_store(settings)
        self.assertEqual(store.list_expenses(101), original.list_expenses(101))
        with self.assertRaises(StoreError):
            reset_demo(settings, "127.0.0.1", "RESET DEMO", self.store.identity, 0)
        self.assertEqual(original.path.read_bytes(), before)

    def test_reset_requires_permission_local_bind_phrase_identity_and_generation(self) -> None:
        self.store.save(self.expense)
        for settings, bind, phrase, identity, generation in [
            ({**self.settings, "SPENDING_MODE": "test"}, "127.0.0.1", "RESET DEMO", self.store.identity, 0),
            ({**self.settings, "SPENDING_DEMO_RESET_ALLOWED": "0"}, "127.0.0.1", "RESET DEMO", self.store.identity, 0),
            (self.settings, "0.0.0.0", "RESET DEMO", self.store.identity, 0),
            (self.settings, "127.0.0.1", "reset demo", self.store.identity, 0),
            (self.settings, "127.0.0.1", "RESET DEMO", "other", 0),
            (self.settings, "127.0.0.1", "RESET DEMO", self.store.identity, 1),
        ]:
            with self.assertRaises(StoreError):
                reset_demo(settings, bind, phrase, identity, generation)
        self.assertEqual(len(self.store.list_expenses(101)), 1)

    def test_concurrent_reset_and_old_receipt_confirmation_cannot_resurrect_expense(self) -> None:
        barrier = Barrier(2)

        def confirm() -> None:
            barrier.wait(timeout=5)
            try:
                self.store.save(self.expense, receipt_hash="image", receipt_generation=0)
            except ExpiredReceiptError:
                pass

        def reset() -> int:
            barrier.wait(timeout=5)
            return self.reset()

        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = executor.submit(confirm)
            resetting = executor.submit(reset)
            self.assertIn(resetting.result(timeout=10), (0, 1))
            pending.result(timeout=10)
        self.assertEqual(self.store.list_expenses(101), [])
        self.assertFalse(self.store.has_receipt(101, "image"))

    def test_pending_discord_confirmation_expires_and_same_image_can_be_uploaded(self) -> None:
        async def exercise() -> None:
            bot = MoneyInsightBot(100, self.store, 101)
            self.addCleanup(lambda: asyncio.run(bot.close()))

            def action(event: int):
                return SimpleNamespace(id=event, application_id=200, user=SimpleNamespace(id=101),
                                       response=SimpleNamespace(defer=AsyncMock()),
                                       edit_original_response=AsyncMock())

            draft = parse_receipt("Total: 65.00 THB\n2026-11-28 10:00")
            with patch("discord_bot.bot.read_receipt_image", return_value=b"same image"), \
                    patch("discord_bot.bot.recognize_receipt", return_value=draft) as ocr:
                original = action(400)
                await bot.submit_receipts(original, [object()])
                stale = original.edit_original_response.call_args.kwargs["view"]
                self.reset()
                stale.category = EXPENSE_CATEGORIES[1]
                click = action(401)
                await stale.confirm.callback(click)
                self.assertIn("ถูกรีเซ็ต", click.edit_original_response.call_args.kwargs["content"])
                self.assertEqual(self.store.list_expenses(101), [])
                repeated = action(402)
                await bot.submit_receipts(repeated, [object()])
                view = repeated.edit_original_response.call_args.kwargs["view"]
                view.category = EXPENSE_CATEGORIES[1]
                await view.confirm.callback(action(403))
                self.assertEqual(len(self.store.list_expenses(101)), 1)
                self.assertEqual(ocr.call_count, 2)

        asyncio.run(exercise())

    def test_reset_releases_pending_dm_hashes_without_restarting_the_bot(self) -> None:
        async def exercise() -> None:
            async with MoneyInsightBot(100, self.store, 101) as bot:
                def message(event: int) -> SimpleNamespace:
                    channel = MagicMock(spec=discord.DMChannel)
                    channel.send.return_value = SimpleNamespace(edit=AsyncMock())
                    return SimpleNamespace(channel=channel, id=event, guild=None, webhook_id=None,
                                           author=SimpleNamespace(id=101, bot=False), attachments=[object()])

                def result(dm: SimpleNamespace) -> dict:
                    return dm.channel.send.return_value.edit.call_args.kwargs

                with patch.object(MoneyInsightBot, "application_id", new_callable=PropertyMock, return_value=200), \
                        patch("discord_bot.bot.read_receipt_image", return_value=b"same pending image"), \
                        patch("discord_bot.bot.recognize_receipt", return_value=parse_receipt(
                            "Total: 65.00 THB\n2026-11-28 10:00")) as ocr:
                    first = message(400)
                    await bot.on_message(first)
                    duplicate = message(401)
                    await bot.on_message(duplicate)
                    self.assertIn("รูปซ้ำ: 1", result(duplicate)["content"])
                    self.reset()
                    retry = message(402)
                    await bot.on_message(retry)
                    await result(first)["view"].on_timeout()
                    self.assertIsNotNone(result(retry)["view"])
                    self.assertTrue(bot.active_dm_receipts)
                    self.assertEqual(ocr.call_count, 2)

        asyncio.run(exercise())

    def test_dashboard_dialog_resets_and_rerenders_zero_kpis(self) -> None:
        self.store.save(self.expense)
        app_path = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
        with patch("services.mvp.config", return_value=self.settings):
            app = AppTest.from_file(str(app_path)).run()
            self.assertFalse(app.exception)
            app.selectbox[0].set_value(2026)
            app.selectbox[1].set_value(11)
            app.run()
            self.assertTrue(any("THB 65.00" in item.proto.body for item in app.get("html")))
            app.button[0].click().run()
            self.assertTrue(app.button[1].disabled)
            app.text_input[0].set_value("RESET DEMO").run()
            self.assertFalse(app.button[1].disabled)
            app.button[1].click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.get("plotly_chart"))
            self.assertTrue(any("No recorded expenses" in message.value for message in app.info))
            self.assertIn("Demo data reset", app.success[0].value)

    def test_selected_month_pdf_is_read_only_and_demo_has_no_delivery_routes(self) -> None:
        self.store.save(self.expense)
        before = self.path.read_bytes()
        endpoint = "/demo/monthly.pdf?month=2026-11"
        with local_http(verified_demo_store(self.settings, read_only=True)) as (http, auth):
            for method, path, headers, status in [
                ("GET", endpoint, {}, 401),
                ("GET", "/demo/monthly.pdf?month=2026-99", auth, 400),
                ("POST", "/summary/daily-delivery", auth, 404),
                ("POST", "/summary/monthly-discord-delivery", auth, 404),
            ]:
                http.request(method, path, headers=headers)
                response = http.getresponse()
                self.assertEqual(response.status, status)
                response.read()
            http.request("GET", endpoint, headers=auth)
            response = http.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("2026-11.pdf", response.getheader("Content-Disposition"))
            pdf = PdfReader(BytesIO(response.read()))
            self.assertIn("65.00 THB", pdf.pages[0].extract_text())
            self.assertIn("2026-11-28 1 65.00", pdf.pages[1].extract_text())
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(self.path.with_suffix(".deliveries.sqlite3").exists())
        ordinary = DemoStore(self.directory / "ordinary.sqlite3")
        with local_http(ordinary) as (http, auth):
            http.request("GET", endpoint, headers=auth)
            response = http.getresponse()
            self.assertEqual(response.status, 404)
            response.read()
