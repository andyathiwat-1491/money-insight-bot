"""Run Money Insight Bot for the configured Discord guild."""

import asyncio
from datetime import datetime
import logging
import sqlite3
from hashlib import sha256
from urllib.parse import urlsplit

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

from discord_bot.receipt import MAX_BATCH_IMAGES, ReceiptBatch, ReceiptPreview, ReceiptSource, ReceiptUpload
from discord_bot.production_receipt import ProductionReceiptReview, ReceiptReviewItem, expense_category_choices
from services.expense import MAX_DESCRIPTION_LENGTH, parse_expense_amount, validate_expense_description
from services.mvp import DemoStore, Expense, Store, StoreError, config, open_store, owner_id, today_report
from services.receipt import MAX_RECEIPT_BYTES, recognize_receipt
from services.production import ProductionStore, setting

RECEIPT_DESCRIPTION = "Privately review up to 10 Thai or English receipts in SQLite demo mode."
RECENT_DM_LIMIT = 1024
RECEIPT_COUNT_MESSAGE = "กรุณาเลือกรูปใบเสร็จ 1–10 รูป"
RECEIPT_BUSY_MESSAGE = "กำลังอ่านใบเสร็จชุดก่อนหน้า กรุณารอให้เสร็จแล้วส่งใหม่"


