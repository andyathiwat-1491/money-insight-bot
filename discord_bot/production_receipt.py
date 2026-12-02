"""Discord confirmation controls for the dedicated Production receipt writer."""

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

import discord
from discord import app_commands

from services.expense import parse_expense_amount
from services.mvp import DuplicateReceiptError
from services.production_receipt import ConfirmedReceipt, save_production_receipt
from services.receipt import ReceiptDraft, receipt_date_time
from services.spending import BANGKOK


RECEIPT_CATEGORY_LABELS = {
    "ค่าอาหาร": ("food",),
    "ค่ากาแฟ": ("coffee",),
    "ค่าน้ำ": ("water", "water bill"),
    "ค่าไฟ": ("electricity", "electricity bill"),
    "ค่าของใช้ในบ้าน": ("household supplies", "household"),
    "ค่าอินเทอร์เน็ต": ("internet", "internet bill"),
    "ค่าสินค้าทั่วไป": ("general goods", "general merchandise"),
}


def receipt_category_options(categories: dict[str, str]) -> list[discord.SelectOption]:
    by_name = {name.strip().casefold(): category for name, category in categories.items()}
    options = []
    used = set()
    for label, aliases in RECEIPT_CATEGORY_LABELS.items():
        category = next((by_name[name] for name in (label, *aliases) if name in by_name), None)
        if category is not None:
            options.append(discord.SelectOption(label=label, value=category))
            used.add(category)
    for name, category in sorted(categories.items()):
        if category not in used:
            options.append(discord.SelectOption(label=name[:100], value=category))
    return options


def expense_category_choices(categories: dict[str, str], current: str) -> list[app_commands.Choice[str]]:
    names = {identity: name for name, identity in categories.items()}
    search = current.strip().casefold()
    return [
        app_commands.Choice(name=option.label, value=names[option.value])
        for option in receipt_category_options(categories)
        if len(names[option.value]) <= 100
        and (search in option.label.casefold() or search in names[option.value].casefold())
    ][:25]


@dataclass
class ReceiptReviewItem:
    number: int
    draft: ReceiptDraft
    attachment: int
    image_hash: str
    category: str | None = None


class EditReceiptDetails(discord.ui.Modal, title="แก้ยอดและวันที่ของสลิป"):
    def __init__(self, review: "ProductionReceiptReview", item: ReceiptReviewItem) -> None:
        super().__init__(timeout=180)
        self.review = review
        self.item = item
        draft = item.draft
        self.amount = discord.ui.TextInput(
            label="จำนวนเงิน (บาท)", max_length=32,
            default=f"{draft.amount:.2f}" if draft.amount is not None else None,
        )
        self.when = discord.ui.TextInput(
            label="วันและเวลา (YYYY-MM-DD HH:MM)", max_length=32,
            default=f"{draft.day:%Y-%m-%d} {draft.local_time:%H:%M}" if draft.day and draft.local_time else None,
        )
        self.add_item(self.amount)
        self.add_item(self.when)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.review.interaction_check(interaction):
            return
        if self.review.is_finished() or self.review.is_processed(self.item.number):
            await interaction.response.send_message("ไม่สามารถแก้รูปนี้ได้แล้ว", ephemeral=True)
            return
        try:
            amount = parse_expense_amount(self.amount.value)
            day, clock = receipt_date_time(self.when.value)
            if clock is None:
                raise ValueError
        except ValueError:
            await interaction.response.send_message("กรุณาระบุยอด วันที่ และเวลาให้ถูกต้อง", ephemeral=True)
            return
        self.item.draft = replace(self.item.draft, amount=amount, day=day, local_time=clock)
        await self.review.refresh_message(interaction)


class ReceiptCategorySelect(discord.ui.Select):
    def __init__(self, item: ReceiptReviewItem, categories: dict[str, str], row: int, *, saved: bool) -> None:
        options = receipt_category_options(categories)
        for option in options:
            option.default = option.value == item.category
        super().__init__(
            placeholder=f"รูปที่ {item.number} · เลือกหมวดรายจ่าย",
            options=options, row=row, disabled=saved,
        )
        self.item = item

    async def callback(self, interaction: discord.Interaction) -> None:
        if (self.view.is_processed(self.item.number) or len(self.values) != 1
                or self.values[0] not in self.view.categories.values()):
            await interaction.response.send_message("ไม่สามารถเปลี่ยนหมวดของรูปนี้ได้", ephemeral=True)
            return
        self.item.category = self.values[0]
        for option in self.options:
            option.default = option.value == self.item.category
        await self.view.refresh_message(interaction)


class EditReceiptButton(discord.ui.Button):
    def __init__(self, item: ReceiptReviewItem, *, saved: bool) -> None:
        super().__init__(label=f"แก้รูป {item.number}", row=3, disabled=saved)
        self.item = item

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(EditReceiptDetails(self.view, self.item))


