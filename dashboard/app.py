"""Run the local Streamlit spending dashboard."""

import sqlite3
from calendar import month_name
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from html import escape

import plotly.graph_objects as go
import streamlit as st

from dashboard.charts import category_chart, daily_trend_chart, monthly_chart
from dashboard.theme import BRAND, KPI_COLORS, STYLES
from services.demo import LOOPBACK, RESET_PHRASE, IsolatedDemoStore, configured_sqlite_store, reset_demo
from services.mvp import DemoStore, StoreError, config, owner_id
from services.production import ProductionReader
from services.spending import (
    BANGKOK, EXPENSE_CATEGORIES, ZERO, SpendingSummary, Transaction, dashboard_category, month_bounds,
    recorded_month_totals, summarize_spending,
)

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


def production_transactions(
    settings: dict[str, str], reader_type: type[ProductionReader] = ProductionReader
) -> tuple[list[Transaction], tuple[str, ...]] | None:
    reader = reader_type(settings)
    if st.session_state.get("production_access_token"):
        if st.button("Sign out"):
            for key in ("production_access_token", "report_categories", "transaction_search"):
                st.session_state.pop(key, None)
            st.rerun()
    else:
        st.title("Money Insight")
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
        with st.spinner("Loading expenses…"):
            return reader.spending_and_categories(0)
    except Exception:
        del st.session_state["production_access_token"]
        st.error("Production data could not be read. Sign in again.")
        return None


PAGES = {
    "Overview": "◈", "Spending Trends": "↗", "Category Analysis": "◉",
    "Transaction History": "≡", "Spending Insights": "✦", "Monthly Comparison": "▥",
}


def money(amount: Decimal) -> str:
    return f"THB {amount:,.2f}"


def show_header(page: str, subtitle: str, period: str, mode: str) -> None:
    st.html(f"""
        <header class="mi-hero">
          <div><p>{escape(mode)} · Bangkok time</p><h1>{escape(page)}</h1>
          <p>{escape(subtitle)}</p></div>
          <div class="mi-period"><small>Reporting period</small><strong>{escape(period)}</strong></div>
        </header>
    """)


def show_kpis(summary: SpendingSummary) -> None:
    category = summary.highest_category
    has_data = bool(summary.transactions)
    cards = (
        ("฿", "Net spending", money(summary.total) if has_data else "—",
         f"Gross {money(summary.gross)} · Refunds {money(summary.refunds)}"),
        ("≡", "Expenses", str(summary.expense_count), "Matching expenses"),
        ("↗", "Average daily spending", money(summary.daily_average) if has_data else "—", "Includes days with no spending"),
        ("◉", "Top spending category", category or "—", money(summary.by_category[category]) if category else "No matching expenses"),
    )
    markup = []
    for (icon, label, value, caption), (accent, tint) in zip(cards, KPI_COLORS, strict=True):
        markup.append(f"""
            <div class="mi-kpi" style="--mi-accent:{accent};--mi-tint:{tint}">
              <span class="mi-kpi-icon" aria-hidden="true">{icon}</span>
              <span class="mi-kpi-label">{escape(label)}</span>
              <strong class="mi-kpi-value">{escape(value)}</strong><small>{escape(caption)}</small>
            </div>
        """)
    st.html(f'<div class="mi-kpis" aria-label="Spending summary">{"".join(markup)}</div>')


def show_chart(figure: go.Figure, label: str) -> None:
    st.plotly_chart(figure, width="stretch", theme=None,
                    config={"displayModeBar": False, "scrollZoom": False}, key=label)


def show_daily(summary: SpendingSummary) -> None:
    with st.container(key="panel_daily"):
        st.subheader("Daily spending")
        st.caption("Net THB spending by Bangkok booking date")
        if summary.transactions:
            show_chart(daily_trend_chart(summary), "daily_trend")
        else:
            st.info("No recorded expenses match this date range and category filter.", icon=":material/insights:")


