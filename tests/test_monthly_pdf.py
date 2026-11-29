import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from pypdf import PdfReader

from services.monthly_pdf import monthly_pdf
from services.mvp import DemoStore, Expense
from services.summary_server import summary_handler


class MonthlyPdfTests(unittest.TestCase):
    def test_authenticated_pdf_uses_existing_monthly_data_without_writing(self) -> None:
        token = "synthetic-monthly-pdf-test-token"
        boundary = datetime(2024, 2, 29, 17, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            seed = DemoStore(path)
            for index, (owner, stamp, amount) in enumerate((
                (101, datetime(2024, 1, 31, 17, tzinfo=timezone.utc), "58"),
                (101, boundary.replace(hour=16), "29"),
                (101, boundary, "999"),
                (102, boundary.replace(hour=16), "777"),
            ), 1):
                seed.save(Expense(owner, 200, index, stamp, Decimal(amount), "Food", "synthetic private memo"))
            original_db = path.read_bytes()
            store = DemoStore(path, read_only=True)
            with ThreadingHTTPServer(("127.0.0.1", 0), summary_handler(store, 101, token)) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                http = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
                endpoint = "/summary/monthly.pdf"
                auth = {"Authorization": f"Bearer {token}"}
                try:
                    for headers in ({}, {"Authorization": "Bearer wrong"}):
                        http.request("GET", endpoint, headers=headers)
                        response = http.getresponse()
                        self.assertEqual(response.status, 401)
                        response.read()
                    with patch("services.summary_server.datetime") as clock:
                        clock.now.return_value = boundary
                        http.request("GET", endpoint, headers=auth)
                        response = http.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader("Content-Type"), "application/pdf")
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        self.assertEqual(response.getheader("Content-Disposition"),
                                         'attachment; filename="money-insight-monthly-2024-02.pdf"')
                        body = response.read()
                        self.assertEqual(int(response.getheader("Content-Length")), len(body))
                        self.assertTrue(body.startswith(b"%PDF-"))
                        http.request("GET", f"{endpoint}?month=2024-02", headers=auth)
                        response = http.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader("Content-Disposition"),
                                         'attachment; filename="money-insight-monthly-2024-02.pdf"')
                        self.assertTrue(response.read().startswith(b"%PDF-"))
                        http.request("POST", endpoint, headers=auth)
                        response = http.getresponse()
                        self.assertEqual(response.status, 404)
                        response.read()
                finally:
                    http.close()
                    server.shutdown()
                    thread.join()
            self.assertEqual(path.read_bytes(), original_db)
            self.assertFalse(path.with_suffix(".deliveries.sqlite3").exists())

        pdf = PdfReader(BytesIO(body), strict=True)
        self.assertEqual(len(pdf.pages), 2)
        for page in pdf.pages:
            self.assertAlmostEqual(float(page.mediabox.width), 595.28, places=1)
            self.assertAlmostEqual(float(page.mediabox.height), 841.89, places=1)
        summary, daily = (page.extract_text() for page in pdf.pages)
        self.assertIn("87.00 THB", summary)
        self.assertIn("3.00 THB", summary)
        self.assertIn("ค่าใช้จ่ายรายเดือน", summary)
        self.assertIn("ค่าโทรศัพท์", summary)
        self.assertIn("ค่าบริการอินเทอร์เน็ต", summary)
        self.assertIn("2024-02-01 1 58.00", daily)
        self.assertIn("2024-02-02 0 0.00", daily)
        self.assertIn("2024-02-29 1 29.00", daily)
        for private_or_excluded in ("synthetic private memo", "777.00", "999.00"):
            self.assertNotIn(private_or_excluded, summary + daily)

    def test_empty_month_includes_a_full_31_day_table(self) -> None:
        filename, body = monthly_pdf([], datetime(2026, 12, 31, 17, tzinfo=timezone.utc))
        self.assertEqual(filename, "money-insight-monthly-2026-12.pdf")
        pdf = PdfReader(BytesIO(body), strict=True)
        self.assertEqual(len(pdf.pages), 2)
        self.assertIn("ไม่พบรายการค่าใช้จ่ายในเดือนนี้", pdf.pages[0].extract_text())
        self.assertIn("2026-12-31 0 0.00", pdf.pages[1].extract_text())
