"""Offline regression tests for the Daily spending trend and its filters."""

import json
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pyarrow as pa
from streamlit.testing.v1 import AppTest

from dashboard.app import daily_trend_chart
from services.spending import EXPENSE_CATEGORIES, Transaction, month_bounds, summarize_spending


COFFEE, FOOD = EXPENSE_CATEGORIES[:2]
NOVEMBER_13 = date(2026, 11, 13)
NOVEMBER_14 = date(2026, 11, 14)
TRANSACTIONS = [
    Transaction(datetime(2026, 11, 12, 17, 0, tzinfo=timezone.utc), FOOD, "", Decimal("25"), "THB"),
    Transaction(datetime(2026, 11, 13, 16, 59, tzinfo=timezone.utc), FOOD, "", Decimal("40"), "THB"),
    Transaction(datetime(2026, 11, 14, 17, 0, tzinfo=timezone.utc), COFFEE, "", Decimal("10"), "THB"),
]


class DashboardTrendTests(unittest.TestCase):
    def chart_spec(self, start: date, end: date) -> dict:
        return daily_trend_chart(summarize_spending(TRANSACTIONS, start, end, {FOOD, COFFEE})).to_dict()

    def test_one_day_includes_a_zero_spending_day(self) -> None:
        spec = self.chart_spec(NOVEMBER_14, NOVEMBER_14)
        self.assertEqual(spec["mark"]["type"], "bar")
        self.assertEqual(spec["encoding"]["x"]["sort"], ["14 Nov"])
        self.assertEqual([row["amount"] for row in spec["data"]["values"]], [0])

    def test_two_days_aggregate_bangkok_dates_and_show_two_axis_labels(self) -> None:
        spec = self.chart_spec(NOVEMBER_13, NOVEMBER_14)
        self.assertEqual(spec["mark"]["type"], "bar")
        self.assertEqual(spec["encoding"]["x"]["type"], "ordinal")
        self.assertEqual(spec["encoding"]["x"]["sort"], ["13 Nov", "14 Nov"])
        self.assertEqual([(row["label"], row["amount"]) for row in spec["data"]["values"]],
                         [("13 Nov", 65), ("14 Nov", 0)])

    def test_seven_days_have_seven_points_and_midnight_ticks(self) -> None:
        spec = self.chart_spec(NOVEMBER_13, date(2026, 11, 19))
        self.assertEqual(spec["mark"]["type"], "line")
        self.assertEqual([row["amount"] for row in spec["data"]["values"]], [65, 0, 10, 0, 0, 0, 0])
        axis = spec["encoding"]["x"]["axis"]
        self.assertEqual([tick["date"] for tick in axis["values"]], list(range(13, 20)))
        self.assertTrue(all(tick["utc"] for tick in axis["values"]))
        self.assertEqual(axis["labelExpr"], "utcFormat(datum.value, '%d %b')")

    def test_full_months_keep_each_day_with_spaced_axis_labels(self) -> None:
        for month, count in [(10, 31), (11, 30), (2, 28)]:
            with self.subTest(month=month):
                spec = self.chart_spec(*month_bounds(2026, month))
                rows = spec["data"]["values"]
                ticks = [tick["date"] for tick in spec["encoding"]["x"]["axis"]["values"]]
                self.assertEqual([row["day"] for row in rows],
                                 [f"2026-{month:02d}-{day:02d}T00:00:00Z" for day in range(1, count + 1)])
                self.assertEqual(ticks, sorted(set(ticks)))
                self.assertEqual((ticks[0], ticks[-1]), (1, count))
                self.assertLessEqual(len(ticks), 7)
                self.assertTrue(all(right - left >= 3 for left, right in zip(ticks, ticks[1:])))

    @patch("services.mvp.config", return_value={"SPENDING_MODE": "demo", "SPENDING_OWNER_DISCORD_ID": "101"})
    @patch("services.demo.configured_sqlite_store")
    def test_streamlit_reruns_trend_when_date_or_category_changes(self, store, _config) -> None:
        store.return_value.list_expenses.return_value = TRANSACTIONS
        app_path = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
        app = AppTest.from_file(str(app_path), default_timeout=15).run()
        self.assertFalse(app.exception)
        app.selectbox[0].set_value(2026)
        app.selectbox[1].set_value(11)
        app.run()
        app.date_input[0].set_value((NOVEMBER_13, NOVEMBER_14))
        app.run()

        def trend_values() -> list[float]:
            self.assertFalse(app.exception)
            for chart in app.get("vega_lite_chart"):
                spec = json.loads(chart.proto.spec)
                if spec["encoding"]["tooltip"][0]["field"] == "full_date":
                    table = pa.ipc.open_stream(chart.proto.data.data).read_all()
                    return table["amount"].to_pylist()
            self.fail("Daily trend was not rendered.")

        self.assertEqual(trend_values(), [65, 0])
        app.multiselect[0].set_value([COFFEE]).run()
        self.assertEqual(trend_values(), [0, 0])
        app.date_input[0].set_value((NOVEMBER_13, date(2026, 11, 15))).run()
        self.assertEqual(trend_values(), [0, 0, 10])
        self.assertTrue(store.call_args.kwargs["read_only"])