def show_categories(summary: SpendingSummary, *, donut: bool) -> None:
    name = "category_mix" if donut else "category_ranking"
    with st.container(key=f"panel_{name}"):
        st.subheader("Spending mix" if donut else "Category ranking")
        st.caption("Share of gross expenses" if donut else "Gross expenses by category")
        if not summary.by_category:
            st.info("No category totals are available for this selection.")
        elif donut and (summary.gross <= ZERO or min(summary.by_category.values()) < ZERO):
            st.info("Spending shares require positive totals with no negative category amounts.")
        else:
            show_chart(category_chart(summary.by_category, donut=donut), name)
        if summary.refunds_by_category and not donut:
            st.dataframe(
                [{"Category": category, "Refunds (THB)": money(total)}
                 for category, total in sorted(summary.refunds_by_category.items())],
                hide_index=True, width="stretch",
            )


def show_transactions(summary: SpendingSummary, *, searchable: bool) -> None:
    with st.container(key="panel_transactions"):
        st.subheader("Transactions" if searchable else "Recent transactions")
        if not summary.transactions:
            st.info("No transactions match these filters. Try a different reporting period or category.")
            return

        rows = summary.transactions
        if searchable:
            query = st.text_input(
                "Search transactions", placeholder="Description, category, date, or amount", key="transaction_search",
            ).strip().casefold()
            if query:
                rows = [
                    row for row in rows if any(query in value.casefold() for value in (
                        row.category, row.description, row.transaction_type,
                        row.occurred_at.astimezone(BANGKOK).strftime("%Y-%m-%d %H:%M"),
                        f"{row.amount:.2f}", money(row.amount),
                    ))
                ]
        if not rows:
            st.info("No transactions match your search.")
            return
        page_count = (len(rows) + TABLE_LIMIT - 1) // TABLE_LIMIT
        page = st.selectbox("Page", range(1, page_count + 1)) if searchable and page_count > 1 else 1
        offset = (page - 1) * TABLE_LIMIT
        visible = rows[offset:offset + TABLE_LIMIT]
        st.caption(f"Showing {offset + 1}–{offset + len(visible)} of {len(rows)} transactions · newest first")
        st.dataframe(
            [{"Bangkok date and time": row.occurred_at.astimezone(BANGKOK).strftime("%Y-%m-%d %H:%M"),
              "Category": row.category, "Type": row.transaction_type.title(),
              "Description": row.description, "Amount (THB)": money(row.spending_effect)}
             for row in visible],
            hide_index=True, width="stretch",
        )


def show_insights(summary: SpendingSummary) -> None:
    with st.container(key="panel_insights"):
        st.subheader("What drove spending")
        if not summary.transactions:
            st.info("Record an expense in this period to see spending insights.")
            return
        if category := summary.highest_category:
            category_total = summary.by_category[category]
            share = (
                f" ({category_total / summary.gross:.0%} of gross expenses)"
                if summary.gross > ZERO and min(summary.by_category.values()) >= ZERO else ""
            )
            st.markdown(f"**Leading category** · {category} accounted for {money(category_total)}{share}.")
        active_days = {row.occurred_at.astimezone(BANGKOK).date() for row in summary.transactions}
        peak = max(sorted(active_days), key=summary.by_day.__getitem__)
        st.markdown(f"**Highest net spending day with activity** · {peak:%d %b %Y} recorded {money(summary.by_day[peak])}.")
        st.markdown(f"**Activity frequency** · Expenses or refunds were recorded on {len(active_days)} of {len(summary.by_day)} selected days.")


def show_monthly(totals: dict[date, Decimal], year: int, month: int, *, compare: bool) -> None:
    with st.container(key="panel_monthly"):
        st.subheader("Monthly comparison" if compare else "Monthly spending")
        st.caption(f"{year} · net spending for selected categories across whole calendar months · "
                   "months without records are omitted")
        if not totals or (compare and len(totals) < 2):
            st.info("At least two months with matching expenses are needed to compare spending."
                    if compare else "There are no recorded months for these categories in this year.")
            return
        show_chart(monthly_chart(totals, month), "monthly_trend")
        if compare:
            st.dataframe(
                [{"Month": period.strftime("%B %Y"), "Spending (THB)": money(value)} for period, value in totals.items()],
                hide_index=True, width="stretch",
            )
        st.caption("Totals reflect available records. The current month can be incomplete.")


