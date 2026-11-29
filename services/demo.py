"""Initialize and reset an explicitly isolated SQLite database for a live demo."""

import argparse
import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from services.mvp import ROOT, DemoStore, Expense, ExpiredReceiptError, StoreError, config, owner_id
from services.spending import BANGKOK, Transaction

LOOPBACK = {"127.0.0.1", "::1"}
RESET_PHRASE = "RESET DEMO"


def isolated_path(settings: dict[str, str]) -> Path:
    raw = settings.get("SPENDING_DEMO_DB", "")
    path = Path(raw)
    if (settings.get("SPENDING_MODE") != "demo" or not path.is_absolute()
            or path.suffix.lower() not in {".sqlite", ".sqlite3", ".db"}):
        raise StoreError("Set demo mode and an explicit absolute SQLite path for resettable presentation data.")
    main = ROOT / ".spending-demo.sqlite3"
    if path.name.casefold() == main.name.casefold():
        raise StoreError("The main SQLite database cannot be initialized or reset as presentation data.")
    return path


def check_path(path: Path, *, exists: bool = True) -> None:
    """Reject redirects and shared files before any SQLite connection."""
    try:
        if not path.parent.is_dir():
            raise ValueError
        for candidate in (path, *(Path(f"{path}{suffix}") for suffix in ("-journal", "-wal", "-shm"))):
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                if candidate == path and exists:
                    raise
                continue
            if (stat.S_ISLNK(info.st_mode)
                    or (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                raise ValueError
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise StoreError("The isolated demo database path is missing or unsafe.") from None


class IsolatedDemoStore(DemoStore):
    def __init__(self, path: Path, actor: int, *, read_only: bool = False) -> None:
        self.path = path
        self.read_only = True
        self.actor = actor
        self.identity: str | None = None
        with closing(self.connect()) as database:
            self.identity = self.metadata(database)[0]
        self.read_only = read_only

    def metadata(self, database: sqlite3.Connection) -> tuple[str, int]:
        try:
            row = database.execute(
                "SELECT identity, owner, generation FROM live_demo_identity WHERE singleton = 1"
            ).fetchone()
            if row is not None:
                identity, owner, generation = row
                if (str(UUID(identity)) == identity and owner == str(self.actor)
                        and isinstance(generation, int) and generation >= 0
                        and self.identity in (None, identity)):
                    return identity, generation
        except (sqlite3.Error, ValueError, TypeError, AttributeError):
            pass
        raise StoreError("The SQLite file is not a verified isolated demo database for this owner.")

    def connect(self) -> sqlite3.Connection:
        check_path(self.path)
        mode = "ro" if self.read_only else "rw"
        database = sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True)
        try:
            self.metadata(database)
        except BaseException:
            database.close()
            raise
        return database

    def list_expenses(self, actor: int) -> list[Transaction]:
        if actor != self.actor:
            raise StoreError("The demo database belongs to a different owner.")
        return super().list_expenses(actor)

    def save(self, expense: Expense, *, receipt_hash: str | None = None, receipt_generation: int | None = None) -> None:
        if expense.actor != self.actor:
            raise StoreError("The demo database belongs to a different owner.")
        super().save(expense, receipt_hash=receipt_hash, receipt_generation=receipt_generation)

    def receipt_generation(self) -> int:
        with closing(self.connect()) as database:
            return self.metadata(database)[1]

    def check_receipt_generation(self, database: sqlite3.Connection, generation: int | None) -> None:
        if generation != self.metadata(database)[1]:
            raise ExpiredReceiptError("ข้อมูล Demo ถูกรีเซ็ตแล้ว กรุณาส่งรูปใหม่เพื่อเริ่มตรวจอีกครั้ง")


def verified_demo_store(settings: dict[str, str], *, read_only: bool = False) -> IsolatedDemoStore:
    return IsolatedDemoStore(isolated_path(settings), owner_id(settings), read_only=read_only)


def configured_sqlite_store(settings: dict[str, str], *, read_only: bool = False) -> DemoStore:
    """Open existing project data normally; apply reset safeguards only to marked files."""
    from services.mvp import demo_db_path

    path = demo_db_path(settings).absolute()
    try:
        with closing(DemoStore(path, read_only=True).connect()) as database:
            marked = database.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'live_demo_identity'"
            ).fetchone()
        if marked:
            return verified_demo_store({**settings, "SPENDING_DEMO_DB": str(path)}, read_only=read_only)
        store = DemoStore(path, read_only=read_only, existing=True)
        if not read_only:
            with closing(store.connect()):
                pass
        return store
    except (sqlite3.Error, OSError) as error:
        raise StoreError(
            f"Cannot open SQLite at {path}. Check that the existing file is accessible to this Windows account. "
            "For presentation testing, initialize a separate file in a writable folder."
        ) from error


def prepare_demo(settings: dict[str, str]) -> Path:
    path = isolated_path(settings)
    actor = owner_id(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_path(path, exists=False)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        verified_demo_store(settings, read_only=True)
        return path
    os.close(descriptor)
    store = DemoStore(path)
    with closing(store.connect()) as database, database:
        database.execute("""
            CREATE TABLE live_demo_identity (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                identity TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL
            )
        """)
        database.execute("""
            CREATE TABLE live_demo_resets (
                generation INTEGER PRIMARY KEY, reset_at TEXT NOT NULL,
                expenses_removed INTEGER NOT NULL, raw_events_removed INTEGER NOT NULL,
                receipt_hashes_removed INTEGER NOT NULL
            )
        """)
        database.execute("INSERT INTO live_demo_identity VALUES (1, ?, ?, 0)", (str(uuid4()), str(actor)))
    verified_demo_store(settings, read_only=True)
    return path


def reset_demo(settings: dict[str, str], bind_address: str | None, confirmation: str,
               identity: str, expected_generation: int) -> int:
    if (bind_address not in LOOPBACK or settings.get("SPENDING_DEMO_RESET_ALLOWED") != "1"
            or confirmation != RESET_PHRASE):
        raise StoreError("Demo reset requires local access, permission, and the exact confirmation phrase.")
    store = verified_demo_store(settings)
    if store.identity != identity:
        raise StoreError("The demo database changed. Open the reset dialog again.")
    with closing(store.connect()) as database, database:
        database.execute("BEGIN IMMEDIATE")
        _, generation = store.metadata(database)
        if generation != expected_generation:
            raise StoreError("The demo was already reset. Open the reset dialog again.")
        expenses = database.execute("DELETE FROM expenses").rowcount
        raw_events = database.execute("DELETE FROM raw_expenses").rowcount
        receipts = database.execute("DELETE FROM confirmed_receipts").rowcount
        database.execute("UPDATE live_demo_identity SET generation = ? WHERE singleton = 1", (generation + 1,))
        database.execute("INSERT INTO live_demo_resets VALUES (?, ?, ?, ?, ?)",
                         (generation + 1, datetime.now(BANGKOK).isoformat(), expenses, raw_events, receipts))
    return expenses


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init"])
    parser.parse_args()
    try:
        path = prepare_demo(config())
    except StoreError as error:
        print(error)
        return 1
    except (sqlite3.Error, OSError):
        print("The isolated demo database could not be initialized.")
        return 1
    print(f"Verified isolated demo database: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
