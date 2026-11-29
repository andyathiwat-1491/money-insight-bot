"""Read synthetic Thai and English receipts with local OCR."""

import csv
import io
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps, UnidentifiedImageError

from services.expense import parse_expense_amount
from services.mvp import Expense, config
from services.spending import BANGKOK

MAX_RECEIPT_BYTES = 5 * 1024 * 1024
MAX_RECEIPT_PIXELS = 12_000_000
THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
THAI_MONTHS = (
    ("มค", "มกราคม"), ("กพ", "กุมภาพันธ์"), ("มีค", "มีนาคม"), ("เมย", "เมษายน"),
    ("พค", "พฤษภาคม"), ("มิย", "มิถุนายน"), ("กค", "กรกฎาคม"), ("สค", "สิงหาคม"),
    ("กย", "กันยายน"), ("ตค", "ตุลาคม"), ("พย", "พฤศจิกายน"), ("ธค", "ธันวาคม"),
)
KINDS = ("expense", "income", "refund", "internal transfer", "top-up", "savings")
NUMERIC_DATE = r"(\d{1,4})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{2,4})"
THAI_DATE = r"(\d{1,2})\s*((?:[ก-๎]+(?:[\s.]+[ก-๎]+)*|(?i:W\s*\.?\s*Y))\s*\.?)\s*(\d{2,4})"
THAI_ERA_MARKER = re.compile(r"พ\s*\.\s*ศ\s*\.")
DATE_PATTERN = re.compile(rf"(?<!\d)(?:{NUMERIC_DATE}|{THAI_DATE})(?!\d)")
TIME_SUFFIX = re.compile(
    r"^\s*(?:T|,|เวลา\s*)?\s*(\d{1,2})\s*[:：.]\s*(\d{2})"
    r"(?:\s*[:：.]\s*(\d{2}))?(?!\d|\s*[:：.])(?:\s*น\.?)?"
)
AMOUNT_LABEL = re.compile(
    r"(?:grand total|total amount|total|amount|ยอดสุทธิ|ยอดรวม|ยอดเงิน|จำนวนเงิน|ยอดชำระ|รวมทั้งสิ้น)"
    r"(?![^\W\d_])\s*[:：]?\s*(.*)", re.IGNORECASE
)
AMOUNT_VALUE = re.compile(
    r"(?:(THB|฿)\s*)?([0-9][0-9,]*(?:\s*\.\s*[0-9]{1,2})?)\s*(THB|บาท|฿)?",
    re.IGNORECASE,
)
MERCHANT_LABEL = re.compile(r"(?:merchant|ชื่อร้านค้า|ร้านค้า)(?:\s*[:：]\s*(.*))?", re.IGNORECASE)
TYPE_HINTS = {
    "refund": r"\brefund(?:ed)?\b|คืนเงิน",
    "income": r"\bincome\b|\breceived\b|รับเงิน|เงินเข้า",
    "internal transfer": r"\binternal transfer\b|\bown accounts?\b|โอนระหว่างบัญชี|โอนเข้าบัญชีตนเอง",
    "top-up": r"\btop[ -]?up\b|เติม\s*เงิน",
    "savings": r"\bsavings\b|เงินออม|ฝากออม",
}


@dataclass(frozen=True)
class ReceiptDraft:
    amount: Decimal | None = None
    day: date | None = None
    merchant: str = ""
    kind: str = "unknown"
    local_time: time | None = None
    direction: str | None = None

    def confirmed_expense(self, actor: int, application: int, interaction: int, category: str) -> Expense:
        if self.kind != "expense":
            raise ValueError("Choose expense only if this was a purchase or other spending.")
        if self.amount is None or self.day is None:
            raise ValueError("Enter a valid amount and date before confirming.")
        category = category.strip()
        if not 1 <= len(category) <= 100 or safe_label(category, 100) != category:
            raise ValueError("Enter a category label without account numbers or personal details.")
        return Expense(actor, application, interaction, datetime.combine(self.day, self.local_time or time.min, BANGKOK),
                       self.amount, category, self.merchant)


def safe_label(value: str, limit: int = 80) -> str:
    value = " ".join(value.split())
    return value if 0 < len(value) <= limit and all(
        character.isalpha() or character in " &.'-" or "\u0e31" <= character <= "\u0e4e"
        for character in value
    ) else ""


