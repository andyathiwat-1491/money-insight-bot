"""Synthetic transaction source for the local dashboard."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from services.spending import BANGKOK, Transaction

CATEGORIES = (
    ("Food & drink", ("Lunch", "Coffee", "Dinner"), (5500, 8500, 14500, 22000)),
    ("Transport", ("Train fare", "Bus fare", "Taxi"), (2500, 4400, 7600, 17500)),
    ("Groceries", ("Market produce", "Weekly groceries"), (18500, 32500, 49000, 62000)),
    ("Shopping", ("Stationery", "Household supplies"), (12900, 23900, 38000, 45000)),
    ("Leisure", ("Cinema ticket", "Weekend activity"), (15000, 22000, 31000, 42000)),
)


def load_demo_transactions(today: date | None = None) -> list[Transaction]:
    """Return a repeatable six-week sample ending on the supplied Bangkok date."""
    today = today if today is not None else datetime.now(BANGKOK).date()
    transactions = []
    for day_offset in reversed(range(42)):
        day = today - timedelta(days=day_offset)
        if day_offset % 7 == 6:
            continue
        groups = [day_offset % 2, 2 + (day_offset * 2 + day_offset // 3) % 3]
        if day_offset % 3 == 0:
            groups.append(1 - day_offset % 2)
        for position, group in enumerate(groups):
            category, labels, prices = CATEGORIES[group]
            minutes = (day_offset * 7) % 60
            transactions.append(Transaction(
                occurred_at=datetime.combine(day, time(8 + position * 4, minutes), BANGKOK),
                category=category,
                description=labels[(day_offset + position) % len(labels)],
                amount=Decimal(prices[(day_offset + group) % len(prices)]) / 100,
                currency="THB",
            ))
    return transactions
