# m365-cli

> Đổi tên: trước đây là `copilot-cli`. Gói `copilot_cli` và `copilot.bat` còn lại như lớp chuyển tiếp sang `m365_cli` / `m365-cli.bat` và sẽ bỏ.

Agent dòng lệnh kiểu Claude Code (hỏi đáp, đọc code, sửa file, chạy lệnh), "bộ não" là
**Microsoft 365 Copilot** của tài khoản công ty (mặc định model **Opus 5.5**), điều khiển qua Microsoft Edge (Playwright).

> ⚠️ Công cụ tự động hóa giao diện web Copilot — không phải API chính thức. Hãy chắc rằng việc này
> phù hợp chính sách IT của công ty. Microsoft đổi giao diện thì có thể phải sửa `selectors.json`.

Kết quả đánh giá với Copilot thật: **8/8 task PASS**, trung bình 7.5s mỗi lượt Copilot — xem
[docs/eval-results.md](docs/eval-results.md).

## Cài đặt (Windows, một lần)

```bat
cd C:\đường\dẫn\M365_Github_Copilot_CLI_DIY
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
m365-cli.bat login
```

- Không cần `playwright install`: tool dùng Edge có sẵn trên máy (`"browser_channel": "msedge"`).
- `login` mở Edge để anh tự đăng nhập + MFA; profile lưu trong `.edge-profile\` (dùng lại cho các lần sau).

## Sử dụng

Mở terminal **trong thư mục repo** cần làm việc rồi gọi `m365-cli.bat` (thêm thư mục tool vào PATH cho tiện):

```text
D:\repos\cmcell> m365-cli.bat
m365-cli · D:\repos\cmcell · shell powershell
Sẵn sàng sau 6.2s · model: Opus 5.5

› Đổi tên hàm gprs_init thành cell_init trong toàn bộ project
● Liệt kê . 3 — 3 dòng
● Tìm \bgprs_init\b — 21 dòng
┌ Sửa gprs.c
-int gprs_init(int apn_id)
+int cell_init(int apn_id)
└ Đồng ý? [y]es / [n]o / [a]lways: a
● Sửa gprs.c (+1 -1)
...
● Chạy gcc -fsyntax-only gprs.c main.c → [exit code 0] (0.2s)

