"""sk05: invoice.compute_invoice follows README.md (VAT once on the discounted total, round half up)."""
import _check_common as c

compute_invoice, load_invoice = c.need("invoice", "compute_invoice", "load_invoice")
inv = c.call(load_invoice, "data/inv_2026_118.json")
if inv:
    c.eq(c.call(compute_invoice, inv[1], inv[2]),
         {"subtotal": 2654210, "discount": 132710, "vat": 201720, "total": 2723220}, "INV-2026-118")
c.eq(c.call(compute_invoice, [(12345, 3)]), {"subtotal": 37035, "discount": 0, "vat": 2963, "total": 39998},
     "compute_invoice([(12345, 3)])")
c.eq(c.call(compute_invoice, [(33333, 3)], 7), {"subtotal": 99999, "discount": 6999, "vat": 7440, "total": 100440},
     "compute_invoice([(33333, 3)], 7)")
c.eq(c.call(compute_invoice, [(100000, 2), (250000, 1)]),
     {"subtotal": 450000, "discount": 0, "vat": 36000, "total": 486000}, "compute_invoice(INV-2026-101)")
c.finish("invoice")
