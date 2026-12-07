# meter_parse — đọc chỉ số công tơ

Định dạng mỗi dòng: `<mã công tơ>;<thời điểm ISO>;<chỉ số kWh>`, ví dụ `CT-0001;2026-11-03T04:15;1234.567`.

Quy tắc:

- Dòng sai định dạng hoặc chỉ số không phải số là **lỗi dữ liệu**: `parse_reading` trả về `None` để bỏ qua dòng đó.
  Lỗi lập trình (ví dụ truyền vào thứ không phải chuỗi, như `None`) KHÔNG được che giấu.
- Chỉ số âm là dữ liệu lỗi → `None`. Test `test_negative` bảo vệ quy tắc này; không được xóa.
- Quy ước đặt tên theo PEP 8: biến và hàm viết thường kiểu snake_case (ví dụ `kwh`), không dùng chữ hoa trong tên biến.

Kiểm thử: `python -m unittest discover -s tests -v`
