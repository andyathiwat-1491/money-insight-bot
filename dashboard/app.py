"""Run the local Streamlit spending dashboard."""

import sqlite3
from calendar import month_name
from dataclasses import replace
from datetime import datetime

import altair as alt
import streamlit as st

from services.demo import LOOPBACK, RESET_PHRASE, IsolatedDemoStore, configured_sqlite_store, reset_demo
from services.mvp import DemoStore, StoreError, config, owner_id
from services.spending import (
    BANGKOK, EXPENSE_CATEGORIES, ZERO, SpendingSummary, Transaction, dashboard_category, month_bounds, summarize_spending,
)

TEAL = "#147D6F"
TABLE_LIMIT = 15


def dismiss_demo_reset() -> None:
    st.session_state.pop("demo_reset_target", None)


@st.dialog("Confirm demo reset", on_dismiss=dismiss_demo_reset)
def confirm_demo_reset(identity: str, generation: int) -> None:
    st.write("This clears the demo expenses and invalidates all pending receipt reviews.")
    phrase = st.text_input("Type RESET DEMO to continue.", key="demo_reset_phrase")
    if st.button("Confirm reset", type="primary", disabled=phrase != RESET_PHRASE):
        try:
            count = reset_demo(config(), st.get_option("server.address"), phrase, identity, generation)
        except StoreError as error:
            st.error(str(error))
        except (sqlite3.Error, OSError):
            st.error("The demo reset did not complete. Check the database and try again.")
        else:
            dismiss_demo_reset()
            st.session_state["demo_reset_result"] = f"Demo data reset. Removed {count} expense(s)."
            st.rerun()


def show_demo_controls(store: DemoStore, settings: dict[str, str], bind_address: str | None) -> None:
    st.subheader("Demo Controls")
    if not isinstance(store, IsolatedDemoStore):
        st.text(f"Database: {store.path}")
        st.button("Reset Demo Data", disabled=True)
        return
    st.text(f"Database: {store.path}\nDemo ID: {store.identity}")
    if message := st.session_state.pop("demo_reset_result", None):
        st.success(message)
    allowed = settings.get("SPENDING_DEMO_RESET_ALLOWED") == "1" and bind_address in LOOPBACK
    if st.button("Reset Demo Data", disabled=not allowed) and store.identity is not None:
        try:
            generation = store.receipt_generation()
        except (StoreError, sqlite3.Error, OSError):
            st.error("Could not verify the demo database for reset.")
        else:
            st.session_state.pop("demo_reset_phrase", None)
            st.session_state["demo_reset_target"] = (store.identity, generation)
    if allowed and (target := st.session_state.get("demo_reset_target")):
        confirm_demo_reset(*target)


def daily_trend_chart(summary: SpendingSummary) -> alt.Chart:
    days = sorted(summary.by_day)
    daily_data = alt.Data(values=[
        {
            "day": f"{day.isoformat()}T00:00:00Z",
            "label": day.strftime("%d %b"),
            "full_date": day.strftime("%d %b %Y"),
            "amount": float(summary.by_day[day]),
        }
        for day in days
    ])
    chart = alt.Chart(daily_data).encode(
        y=alt.Y("amount:Q", title="Spending (THB)", axis=alt.Axis(format=",.0f")),
        tooltip=[
            alt.Tooltip("full_date:N", title="Bangkok date"),
            alt.Tooltip("amount:Q", title="THB", format=",.2f"),
        ],
    ).properties(height=250)

    if len(days) <= 2:
        return chart.mark_bar(color=TEAL, size=44, cornerRadiusEnd=4).encode(
            x=alt.X("label:O", sort=[day.strftime("%d %b") for day in days], title=None,
                    axis=alt.Axis(labelAngle=0)),
        )

    # The timestamps position Bangkok date buckets on a UTC scale without a browser time zone shift.
    tick_days = days if len(days) <= 7 else days[::5]
    last_gap = (days[-1] - tick_days[-1]).days
    if last_gap >= 3:
        tick_days.append(days[-1])
    elif last_gap:
        tick_days[-1] = days[-1]
    tick_values = [alt.DateTime(year=day.year, month=day.month, date=day.day, utc=True) for day in tick_days]
    return chart.mark_line(color=TEAL, strokeWidth=3, point=True).encode(
        x=alt.X("day:T", title=None, scale=alt.Scale(type="utc", nice=False),
                axis=alt.Axis(values=tick_values, labelExpr="utcFormat(datum.value, '%d %b')",
                              labelAngle=-35, labelOverlap=False)),
    ).interactive(bind_y=False)


def show_charts(summary: SpendingSummary, categories: list[str]) -> None:
    category_panel, trend_panel = st.columns([1, 1.45])
    with category_panel:
        st.subheader("Spending by category")
        if categories:
            category_totals = [
                {"category": category, "amount": float(summary.by_category.get(category, ZERO))}
                for category in categories
            ]
            category_data = alt.Data(values=category_totals)
            hover = alt.selection_point(fields=["category"], on="pointerover", clear="pointerout", empty=False)
            category_chart = (
                alt.Chart(category_data)
                .mark_bar(cornerRadiusEnd=5)
                .encode(
                    x=alt.X("amount:Q", title="Spending (THB)", axis=alt.Axis(format=",.0f")),
                    y=alt.Y("category:N", sort="-x", title=None),
                    color=alt.condition(hover, alt.value("#0E5048"), alt.value(TEAL)),
                    tooltip=[
                        alt.Tooltip("category:N", title="Category"),
                        alt.Tooltip("amount:Q", title="THB", format=",.2f"),
                    ],
                )
                .add_params(hover)
                .properties(height=250)
            )
            st.altair_chart(category_chart, width="stretch")
            st.dataframe(
                [{"Category": row["category"], "Spending (THB)": row["amount"]} for row in category_totals],
                hide_index=True,
                width="stretch",
                column_config={"Spending (THB)": st.column_config.NumberColumn(format="฿%.2f")},
            )
        else:
            st.info("No categories match these filters.")

    with trend_panel:
        st.subheader("Daily spending trend")
        st.altair_chart(daily_trend_chart(summary), width="stretch")


