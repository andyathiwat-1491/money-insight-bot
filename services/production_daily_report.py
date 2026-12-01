"""Generate an owner-bound Production report and optionally deliver a private DM."""

import argparse
import asyncio
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import discord

from services.mvp import ROOT, StoreError, config
from services.production import ProductionReader, setting, snowflake
from services.spending import BANGKOK, Transaction, summarize_spending


def scheduled_day(now: datetime) -> date | None:
    local = now.astimezone(BANGKOK)
    return local.date() if (local.hour, local.minute) == (23, 59) else None


def format_report(transactions: list[Transaction], day: date) -> str:
    totals = summarize_spending(transactions, day, day, {row.category for row in transactions})
    if category := totals.highest_category:
        label = discord.utils.escape_markdown(" ".join(category.split())[:100])
        suggestion = f"Review {label}, the largest gross category at THB {totals.by_category[category]:,.2f}."
    elif totals.refunds:
        suggestion = f"Review today's THB {totals.refunds:,.2f} in refunds against the original purchases."
    else:
        suggestion = "Track your next purchase. No expenses or refunds were recorded today."
    return (
        f"Daily spending for {day.isoformat()} (Bangkok)\n"
        f"Gross expenses: THB {totals.gross:,.2f} across {totals.expense_count} expense(s)\n"
        f"Refunds: THB {totals.refunds:,.2f}\n"
        f"Net spending: THB {totals.total:,.2f}\n"
        f"Suggestion: {suggestion}"
    )


def load_report(settings: dict[str, str], day: date, *, cutoff: datetime | None = None) -> tuple[str, int, str]:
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
    end = start + timedelta(days=1)
    transactions, _ = reader.spending_and_categories(0, window=(start, min(end, cutoff) if cutoff else end))
    return owner, recipient, format_report(transactions, day)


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
    settings: dict[str, str], owner: str, recipient: int, day: date, body: str
) -> bool:
    ledger = Path(setting(settings, "SPENDING_PROD_REPORT_LEDGER"))
    if not ledger.is_absolute() or not ledger.parent.is_dir():
        raise StoreError("Use an absolute report ledger path in a private directory.")
    async with discord.Client(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none()) as client:
        await client.login(setting(settings, "DISCORD_PROD_BOT_TOKEN"))
        if client.application_id != snowflake(settings, "DISCORD_PROD_APPLICATION_ID"):
            raise StoreError("Report bot application does not match the Production configuration.")
        user = await client.fetch_user(recipient)
        if not reserve_delivery(ledger, owner, day):
            return False
        await user.send(body)
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--preview", type=date.fromisoformat, metavar="YYYY-MM-DD")
    action.add_argument("--deliver-test", type=date.fromisoformat, metavar="YYYY-MM-DD")
    action.add_argument("--scheduled", action="store_true")
    args = parser.parse_args()
    now = datetime.now(BANGKOK)
    day = args.preview or args.deliver_test or scheduled_day(now)
    if day is None:
        print("Skipped outside the Bangkok 23:59 window.")
        return 0
    settings = config()
    if args.deliver_test and settings.get("SPENDING_PROD_REPORT_TEST_ENABLED") != "1":
        print("One-time delivery is disabled.")
        return 1
    if args.scheduled and settings.get("SPENDING_PROD_REPORT_SCHEDULE_ENABLED") != "1":
        print("Scheduled delivery is disabled.")
        return 1
    try:
        owner, recipient, body = load_report(settings, day, cutoff=now if args.scheduled else None)
        if args.deliver_test:
            fingerprint = ROOT / ".local-archive" / "release-dashboard-owner.sha256"
            if sha256(owner.encode("ascii")).hexdigest() != fingerprint.read_text(encoding="ascii").strip():
                raise StoreError("One-time delivery requires the verified TEST owner.")
        if args.preview:
            print("Owner binding and report generation passed. Preview made no delivery.")
        elif asyncio.run(send_private_report(settings, owner, recipient, day, body)):
            print("Private report delivery confirmed.")
        else:
            print("Delivery already reserved. Reconcile with the intended recipient before any retry.")
        return 0
    except Exception:
        print("Production report failed. If delivery was attempted, reconcile with the recipient before retrying.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
