"""Build an aggregate-only email for the previous Bangkok calendar month."""

from collections.abc import Iterable
from dataclasses import replace
from datetime import date, datetime, timedelta
from html import escape

from services.spending import (
    BANGKOK, EXPENSE_CATEGORIES, ZERO, SpendingSummary, Transaction, dashboard_category,
    month_bounds, summarize_spending,
)


def previous_month_bounds(now: datetime) -> tuple[date, date]:
    previous = now.astimezone(BANGKOK).date().replace(day=1) - timedelta(days=1)
    return month_bounds(previous.year, previous.month)


def previous_month_summary(
    transactions: Iterable[Transaction], now: datetime
) -> tuple[date, date, SpendingSummary]:
    start, end = previous_month_bounds(now)
    return start, end, summarize_month(transactions, start, end)


def summarize_month(transactions: Iterable[Transaction], start: date, end: date) -> SpendingSummary:
    mapped = (replace(row, category=dashboard_category(row.category)) for row in transactions)
    return summarize_spending(mapped, start, end, set(EXPENSE_CATEGORIES))


def monthly_email(transactions: Iterable[Transaction], now: datetime) -> dict[str, str]:
    start, end, summary = previous_month_summary(transactions, now)
    highest = summary.highest_category
    highest_label = (
        f"{escape(highest)} ({summary.by_category[highest]:,.2f} THB)" if highest else "No spending"
    )
    category_rows = "".join(
        f"<tr><td>{escape(category)}</td><td>{summary.by_category.get(category, ZERO):,.2f}</td></tr>"
        for category in EXPENSE_CATEGORIES
    )
    daily_rows = "".join(
        f"<tr><td>{day:%d %b}</td><td>{amount:,.2f}</td></tr>"
        for day, amount in summary.by_day.items()
    )
    spending_days = sum(amount > ZERO for amount in summary.by_day.values())
    trend = f"Spending on {spending_days} of {end.day} calendar days."
    if spending_days:
        peak_day = max(summary.by_day, key=summary.by_day.__getitem__)
        trend += f" Peak day: {peak_day:%d %b} ({summary.by_day[peak_day]:,.2f} THB)."
    else:
        trend = "No expenses were recorded this month."
    period = f"{start:%B %Y}"
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#152c35">
<h1 style="color:#147d6f">Monthly spending report</h1>
<p><strong>{period}</strong> · Asia/Bangkok</p>
<ul>
<li>Total expenses: {summary.total:,.2f} THB</li>
<li>Expense transactions: {len(summary.transactions)}</li>
<li>Average per calendar day: {summary.daily_average:,.2f} THB</li>
<li>Highest-spending category: {highest_label}</li>
</ul>
<h2>Spending by category</h2>
<table cellpadding="5"><thead><tr><th scope="col">Category</th><th scope="col">THB</th></tr></thead>
<tbody>{category_rows}</tbody></table>
<h2>Daily spending trend</h2>
<p>{trend}</p>
<table cellpadding="5"><thead><tr><th scope="col">Bangkok date</th><th scope="col">THB</th></tr></thead>
<tbody>{daily_rows}</tbody></table>
</body></html>"""
    return {"month": f"{start:%Y-%m}", "subject": f"Money Insight | {period} spending report", "html": html}
