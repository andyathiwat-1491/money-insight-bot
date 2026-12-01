"""Aggregate transactions by Bangkok calendar date."""

from calendar import monthrange
from collections.abc import Iterable, Set
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

BANGKOK = ZoneInfo("Asia/Bangkok")
ZERO = Decimal("0")
EXPENSE_CATEGORIES = (
    "ค่ากาแฟ", "ค่าอาหาร", "ค่าเดินทาง", "ของใช้ส่วนตัว", "ค่าน้ำ",
    "ค่าไฟ", "ค่าโทรศัพท์", "ค่าของใช้ในบ้าน", "ค่าบริการอินเทอร์เน็ต", "อื่นๆ",
)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def dashboard_category(category: str) -> str:
    category = category.strip()
    if category.casefold() == "food":
        return "ค่าอาหาร"
    return category if category in EXPENSE_CATEGORIES else "อื่นๆ"


@dataclass(frozen=True)
class Transaction:
    occurred_at: datetime
    category: str
    description: str
    amount: Decimal
    currency: str
    transaction_type: str = "expense"

    @property
    def spending_effect(self) -> Decimal:
        return -self.amount if self.transaction_type == "refund" else self.amount


@dataclass(frozen=True)
class SpendingSummary:
    transactions: list[Transaction]
    by_category: dict[str, Decimal]
    by_day: dict[date, Decimal]
    total: Decimal
    daily_average: Decimal
    gross: Decimal
    refunds: Decimal
    expense_count: int
    refunds_by_category: dict[str, Decimal]

    @property
    def highest_category(self) -> str | None:
        return min(self.by_category, key=lambda category: (-self.by_category[category], category), default=None)


def summarize_spending(
    transactions: Iterable[Transaction], start: date, end: date, categories: Set[str]
) -> SpendingSummary:
    day_count = (end - start).days + 1
    if day_count < 1:
        raise ValueError("Start date must be on or before the end date.")

    by_day = dict.fromkeys((start + timedelta(days=offset) for offset in range(day_count)), ZERO)
    by_category: dict[str, Decimal] = {}
    matching = []
    refunds_by_category: dict[str, Decimal] = {}
    expense_count = 0
    for transaction in transactions:
        day = transaction.occurred_at.astimezone(BANGKOK).date()
        if (day in by_day and transaction.category in categories and transaction.currency == "THB"
                and transaction.transaction_type in {"expense", "refund"}):
            matching.append(transaction)
            by_day[day] += transaction.spending_effect
            totals = refunds_by_category if transaction.transaction_type == "refund" else by_category
            totals[transaction.category] = totals.get(transaction.category, ZERO) + transaction.amount
            expense_count += transaction.transaction_type == "expense"

    total = sum(by_day.values(), ZERO)
    matching.sort(key=lambda transaction: transaction.occurred_at, reverse=True)
    return SpendingSummary(
        matching, by_category, by_day, total, total / day_count, sum(by_category.values(), ZERO),
        sum(refunds_by_category.values(), ZERO), expense_count, refunds_by_category,
    )


def recorded_month_totals(
    transactions: Iterable[Transaction], year: int, categories: Set[str]
) -> dict[date, Decimal]:
    """Return Bangkok month totals only for months with matching THB transactions."""
    summary = summarize_spending(transactions, date(year, 1, 1), date(year, 12, 31), categories)
    months: dict[date, Decimal] = {}
    for transaction in reversed(summary.transactions):
        month = transaction.occurred_at.astimezone(BANGKOK).date().replace(day=1)
        months[month] = months.get(month, ZERO) + transaction.spending_effect
    return months