def receipt_amount(value: str) -> Decimal:
    value = value.strip().translate(THAI_DIGITS)
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?", value):
        raise ValueError("Enter a THB amount with up to two decimal places.")
    return parse_expense_amount(value.replace(",", ""))


def receipt_date(value: str) -> date:
    value = THAI_ERA_MARKER.sub(" ", value.translate(THAI_DIGITS)).strip()
    thai = re.fullmatch(THAI_DATE, value)
    numeric = re.fullmatch(NUMERIC_DATE, value)
    if thai:
        day, month_text, year = thai.groups()
        month_key = re.sub(r"[.\s]", "", month_text).casefold()
        # Tesseract can read the Thai November abbreviation พ.ย. as W.Y.
        if month_key == "wy":
            month_key = "พย"
        month = next((n for n, labels in enumerate(THAI_MONTHS, 1)
                      if month_key in labels), 0)
    elif numeric:
        first, month, last = numeric.groups()
        year, day = (first, last) if len(first) == 4 else (last, first)
    else:
        raise ValueError("Enter a date such as 2026-11-24 or 24 พ.ย. 2569.")
    year_number = int(year)
    if len(year) == 2:
        year_number += 2500 if thai else 2000
    if year_number >= 2400:
        year_number -= 543
    try:
        return date(year_number, int(month), int(day))
    except ValueError:
        raise ValueError("Enter a valid receipt date.") from None


def receipt_date_time(value: str) -> tuple[date, time | None]:
    value = THAI_ERA_MARKER.sub(" ", value.translate(THAI_DIGITS)).strip()
    match = DATE_PATTERN.match(value)
    if match is None:
        raise ValueError("Enter a date such as 2026-11-25, optionally followed by HH:MM.")
    day = receipt_date(match[0])
    suffix = value[match.end():].strip()
    if not suffix:
        return day, None
    clock = TIME_SUFFIX.fullmatch(suffix)
    if clock is None:
        raise ValueError("Enter a valid Bangkok time, such as 14:05.")
    try:
        return day, time(int(clock[1]), int(clock[2]), int(clock[3] or 0))
    except ValueError:
        raise ValueError("Enter a valid Bangkok time, such as 14:05.") from None


def parse_receipt(text: str, *, fields_only: bool = False) -> ReceiptDraft:
    text = text.translate(THAI_DIGITS)
    amounts: set[Decimal] = set()
    currency_amounts: set[Decimal] = set()
    dates: set[date] = set()
    times: set[time] = set()
    merchants: set[str] = set()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line, following in zip(lines, [*lines[1:], ""]):
        amount_label = AMOUNT_LABEL.fullmatch(line)
        amount_match = AMOUNT_VALUE.fullmatch((amount_label[1] or following) if amount_label else line)
        if amount_match and (amount_label or amount_match[1] or amount_match[3]):
            try:
                (amounts if amount_label else currency_amounts).add(
                    receipt_amount(re.sub(r"\s", "", amount_match[2]))
                )
            except ValueError:
                pass
        merchant_match = None if fields_only else MERCHANT_LABEL.fullmatch(line)
        if merchant_match and (merchant := safe_label(merchant_match[1] or following)):
            merchants.add(merchant)
        date_line = THAI_ERA_MARKER.sub(" ", line)
        for match in DATE_PATTERN.finditer(date_line):
            try:
                dates.add(receipt_date(match[0]))
            except ValueError:
                continue
            suffix = date_line[match.end():].strip()
            clock = TIME_SUFFIX.match(suffix) if suffix else TIME_SUFFIX.fullmatch(following)
            if clock:
                try:
                    times.add(time(int(clock[1]), int(clock[2]), int(clock[3] or 0)))
                except ValueError:
                    pass
    candidates = amounts or currency_amounts
    draft = ReceiptDraft(amount=next(iter(candidates)) if len(candidates) == 1 else None,
                         day=next(iter(dates)) if len(dates) == 1 else None,
                         local_time=next(iter(times)) if len(dates) == 1 and len(times) == 1 else None)
    if fields_only:
        return draft
    kinds = [kind for kind, pattern in TYPE_HINTS.items() if re.search(pattern, text, re.IGNORECASE)]
    is_transfer = re.search(r"\btransfer\b|โอนเงิน|สลิปโอน", text, re.IGNORECASE)
    purchase = re.search(r"\breceipt\b|\bpurchase\b|ใบเสร็จ|ชำระสินค้า", text, re.IGNORECASE)
    kind = kinds[0] if len(kinds) == 1 else "unknown"
    if not kinds and purchase and not is_transfer:
        kind = "expense"
    return replace(draft, merchant=next(iter(merchants)) if len(merchants) == 1 else "", kind=kind)


