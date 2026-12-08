# devtools — chạy và kiểm tra E2E với Copilot thật

Các bộ test thật chạy trên máy Windows (daemon `m365-cli.bat daemon` hoặc `python -m m365_cli daemon`, xem README gốc,
mục "Job tự động"); việc sinh job và kiểm tra kết quả làm trên Linux bằng các script ở đây.

| Bộ (testplans/) | Loại job | Số case | Kiểm bằng |
|---|---|---|---|
| `tis_qa.json` | agent, 1 job hỏi 10 câu theo thứ tự (câu 2 dựa vào câu 1) | 10 câu | `verify_session.py` (chấm `check_qa`) |
| `routeros_gd32.json` | agent, 2 yêu cầu (thiết kế, cài đặt) trên gd32f303_xjob | 20 | `verify_xjob.sh` |
| `zephyr_gd32.json` | agent, 1 yêu cầu trên zephyr_xjob | 20 | `verify_zephyr.sh` |
| `skills_e2e.json` | `session` (chạy chương trình thật, nhập qua stdin) | 21 | `verify_session.py` |
| `session_e2e.json` | `session` | 29 | `verify_session.py` |
| `abnormal_e2e.json` | `session` (Copilot thật; hai bản cùng profile, bị giết, MEMORY.md UTF-16, session.json hỏng, kho bị xóa) | 6 | `verify_session.py` |

## Quy trình

1. Sinh job (Linux, trong repo này):

   ```bash
   python3 devtools/make_jobs.py --suite session_e2e --tag r1 --out /tmp/jobs
   python3 devtools/make_jobs.py --suite skills_e2e --exe 'dist\m365-cli\m365-cli.exe' --tag exe1 --out /tmp/jobs
   python3 devtools/make_jobs.py --suite session_e2e --cases ss01_first_start,ss23_twin_projects --out /tmp/jobs
   ```

   - `--app-dir` (mặc định `C:\Users\Admin\NamNP33\M365_Github_Copilot_CLI_DIY`): thư mục chương trình trên Windows;
     mọi đường dẫn trong job là đường dẫn Windows dưới thư mục này.
   - `--exe ""` (mặc định) chạy `python -m m365_cli`; `--exe dist\m365-cli\m365-cli.exe` chạy bản .exe.
   - id job = `<id case>[_<tag>]` (vd `ss01_first_start_r1`); mỗi job mang `"suite"` và `"case"`.
   - Case có file lớn sinh tất định hoặc ghép nhiều fixture được ghi vào `testdata/e2e/_gen/<case>/` (`--gen-root` để
     đổi chỗ); thư mục `_gen` không commit.
