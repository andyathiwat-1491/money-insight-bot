"""Synthetic receipt tests without Discord network access or native OCR."""

import asyncio
import io
import shutil
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

import discord

from PIL import Image, ImageDraw, ImageFont

from discord_bot.bot import MoneyInsightBot
from services.mvp import DemoStore, StoreError
from services.receipt import (
    ReceiptDraft, SlipLine, krungsri_layout, parse_receipt, recognize_cropped_recipient, recognize_receipt,
    receipt_date_time, recipient_crop, slip_lines, visual_arrow,
)
from services.spending import BANGKOK

FAKE_RECEIPT = """ใบเสร็จ
ร้านค้า: ร้านทดลอง
ยอดรวม: ๑,๒๓๔.๕๐ บาท
วันที่: ๒๔ พ.ย. ๒๕๖๙
เลขบัญชี: 000-000-0000
"""


class ReceiptTests(unittest.TestCase):
    def test_krungsri_recipient_excludes_bank_and_reference_labels(self) -> None:
        draft = ReceiptDraft(Decimal("100.00"), date(2026, 11, 25), kind="top-up",
                             local_time=time(14, 5), direction="unknown")
        lines = [
            SlipLine("Krungsri", 0.1, 0.05, 0.03),
            SlipLine("ผู้ ส่ง", 0.1, 0.23, 0.02),
            SlipLine("นาย ผู้ส่งสมมติ", 0.32, 0.31, 0.02),
            SlipLine("↓", 0.18, 0.40, 0.02),
            SlipLine("ผู้ รับ เงิน", 0.1, 0.48, 0.02),
            SlipLine("นางสาว ผู้รับสมมติ", 0.32, 0.51, 0.02),
            SlipLine("ธนาคารกรุงไทย", 0.32, 0.54, 0.02),
            SlipLine("ยอดเงินคงเหลือ", 0.32, 0.56, 0.02),
            SlipLine("เลขที่อ้างอิง", 0.32, 0.58, 0.02),
            SlipLine("QR Code", 0.32, 0.60, 0.02),
        ]
        extracted = krungsri_layout(draft, lines)
        self.assertEqual(extracted.merchant, "นางสาว ผู้รับสมมติ")
        self.assertEqual((extracted.amount, extracted.day, extracted.local_time, extracted.kind, extracted.direction),
                         (draft.amount, draft.day, draft.local_time, draft.kind, draft.direction))
        self.assertEqual(krungsri_layout(draft, [*lines[:4], *lines[5:]]).merchant, "นางสาว ผู้รับสมมติ")
        ambiguous = [*lines, SlipLine("นาย ผู้รับอีกคน", 0.32, 0.52, 0.02)]
        self.assertEqual(krungsri_layout(draft, ambiguous).merchant, "")
        self.assertEqual(krungsri_layout(draft, [*lines[:5], *lines[6:]]).merchant, "")

    def test_native_krungsri_synthetic_recipient_images(self) -> None:
        font_path = Path("C:/Windows/Fonts/tahoma.ttf")
        if not font_path.is_file() or not (shutil.which("tesseract") or
                                          Path("C:/Program Files/Tesseract-OCR/tesseract.exe").is_file()):
            self.skipTest("Native Windows Tesseract and Thai-capable font are required.")
        font = ImageFont.truetype(str(font_path), 34)
        large = ImageFont.truetype(str(font_path), 62)
        for recipient, label, name_x in (
            ("Demo Merchant", "ผู้รับเงิน", 290),
            ("นาย สมมติ", "ผู้รับเงิน", 80),
            ("Fable Finch", "", 290),
            ("", "ผู้รับเงิน", 80),
        ):
            with self.subTest(recipient=recipient), io.BytesIO() as buffer:
                image = Image.new("L", (900, 1100), "white")
                draw = ImageDraw.Draw(image)
                for xy, value in (
                    ((75, 35), "Krungsri"),
                    ((300, 125), "25/11/2569 14:05"),
                    ((80, 195), "Transfer"),
                    ((80, 285), "Sender"),
                    ((290, 365), "Fake Sender"),
                    ((80, 535), label),
                    ((name_x, 585), recipient),
                    ((name_x, 635), "XXX-X-0000"),
                    ((name_x, 680), "ธนาคารกรุงไทย"),
                ):
                    draw.text(xy, value, font=font, fill="black")
                draw.line([(130, 440), (130, 488)], fill="black", width=6)
                draw.line([(115, 473), (130, 488), (145, 473)], fill="black", width=6)
                draw.text((575, 850), "100.00 THB", font=large, fill="black")
                image.save(buffer, "PNG")
                with patch("services.receipt.config", return_value={}):
                    draft = recognize_receipt(buffer.getvalue())
                self.assertEqual(draft.merchant.replace(" ", ""), recipient.replace(" ", ""))
                self.assertEqual((draft.amount, draft.day, draft.local_time, draft.direction),
                                 (Decimal("100.00"), date(2026, 11, 25), time(14, 5), "unknown"))
                with self.assertRaises(ValueError):
                    draft.confirmed_expense(101, 200, 300, "Food")

    def test_krungsri_stacked_rows_exclude_sender_and_masked_accounts(self) -> None:
        lines = [
            SlipLine("Krungsri", 0.10, 0.05, 0.03),
            SlipLine("From", 0.10, 0.25, 0.02),
            SlipLine("Fictional Sender", 0.30, 0.49, 0.02),
            SlipLine("To", 0.10, 0.51, 0.02),
            SlipLine("Fable Finch", 0.10, 0.55, 0.02),
            SlipLine("XXX-X-XXXX", 0.10, 0.60, 0.02),
        ]
        self.assertEqual(krungsri_layout(ReceiptDraft(), lines).merchant, "Fable Finch")
        self.assertEqual(krungsri_layout(ReceiptDraft(), [*lines[:4], lines[-1]]).merchant, "")

    def test_krungsri_crop_requires_unambiguous_lower_section(self) -> None:
        image = Image.new("L", (1000, 1000), "white")
        draw = ImageDraw.Draw(image)
        for xy, shade in (((300, 315), 50), ((300, 550), 80), ((300, 605), 100), ((140, 550), 120)):
            draw.point(xy, fill=shade)
        upper = SlipLine("XXX-X-0001", 0.30, 0.37, 0.02)
        lower = SlipLine("XXX-X-0002", 0.30, 0.61, 0.02)
        self.assertIsNone(recipient_crop(image, [lower]))
        self.assertIsNone(recipient_crop(image, [upper, lower, replace(lower, y=0.65)]))
        crop = recipient_crop(image, [upper, lower])
        self.assertIsNotNone(crop)
        self.assertEqual(crop.getextrema(), (80, 255))

    def test_native_krungsri_crops_thai_name_next_to_lower_icon(self) -> None:
        font_path = Path("C:/Windows/Fonts/tahoma.ttf")
        if not font_path.is_file() or not (shutil.which("tesseract") or
                                          Path("C:/Program Files/Tesseract-OCR/tesseract.exe").is_file()):
            self.skipTest("Native Windows Tesseract and Thai-capable font are required.")
        font = ImageFont.truetype(str(font_path), 34)
        for recipient, expected in (
            ("นาย สมมติ ใจดี", "นาย สมมติ ใจดี"), ("สมมติ ใจดี", "สมมติ ใจดี"),
            ("", ""), ("ธนาคารกรุงไทย", ""), ("เลขที่อ้างอิง", ""),
        ):
            with self.subTest(recipient=recipient), io.BytesIO() as buffer:
                image = Image.new("L", (900, 1100), 249)
                draw = ImageDraw.Draw(image)
                for xy, value in (
                    ((75, 35), "Krungsri Transfer"),
                    ((295, 125), "01/11/2569 10:10:55"),
                    ((270, 330), "นาย ทดลอง ตั้งใจ"),
                    ((270, 380), "XXX-X-0001"),
                    ((270, 620), "XXX-X-0002"),
                    ((275, 675), "ธนาคารกรุงไทย"),
                    ((575, 850), "60.00 THB"),
                    ((575, 925), "Reference 00000000"),
                ):
                    draw.text(xy, value, font=font, fill=25)
                draw.ellipse((105, 540, 175, 610), fill=90)
                for y in range(520, 615):
                    draw.line((220, y, 830, y), fill=249 - min(y - 520, 614 - y))
                draw.text((270, 551), recipient, font=font, fill=125)
                for x in range(760, 850, 10):
                    for y in range(975, 1065, 10):
                        if (x * y // 100) % 3:
                            draw.rectangle((x, y, x + 8, y + 8), fill=0)
                image.save(buffer, "PNG")
                with patch("services.receipt.config", return_value={}), patch(
                    "services.receipt.recognize_cropped_recipient", wraps=recognize_cropped_recipient,
                ) as cropped:
                    draft = recognize_receipt(buffer.getvalue())
                cropped.assert_called_once()
                self.assertEqual(draft.merchant.replace(" ", ""), expected.replace(" ", ""))
                self.assertEqual((draft.amount, draft.day, draft.local_time, draft.direction),
                                 (Decimal("60.00"), date(2026, 11, 1), time(10, 10, 55), "unknown"))

    def test_krungsri_crop_requires_matching_reads(self) -> None:
        crop = Image.new("L", (200, 60), "white")
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\theight\twidth\ttext\n"
        first = header + "5\t1\t1\t1\t1\t50\t30\t20\t74\tสม มติ ใจดี\n"
        same = header + "5\t1\t1\t1\t1\t50\t30\t20\t74\tสมมติ ใจดี\n"
        different = header + "5\t1\t1\t1\t1\t50\t30\t20\t74\tทดลอง ตั้งใจ\n"
        account = header + "5\t1\t1\t1\t1\t50\t30\t20\t74\t๐๐๐๐๐๐๐๐๐๐\n"
        with patch("services.receipt.run_ocr", side_effect=[first, same, account]) as run:
            self.assertEqual(recognize_cropped_recipient("tesseract", crop).replace(" ", ""), "สมมติใจดี")
            self.assertEqual([call.args[2] for call in run.call_args_list], [6, 7, 11])
        with patch("services.receipt.run_ocr", side_effect=[first, same, different]):
            self.assertEqual(recognize_cropped_recipient("tesseract", crop), "")

    def test_krungsri_uses_lower_right_aligned_masked_account_to_find_name(self) -> None:
        image = Image.new("L", (1000, 1800), "white")
        draw = ImageDraw.Draw(image)
        for xy, shade in (((650, 295), 50), ((430, 515), 80), ((650, 570), 100), ((300, 515), 120)):
            draw.point(xy, fill=shade)
        boxes = [
            SlipLine("Krungsri", 0.06, 0.06, 0.02),
            SlipLine("นาย ทดลอง ตั้งใจ", 0.61, 0.16, 0.02),
            SlipLine("XXXXXX-0001", 0.72, 0.19, 0.012, 0.96),
            SlipLine("สมมติ ใจดี", 0.53, 0.286, 0.03),
            SlipLine("XXXXXXXXXX-0002", 0.61, 0.318, 0.012, 0.96),
        ]
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\theight\twidth\ttext\n"
        boxes_tsv = header + "".join(
            f"5\t1\t1\t1\t{number}\t{round(line.x * 1000)}\t"
            f"{round((line.y - line.height / 2) * 1800)}\t{round(line.height * 1800)}\t"
            f"{round(max(0.05, line.right - line.x) * 1000)}\t{line.text}\n"
            for number, line in enumerate(boxes, 1)
        )
        self.assertIsNone(recipient_crop(image, boxes))
        with io.BytesIO() as buffer:
            image.save(buffer, "PNG")
            raw = "Krungsri Transfer\n01/11/2569 10:10:55\n60.00 THB"
            for layout, expected in ((boxes_tsv, "สมมติ ใจดี"), (boxes_tsv.replace("\t240\t", "\t120\t"), "")):
                with patch("services.receipt.shutil.which", return_value="tesseract"), patch(
                    "services.receipt.config", return_value={},
                ), patch("services.receipt.run_ocr", side_effect=[raw, raw, layout]), patch(
                    "services.receipt.recognize_cropped_recipient", return_value="สมมติ ใจดี",
                ) as cropped:
                    draft = recognize_receipt(buffer.getvalue())
                self.assertEqual((draft.merchant, draft.amount, draft.day, draft.local_time),
                                 (expected, Decimal("60.00"), date(2026, 11, 1), time(10, 10, 55)))
                if expected:
                    cropped.assert_called_once()
                    self.assertEqual(cropped.call_args.args[1].getextrema(), (80, 255))
                    self.assertEqual(cropped.call_args.kwargs, {"adaptive": False})
                else:
                    cropped.assert_not_called()

    def test_native_krungsri_annotation_layout_separates_sender_and_recipient(self) -> None:
        font_path = Path("C:/Windows/Fonts/tahoma.ttf")
        if not font_path.is_file() or not (shutil.which("tesseract") or
                                          Path("C:/Program Files/Tesseract-OCR/tesseract.exe").is_file()):
            self.skipTest("Native Windows Tesseract and Thai-capable font are required.")
        font = ImageFont.truetype(str(font_path), 31)
        name_font = ImageFont.truetype(str(font_path), 48)
        for recipient in ("นาย สมมติ ใจดี", ""):
            with self.subTest(has_recipient=bool(recipient)), io.BytesIO() as buffer:
                image = Image.new("L", (900, 1450), "white")
                draw = ImageDraw.Draw(image)
                draw.text((200, 62), "Krungsri Transfer", font=font, fill=0)
                draw.text((200, 128), "08/11/2569 10:36:10", font=font, fill=0)
                draw.text((857, 280), "นาย ทดลอง ตั้งใจ", font=name_font, fill=0, anchor="rt")
                draw.text((857, 344), "XXX-1-00000-X", font=font, fill=0, anchor="rt")
                draw.line(((92, 422), (92, 459)), fill=90, width=4)
                draw.line(((82, 447), (92, 459), (102, 447)), fill=90, width=4)
                draw.text((857, 510), recipient, font=name_font, fill=0, anchor="rt")
                draw.text((857, 580), "XXX-2-00000-X", font=font, fill=0, anchor="rt")
                draw.text((857, 730), "70.00 THB", font=name_font, fill=0, anchor="rt")
                draw.text((55, 925), "Reference 00000000", font=font, fill=0)
                image.save(buffer, "PNG")
                with patch("services.receipt.config", return_value={}):
                    draft = recognize_receipt(buffer.getvalue())
                self.assertEqual(draft.merchant.replace(" ", ""), recipient.replace(" ", ""))
                self.assertEqual((draft.amount, draft.day, draft.local_time),
                                 (Decimal("70.00"), date(2026, 11, 8), time(10, 36, 10)))

    def test_krungsri_layout_owner_direction_and_regional_fields(self) -> None:
        lines = [
            SlipLine("Krungsri", 0.10, 0.05, 0.04),
            SlipLine("25/11/2569 14:05", 0.30, 0.14, 0.025),
            SlipLine("Sender", 0.10, 0.28, 0.025),
            SlipLine("Account: 0000000001", 0.32, 0.36, 0.025),
            SlipLine("↓", 0.17, 0.43, 0.02),
            SlipLine("Recipient", 0.10, 0.52, 0.025),
            SlipLine("Demo Recipient", 0.32, 0.54, 0.025),
            SlipLine("Account: 0000000002", 0.32, 0.60, 0.02),
            SlipLine("1.00 THB", 0.69, 0.70, 0.02),
            SlipLine("60.00 THB", 0.67, 0.79, 0.06),
        ]
        base = ReceiptDraft(kind="expense")
        for digits, direction in (("", "unknown"), ("0000000001", "out"), ("0000000002", "in")):
            fingerprint = sha256(digits.encode()).hexdigest() if digits else ""
            draft = krungsri_layout(base, lines, fingerprint)
            self.assertEqual(draft, ReceiptDraft(Decimal("60.00"), date(2026, 11, 25),
                                                 "Demo Recipient", "unknown", time(14, 5), direction))
            with self.assertRaises(ValueError):
                draft.confirmed_expense(101, 200, 300, "Food")
        self.assertIs(krungsri_layout(base, lines[1:]), base)
        masked = [*lines[:3], SlipLine("Account: XXXX0001", 0.32, 0.36, 0.025), *lines[4:]]
        self.assertEqual(krungsri_layout(base, masked, sha256(b"0000000001").hexdigest()).direction, "unknown")
        same_owner = [*lines[:7], SlipLine("Account: 0000000001", 0.32, 0.60, 0.02), *lines[8:]]
        self.assertEqual(krungsri_layout(base, same_owner, sha256(b"0000000001").hexdigest()).kind,
                         "internal transfer")

    def test_krungsri_tsv_coordinates_and_visual_arrow(self) -> None:
        tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tleft\ttop\theight\ttext\n"
               "5\t1\t1\t1\t1\t50\t185\t20\tSender\n"
               "5\t1\t1\t1\t2\t50\t385\t20\tRecipient\n")
        sender, recipient = slip_lines(tsv, 500, 500)
        self.assertAlmostEqual(sender.y, 0.39)
        self.assertAlmostEqual(recipient.y, 0.79)
        image = Image.new("L", (500, 500), "white")
        self.assertIsNone(visual_arrow(image, sender, recipient))
        draw = ImageDraw.Draw(image)
        draw.line([(85, 277), (85, 303)], fill="black", width=5)
        draw.line([(76, 295), (85, 303), (94, 295)], fill="black", width=5)
        arrow = visual_arrow(image, sender, recipient)
        self.assertIsNotNone(arrow)
        self.assertLess(sender.y, arrow)
        self.assertLess(arrow, recipient.y)

    def test_thai_digits_and_buddhist_era(self) -> None:
        draft = parse_receipt(FAKE_RECEIPT)
        self.assertEqual(draft, ReceiptDraft(Decimal("1234.50"), date(2026, 11, 24), "ร้านทดลอง", "expense"))
        expense = draft.confirmed_expense(101, 200, 300, "Food")
        self.assertEqual(expense.occurred_at.tzinfo, BANGKOK)
        self.assertEqual(expense.occurred_at.hour, 0)

    def test_krungsri_thai_timestamp_and_ocr_spacing(self) -> None:
        expected = (date(2026, 11, 8), time(10, 36, 10))
        for timestamp in (
            "08 พ.ย. 2569 10:36:10",
            "๐๘ พ . ย . พ.ศ. ๒๕๖๙ ๑๐ : ๓๖ : ๑๐ น.",
            "08 พ ย 2569 10：36：10",
            "08 W.Y. 2569 10:36:10",
            "08 w . y . 2569 10 . 36 . 10",
        ):
            with self.subTest(timestamp=timestamp):
                draft = parse_receipt(f"Krungsri Transfer\n{timestamp}\n70.00 THB")
                self.assertEqual((draft.day, draft.local_time), expected)
                self.assertEqual(draft.amount, Decimal("70.00"))
                self.assertEqual(receipt_date_time(timestamp), expected)
        self.assertIsNone(parse_receipt("08 W.Z. 2569 10:36:10").day)
        self.assertIsNone(parse_receipt("08 พ.ย. 2569 10:36 : 1").local_time)
        self.assertIsNone(parse_receipt("08 พ.ย. 2569").local_time)

    def test_ambiguous_fields_and_non_expenses(self) -> None:
        draft = parse_receipt("Transfer\nTotal: 1.50\nAmount: 2.50\nMerchant: Account 00000")
        self.assertEqual(draft, ReceiptDraft())
        for text, kind in (
            ("Internal transfer", "internal transfer"), ("Income", "income"),
            ("Refund", "refund"), ("เติมเงิน", "top-up"), ("เงินออม", "savings"),
        ):
            draft = parse_receipt(f"Receipt\n{text}\nAmount: 12.50\n2026-11-24")
            self.assertEqual(draft.kind, kind)
            with self.assertRaises(ValueError):
                draft.confirmed_expense(101, 200, 300, "Food")

    def test_stacked_labels_and_ocr_date_spacing(self) -> None:
        draft = parse_receipt("Receipt\nMerchant\nDemo Cafe\nTotal:\n125.50 THB\nDate\n25 / 11 / 2569")
        self.assertEqual(draft, ReceiptDraft(Decimal("125.50"), date(2026, 11, 25), "Demo Cafe", "expense"))
        thai = parse_receipt("ยอดเงิน\n๑๒๕.๕๐ บาท\nวันที่ ๒๕ พ . ย . พ.ศ. ๒๕๖๙")
        self.assertEqual((thai.amount, thai.day), (Decimal("125.50"), date(2026, 11, 25)))
        self.assertIsNone(parse_receipt("Total\nReference: 123456\nAmount\n125.50\nTotal\n500.00").amount)

    def test_unlabelled_currency_amount_top_up_and_local_time(self) -> None:
        draft = parse_receipt("ใบเสร็จเติม เงิน\n๖๐ . ๐๐ บาท\n๒๕พ.ย.๒๕๖๙\nเวลา ๑๔.๐๕ น.")
        self.assertEqual(draft, ReceiptDraft(Decimal("60.00"), date(2026, 11, 25),
                                             kind="top-up", local_time=time(14, 5)))
        with self.assertRaises(ValueError):
            draft.confirmed_expense(101, 200, 300, "Food")
        self.assertIsNone(parse_receipt("60.00 THB\n25.00 บาท").amount)
        self.assertIsNone(parse_receipt("Reference 123456\n60.00").amount)
        self.assertEqual(parse_receipt("Total 60.00\nFee: 10.00 THB").amount, Decimal("60.00"))
        self.assertEqual(parse_receipt("25/11/2569 14:05 U.").local_time, time(14, 5))

    def test_sparse_ocr_fallback_keeps_non_expense_evidence(self) -> None:
        with io.BytesIO() as buffer:
            Image.new("RGB", (300, 400), "white").save(buffer, "PNG")
            with patch("services.receipt.shutil.which", return_value="tesseract"), patch(
                "services.receipt.subprocess.run",
                side_effect=[SimpleNamespace(stdout=b"Top-up"),
                             SimpleNamespace(stdout=b"Receipt\n60.00 THB\n25/11/2569 14:05")],
            ) as run:
                draft = recognize_receipt(buffer.getvalue())
            self.assertEqual((draft.amount, draft.day, draft.local_time, draft.kind),
                             (Decimal("60.00"), date(2026, 11, 25), time(14, 5), "top-up"))
            self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["6", "11"])
            with Image.open(io.BytesIO(run.call_args.kwargs["input"])) as enhanced:
                self.assertEqual(enhanced.size, (600, 800))

    def test_transparent_pixels_are_composited_on_white_before_ocr(self) -> None:
        with io.BytesIO() as buffer:
            image = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
            image.putpixel((2, 2), (0, 0, 0, 255))
            image.save(buffer, format="PNG")
            with patch("services.receipt.shutil.which", return_value="tesseract"), patch(
                "services.receipt.subprocess.run", return_value=SimpleNamespace(stdout=b"")
            ) as run:
                recognize_receipt(buffer.getvalue())
            with Image.open(io.BytesIO(run.call_args_list[0].kwargs["input"])) as prepared:
                self.assertEqual(prepared.getpixel((0, 0)), 255)
                self.assertEqual(prepared.getpixel((2, 2)), 0)

    def test_ocr_accepts_only_supported_images_and_uses_thai_and_english(self) -> None:
        with self.assertRaises(ValueError):
            recognize_receipt(b"this is not an image")
        for image_format in ("PNG", "JPEG"):
            with io.BytesIO() as buffer:
                Image.new("RGB", (60, 30), "white").save(buffer, format=image_format)
                with patch("services.receipt.shutil.which", return_value="tesseract"), patch(
                    "services.receipt.subprocess.run",
                    return_value=SimpleNamespace(stdout=FAKE_RECEIPT.encode()),
                ) as run:
                    self.assertEqual(recognize_receipt(buffer.getvalue()).amount, Decimal("1234.50"))
                    self.assertIn("tha+eng", run.call_args.args[0])

    def test_discord_ocr_uses_krungsri_fields_without_recipient_or_classification(self) -> None:
        with io.BytesIO() as buffer:
            Image.new("L", (900, 1100), "white").save(buffer, "PNG")
            text = "Krungsri\nTop-up\nMerchant: Fictional Shop\n25/11/2569 14:05\n60.00 THB\n1.00 THB"
            lines = [
                SlipLine("Krungsri", 0.10, 0.05, 0.04),
                SlipLine("25/11/2569 14:05", 0.30, 0.14, 0.025),
                SlipLine("From", 0.10, 0.28, 0.025),
                SlipLine("To: Fictional Recipient", 0.10, 0.52, 0.025),
                SlipLine("1.00 THB", 0.69, 0.70, 0.02),
                SlipLine("60.00 THB", 0.67, 0.79, 0.06),
            ]
            with patch("services.receipt.shutil.which", return_value="tesseract"), patch(
                "services.receipt.run_ocr", side_effect=[text, text, ""],
            ), patch("services.receipt.slip_lines", return_value=lines), patch(
                "services.receipt.recipient_name",
            ) as name, patch("services.receipt.recognize_cropped_recipient") as cropped:
                draft = recognize_receipt(buffer.getvalue(), fields_only=True)
        name.assert_not_called()
        cropped.assert_not_called()
        self.assertEqual(draft, ReceiptDraft(Decimal("60.00"), date(2026, 11, 25), local_time=time(14, 5)))

    def test_duplicate_hash_is_atomic_and_owner_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = DemoStore(Path(folder) / "synthetic.sqlite3")
            draft = parse_receipt(FAKE_RECEIPT)
            store.save(draft.confirmed_expense(101, 200, 300, "Food"), receipt_hash="same")
            with self.assertRaises(StoreError):
                store.save(draft.confirmed_expense(101, 200, 301, "Food"), receipt_hash="same")
            with self.assertRaises(StoreError):
                store.save(draft.confirmed_expense(101, 200, 300, "Food"), receipt_hash="different")
            self.assertFalse(store.has_receipt(101, "different"))
            self.assertEqual(len(store.list_expenses(101)), 1)
            store.save(draft.confirmed_expense(102, 200, 302, "Food"), receipt_hash="same")
            self.assertEqual(len(store.list_expenses(102)), 1)

    def test_preview_and_correction_do_not_save_until_explicit_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = DemoStore(Path(folder) / "synthetic.sqlite3")
            asyncio.run(self.exercise_receipt(store))

    @patch("discord_bot.bot.read_receipt_image", new=lambda image: image.read())
    async def exercise_receipt(self, store: DemoStore) -> None:
        bot = MoneyInsightBot(100, store, 101)
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=102), application_id=200, id=300, created_at=datetime.now(BANGKOK),
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(),
                                     send_modal=AsyncMock(), edit_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock(),
        )
        image = SimpleNamespace(size=14, content_type="image/png", read=AsyncMock(return_value=b"synthetic test"))
        try:
            async with MoneyInsightBot(100) as preview_bot:
                await preview_bot.review_receipt(interaction, image)
            self.assertIn("SPENDING_MODE", interaction.response.send_message.call_args.args[0])
            await bot.review_receipt(interaction, image)
            self.assertIn("limited to the configured demo owner", interaction.response.send_message.call_args.args[0])
            image.read.assert_not_called()
            interaction.user.id = 101
            draft = parse_receipt(FAKE_RECEIPT)
            with patch("discord_bot.bot.recognize_receipt", return_value=draft) as recognize:
                await bot.review_receipt(interaction, image)
            recognize.assert_called_once_with(b"synthetic test")
            preview = interaction.followup.send.call_args.kwargs["view"]
            self.assertTrue(interaction.followup.send.call_args.kwargs["ephemeral"])
            self.assertEqual(preview.content(), "**Receipt Preview**\n\nจำนวนเงิน: 1,234.50 THB\n"
                             "วันที่และเวลา: กรุณาแก้ไข\nชื่อผู้รับ: ร้านทดลอง\n\nประเภทค่าใช้จ่าย:")
            menu = preview.select_category
            self.assertIsInstance(menu, discord.ui.Select)
            self.assertEqual([option.label for option in menu.options], [
                "ค่ากาแฟ", "ค่าอาหาร", "ค่าเดินทาง", "ของใช้ส่วนตัว", "ค่าน้ำ", "ค่าไฟ",
                "ค่าโทรศัพท์", "ค่าของใช้ในบ้าน", "ค่าบริการอินเทอร์เน็ต", "อื่นๆ",
            ])
            self.assertEqual([child.label for child in preview.children if isinstance(child, discord.ui.Button)],
                             ["แก้ไขข้อมูล", "ยืนยันรายจ่าย", "ยกเลิก / ไม่ใช่รายจ่าย"])
            self.assertFalse(any(option.default for option in menu.options))
            self.assertTrue(preview.confirm.disabled)
            await preview.confirm.callback(interaction)
            self.assertEqual(store.list_expenses(101), [])

            await preview.edit.callback(interaction)
            modal = interaction.response.send_modal.call_args.args[0]
            self.assertEqual(len(modal.children), 3)
            self.assertFalse(modal.recipient.required)
            self.assertEqual(modal.recipient.default, "ร้านทดลอง")
            with patch.object(type(menu), "values", new_callable=PropertyMock, return_value=["ค่าเดินทาง"]):
                await menu.callback(interaction)
            self.assertEqual([option.value for option in menu.options if option.default], ["ค่าเดินทาง"])
            self.assertTrue(preview.confirm.disabled)
            modal.amount._value = "0"
            modal.day._value = "2026-11-25 14:05"
            await modal.on_submit(interaction)
            self.assertTrue(preview.confirm.disabled)
            modal.amount._value = "42.50"
            modal.day._value = "2026-11-25"
            await modal.on_submit(interaction)
            self.assertTrue(preview.confirm.disabled)
            modal.day._value = "2026-11-25 14:05"
            modal.recipient._value = "000-000-0000"
            await modal.on_submit(interaction)
            self.assertTrue(preview.confirm.disabled)
            modal.recipient._value = "ร้านสมมติใจดี"
            await modal.on_submit(interaction)
            self.assertEqual(store.list_expenses(101), [])
            self.assertFalse(preview.confirm.disabled)
            self.assertIn("วันที่และเวลา: 2026-11-25 14:05:00", preview.content())
            interaction.user.id = 102
            self.assertFalse(await preview.interaction_check(interaction))
            interaction.user.id = 101
            await preview.confirm.callback(interaction)
            interaction.edit_original_response.assert_awaited_once_with(
                content=("✅ บันทึกรายจ่ายสำเร็จ\n\nจำนวนเงิน: 42.50 THB\nวันที่: 25/11/2026\n"
                         "เวลา: 14:05:00\nชื่อผู้รับ: ร้านสมมติใจดี\nประเภทค่าใช้จ่าย: ค่าเดินทาง\n\n"
                         "บันทึกข้อมูลลง SQLite เรียบร้อยแล้ว"),
                view=None,
            )
            saved, = store.list_expenses(101)
            self.assertEqual((saved.amount, saved.category, saved.description),
                             (Decimal("42.50"), "ค่าเดินทาง", "ร้านสมมติใจดี"))
            self.assertEqual(saved.occurred_at.date(), date(2026, 11, 25))
            self.assertEqual(saved.occurred_at.time(), time(14, 5))
            with patch("discord_bot.bot.recognize_receipt") as recognize:
                await bot.review_receipt(interaction, image)
                recognize.assert_not_called()
            self.assertIn("already been saved", interaction.followup.send.call_args.args[0])

            image.read.return_value = b"synthetic top-up"
            top_up = parse_receipt("Top-up\n60.00 THB\n25/11/2569 14:05")
            with patch("discord_bot.bot.recognize_receipt", return_value=top_up):
                await bot.review_receipt(interaction, image)
            cancelled = interaction.followup.send.call_args.kwargs["view"]
            self.assertTrue(cancelled.confirm.disabled)
            self.assertFalse(any(option.default for option in cancelled.select_category.options))
            with patch.object(type(cancelled.select_category), "values", new_callable=PropertyMock,
                              return_value=["ค่ากาแฟ"]):
                await cancelled.select_category.callback(interaction)
            self.assertTrue(cancelled.confirm.disabled)
            await cancelled.confirm.callback(interaction)
            self.assertEqual(store.list_expenses(101), [saved])
            await cancelled.cancel.callback(interaction)
            self.assertTrue(cancelled.is_finished())
            interaction.response.edit_message.assert_awaited_with(content="ยกเลิกใบเสร็จแล้ว", view=None)
            self.assertEqual(store.list_expenses(101), [saved])

            interaction.id = 301
            image.read.return_value = b"synthetic missing recipient"
            missing = parse_receipt("Transfer\n8.00 THB\n01/11/2569 10:10:55")
            with patch("discord_bot.bot.recognize_receipt", return_value=missing):
                await bot.review_receipt(interaction, image)
            unnamed = interaction.followup.send.call_args.kwargs["view"]
            self.assertIn("ชื่อผู้รับ: ไม่พบข้อมูล (แก้ไขได้)", unnamed.content())
            with patch.object(type(unnamed.select_category), "values", new_callable=PropertyMock,
                              return_value=["ค่าอาหาร"]):
                await unnamed.select_category.callback(interaction)
            self.assertFalse(unnamed.confirm.disabled)
            await unnamed.confirm.callback(interaction)
            self.assertIn("ชื่อผู้รับ: ไม่ระบุ", interaction.edit_original_response.call_args.kwargs["content"])
            self.assertIn("เวลา: 10:10:55", interaction.edit_original_response.call_args.kwargs["content"])
            self.assertEqual(len(store.list_expenses(101)), 2)

            interaction.id = 302
            image.read.return_value = b"synthetic missing recipient corrected"
            with patch("discord_bot.bot.recognize_receipt", return_value=missing):
                await bot.review_receipt(interaction, image)
            corrected = interaction.followup.send.call_args.kwargs["view"]
            await corrected.edit.callback(interaction)
            modal = interaction.response.send_modal.call_args.args[0]
            self.assertEqual(modal.recipient.default, "")
            modal.amount._value = "8.00"
            modal.day._value = "2026-11-01 10:10:55"
            modal.recipient._value = "ร้านสมมติริมสวน"
            await modal.on_submit(interaction)
            self.assertIn("ชื่อผู้รับ: ร้านสมมติริมสวน", corrected.content())
            with patch.object(type(corrected.select_category), "values", new_callable=PropertyMock,
                              return_value=["อื่นๆ"]):
                await corrected.select_category.callback(interaction)
            self.assertFalse(corrected.confirm.disabled)
            await corrected.confirm.callback(interaction)
            confirmation = interaction.edit_original_response.call_args.kwargs["content"]
            self.assertIn("ชื่อผู้รับ: ร้านสมมติริมสวน", confirmation)
            self.assertIn("ประเภทค่าใช้จ่าย: อื่นๆ", confirmation)
            transactions = store.list_expenses(101)
            self.assertEqual(len(transactions), 3)
            self.assertIn(("อื่นๆ", "ร้านสมมติริมสวน"), [(row.category, row.description) for row in transactions])

            interaction.id = 303
            await bot.record_expense(interaction, "12.00", "ค่าอาหาร")
            self.assertIn("Expense saved", interaction.followup.send.call_args.args[0])
            await bot.show_summary(interaction)
            expected = Decimal("12.00")
            if interaction.created_at.date() == saved.occurred_at.date():
                expected += saved.amount
            if interaction.created_at.date() == missing.day:
                expected += missing.amount * 2
            self.assertIn(f"Total: {expected:,.2f} THB", interaction.followup.send.call_args.args[0])
        finally:
            await bot.close()
