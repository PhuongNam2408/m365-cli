"""sk21: tien_te.dinh_dang_vnd(so_tien) — round half up, '.' thousands separator, ' ₫' suffix."""
import _check_common as c

dinh_dang_vnd, = c.need("tien_te", "dinh_dang_vnd")
for value, want in ((1234567, "1.234.567 ₫"), (0, "0 ₫"), (-50000, "-50.000 ₫"), (999.5, "1.000 ₫"),
                    (1000.5, "1.001 ₫"), (2.5, "3 ₫"), (999, "999 ₫"), (1000, "1.000 ₫")):
    c.eq(c.call(dinh_dang_vnd, value), want, f"dinh_dang_vnd({value!r})")
c.finish("dinh_dang_vnd")
