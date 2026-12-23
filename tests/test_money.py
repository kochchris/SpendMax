import unittest
from decimal import Decimal

from spendmax.money import to_cents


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


if __name__ == "__main__":
    unittest.main()
