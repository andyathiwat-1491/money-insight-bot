"""Seed the synthetic demo, verify TEST access, or generate a private daily report."""

import argparse
import json
import logging
import sys
from datetime import datetime
from decimal import Decimal
from urllib.request import Request, build_opener

from services.mvp import DemoStore, Expense, StoreError, config, open_store, owner_id, today_report
from services.spending import BANGKOK
from services.supabase_test import NoRedirect, SupabaseTestStore, require_preflight_settings


def send_discord_report(token: str, actor: int, report: str) -> None:
    if not token or token.startswith("<"):
        raise StoreError("Configure DISCORD_BOT_TOKEN for the development bot.")
    http = build_opener(NoRedirect())

    def post(path: str, payload: dict) -> dict:
        request = Request(
            f"https://discord.com/api/v10/{path}", data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bot {token}",
                "Content-Type": "application/json",
                "User-Agent": "DiscordBot (https://discord.com, 1.0)",
            },
        )
        with http.open(request, timeout=8) as response:
            return json.load(response)

    channel = post("users/@me/channels", {"recipient_id": str(actor)})
    if channel.get("type") != 1 or {user["id"] for user in channel.get("recipients", [])} != {str(actor)}:
        raise StoreError("Discord did not return the configured owner's DM channel.")
    post(f"channels/{int(channel['id'])}/messages", {
        "content": report, "allowed_mentions": {"parse": []},
    })


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["seed", "preflight", "report", "recover"])
    parser.add_argument("--send", action="store_true", help="Send the report by Discord DM")
    parser.add_argument("--demo", action="store_true", help="Preview a report from the local demo store")
    args = parser.parse_args()
    if args.send and args.command != "report":
        parser.error("--send requires report")
    if args.demo and (args.command != "report" or args.send):
        parser.error("--demo requires report without --send")
    logging.disable(logging.CRITICAL)
    try:
        settings = config()
        if args.demo:
            settings["SPENDING_MODE"] = "demo"
        if settings.get("SPENDING_MODE") == "production" and args.command in ("preflight", "recover"):
            from services.production import ProductionStore

            store = ProductionStore(settings)
            store.preflight()
            if args.command == "recover":
                completed, pending = store.recover()
                print(f"Production recovery: {completed} confirmed, {pending} awaiting retry.")
                return int(pending != 0)
            print("Production PostgreSQL permissions and Atlas indexes verified.")
            return 0
        if args.command == "recover":
            raise StoreError("Recovery requires Production mode.")
        if args.command == "preflight":
            if settings.get("SPENDING_MODE") != "test":
                raise StoreError("Set SPENDING_MODE=test to run the TEST preflight.")
            require_preflight_settings(settings)
            SupabaseTestStore(settings).preflight()
            print("Read-only TEST preflight passed.")
            return 0
        store = open_store(settings)
        if store is None:
            raise StoreError("Set SPENDING_MODE to demo or test.")
        actor = owner_id(settings)
        if args.command == "seed":
            if not isinstance(store, DemoStore):
                raise StoreError("Seeding is available only in local demo mode.")
            day = datetime.now(BANGKOK).replace(hour=0, minute=0, second=0, microsecond=0)
            for offset, (amount, category, note) in enumerate([
                ("125.50", "Food", "Synthetic lunch"),
                ("40.00", "Transport", "Synthetic train fare"),
            ]):
                store.save(Expense(actor, 0, int(day.strftime("%Y%m%d")) * 10 + offset,
                                   day, Decimal(amount), category, note))
            print("Synthetic expenses ready.")
            return 0
        report = today_report(store, actor)
        if args.send:
            send_discord_report(settings.get("DISCORD_BOT_TOKEN", ""), actor, report)
            print("Daily report sent.")
        else:
            sys.stdout.reconfigure(errors="backslashreplace")
            print(report)
    except StoreError as error:
        print(str(error))
        return 1
    except Exception:
        print("Operation failed. Check local settings, dependency availability, or service access.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

