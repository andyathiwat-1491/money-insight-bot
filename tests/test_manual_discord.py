import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from pypdf import PdfReader

from services.manual_discord import reserve
from services.mvp import DemoStore, Expense
from services.summary_server import summary_handler


class ManualDiscordTests(unittest.TestCase):
    def test_concurrent_reservations_have_one_winner(self) -> None:
        with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(max_workers=8) as pool:
            path = Path(folder) / "manual.sqlite3"
            statuses = list(pool.map(lambda index: reserve(path, 101, str(index), "same"), range(12)))
            self.assertEqual(statuses.count("reserved"), 1)
            self.assertEqual(statuses.count("duplicate"), 11)

    def test_pdf_preview_and_mock_delivery(self) -> None:
        token = "synthetic-manual-pdf-token"
        boundary = datetime(2026, 11, 30, 17, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.sqlite3"
            seed = DemoStore(path)
            seed.save(Expense(101, 200, 1, boundary, Decimal("60"), "Food"))
            seed.save(Expense(101, 200, 2, boundary.replace(day=29), Decimal("90"), "Food"))
            seed.save(Expense(101, 200, 3, boundary.replace(day=29, month=12), Decimal("500"), "Food"))
            original = path.read_bytes()
            store = DemoStore(path, read_only=True)

            def exercise(destination: str | None) -> None:
                handler = summary_handler(store, 101, token, manual_discord=True, manual_destination=destination)
                with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
                    thread = Thread(target=server.serve_forever, daemon=True)
                    thread.start()

                    def request(identifier: str, month: str = "", *, authorized: bool = True) -> tuple[int, dict]:
                        headers = {"Content-Type": "application/json"}
                        if authorized:
                            headers["Authorization"] = f"Bearer {token}"
                        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as client:
                            client.request("POST", "/summary/manual-monthly-discord",
                                           json.dumps({"request_id": identifier, "month": month}), headers)
                            response = client.getresponse()
                            return response.status, json.loads(response.read())

                    try:
                        self.assertEqual(request("unauth", authorized=False)[0], 401)
                        self.assertEqual(request("invalid", "2026-13")[0], 400)
                        if destination is None:
                            self.assertEqual(request("preview"), (200, {
                                "month": "2026-12", "filename": "money-insight-monthly-2026-12-month-to-date.pdf",
                                "month_to_date": True, "total_thb": "60.00", "transaction_count": 1,
                                "status": "preview",
                            }))
                            self.assertFalse(path.with_suffix(".manual-discord.sqlite3").exists())
                            return

                        with patch("services.manual_discord.HTTPSConnection") as transport:
                            discord = transport.return_value
                            response = discord.getresponse.return_value
                            filename = "money-insight-monthly-2026-12-month-to-date.pdf"
                            response.status = 200
                            response.read.return_value = json.dumps({
                                "id": "123", "attachments": [{"filename": filename}],
                            }).encode()
                            self.assertEqual(request("first")[1]["status"], "sent")
                            method, webhook = discord.request.call_args.args
                            self.assertEqual((method, webhook), ("POST", f"{destination}?wait=true"))
                            multipart = discord.request.call_args.kwargs["body"]
                            self.assertIn(b'name="files[0]"', multipart)
                            pdf = multipart[multipart.index(b"%PDF-"):multipart.rindex(b"%%EOF") + 5]
                            pages = PdfReader(BytesIO(pdf)).pages
                            self.assertEqual(len(pages), 2)
                            self.assertIn("Month-to-date", pages[0].extract_text())
                            self.assertIn("2026-12-01", pages[1].extract_text())
                            self.assertNotIn("2026-12-02", pages[1].extract_text())
                            self.assertEqual(request("first")[1]["status"], "already_sent")
                            self.assertEqual(request("second")[1]["status"], "duplicate")
                            self.assertEqual(discord.request.call_count, 1)

                            seed.save(Expense(101, 200, 4, boundary, Decimal("25"), "Food"))
                            self.assertEqual(request("first")[1]["status"], "already_sent")
                            self.assertEqual(request("second")[1]["status"], "duplicate")
                            self.assertEqual(request("third")[1]["total_thb"], "85.00")
                            self.assertEqual(discord.request.call_count, 2)

                            response.status = 503
                            self.assertEqual(request("past", "2026-11")[0], 502)
                            self.assertIn(b'money-insight-monthly-2026-11.pdf', discord.request.call_args.kwargs["body"])
                            self.assertEqual(request("past", "2026-11")[1]["status"], "delivery_unconfirmed")
                            self.assertEqual(request("past-again", "2026-11")[1]["status"], "duplicate")
                            self.assertEqual(discord.request.call_count, 3)
                    finally:
                        server.shutdown()
                        thread.join()

            with patch("services.summary_server.datetime") as clock:
                clock.now.return_value = boundary
                exercise(None)
                self.assertEqual(path.read_bytes(), original)
                exercise("/api/webhooks/123/synthetic")
            self.assertFalse(path.with_suffix(".deliveries.sqlite3").exists())
