import unittest
from decimal import Decimal

from services.expense import parse_expense_amount, validate_expense_description


class ExpenseValidationTests(unittest.TestCase):
    def test_positive_amounts_are_exact_decimals(self) -> None:
        for value in ("0.01", " 42 ", "12.30", "999999999.99"):
            with self.subTest(value=value):
                self.assertEqual(parse_expense_amount(value), Decimal(value.strip()))
                self.assertIsInstance(parse_expense_amount(value), Decimal)

    def test_invalid_amounts_are_rejected(self) -> None:
        for value in ("", "abc", "0", "-1", "NaN", "Infinity", "1e999", "1000000000", "0.001"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_expense_amount(value)

    def test_description_is_optional_and_trimmed(self) -> None:
        self.assertEqual(validate_expense_description(None), "")
        self.assertEqual(validate_expense_description("  Synthetic lunch  "), "Synthetic lunch")

    def test_description_length_limit(self) -> None:
        self.assertEqual(validate_expense_description("x" * 200), "x" * 200)
        with self.assertRaises(ValueError):
            validate_expense_description("x" * 201)