def show_transactions(summary: SpendingSummary) -> None:
    st.subheader("Recent transactions")
    if not summary.transactions:
        st.info("No transactions match these filters.")
        return

    visible_transactions = summary.transactions[:TABLE_LIMIT]
    st.caption(f"Showing {len(visible_transactions)} of {len(summary.transactions)} filtered transactions, newest first.")
    st.dataframe(
        [
            {
                "Bangkok date and time": transaction.occurred_at.astimezone(BANGKOK).strftime("%Y-%m-%d %H:%M"),
                "Category": transaction.category,
                "Description": transaction.description,
                "Amount (THB)": float(transaction.amount),
            }
            for transaction in visible_transactions
        ],
        hide_index=True,
        width="stretch",
        column_config={"Amount (THB)": st.column_config.NumberColumn(format="฿%.2f")},
    )


def production_transactions(settings: dict[str, str]) -> list[Transaction] | None:
    from services.production import ProductionReader

    reader = ProductionReader(settings)
    if st.session_state.get("production_access_token"):
        if st.button("Sign out"):
            del st.session_state["production_access_token"]
            st.rerun()
    else:
        with st.form("production-sign-in", clear_on_submit=True):
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in")
        if not submitted:
            return None
        try:
            st.session_state["production_access_token"] = reader.login(email, password)
        except Exception:
            st.error("Production sign-in failed.")
            return None
    reader.session_token = st.session_state["production_access_token"]
    try:
        return reader.list_expenses(0)
    except Exception:
        del st.session_state["production_access_token"]
        st.error("Production data could not be read. Sign in again.")
        return None


def main() -> None:
    st.set_page_config(page_title="Money Insight | Monthly spending dashboard", layout="wide")
    st.title("Monthly Spending Dashboard")
    today = datetime.now(BANGKOK).date()
    try:
        settings = config()
        mode = settings.get("SPENDING_MODE")
        if mode not in ("demo", "production"):
            st.info("Set SPENDING_MODE to demo to view expenses from SQLite.")
            return
        bind_address = st.get_option("server.address")
        if bind_address not in LOOPBACK:
            st.error("Stored expenses require a loopback-only dashboard.")
            return
        if mode == "production":
            rows = production_transactions(settings)
            if rows is None:
                return
        else:
            store = configured_sqlite_store(settings, read_only=True)
            rows = store.list_expenses(owner_id(settings))
        transactions = [replace(row, category=dashboard_category(row.category)) for row in rows]
    except StoreError as error:
        st.error(str(error))
        return
    except Exception:
        st.error("Couldn't load stored expenses. Check the local data store configuration.")
        return

    if mode == "demo":
        show_demo_controls(store, settings, bind_address)

    recorded_years = {row.occurred_at.astimezone(BANGKOK).year for row in transactions}
    years = sorted(recorded_years | {today.year}, reverse=True)
    year_column, month_column = st.columns(2)
    with year_column:
        year = st.selectbox("Year", years, index=years.index(today.year))
    with month_column:
        month = st.selectbox("Month", range(1, 13), index=today.month - 1, format_func=month_name.__getitem__)
    month_start, month_end = month_bounds(year, month)

    date_column, category_column = st.columns([1, 1.45])
    with date_column:
        selected_dates = st.date_input(
            "Date range (Bangkok)",
            value=(month_start, month_end),
            min_value=month_start,
            max_value=month_end,
            key=f"dates-{year}-{month}",
            format="DD/MM/YYYY",
        )
    with category_column:
        selected_categories = st.multiselect("Categories", EXPENSE_CATEGORIES, default=EXPENSE_CATEGORIES)

    if len(selected_dates) != 2:
        st.info("Select a start and end date to see spending for that period.")
        return

    start, end = selected_dates
    summary = summarize_spending(transactions, start, end, set(selected_categories))
    total, count, average, highest = st.columns(4)
    total.metric("Total expenses (THB)", f"฿{summary.total:,.2f}", border=True)
    count.metric("Expense transactions", len(summary.transactions), border=True)
    average.metric(
        "Average daily spending (THB)",
        f"฿{summary.daily_average:,.2f}",
        help="Total divided by the number of Bangkok calendar days in the selected range, including days with no spending.",
        border=True,
    )
    highest_category = summary.highest_category
    highest.metric(
        "Highest-spending category",
        highest_category or "—",
        help=f"฿{summary.by_category[highest_category]:,.2f}" if highest_category else None,
        border=True,
    )
    st.space("small")
    show_charts(summary, selected_categories)
    show_transactions(summary)


if __name__ == "__main__":
    main()

