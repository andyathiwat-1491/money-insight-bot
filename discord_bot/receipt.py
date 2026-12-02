"""Private Discord receipt preview and confirmation controls."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

import discord

from services.mvp import DemoStore, DuplicateReceiptError, ExpiredReceiptError, StoreError
from services.receipt import ReceiptDraft, name_only, receipt_amount, receipt_date_time
from services.spending import EXPENSE_CATEGORIES


MAX_BATCH_IMAGES = 10


@dataclass(frozen=True)
class ReceiptSource:
    actor: int
    application: int
    event: int
    dm: bool = False

    def expense_event(self, number: int | None) -> int:
        if number is None:
            return self.event
        # Use disjoint ranges for DM messages and modal submissions. SQLite stores the key as text.
        base = self.event + (1 << 64) if self.dm else self.event
        return -(base * MAX_BATCH_IMAGES + number)


class ReceiptUpload(discord.ui.Modal, title="อัปโหลดใบเสร็จ"):
    def __init__(self, submit: Callable[[discord.Interaction, list[discord.Attachment]], Awaitable[None]],
                 *, single: bool = False) -> None:
        super().__init__(timeout=300)
        self.submit = submit
        self.files = discord.ui.FileUpload(min_values=1, max_values=1 if single else MAX_BATCH_IMAGES, required=True)
        label = "รูปใบเสร็จ 1 รูป (PNG หรือ JPEG)" if single else "รูปใบเสร็จ (PNG หรือ JPEG รวมไม่เกิน 10 รูป)"
        self.add_item(discord.ui.Label(text=label, component=self.files))
        self.additional_files = []
        for number in range(1, 1 if single else 5):
            upload = discord.ui.FileUpload(min_values=0, max_values=1, required=False)
            self.additional_files.append(upload)
            self.add_item(discord.ui.Label(text=f"แนบเพิ่มทีละรูป ({number}/4)", component=upload))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.is_finished():
            await interaction.response.send_message("หน้าต่างอัปโหลดหมดอายุแล้ว", ephemeral=True)
            return
        self.stop()
        images = [image for upload in (self.files, *self.additional_files) for image in upload.values]
        await self.submit(interaction, images)


@dataclass
class ReceiptBatch:
    total: int
    pending: deque[tuple[int, ReceiptDraft, str]] = field(default_factory=deque)
    saved: int = 0
    duplicates: int = 0
    skipped: int = 0
    failed: int = 0
    generation: int | None = None
    active_hashes: set[str] | None = field(default=None, repr=False)

    def release(self, image_hash: str) -> None:
        if self.active_hashes is not None:
            self.active_hashes.discard(image_hash)

    def discard_pending(self) -> None:
        for _, _, image_hash in self.pending:
            self.release(image_hash)
        self.pending.clear()

    def summary(self) -> str:
        return (
            f"**สรุปใบเสร็จ {self.total} รูป**\n"
            f"ยืนยันและบันทึกแล้ว: {self.saved}\n"
            f"รูปซ้ำ: {self.duplicates}\nข้าม: {self.skipped}\nอ่านหรือบันทึกไม่สำเร็จ: {self.failed}"
        )

    def next_preview(self, store: DemoStore, source: ReceiptSource,
                     edit_message: Callable[..., Awaitable[object]]) -> tuple[str, "ReceiptPreview | None"]:
        if not self.pending:
            return self.summary(), None
        number, draft, image_hash = self.pending.popleft()
        preview = ReceiptPreview(store, source, draft, image_hash, edit_message, batch=self, number=number,
                                 generation=self.generation)
        return preview.content(), preview


class ReceiptEdit(discord.ui.Modal, title="แก้ไขข้อมูล"):
    amount = discord.ui.TextInput(label="จำนวนเงิน (THB)", max_length=24)
    day = discord.ui.TextInput(
        label="วันที่และเวลา (กรุงเทพฯ)", placeholder="2026-11-01 10:10:55", max_length=50
    )
    recipient = discord.ui.TextInput(
        label="ชื่อผู้รับ", placeholder="กรอกชื่อผู้รับหรือเว้นว่างได้", required=False, max_length=80
    )

    def __init__(self, preview: "ReceiptPreview") -> None:
        super().__init__(timeout=300)
        self.preview = preview
        draft = preview.draft
        self.amount.default = format(draft.amount, ".2f") if draft.amount is not None else ""
        self.day.default = preview.date_text()
        self.recipient.default = draft.merchant

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.preview.interaction_check(interaction):
            return
        try:
            day, local_time = receipt_date_time(self.day.value)
            if local_time is None:
                raise ValueError("กรุณาระบุวันที่และเวลา เช่น 2026-11-01 10:10:55")
            recipient = name_only(self.recipient.value)
            if self.recipient.value.strip() and not recipient:
                raise ValueError("กรุณากรอกเฉพาะชื่อผู้รับ โดยไม่ใส่เลขบัญชีหรือข้อมูลอ้างอิง")
            draft = replace(self.preview.draft, amount=receipt_amount(self.amount.value),
                            day=day, local_time=local_time, merchant=recipient)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self.preview.draft = draft
        self.preview.confirm.disabled = not self.preview.can_confirm()
        self.preview.updating = True
        try:
            await interaction.response.edit_message(content=self.preview.content(), view=self.preview)
            self.preview.refresh_editor(interaction)
        finally:
            self.preview.updating = False


class ReceiptPreview(discord.ui.View):
    def __init__(self, store: DemoStore, source: ReceiptSource, draft: ReceiptDraft, image_hash: str,
                 edit_message: Callable[..., Awaitable[object]], *, batch: ReceiptBatch | None = None,
                 number: int = 1, generation: int | None = None) -> None:
        super().__init__(timeout=300)
        self.store = store
        self.source = source
        self.edit_message = edit_message
        self.batch = batch
        self.number = number
        self.generation = generation
        self.draft = replace(draft, merchant=name_only(draft.merchant))
        self.image_hash = image_hash
        self.category = ""
        self.saving = False
        self.updating = False
        self.select_category.options = [
            discord.SelectOption(label=category, value=category) for category in EXPENSE_CATEGORIES
        ]
        self.confirm.disabled = not self.can_confirm()
        if batch is not None:
            self.cancel.label = "ข้ามใบเสร็จนี้"
        else:
            self.remove_item(self.cancel_batch)

    def can_confirm(self) -> bool:
        amount = self.draft.amount
        return (self.draft.kind in ("unknown", "expense") and self.draft.direction != "in"
                and amount is not None and amount.is_finite() and amount > 0 and self.draft.day is not None
                and self.draft.local_time is not None and self.category in EXPENSE_CATEGORIES)

    def date_text(self) -> str:
        if self.draft.day is None:
            return ""
        day = self.draft.day.isoformat()
        return f"{day} {self.draft.local_time.isoformat()}" if self.draft.local_time else day

    def content(self) -> str:
        amount = f"{self.draft.amount:,.2f} THB" if self.draft.amount is not None else "กรุณาแก้ไข"
        date_and_time = self.date_text() if self.draft.local_time is not None else "กรุณาแก้ไข"
        recipient = discord.utils.escape_markdown(self.draft.merchant) or "ไม่พบข้อมูล (แก้ไขได้)"
        title = f"**ใบเสร็จ {self.number} จาก {self.batch.total}**" if self.batch else "**Receipt Preview**"
        category = f" {self.category or 'ยังไม่ได้เลือก'}" if self.batch else ""
        return (
            f"{title}\n\n"
            f"จำนวนเงิน: {amount}\nวันที่และเวลา: {date_and_time or 'กรุณาแก้ไข'}\n"
            f"ชื่อผู้รับ: {recipient}\n\n"
            f"ประเภทค่าใช้จ่าย:{category}"
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.source.actor or self.is_finished() or self.saving or self.updating:
            await interaction.response.send_message(
                "This receipt preview is unavailable or already being saved.", ephemeral=True
            )
            return False
        return True

    def refresh_editor(self, interaction: discord.Interaction) -> None:
        if not self.source.dm:
            self.edit_message = interaction.edit_original_response

    @discord.ui.select(
        placeholder="Select Expense Category",
        min_values=1,
        max_values=1,
        row=0,
    )
    async def select_category(self, interaction: discord.Interaction, menu: discord.ui.Select) -> None:
        if len(menu.values) != 1 or menu.values[0] not in EXPENSE_CATEGORIES:
            await interaction.response.send_message("กรุณาเลือกประเภทค่าใช้จ่ายจากเมนู", ephemeral=True)
            return
        category = menu.values[0]
        self.category = category
        for option in menu.options:
            option.default = option.value == category
        self.confirm.disabled = not self.can_confirm()
        self.updating = True
        try:
            if self.batch:
                await interaction.response.edit_message(content=self.content(), view=self)
            else:
                await interaction.response.edit_message(view=self)
            self.refresh_editor(interaction)
        finally:
            self.updating = False

    @discord.ui.button(label="แก้ไขข้อมูล", style=discord.ButtonStyle.secondary, row=1)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ReceiptEdit(self))

    @discord.ui.button(label="ยืนยันรายจ่าย", style=discord.ButtonStyle.success, row=1)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.can_confirm():
            await interaction.response.send_message(
                "กรุณาระบุจำนวนเงิน วันที่และเวลา และเลือกประเภทค่าใช้จ่ายก่อนยืนยัน", ephemeral=True
            )
            return
        try:
            event_id = self.source.expense_event(self.number if self.batch else None)
            expense = replace(self.draft, kind="expense").confirmed_expense(
                self.source.actor, self.source.application, event_id, self.category)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self.saving = True
        try:
            await interaction.response.defer()
        except discord.HTTPException:
            self.saving = False
            if self.is_finished():
                await self.on_timeout()
            return
        outcome = "saved"
        try:
            await asyncio.to_thread(self.store.save, expense, receipt_hash=self.image_hash,
                                    receipt_generation=self.generation)
        except ExpiredReceiptError as error:
            self.refresh_editor(interaction)
            await self.show_next(self.edit_message, self.close_review(str(error)), None)
            return
        except StoreError as error:
            outcome = "duplicates" if isinstance(error, DuplicateReceiptError) else "failed"
            if self.batch is None:
                self.stop()
                await interaction.edit_original_response(content=str(error), view=None)
        except Exception:
            outcome = "failed"
            if self.batch is None:
                await interaction.followup.send(
                    "Couldn't confirm the receipt save. Check /summary before retrying.", ephemeral=True
                )
        else:
            if self.batch is None:
                self.stop()
                recipient = discord.utils.escape_markdown(expense.note) or "ไม่ระบุ"
                await interaction.edit_original_response(
                    content=(
                        "✅ บันทึกรายจ่ายสำเร็จ\n\n"
                        f"จำนวนเงิน: {expense.amount:,.2f} THB\n"
                        f"วันที่: {expense.occurred_at:%d/%m/%Y}\n"
                        f"เวลา: {expense.occurred_at:%H:%M:%S}\n"
                        f"ชื่อผู้รับ: {recipient}\n"
                        f"ประเภทค่าใช้จ่าย: {expense.category}\n\n"
                        "บันทึกข้อมูลลง SQLite เรียบร้อยแล้ว"
                    ),
                    view=None,
                )
        finally:
            self.saving = False
        if self.batch:
            self.batch.saved += outcome == "saved"
            self.batch.duplicates += outcome == "duplicates"
            self.batch.failed += outcome == "failed"
            content, view = self.advance(interaction)
            await self.show_next(self.edit_message, content, view)

    def advance(self, interaction: discord.Interaction) -> tuple[str, "ReceiptPreview | None"]:
        self.stop()
        assert self.batch is not None
        self.batch.release(self.image_hash)
        self.refresh_editor(interaction)
        return self.batch.next_preview(self.store, self.source, self.edit_message)

    async def show_next(self, edit: Callable[..., Awaitable[object]], content: str,
                        view: "ReceiptPreview | None") -> None:
        try:
            await edit(content=content, view=view)
        except discord.HTTPException:
            if view:
                view.close_review("ไม่สามารถเปิดหน้าตรวจใบเสร็จได้")

    @discord.ui.button(label="ยกเลิก / ไม่ใช่รายจ่าย", style=discord.ButtonStyle.danger, row=1)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.batch:
            self.batch.skipped += 1
            content, view = self.advance(interaction)
            await self.show_next(interaction.response.edit_message, content, view)
            return
        self.stop()
        await interaction.response.edit_message(content="ยกเลิกใบเสร็จแล้ว", view=None)

    @discord.ui.button(label="ยกเลิกชุดนี้", style=discord.ButtonStyle.secondary, row=1)
    async def cancel_batch(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(content=self.close_review("ยกเลิกการตรวจใบเสร็จแล้ว"), view=None)

    def close_review(self, notice: str) -> str:
        self.stop()
        if self.batch:
            self.batch.skipped += 1 + len(self.batch.pending)
            self.batch.release(self.image_hash)
            self.batch.discard_pending()
            return f"{notice}\n\n{self.batch.summary()}"
        return notice

    async def on_timeout(self) -> None:
        if self.saving:
            return
        content = self.close_review("หมดเวลาตรวจใบเสร็จแล้ว")
        try:
            await self.edit_message(content=content, view=None)
        except discord.HTTPException:
            pass