2. Chép `testdata/e2e/` (kể cả `_gen/`) lên `<app-dir>\testdata\e2e\`, rồi chép các file job vào
   `<app-dir>\testruns\queue\`. Daemon chạy lần lượt theo tên file.
3. Đóng gói từng job đã chạy (trong máy ảo Linux có thư mục Windows được gắn vào):

   ```bash
   devtools/pack_job.sh /mnt/.../testruns/ss01_first_start_r1 /tmp/ss01_first_start_r1.tgz
   ```

   Bỏ thư mục build trong ws (build, build_host, Debug, output), `.git`, `__pycache__`, hồ sơ Edge và cache tài liệu.
4. Kiểm (Linux): mỗi script nhận file `.tgz` hoặc thư mục job đã giải nén.

   ```bash
   python3 devtools/verify_session.py /tmp/ss01_first_start_r1.tgz      # PASS/FAIL + lý do, ghi <id>.verify.json
   python3 devtools/verify_session.py testruns/tis_qa_r1                 # tis_qa: "TIS n/10" + câu sai
   devtools/verify_xjob.sh /tmp/ros04_watchdog_r2.tgz                     # DOC/LOGIC/RTOS/BUILD/HOST
   devtools/verify_zephyr.sh /tmp/z20_ztest.tgz                           # WINDOWS/README/BUILD/NATIVE
   ```

   Mã thoát: 0 = PASS, 1 = FAIL, 2 = lỗi cách dùng. `verify_session.py --plan <bộ | file.json>` dùng plan khác với
   `suite` ghi trong job.json.

## Case của skills_e2e / session_e2e

```json
{
  "id": "ss05_resume_fallback",
  "title": "…", "why": "lỗi mà case này bắt được",
  "fixture": "ss_basic",                      // hoặc danh sách fixture ghép lần lượt (overlay)
  "timeout_min": 12,                          // thời gian tối đa mặc định của một lượt chạy
  "inputs": ["…"], "args": ["--resume"],      // một lượt chạy; hoặc "runs": [{args, inputs, timeout_min,
                                              //   kill_after_sec, before_run}, …] cho nhiều lượt trên cùng bản sao
  "gen_text": {"ten": {"kind": "numbered", …}},     // văn bản sinh ra, dùng trong inputs bằng {{gen:ten}}
  "gen_files": {"logs/x.log": {"kind": "meter_log", …}},  // file sinh ra trong workspace (_gen/<case>)
  "expect": {"project_untouched": true, …}
}
```

- Runner tự thêm `/exit` sau inputs (trừ lượt có `kill_after_sec`: tiến trình bị giết giữa chừng để giả lập crash).
- Một phần tử inputs có nhiều dòng thành nhiều dòng stdin; khối dán là `'"""'`, các dòng, `'"""'`.
- Chỗ giữ chỗ trong args/inputs/before_run: `{{app_dir}}`, `{{e2e}}` (= `<app-dir>\testdata\e2e`), `{{tis_docs}}`
  (thư mục tài liệu TIS trong tis_qa.json), `{{gen:TÊN}}`.
- `before_run`: `{"glob": "m365:sessions/*/session.json", "json_set": {…}}` sửa khóa JSON trước lượt chạy (`m365:` = kho
  dự án của job); thêm `"create": true` với một đường dẫn cụ thể để tạo file nếu chưa có (vd `m365:config.json` của dự
  án với `docs` hoặc `read_roots`).
- `before_run` còn có `write_text` (`encoding` utf-8/utf-16/cp1258), `corrupt` (`mode` truncate_half/garbage), `remove`; lượt chạy có
  `background` (chạy nền), `start_after_sec`, `wait_profile_sec` (chờ log "giữ Edge profile" của lượt trước), `allow_rc` (mã thoát không phải lỗi; `run_rc` trong expect kiểm mã chính xác);
  `@last_session` trong args = id phiên mới nhất; `{{holder_pid}}` trong regex = pid của bản đầu tiên giữ Edge profile.
- Bộ sinh (tất định theo `seed`): `numbered` (dòng `L00001: …`, mã ở dòng đầu/giữa/cuối), `meter_log` (log công tơ
  ASCII ~90 byte/dòng, đúng `alarms` dòng ALARM, `GHI_CHU=<mã>` ở dòng đầu/giữa/cuối), `spec` (yêu cầu `R0001: …`
  ≥ `chars` ký tự, mã "Yêu cầu đặc biệt"), `remember` (`count` lệnh `/remember … — mã <prefix>NN`).
- Kiểm tra ẩn: `testdata/e2e/_checks/check_*.py` (Copilot không thấy), gọi trong `commands_ok` bằng `{checks}`; mỗi
  script FAIL trên fixture gốc và PASS với lời giải mẫu (tests/test_scenarios.py kiểm điều đó).

### Kỳ vọng (`expect`)

Mặc định (không cần ghi): result.json không có `error`, mọi lượt chạy rc = 0 (hoặc `"killed"` theo ý muốn); tắt bằng
`"runs_ok": false`. Regex: không phân biệt hoa thường, `^`/`$` theo dòng, so sánh sau chuẩn hóa NFC và CRLF → LF;
`{{store_key}}` = tên thư mục kho của job, `{{job_id}}` = id job.

| Khóa | Ý nghĩa |
|---|---|
| `files_exist` / `files_absent` | glob phải có / không được có (file hoặc thư mục) |
| `file_contains` / `file_not_contains` | `{nguồn: [regex]}`: mọi regex phải khớp / không regex nào khớp |
| `store_files_exist`, `store_file_contains` | như trên, đường dẫn tương đối với kho dự án |
| `memory_contains` / `memory_absent` | regex trên MEMORY.md của kho |
| `stdout_contains` / `stdout_absent` | regex trên `@stdout` |
| `count_min` / `count_max` | `{nguồn: {regex: n}}`: số lần khớp ≥ n / ≤ n |
| `order` | `[{"in": nguồn, "before": A, "after": B, "which": "first"\|"last"}]`: lần khớp đầu (cuối) của A đứng trước của B; `before_which` / `after_which` chọn lần khớp riêng cho A / B (mặc định theo `which`), vd. A đầu tiên phải đứng trước B CUỐI CÙNG |
| `file_count_min`, `file_lines_min` | `{glob: n}`: số file khớp ≥ n; file dài nhất có ≥ n dòng |
| `design_docs` | `[{"path": glob, "required": [[từ khóa…]], "min_headings": n}]` (check_design_doc trên file lớn nhất) |
| `tasks_min`, `tasks_all_completed`, `tasks_status` | tasks.json của kho (`{"1": "completed", …}`) |
| `sessions_min`, `sessions_max`, `session_statuses`, `turns_min` | số phiên, trạng thái (cũ trước), tổng lượt Copilot |
| `skills_valid` | `m365:skills/<tên>`: SKILL.md có name (= tên thư mục) và description |
| `long_answer` | `{"min_chars": n}`: câu trả lời dài nhất ≥ n ký tự, giống hệt nhau trong turns.jsonl, transcript và stdout |
| `projects` | `{"thư/mục/con": {kỳ vọng}}`: kỳ vọng trên kho của dự án con (`-C`, `/cd`); `"."` = ws |
| `project_untouched` + `allow_changed` | ws so với ws_snapshot.json: không thêm/sửa/xóa file nào và không thêm thư mục nào (kể cả thư mục rỗng, báo `thêm thư mục <x>` ở thư mục mới trên cùng) ngoài các glob cho phép; thư mục mới chứa file được phép thì không tính. Thư mục có trước khi chạy = thư mục cha của các file trong ws_snapshot.json (fixture lấy từ git nên không có thư mục rỗng). `copilot_memory/`, `.m365/`, `.m365-cli-cache/`, `.copilot-cli-cache/` luôn là lỗi, kể cả khi rỗng. Bỏ qua sản phẩm phụ: `__pycache__`, `*.pyc`, `.pytest_cache`, `.git`, `build/`, `build_host/`, `Debug/`, `output/` |
| `commands_ok` | lệnh shell (hoặc `{"cmd", "contains", "timeout"}`) chạy trong ws trên máy kiểm tra, phải thoát 0; `{python}`, `{checks}`, `{ws}` |

Nguồn của regex: `@stdout` (mọi lượt chạy, có dòng `===== RUN n =====`), `@turns` / `@sent` / `@replies` (turns.jsonl
của mọi phiên, cũ trước, có `===== SESSION k (id) =====`, `----- SENT j -----`, `----- REPLY j -----`), `@transcript`,
`@answers` (các câu trả lời trong transcript), `@answer` (câu trả lời cuối), `@handoff`; hậu tố `:N` chọn lượt
chạy/phiên thứ N (1 = cũ nhất, -1 = mới nhất). Còn lại là glob: `m365:<glob>` (kho), `home:<glob>` (M365_HOME của job),
hoặc tương đối với ws.

Lưu ý khi viết regex trên stdout: stdin không được in lại, nên dòng đầu của kết quả một lệnh nằm ngay sau dấu nhắc
`› ` (dùng `^(?:[›…] )?`); lệnh shell được duyệt hiện `✓ Chạy lệnh: …`, bị chặn hiện `✗ Chạy lệnh: …`; kết quả
run_command trong turns luôn là `[[RESULT run_command OK]]` + `[exit code N]` (kể cả N ≠ 0).

### Thêm case

Thêm vào testplans/<bộ>.json rồi chạy `python3 -m unittest tests.test_scenarios`: test kiểm khóa kỳ vọng, regex,
fixture, chỗ giữ chỗ, và sinh job cho mọi case. Nếu kỳ vọng phụ thuộc định dạng in của chương trình, thêm một kịch bản
Copilot giả vào `FAKE` trong tests/test_scenarios.py: case sẽ chạy qua runner + CLI thật và phải PASS.

## Fixture (testdata/e2e/)

`ss_basic` (dự án nhỏ), `py_textstats` (thư viện Python + unittest), `plan_slugify` (overlay: plan 3 task),
`py_invoice_bug` (lỗi làm tròn VAT gieo sẵn), `py_meter_parse` (mục tiêu review), `py_csvtool` (plan 3 task cho SDD),
`twin_apps` (hai thư mục `app` trùng tên), `vn_unicode` (tên file tiếng Việt có dấu cách), `meter_cfg` (cho @file),
`legacy_sjis` (file Shift-JIS + CRLF, không chuyển đổi dòng: `.gitattributes`), `ref_lib` (thư mục tham chiếu chỉ
đọc), `tis_ws` (workspace của job TIS). Fixture Python chỉ dùng thư viện chuẩn, chạy được trên Windows và Linux.
