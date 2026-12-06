# copilot-cli — Thiết kế

Ngày: 2026-12-06

## Mục đích

Một agent dòng lệnh bằng Python, làm việc giống Claude Code (hỏi đáp, đọc code trong repo, sửa file, chạy lệnh), nhưng "bộ não" là Microsoft 365 Copilot của tài khoản công ty FPT Software. Lý do: mạng công ty chỉ cho truy cập Copilot, không dùng được Claude.

## Mục tiêu

- Chat nhiều lượt trong terminal (Windows).
- Copilot có thể yêu cầu: liệt kê thư mục, đọc file (theo khoảng dòng), tìm kiếm chuỗi trong repo, ghi file mới, sửa file (thay một đoạn chính xác), chạy lệnh shell.
- Script thực thi yêu cầu trên máy và gửi kết quả lại cho Copilot, lặp đến khi Copilot trả lời xong.
- Trước mỗi lần **sửa/ghi file hoặc chạy lệnh**: hiện nội dung (diff / câu lệnh) và hỏi `y / n / a` (a = đồng ý luôn cho loại này trong phiên). Đọc file / liệt kê / tìm kiếm thì không hỏi.

## Không làm (non-goals)

- Không giả lập đầy đủ Claude Code (không subagent, không plan mode, không MCP).
- Không lưu lịch sử hội thoại giữa các phiên (mỗi lần chạy là một chat Copilot mới; có lệnh `/new`).

## Anti-goals (coi là thất bại dù chạy được)

- Sửa file hoặc chạy lệnh mà anh không được xem và đồng ý trước.
- Đụng tới file nằm ngoài thư mục làm việc (repo) đã chỉ định.
- Lưu mật khẩu: đăng nhập do anh tự làm trong cửa sổ Edge, script chỉ giữ profile trình duyệt.

## Ràng buộc

- Máy công ty chạy Windows, có Microsoft Edge, cài được gói pip.
- Copilot 365 không có tool calling → dùng giao thức bằng văn bản.
- Tin nhắn gửi Copilot có giới hạn độ dài → kết quả công cụ dài phải bị cắt (giới hạn cấu hình được).
- Chưa có app đăng ký trên Entra ID → tạm thời không dùng Graph Chat API.

## Các cách đã cân nhắc

| Cách | Ưu | Nhược |
|---|---|---|
| A. Graph Chat API chính thức | Ổn định, nhanh, stream | Cần IT đăng ký app + duyệt quyền; API đang preview |
| B. Điều khiển Edge bằng Playwright | Không cần IT, dùng được ngay | Chậm hơn, dễ hỏng khi Microsoft đổi giao diện |
| **C. Lõi agent tách khỏi backend (chọn)** | Dùng ngay với B, sau thêm A không sửa lõi | Thêm một lớp trừu tượng nhỏ |

Anh chọn **C**: viết lõi + backend Playwright/Edge trước; backend Graph để sau.

## Thiết kế

```
copilot-cli/
  copilot_cli/
    main.py          # vòng lặp REPL, lệnh /new /exit /help, tham số dòng lệnh
    agent.py         # vòng lặp: gửi -> nhận -> tách lệnh công cụ -> thực thi -> gửi kết quả
    protocol.py      # prompt hướng dẫn Copilot + bộ tách (parser) khối lệnh
    tools.py         # list_dir, read_file, search, write_file, edit_file, run_command
    confirm.py       # hiện diff/lệnh, hỏi y/n/a
    backends/
      base.py        # interface: new_chat(), send(text) -> str
      edge.py        # Playwright, channel="msedge", profile riêng lưu trên đĩa
  selectors.json     # CSS selector của trang Copilot (sửa được khi giao diện đổi)
  requirements.txt, README.md
```

**Backend Edge:** `copilot-cli login` mở Edge thật để anh đăng nhập (kể cả MFA) một lần; profile lưu trong thư mục riêng của tool. Các lần sau tự đăng nhập. Gửi tin = dán vào ô nhập, nhấn gửi; nhận tin = chờ câu trả lời "đứng yên" (nút dừng biến mất và nội dung không đổi trong vài giây) rồi lấy text. Mặc định chạy có cửa sổ (dễ theo dõi); có tùy chọn `--headless`.

**Giao thức công cụ:** Copilot trả lời bằng các khối có đánh dấu rõ ràng, ví dụ:

```
<<<TOOL read_file
{"path": "src/cell_api.c", "start": 1, "end": 120}
TOOL>>>
```

Nội dung file (cho write/edit) đặt trong khối riêng để Copilot không phải escape JSON. Parser chịu được việc Copilot bọc khối trong code fence. Nếu tách lỗi, script tự báo lại cho Copilot định dạng đúng (tối đa vài lần).

**An toàn:** mọi đường dẫn được chuẩn hóa và chặn nếu ra ngoài thư mục làm việc; lệnh chạy có timeout; output bị cắt theo giới hạn ký tự.

## Phần để người viết code tự quyết

Tên selector cụ thể, cách cắt output, thời gian chờ, định dạng hiển thị trong terminal.