def main(
    *, allow_local_demo: bool = False, settings: dict[str, str] | None = None,
    reader_type: type[ProductionReader] = ProductionReader,
) -> None:
    st.set_page_config(page_title="Money Insight · Spending analytics", page_icon=":material/payments:",
                       layout="wide", initial_sidebar_state="auto")
    st.html(STYLES)
    today = datetime.now(BANGKOK).date()
    try:
        if settings is None:
            settings = config()
        mode = settings.get("SPENDING_MODE", "production")
        if mode != "production" and not (allow_local_demo and mode == "demo"):
            st.title("Money Insight")
            st.error("Configure this dashboard for Production Supabase access.")
            return
        bind_address = st.get_option("server.address")
        if bind_address not in LOOPBACK:
            st.error("Stored expenses require a loopback-only dashboard.")
            return
        if mode == "production":
            production_data = production_transactions(settings, reader_type)
            if production_data is None:
                return
            transactions, category_options = production_data
        else:
            with st.spinner("Loading expenses…"):
                store = configured_sqlite_store(settings, read_only=True)
                rows = store.list_expenses(owner_id(settings))
            transactions = [replace(row, category=dashboard_category(row.category)) for row in rows]
            category_options = EXPENSE_CATEGORIES
    except StoreError as error:
        st.error(str(error))
        return
    except Exception:
        st.error("Couldn't load expenses. Check the dashboard configuration and try again.")
        return

    years = sorted({row.occurred_at.astimezone(BANGKOK).year for row in transactions} | {today.year}, reverse=True)
    with st.sidebar:
        st.html(BRAND)
        page = st.radio("Dashboard", tuple(PAGES), format_func=lambda name: f"{PAGES[name]}   {name}")
        st.divider()
        st.subheader("Filters")
        year = st.selectbox("Year", years, index=years.index(today.year))
        month = st.selectbox("Month", range(1, 13), index=today.month - 1, format_func=month_name.__getitem__)
        month_start, month_end = month_bounds(year, month)
        selected_dates = st.date_input(
            "Date range (Bangkok)", value=(month_start, month_end),
            min_value=month_start, max_value=month_end, key=f"dates-{year}-{month}", format="DD/MM/YYYY",
        )
        with st.expander("Categories"):
            selected_categories = st.multiselect(
                "Selected categories", category_options, default=category_options, disabled=not category_options,
                key="report_categories",
            )
        if category_options:
            st.caption(f"{len(selected_categories)} of {len(category_options)} categories selected")
        else:
            st.caption("No categories are available for your account.")
        if mode == "demo":
            with st.expander("Demo controls"):
                show_demo_controls(store, settings, bind_address)

    if len(selected_dates) != 2:
        st.info("Select both a start and end date.")
        return

    start, end = selected_dates
    categories = set(selected_categories)
    summary = summarize_spending(transactions, start, end, categories)
    period = f"{start:%d %b} – {end:%d %b %Y}" if page != "Monthly Comparison" else str(year)
    subtitles = {
        "Overview": "Your spending, categories, and recent transactions.",
        "Spending Trends": "Follow changes in recorded spending across days and months.",
        "Category Analysis": "See where spending is concentrated.",
        "Transaction History": "Search the expenses in your selected period.",
        "Spending Insights": "Patterns based on the expenses you recorded.",
        "Monthly Comparison": "Compare available calendar-month totals.",
    }
    show_header(page, subtitles[page], period, mode.title())

    if page == "Overview":
        show_kpis(summary)
        daily, mix = st.columns([1.65, 1], gap="medium")
        with daily:
            show_daily(summary)
        with mix:
            show_categories(summary, donut=True)
        show_transactions(summary, searchable=False)
    elif page == "Spending Trends":
        show_daily(summary)
        show_monthly(recorded_month_totals(transactions, year, categories), year, month, compare=False)
    elif page == "Category Analysis":
        mix, ranking = st.columns([1, 1.28], gap="medium")
        with mix:
            show_categories(summary, donut=True)
        with ranking:
            show_categories(summary, donut=False)
    elif page == "Transaction History":
        show_transactions(summary, searchable=True)
    elif page == "Spending Insights":
        show_insights(summary)
    elif page == "Monthly Comparison":
        show_monthly(recorded_month_totals(transactions, year, categories), year, month, compare=True)


if __name__ == "__main__":
    main()