def run_ocr(executable: str, image: Image.Image, mode: int, *, tsv: bool = False, language: str = "tha+eng") -> str:
    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        command = [executable, "stdin", "stdout", "-l", language, "--psm", str(mode)]
        if tsv:
            command.append("tsv")
        result = subprocess.run(command,
                                input=buffer.getvalue(), capture_output=True, timeout=7, check=True)
    return result.stdout.decode("utf-8", errors="replace")


KRUNGSRI = re.compile(r"\bkrungsri\b|กรุง\s*ศร[ีิ]", re.IGNORECASE)
SENDER = re.compile(r"^(?:sender|from)(?:\s|[:：]|$)|^(?:(?:โอน\s*)?จาก|ผู้\s*(?:ส่ง|โอน))\s*[:：]?\s*", re.IGNORECASE)
RECIPIENT = re.compile(
    r"^(?:recipient(?: name)?|payee|to)(?:\s|[:：]|$)"
    r"|^(?:(?:ชื่อ\s*|บัญชี\s*)?ผู้\s*รับ(?:\s*เงิน)?|(?:โอน\s*)?ไป\s*ยัง|โอน\s*เข้า|ถึง)"
    r"\s*[:：]?\s*",
    re.IGNORECASE,
)
ACCOUNT = re.compile(r"^(?:account(?: no\.?)?|เลขบัญชี)\s*[:：]?\s*([0-9][0-9 -]+)$", re.IGNORECASE)
SLIP_METADATA = re.compile(
    r"\b(?:bank|account|balance|reference|ref|qr|promptpay|date|time|fee|amount|THB)\b"
    r"|ธนาคาร|กรุงไทย|กสิกรไทย|ไทยพาณิชย์|กรุงเทพ|ออมสิน|พร้อมเพย์|ทหารไทย|ทีเอ็มบี|ทีทีบี|ยูโอบี"
    r"|เกียรตินาคิน|ซีไอเอ็มบี|แลนด์แอนด์เฮ้าส์|ทิสโก้|ไทยเครดิต|อาคารสงเคราะห์"
    r"|เลข\s*ที่|เลข\s*บัญชี|ยอด|อ้างอิง|วัน\s*ที่|เวลา|ค่าธรรมเนียม|สแกน|คิวอาร์|ชำระเงิน",
    re.IGNORECASE,
)
NAME_CUE = re.compile(r"^(?:นาง\s*สาว|น\s*\.\s*ส\s*\.|นาย|นาง|บริษัท|ร้าน|ห้างหุ้นส่วน)")
ACCOUNT_ROW = re.compile(r"[0-9xX*•][0-9xX*• .-]{2,}")
THAI_TOKEN_GAP = re.compile(r"(?<=[ก-๙])\s+(?=[ก-๙])")


@dataclass(frozen=True)
class SlipLine:
    text: str
    x: float
    y: float
    height: float
    right: float = 0.0


def slip_lines(tsv: str, width: int, height: int, *, join_thai: bool = False) -> list[SlipLine]:
    groups: dict[tuple[str, ...], list[tuple[int, int, int, str, int]]] = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t"):
        if row.get("level") != "5" or not (text := (row.get("text") or "").strip()):
            continue
        try:
            left, top, box_height = (int(row[key]) for key in ("left", "top", "height"))
            box_width = int(row.get("width") or 0)
            key = tuple(row[name] for name in ("page_num", "block_num", "par_num", "line_num"))
        except (TypeError, ValueError, KeyError):
            continue
        groups.setdefault(key, []).append((left, top, box_height, text, box_width))
    lines = []
    for words in groups.values():
        words.sort()
        top = min(word[1] for word in words)
        bottom = max(word[1] + word[2] for word in words)
        text = words[0][3]
        for previous, word in zip(words, words[1:]):
            gap = word[0] - (previous[0] + previous[4])
            adjacent_thai = THAI_TOKEN_GAP.search(previous[3][-1] + " " + word[3][0])
            separator = "" if join_thai and previous[4] and adjacent_thai and gap < (bottom - top) * 0.18 else " "
            text += separator + word[3]
        lines.append(SlipLine(text, words[0][0] / width,
                              (top + bottom) / (2 * height), (bottom - top) / height,
                              max(word[0] + word[4] for word in words) / width))
    return sorted(lines, key=lambda line: line.y)


