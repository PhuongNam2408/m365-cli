# Kết quả đánh giá với Copilot thật — 2026-12-06

Model: **Opus 5.5** (Microsoft 365 Copilot, tài khoản FPT). Mỗi task là một cuộc chat mới, code agent thật
(`copilot_cli`) thực thi công cụ, kết quả được chấm tự động bằng `copilot_cli/evals.py`.

## Chất lượng: 8/8 PASS, 0 lỗi định dạng

| Task | Nội dung | Kết quả | Lượt | Công cụ | Thời gian Copilot |
|---|---|---|---|---|---|
| fix_sum | Sửa lỗi off-by-one trong C | PASS | 3 | 4 | 27.6s |
| palindrome | Viết hàm Python + tự chạy unittest | PASS | 3 | 5 | 25.4s |
| rename | Đổi tên hàm trên 3 file C + build kiểm tra | PASS | 4 → **3** | 12 → 9 | 30.8s → **24.5s** |
| explain | Chỉ hỏi đáp, không được sửa file | PASS | 3 | 4 | 20.0s |
| crlf_tabs | Sửa file CRLF + tab (kiểu Keil) | PASS (giữ CRLF, tab) | 3 | 5 | 21.0s |
| new_module | Tạo file mới + chạy script kiểm tra | PASS | 2 | 2 | 14.9s |
| debug_test | Chạy test, đọc traceback, sửa 2 lỗi, không sửa test | PASS | 3 | 5 | 22.1s |
| big_file | Sửa đúng 1 dòng trong file 803 dòng | PASS | 3 | 4 | 17.6s |

"→" = sau cải tiến `search` (hiện thụt lề + `context`), chạy lại với Copilot thật.

## Tốc độ

| Chỉ số | Giá trị |
|---|---|
| Thời gian Copilot trả lời mỗi lượt | trung bình **7.5s** (4.9s – 12.2s), 24 lượt |
| Thời gian mỗi task | ~22s (2–4 lượt) |
| Dán tin nhắn vào ô chat | ~0.41s |
| Từ lúc gửi đến khi câu trả lời bắt đầu xuất hiện | ~0.25s |
| Lấy câu trả lời qua nút Copy | ~0.1s (thỉnh thoảng ~1s) |
| Độ trễ của tool sau khi Copilot viết xong (đo trên trang giả) | 0.49s (trước tối ưu: 2.29s) |
| Gửi tin nhắn 14.000 ký tự (trang giả) | 1.3s |
| Chọn model khi mở chat mới | ~1.7s |

Phần lớn thời gian là Copilot suy nghĩ; overhead của tool < 1s mỗi lượt.

## Những gì test đã phát hiện và sửa

- Khung chat Copilot gộp khoảng trắng → thụt lề gửi bằng `·` / `→`, đổi ngược khi ghi file.
- Code block trên trang chỉ vẽ phần đang nhìn thấy → lấy câu trả lời qua nút Copy (chặn clipboard).
- `execCommand` không xóa được ô nhập (Lexical) → chọn bằng Range rồi dán đè.
- Model tự về "Auto" mỗi lần mở chat mới → chọn lại model mỗi lần.
- Đo độ dài ngay sau khi dán bị sai (editor render bất đồng bộ) → chờ render.
- Phát hiện "đã viết xong" chậm 2.3s → 1 lần gọi vào trang mỗi chu kỳ + tín hiệu nút Copy xuất hiện.
- Ctrl+C không dừng được khi Copilot đang viết → kiểm tra cờ dừng ở đầu vòng lặp.
- `search` thiếu thụt lề/ngữ cảnh làm Copilot phải đọc lại file → thêm thụt lề + `context: N`.
