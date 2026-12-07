import os
import unittest

from invoice import compute_invoice, load_invoice

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")


class TestInvoice(unittest.TestCase):
    def test_simple_invoice(self):
        r = compute_invoice([(100000, 2), (250000, 1)])
        self.assertEqual(r, {"subtotal": 450000, "discount": 0, "vat": 36000, "total": 486000})

    def test_discount_rounds_down(self):
        r = compute_invoice([(200000, 1)], discount_pct=10)
        self.assertEqual(r["discount"], 20000)
        self.assertEqual(r["total"], 194400)

    def test_load_invoice(self):
        inv_id, lines, pct = load_invoice(os.path.join(DATA, "inv_2026_101.json"))
        self.assertEqual(inv_id, "INV-2026-101")
        self.assertEqual(lines, [(100000, 2), (250000, 1)])
        self.assertEqual(pct, 0)


if __name__ == "__main__":
    unittest.main()