def section_matches_account(lines: list[SlipLine], owner_hash: str) -> bool:
    for line in lines:
        match = ACCOUNT.fullmatch(line.text.translate(THAI_DIGITS))
        if match:
            digits = re.sub(r"\D", "", match[1])
            if 10 <= len(digits) <= 16 and sha256(digits.encode()).hexdigest() == owner_hash:
                return True
    return False


def visual_arrow(image: Image.Image, sender: SlipLine, recipient: SlipLine) -> float | None:
    """Look for a dark arrow with a shaft and two tips in the left-side gap."""
    width, height = image.size
    top, bottom = sender.y + sender.height, recipient.y - recipient.height
    if bottom - top < 0.04:
        return None
    left, right = max(0, min(sender.x, recipient.x) - 0.06), min(0.48, recipient.x + 0.24)
    crop = image.crop((round(left * width), round(top * height), round(right * width), round(bottom * height)))
    if crop.width < 8 or crop.height < 8:
        return None
    crop.thumbnail((160, 160))
    pixels = ImageOps.autocontrast(crop).load()
    for size in (4, 6, 9):
        for y in range(size, crop.height - size):
            for x in range(size + 2, crop.width - size - 2):
                shaft = ((x, y - size), (x, y), (x, y + size))
                half = size // 2
                wings = ((x - size, y), (x + size, y), (x - half, y + half), (x + half, y + half))
                corners = ((x - size - 2, y + size), (x + size + 2, y + size))
                if all(pixels[p] < 90 for p in (*shaft, *wings)) and all(pixels[p] > 175 for p in corners):
                    return top + (bottom - top) * y / crop.height
    return None


def name_only(text: str) -> str:
    compact = THAI_TOKEN_GAP.sub("", text)
    if (SENDER.match(compact) or RECIPIENT.match(compact) or KRUNGSRI.search(compact)
            or SLIP_METADATA.search(compact) or ACCOUNT_ROW.fullmatch(text.translate(THAI_DIGITS))):
        return ""
    name = safe_label(text)
    return name if any(character.isalpha() for character in name) else ""


def recipient_name(lines: list[SlipLine], anchor: SlipLine, *, require_name_cue: bool = False) -> str:
    label = THAI_TOKEN_GAP.sub("", anchor.text)
    match = RECIPIENT.match(label)
    inline = label[match.end():].lstrip(" :：") if match else ""

    if inline and (name := name_only(inline)):
        return name
    names = {name for line in lines if line is not anchor and (name := name_only(line.text))}
    marked = {name for name in names if NAME_CUE.match(THAI_TOKEN_GAP.sub("", name))}
    candidates = marked if marked or require_name_cue else names
    return next(iter(candidates)) if len(candidates) == 1 else ""


def recipient_rows(lines: list[SlipLine], anchor: SlipLine, depth: float) -> list[SlipLine]:
    """Allow columns on the same row and names stacked under the label."""
    return [line for line in lines if line is not anchor
            and ((abs(line.y - anchor.y) <= 0.015 and line.x >= anchor.x + 0.04)
                 or (anchor.y < line.y <= anchor.y + depth and line.x >= anchor.x - 0.03))]


def is_account_row(text: str) -> bool:
    digits = text.translate(THAI_DIGITS)
    return bool(ACCOUNT.fullmatch(digits) or (
        ACCOUNT_ROW.fullmatch(digits) and any(character.isdigit() for character in digits)
        and len(re.sub(r"[ .-]", "", digits)) >= 8
    ))


