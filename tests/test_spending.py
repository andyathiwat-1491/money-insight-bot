import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal

from services.spending import EXPENSE_CATEGORIES, Transaction, dashboard_category, month_bounds, summarize_spending


class SpendingSummaryTests(unittest.TestCase):
    def test_dashboard_category_mapping_preserves_totals_and_respects_date_filters(self) -> None:
        start, end = month_bounds(2026, 11)
        transactions = [
            Transaction(datetime(2026, 11, 1, 16, 59, tzinfo=timezone.utc), "Food", "", Decimal("25"), "THB"),
            Transaction(datetime(2026, 11, 1, 17, 0, tzinfo=timezone.utc), "ค่าอาหาร", "", Decimal("75"), "THB"),
            Transaction(datetime(2026, 11, 2, 9, tzinfo=timezone.utc), "Legacy", "", Decimal("10"), "THB"),
        ]
        mapped = [replace(row, category=dashboard_category(row.category)) for row in transactions]
        before = summarize_spending(transactions, start, end, {row.category for row in transactions})
        after = summarize_spending(mapped, start, end, set(EXPENSE_CATEGORIES))
        self.assertEqual((after.total, after.daily_average, len(after.transactions)),
                         (before.total, before.daily_average, len(before.transactions)))
        self.assertEqual(after.by_category, {"ค่าอาหาร": Decimal("100"), "อื่นๆ": Decimal("10")})
        self.assertEqual([row.category for row in transactions], ["Food", "ค่าอาหาร", "Legacy"])
        self.assertEqual(dashboard_category(" FOOD "), "ค่าอาหาร")
        day = date(2026, 11, 2)
        filtered = summarize_spending(mapped, day, day, {"ค่าอาหาร"})
        self.assertEqual(filtered.transactions, [mapped[1]])
        self.assertEqual(filtered.total, Decimal("75"))

    def test_monthly_expenses_use_bangkok_boundaries_and_full_leap_month(self) -> None:
        start, end = month_bounds(2024, 2)
        self.assertEqual((start, end), (date(2024, 2, 1), date(2024, 2, 29)))
        transactions = [
            Transaction(datetime(2024, 1, 31, 16, 59, tzinfo=timezone.utc), "อื่นๆ", "", Decimal("9"), "THB"),
            Transaction(datetime(2024, 1, 31, 17, 0, tzinfo=timezone.utc), "อื่นๆ", "", Decimal("29"), "THB"),
            Transaction(datetime(2024, 2, 29, 16, 59, tzinfo=timezone.utc), "ค่าอาหาร", "", Decimal("58"), "THB"),
            Transaction(datetime(2024, 2, 29, 17, 0, tzinfo=timezone.utc), "ค่าอาหาร", "", Decimal("9"), "THB"),
        ]
        summary = summarize_spending(transactions, start, end, set(EXPENSE_CATEGORIES))
        self.assertEqual((len(summary.transactions), summary.total, summary.daily_average),
                         (2, Decimal("87"), Decimal("3")))
        self.assertEqual(summary.highest_category, "ค่าอาหาร")
        self.assertEqual(len(summary.by_day), 29)
        self.assertEqual(summary.by_day[date(2024, 2, 2)], Decimal("0"))
        other = summarize_spending(transactions, start, end, {"อื่นๆ"})
        self.assertEqual(other.by_category, {"อื่นๆ": Decimal("29")})
        self.assertEqual(other.daily_average, Decimal("1"))

    def test_empty_month_has_no_highest_category_and_zero_daily_totals(self) -> None:
        start, end = month_bounds(2025, 2)
        summary = summarize_spending([], start, end, set(EXPENSE_CATEGORIES))
        self.assertEqual((len(summary.transactions), summary.total, summary.daily_average),
                         (0, Decimal("0"), Decimal("0")))
        self.assertEqual(len(summary.by_day), 28)
        self.assertIsNone(summary.highest_category)

    def test_bangkok_midnight_and_inclusive_zero_spend_days(self) -> None:
        purchases = [
            Transaction(datetime(2026, 1, 1, 16, 59, tzinfo=timezone.utc), "Food", "Sample", Decimal("20"), "THB"),
            Transaction(datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc), "Food", "Sample", Decimal("120.50"), "THB"),
        ]

        summary = summarize_spending(purchases, date(2026, 1, 2), date(2026, 1, 3), {"Food"})

        self.assertEqual(summary.transactions, [purchases[1]])
        self.assertEqual(summary.by_day, {date(2026, 1, 2): Decimal("120.50"), date(2026, 1, 3): Decimal("0")})
        self.assertEqual(summary.daily_average, Decimal("60.25"))

    def test_category_and_currency_filters(self) -> None:
        timestamp = datetime(2026, 1, 2, 9, tzinfo=timezone.utc)
        selected = Transaction(timestamp, "Food", "Sample", Decimal("70.25"), "THB")
        purchases = [
            selected,
            Transaction(timestamp, "Transport", "Sample", Decimal("30"), "THB"),
            Transaction(timestamp, "Food", "Sample", Decimal("5"), "USD"),
        ]
        day = date(2026, 1, 2)

        summary = summarize_spending(purchases, day, day, {"Food"})
        empty = summarize_spending(purchases, day, day, set())

        self.assertEqual(summary.by_category, {"Food": Decimal("70.25")})
        self.assertEqual(summary.total, summary.daily_average)
        self.assertEqual(empty.transactions, [])
        self.assertEqual(empty.total, Decimal("0"))
