# m365-cli 1.0.0 — Release 1

Trợ lý lập trình chạy trong terminal (giống Claude Code), dùng **Microsoft 365 Copilot** qua Microsoft Edge — cho máy công ty chỉ được dùng Copilot.

## Cài đặt
1. Tải **`m365-cli-setup-1.0.0.exe`** ở phần Assets bên dưới và chạy.
2. Không cần quyền admin: chương trình được cài vào `%LOCALAPPDATA%\Programs\m365-cli`, thư mục đó được thêm vào `Path` của tài khoản, có lối tắt trong Start Menu và mục gỡ cài đặt trong *Settings → Apps*.
3. Mở một cửa sổ terminal **mới** (PowerShell hoặc cmd):
   ```
   m365-cli login        # lần đầu: đăng nhập Copilot trong cửa sổ Edge (bạn tự nhập mật khẩu/MFA)
   cd D:\du-an-cua-ban
   m365-cli              # bắt đầu làm việc
   ```

Cần có: Windows 10/11, Microsoft Edge, tài khoản Microsoft 365 có Copilot.

## Tính năng chính
- Hỏi đáp, đọc/sửa file, chạy lệnh (PowerShell) trong thư mục dự án; `/undo` hoàn tác sửa đổi.
- Đính kèm file bằng `@file`, tài liệu dự án bằng `--docs`.
- Phiên làm việc và bộ nhớ dự án (`/remember`, `/resume`, `--resume`, `/sessions`), tự tóm tắt khi chat dài.
- Skill (brainstorming, TDD, debugging, review…), danh sách việc (`/tasks`).
- Tự đổi model khi model hết lượt (mở chat mới kèm bản tóm tắt để không mất ngữ cảnh).
- An toàn: không bao giờ nhập mật khẩu/MFA; một Edge profile chỉ một m365-cli dùng mỗi lúc; Ctrl+C dừng lệnh đang chạy và mọi tiến trình con.
- Log chẩn đoán ở `%USERPROFILE%\.m365\logs` (không chứa nội dung trò chuyện); `m365-cli bugreport` tạo file zip để gửi khi gặp lỗi.

## Dữ liệu
Phiên, bộ nhớ, log và Edge profile nằm ở `%USERPROFILE%\.m365` và **được giữ lại** khi gỡ cài đặt.

## Đã kiểm tra
Trên Windows 11 với Copilot thật: 791 unit test; 42 kịch bản end-to-end chạy bằng bản exe (phiên làm việc, skill, các tình huống bất thường như hai cửa sổ cùng lúc, bị tắt ngang, file hỏng) — xem `docs/test-report.md`.