def recipient_crop(image: Image.Image, lines: list[SlipLine]) -> Image.Image | None:
    """Locate the lower text column using a label or two vertically aligned account rows."""
    labels = [line for line in lines if 0.30 <= line.y <= 0.77 and line.x < 0.20
              and RECIPIENT.match(THAI_TOKEN_GAP.sub("", line.text))]
    senders = [line for line in lines if 0.12 <= line.y <= 0.60
               and SENDER.match(THAI_TOKEN_GAP.sub("", line.text))]
    if len(labels) > 1:
        return None
    accounts = [line for line in lines if 0.20 <= line.x <= 0.72 and is_account_row(line.text)]
    if labels:
        label = labels[0]
        if any(sender.y >= label.y - 0.07 for sender in senders):
            return None
        left, top, bottom = max(0.20, label.x + 0.10), label.y - 0.025, label.y + 0.085
        lower_accounts = [line for line in accounts if label.y < line.y <= label.y + 0.14]
    else:
        lower_accounts = [line for line in accounts if 0.44 <= line.y <= 0.77
                          and any(0.14 <= line.y - upper.y <= 0.36 and abs(line.x - upper.x) <= 0.06
                                  for upper in accounts)]
        if len(lower_accounts) != 1:
            return None
        account = lower_accounts[0]
        left, top, bottom = account.x - 0.025, account.y - 0.08, account.y
        if any(sender.y >= top - 0.04 for sender in senders):
            return None
    if len(lower_accounts) > 1:
        return None
    if lower_accounts:
        account = lower_accounts[0]
        left = max(left, account.x - 0.025)
        bottom = min(bottom, account.y - account.height / 2 - 0.004)
    if bottom - top < 0.018:
        return None
    width, height = image.size
    return image.crop((round(left * width), round(top * height), round(0.89 * width), round(bottom * height)))


def compact_recipient_crop(image: Image.Image, lines: list[SlipLine]) -> Image.Image | None:
    """Isolate the right-hand name row between the transfer arrow and lower account."""
    accounts = [line for line in lines if 0.12 <= line.y <= 0.53 and line.x >= 0.50 and line.right >= 0.82
                and is_account_row(line.text) and re.search(r"[xX*•]{2,}", line.text)]
    if len(accounts) != 2:
        return None
    upper, lower = sorted(accounts, key=lambda line: line.y)
    gap = lower.y - upper.y
    if not (upper.y <= 0.32 and 0.10 <= gap <= 0.24 and abs(upper.right - lower.right) <= 0.025):
        return None
    top = lower.y - 0.58 * gap
    bottom = lower.y - lower.height / 2 - 0.004
    arrows = [line for line in lines if line.x < 0.30 and upper.y < line.y < bottom
              and line.text.strip() in ("↓", "⬇", "▼", "▽")]
    if len(arrows) == 1:
        top = max(top, arrows[0].y + arrows[0].height / 2)
    if bottom - top < 0.018:
        return None
    width, height = image.size
    return image.crop((round(0.34 * width), round(top * height),
                       round(min(1.0, lower.right + 0.015) * width), round(bottom * height)))


def recognize_cropped_recipient(executable: str, crop: Image.Image, *, adaptive: bool = True) -> str:
    if crop.width < 8 or crop.height < 8:
        return ""
    scale = min(3, 1800 / crop.width, (MAX_RECEIPT_PIXELS / (crop.width * crop.height)) ** 0.5)
    enlarged = crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                           Image.Resampling.LANCZOS)
    if adaptive:
        background = enlarged.filter(ImageFilter.GaussianBlur(radius=12))
        flattened = ImageChops.subtract(enlarged, background, offset=255)
        contrasted = ImageOps.autocontrast(flattened)
        secondary = flattened.point(lambda value: 0 if value < 240 else 255)
    else:
        contrasted = secondary = ImageOps.autocontrast(enlarged)
    candidates: dict[str, list[str]] = {}
    for mode, prepared in ((6, contrasted), (7, secondary), (11, secondary)):
        padded = ImageOps.expand(prepared, border=12, fill=255)
        try:
            lines = slip_lines(run_ocr(executable, padded, mode, tsv=True, language="tha"),
                               *padded.size, join_thai=True)
        except (OSError, subprocess.SubprocessError):
            continue
        names = [name for line in lines if (name := name_only(line.text))
                 and re.fullmatch(r"[ก-๎ .'-]+", name)
                 and len(re.findall(r"[ก-ฮ]", NAME_CUE.sub("", name))) >= 4]
        if len(names) == 1:
            candidates.setdefault(THAI_TOKEN_GAP.sub("", names[0]), []).append(names[0])
        elif names:
            return ""
    if len(candidates) == 1:
        agreed, = candidates.values()
        if len(agreed) >= 2:
            return agreed[0]
    return ""


