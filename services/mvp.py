"""Expense storage and reporting shared by the MVP interfaces."""

import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from dotenv import dotenv_values

from services.spending import BANGKOK, Transaction, summarize_spending

ROOT = Path(__file__).resolve().parents[1]


class StoreError(Exception):
    """A message safe to display to an expense owner."""


@dataclass(frozen=True)
class Expense:
    actor: int
    application: int
    interaction: int
    occurred_at: datetime
    amount: Decimal
    category: str
    note: str = ""

    @property
    def payload(self) -> str:
        return json.dumps(
            [self.application, self.occurred_at.isoformat(), str(self.amount),
             "THB", self.category, self.note], ensure_ascii=False
        )


class Store(Protocol):
    def save(self, expense: Expense) -> None: ...
    def list_expenses(self, actor: int) -> list[Transaction]: ...


class DuplicateReceiptError(StoreError):
    """The owner has already confirmed these exact image bytes."""


class ExpiredReceiptError(StoreError):
    """A reset invalidated the receipt's review."""


class DemoStore:
    """Single-machine SQLite store for synthetic inputs."""

    def __init__(self, path: Path, *, read_only: bool = False, existing: bool = False) -> None:
        self.path = path
        self.read_only = read_only
        self.existing = existing
        if read_only or existing:
            return
        with closing(self.connect()) as database, database:
            database.execute("""
                CREATE TABLE IF NOT EXISTS raw_expenses (
                    actor TEXT, application TEXT, interaction TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY (application, interaction)
                )
            """)
            database.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    actor TEXT NOT NULL, application TEXT, interaction TEXT,
                    occurred_at TEXT NOT NULL, minor_units INTEGER NOT NULL,
                    currency TEXT NOT NULL, category TEXT NOT NULL, note TEXT NOT NULL,
                    PRIMARY KEY (application, interaction)
                )
            """)
            database.execute("""
                CREATE TABLE IF NOT EXISTS confirmed_receipts (
                    actor TEXT NOT NULL, image_sha256 TEXT NOT NULL,
                    PRIMARY KEY (actor, image_sha256)
                )
            """)

    def connect(self) -> sqlite3.Connection:
        if self.read_only or self.existing:
            mode = "ro" if self.read_only else "rw"
            return sqlite3.connect(f"{self.path.absolute().as_uri()}?mode={mode}", uri=True)
        return sqlite3.connect(self.path)

    def receipt_generation(self) -> int | None:
        return None

    def check_receipt_generation(self, database: sqlite3.Connection, generation: int | None) -> None:
        """Ordinary SQLite stores have no reset generation."""

    def save(self, expense: Expense, *, receipt_hash: str | None = None,
             receipt_generation: int | None = None) -> None:
        event = (str(expense.application), str(expense.interaction))
        actor = str(expense.actor)
        with closing(self.connect()) as database, database:
            if receipt_hash is not None:
                database.execute("BEGIN IMMEDIATE")
                self.check_receipt_generation(database, receipt_generation)
                claim = database.execute(
                    "INSERT OR IGNORE INTO confirmed_receipts VALUES (?, ?)", (actor, receipt_hash)
                )
                if claim.rowcount != 1:
                    raise DuplicateReceiptError("This receipt has already been saved.")
            database.execute(
                "INSERT OR IGNORE INTO raw_expenses VALUES (?, ?, ?, ?)",
                (actor, *event, expense.payload),
            )
            raw = database.execute(
                "SELECT actor, payload FROM raw_expenses WHERE application = ? AND interaction = ?", event
            ).fetchone()
            if raw != (actor, expense.payload):
                raise StoreError("This interaction conflicts with an existing expense.")
            saved = database.execute(
                "INSERT OR IGNORE INTO expenses VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (actor, *event, expense.occurred_at.isoformat(), int(expense.amount * 100),
                 "THB", expense.category, expense.note),
            )
            if receipt_hash is not None and saved.rowcount != 1:
                raise StoreError("This receipt interaction has already been saved.")

    def has_receipt(self, actor: int, receipt_hash: str) -> bool:
        with closing(self.connect()) as database:
            return database.execute(
                "SELECT 1 FROM confirmed_receipts WHERE actor = ? AND image_sha256 = ?",
                (str(actor), receipt_hash),
            ).fetchone() is not None

    def list_expenses(self, actor: int) -> list[Transaction]:
        with closing(self.connect()) as database:
            rows = database.execute(
                "SELECT occurred_at, minor_units, currency, category, note FROM expenses WHERE actor = ?",
                (str(actor),),
            ).fetchall()
        return [
            Transaction(datetime.fromisoformat(when), category, note, Decimal(units) / 100, currency)
            for when, units, currency, category, note in rows
        ]


def config() -> dict[str, str]:
    return {**{key: value or "" for key, value in dotenv_values(
        ROOT / ".env", interpolate=False
    ).items()}, **os.environ}


def owner_id(settings: dict[str, str]) -> int:
    try:
        actor = int(settings.get("SPENDING_OWNER_DISCORD_ID", ""))
    except ValueError:
        raise StoreError("Configure SPENDING_OWNER_DISCORD_ID.") from None
    if not 0 < actor < 2**64:
        raise StoreError("Configure SPENDING_OWNER_DISCORD_ID.")
    return actor


def demo_db_path(settings: dict[str, str]) -> Path:
    return Path(settings.get("SPENDING_DEMO_DB") or ROOT / ".spending-demo.sqlite3")


def open_store(settings: dict[str, str]) -> Store | None:
    mode = settings.get("SPENDING_MODE", "preview")
    if mode == "preview":
        return None
    if mode == "demo":
        from services.demo import configured_sqlite_store

        return configured_sqlite_store(settings)
    if mode == "test":
        from services.supabase_test import SupabaseTestStore

        return SupabaseTestStore(settings)
    if mode == "production":
        from services.production import ProductionStore

        return ProductionStore(settings)
    raise StoreError("Set SPENDING_MODE to preview, demo, test, or production.")


def daily_report(transactions: list[Transaction], day: date) -> str:
    summary = summarize_spending(transactions, day, day, {row.category for row in transactions})
    count = len(summary.transactions)
    if not count:
        suggestion = "No expenses were recorded today. Log your next expense to start tracking."
    else:
        category, amount = max(sorted(summary.by_category.items()), key=lambda item: item[1])
        if count == 1:
            suggestion = f"Only one expense ({amount:,.2f} THB) was recorded. Log more expenses to spot a pattern."
        else:
            short_category = " ".join(category.split())[:100]
            suggestion = f"{short_category} was the largest category at {amount:,.2f} THB. Review it before your next purchase."
    return (
        f"Daily spending for {day.isoformat()} (Bangkok)\n"
        f"Total: {summary.total:,.2f} THB across {count} expense(s).\n"
        f"Suggestion: {suggestion}"
    )


def today_report(store: Store, actor: int) -> str:
    return daily_report(store.list_expenses(actor), datetime.now(BANGKOK).date())


