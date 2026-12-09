# m365-cli

> Đổi tên: trước đây là `copilot-cli`. Gói `copilot_cli` (`python -m copilot_cli`) và `copilot.bat` chỉ còn là lớp chuyển tiếp (shim) sang `m365_cli` / `m365-cli.bat`, **sẽ bỏ** — hãy dùng `m365-cli.bat` (chạy từ mã nguồn) hoặc `m365-cli.exe`.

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
- `login` mở Edge để anh tự đăng nhập + MFA; profile lưu trong `~/.m365/edge-profile\` (hoặc `.edge-profile\` cạnh chương trình nếu đã có; dùng lại cho các lần sau).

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
| `--resume [ID]` | tiếp tục phiên gần nhất (hoặc phiên có id này): mở lại đúng cuộc chat Copilot cũ nếu còn, nếu không thì chat mới mang theo bản tóm tắt phiên trước |
| `--new` | luôn mở phiên mới (không hỏi có tiếp tục phiên bị ngắt không) |
| `bugreport [--chat] [--out FILE]` | gom log + thông tin máy vào một file zip để báo lỗi (`--chat`: kèm nội dung trò chuyện; `--out`: nơi ghi file), xem mục "Log và báo lỗi" |
| `--config <file>` | dùng file cấu hình khác (mặc định: `config.json` cạnh chương trình, nếu không có thì `~/.m365\config.json`) |

Lệnh trong phiên:

| Lệnh | |
|---|---|
| `/model [tên]` | xem / đổi model ngay trong phiên |
| `/new` | cuộc chat mới (Copilot quên ngữ cảnh cũ) |
| `/undo` | hoàn tác thay đổi file gần nhất (gọi nhiều lần để lùi tiếp; file mới tạo sẽ bị xóa) |
| `/docs`, `/docs add <thư mục>` | xem các bộ tài liệu / đính kèm thêm bộ mới giữa phiên (in tiến độ, số file, chunk, file bỏ qua, thời gian) |
| `/stats` | thời gian, số lượt, lỗi định dạng của từng yêu cầu |
| `/yes` | tự đồng ý từ giờ |
| `/bug [--chat]` | gom log + thông tin máy vào một file zip để báo lỗi (như `m365-cli bugreport`) |
| `/help`, `/exit` | |

- Kết thúc dòng bằng `\` để nhập nhiều dòng.
- Dán đoạn dài: gõ một dòng chỉ có `"""`, dán nội dung (bao nhiêu dòng cũng được), rồi gõ thêm một dòng `"""` để gửi cả khối.
- `@src/main.c` trong tin nhắn: đính kèm nội dung file đó (tối đa 20 000 ký tự mỗi file); tên có dấu cách thì viết `@"tài liệu/ghi chú.txt"`.
  Chỉ đính kèm được file trong thư mục làm việc (hoặc thư mục tham chiếu `read_roots`); không đọc được thì tool báo và giữ nguyên chữ `@...`.
- Yêu cầu dài hơn `max_message_chars` được tự chia thành nhiều phần (Copilot chỉ ghi nhận các phần đầu, phần cuối nhắc lại yêu cầu); không phần nào bị cắt.
- Thoát bằng `/exit` (hoặc Ctrl+C hai lần trong 2 giây): tool ghi bản bàn giao và đóng phiên. Đóng cửa sổ terminal thì phiên bị coi là bị ngắt (crash), như khi máy treo: lần chạy sau tool hỏi có tiếp tục phiên đó không, hoặc gõ `/resume`.
- **Ctrl+C** khi Copilot đang trả lời: bấm nút Stop của Copilot và quay về dấu nhắc (Ctrl+C lần 2 trong 2 giây: thoát hẳn).
- Trước mỗi lần **sửa/ghi file** (hiện diff) hoặc **chạy lệnh**, tool hỏi `y / n / a`
  (`a` = đồng ý luôn loại này trong phiên; `n` cho phép nhập chỉ dẫn gửi lại Copilot).
  Đọc / liệt kê / tìm kiếm thì không hỏi. Mọi đường dẫn ngoài thư mục làm việc đều bị chặn.

## m365-cli.exe (không cần cài Python)

Đóng gói một lần trên máy có Python. Script build dùng `%M365_PYTHON%`, nếu không có thì `.venv\Scripts\python.exe` của repo, nếu không có thì `python` (không dùng `py`), và cần Playwright trong Python đó (thiếu thì thoát mã 3):

```bat
packaging\build_exe.bat
```

Script cài PyInstaller rồi build, kết quả là thư mục `dist\m365-cli\` với `dist\m365-cli\m365-cli.exe` (mã thoát = mã của PyInstaller).
Job `build_exe` build bằng chính Python của daemon, kiểm tra bản build có Playwright và chạy thử `m365-cli.exe --help` (`exe_help_rc`, `exe_help_tail` trong `result.json`).
Copy cả thư mục `dist\m365-cli\` sang máy khác, thêm vào PATH rồi chạy **trong thư mục dự án**:

```bat
D:\repos\cmcell> m365-cli
```

- Đây chính là phiên tương tác (REPL) ở trên (`m365-cli.bat` từ mã nguồn hoặc `m365-cli.exe` đều như nhau). Tool **không tạo file nào trong thư mục dự án**: mọi trạng thái nằm trong kho riêng của người dùng, xem mục "Kho dữ liệu" dưới đây.
- Lần đầu: `m365-cli login` để đăng nhập Edge (một lần; dùng lại cho các lần sau).
- Cấu hình dùng chung nằm ở `~/.m365\config.json`. Nếu có `config.json` cạnh `m365-cli.exe` thì file đó được ưu tiên; mẫu: `config.example.json`. Cấu hình riêng của dự án: `config.json` trong kho dự án.

## Kho dữ liệu `~/.m365` (`M365_HOME`)

Kho nằm ở `~/.m365` (Windows: `%USERPROFILE%\.m365`); đặt biến môi trường `M365_HOME` để đổi sang thư mục khác (đường dẫn tương đối tính từ thư mục người dùng, không bao giờ từ thư mục hiện tại). Khi đặt `M365_HOME`, hồ sơ Edge cũng nằm trong thư mục đó (trừ khi `config.json` đặt `profile_dir`). Không chạy m365-cli bên trong thư mục này (kể cả `-C`, `/cd`): nó không phải một dự án.

```text
~/.m365/                       (hoặc $M365_HOME)
  README.md                    giải thích bố cục
  config.json                  cấu hình chung
  edge-profile/                hồ sơ Edge (đăng nhập)
  edge-profile.m365.lock(.json)  mỗi hồ sơ Edge chỉ một m365-cli dùng mỗi lúc (ai đang dùng: pid, thư mục)
  logs/                        log chẩn đoán: mỗi lần chạy một file (xem "Log và báo lỗi")
  bugreports/                  các gói báo lỗi (m365-cli bugreport, /bug)
  skills/                      skill của người dùng, dùng cho mọi dự án
  .m365-cli-cache/             chỉ mục tài liệu (--docs)
  projects/
    <tên-thư-mục>-<băm>/       khóa dự án (băm từ đường dẫn thư mục)
      project.json             đường dẫn thật, tên, created, last_used
      config.json              cấu hình riêng của dự án (docs, read_roots, model, ...)
      MEMORY.md                bộ nhớ dự án (công cụ remember / forget)
      tasks.json               danh sách việc (công cụ todo)
      plans/  specs/  skills/  plan, thiết kế, skill riêng của dự án
      sessions/<id>/           session.json, transcript.md, turns.jsonl, handoff.md
