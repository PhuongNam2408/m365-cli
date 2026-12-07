# Thiết kế: phiên làm việc bền vững (copilot_memory), skill / plan / execute, và bản .exe

> Đã được sửa đổi bởi `2026-12-07-m365-rename-and-user-store-design.md` (đổi tên m365, kho `~/.m365` thay cho `copilot_memory/`, đường dẫn `m365:`).

Ngày: 2026-12-06 · Người yêu cầu: anh Nam (CMCELL, FPT Software) · Trạng thái: thiết kế do Claude tự quyết theo chỉ
thị "cứ làm, tự tung tự tác"; các lựa chọn là quyết định của Claude, ghi rõ ở mục 9.

## 1. Mục đích

Anh Nam muốn dùng copilot-cli hằng ngày như cách anh dùng Claude Code, trên mạng công ty chỉ có Microsoft 365
Copilot:

1. **Phiên làm việc hướng hội thoại (session oriented):** chạy một file `.exe` trong thư mục dự án là có ngay một
   phiên chat qua lại; không phải gõ lại tham số (`--docs`, `-C`...) cho mỗi yêu cầu. Ngữ cảnh của phiên được lưu
   trong thư mục `copilot_memory/` của dự án để mở lại lần sau vẫn nhớ.
2. **Skill, lập plan, thực thi plan:** CLI dùng được các "skill" giống bộ superpowers mà Claude đang dùng
   (brainstorming → viết spec → viết plan → thực thi plan theo task, TDD, debug có hệ thống, kiểm chứng trước khi
   báo xong, review code bằng "subagent").
3. **Kiểm thử thật kỹ:** ≥ 20 test case cho skill và ≥ 20 test case cho phiên làm việc, nhiều tình huống khác nhau,
   input và output lớn; chạy được tự động (giả lập Copilot) và chạy thật với Copilot qua daemon trên máy anh.

## 2. Mục tiêu / không mục tiêu / phản mục tiêu

Mục tiêu:
- `copilot.exe` (thư mục `dist/copilot/`) chạy trên Windows không cần cài Python; double-click hoặc gõ `copilot`
  trong thư mục dự án → phiên chat ngay.
- Thư mục `copilot_memory/` trong dự án: transcript từng phiên, trạng thái để tiếp tục, bộ nhớ dự án (MEMORY.md),
  danh sách task, plan, spec, skill riêng của dự án.
- Tiếp tục phiên cũ (`/resume`, `--resume`): mở lại đúng cuộc chat Copilot cũ nếu còn, nếu không thì chat mới kèm
  bản tóm tắt (handoff).
- Skill: tìm skill (đóng gói sẵn + của dự án + của người dùng), Copilot tự gọi bằng công cụ `skill`, người dùng gọi
  bằng `/tên-skill`, có công cụ `todo` cho danh sách task và công cụ `agent` để chạy "subagent" (một tab Copilot
  riêng) phục vụ subagent-driven-development và review.
- Bộ skill đóng gói sẵn chuyển thể từ superpowers (MIT, ghi công tác giả Jesse Vincent).

Không mục tiêu:
- Không chạy nhiều subagent song song (một trình duyệt, một tài khoản; tuần tự là đủ và an toàn).
- Không đồng bộ bộ nhớ giữa các dự án/máy (mỗi dự án một `copilot_memory/`).
- Không đóng gói trình duyệt (dùng Edge có sẵn của máy).

Phản mục tiêu (nếu xảy ra thì coi là hỏng dù chạy được):
- Mất ngữ cảnh khi thoát/đóng cửa sổ giữa chừng (transcript phải được ghi theo từng lượt, không đợi lúc thoát).
- `copilot_memory/` làm bẩn repo (phải có `.gitignore` cho phần log phiên).
- Skill khiến Copilot gọi công cụ sai định dạng nhiều hơn hiện nay, hoặc làm tin nhắn vượt `max_message_chars`.
- Lệnh/thao tác chạy mà người dùng chưa đồng ý (giữ nguyên cơ chế xác nhận hiện có).

