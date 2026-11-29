"""Offline tests for owner-only Discord DM receipt intake."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord

from discord_bot.bot import MoneyInsightBot, read_receipt_image
from services.mvp import DemoStore
from services.receipt import MAX_RECEIPT_BYTES, parse_receipt
from services.spending import EXPENSE_CATEGORIES

DRAFT = parse_receipt("Total: 50.00 THB\n2026-11-25 14:05\nMerchant: Test Shop")


def interaction(actor: int = 101) -> SimpleNamespace:
    return SimpleNamespace(id=500, application_id=200, user=SimpleNamespace(id=actor),
                           response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(),
                                                    send_modal=AsyncMock(), edit_message=AsyncMock()))


def image(data: bytes, mime_type: str = "image/png", size: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(data=data, size=len(data) if size is None else size, content_type=mime_type,
                           url="https://cdn.discordapp.com/attachments/test")


def dm(event: int, *attachments: SimpleNamespace, actor: int = 101) -> SimpleNamespace:
    channel = MagicMock(spec=discord.DMChannel)
    channel.send.return_value = SimpleNamespace(edit=AsyncMock())
    return SimpleNamespace(id=event, guild=None, channel=channel, webhook_id=None,
                           author=SimpleNamespace(id=actor, bot=False), attachments=list(attachments))


class ReceiptDMTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = DemoStore(Path(folder) / "dm.sqlite3")
        self.bot = MoneyInsightBot(100, self.store, 101)
        self.enterContext(patch.object(MoneyInsightBot, "application_id", new_callable=PropertyMock, return_value=200))
        self.addAsyncCleanup(self.bot.close)
        self.ocr = self.enterContext(patch("discord_bot.bot.recognize_receipt", return_value=DRAFT))
        self.download = self.enterContext(patch("discord_bot.bot.read_receipt_image", side_effect=lambda item: item.data))

    def result(self, message: SimpleNamespace) -> dict:
        return message.channel.send.return_value.edit.call_args.kwargs

    async def confirm(self, view) -> None:
        action = interaction()
        self.assertTrue(await view.interaction_check(action))
        with patch.object(type(view.select_category), "values", new_callable=PropertyMock, return_value=["ค่าอาหาร"]):
            await view.select_category.callback(action)
        await view.confirm.callback(action)
        action.response.defer.assert_awaited_once_with()

    async def test_one_image_dm_and_replay_only_saves_after_confirmation(self) -> None:
        message = dm(300, image(b"receipt"))
        before = self.store.path.read_bytes()
        await self.bot.on_message(message)
        await self.bot.on_message(message)
        message.channel.send.assert_awaited_once_with("กำลังอ่านรูปใบเสร็จ…")
        self.ocr.assert_called_once_with(b"receipt")
        self.assertEqual(self.store.path.read_bytes(), before)
        result = self.result(message)
        self.assertIn("1 จาก 1", result["content"])
        self.assertIn("50.00 THB", result["content"])
        self.assertIn("2026-11-25 14:05:00", result["content"])
        view = result["view"]
        self.assertEqual([option.value for option in view.select_category.options], list(EXPENSE_CATEGORIES))
        self.assertFalse(await view.interaction_check(interaction(actor=102)))
        action = interaction()
        await view.edit.callback(action)
        edit = action.response.send_modal.call_args.args[0]
        edit.amount._value = "65.00"
        edit.day._value = "2026-11-25 14:05"
        edit.recipient._value = "ร้านทดลอง"
        await edit.on_submit(action)
        action.response.edit_message.assert_awaited_once()
        self.assertEqual(self.store.path.read_bytes(), before)
        await self.confirm(view)
        self.assertIn("ยืนยันและบันทึกแล้ว: 1", self.result(message)["content"])
        self.assertEqual(int(self.store.list_expenses(101)[0].amount), 65)
        saved_copy = dm(301, image(b"receipt"))
        await self.bot.on_message(saved_copy)
        self.assertIn("รูปซ้ำ: 1", self.result(saved_copy)["content"])
        self.ocr.assert_called_once()

    async def test_ten_distinct_images_in_one_dm(self) -> None:
        message = dm(300, *(image(str(number).encode(), "image/jpeg") for number in range(10)))
        await self.bot.on_message(message)
        self.assertEqual(len(self.store.list_expenses(101)), 0)
        for number in range(1, 11):
            view = self.result(message)["view"]
            self.assertIn(f"{number} จาก 10", view.content())
            await self.confirm(view)
        self.assertIsNone(self.result(message)["view"])
        self.assertIn("ยืนยันและบันทึกแล้ว: 10", self.result(message)["content"])
        self.assertEqual(len(self.store.list_expenses(101)), 10)
        self.assertEqual(self.ocr.call_count, 10)
        self.assertFalse(self.bot.active_dm_receipts)

    async def test_bad_files_ocr_failure_and_duplicates_leave_other_images_reviewable(self) -> None:
        bad_type = image(b"pdf", "application/pdf")
        too_large = image(b"oversized", size=MAX_RECEIPT_BYTES + 1)

        async def download(item: SimpleNamespace) -> bytes:
            if item in (bad_type, too_large):
                return await read_receipt_image(item)
            return item.data

        self.download.side_effect = download
        self.ocr.side_effect = [ValueError("Local OCR failed"), DRAFT]
        good = image(b"good")
        message = dm(300, bad_type, too_large, image(b"unreadable"), good, good)
        await self.bot.on_message(message)
        result = self.result(message)
        self.assertIn("4 จาก 5", result["content"])
        pending_copy = dm(301, good)
        await self.bot.on_message(pending_copy)
        self.assertIn("รูปซ้ำ: 1", self.result(pending_copy)["content"])
        self.assertEqual(self.ocr.call_count, 2)
        skip = interaction()
        await result["view"].cancel.callback(skip)
        summary = skip.response.edit_message.call_args.kwargs["content"]
        for expected in ("รูปซ้ำ: 1", "อ่านหรือบันทึกไม่สำเร็จ: 3", "ข้าม: 1"):
            self.assertIn(expected, summary)
        self.assertEqual(self.store.list_expenses(101), [])
        self.assertFalse(self.bot.active_dm_receipts)

    async def test_only_owner_one_to_one_dm_with_attachments_is_processed(self) -> None:
        messages = [dm(300), dm(301, image(b"receipt"), actor=102)]
        bot_message = dm(302, image(b"receipt"))
        bot_message.author.bot = True
        webhook = dm(303, image(b"receipt"))
        webhook.webhook_id = 400
        server = dm(304, image(b"receipt"))
        server.guild = SimpleNamespace(id=100)
        server.channel = MagicMock(spec=discord.TextChannel)
        group = dm(305, image(b"receipt"))
        group.channel = MagicMock(spec=discord.GroupChannel)
        for message in [*messages, bot_message, webhook, server, group]:
            await self.bot.on_message(message)
            message.channel.send.assert_not_awaited()
        self.download.assert_not_called()
        self.assertTrue(self.bot.intents.dm_messages)
        self.assertFalse(self.bot.intents.guild_messages)
        self.assertFalse(self.bot.intents.message_content)

    async def test_concurrent_dm_and_slash_share_scan_lock_and_expiry_releases_hash(self) -> None:
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def download(item: SimpleNamespace) -> bytes:
            entered.set()
            await resume.wait()
            return item.data

        self.download.side_effect = download
        first = dm(300, image(b"first"))
        task = asyncio.create_task(self.bot.on_message(first))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            await self.bot.on_message(first)
            first.channel.send.assert_awaited_once()
            busy = dm(301, image(b"busy"))
            await self.bot.on_message(busy)
            self.assertIn("กรุณารอ", busy.channel.send.call_args.args[0])
            slash = interaction()
            await self.bot.submit_receipts(slash, busy.attachments)
            slash.response.send_message.assert_awaited_once()
            slash.response.defer.assert_not_awaited()
        finally:
            resume.set()
            await task
        view = self.result(first)["view"]
        await view.on_timeout()
        self.assertIn("หมดเวลา", self.result(first)["content"])
        self.assertIsNone(self.result(first)["view"])
        self.assertFalse(await view.interaction_check(interaction()))
        retry = dm(302, *first.attachments)
        await self.bot.on_message(retry)
        self.assertIsNotNone(self.result(retry)["view"])
        self.assertEqual(self.ocr.call_count, 2)
        self.assertEqual(self.store.list_expenses(101), [])

    async def test_more_than_ten_attachments_are_rejected(self) -> None:
        message = dm(300, *([image(b"repeat")] * 11))
        await self.bot.on_message(message)
        self.assertIn("1–10", message.channel.send.call_args.args[0])
        self.download.assert_not_called()
