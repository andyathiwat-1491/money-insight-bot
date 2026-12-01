from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from services.mvp import StoreError
from services.production_daily_report import format_report, load_report, reserve_delivery, scheduled_day
from services.spending import Transaction, recorded_month_totals, summarize_spending


class ProductionDailyReportTests(TestCase):
    def test_monthly_report_includes_only_the_requested_bangkok_month(self) -> None:
        rows = [
            Transaction(datetime(2026, 11, 30, 16, 59, tzinfo=timezone.utc), "Food", "", Decimal("1.00"), "THB"),
            Transaction(datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc), "Food", "", Decimal("5.00"), "THB"),
        ]
        report = format_report(rows, date(2026, 11, 1), through=date(2026, 11, 30))
        self.assertIn("Monthly spending for November 2026", report)
        self.assertIn("Gross expenses: THB 1.00 across 1 expense(s)", report)
        self.assertIn("Net spending: THB 1.00", report)

    def test_refunds_are_booked_independently_of_original_expense(self) -> None:
        def row(timestamp: str, amount: str, kind: str, currency: str = "THB") -> Transaction:
            return Transaction(datetime.fromisoformat(timestamp), "Food", "", Decimal(amount), currency, kind)

        rows = [
            row("2026-11-30T16:59:59+00:00", "100.01", "expense"),
            row("2026-11-30T17:00:00+00:00", "25.05", "refund"),
            row("2026-12-01T10:00:00+00:00", "10.02", "refund"),
            row("2026-12-01T10:00:00+00:00", "200.00", "wallet_top_up"),
            row("2026-12-01T10:00:00+00:00", "200.00", "internal_transfer"),
            row("2026-12-01T10:00:00+00:00", "200.00", "savings"),
            row("2026-12-01T10:00:00+00:00", "200.00", "expense", "USD"),
        ]
        november = date(2026, 11, 30)
        december = date(2026, 12, 1)
        summary = summarize_spending(rows, november, december, {"Food"})
        self.assertEqual(summary.gross, Decimal("100.01"))
        self.assertEqual(summary.refunds, Decimal("35.07"))
        self.assertEqual(summary.total, Decimal("64.94"))
        self.assertEqual(summary.daily_average, Decimal("32.47"))
        self.assertEqual(summary.expense_count, 1)
        self.assertEqual(len(summary.transactions), 3)
        self.assertEqual(summary.by_category, {"Food": Decimal("100.01")})
        self.assertEqual(summary.refunds_by_category, {"Food": Decimal("35.07")})
        self.assertEqual(recorded_month_totals(rows, 2026, {"Food"}), {
            date(2026, 11, 1): Decimal("100.01"), december: Decimal("-35.07"),
        })
        self.assertIn("Net spending: THB -35.07", format_report(rows, december))
        self.assertIn("0 expense(s)", format_report(rows, december))
        self.assertIn("No expenses or refunds", format_report(rows, date(2026, 12, 2)))
        self.assertFalse(summarize_spending(rows, november, december, {"Coffee"}).transactions)

    def test_bangkok_schedule_and_persistent_owner_specific_reservation(self) -> None:
        self.assertIsNone(scheduled_day(datetime(2026, 11, 30, 16, 58, 59, tzinfo=timezone.utc)))
        day = date(2026, 11, 30)
        self.assertEqual(scheduled_day(datetime(2026, 11, 30, 16, 59, tzinfo=timezone.utc)), day)
        self.assertIsNone(scheduled_day(datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc)))
        with TemporaryDirectory() as directory:
            ledger = Path(directory) / "delivery.sqlite3"
            self.assertTrue(reserve_delivery(ledger, "test-owner", day))
            self.assertFalse(reserve_delivery(ledger, "test-owner", day))
            self.assertTrue(reserve_delivery(ledger, "main-owner", day))

    @patch("services.production_daily_report.ProductionReader")
    def test_reports_refuse_mismatched_auth_and_recipient_before_fetching_transactions(self, reader_type) -> None:
        owner = str(uuid4())
        settings = {
            "SUPABASE_PROD_REPORT_OWNER_UUID": owner,
            "DISCORD_PROD_REPORT_OWNER_ID": "100000000000000001",
            "SUPABASE_PROD_REPORT_EMAIL": "synthetic@example.invalid",
            "SUPABASE_PROD_REPORT_PASSWORD": "synthetic",
        }
        reader = reader_type.return_value
        reader.authenticated_owner.return_value = ("synthetic", str(uuid4()))
        with self.assertRaises(StoreError):
            load_report(settings, date(2026, 11, 30))
        reader.rows.assert_not_called()
        reader.authenticated_owner.return_value = ("synthetic", owner)
        reader.rows.return_value = [{"id": owner, "discord_user_id": "100000000000000002"}]
        with self.assertRaises(StoreError):
            load_report(settings, date(2026, 11, 30))
        reader.spending_and_categories.assert_not_called()