## 3. Kiến trúc tổng quát

```
copilot.exe / python -m copilot_cli          (main.py: mặc định = session)
  └─ Session (session.py) ── SessionStore ── copilot_memory/
        │                       ├─ MEMORY.md, tasks.json, plans/, specs/, skills/
        │                       └─ sessions/<id>/session.json, transcript.md, turns.jsonl, handoff.md
        ├─ Agent (agent.py) ── tools: list_dir, read_file, search, write_file, edit_file, run_command,
        │                            doc_search, doc_read, skill, todo, remember, agent
        ├─ SkillLibrary (skills.py) ── <app>/skills, %LOCALAPPDATA%/CopilotCLI/skills, copilot_memory/skills
        ├─ TaskList (tasks.py) ── copilot_memory/tasks.json
        └─ EdgeBackend (backends/edge.py) ── spawn_child() → tab riêng cho subagent
```

## 4. Phiên làm việc và `copilot_memory/`

### 4.1 Khởi động
- `copilot.exe` không tham số (hoặc `chat`) → phiên trong thư mục hiện tại. `--workspace/-C` để chỉ thư mục khác.
  Khi double-click, thư mục hiện tại là thư mục chứa exe; nếu thư mục đó là thư mục cài đặt (có `copilot.exe` và
  `_internal/`), CLI hỏi "Thư mục dự án:" (Enter = thư mục hiện tại).
- Cấu hình và hồ sơ trình duyệt dùng chung cho mọi dự án: `%LOCALAPPDATA%\CopilotCLI\config.json` và
  `...\edge-profile` (Linux/mac: `~/.copilot-cli/`). Nếu cạnh chương trình có `config.json` (cách cài hiện tại) thì
  vẫn đọc nó trước để không phá cấu hình đang chạy; thư mục hồ sơ cũ `.edge-profile` cạnh chương trình được dùng
  nếu đã tồn tại.
- Cấu hình theo dự án (tùy chọn): `copilot_memory/config.json` (vd `docs`, `read_roots`, `model`), gộp đè lên cấu
  hình chung — đây là cách bỏ việc gõ `--docs` mỗi lần.
- Banner: thư mục, model, số skill, số mục trong MEMORY.md, phiên gần nhất (tiêu đề + thời gian) và gợi ý
  `/resume`.

### 4.2 Bố cục thư mục
```
copilot_memory/
  README.md          tự sinh: giải thích thư mục
  .gitignore         "sessions/"  (log phiên không vào git; MEMORY/plans/specs/skills thì nên commit)
  config.json        (tùy chọn) cấu hình riêng dự án
  MEMORY.md          bộ nhớ dự án: các gạch đầu dòng người dùng/Copilot lưu lại
  tasks.json         danh sách task hiện tại (công cụ todo)
  plans/  specs/     plan và thiết kế do skill tạo
  skills/<tên>/SKILL.md   skill riêng của dự án
  sessions/<YYYYMMDD-HHMMSS>/
      session.json   id, title, created, updated, status (active|closed|crashed), model, chat_url,
                     requests, turns, copilot_secs, last_handoff
      transcript.md  hội thoại dễ đọc: "## Bạn (hh:mm)", "## Copilot (hh:mm, n lượt, x s)", tóm tắt công cụ
      turns.jsonl    từng tin gửi/nhận thô (giống transcript của runner) để gỡ lỗi
      handoff.md     tóm tắt mới nhất (khi /compact, auto-compact, chuyển model, thoát)
```
- Ghi theo từng lượt (append + flush). Khởi động mà phiên trước có `status: active` → coi là `crashed`, vẫn
  tiếp tục được.

### 4.3 Bộ nhớ dự án (MEMORY.md)
- `/remember <nội dung>` và công cụ `remember` (Copilot gọi khi người dùng bảo "nhớ ...", hoặc khi phát hiện quy
  ước quan trọng) thêm một dòng `- <nội dung>` (kèm ngày). `/memory` hiển thị; `/forget <chuỗi>` xóa dòng khớp.