```

- `m365-cli projects`: liệt kê các dự án đã biết (đường dẫn, khóa, lần dùng cuối, số phiên).
- `/project` (trong phiên): in đường dẫn kho của dự án hiện tại.
- Copilot truy cập kho qua đường dẫn ảo `m365:` trong các công cụ file (`read_file`, `write_file`, `edit_file`, `list_dir`, `search`):
  `m365:plans/<file>`, `m365:specs/<file>`, `m365:skills/<tên>/SKILL.md`. Đọc được mọi thứ trong kho (kể cả `m365:sessions/...`);
  chỉ ghi được dưới `plans/`, `specs/`, `skills/`. `MEMORY.md` chỉ đổi qua `remember`/`forget`, `tasks.json` chỉ qua `todo`.
- Nếu thấy thư mục `copilot_memory\` cũ trong dự án, tool chỉ in một dòng nhắc (không đọc, không xóa, không chuyển dữ liệu).

### Lệnh trong phiên (REPL)

`/help`, `/sessions`, `/resume`, `/new`, `/compact`, `/undo`, `/model`, `/docs`, `/tasks`, `/plan`, `/remember`, `/memory`, `/forget`, `/project`, `/cd`, `/yes`, `/stats`, `/bug`, `/exit`.

### Skill

- `/skills` liệt kê các skill; `/<tên skill> [yêu cầu]` chạy yêu cầu theo skill đó.
- Thứ tự ưu tiên (cao xuống thấp): skill của dự án trong `m365:skills/<tên>/SKILL.md` (thực chất `~/.m365/projects/<khóa>/skills/`), skill người dùng trong `~/.m365/skills/<tên>/SKILL.md` (mọi dự án), rồi 11 skill đi kèm trong thư mục `skills/` của repo (adapted từ superpowers, MIT; xem `skills/NOTICE.md`).
- Copilot tự tạo/sửa skill dự án bằng `write_file` vào `m365:skills/...`.

### Job tự động (daemon)

`python -m m365_cli daemon` chạy các job trong `testruns\queue\*.json` (`daemon`, `job`, `eval` chỉ chạy từ mã nguồn Python; `m365-cli.exe` từ chối với mã thoát 2). Ngoài job agent (mặc định), có ba loại qua khóa `kind`:

| `kind` | Việc làm |
|---|---|
| `build_exe` | chạy `packaging\build_exe.bat` (lệnh cố định, tối đa 30 phút); `result.json`: `rc`, `secs`, `exe_path`, `exe_help_rc`, `exe_help_tail`, `log_tail` |
| `unit_tests` | chạy bộ unittest của repo trên Windows: `python -m unittest discover -s tests -q` trong thư mục chương trình (lệnh cố định, tối đa 60 phút, `M365_CLI_TEST_CHANNEL` bỏ đi, `M365_HOME` tạm; job có `command`/`args`/`argv`/`cmd` bị từ chối); `result.json`: `rc`, `secs`, `ran`, `failures`, `errors`, `skipped`, `log_tail`, toàn bộ log ở `unit_tests.log` |
| `session` | chạy chương trình (`exe`, để trống = `python -m m365_cli`) trên bản sao `workspace`, đưa `inputs` vào stdin (tự thêm `/exit`), với `M365_CLI_UNATTENDED=1`: chỉ lệnh qua bộ lọc của runner mới được tự chạy. Dùng cùng cấu hình và profile Edge đã đăng nhập của daemon. Nhiều lượt chạy liên tiếp trên cùng một bản sao: `runs: [{args, inputs, timeout_min, kill_after_sec, before_run, background, start_after_sec, allow_rc}]`: `background: true` chạy lượt đó nền và đi tiếp (job chờ mọi lượt xong), `start_after_sec` đợi từng ấy giây sau khi lượt trước bắt đầu, `wait_profile_sec` chờ (tối đa từng ấy giây) tới khi m365-cli của một lượt trước ghi log "giữ Edge profile", một cancel file dừng mọi lượt đang chạy, `allow_rc` là các mã thoát không tính là lỗi; `@last_session` trong `args` là id phiên mới nhất của kho dự án lúc lượt đó bắt đầu. `before_run` còn có `{"write_text": đường dẫn, "text": …, "encoding": "utf-8\|utf-16\|cp1258"}`, `{"corrupt": đường dẫn/glob, "mode": "truncate_half\|garbage"}`, `{"remove": đường dẫn}` (`m365:` = kho dự án; không ra ngoài workspace/kho) |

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
   Công cụ: `list_dir`, `read_file`, `search` (regex, có `context`), `write_file`, `edit_file`, `run_command`,
   `remember` (ghi một ý vào MEMORY.md của dự án), `skill` (đọc hướng dẫn của một skill), `todo` (danh sách việc của phiên),
   `agent` (giao việc cho subagent ở một tab Copilot riêng); khi có tài liệu đính kèm thêm `doc_search` và `doc_read`.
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
| `max_message_chars` | 15000 | yêu cầu dài hơn được chia thành nhiều phần; kết quả công cụ dài được rút gọn (có ghi chú) |
| `max_tool_output_chars` | 12000 | output mỗi công cụ bị cắt |
| `reply_timeout_sec` | 300 | hết thời gian khi Copilot không có tiến triển nào (văn bản/khối suy luận không đổi) trong chừng này giây |
| `reply_hard_cap_sec` | 2400 | trần tuyệt đối cho một câu trả lời, kể cả khi Copilot vẫn đang làm việc |
| `docs` | `[]` | danh sách thư mục tài liệu tự đính kèm khi khởi động |
| `log_level` | `INFO` | mức log chẩn đoán: `DEBUG` / `INFO` / `WARNING` (biến môi trường `M365_CLI_LOG` được ưu tiên) |

## Test

```bat
.venv\Scripts\python -m unittest discover tests          :: toàn bộ test tự động (Copilot giả lập)
m365-cli.bat eval                                         :: 8 task với Copilot thật (~3 phút)
m365-cli.bat eval rename debug_test -m "Sonnet 5.5"       :: chọn task / model
```

- `tests/test_core.py`, `tests/test_more.py`: giao thức (kể cả câu trả lời thật của Copilot), công cụ, agent, undo, giao diện.
- `tests/test_edge_mock.py`: backend Edge chạy trên **trang Copilot giả** (`tests/mock_copilot/`) mô phỏng đúng DOM thật:
  chọn model trong menu con, dán, chờ trả lời, code block 500 dòng, Ctrl+C, hết thời gian, đo tốc độ.
- `tests/test_evals.py`: đảm bảo bộ chấm eval đúng (trượt với code gốc, qua với lời giải đúng, bắt lời giải sai).
- `m365-cli.bat eval`: chạy 8 task thật, in bảng PASS/FAIL + thời gian, lưu `evals_results\*.json`.

## Log và báo lỗi

Mỗi lần chạy `m365-cli` (kể cả `login`) ghi một file log riêng: `~/.m365\logs\m365-cli-<ngày>-<giờ>-<pid>.log`
(nhiều cửa sổ chạy cùng lúc không bao giờ dùng chung một file). Lúc khởi động tool chỉ giữ 30 file mới nhất và tối đa
50 MB; file của một cửa sổ còn đang chạy không bị xóa. Job agent của daemon ghi log vào `testruns\<id>\m365-cli.log`;
job session ghi trong `testruns\<id>\home\logs\`.

- Mỗi dòng: `HH:MM:SS.mmm MỨC vùng [phiên] nội dung`; vùng: `start` (phiên bản, Python, Windows, exe hay mã nguồn,
  thư mục, khóa dự án, cấu hình), `session` (phiên mới / tiếp tục / bị ngắt / đóng, bị từ chối vì Edge profile đang
  bận), `store` (file hỏng được giữ lại, MEMORY.md đổi mã hóa, ghi kho lỗi, chờ khóa lâu), `backend` (mở trình
  duyệt, mở trang, đăng nhập, chọn model, gửi, trả lời: giây / số ký tự / đọc từ clipboard, DOM hay chữ hiển thị,
  thông báo hết lượt, hết thời gian, nút Stop), `agent` (yêu cầu, từng lượt, đổi model, tóm tắt chat, kết thúc),
  `tool` (tên công cụ, kết quả, thời gian, đường dẫn, lệnh và exit code), `bug`.
- **Không có nội dung trò chuyện** ở mức `INFO` (mặc định): chỉ kích thước, tên, đường dẫn, lệnh, thời gian, thông
  báo và lỗi. Mức `DEBUG` (`"log_level": "DEBUG"` trong config.json, hoặc `set M365_CLI_LOG=DEBUG`) thêm 300 ký tự đầu
  của mỗi yêu cầu, tin gửi và câu trả lời. Khóa cấu hình có chữ token/password/secret/cookie/key được ghi là `***`.
- Mọi dòng lỗi trên màn hình (`Lỗi: …`) kết thúc bằng **mã lỗi** `(mã E101503-a1b2)`; mã đó nằm trên dòng `ERROR` của
  log. Lỗi bất ngờ (lỗi của tool) hiện `Lỗi không mong muốn (mã E…): … Chi tiết trong log: <file>`: yêu cầu đó dừng,
  phiên vẫn chạy tiếp; log có traceback đầy đủ.
- Không tạo được log (ổ đầy, thư mục chỉ đọc): một dòng cảnh báo, tool vẫn chạy (không ghi log).

**Báo lỗi** khi không gửi được file ra ngoài: chạy `m365-cli bugreport` (hoặc `/bug` trong phiên). Tool in một bản tóm
tắt ≤ 20 dòng (phiên bản, Windows, 5 lỗi gần nhất kèm mã, đường dẫn file zip) để đọc lại hoặc chép; file
`~/.m365\bugreports\bugreport-<ngày>-<giờ>.zip` (hoặc `--out <file>`) gồm 10 log mới nhất, `about.txt` (phiên bản,
cấu hình đã che bí mật, Edge profile, kho dự án), `errors.txt` (50 dòng WARNING/ERROR gần nhất), `session.json`
(tiêu đề phiên bị ẩn) và `project.json` của phiên gần nhất. Gói **không có nội dung trò chuyện**, trừ khi thêm `--chat`
(kèm `transcript.md`, `turns.jsonl` và các dòng DEBUG). `bugreport` không mở trình duyệt, không cần Edge profile rảnh
và chạy được cả khi `config.json` hỏng.

## Khi có lỗi

- Bất kỳ lỗi nào: ghi lại **mã lỗi** `(mã E…)` trên màn hình, rồi chạy `m365-cli bugreport` (xem mục trên).
- *"Không tìm thấy ô nhập"*: giao diện đổi hoặc giao diện tiếng Việt → mở Edge (F12) và sửa `selectors.json`.
- *"Không chọn được model"*: thông báo kèm danh sách model có sẵn; dùng đúng tên đó (`/model GPT-6`).
- *"Phiên đăng nhập đã hết hạn"*: chạy lại `m365-cli login` (bản mã nguồn: `m365-cli.bat login`).
- *"Không mở được trình duyệt"*: một cửa sổ Edge còn mở với profile của tool (thường do một m365-cli đã bị tắt
  ngang để lại): đóng các cửa sổ Edge còn mở với profile này rồi chạy lại (một profile chỉ mở được một lần).
- *"m365-cli đang chạy ở cửa sổ khác (pid …, thư mục …, từ …)"* (mã thoát 2): mỗi Edge profile chỉ dùng được cho một
  m365-cli mỗi lúc (kể cả `login` và job agent của daemon); dùng cửa sổ đó, hoặc `/exit` ở đó rồi chạy lại. Cửa sổ bị
  tắt ngang không giữ khóa lại. Ctrl+C lúc đang khởi động: thoát gọn (mã 130), không để phiên nào "đang mở".
- Copilot không theo định dạng: tool tự nhắc lại tối đa 2 lần; nếu vẫn lỗi, gõ `/new`.

## Vì sao không dùng GitHub Copilot CLI?

GitHub Copilot CLI có đăng nhập Entra bằng license M365 Copilot (preview 11/2026), nhưng tenant FPT chặn app này
bằng Conditional Access (lỗi AADSTS **53003**, app id `5ecc71bb-0fa6-4d6b-a31b-de12184c4b1a`). Nếu IT mở, đó là
lựa chọn chính chủ, ổn định hơn tool này.