Đã đổi tên ở cả 4 chỗ, build kiểm tra không lỗi.
(24.5s · 3 lượt Copilot)
```

Trong lúc chờ, dòng trạng thái hiện model, giai đoạn (đang suy nghĩ / đang viết · số ký tự) và thời gian.

| Tham số | Ý nghĩa |
|---|---|
| `-C <thư mục>` | thư mục làm việc (mặc định: thư mục hiện tại) |
| `-p "yêu cầu"` | chạy một yêu cầu rồi thoát |
| `-m "Opus 5.5"` | chọn model (Auto, Quick response, Think deeper, Sonnet 5.5, Opus 5.5, GPT-6, GPT-6.2 Sol…) |
| `--headless` / `--show` | ẩn / hiện cửa sổ Edge |
| `--shell cmd` | đổi shell chạy lệnh (mặc định PowerShell) |
| `--docs <thư mục>` | đính kèm bộ tài liệu (HTML/MD/RST/TXT/PDF/DOCX) để Copilot tra cứu; lặp lại được |
| `--yes` | tự đồng ý mọi thay đổi (không khuyến khích) |

Lệnh trong phiên:

| Lệnh | |
|---|---|
| `/model [tên]` | xem / đổi model ngay trong phiên |
| `/new` | cuộc chat mới (Copilot quên ngữ cảnh cũ) |
| `/undo` | hoàn tác thay đổi file gần nhất (gọi nhiều lần để lùi tiếp; file mới tạo sẽ bị xóa) |
| `/docs`, `/docs add <thư mục>` | xem các bộ tài liệu / đính kèm thêm bộ mới giữa phiên (in tiến độ, số file, chunk, file bỏ qua, thời gian) |
| `/stats` | thời gian, số lượt, lỗi định dạng của từng yêu cầu |
| `/yes` | tự đồng ý từ giờ |
| `/help`, `/exit` | |

- Kết thúc dòng bằng `\` để nhập nhiều dòng.
- **Ctrl+C** khi Copilot đang trả lời: bấm nút Stop của Copilot và quay về dấu nhắc (Ctrl+C lần 2 trong 2 giây: thoát hẳn).
- Trước mỗi lần **sửa/ghi file** (hiện diff) hoặc **chạy lệnh**, tool hỏi `y / n / a`
  (`a` = đồng ý luôn loại này trong phiên; `n` cho phép nhập chỉ dẫn gửi lại Copilot).
  Đọc / liệt kê / tìm kiếm thì không hỏi. Mọi đường dẫn ngoài thư mục làm việc đều bị chặn.

## m365-cli.exe (không cần cài Python)

Đóng gói một lần trên máy có Python (cần `py` launcher):

```bat
packaging\build_exe.bat
```

Script cài PyInstaller rồi build, kết quả là thư mục `dist\m365-cli\` với `dist\m365-cli\m365-cli.exe` (mã thoát = mã của PyInstaller).
Copy cả thư mục `dist\m365-cli\` sang máy khác, thêm vào PATH rồi chạy **trong thư mục dự án**:

```bat
D:\repos\cmcell> copilot
```

- Đây chính là phiên tương tác (REPL) ở trên: mỗi thư mục dự án có `copilot_memory\` (bộ nhớ `MEMORY.md`, các phiên, plan, việc cần làm, skill riêng của dự án).
- Lệnh trong phiên: `/help`, `/sessions`, `/resume`, `/new`, `/compact`, `/undo`, `/model`, `/docs`, `/tasks`, `/plan`, `/remember`, `/memory`, `/forget`, `/cd`, `/yes`, `/stats`, `/exit`.
- **Skill:** `/skills` liệt kê các skill (của dự án, của người dùng, và 11 skill đi kèm); `/<tên skill> [yêu cầu]` chạy yêu cầu theo skill đó.
- Cấu hình dùng chung cho mọi dự án nằm ở `~/.m365` (Windows: `%USERPROFILE%\.m365`, hoặc thư mục trong biến môi trường `M365_HOME`): `config.json`, `edge-profile\` lưu đăng nhập, `skills\`. Nếu có `config.json` cạnh `m365-cli.exe` thì file đó được ưu tiên; mẫu: `config.example.json`. Cấu hình riêng của dự án: `copilot_memory\config.json`.
- Lần đầu: `copilot login` để đăng nhập Edge (một lần; dùng lại cho các lần sau).

### Job tự động (daemon)

`python -m m365_cli daemon` chạy các job trong `testruns\queue\*.json`. Ngoài job agent (mặc định), có hai loại qua khóa `kind`:

| `kind` | Việc làm |
|---|---|
| `build_exe` | chạy `packaging\build_exe.bat` (lệnh cố định, tối đa 30 phút); `result.json`: `rc`, `secs`, `exe_path`, `log_tail` |
| `session` | chạy chương trình (`exe`, để trống = `python -m m365_cli`) trên bản sao `workspace`, đưa `inputs` vào stdin (tự thêm `/exit`), với `M365_CLI_UNATTENDED=1`: chỉ lệnh qua bộ lọc của runner mới được tự chạy. Dùng cùng cấu hình và profile Edge đã đăng nhập của daemon. Nhiều lượt chạy liên tiếp trên cùng một bản sao: `runs: [{args, inputs, timeout_min, kill_after_sec, before_run}]` |

## Tài liệu (`--docs`)

```text
m365-cli.bat --docs D:\docs\tis_doc
› Tùy chọn remove-volatile làm gì?
● Tra tài liệu remove-volatile option — 5 kết quả
● Đọc tài liệu 0:1087 — ...
```

Thư mục được lập chỉ mục BM25 cục bộ (lần đầu vài giây, lần sau nạp từ cache `.m365-cli-cache`). Copilot có thêm hai công cụ:
`doc_search` (từ khóa, `k` ≤ 10, `path` tùy chọn; tối đa 2 kết quả mỗi file) và `doc_read` (`id`, `neighbors` ≤ 3),
rồi trả lời kèm `(nguồn: file # mục)`. Đính kèm giữa phiên bằng `/docs add`: hướng dẫn được thêm vào tin nhắn kế tiếp.
Có thể đặt sẵn trong `config.json`: `"docs": ["D:\\docs\\tis_doc"]`. `read_file` cũng đọc được .html/.pdf/.docx (trả văn bản đã trích).

## Cách hoạt động

1. Tin nhắn đầu tiên dạy Copilot giao thức `[[TOOL tên]] ... [[END]]` (`m365_cli/protocol.py`).
   Công cụ: `list_dir`, `read_file`, `search` (regex, có `context`), `write_file`, `edit_file`, `run_command`.
2. Tool dán tin nhắn vào ô chat (sự kiện paste), bấm Gửi, chờ đến khi nút "Stop generating" biến mất
   và nút Copy của câu trả lời xuất hiện.
3. Lấy văn bản gốc của câu trả lời qua nút Copy (chặn `navigator.clipboard`, không đụng clipboard thật)
   — vì code block trên trang chỉ vẽ phần đang hiển thị.
4. Tách các khối công cụ, thực thi, gửi `[[RESULT ...]]` lại; lặp đến khi Copilot trả lời không kèm công cụ.

**Thụt lề:** khung chat Copilot gộp khoảng trắng, nên thụt lề đầu dòng được gửi bằng `·` (1 dấu cách)
và `→` (1 tab); Copilot viết lại bằng đúng ký hiệu đó và tool đổi ngược khi ghi file. Nếu Copilot quên,
tool so khớp bỏ qua thụt lề và tự thụt lề lại (diff vẫn hiện để duyệt). Tool giữ nguyên CRLF/LF, BOM và
mã hóa (UTF-8, Shift-JIS/cp932, cp1258…) của file gốc.

## Cấu hình (`config.json`)

| Khóa | Mặc định | |
|---|---|---|
| `model` | `Opus 5.5` | để trống = giữ model mặc định của Copilot (Auto) |
| `copilot_url` | `https://m365.cloud.microsoft/chat` | tự chuyển sang copilot.cloud.microsoft |
| `browser_channel` | `msedge` | `chrome` nếu muốn dùng Chrome |
| `headless` | `false` | |
| `window` | `normal` | `minimized` / `offscreen` để cửa sổ Edge không chiếm màn hình |
| `shell` | `powershell` | `powershell` / `cmd` / `bash` |
| `max_steps` | 25 | số vòng công cụ tối đa mỗi yêu cầu |
| `max_message_chars` | 15000 | tin nhắn dài hơn bị cắt |
| `max_tool_output_chars` | 12000 | output mỗi công cụ bị cắt |
| `reply_timeout_sec` | 300 | |
| `docs` | `[]` | danh sách thư mục tài liệu tự đính kèm khi khởi động |

## Test

```bat
.venv\Scripts\python -m unittest discover tests          :: 74 test
m365-cli.bat eval                                         :: 8 task với Copilot thật (~3 phút)
m365-cli.bat eval rename debug_test -m "Sonnet 5.5"       :: chọn task / model
```

- `tests/test_core.py`, `tests/test_more.py`: giao thức (kể cả câu trả lời thật của Copilot), công cụ, agent, undo, giao diện.
- `tests/test_edge_mock.py`: backend Edge chạy trên **trang Copilot giả** (`tests/mock_copilot/`) mô phỏng đúng DOM thật:
  chọn model trong menu con, dán, chờ trả lời, code block 500 dòng, Ctrl+C, hết thời gian, đo tốc độ.
- `tests/test_evals.py`: đảm bảo bộ chấm eval đúng (trượt với code gốc, qua với lời giải đúng, bắt lời giải sai).
- `m365-cli.bat eval`: chạy 8 task thật, in bảng PASS/FAIL + thời gian, lưu `evals_results\*.json`.

## Khi có lỗi

- *"Không tìm thấy ô nhập"*: giao diện đổi hoặc giao diện tiếng Việt → mở Edge (F12) và sửa `selectors.json`.
- *"Không chọn được model"*: thông báo kèm danh sách model có sẵn; dùng đúng tên đó (`/model GPT-6`).
- *"Phiên đăng nhập đã hết hạn"*: chạy lại `m365-cli.bat login`.
- *"Không mở được trình duyệt"*: đóng cửa sổ Edge mà tool đã mở trước đó (một profile chỉ mở được một lần).
- Copilot không theo định dạng: tool tự nhắc lại tối đa 2 lần; nếu vẫn lỗi, gõ `/new`.

## Vì sao không dùng GitHub Copilot CLI?

GitHub Copilot CLI có đăng nhập Entra bằng license M365 Copilot (preview 11/2026), nhưng tenant FPT chặn app này
bằng Conditional Access (lỗi AADSTS **53003**, app id `5ecc71bb-0fa6-4d6b-a31b-de12184c4b1a`). Nếu IT mở, đó là
lựa chọn chính chủ, ổn định hơn tool này.
