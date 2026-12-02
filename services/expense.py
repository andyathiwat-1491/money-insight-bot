"""Validate amounts and descriptions for expense previews."""

import re
from datetime import date
from decimal import Decimal

MAX_AMOUNT = Decimal("999999999.99")
MAX_DESCRIPTION_LENGTH = 200


def parse_expense_date(day: int, month: int, year: int, today: date) -> date:
    if year >= 2400:
        year -= 543
    booked_day = date(year, month, day)
    if booked_day > today:
        raise ValueError("Expense date cannot be in the future.")
    return booked_day


def parse_expense_amount(value: str) -> Decimal:
    value = value.strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Enter an amount from 0.01 to 999,999,999.99 THB with up to two decimal places.")

    amount = Decimal(value)
    if not 0 < amount <= MAX_AMOUNT:
        raise ValueError("Enter an amount greater than zero.")
    return amount


def validate_expense_description(value: str | None) -> str:
    if value is None:
        return ""
    if len(value) > MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"Keep the description to {MAX_DESCRIPTION_LENGTH} characters or fewer.")
    return value.strip()
