"""Generate an owner-bound Production report and optionally deliver a private DM."""

import argparse
import asyncio
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import discord

from services.mvp import ROOT, StoreError, config
from services.monthly_email import previous_month_bounds
from services.production import ProductionReader, setting, snowflake
from services.spending import BANGKOK, Transaction, month_bounds, summarize_spending


def scheduled_day(now: datetime) -> date | None:
    local = now.astimezone(BANGKOK)
    return local.date() if (local.hour, local.minute) == (23, 59) else None


def format_report(transactions: list[Transaction], day: date, *, through: date | None = None) -> str:
    totals = summarize_spending(transactions, day, through or day, {row.category for row in transactions})
    title = f"Monthly spending for {day:%B %Y}" if through else f"Daily spending for {day.isoformat()}"
    if category := totals.highest_category:
        label = discord.utils.escape_markdown(" ".join(category.split())[:100])
        suggestion = f"Review {label}, the largest gross category at THB {totals.by_category[category]:,.2f}."
    elif totals.refunds:
        suggestion = f"Review THB {totals.refunds:,.2f} in refunds against the original purchases."
    else:
        suggestion = "Track your next purchase. No expenses or refunds were recorded."
    return (
        f"{title} (Bangkok)\n"
        f"Gross expenses: THB {totals.gross:,.2f} across {totals.expense_count} expense(s)\n"
        f"Refunds: THB {totals.refunds:,.2f}\n"
        f"Net spending: THB {totals.total:,.2f}\n"
        f"Suggestion: {suggestion}"
    )


def load_report(
    settings: dict[str, str], day: date, *, cutoff: datetime | None = None, verify_smoke: bool = False,
    through: date | None = None,
) -> tuple[str, int, str]:
    expected = str(UUID(setting(settings, "SUPABASE_PROD_REPORT_OWNER_UUID")))
    recipient = snowflake(settings, "DISCORD_PROD_REPORT_OWNER_ID")
    reader = ProductionReader(settings)
    reader.session_token = reader.login(
        setting(settings, "SUPABASE_PROD_REPORT_EMAIL"), setting(settings, "SUPABASE_PROD_REPORT_PASSWORD"),
    )
    token, owner = reader.authenticated_owner(0)
    if owner != expected:
        raise StoreError("Report account does not match the configured owner.")
    profiles = reader.rows("users", token, {"select": "id,discord_user_id", "id": f"eq.{owner}"})
    if len(profiles) != 1 or str(profiles[0]["discord_user_id"]) != str(recipient):
        raise StoreError("Report recipient does not match the Production owner binding.")
    start = datetime.combine(day, time.min, BANGKOK)
    end = datetime.combine((through or day) + timedelta(days=1), time.min, BANGKOK)
    transactions, _ = reader.spending_and_categories(0, window=(start, min(end, cutoff) if cutoff else end))
    if verify_smoke:
        summary = summarize_spending(transactions, day, through or day, {row.category for row in transactions})
        if (summary.expense_count != 1 or summary.total != Decimal("1.00")
                or summary.by_category != {"Food": Decimal("1.00")} or summary.refunds):
            raise StoreError("The existing November TEST expense did not match the approved report.")
    return owner, recipient, format_report(transactions, day, through=through)


def reserve_delivery(path: Path, owner: str, day: date) -> bool:
    with closing(sqlite3.connect(path, timeout=5)) as connection, connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS daily_claims "
            "(owner TEXT, day TEXT, PRIMARY KEY (owner, day))"
        )
        return connection.execute(
            "INSERT OR IGNORE INTO daily_claims VALUES (?, ?)", (owner, day.isoformat()),
        ).rowcount == 1


