"""Offline regression tests for the Daily spending trend and its filters."""

import json
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from dashboard.charts import COLORS, category_chart, daily_trend_chart
from services.spending import EXPENSE_CATEGORIES, Transaction, month_bounds, recorded_month_totals, summarize_spending


COFFEE, FOOD = EXPENSE_CATEGORIES[:2]
NOVEMBER_13 = date(2026, 11, 13)
NOVEMBER_14 = date(2026, 11, 14)
TRANSACTIONS = [
    Transaction(datetime(2026, 11, 12, 17, 0, tzinfo=timezone.utc), FOOD, "", Decimal("25"), "THB"),
    Transaction(datetime(2026, 11, 13, 16, 59, tzinfo=timezone.utc), FOOD, "", Decimal("40"), "THB"),
    Transaction(datetime(2026, 11, 14, 17, 0, tzinfo=timezone.utc), COFFEE, "", Decimal("10"), "THB"),
]


class DashboardTrendTests(unittest.TestCase):
    @patch("dashboard.app.config", return_value={"SPENDING_MODE": "production"})
    @patch("dashboard.app.st.get_option", return_value="127.0.0.1")
    @patch("dashboard.app.production_transactions")
    def test_refund_adjusts_net_chart_and_history_but_not_gross_share(self, load, _bind, _config) -> None:
        load.return_value = ([
            Transaction(datetime(2026, 11, 29, 17, tzinfo=timezone.utc), "Food", "", Decimal("1.00"), "THB"),
            Transaction(datetime(2026, 11, 30, 16, tzinfo=timezone.utc), "Food", "", Decimal("0.25"), "THB", "refund"),
        ], ("Food",))
        app = AppTest.from_string("from dashboard.app import main\nmain()").run()
        app.selectbox[0].set_value(2026)
        app.selectbox[1].set_value(11)
        app.run()
        self.assertFalse(app.exception)
        daily, category = [json.loads(chart.proto.spec)["data"][0] for chart in app.get("plotly_chart")]
        self.assertEqual(daily["y"][-1], 0.75)
        self.assertEqual(category["values"], [1.0])
        self.assertEqual(app.dataframe[0].value["Amount (THB)"].tolist(), ["THB -0.25", "THB 1.00"])
        self.assertTrue(any("THB 0.75" in item.proto.body for item in app.get("html")))
        app.radio[0].set_value("Spending Trends").run()
        monthly = json.loads(app.get("plotly_chart")[1].proto.spec)["data"][0]
        self.assertEqual(monthly["y"], [0.75])

    @patch("dashboard.app.config", return_value={"SPENDING_MODE": "production"})
    @patch("dashboard.app.st.get_option", return_value="127.0.0.1")
    @patch("dashboard.app.production_transactions")
    def test_production_category_filter_uses_owner_data(self, load, _bind, _config) -> None:
        for available in (("Food",), ()):
            with self.subTest(available=available):
                load.return_value = ([], available)
                app = AppTest.from_string("from dashboard.app import main\nmain()").run()
                self.assertFalse(app.exception)
                self.assertEqual(app.multiselect[0].options, list(available))
                self.assertEqual(app.multiselect[0].value, list(available))
                self.assertTrue(any("No recorded expenses" in item.value for item in app.info))

    @patch("dashboard.app.config", return_value={"SPENDING_MODE": "demo"})
    @patch("dashboard.app.configured_sqlite_store")
    def test_default_dashboard_never_opens_demo_storage(self, store, _config) -> None:
        app = AppTest.from_string("from dashboard.app import main\nmain()").run()
        self.assertFalse(app.exception)
        self.assertIn("Production Supabase", app.error[0].value)
        store.assert_not_called()

    def chart_spec(self, start: date, end: date) -> dict:
        return daily_trend_chart(summarize_spending(TRANSACTIONS, start, end, {FOOD, COFFEE})).to_dict()

    def test_one_day_includes_a_zero_spending_day(self) -> None:
        spec = self.chart_spec(NOVEMBER_14, NOVEMBER_14)
        self.assertEqual(spec["data"][0]["type"], "bar")
        self.assertEqual(spec["layout"]["xaxis"]["ticktext"], ["14 Nov"])
        self.assertEqual(spec["data"][0]["y"], [0])

    def test_two_days_aggregate_bangkok_dates_and_show_two_axis_labels(self) -> None:
        spec = self.chart_spec(NOVEMBER_13, NOVEMBER_14)
        self.assertEqual(spec["data"][0]["type"], "bar")
        self.assertEqual(spec["layout"]["xaxis"]["type"], "category")
        self.assertEqual(spec["layout"]["xaxis"]["ticktext"], ["13 Nov", "14 Nov"])
        self.assertEqual(spec["data"][0]["y"], [65, 0])

    def test_seven_days_have_seven_points_and_date_labels(self) -> None:
        spec = self.chart_spec(NOVEMBER_13, date(2026, 11, 19))
        self.assertEqual(spec["data"][0]["type"], "scatter")
        self.assertEqual(spec["data"][0]["y"], [65, 0, 10, 0, 0, 0, 0])
        self.assertEqual(spec["layout"]["xaxis"]["tickvals"], [f"2026-11-{day}" for day in range(13, 20)])

    def test_full_months_keep_each_day_with_spaced_axis_labels(self) -> None:
        for month, count in [(10, 31), (11, 30), (2, 28)]:
            with self.subTest(month=month):
                spec = self.chart_spec(*month_bounds(2026, month))
                dates = spec["data"][0]["x"]
                ticks = [date.fromisoformat(tick).day for tick in spec["layout"]["xaxis"]["tickvals"]]
                self.assertEqual(dates, [f"2026-{month:02d}-{day:02d}" for day in range(1, count + 1)])
                self.assertEqual(ticks, sorted(set(ticks)))
                self.assertEqual((ticks[0], ticks[-1]), (1, count))
                self.assertLessEqual(len(ticks), 7)
                self.assertTrue(all(right - left >= 3 for left, right in zip(ticks, ticks[1:])))

    def test_category_colors_are_shared_and_months_exclude_missing_or_non_thb_data(self) -> None:
        totals = {FOOD: Decimal("65.00"), COFFEE: Decimal("10.00")}
        self.assertEqual(list(category_chart(totals, donut=True).data[0].marker.colors),
                         [COLORS[FOOD], COLORS[COFFEE]])
        self.assertEqual(list(category_chart(totals, donut=False).data[0].marker.color),
                         [COLORS[FOOD], COLORS[COFFEE]])
        rows = [*TRANSACTIONS,
                Transaction(datetime(2026, 9, 30, 17, tzinfo=timezone.utc), FOOD, "", Decimal("15.50"), "THB"),
                Transaction(datetime(2026, 12, 1, tzinfo=timezone.utc), FOOD, "", Decimal("999"), "USD")]
        self.assertEqual(recorded_month_totals(rows, 2026, {FOOD}),
                         {date(2026, 10, 1): Decimal("15.50"), date(2026, 11, 1): Decimal("65")})

    @patch("dashboard.app.config", return_value={"SPENDING_MODE": "demo", "SPENDING_OWNER_DISCORD_ID": "101"})
    @patch("dashboard.app.configured_sqlite_store")
    def test_streamlit_reruns_trend_when_date_or_category_changes(self, store, _config) -> None:
        store.return_value.list_expenses.return_value = TRANSACTIONS
        app = AppTest.from_string("from dashboard.app import main\nmain(allow_local_demo=True)",
                                  default_timeout=15).run()
        self.assertFalse(app.exception)
        app.selectbox[0].set_value(2026)
        app.selectbox[1].set_value(11)
        app.run()
        app.date_input[0].set_value((NOVEMBER_13, NOVEMBER_14))
        app.run()

        def trend_values() -> list[float]:
            self.assertFalse(app.exception)
            charts = app.get("plotly_chart")
            return json.loads(charts[0].proto.spec)["data"][0]["y"] if charts else []

        self.assertEqual(trend_values(), [65, 0])
        app.multiselect[0].set_value([COFFEE]).run()
        self.assertEqual(trend_values(), [])
        self.assertTrue(any("No recorded expenses" in message.value for message in app.info))
        app.date_input[0].set_value((NOVEMBER_13, date(2026, 11, 15))).run()
        self.assertEqual(trend_values(), [0, 0, 10])
        self.assertTrue(store.call_args.kwargs["read_only"])

        app.radio[0].set_value("Transaction History").run()
        app.text_input[0].set_value("10.00").run()
        self.assertEqual(len(app.dataframe[0].value), 1)
        app.text_input[0].set_value("missing").run()
        self.assertTrue(any("match your search" in message.value for message in app.info))

        app.radio[0].set_value("Monthly Comparison").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.get("plotly_chart"))
        self.assertTrue(any("At least two months" in message.value for message in app.info))