def krungsri_layout(draft: ReceiptDraft, lines: list[SlipLine], owner_hash: str = "", *,
                    image: Image.Image | None = None, fields_only: bool = False) -> ReceiptDraft:
    if not any(KRUNGSRI.search(THAI_TOKEN_GAP.sub("", line.text)) for line in lines):
        return draft
    senders = [line for line in lines if 0.12 <= line.y <= 0.53 and SENDER.match(THAI_TOKEN_GAP.sub("", line.text))]
    recipients = [line for line in lines if 0.30 <= line.y <= 0.77
                  and RECIPIENT.match(THAI_TOKEN_GAP.sub("", line.text))]
    paired = len(senders) == len(recipients) == 1 and senders[0].y < recipients[0].y
    if fields_only:
        return krungsri_fields(draft, lines, senders[0], recipients[0]) if paired else draft
    if len(recipients) == 1 and (not senders or recipients[0].y > max(line.y for line in senders)):
        recipient = recipients[0]
        name = recipient_name(recipient_rows(lines, recipient, 0.13), recipient)
    elif not recipients and len(senders) == 1:
        arrows = [line for line in lines if senders[0].y < line.y <= 0.65
                  and line.x < 0.50 and line.text.strip() in ("↓", "⬇", "▼", "▽")]
        name = ""
        if len(arrows) == 1:
            arrow_y = arrows[0].y
        elif not arrows and image is not None:
            arrow_y = visual_arrow(image, senders[0], SlipLine("", senders[0].x, 0.64, 0.02))
        else:
            arrow_y = None
        if arrow_y is not None:
            lower_labels = [line for line in lines if arrow_y + 0.035 <= line.y <= arrow_y + 0.16
                            and line.x < 0.20 and safe_label(line.text)
                            and not SLIP_METADATA.search(THAI_TOKEN_GAP.sub("", line.text))]
            if len(lower_labels) == 1:
                anchor = lower_labels[0]
                name = recipient_name(recipient_rows(lines, anchor, 0.06), anchor)
            elif not lower_labels:
                nearby = [line for line in lines if arrow_y + 0.025 <= line.y <= arrow_y + 0.18
                          and line.x >= 0.20]
                accounts = [line for line in nearby if is_account_row(line.text)]
                if len(accounts) == 1:
                    account = accounts[0]
                    preceding = [line for line in nearby if 0 < account.y - line.y <= 0.09
                                 and abs(line.x - account.x) <= 0.07]
                    name = recipient_name(preceding, account)
                elif not accounts and len(arrows) == 1:
                    name = recipient_name(nearby, arrows[0], require_name_cue=True)
    else:
        name = ""
    if not paired:
        return replace(draft, merchant=name)
    sender, recipient = senders[0], recipients[0]
    arrows = [line for line in lines if sender.y < line.y < recipient.y
              and line.x < 0.50 and line.text.strip() in ("↓", "⬇", "▼", "▽")]
    arrow_y = arrows[0].y if len(arrows) == 1 else None
    if arrow_y is None and image is not None:
        arrow_y = visual_arrow(image, sender, recipient)
    boundary = arrow_y if arrow_y is not None else recipient.y
    lower = [line for line in lines if recipient.y - 0.025 <= line.y <= recipient.y + 0.13
             and line.x >= max(0.20, recipient.x + 0.04)]
    upper = [line for line in lines if sender.y <= line.y < boundary]
    owner_is_sender = bool(owner_hash) and section_matches_account(upper, owner_hash)
    owner_is_recipient = bool(owner_hash) and section_matches_account(lower, owner_hash)
    direction = "unknown"
    if owner_is_sender != owner_is_recipient:
        direction = "out" if owner_is_sender else "in"

    kind = "internal transfer" if owner_is_sender and owner_is_recipient else draft.kind
    if kind == "expense":
        kind = "unknown"
    return replace(krungsri_fields(draft, lines, sender, recipient), merchant=name, kind=kind, direction=direction)


