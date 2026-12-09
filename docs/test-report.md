# Báo cáo test — bản .exe cho Windows (09/12/2026)

Máy test: laptop Windows 11, Python 3.13 (.venv), Edge, Copilot M365 thật. Bản exe: `dist\m365-cli\m365-cli.exe` (PyInstaller, build từ commit c97b88a lúc 11:28). Gói mang đi: `testruns\m365-cli-exe.zip` (54 MB, giải nén ra thư mục `m365-cli\`).

## Unit test trên Windows
| Lần | Kết quả |
|---|---|
| 04:00 (trước đợt sửa) | 777 chạy, 35 fail + 8 error |
| 08:05 | 787 chạy, 2 fail (file cũ còn sót trên máy; script .sh cần bash) |
| 11:50 (bản cuối) | **791 chạy, OK** (13 skip: phần chỉ có ý nghĩa trên Linux/không có công cụ) |

## Test thật với Copilot, chạy bằng file exe
| Bộ | Kết quả |
|---|---|
| abnormal_e2e (ab01–ab06: hai/ba bản cùng profile, bị giết giữa câu trả lời, MEMORY.md UTF-16, session.json hỏng, kho bị xóa) | 6/6 PASS |
| session_e2e (ss01–ss29) | 28/29 lần đầu; ss14 FAIL → sửa → PASS |
| skills_e2e (7 case: sk01, sk04, sk07, sk11, sk12, sk15, sk20) | 7/7 PASS |
| Chạy lại sau sửa: ss02, ss03, ss04, ss14, ss21 | 5/5 PASS |

## Lỗi tìm thấy và đã sửa
- **ss14** (tắt ngang rồi `/resume`): khi model hết lượt tuần, đổi model ngay trong chat làm Copilot âm thầm mở cuộc chat mới, mất ngữ cảnh, trả lời sai. Sửa: chat đã có nội dung thì mở chat mới kèm bản tóm tắt (commit 4168328, bda4c48, c97b88a).
- Đợt sửa cuối của review toàn nhánh (722e6c9): Ctrl+C dừng được lệnh đang chạy và cả cây tiến trình con trên Windows; log không chứa lời Copilot; đường dẫn python có ngoặc kép qua cmd.exe; CRLF khi đọc file `@mention`/tài liệu; đóng file log/khóa khi xong.

## Ghi chú
- Quota tuần của Opus 5.5 và GPT-6.2 Sol trên tài khoản Copilot đã hết đến thứ Hai 14/12, nên các job chạy trên GPT-6/Auto; tool tự đổi model đúng.
- Lượt review riêng cho đợt sửa cuối được bỏ qua để tiết kiệm quota; bằng chứng thay thế là unit test trên Windows + test thật trên exe.