- Tin nhắn đầu của mỗi chat mới (kể cả sau handoff) chứa mục "BỘ NHỚ DỰ ÁN" = nội dung MEMORY.md, cắt ở 4000 ký tự
  (giữ các dòng mới nhất, báo số dòng bị bỏ).

### 4.4 Tiếp tục phiên
- `/resume` liệt kê 10 phiên gần nhất (số, tiêu đề, thời gian, số yêu cầu) để chọn; `/resume <số|id>`;
  `--resume` khi khởi động = phiên gần nhất.
- Thứ tự: (1) mở lại `chat_url` của phiên; nếu trang hiện đúng cuộc chat (có tin nhắn cũ) thì tiếp tục luôn,
  Copilot còn nguyên ngữ cảnh. (2) Nếu không được: chat mới, tin nhắn đầu = SYSTEM_PROMPT + MEMORY + handoff.md
  (nếu thiếu thì tóm tắt tự động từ transcript: các yêu cầu, file đã sửa, task đang dở).
- Thoát (`/exit`, Ctrl+D, Ctrl+C hai lần, đóng cửa sổ): ghi handoff tự động (không hỏi Copilot) và
  `status: closed`.

### 4.5 Nhập liệu
- Nhiều dòng: như hiện tại (`\` cuối dòng), thêm khối `"""` … `"""` để dán đoạn dài.
- `@đường/dẫn` trong tin nhắn: đính kèm nội dung file (tương đối với workspace), mỗi file tối đa 20 000 ký tự.
- Tin nhắn dài hơn ngân sách (`max_message_chars` trừ phần mở đầu): tự chia thành nhiều phần
  `[PHẦN i/n] … (chỉ ghi nhận, chưa trả lời)`; Copilot trả "Đã nhận phần i/n"; phần cuối chứa yêu cầu thật. Không
  cắt giữa một dòng nếu có thể.

## 5. Skill, plan, task, subagent

### 5.1 Định dạng skill
Thư mục `<tên>/SKILL.md` với frontmatter tối thiểu:
```
---
name: writing-plans
description: Dùng khi đã có spec/yêu cầu cho việc nhiều bước, trước khi sửa code
---
<nội dung hướng dẫn>
```
Có thể kèm file phụ (references/*.md, mẫu prompt). Parser frontmatter tự viết (không thêm thư viện).

### 5.2 Nguồn skill (ưu tiên từ cao xuống thấp, trùng tên thì nguồn cao hơn thắng)
1. `copilot_memory/skills/` (dự án) 2. `%LOCALAPPDATA%\CopilotCLI\skills\` (người dùng) 3. `<app>/skills/` (đóng
gói sẵn).

### 5.3 Dùng skill
- SYSTEM_PROMPT có mục "KỸ NĂNG": danh sách `- tên: mô tả` (mô tả cắt 200 ký tự, cả mục ≤ 3000 ký tự) và quy tắc:
  "Trước khi làm, nếu có skill phù hợp (dù chỉ 1%), gọi skill để đọc rồi làm theo; skill quy trình
  (brainstorming, systematic-debugging) trước skill kỹ thuật."
- Công cụ `skill`: `name` (bắt buộc), `file` (tùy chọn, file phụ trong thư mục skill), `start` (dòng bắt đầu, cho
  skill dài). Kết quả: nội dung SKILL.md (bỏ frontmatter) + danh sách file phụ.
- Người dùng: `/skills` liệt kê; `/<tên-skill> [yêu cầu]` gửi tin "Dùng skill <tên> cho yêu cầu: …" kèm nội dung
  skill (như lệnh slash của Claude Code).

### 5.4 Bộ skill đóng gói (chuyển thể superpowers)
`using-skills` (meta, tương đương using-superpowers), `brainstorming`, `writing-plans`, `executing-plans`,
`subagent-driven-development`, `test-driven-development`, `systematic-debugging`,
`verification-before-completion`, `requesting-code-review`, `receiving-code-review`, `writing-skills`.
Chuyển thể: Skill tool → công cụ `skill`; TodoWrite/TaskCreate → `todo`; Task/subagent → `agent`; đường dẫn
`docs/superpowers/...` → `copilot_memory/specs|plans/`; bỏ phần git worktree và các tính năng riêng của Claude Code;
thêm đoạn đầu tiếng Việt nói cách dùng trong copilot-cli. Giữ ghi công MIT trong `skills/NOTICE.md`.

### 5.5 Công cụ `todo` (task list)
`action: add|start|done|block|list|clear`, `id`, `title`, `note`. Lưu `copilot_memory/tasks.json`; mỗi lần đổi in
danh sách gọn trên terminal (☐/▶/☑/✖). Kết quả trả về Copilot là danh sách hiện tại.

### 5.6 Công cụ `agent` (subagent)
`description` + `[[CONTENT]]` prompt. Backend mở tab mới cùng hồ sơ trình duyệt (`spawn_child()`), chat mới, cùng
chuỗi model; chạy Agent con (cùng workspace và công cụ, không có `agent` lồng nhau), tối đa `max_steps` 30. Thao tác
cần xác nhận vẫn hỏi người dùng, dòng trạng thái có tiền tố `[agent: <mô tả>]`. Kết quả: câu trả lời cuối (≤ 6000
ký tự) + số lượt, thời gian, file đã sửa. Đóng tab khi xong (kể cả lỗi).

## 6. Bản .exe
- `packaging/build_exe.bat` (+ `copilot.spec`): `py -m pip install pyinstaller` rồi PyInstaller onedir
  (`dist/copilot/copilot.exe`), kèm `skills/`, `selectors.json`, `config.example.json`, thu thập driver Playwright
  (`--collect-all playwright`). Onedir thay vì onefile vì Playwright cần giải nén driver.
- Runner (daemon) thêm loại job `"kind": "build_exe"` (chạy đúng script build, không nhận lệnh tùy ý) và
  `"kind": "session"` (chạy `copilot.exe` hoặc `python -m copilot_cli` trong một workspace với danh sách tin nhắn
  đưa vào stdin, chế độ tự đồng ý có allowlist như job thường, ghi stdout) để kiểm thử phiên thật end-to-end.

## 7. Kiểm thử
- Unit/integration (container, Copilot giả lập có kịch bản): ≥ 25 test phiên + ≥ 20 test skill, gồm input lớn
  (tin nhắn 60 000 ký tự chia phần, file 200 KB, MEMORY.md 10 000 ký tự), output lớn (câu trả lời 40 000 ký tự,
  transcript), Unicode tiếng Việt, lỗi giữa chừng, khởi động lại sau crash.
- End-to-end với Copilot thật (daemon trên máy anh Nam): `testplans/skills_e2e.json` (20 case) và
  `testplans/session_e2e.json` (≥ 22 case); mỗi case có các bước nhập và kiểm tra kỳ vọng (file tạo ra, nội dung,
  build/test chạy được, transcript/MEMORY/tasks đúng).

## 8. Rủi ro
- Copilot có thể không gọi skill khi nên gọi → đo bằng test E2E, chỉnh mô tả skill.
- Tab thứ hai làm Copilot web chậm hoặc bị giới hạn lượt → subagent chạy tuần tự, đóng tab ngay.
- PyInstaller + Playwright trên máy công ty (antivirus) → giữ cách chạy bằng Python làm phương án dự phòng.

## 9. Quyết định của Claude (anh có thể đổi)
- Thư mục bộ nhớ đặt trong dự án (`copilot_memory/`), log phiên không commit.
- Plan/spec lưu trong `copilot_memory/plans|specs` chứ không phải `docs/` của repo.
- Mặc định của exe là phiên chat; lệnh `daemon/job/eval/login` giữ nguyên.
- Subagent tuần tự, không lồng nhau.
- Skill giữ tiếng Anh (bản gốc) + đoạn đầu tiếng Việt; Copilot vẫn trả lời tiếng Việt.