def krungsri_fields(draft: ReceiptDraft, lines: list[SlipLine], sender: SlipLine, recipient: SlipLine) -> ReceiptDraft:
    amounts = []
    for line in lines:
        if line.x >= 0.40 and line.y > max(0.56, recipient.y + 0.08):
            value = parse_receipt(line.text, fields_only=True).amount
            if value is not None:
                amounts.append((line.height, value))
    prominent = sorted(amounts, reverse=True)
    amount = draft.amount
    if prominent and (len(prominent) == 1 or prominent[0][0] > prominent[1][0] * 1.25):
        amount = prominent[0][1]
    header = parse_receipt("\n".join(line.text for line in lines if line.y < sender.y), fields_only=True)
    return replace(draft, amount=amount, day=header.day or draft.day,
                   local_time=header.local_time if header.day else draft.local_time)


def recognize_receipt(image_bytes: bytes, *, fields_only: bool = False) -> ReceiptDraft:
    if not 0 < len(image_bytes) <= MAX_RECEIPT_BYTES:
        raise ValueError("Upload one PNG or JPEG image no larger than 5 MB.")
    try:
        with Image.open(io.BytesIO(image_bytes), formats=("PNG", "JPEG")) as image:
            if image.width * image.height > MAX_RECEIPT_PIXELS or getattr(image, "is_animated", False):
                raise ValueError("Upload a single image with at most 12 megapixels.")
            oriented = ImageOps.exif_transpose(image)
            if "A" in oriented.getbands() or "transparency" in oriented.info:
                foreground = oriented.convert("RGBA")
                background = Image.new("RGBA", foreground.size, "white")
                oriented = Image.alpha_composite(background, foreground)
            grayscale = oriented.convert("L")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError):
        raise ValueError("The attachment could not be decoded as a PNG or JPEG.") from None
    fallback = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Tesseract-OCR/tesseract.exe"
    executable = shutil.which("tesseract") or (str(fallback) if fallback.is_file() else None)
    if not executable:
        raise ValueError("Local Tesseract is unavailable. Ask the bot operator to install Thai and English OCR.")
    try:
        primary = run_ocr(executable, grayscale, 6)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("Local OCR failed. Check Thai and English language files or try a clearer image.") from None
    draft = parse_receipt(primary, fields_only=fields_only)
    text = primary
    needs_fallback = draft.local_time is None if fields_only else draft.kind == "unknown"
    if draft.amount is None or draft.day is None or needs_fallback:
        enhanced = ImageOps.autocontrast(grayscale)
        width, height = enhanced.size
        if width < 700 and width * height * 4 <= MAX_RECEIPT_PIXELS:
            enhanced = enhanced.resize((width * 2, height * 2), Image.Resampling.LANCZOS)
        try:
            text += "\n\n" + run_ocr(executable, enhanced, 11)
            draft = parse_receipt(text, fields_only=fields_only)
        except (OSError, subprocess.SubprocessError):
            pass
    if KRUNGSRI.search(THAI_TOKEN_GAP.sub("", text)):
        if draft.kind == "expense":
            draft = replace(draft, kind="unknown")
        if not fields_only:
            draft = replace(draft, direction="unknown", merchant="")
        try:
            lines = slip_lines(run_ocr(executable, grayscale, 11, tsv=True), *grayscale.size)
        except (OSError, subprocess.SubprocessError):
            return draft
        if fields_only:
            return krungsri_layout(draft, lines, fields_only=True)
        owner_hash = config().get("SPENDING_RECEIPT_OWNER_ACCOUNT_SHA256", "").strip().lower()
        draft = krungsri_layout(draft, lines, owner_hash, image=grayscale)
        if not draft.merchant:
            crop = compact_recipient_crop(grayscale, lines)
            if crop is not None:
                return replace(draft, merchant=recognize_cropped_recipient(executable, crop, adaptive=False))
            crop = recipient_crop(grayscale, lines)
            if crop is not None:
                return replace(draft, merchant=recognize_cropped_recipient(executable, crop))
        return draft
    return draft
