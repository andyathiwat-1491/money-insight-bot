"""Durable local reservations and acknowledgements for monthly Discord PDFs."""

import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

MONTH_PATTERN = r"[0-9]{4}-(?:0[1-9]|1[0-2])"


def _initialize(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS monthly_discord_claims (
            actor TEXT NOT NULL,
            month TEXT NOT NULL,
            reserved_at TEXT NOT NULL,
            message_id TEXT,
            acknowledged_at TEXT,
            PRIMARY KEY (actor, month)
        )
    """)


def claim_monthly_discord(path: Path, actor: int, month: str) -> tuple[bool, str]:
    ledger = path.with_suffix(".deliveries.sqlite3")
    with closing(sqlite3.connect(ledger, timeout=2)) as connection, connection:
        _initialize(connection)
        result = connection.execute("""
            INSERT INTO monthly_discord_claims (actor, month, reserved_at)
            VALUES (?, ?, ?) ON CONFLICT (actor, month) DO NOTHING
        """, (str(actor), month, datetime.now(timezone.utc).isoformat()))
        message_id, = connection.execute("""
            SELECT message_id FROM monthly_discord_claims WHERE actor = ? AND month = ?
        """, (str(actor), month)).fetchone()
        return result.rowcount == 1, "acknowledged" if message_id else "reserved"


def acknowledge_monthly_discord(path: Path, actor: int, month: str, message_id: str) -> bool:
    if (not re.fullmatch(MONTH_PATTERN, month)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", message_id)
            or int(message_id) >= 2**64):
        raise ValueError("Invalid Discord acknowledgement.")
    ledger = path.with_suffix(".deliveries.sqlite3")
    with closing(sqlite3.connect(ledger, timeout=2)) as connection, connection:
        _initialize(connection)
        connection.execute("""
            UPDATE monthly_discord_claims SET message_id = ?, acknowledged_at = ?
            WHERE actor = ? AND month = ? AND message_id IS NULL
        """, (message_id, datetime.now(timezone.utc).isoformat(), str(actor), month))
        row = connection.execute("""
            SELECT message_id FROM monthly_discord_claims WHERE actor = ? AND month = ?
        """, (str(actor), month)).fetchone()
        return row == (message_id,)
