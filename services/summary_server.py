"""Serve demo summaries and reserve scheduled deliveries for local n8n."""

import argparse
import hmac
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from services.demo import LOOPBACK, IsolatedDemoStore, configured_sqlite_store
from services.manual_discord import DiscordSendError, generate_and_send, webhook_path
from services.monthly_discord import MONTH_PATTERN, acknowledge_monthly_discord, claim_monthly_discord
from services.monthly_email import monthly_email, previous_month_bounds
from services.monthly_pdf import MonthlyPdfError, monthly_pdf, selected_month_pdf
from services.mvp import DemoStore, StoreError, config, daily_report, demo_db_path, owner_id, today_report
from services.spending import BANGKOK


def claim_delivery(store: DemoStore, actor: int, day: date) -> bool:
    ledger = store.path.with_suffix(".deliveries.sqlite3")
    with closing(sqlite3.connect(ledger, timeout=2)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS daily_delivery_claims (
                actor TEXT NOT NULL,
                day TEXT NOT NULL,
                PRIMARY KEY (actor, day)
            )
        """)
        result = connection.execute(
            "INSERT OR IGNORE INTO daily_delivery_claims (actor, day) VALUES (?, ?)",
            (str(actor), day.isoformat()),
        )
        return result.rowcount == 1


def claim_monthly_email(store: DemoStore, actor: int, month: str) -> bool:
    ledger = store.path.with_suffix(".deliveries.sqlite3")
    with closing(sqlite3.connect(ledger, timeout=2)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS monthly_email_claims (
                actor TEXT NOT NULL,
                month TEXT NOT NULL,
                PRIMARY KEY (actor, month)
            )
        """)
        result = connection.execute(
            "INSERT OR IGNORE INTO monthly_email_claims (actor, month) VALUES (?, ?)",
            (str(actor), month),
        )
        return result.rowcount == 1