async def read_receipt_image(image: discord.Attachment) -> bytes:
    if not 0 < image.size <= MAX_RECEIPT_BYTES or image.content_type not in (None, "image/png", "image/jpeg"):
        raise ValueError("Upload a PNG or JPEG image up to 5 MB.")
    url = urlsplit(image.url)
    if url.scheme != "https" or url.netloc not in {"cdn.discordapp.com", "media.discordapp.net"}:
        raise ValueError("Invalid Discord attachment URL.")
    data = bytearray()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), auto_decompress=False) as session:
        async with session.get(image.url, allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError("Could not download the receipt.")
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(data) + len(chunk) > MAX_RECEIPT_BYTES:
                    raise ValueError("Upload a PNG or JPEG image up to 5 MB.")
                data.extend(chunk)
    if not data:
        raise ValueError("The receipt image is empty.")
    return bytes(data)


class MoneyInsightBot(discord.Client):
    def __init__(
        self, guild_id: int, store: Store | None = None, owner: int | None = None,
        *, production_receipt_preview: bool = False, production_receipt_settings: dict[str, str] | None = None,
    ) -> None:
        intents = discord.Intents.none()
        self.production = isinstance(store, ProductionStore)
        self.production_receipt_settings = production_receipt_settings
        self.production_commands = {"help", "expense"}
        if self.production and production_receipt_preview:
            self.production_commands.add("receipt")
        intents.dm_messages = not self.production
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none(), max_messages=None)
        self.development_guild = discord.Object(id=guild_id)
        self.store = store
        self.owner = owner
        self.receipt_lock = asyncio.Lock()
        self.recent_receipt_dms: dict[int, None] = {}
        self.active_dm_receipts: set[str] = set()
        self.dm_receipt_generation: int | None = None
        self.tree = app_commands.CommandTree(self)
        for name, description, callback in (
            ("help", "Show Money Insight Bot commands.", self.show_help),
            ("expense", "Record a THB expense.", self.record_expense),
            ("summary", "Show your spending for today in Bangkok.", self.show_summary),
            ("receipt", RECEIPT_DESCRIPTION, self.review_receipt),
        ):
            if self.production and name not in self.production_commands:
                continue
            command = app_commands.Command(name=name, description=description, callback=callback)
            if self.production and name == "expense":
                command.autocomplete("category")(self.expense_categories)
            self.tree.add_command(command, guild=self.development_guild)
        if self.production:
            return
        self.dm_receipt = app_commands.Command(
            name="receipt", description=RECEIPT_DESCRIPTION, callback=self.review_receipt,
            allowed_contexts=app_commands.AppCommandContext(
                guild=False, dm_channel=True, private_channel=False
            ),
            allowed_installs=app_commands.AppInstallationType(guild=True, user=False),
        )
        self.tree.add_command(self.dm_receipt)

    async def on_message(self, message: discord.Message) -> None:
        if (not isinstance(message.channel, discord.DMChannel) or message.guild is not None
                or message.author.id != self.owner or message.author.bot or message.webhook_id is not None
                or not message.attachments):
            return
        store = self.store
        application = self.application_id
        if not isinstance(store, DemoStore) or application is None:
            return
        if message.id in self.recent_receipt_dms:
            return
        self.recent_receipt_dms[message.id] = None
        if len(self.recent_receipt_dms) > RECENT_DM_LIMIT:
            del self.recent_receipt_dms[next(iter(self.recent_receipt_dms))]

        channel = message.channel
        view = None
        try:
            if len(message.attachments) > MAX_BATCH_IMAGES:
                await channel.send(RECEIPT_COUNT_MESSAGE)
                return
            if self.receipt_lock.locked():
                await channel.send(RECEIPT_BUSY_MESSAGE)
                return
            source = ReceiptSource(message.author.id, application, message.id, dm=True)
            async with self.receipt_lock:
                status = await channel.send("กำลังอ่านรูปใบเสร็จ…")
                batch, _ = await self.collect_receipts(store, source, message.attachments)
            content, view = batch.next_preview(store, source, status.edit)
            await status.edit(content=content, view=view)
        except discord.HTTPException:
            if view is not None:
                view.close_review("ไม่สามารถเปิดหน้าตรวจใบเสร็จได้")

    async def show_help(self, interaction: discord.Interaction) -> None:
        if self.production:
            await interaction.response.send_message(
                "**Money Insight Bot**\nUse /expense to record a THB expense. "
                "Sign in to the dashboard to review your spending.",
                ephemeral=True,
            )
            return
        mode = "Storage is in preview mode." if self.store is None else "Use synthetic transactions in this development bot."
        await interaction.response.send_message(
            f"**Money Insight Bot**\n/expense takes an amount, category and optional note.\n"
            f"/summary shows today's Bangkok total and one suggestion.\n"
            f"DM the bot 1–10 PNG or JPEG images, or use /receipt for a private upload in demo mode.\n{mode}",
            ephemeral=True,
        )

    async def show_summary(self, interaction: discord.Interaction) -> None:
        if self.store is None:
            await interaction.response.send_message("Storage is in preview mode.", ephemeral=True)
            return
        if interaction.user.id != self.owner:
            await interaction.response.send_message("This bot is limited to its configured owner.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            report = await asyncio.to_thread(today_report, self.store, interaction.user.id)
            message = discord.utils.escape_markdown(report)
        except Exception:
            message = "Couldn't load spending. Check the configured data store."
        await interaction.followup.send(message, ephemeral=True)

    async def expense_categories(
        self, interaction: discord.Interaction, current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id != self.development_guild.id or interaction.user.id != self.owner:
            return []
        return expense_category_choices(self.store.categories, current)

    @app_commands.describe(
        amount="Amount in THB, for example 125.50",
        category="Spending category, for example Food",
        description="Optional note about this expense",
    )
    async def record_expense(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[str, 1, 32],
        category: app_commands.Range[str, 1, 100],
        description: app_commands.Range[str, 1, MAX_DESCRIPTION_LENGTH] | None = None,
    ) -> None:
        if isinstance(self.store, ProductionStore) and interaction.guild_id != self.store.guild:
            await interaction.response.send_message("This command is limited to the Production guild.", ephemeral=True)
            return
        if self.store is not None and interaction.user.id != self.owner:
            await interaction.response.send_message("This bot is limited to its configured owner.", ephemeral=True)
            return
        await self.save_expense(interaction, amount, category, description)

    async def save_expense(self, interaction: discord.Interaction, amount: str, category: str,
                           description: str | None, *, booked_at: datetime | None = None) -> None:
        try:
            expense_amount = parse_expense_amount(amount)
            note = validate_expense_description(description)
            category = category.strip()
            if not 1 <= len(category) <= 100:
                raise ValueError("Enter a category of 1 to 100 characters.")
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return

        details = f"{expense_amount:,.2f} THB · {discord.utils.escape_markdown(category)}"
        if booked_at is not None:
            details += f" · {booked_at:%d/%m/%Y}"
        if self.store is None:
            await interaction.response.send_message(f"**Preview only**\n{details}", ephemeral=True)
            return

        expense = Expense(
            interaction.user.id, interaction.application_id, interaction.id,
            booked_at if booked_at is not None else interaction.created_at, expense_amount, category, note,
        )
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await asyncio.to_thread(self.store.save, expense)
            message = f"**Expense saved**\n{details}"
        except StoreError as error:
            message = str(error)
        except Exception:
            message = ("Couldn't confirm the save. Check the dashboard before submitting again."
                       if self.production else "Couldn't confirm the save. Check /summary before submitting again.")
        await interaction.followup.send(message, ephemeral=True)

    async def receipt_store(self, interaction: discord.Interaction) -> DemoStore | None:
        if not isinstance(self.store, DemoStore):
            await interaction.response.send_message(
                "Receipt intake requires SQLite demo mode. Ask the bot operator to check SPENDING_MODE.",
                ephemeral=True,
            )
            return
        if interaction.user.id != self.owner:
            await interaction.response.send_message(
                "Receipt intake is limited to the configured demo owner.", ephemeral=True
            )
            return
        return self.store

    @app_commands.describe(image="Optional single PNG or JPEG, up to 5 MB. Omit to upload up to 10.")
    async def review_receipt(self, interaction: discord.Interaction, image: discord.Attachment | None = None) -> None:
        if self.production:
            if not await self.authorize_receipt_preview(interaction):
                return
            if image is None:
                await interaction.response.send_modal(ReceiptUpload(self.submit_receipts))
            else:
                await self.preview_production_receipts(interaction, [image])
            return
        store = await self.receipt_store(interaction)
        if store is None:
            return
        if image is None:
            await interaction.response.send_modal(ReceiptUpload(self.submit_receipts))
            return
        await self.scan_receipts(interaction, store, [image], legacy_single=True)

    async def submit_receipts(self, interaction: discord.Interaction, images: list[discord.Attachment]) -> None:
        if self.production:
            if await self.authorize_receipt_preview(interaction):
                await self.preview_production_receipts(interaction, images)
            return
        store = await self.receipt_store(interaction)
        if store is not None:
            await self.scan_receipts(interaction, store, images)

    async def scan_receipts(self, interaction: discord.Interaction, store: DemoStore,
                            images: list[discord.Attachment], *, legacy_single: bool = False) -> None:
        if not 1 <= len(images) <= MAX_BATCH_IMAGES:
            await interaction.response.send_message(RECEIPT_COUNT_MESSAGE, ephemeral=True)
            return
        if self.receipt_lock.locked():
            await interaction.response.send_message(RECEIPT_BUSY_MESSAGE, ephemeral=True)
            return
        source = ReceiptSource(interaction.user.id, interaction.application_id, interaction.id)
        async with self.receipt_lock:
            await interaction.response.defer(ephemeral=True, thinking=True)
            batch, single_error = await self.collect_receipts(store, source, images)
        if legacy_single:
            if not batch.pending:
                await interaction.followup.send(single_error, ephemeral=True)
                return
            _, draft, image_hash = batch.pending.popleft()
            preview = ReceiptPreview(store, source, draft, image_hash, interaction.edit_original_response,
                                     generation=batch.generation)
            await interaction.followup.send(preview.content(), view=preview, ephemeral=True)
            return
        content, view = batch.next_preview(store, source, interaction.edit_original_response)
        await interaction.edit_original_response(content=content, view=view)

    async def authorize_receipt_preview(self, interaction: discord.Interaction) -> bool:
        if "receipt" in self.production_commands and interaction.user.id == self.owner:
            if interaction.guild_id == self.development_guild.id:
                return True
            if (interaction.guild_id is None and getattr(self, "production_receipt_settings", None)
                    and isinstance(interaction.channel, discord.DMChannel)
                    and interaction.application_id == self.application_id):
                return True
        await interaction.response.send_message(
            "การอ่านสลิปจำกัดเฉพาะเจ้าของในช่องทางที่ได้รับอนุญาต", ephemeral=True,
        )
        return False

    async def preview_production_receipts(
        self, interaction: discord.Interaction, images: list[discord.Attachment]
    ) -> None:
        if not 1 <= len(images) <= MAX_BATCH_IMAGES:
            await interaction.response.send_message(RECEIPT_COUNT_MESSAGE, ephemeral=True)
            return
        if self.receipt_lock.locked():
            await interaction.response.send_message(RECEIPT_BUSY_MESSAGE, ephemeral=True)
            return
        source = ReceiptSource(interaction.user.id, interaction.application_id, interaction.id)
        async with self.receipt_lock:
            await interaction.response.defer(ephemeral=True, thinking=True)
            batch, _ = await self.collect_receipts(None, source, images)
        message_id = (await interaction.original_response()).id if batch.pending and getattr(
            self, "production_receipt_settings", None,
        ) else interaction.id
        content, view = self.production_receipt_review(
            batch, images, application=source.application, message=message_id,
            dm_channel=interaction.channel_id if interaction.guild_id is None else None,
        )
        await interaction.edit_original_response(content=content, view=view)

    def production_receipt_review(
        self, batch: ReceiptBatch, images: list[discord.Attachment], *,
        application: int, message: int, dm_channel: int | None,
    ) -> tuple[str, ProductionReceiptReview | None]:
        summary = (f"ได้รับ {batch.total} รูป · อ่านได้ {len(batch.pending)} รูป · "
                   f"ซ้ำในชุด {batch.duplicates} รูป · อ่านไม่สำเร็จ {batch.failed} รูป")
        settings = getattr(self, "production_receipt_settings", None)
        if settings and batch.pending:
            items = tuple(ReceiptReviewItem(number, draft, images[number - 1].id, image_hash)
                          for number, draft, image_hash in batch.pending)
            view = ProductionReceiptReview(
                settings, self.store.categories, owner=self.owner, guild=self.development_guild.id,
                application=application, message=message, dm_channel=dm_channel, items=items, summary=summary,
            )
            return view.content(), view
        lines = ["**ผลอ่านสลิปเบื้องต้น**", "กรุณาตรวจผลกับภาพต้นฉบับ ระบบยังไม่ได้บันทึกรายการ"]
        for number, draft, _ in batch.pending:
            amount = f"{draft.amount:,.2f} บาท" if draft.amount is not None else "อ่านจำนวนเงินไม่ได้"
            day = draft.day.isoformat() if draft.day else "อ่านวันที่ไม่ได้"
            when = f" {draft.local_time:%H:%M}" if draft.local_time else ""
            lines.append(f"รูปที่ {number} · {amount} · {day}{when}")
        lines.append(summary)
        return "\n".join(lines), None

    async def collect_receipts(self, store: DemoStore | None, source: ReceiptSource,
                               images: list[discord.Attachment]) -> tuple[ReceiptBatch, str]:
        try:
            generation = await asyncio.to_thread(store.receipt_generation) if store is not None else None
        except (StoreError, sqlite3.Error, OSError):
            return ReceiptBatch(len(images), failed=len(images)), "Could not verify the SQLite receipt store."
        if source.dm and generation != self.dm_receipt_generation:
            self.active_dm_receipts = set()
            self.dm_receipt_generation = generation
        active_hashes = self.active_dm_receipts if source.dm else None
        batch = ReceiptBatch(len(images), generation=generation, active_hashes=active_hashes)
        seen: set[str] = set()
        single_error = "Could not read the receipt. Please try again."
        for number, image in enumerate(images, 1):
            try:
                data = await read_receipt_image(image)
                image_hash = sha256(data).hexdigest()
                if image_hash in seen or (active_hashes is not None and image_hash in active_hashes):
                    batch.duplicates += 1
                    continue
                seen.add(image_hash)
                if store is not None and await asyncio.to_thread(store.has_receipt, source.actor, image_hash):
                    batch.duplicates += 1
                    single_error = "This receipt has already been saved."
                    continue
                if store is None:
                    draft = await asyncio.to_thread(recognize_receipt, data, fields_only=True)
                else:
                    draft = await asyncio.to_thread(recognize_receipt, data)
                batch.pending.append((number, draft, image_hash))
            except ValueError as error:
                batch.failed += 1
                # Validation and OCR raise fixed, user-facing messages.
                single_error = str(error)
            except Exception:
                batch.failed += 1
            finally:
                data = None
        if active_hashes is not None:
            active_hashes.update(image_hash for _, _, image_hash in batch.pending)
        return batch, single_error

    async def setup_hook(self) -> None:
        commands = await self.tree.sync(guild=self.development_guild)
        if self.production:
            if {command.name for command in commands} != self.production_commands:
                raise discord.DiscordException("Production commands did not synchronize.")
            if self.store.writes:
                self.recover_pending.start()
            print("Production guild commands synchronized.", flush=True)
            return
        if not {"help", "expense", "summary", "receipt"} <= {command.name for command in commands}:
            raise discord.DiscordException("Expected development guild commands are missing.")
        print("Development guild commands synchronized.", flush=True)
        if self.application_id is None:
            raise discord.DiscordException("Application ID is unavailable for DM command registration.")
        # Upsert only /receipt so unrelated global commands are left alone.
        await self.http.upsert_global_command(self.application_id, self.dm_receipt.to_dict(self.tree))
        print("DM /receipt command synchronized.", flush=True)

    @tasks.loop(minutes=5, reconnect=False)
    async def recover_pending(self) -> None:
        if isinstance(self.store, ProductionStore):
            try:
                completed, failed = await asyncio.to_thread(self.store.recover)
            except Exception:
                print("Production queue recovery failed. A later run will retry.", flush=True)
            else:
                if completed or failed:
                    print(f"Production recovery: {completed} confirmed, {failed} awaiting retry.", flush=True)

    @recover_pending.before_loop
    async def wait_for_recovery_start(self) -> None:
        await self.wait_until_ready()

    async def close(self) -> None:
        if self.recover_pending.is_running():
            self.recover_pending.cancel()
        await super().close()


def main(*, allow_development: bool = False) -> int:
    logging.disable(logging.CRITICAL)
    try:
        settings = config()
        mode = settings.get("SPENDING_MODE", "production")
        if mode == "production":
            store = ProductionStore(settings)
            token = setting(settings, "DISCORD_PROD_BOT_TOKEN")
            if token == settings.get("DISCORD_BOT_TOKEN"):
                raise StoreError("Use a separate Production Discord bot token.")
            if store.writes:
                store.preflight()
            MoneyInsightBot(
                store.guild, store, store.actor,
                production_receipt_preview=settings.get("SPENDING_PROD_RECEIPT_PREVIEW") == "1",
                production_receipt_settings=settings if (
                    not store.smoke_only and settings.get("SPENDING_PROD_RECEIPT_WRITES_ENABLED") == "1"
                ) else None,
            ).run(token, log_handler=None)
            return 0
        if not allow_development:
            raise StoreError("Configure this Discord bot for Production cloud access.")
        guild_id = settings.get("DISCORD_GUILD_ID", "").strip()
        token = settings.get("DISCORD_BOT_TOKEN", "").strip()
        if not guild_id.isascii() or not guild_id.isdecimal() or len(guild_id) > 20 or not 0 < int(guild_id) < 2**64:
            raise StoreError("Configure DISCORD_GUILD_ID for the development server.")
        if not token or token.startswith("<"):
            raise StoreError("Configure DISCORD_BOT_TOKEN for the development bot.")
        store = open_store(settings)
        owner = owner_id(settings) if store is not None else None
        if settings.get("SPENDING_MODE") == "test" and settings.get("SPENDING_TEST_WRITES") == "verified":
            store.preflight()
        MoneyInsightBot(int(guild_id), store, owner).run(token, log_handler=None)
    except StoreError as error:
        print(str(error))
        return 1
    except (discord.DiscordException, OSError, sqlite3.Error):
        print("Discord startup, command synchronization, or storage failed.")
        return 1
    except Exception:
        print("Startup failed. Check the configured cloud connectivity and permissions.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
