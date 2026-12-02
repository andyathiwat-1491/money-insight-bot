"""Short-lived screenshot session for the existing Discord installation."""

import asyncio
from datetime import datetime, time
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord
from discord import app_commands

from discord_bot.bot import MoneyInsightBot
from discord_bot.production_receipt import expense_category_choices
from discord_bot.receipt import ReceiptUpload
from scripts.validate_test_report_setup import auth_http_failure, protect_token, read_test_mapping, validate_stage
from services.expense import MAX_DESCRIPTION_LENGTH, parse_expense_date
from services.mvp import StoreError, config
from services.production import POOLER_HOST, ProductionReader, ProductionStore, snowflake
from services.spending import BANGKOK


RECEIPT_WRITER_SETTINGS = (
    "SPENDING_PROD_RECEIPT_WRITES_ENABLED", "DISCORD_PROD_APPLICATION_ID",
    "DISCORD_PROD_GUILD_ID", "MONGODB_PROD_RECEIPT_URI", "MONGODB_PROD_HOST",
    "SUPABASE_PROD_DB_CA", "SUPABASE_PROD_RECEIPT_DB_PASSWORD",
)


class MainLoginRejected(Exception):
    pass


def verify_expense_store(settings: dict[str, str]) -> ProductionStore:
    store = ProductionStore(settings)
    store.preflight()
    return store