class ProductionReceiptReview(discord.ui.View):
    PAGE_SIZE = 3

    def __init__(
        self, settings: dict[str, str], categories: dict[str, str], *, owner: int,
        guild: int, application: int, message: int, dm_channel: int | None = None,
        items: tuple[ReceiptReviewItem, ...] = (), summary: str = "",
    ) -> None:
        super().__init__(timeout=600)
        self.settings = settings
        self.categories = categories
        self.owner = owner
        self.guild = guild
        self.application = application
        self.message = message
        self.dm_channel = dm_channel
        self.items = items
        self.summary = summary
        self.page = 0
        self.saving = False
        self.saved: set[int] = set()
        self.duplicates: set[int] = set()
        self.failed: set[int] = set()
        self.refresh_controls()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        same_channel = (
            interaction.guild_id == self.guild if self.dm_channel is None
            else interaction.guild_id is None and interaction.channel_id == self.dm_channel
        )
        if not same_channel or interaction.application_id != self.application or interaction.user.id != self.owner:
            await interaction.response.send_message("เฉพาะเจ้าของรายการที่ยืนยันได้", ephemeral=True)
            return False
        if self.saving:
            await interaction.response.send_message("กำลังบันทึกชุดนี้อยู่", ephemeral=True)
            return False
        return True

    def pending(self) -> list[ReceiptReviewItem]:
        return [item for item in self.items if not self.is_processed(item.number)]

    def is_processed(self, number: int) -> bool:
        return number in self.saved or number in self.duplicates

    def refresh_controls(self) -> None:
        for child in self.children:
            if child.row != 4:
                self.remove_item(child)
        self.previous_page.disabled = self.page == 0
        self.next_page.disabled = (self.page + 1) * self.PAGE_SIZE >= len(self.items)
        if len(self.items) == 1:
            self.remove_item(self.previous_page)
            self.remove_item(self.next_page)
            self.save_batch.label = "บันทึกสลิป"
        categories_available = 1 <= len(self.categories) <= 25
        self.save_batch.disabled = not self.pending() or not categories_available
        start = self.page * self.PAGE_SIZE
        for row, item in enumerate(self.items[start:start + self.PAGE_SIZE]):
            saved = self.is_processed(item.number)
            if categories_available:
                self.add_item(ReceiptCategorySelect(item, self.categories, row, saved=saved))
            self.add_item(EditReceiptButton(item, saved=saved))

    def content(self) -> str:
        single = len(self.items) == 1
        lines = ["**ตรวจสลิปก่อนบันทึก**" if single else "**ตรวจสลิปก่อนบันทึกทั้งชุด**", self.summary]
        category_labels = {option.value: option.label for option in receipt_category_options(self.categories)}
        for item in self.items:
            draft = item.draft
            amount = f"{draft.amount:,.2f} บาท" if draft.amount is not None else "รอระบุยอด"
            when = f"{draft.day} {draft.local_time:%H:%M}" if draft.day and draft.local_time else "รอระบุวันและเวลา"
            category = category_labels.get(item.category, "รอเลือกหมวด")[:50]
            status = ""
            if item.number in self.saved:
                status = " · บันทึกแล้ว"
            elif item.number in self.duplicates:
                status = " · สลิปซ้ำ ระบบไม่ได้เพิ่มรายการใหม่"
            elif item.number in self.failed:
                status = " · ยังยืนยันผลไม่ได้"
            lines.append(f"รูป {item.number} · {amount} · {when} · {category}{status}")
        if self.failed:
            lines.append("ตรวจประวัติรายการก่อนลองบันทึกอีกครั้ง")
        elif self.pending():
            lines.append("เลือกหมวดแล้วกด **บันทึกสลิป**" if single else
                         "เลือกหมวดของแต่ละรูปให้ครบทุกหน้า แล้วกด **บันทึกทั้งชุด**")
        elif self.saved:
            lines.append(f"**บันทึกรายจ่ายจากสลิปแล้ว {len(self.saved)} รูป**")
        if not 1 <= len(self.categories) <= 25:
            lines.append("บัญชีต้องมีหมวดรายจ่าย 1–25 หมวด")
        pages = max(1, (len(self.items) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        if pages > 1:
            lines.append(f"หน้า {self.page + 1}/{pages}")
        return "\n".join(lines)

    async def refresh_message(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(content=self.content(), view=self)

    @discord.ui.button(label="ก่อนหน้า", row=4)
    async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        self.refresh_controls()
        await self.refresh_message(interaction)

    @discord.ui.button(label="ถัดไป", row=4)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = min(self.page + 1, (len(self.items) - 1) // self.PAGE_SIZE)
        self.refresh_controls()
        await self.refresh_message(interaction)

    @discord.ui.button(label="บันทึกทั้งชุด", style=discord.ButtonStyle.success, row=4)
    async def save_batch(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        receipts = []
        incomplete = []
        for item in self.pending():
            draft = item.draft
            try:
                if not draft.day or draft.local_time is None or draft.amount is None or item.category not in self.categories.values():
                    raise ValueError
                receipts.append((item.number, ConfirmedReceipt(
                    self.owner, self.application, self.guild, self.message, item.attachment, item.image_hash,
                    datetime.combine(draft.day, draft.local_time, BANGKOK),
                    parse_expense_amount(format(draft.amount, "f")), UUID(item.category),
                )))
            except ValueError:
                incomplete.append(str(item.number))
        if incomplete:
            await interaction.response.send_message(
                f"กรุณาตรวจยอด วันเวลา และหมวดให้ครบสำหรับรูป {', '.join(incomplete)}", ephemeral=True,
            )
            return
        self.saving = True
        try:
            await interaction.response.defer()
            for number, receipt in receipts:
                try:
                    await asyncio.to_thread(save_production_receipt, self.settings, receipt)
                except DuplicateReceiptError:
                    self.duplicates.add(number)
                    self.failed.discard(number)
                except Exception as error:
                    self.failed.add(number)
                    code = getattr(error, "sqlstate", None)
                    if isinstance(code, str) and len(code) == 5 and code.isascii() and code.isalnum():
                        print(f"Receipt confirmation: PostgreSQL SQLSTATE {code}.", flush=True)
                else:
                    self.saved.add(number)
                    self.failed.discard(number)
            self.refresh_controls()
            await interaction.edit_original_response(content=self.content(), view=self)
        finally:
            self.saving = False
