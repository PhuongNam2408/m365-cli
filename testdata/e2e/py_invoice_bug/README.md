# hoadon — tính hóa đơn tiền điện dịch vụ

Quy tắc tính hóa đơn (theo hợp đồng, bắt buộc):

1. Thành tiền mỗi dòng = đơn giá × số lượng (đơn giá là số nguyên đồng).
2. Tổng tiền hàng = tổng thành tiền các dòng.
3. Chiết khấu = tổng tiền hàng × % chiết khấu / 100, làm tròn XUỐNG đến đồng.
4. VAT 8% = (tổng tiền hàng − chiết khấu) × 8 / 100, làm tròn nửa lên đến đồng; tính MỘT lần trên tổng sau
   chiết khấu.
5. Tổng thanh toán = tổng tiền hàng − chiết khấu + VAT.

- `invoice.py`: `compute_invoice(lines, discount_pct)` (lines = danh sách `(đơn giá, số lượng)`), `load_invoice(path)`
  đọc hóa đơn JSON trong `data/`; chạy `python invoice.py data/<tệp>.json` để in kết quả.
- Kiểm thử: `python -m unittest discover -s tests -v`
