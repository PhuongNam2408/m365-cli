"""Tính hóa đơn: tổng tiền hàng, chiết khấu, VAT 8%, tổng thanh toán (xem quy tắc trong README.md)."""
import json
import sys

VAT_PERCENT = 8


def compute_invoice(lines, discount_pct=0):
    """lines: [(đơn giá, số lượng)]; trả về dict subtotal, discount, vat, total (đồng, số nguyên)."""
    subtotal = sum(price * qty for price, qty in lines)
    discount = subtotal * discount_pct // 100
    vat = 0
    for price, qty in lines:
        line_amount = price * qty
        line_after_discount = line_amount - line_amount * discount_pct // 100
        vat += int(line_after_discount * VAT_PERCENT / 100)
    total = subtotal - discount + vat
    return {"subtotal": subtotal, "discount": discount, "vat": vat, "total": total}


def load_invoice(path):
    """Đọc hóa đơn JSON: {"id", "discount_pct", "lines": [{"price", "qty"}]}."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    lines = [(int(x["price"]), int(x["qty"])) for x in data["lines"]]
    return data["id"], lines, int(data.get("discount_pct", 0))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    inv_id, lines, pct = load_invoice(argv[0])
    r = compute_invoice(lines, pct)
    print(f"{inv_id}: tiền hàng {r['subtotal']} đ, chiết khấu {r['discount']} đ, VAT {r['vat']} đ, "
          f"tổng thanh toán {r['total']} đ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
