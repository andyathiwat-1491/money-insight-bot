"""Local report and ledgers for the Outlook Classic launcher."""

import argparse
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from services.monthly_email import monthly_email
from services.mvp import ROOT, DemoStore, StoreError, config, demo_db_path, owner_id
from services.spending import BANGKOK


def claim_outlook_draft(path: Path, owner: int, month: str) -> bool:
    if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("Invalid reporting month")
    database = path.resolve()
    ledger = database.with_name(f"{database.name}.outlook-drafts.sqlite3")
    with closing(sqlite3.connect(ledger, timeout=5)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS outlook_draft (
                owner TEXT NOT NULL, month TEXT NOT NULL, PRIMARY KEY (owner, month)
            )
        """)
        result = connection.execute(
            "INSERT OR IGNORE INTO outlook_draft VALUES (?, ?)", (str(owner), month)
        )
        return result.rowcount == 1


def outlook_delivery(path: Path, owner: int, month: str, action: str) -> bool:
    if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("Invalid reporting month")
    ledger = path.resolve().with_suffix(".outlook-deliveries.sqlite3")
    with closing(sqlite3.connect(ledger, timeout=5)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS outlook_delivery (
                owner TEXT NOT NULL, month TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY (owner, month)
            )
        """)
        if action == "claim":
            result = connection.execute(
                "INSERT OR IGNORE INTO outlook_delivery VALUES (?, ?, 'reserved')", (str(owner), month)
            )
        elif action in ("submitted", "unknown"):
            result = connection.execute(
                "UPDATE outlook_delivery SET status = ? WHERE owner = ? AND month = ? AND status = 'reserved'",
                (action, str(owner), month),
            )
        else:
            raise ValueError("Invalid delivery status")
        return result.rowcount == 1


def save_preview(report: dict[str, str], directory: Path, address: str = "") -> Path:
    if (not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", report["month"])
            or not re.fullmatch(r"Money Insight \| [^\r\n]+", report["subject"])
            or not report["html"].startswith("<!doctype html>")):
        raise ValueError("Invalid monthly report")
    if address and not re.fullmatch(r"[A-Z0-9][A-Z0-9._%+\-]*@hotmail\.com", address, re.IGNORECASE | re.ASCII):
        raise ValueError("Invalid Hotmail address")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"monthly-{report['month']}.html"
    path.write_text(report["html"], encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "report", "claim-draft", "claim", "submitted", "unknown"))
    parser.add_argument("month", nargs="?")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts" / "outlook-monthly")
    args = parser.parse_args()
    try:
        settings = config()
        owner = owner_id(settings)
        path = demo_db_path(settings)
        if not path.is_file() or settings.get("SPENDING_MODE") == "test":
            raise ValueError("SQLite demo configuration is unavailable")
        if args.action in ("report", "preview"):
            store = DemoStore(path, read_only=True)
            result = monthly_email(store.list_expenses(owner), datetime.now(BANGKOK))
            if args.action == "preview":
                save_preview(result, args.output_dir, os.environ.get("MONEY_INSIGHT_HOTMAIL_ADDRESS", ""))
                print(f"HTML preview saved for {result['month']}.")
                return 0
        elif args.action == "claim-draft":
            result = {"ok": claim_outlook_draft(path, owner, args.month or "")}
        else:
            result = {"ok": outlook_delivery(path, owner, args.month or "", args.action)}
        print(json.dumps(result))
        return 0
    except (OSError, sqlite3.Error, StoreError, ValueError):
        print("Local SQLite report or Outlook ledger is unavailable.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
