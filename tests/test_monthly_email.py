import json
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from services.monthly_email import monthly_email
from services.mvp import DemoStore, Expense
from services.spending import EXPENSE_CATEGORIES
from services.summary_server import summary_handler


class MonthlyEmailTests(unittest.TestCase):
    def test_previous_month_uses_bangkok_boundary_and_renders_aggregates(self) -> None:
        month_change = datetime(2024, 2, 29, 17, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            store = DemoStore(Path(directory) / "synthetic.sqlite3")
            for index, (stamp, category, amount) in enumerate((
                (datetime(2024, 1, 31, 16, 59, tzinfo=timezone.utc), "Food", "500"),
                (datetime(2024, 1, 31, 17, tzinfo=timezone.utc), "Food", "58"),
                (datetime(2024, 2, 29, 16, 59, tzinfo=timezone.utc), "อื่นๆ", "29"),
                (month_change, "Food", "1000"),
            ), 1):
                store.save(Expense(101, 200, index, stamp, Decimal(amount), category, "<private note>"))
            rows = store.list_expenses(101)
            previous = monthly_email(rows, month_change.replace(hour=16))
            report = monthly_email(rows, month_change)
        self.assertEqual(previous["month"], "2024-01")
        self.assertEqual(report["month"], "2024-02")
        self.assertIn("February 2024", report["subject"])
        for text in (
            "Total expenses: 87.00 THB", "Expense transactions: 2", "Average per calendar day: 3.00 THB",
            "Highest-spending category: ค่าอาหาร (58.00 THB)", "Spending on 2 of 29 calendar days.",
            "Peak day: 01 Feb", "<td>29 Feb</td><td>29.00</td>", "<td>02 Feb</td><td>0.00</td>",
        ):
            self.assertIn(text, report["html"])
        for category in EXPENSE_CATEGORIES:
            self.assertIn(f"<td>{category}</td>", report["html"])
        self.assertNotIn("private note", report["html"])
        self.assertNotIn(">Food<", report["html"])

    def test_empty_month_and_january_rollover(self) -> None:
        result = monthly_email([], datetime(2026, 12, 31, 17, tzinfo=timezone.utc))
        self.assertEqual(result["month"], "2026-12")
        self.assertIn("Total expenses: 0.00 THB", result["html"])
        self.assertIn("Expense transactions: 0", result["html"])
        self.assertIn("Highest-spending category: No spending", result["html"])
        self.assertIn("No expenses were recorded this month.", result["html"])

    def test_monthly_endpoint_authentication_preview_and_delivery_claim(self) -> None:
        token = "synthetic-monthly-email-test-token"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.sqlite3"
            DemoStore(path)
            ledger = path.with_suffix(".deliveries.sqlite3")
            store = DemoStore(path, read_only=True)
            with ThreadingHTTPServer(("127.0.0.1", 0), summary_handler(store, 101, token)) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                http = HTTPConnection("127.0.0.1", server.server_port, timeout=3)

                def request(method: str, endpoint: str, *, authenticated: bool = True) -> tuple[int, dict]:
                    headers = {"Authorization": f"Bearer {token}"} if authenticated else {}
                    http.request(method, endpoint, headers=headers)
                    response = http.getresponse()
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    return response.status, json.loads(response.read())

                try:
                    with patch("services.summary_server.datetime") as clock:
                        clock.now.return_value = datetime(2024, 3, 1, tzinfo=timezone.utc)
                        preview, delivery = "/summary/monthly", "/summary/monthly-email-delivery"
                        self.assertEqual(request("GET", preview, authenticated=False)[0], 401)
                        self.assertEqual(request("POST", delivery, authenticated=False)[0], 401)
                        status, report = request("GET", preview)
                        self.assertEqual((status, report["month"]), (200, "2024-02"))
                        self.assertFalse(ledger.exists())
                        self.assertEqual(request("POST", delivery), (200, {"claimed": True, **report}))
                        self.assertEqual(request("POST", delivery), (200, {"claimed": False}))
                        self.assertEqual(request("GET", preview), (200, report))
                        self.assertTrue(request("POST", "/summary/daily-delivery")[1]["claimed"])
                        clock.now.return_value = datetime(2024, 4, 1, tzinfo=timezone.utc)
                        self.assertEqual(request("POST", delivery)[1]["month"], "2024-03")
                finally:
                    http.close()
                    server.shutdown()
                    thread.join()
            self.assertEqual(store.list_expenses(101), [])

    def test_workflow_import_is_inactive_and_previews_without_sending(self) -> None:
        workflow_path = Path(__file__).resolve().parents[1] / "n8n_workflows" / "monthly_email.json"
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        nodes = {node["name"]: node for node in workflow["nodes"]}
        trigger = nodes["First day at 09:00 Bangkok"]
        send = nodes["Send monthly email"]
        self.assertFalse(workflow["active"])
        self.assertEqual(workflow["settings"]["timezone"], "Asia/Bangkok")
        self.assertTrue(trigger["disabled"])
        self.assertEqual(trigger["parameters"]["rule"]["interval"][0]["expression"], "0 9 1 * *")
        self.assertTrue(send["disabled"])
        self.assertFalse(send["retryOnFail"])
        self.assertEqual(send["parameters"]["toEmail"], "")
        self.assertNotIn("Preview monthly report", workflow["connections"])
        self.assertIn("claimed === true", nodes["Continue only on a new monthly claim"]["parameters"]["jsCode"])