class ReadOnlyBot(discord.Client):
    production = True

    def __init__(self, application: int, guild: int, actor: int, *, main_owner: bool = False) -> None:
        super().__init__(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none(), max_messages=None)
        self.expected_application = application
        self.guild = discord.Object(id=guild)
        self.actor = actor
        self.main_owner = main_owner
        self.owner = actor
        self.development_guild = self.guild
        self.production_commands = {"help", "expense", "receipt"}
        self.receipt_lock = asyncio.Lock()
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(app_commands.Command(name="help", description="Show Money Insight Bot commands.",
                                                 callback=self.help_test), guild=self.guild)
        self.categories: dict[str, str] = {}
        self.expense_command = app_commands.Command(name="expense", description="Record a THB expense.",
                                                    callback=self.record_main_expense)
        if self.main_owner:
            self.expense_command.autocomplete("category")(self.expense_categories)
        self.tree.add_command(self.expense_command, guild=self.guild)
        self.receipt_command = app_commands.Command(
            name="receipt", description="Upload one receipt and review the expense.",
            callback=self.review_receipt,
        )
        self.tree.add_command(self.receipt_command, guild=self.guild)
        self.dm_receipt_command = app_commands.Command(
            name="receipt", description="Upload one receipt and review the expense.",
            callback=self.review_receipt,
            allowed_contexts=app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=False),
        )
        self.tree.add_command(self.dm_receipt_command)
        if main_owner:
            self.dm_expense_command = app_commands.Command(
                name="expense", description="Record a THB expense.", callback=self.record_main_expense,
                allowed_contexts=app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=False),
            )
            self.dm_expense_command.autocomplete("category")(self.expense_categories)
            self.tree.add_command(self.dm_expense_command)
        self.tree.on_error = self.command_error

    save_expense = MoneyInsightBot.save_expense
    recover_pending = MoneyInsightBot.recover_pending
    authorize_receipt_preview = MoneyInsightBot.authorize_receipt_preview
    preview_production_receipts = MoneyInsightBot.preview_production_receipts
    production_receipt_review = MoneyInsightBot.production_receipt_review
    collect_receipts = MoneyInsightBot.collect_receipts

    async def review_receipt(self, interaction: discord.Interaction) -> None:
        if await self.authorize_receipt_preview(interaction):
            await interaction.response.send_modal(ReceiptUpload(self.submit_receipt, single=True))

    async def submit_receipt(self, interaction: discord.Interaction, images: list[discord.Attachment]) -> None:
        if not await self.authorize_receipt_preview(interaction):
            return
        if len(images) != 1:
            await interaction.response.send_message("Attach exactly one PNG or JPEG.", ephemeral=True)
            return
        await self.preview_production_receipts(interaction, images)

    def expense_location_allowed(self, interaction: discord.Interaction) -> bool:
        return interaction.application_id == self.expected_application and (
            interaction.guild_id == self.guild.id
            or (interaction.guild_id is None and isinstance(interaction.channel, discord.DMChannel))
        )

    async def close(self) -> None:
        if self.recover_pending.is_running():
            self.recover_pending.cancel()
        await super().close()

    async def setup_hook(self) -> None:
        if self.application_id != self.expected_application:
            raise RuntimeError("Unexpected Production application.")
        commands = await self.tree.fetch_commands(guild=self.guild)
        if not {"help", "expense"} <= {command.name for command in commands}:
            raise RuntimeError("Existing Discord guild commands are missing.")
        guild = await self.fetch_guild(self.guild.id)
        member = await guild.fetch_member(self.actor)
        if member.bot or member.pending:
            raise RuntimeError("Discord owner is not an active guild member.")
        if not self.main_owner and "andrew" not in {
            member.name.casefold(), (member.global_name or "").casefold(), (member.nick or "").casefold(),
        }:
            raise RuntimeError("Unexpected TEST member.")
        registered = await self.http.upsert_guild_command(
            self.application_id, self.guild.id, self.receipt_command.to_dict(self.tree),
        )
        if registered.get("name") != "receipt":
            raise RuntimeError("Discord did not acknowledge receipt registration.")
        if getattr(self, "production_receipt_settings", None):
            global_receipt = await self.http.upsert_global_command(
                self.application_id, payload=self.dm_receipt_command.to_dict(self.tree),
            )
            if global_receipt.get("name") != "receipt" or global_receipt.get("options"):
                raise RuntimeError("Discord did not register /receipt without attachment options.")
            print("PASS: Discord registered DM /receipt without attachment options.", flush=True)
        if self.main_owner:
            updated_expense = await self.http.upsert_guild_command(
                self.application_id, self.guild.id, self.expense_command.to_dict(self.tree),
            )
            if not any(option.get("name") == "category" and option.get("autocomplete") is True
                       for option in updated_expense.get("options", [])):
                raise RuntimeError("Discord did not acknowledge expense category autocomplete.")
            if isinstance(getattr(self, "store", None), ProductionStore):
                dm_expense = await self.http.upsert_global_command(
                    self.application_id, payload=self.dm_expense_command.to_dict(self.tree),
                )
                if not any(option.get("name") == "category" and option.get("autocomplete") is True
                           for option in dm_expense.get("options", [])):
                    raise RuntimeError("Discord did not acknowledge DM expense category autocomplete.")
                for command in (updated_expense, dm_expense):
                    required_dates = {option["name"] for option in command.get("options", []) if option.get("required")}
                    if not {"day", "month", "year"} <= required_dates:
                        raise RuntimeError("Discord did not acknowledge the expense date fields.")
                self.recover_pending.start()
                print("PASS: MAIN /expense date fields and category autocomplete registered in DMs and guild.", flush=True)
        scope = "MAIN" if self.main_owner else "TEST"
        print(f"PASS: Production guild registered /receipt for the verified {scope} owner.", flush=True)

    async def on_ready(self) -> None:
        if getattr(self, "production_receipt_settings", None):
            print("READY: MAIN single receipt upload enabled.", flush=True)
        else:
            print("READY: original Production application online; financial write gate closed.", flush=True)

    async def help_test(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.actor:
            return
        await MoneyInsightBot.show_help(self, interaction)
        print("PASS: /help response accepted for the verified owner.", flush=True)

    async def command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        cause = getattr(error, "original", error)
        if isinstance(cause, discord.HTTPException):
            print(f"Discord command failed: HTTP {cause.status}, Discord code {cause.code}.", flush=True)
        else:
            print(f"Discord command failed: {type(cause).__name__}.", flush=True)
        if interaction.user.id == self.actor and not interaction.response.is_done():
            try:
                await interaction.response.send_message(
                    "เปิดคำสั่งไม่สำเร็จ กรุณาแจ้งผู้ดูแลบอท ยังไม่ได้บันทึกรายจ่าย", ephemeral=True,
                )
            except discord.HTTPException:
                pass

    async def expense_categories(
        self, interaction: discord.Interaction, current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.user.id != self.actor or not self.expense_location_allowed(interaction):
            return []
        return expense_category_choices(self.categories, current)

    @app_commands.describe(
        amount="Amount in THB, for example 125.50",
        category="Spending category",
        day="Day of the month, for example 27",
        month="Month number, for example 11",
        year="Year, for example 2026 or 2569",
        description="Optional note about this expense",
    )
    async def record_main_expense(
        self, interaction: discord.Interaction, amount: app_commands.Range[str, 1, 32],
        category: app_commands.Range[str, 1, 100],
        day: app_commands.Range[int, 1, 31], month: app_commands.Range[int, 1, 12], year: int,
        description: app_commands.Range[str, 1, MAX_DESCRIPTION_LENGTH] | None = None,
    ) -> None:
        if interaction.user.id != self.actor or not self.expense_location_allowed(interaction):
            await interaction.response.send_message("This command is limited to the configured owner.", ephemeral=True)
            return
        if not isinstance(getattr(self, "store", None), ProductionStore):
            await interaction.response.send_message("Financial writes are disabled for this session.", ephemeral=True)
            return
        submitted_at = interaction.created_at.astimezone(BANGKOK)
        try:
            booked_day = parse_expense_date(day, month, year, submitted_at.date())
            booked_at = submitted_at if booked_day == submitted_at.date() else datetime.combine(booked_day, time.min, BANGKOK)
            booked_at.utctimetuple()
        except (ValueError, OverflowError):
            await interaction.response.send_message("กรอกวันที่ เดือน และปีให้ถูกต้อง วันที่ต้องไม่อยู่ในอนาคต", ephemeral=True)
            return
        await self.save_expense(interaction, amount, category, description, booked_at=booked_at)


async def main() -> None:
    settings = config()
    if os.environ.get("SPENDING_PROD_WRITES_ENABLED") != "disabled":
        raise RuntimeError("Financial gate is not closed.")
    actor = snowflake(settings, "DISCORD_PROD_REPORT_OWNER_ID")
    main_owner = os.environ.get("SPENDING_RECEIPT_READONLY_MAIN") == "1"
    receipt_settings = None
    categories = None
    if main_owner:
        if settings.get("SPENDING_PROD_RECEIPT_WRITES_ENABLED") == "1":
            missing = [key for key in RECEIPT_WRITER_SETTINGS if not settings.get(key)]
            if missing:
                print("Missing receipt runtime settings: " + ", ".join(missing), flush=True)
                raise RuntimeError("Receipt runtime configuration is incomplete.")
            receipt_settings = {key: settings[key] for key in RECEIPT_WRITER_SETTINGS}
        cached = settings.pop("MONEY_INSIGHT_MAIN_RECEIPT_BINDING", "")
        if cached:
            binding = json.loads(cached)
            if binding["actor"] != actor or binding["application"] != snowflake(settings, "DISCORD_PROD_APPLICATION_ID") or binding["guild"] != snowflake(settings, "DISCORD_PROD_GUILD_ID"):
                raise RuntimeError("Stored receipt binding does not match this Discord deployment.")
            owner, categories = binding["owner"], binding["categories"]
        else:
            owner, categories = await asyncio.to_thread(verify_main_owner, settings, actor)
        if settings.get("MONEY_INSIGHT_ENROLL_MAIN_RECEIPT") == "1":
            if not categories:
                raise RuntimeError("No MAIN categories available for enrollment.")
            binding = {
                "actor": actor, "application": snowflake(settings, "DISCORD_PROD_APPLICATION_ID"),
                "guild": snowflake(settings, "DISCORD_PROD_GUILD_ID"), "owner": owner, "categories": categories,
            }
            directory = Path(os.environ["LOCALAPPDATA"]) / "MoneyInsightRecovery" / "ReceiptRuntime"
            path = directory / "MAIN_RECEIPT_BINDING.dpapi"
            encrypted = protect_token(json.dumps(binding))
            with path.open("x", encoding="ascii") as output:
                output.write(encrypted)
            print("PASS: MAIN receipt binding enrolled. No Supabase password was saved.", flush=True)
            return
        if receipt_settings is not None:
            receipt_settings.update(DISCORD_PROD_OWNER_ID=str(actor), SUPABASE_PROD_OWNER_UUID=owner)
    else:
        status, result = await asyncio.to_thread(validate_stage, "auth", settings)
        if status or result["owner"] != settings["SUPABASE_PROD_REPORT_OWNER_UUID"] or result["recipient"] != str(actor):
            raise RuntimeError("TEST owner binding failed.")
    bot = ReadOnlyBot(snowflake(settings, "DISCORD_PROD_APPLICATION_ID"),
                      snowflake(settings, "DISCORD_PROD_GUILD_ID"), actor, main_owner=main_owner)
    bot.categories = categories or {}
    if receipt_settings is not None:
        if not categories:
            raise RuntimeError("MAIN has no categories available for receipt confirmation.")
        bot.store = SimpleNamespace(categories=categories)
        bot.production_receipt_settings = receipt_settings
        expense_fields = ("SUPABASE_PROD_DB_PASSWORD", "MONGODB_PROD_URI")
        if all(os.environ.get(field) for field in expense_fields):
            expense_settings = {
                **settings,
                "SPENDING_PROD_WRITES_ENABLED": "verified",
                "SPENDING_PROD_SMOKE_ONLY": "0",
                "SUPABASE_PROD_DB_HOST": POOLER_HOST,
                "SUPABASE_PROD_OWNER_UUID": owner,
                "SUPABASE_PROD_CATEGORY_IDS": json.dumps(categories),
                "DISCORD_PROD_OWNER_ID": str(actor),
            }
            try:
                bot.store = await asyncio.to_thread(verify_expense_store, expense_settings)
                print("PASS: MAIN expense runtime verified without writing a transaction.", flush=True)
                if bot.store.supports_dated_expenses:
                    print("PASS: MAIN expense booking dates can be older than one day.", flush=True)
            except Exception as error:
                print(f"MAIN expense runtime verification failed: {type(error).__name__}.", flush=True)
        else:
            print("MAIN expense runtime credentials are unavailable.", flush=True)
    async with bot:
        try:
            if main_owner:
                await bot.start(settings["DISCORD_PROD_BOT_TOKEN"], reconnect=True)
            else:
                await asyncio.wait_for(bot.start(settings["DISCORD_PROD_BOT_TOKEN"], reconnect=False), timeout=1800)
        except TimeoutError:
            print("Read-only screenshot session expired.", flush=True)


def verify_main_owner(settings: dict[str, str], actor: int) -> tuple[str, dict[str, str]]:
    reader = ProductionReader(settings)
    try:
        reader.session_token = reader.login(
            settings.pop("SPENDING_RECEIPT_MAIN_EMAIL"), settings.pop("SPENDING_RECEIPT_MAIN_PASSWORD"),
        )
        token, owner = reader.authenticated_owner(0)
    except HTTPError as error:
        status, detail = auth_http_failure(error, "password grant")
        print("MAIN Supabase Auth — " + detail["diagnostic"], flush=True)
        if status == 11:
            raise MainLoginRejected from None
        raise
    fingerprint = (ROOT / ".local-archive" / "release-dashboard-owner.sha256").read_text(encoding="ascii").strip()
    if sha256(owner.encode("ascii")).hexdigest() == fingerprint:
        print("MAIN verification rejected: signed in as TEST.", flush=True)
        raise RuntimeError("MAIN owner binding failed.")
    try:
        mapped = read_test_mapping(reader, token, owner)
    except HTTPError as error:
        print(f"MAIN owner mapping: HTTP {error.code}.", flush=True)
        raise
    except StoreError:
        print("MAIN owner mapping: no valid Discord binding for this Auth profile.", flush=True)
        raise
    if mapped != str(actor):
        print("MAIN owner mapping: Supabase account belongs to a different Discord user.", flush=True)
        raise RuntimeError("MAIN owner binding failed.")
    categories = {name.strip(): key for key, name in reader.categories(token, owner).items()}
    print("PASS: MAIN Supabase Auth and Discord binding verified.", flush=True)
    return owner, categories


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main())
    except MainLoginRejected:
        raise SystemExit(31) from None
    except (URLError, TimeoutError) as error:
        if not isinstance(error, HTTPError):
            print("Network/TLS connection failed or timed out.", flush=True)
        raise SystemExit(1) from None
    except discord.HTTPException as error:
        print(f"Discord startup: HTTP {error.status}.", flush=True)
        raise SystemExit(1) from None
    except Exception:
        print("Read-only screenshot session could not start or continue.", flush=True)
        raise SystemExit(1) from None
