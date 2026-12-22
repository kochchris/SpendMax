import unittest
from decimal import Decimal

from spendmax.money import format_cents, to_cents


class ToCentsTests(unittest.TestCase):
    def test_exact_values(self):
        self.assertEqual(to_cents("12.34"), 1234)
        self.assertEqual(to_cents(Decimal("-0.05")), -5)
        self.assertEqual(to_cents(7), 700)

    def test_floats_do_not_drift(self):
        self.assertEqual(to_cents(12.3), 1230)
        self.assertEqual(to_cents(19.99), 1999)

    def test_rejects_sub_cent_and_junk(self):
        for bad in ("1.005", "abc", float("nan"), float("inf"), True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                to_cents(bad)


class FormatCentsTests(unittest.TestCase):
    def test_format(self):
        self.assertEqual(format_cents(1234), "12.34")
        self.assertEqual(format_cents(-5), "-0.05")
        self.assertEqual(format_cents(123456789), "1,234,567.89")


if __name__ == "__main__":
    unittest.main()
