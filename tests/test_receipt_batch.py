"""Exercise Discord's batch receipt flow with synthetic data and no network."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

from discord.app_commands.namespace import ResolveKey

from discord_bot.bot import MoneyInsightBot, read_receipt_image
from services.mvp import DemoStore
from services.receipt import MAX_RECEIPT_BYTES, parse_receipt

DRAFT = parse_receipt("Total: 50.00 THB\n2026-11-25 14:05\nMerchant: Test Shop")


def interaction(event: int = 300, actor: int = 101) -> SimpleNamespace:
    return SimpleNamespace(
        id=event, application_id=200, user=SimpleNamespace(id=actor),
        response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), send_modal=AsyncMock(),
                                 edit_message=AsyncMock()),
        edit_original_response=AsyncMock(),
    )


class ReceiptBatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = DemoStore(Path(folder) / "batch.sqlite3")
        self.bot = MoneyInsightBot(100, self.store, 101)
        self.addAsyncCleanup(self.bot.close)
        self.scan = self.enterContext(patch("discord_bot.bot.recognize_receipt", return_value=DRAFT))
        self.download = self.enterContext(patch("discord_bot.bot.read_receipt_image", side_effect=lambda image: image))

    async def upload(self, images: list[bytes], event: int = 300) -> tuple:
        submission = interaction(event)
        await self.bot.submit_receipts(submission, images)
        submission.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        result = submission.edit_original_response.call_args.kwargs
        return result["content"], result["view"]

    async def select_category(self, view, action) -> None:
        with patch.object(type(view.select_category), "values", new_callable=PropertyMock, return_value=["ค่าอาหาร"]):
            await view.select_category.callback(action)

    async def confirm(self, view) -> dict:
        action = interaction()
        await self.select_category(view, action)
        await view.confirm.callback(action)
        return action.edit_original_response.call_args.kwargs

    async def test_native_modal_and_two_confirmations(self) -> None:
        command = interaction()
        await self.bot.review_receipt(command)
        modal = command.response.send_modal.call_args.args[0]
        upload, *additional = [label["component"] for label in modal.to_components()]
        self.assertEqual((upload["type"], upload["min_values"], upload["max_values"]), (19, 1, 10))
        self.assertEqual(len(additional), 4)
        self.assertTrue(all(item["max_values"] == 1 and not item["required"] for item in additional))
        submission = interaction(301)
        files = [b"first", b"second"]
        resolved = {ResolveKey(id=str(number), type=11): image for number, image in enumerate(files)}
        await modal._scheduled_task(
            submission, [
                {"type": 18, "component": {"type": 19, "custom_id": field.custom_id, "values": [str(index)]}}
                for index, field in enumerate((modal.files, modal.additional_files[0]))
            ], resolved,
        )
        view = submission.edit_original_response.call_args.kwargs["view"]
        self.assertIn("1 จาก 2", view.content())
        self.assertFalse(await view.interaction_check(interaction(actor=102)))
        self.assertEqual(self.store.list_expenses(101), [])
        action = interaction()
        await view.edit.callback(action)
        edit = action.response.send_modal.call_args.args[0]
        edit.amount._value = "63.00"
        edit.day._value = "2026-11-26 15:00"
        edit.recipient._value = "ร้านทดลอง"
        await edit.on_submit(action)
        self.assertEqual(self.store.list_expenses(101), [])
        second = (await self.confirm(view))["view"]
        self.assertNotEqual(view.confirm.custom_id, second.confirm.custom_id)
        self.assertFalse(await view.interaction_check(action))
        self.assertIn("2 จาก 2", second.content())
        self.assertIn("ยืนยันและบันทึกแล้ว: 2", (await self.confirm(second))["content"])
        self.assertEqual({row.amount for row in self.store.list_expenses(101)}, {Decimal("50.00"), Decimal("63.00")})

    async def test_ten_images_with_duplicates_invalid_and_partial_ocr_failure(self) -> None:
        self.store.save(replace(DRAFT, kind="expense").confirmed_expense(101, 200, 299, "ค่าอาหาร"),
                        receipt_hash=sha256(b"existing").hexdigest())
        self.scan.side_effect = [DRAFT, ValueError("bad PNG"), ValueError("Local OCR failed"), *([DRAFT] * 5)]
        _, view = await self.upload([
            b"first", b"first", b"existing", b"invalid", b"ocr failure", b"6", b"7", b"8", b"9", b"10",
        ])
        result = await self.confirm(view)
        self.assertIn("6 จาก 10", result["content"])
        action = interaction()
        await result["view"].cancel.callback(action)
        next_view = action.response.edit_message.call_args.kwargs["view"]
        self.assertIn("7 จาก 10", next_view.content())
        await next_view.cancel_batch.callback(action)
        summary = action.response.edit_message.call_args.kwargs["content"]
        for expected in ("ยืนยันและบันทึกแล้ว: 1", "รูปซ้ำ: 2", "ข้าม: 5", "ไม่สำเร็จ: 2"):
            self.assertIn(expected, summary)
        self.assertEqual(self.scan.call_count, 8)
        self.assertEqual(len(self.store.list_expenses(101)), 2)

    async def test_ten_distinct_images_can_all_be_confirmed(self) -> None:
        _, view = await self.upload([str(number).encode() for number in range(1, 11)])
        for number in range(1, 11):
            self.assertIn(f"{number} จาก 10", view.content())
            self.assertEqual(len(self.store.list_expenses(101)), number - 1)
            result = await self.confirm(view)
            view = result["view"]
        self.assertIsNone(view)
        self.assertIn("ยืนยันและบันทึกแล้ว: 10", result["content"])
        self.assertEqual(len(self.store.list_expenses(101)), 10)

    async def test_concurrent_reviews_and_atomic_duplicate_confirmation(self) -> None:
        _, first = await self.upload([b"same"], event=300)
        _, second = await self.upload([b"same"], event=301)
        results = await asyncio.gather(self.confirm(first), self.confirm(second))
        self.assertEqual(len(self.store.list_expenses(101)), 1)
        self.assertEqual(sum("รูปซ้ำ: 1" in result["content"] for result in results), 1)
        self.assertEqual(sum("ยืนยันและบันทึกแล้ว: 1" in result["content"] for result in results), 1)

    async def test_concurrent_scans_are_bounded_and_expired_view_cannot_save(self) -> None:
        entered = asyncio.Event()
        resume = asyncio.Event()

        async def download(image: bytes) -> bytes:
            entered.set()
            await resume.wait()
            return image

        self.download.side_effect = download
        running = asyncio.create_task(self.upload([b"first", b"second"]))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            concurrent = interaction()
            await self.bot.submit_receipts(concurrent, [b"other"])
            concurrent.response.send_message.assert_awaited_once()
            self.assertTrue(concurrent.response.send_message.call_args.kwargs["ephemeral"])
            concurrent.response.defer.assert_not_awaited()
        finally:
            resume.set()
            _, view = await running
        edit_message = view.edit_message
        await view.on_timeout()
        self.assertIn("ข้าม: 2", edit_message.call_args.kwargs["content"])
        self.assertFalse(await view.interaction_check(interaction()))
        self.assertEqual(self.store.list_expenses(101), [])

    async def test_all_failed_and_invalid_count(self) -> None:
        self.download.side_effect = TimeoutError
        summary, view = await self.upload([b"timeout"])
        self.assertIn("ไม่สำเร็จ: 1", summary)
        self.assertIsNone(view)
        command = interaction()
        await self.bot.submit_receipts(command, [b"x"] * 11)
        command.response.defer.assert_not_awaited()
        command.response.send_message.assert_awaited_once()
        self.scan.assert_not_called()


class ReceiptDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_metadata_and_bounds_stream_even_if_declared_size_is_small(self) -> None:
        image = SimpleNamespace(size=1, content_type="image/gif", url="https://cdn.discordapp.com/image")
        with patch("discord_bot.bot.aiohttp.ClientSession") as session:
            with self.assertRaises(ValueError):
                await read_receipt_image(image)
            image.content_type = "image/png"
            image.size = MAX_RECEIPT_BYTES + 1
            with self.assertRaises(ValueError):
                await read_receipt_image(image)
            session.assert_not_called()
            image.size = 1

            async def oversized_chunks(_size: int):
                chunk = b"x" * 65536
                for _ in range(MAX_RECEIPT_BYTES // len(chunk) + 1):
                    yield chunk
                self.fail("The stream should have been stopped at the size limit.")

            response = MagicMock(status=200)
            response.content.iter_chunked.side_effect = oversized_chunks
            request = MagicMock()
            request.__aenter__.return_value = response
            session.return_value.__aenter__.return_value = SimpleNamespace(get=MagicMock(return_value=request))
            with self.assertRaises(ValueError):
                await read_receipt_image(image)
