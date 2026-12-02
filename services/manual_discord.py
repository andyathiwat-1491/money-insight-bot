"""On-demand monthly PDFs and their local delivery reservations."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
from uuid import uuid4

from services.monthly_email import summarize_month
from services.monthly_pdf import render_monthly_pdf
from services.mvp import DemoStore
from services.spending import BANGKOK, month_bounds


class DiscordSendError(RuntimeError):
    """Discord delivery could not be confirmed."""


def webhook_path(url: str) -> str:
    match = re.fullmatch(r"https://discord\.com(/api/webhooks/[0-9]+/[A-Za-z0-9_-]+)(?:\?wait=true)?", url)
    if not match:
        raise ValueError("Use an HTTPS discord.com webhook URL.")
    return match[1]


def verify_report_webhook(path: str, guild_id: str, channel_id: str) -> None:
    try:
        with closing(HTTPSConnection("discord.com", timeout=8)) as connection:
            connection.request("GET", path, headers={"User-Agent": "DiscordBot (https://discord.com, 1.0)"})
            response = connection.getresponse()
            if response.status == 200:
                webhook = json.loads(response.read(65537))
                if (webhook.get("type") == 1 and webhook.get("name") == "Money Insight Monthly Report"
                        and webhook.get("guild_id") == guild_id and webhook.get("channel_id") == channel_id):
                    return
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, RecursionError):
        pass
    raise DiscordSendError("The webhook does not match the verified monthly report channel.")


def send_webhook(path: str, filename: str, pdf: bytes, *, expected_channel_id: str | None = None) -> None:
    boundary = uuid4().hex
    payload = json.dumps({"attachments": [{"id": 0, "filename": filename}],
                          "allowed_mentions": {"parse": []}})
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
        f"Content-Type: application/json\r\n\r\n{payload}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{filename}\"\r\n"
        "Content-Type: application/pdf\r\n\r\n"
    ).encode("ascii") + pdf + f"\r\n--{boundary}--\r\n".encode("ascii")
    try:
        with closing(HTTPSConnection("discord.com", timeout=15)) as connection:
            connection.request("POST", f"{path}?wait=true", body=body, headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": "DiscordBot (https://discord.com, 1.0)",
            })
            response = connection.getresponse()
            if response.status == 200:
                message = json.loads(response.read(65537))
                if (isinstance(message, dict) and isinstance(message.get("id"), str)
                        and message["id"].isdigit()
                        and (expected_channel_id is None or message.get("channel_id") == expected_channel_id)
                        and any(
                            isinstance(item, dict) and item.get("filename") == filename
                            and (expected_channel_id is None or item.get("size") == len(pdf))
                            for item in message.get("attachments", [])
                        )):
                    return
    except (OSError, HTTPException, ValueError, TypeError, RecursionError):
        pass
    raise DiscordSendError("Discord delivery was not confirmed. Reservation retained.")


def reserve(path: Path, actor: int, request_id: str, fingerprint: str) -> str:
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS requests (
                actor TEXT NOT NULL, request_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY (actor, request_id)
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS requests_by_report ON requests (actor, fingerprint)")
        prior = db.execute("SELECT status FROM requests WHERE actor = ? AND request_id = ?",
                           (str(actor), request_id)).fetchone()
        if prior:
            return {"reserved": "delivery_unconfirmed", "sent": "already_sent",
                    "duplicate": "duplicate"}[prior[0]]
        duplicate = db.execute("SELECT 1 FROM requests WHERE actor = ? AND fingerprint = ?",
                               (str(actor), fingerprint)).fetchone()
        status = "duplicate" if duplicate else "reserved"
        db.execute("INSERT INTO requests VALUES (?, ?, ?, ?)", (str(actor), request_id, fingerprint, status))
        return status


def generate_and_send(
    store: DemoStore, actor: int, month: str, request_id: str, today: date, destination: str | None,
) -> dict[str, str | bool | int]:
    start, end = month_bounds(*map(int, month.split("-")))
    month_to_date = start <= today <= end
    if month_to_date:
        end = today
    summary = summarize_month(store.list_expenses(actor), start, end)
    filename, body = render_monthly_pdf(start, end, summary, month_to_date=month_to_date)
    result = {"month": month, "filename": filename, "month_to_date": month_to_date,
              "total_thb": f"{summary.total:.2f}", "transaction_count": len(summary.transactions)}
    if destination is None:
        return {**result, "status": "preview"}

    # Key on visible spending data, independent of PDF creation time and zero-spend days.
    entries = Counter((row.occurred_at.astimezone(BANGKOK).date().isoformat(),
                       row.category, f"{row.amount:.2f}") for row in summary.transactions)
    fingerprint = sha256(json.dumps([month, month_to_date, sorted(entries.items())]).encode()).hexdigest()
    ledger = store.path.with_suffix(".manual-discord.sqlite3")
    status = reserve(ledger, actor, request_id, fingerprint)
    if status == "reserved":
        send_webhook(destination, filename, body)
        with closing(sqlite3.connect(ledger, timeout=5)) as db, db:
            db.execute("UPDATE requests SET status = 'sent' WHERE actor = ? AND request_id = ?",
                       (str(actor), request_id))
        status = "sent"
        return {**result, "status": status}
    return {"status": status}