def summary_handler(
    store: DemoStore, actor: int, token: str, *,
    manual_discord: bool = False, manual_destination: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    expected = f"Bearer {token}".encode("ascii")

    class SummaryHandler(BaseHTTPRequestHandler):
        def authorize(self) -> bool:
            provided = self.headers.get("Authorization", "").encode("latin-1")
            if hmac.compare_digest(provided, expected):
                return True
            self.reply(401, {"error": "Unauthorized."})
            return False

        def do_GET(self) -> None:
            if self.path.partition("?")[0] == "/demo/monthly.pdf":
                if not isinstance(store, IsolatedDemoStore) or not store.read_only:
                    self.reply(404, {"error": "Not found."})
                else:
                    self.handle_demo_pdf()
                return
            if self.path.partition("?")[0] == "/summary/monthly.pdf":
                self.handle_monthly_pdf()
                return
            if self.path == "/summary/monthly":
                self.handle_monthly(deliver=False)
                return
            if self.path != "/summary":
                self.reply(404, {"error": "Not found."})
                return
            if not self.authorize():
                return
            try:
                report = today_report(store, actor)
            except (sqlite3.Error, ValueError, StoreError):
                self.reply(503, {"error": "SQLite demo data unavailable."})
                return
            self.reply(200, {"summary": report})

        def do_POST(self) -> None:
            if self.path == "/summary/manual-monthly-discord" and manual_discord and store.read_only:
                self.handle_manual_discord()
                return
            if isinstance(store, IsolatedDemoStore):
                self.reply(404, {"error": "Delivery routes are unavailable in the isolated demo."})
                return
            if self.path == "/summary/monthly-discord-delivery":
                self.handle_discord_claim()
                return
            if self.path == "/summary/monthly-discord-delivery/ack":
                self.handle_discord_ack()
                return
            if self.path == "/summary/monthly-email-delivery":
                self.handle_monthly(deliver=True)
                return
            if self.path != "/summary/daily-delivery":
                self.reply(404, {"error": "Not found."})
                return
            if not self.authorize():
                return
            try:
                day = datetime.now(BANGKOK).date()
                report = daily_report(store.list_expenses(actor), day)
                claimed = claim_delivery(store, actor, day)
            except (sqlite3.Error, ValueError, StoreError):
                self.reply(503, {"error": "Local summary or delivery ledger unavailable."})
                return
            self.reply(200, {"claimed": True, "summary": report} if claimed else {"claimed": False})

        def handle_manual_discord(self) -> None:
            if not self.authorize():
                return
            length = self.headers.get("Content-Length", "")
            if self.headers.get_content_type() != "application/json":
                self.reply(415, {"error": "Expected application/json."})
                return
            if not re.fullmatch(r"[1-9][0-9]{0,2}", length):
                self.reply(400, {"error": "Invalid request body length."})
                return
            today = datetime.now(BANGKOK).astimezone(BANGKOK).date()
            try:
                payload = json.loads(self.rfile.read(int(length)))
                if not isinstance(payload, dict):
                    raise ValueError
                month = payload.get("month", "")
                if month == "":
                    month = f"{today:%Y-%m}"
                request_id = payload.get("request_id")
                if (not isinstance(month, str) or not re.fullmatch(MONTH_PATTERN, month)
                        or month.startswith("0000-") or not isinstance(request_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_id)):
                    raise ValueError
            except (ValueError, RecursionError):
                self.reply(400, {"error": "Expected a request_id and an optional YYYY-MM month."})
                return
            try:
                result = generate_and_send(store, actor, month, request_id, today, manual_destination)
            except DiscordSendError:
                self.reply(502, {"error": "Discord delivery was not confirmed. Reservation retained."})
                return
            except (sqlite3.Error, StoreError, MonthlyPdfError, ValueError):
                self.reply(503, {"error": "Local manual PDF or delivery ledger unavailable."})
                return
            self.reply(200, result)

        def handle_monthly(self, *, deliver: bool) -> None:
            if not self.authorize():
                return
            try:
                report = monthly_email(store.list_expenses(actor), datetime.now(BANGKOK))
                if deliver:
                    claimed = claim_monthly_email(store, actor, report["month"])
                    self.reply(200, {"claimed": True, **report} if claimed else {"claimed": False})
                else:
                    self.reply(200, report)
            except (sqlite3.Error, ValueError, StoreError):
                self.reply(503, {"error": "Local monthly summary or delivery ledger unavailable."})

        def handle_discord_claim(self) -> None:
            if not self.authorize():
                return
            start, _ = previous_month_bounds(datetime.now(BANGKOK))
            month = f"{start:%Y-%m}"
            try:
                claimed, status = claim_monthly_discord(store.path, actor, month)
            except sqlite3.Error:
                self.reply(503, {"error": "Local Discord delivery ledger unavailable."})
                return
            self.reply(200, {"claimed": claimed, "month": month, "status": status})

        def handle_discord_ack(self) -> None:
            if not self.authorize():
                return
            if self.headers.get_content_type() != "application/json":
                self.reply(415, {"error": "Expected application/json."})
                return
            length = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"[1-9][0-9]{0,2}", length):
                self.reply(400, {"error": "Invalid acknowledgement body length."})
                return
            try:
                payload = json.loads(self.rfile.read(int(length)))
                if not isinstance(payload, dict) or not all(
                    isinstance(payload.get(key), str) for key in ("month", "message_id")
                ):
                    raise ValueError("Invalid acknowledgement body.")
                acknowledged = acknowledge_monthly_discord(
                    store.path, actor, payload["month"], payload["message_id"]
                )
            except (ValueError, RecursionError):
                self.reply(400, {"error": "Invalid Discord acknowledgement."})
                return
            except sqlite3.Error:
                self.reply(503, {"error": "Local Discord delivery ledger unavailable."})
                return
            if not acknowledged:
                self.reply(409, {"error": "Discord reservation missing or acknowledged with a different ID."})
                return
            self.reply(200, {"month": payload["month"], "status": "acknowledged"})

        def handle_monthly_pdf(self) -> None:
            if not self.authorize():
                return
            now = datetime.now(BANGKOK)
            if "?" in self.path:
                query = self.path.partition("?")[2]
                match = re.fullmatch(f"month=({MONTH_PATTERN})", query)
                if not match:
                    self.reply(400, {"error": "Invalid PDF month query."})
                    return
                start, _ = previous_month_bounds(now)
                if match[1] != f"{start:%Y-%m}":
                    self.reply(409, {"error": "Claimed month differs from the current PDF month."})
                    return
            try:
                filename, body = monthly_pdf(store.list_expenses(actor), now)
            except (sqlite3.Error, ValueError, MonthlyPdfError, StoreError):
                self.reply(503, {"error": "Local monthly PDF unavailable."})
                return
            self.send_pdf(filename, body)

        def handle_demo_pdf(self) -> None:
            if not self.authorize():
                return
            query = self.path.partition("?")[2]
            match = re.fullmatch(f"month=({MONTH_PATTERN})", query)
            if not match or match[1].startswith("0000-"):
                self.reply(400, {"error": "Expected exactly one month in YYYY-MM format."})
                return
            year, month = map(int, match[1].split("-"))
            try:
                filename, body = selected_month_pdf(store.list_expenses(actor), year, month)
            except (sqlite3.Error, ValueError, MonthlyPdfError, StoreError):
                self.reply(503, {"error": "Local demo PDF unavailable."})
                return
            self.send_pdf(filename, body)

        def send_pdf(self, filename: str, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def reply(self, status: int, payload: dict[str, str | bool | int]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    return SummaryHandler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--manual-discord", choices=("preview", "send"))
    args = parser.parse_args()
    settings = config()
    try:
        token = settings.get("SPENDING_SUMMARY_TOKEN", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", token):
            raise StoreError("Set SPENDING_SUMMARY_TOKEN to a URL-safe secret of at least 32 characters.")
        actor = owner_id(settings)
        mode = settings.get("SPENDING_MODE", "preview")
        if mode == "demo":
            store = configured_sqlite_store(settings, read_only=True)
            if isinstance(store, IsolatedDemoStore) and args.host not in LOOPBACK:
                raise StoreError("The isolated demo summary server requires a loopback address.")
        elif mode in {"preview", "test"}:
            path = demo_db_path(settings)
            if not path.is_file():
                raise StoreError("The configured local SQLite reporting store is missing.")
            store = DemoStore(path, read_only=True)
        else:
            raise StoreError("Set SPENDING_MODE to preview, demo, or test.")
        destination = None
        if args.manual_discord:
            if not isinstance(store, IsolatedDemoStore):
                raise StoreError("Manual Discord mode requires a verified Presentation SQLite database.")
            if args.manual_discord == "send":
                try:
                    destination = webhook_path(settings.get("SPENDING_MANUAL_DISCORD_WEBHOOK", ""))
                except ValueError as error:
                    raise StoreError("Set SPENDING_MANUAL_DISCORD_WEBHOOK to the existing Discord webhook.") from error
        handler = summary_handler(
            store, actor, token, manual_discord=bool(args.manual_discord), manual_destination=destination,
        )
        with ThreadingHTTPServer((args.host, args.port), handler) as server:
            print(f"SQLite summary ready on {args.host}:{server.server_port}.", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return 0
    except StoreError as error:
        print(error)
        return 1
    except (OSError, sqlite3.Error):
        print("Could not start the local summary server.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