async def send_private_report(
    settings: dict[str, str], owner: str, recipient: int, day: date, body: str, *, monthly: bool = False
) -> str:
    ledger = Path(setting(settings, "SPENDING_PROD_REPORT_LEDGER"))
    if not ledger.is_absolute() or not ledger.parent.is_dir():
        raise StoreError("Use an absolute report ledger path in a private directory.")
    async with discord.Client(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none()) as client:
        await client.login(setting(settings, "DISCORD_PROD_BOT_TOKEN"))
        if client.application_id != snowflake(settings, "DISCORD_PROD_APPLICATION_ID"):
            raise StoreError("Report bot application does not match the Production configuration.")
        user = await client.fetch_user(recipient)
        if monthly:
            if user.bot or "andrew" not in {user.name.casefold(), (user.global_name or "").casefold()}:
                raise StoreError("Unexpected TEST Discord recipient.")
            channel = await user.create_dm()
            if channel.recipient is None or channel.recipient.id != recipient:
                raise StoreError("Discord DM channel differs from the verified TEST recipient.")
            labels = (day.strftime("%B %Y").casefold(), day.strftime("%Y-%m"))
            after = datetime.combine(day, time.min, BANGKOK)
            async for prior in channel.history(limit=None, after=after):
                content = prior.content.casefold()
                if prior.author.id == client.user.id and "monthly" in content and any(
                    label in content for label in labels
                ):
                    return "already_delivered"
            ledger = ledger.with_name("monthly-report-delivery.sqlite3")
        else:
            channel = user
        if not reserve_delivery(ledger, owner, day):
            return "reserved"
        nonce = sha256(f"{owner}:{monthly}:{day.isoformat()}".encode()).hexdigest()[:24]
        message = await channel.send(body, nonce=nonce)
        if not message.id or (monthly and message.channel.id != channel.id):
            raise StoreError("Discord delivery confirmation is unavailable.")
        return "delivered"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--preview", type=date.fromisoformat, metavar="YYYY-MM-DD")
    action.add_argument("--deliver-test", type=date.fromisoformat, metavar="YYYY-MM-DD")
    action.add_argument("--scheduled", action="store_true")
    action.add_argument("--deliver-monthly-test", action="store_true")
    action.add_argument("--scheduled-monthly", type=time.fromisoformat, metavar="HH:MM")
    args = parser.parse_args()
    now = datetime.now(BANGKOK)
    through = None
    if args.deliver_monthly_test:
        day, through = month_bounds(2026, 11)
    elif args.scheduled_monthly is not None:
        if now.day != 1 or (now.hour, now.minute) != (args.scheduled_monthly.hour, args.scheduled_monthly.minute):
            print("Skipped outside the monthly Bangkok delivery window.")
            return 1
        day, through = previous_month_bounds(now)
    else:
        day = args.preview or args.deliver_test or scheduled_day(now)
    if day is None:
        print("Skipped outside the Bangkok 23:59 window.")
        return 0
    settings = config()
    scheduled_test_date = settings.get("SPENDING_PROD_REPORT_SCHEDULE_TEST_DATE")
    if args.scheduled and scheduled_test_date and day.isoformat() != scheduled_test_date:
        print("Skipped outside the authorized TEST report date.")
        return 1
    if (args.deliver_test or args.deliver_monthly_test) and settings.get("SPENDING_PROD_REPORT_TEST_ENABLED") != "1":
        print("One-time delivery is disabled.")
        return 1
    if (args.scheduled or args.scheduled_monthly is not None) and settings.get("SPENDING_PROD_REPORT_SCHEDULE_ENABLED") != "1":
        print("Scheduled delivery is disabled.")
        return 1
    try:
        owner, recipient, body = load_report(
            settings, day, cutoff=now if args.scheduled else None,
            verify_smoke=args.deliver_test == date(2026, 11, 30) or args.deliver_monthly_test,
            through=through,
        )
        if args.deliver_test or through or (args.scheduled and scheduled_test_date):
            fingerprint = ROOT / ".local-archive" / "release-dashboard-owner.sha256"
            if sha256(owner.encode("ascii")).hexdigest() != fingerprint.read_text(encoding="ascii").strip():
                raise StoreError("One-time delivery requires the verified TEST owner.")
        if args.preview:
            print("Owner binding and report generation passed. Preview made no delivery.")
        else:
            outcome = asyncio.run(send_private_report(settings, owner, recipient, day, body, monthly=through is not None))
            period = f"{day:%Y-%m}" if through else day.isoformat()
            if outcome == "delivered":
                print(f"Private report delivery confirmed for {period} (Bangkok).")
            elif outcome == "already_delivered":
                print(f"Existing private monthly report confirmed for {period} (Bangkok). No duplicate sent.")
            else:
                print("Delivery already reserved. Reconcile with the intended recipient before any retry.")
                return 1
        return 0
    except Exception:
        print("Production report failed. If delivery was attempted, reconcile with the recipient before retrying.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
