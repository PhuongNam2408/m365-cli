# Thiết kế bổ sung: đổi tên thành m365 / m365-cli và kho dữ liệu riêng của người dùng (~/.m365)

Ngày: 2026-12-07. Bổ sung và THAY THẾ các phần tương ứng của
`docs/superpowers/specs/2026-12-06-sessions-and-skills-design.md` (§4.2 bố cục `copilot_memory/`, §5.2 nguồn skill,
§6 tên file .exe). Phần nào không nói lại ở đây thì giữ nguyên như bản 2026-12-06.

## 1. Vì sao

Anh Nam (2026-12-07 08:02): để `copilot_memory/` trong thư mục dự án của người dùng là lựa chọn sai — CLI không được
xả file trạng thái vào repo của người ta. Phiên phải nằm trong thư mục riêng của công cụ, kiểu `USER/.m365/...`.
Đồng thời dự án đổi tên thành **m365**, công cụ là **m365-cli**, để không nhầm với GitHub Copilot CLI.

## 2. Mục tiêu / không mục tiêu / phản mục tiêu

- Mục tiêu: chạy `m365-cli` trong một thư mục dự án thì thư mục đó KHÔNG có thêm file/thư mục nào do CLI tạo ra
  (chỉ có những file mà người dùng hoặc Copilot cố ý sửa trong dự án). Mọi trạng thái phiên, bộ nhớ dự án, task list,
  plan/spec, skill riêng của dự án nằm trong `~/.m365/projects/<khóa-dự-án>/`.
- Mục tiêu: tên hiển thị, lệnh, file chạy, gói Python, biến môi trường đều mang tên m365.
- Không mục tiêu: chuyển dữ liệu từ các `copilot_memory/` cũ (tính năng mới làm hôm qua, chưa ai dùng thật);
  chỉ in một dòng nhắc nếu thấy thư mục đó.
- Phản mục tiêu: lộ đường dẫn tuyệt đối của máy người dùng vào prompt mỗi lần; làm daemon đang chạy trên máy anh chết
  khi deploy bản đổi tên.

## 3. Tên gọi

| Thứ | Cũ | Mới |
|---|---|---|
| Dự án | copilot-cli | m365 |
| Lệnh / tên hiển thị | copilot-cli | m365-cli |
| Gói Python | `copilot_cli` (`python -m copilot_cli`) | `m365_cli` (`python -m m365_cli`) |
| Launcher | `copilot.bat` | `m365-cli.bat` (`copilot.bat` còn lại như lớp chuyển tiếp 2 dòng) |
| File chạy | `dist\copilot\copilot.exe` | `dist\m365-cli\m365-cli.exe` |
| Biến môi trường | `COPILOT_CLI_TEST_CHANNEL`, `COPILOT_CLI_UNATTENDED`, `COPILOT_CLI_FAKE_BACKEND` | `M365_CLI_TEST_CHANNEL`, `M365_CLI_UNATTENDED`, `M365_CLI_FAKE_BACKEND`; mới: `M365_HOME` |
| Thư mục người dùng | `%LOCALAPPDATA%\CopilotCLI` | `~/.m365` (Windows: `%USERPROFILE%\.m365`), hoặc `M365_HOME` |

Gói `copilot_cli` chỉ còn `__init__.py` + `__main__.py` chuyển tiếp sang `m365_cli` (để `copilot.bat daemon` đang chạy
và lệnh cũ vẫn chạy được); ghi chú "sẽ bỏ" trong README. "Copilot" (dịch vụ Microsoft 365 Copilot) vẫn gọi là Copilot.

## 4. Kho dữ liệu `~/.m365`

```
~/.m365/                       (M365_HOME nếu có biến môi trường)
  README.md                    (giải thích bố cục, tạo một lần)
  config.json                  (cấu hình chung; config.json cạnh chương trình vẫn được ưu tiên như trước)
  edge-profile/                (hồ sơ Edge mặc định nếu config không chỉ profile_dir và không có .edge-profile cạnh chương trình)
  skills/                      (skill của người dùng, dùng cho mọi dự án)
  docs-cache/
  projects/
    <tên-thư-mục>-<băm>/       (khóa dự án)
      project.json             {"path": "<đường dẫn thật>", "name": ..., "created": ..., "last_used": ...}
      config.json              (cấu hình riêng dự án: docs, read_roots, model, ... — trước đây là copilot_memory/config.json)
      MEMORY.md
      tasks.json
      plans/  specs/  skills/
      sessions/<id>/session.json, transcript.md, turns.jsonl, handoff.md
```

- Khóa dự án: tên thư mục (chỉ giữ `[A-Za-z0-9._-]`, cắt 40 ký tự, rỗng → `project`) + `-` + 10 ký tự hex đầu của
  SHA-1 của đường dẫn chuẩn hóa (`resolve()`, `os.path.normcase`, bỏ dấu phân cách cuối). Cùng một thư mục viết hoa/thường
  hay thêm `\` cuối trên Windows ra cùng khóa; hai thư mục khác nhau trùng tên ra hai khóa khác nhau.
- Tạo kho khi bắt đầu phiên; `project.json.last_used` cập nhật mỗi lần mở.
- Lệnh mới `m365-cli projects`: liệt kê dự án đã biết (đường dẫn, khóa, lần dùng cuối, số phiên). Slash `/project`
  in đường dẫn kho của dự án hiện tại.
- Nếu thư mục dự án có `copilot_memory/` cũ: in một dòng nhắc, không đọc, không xóa.

## 5. Copilot truy cập kho: đường dẫn ảo `m365:`

- Công cụ file (read_file, write_file, edit_file, list_dir, search) nhận đường dẫn bắt đầu bằng `m365:`, ánh xạ vào kho
  dự án: `m365:plans/2026-12-07-x.md` → `~/.m365/projects/<khóa>/plans/2026-12-07-x.md`.
- Đọc: được mọi thứ trong kho dự án (kể cả transcript các phiên cũ). Ghi/sửa: chỉ dưới `m365:plans/`, `m365:specs/`,
  `m365:skills/`. MEMORY.md chỉ qua `remember`/`forget`; tasks.json chỉ qua `todo`. Không cho `..` thoát ra ngoài kho.
- Ghi vào `m365:` tính như ghi trong workspace: được duyệt tự động ở chế độ không giám sát, có trong `/undo`.
- SYSTEM_PROMPT (mục kho dự án, chỉ khi phiên có kho): nói rõ plan/spec/skill của dự án lưu bằng `m365:plans/`,
  `m365:specs/`, `m365:skills/<tên>/SKILL.md`; KHÔNG tạo thư mục trạng thái (copilot_memory, .m365, …) trong dự án.
- Nguồn skill (ưu tiên cao → thấp): `m365:skills` của dự án, `~/.m365/skills`, skill đóng gói.
- 11 skill đóng gói: mọi chỗ `copilot_memory/...` đổi thành `m365:...`; khối "## Dùng trong copilot-cli" đổi thành
  "## Dùng trong m365-cli"; sổ SDD → `m365:plans/<plan>.sdd/`.

## 6. Job runner và E2E

- Job `session`: đặt `M365_HOME=<testruns/<id>>/home` cho tiến trình CLI (kho cô lập, kiểm tra được), vẫn dùng
  `session_config.json` có `profile_dir` của daemon. Trước run đầu tiên chụp danh sách file + băm của bản sao workspace
  vào `ws_snapshot.json` để kiểm "dự án không bị thêm file lạ".
- `exe` của job session phải là `m365-cli.exe` nằm trong thư mục app.
- Job `build_exe` build `dist\m365-cli\m365-cli.exe`.
- Mọi case E2E phiên/skill kiểm thêm: thư mục dự án không có `copilot_memory/` hay `.m365/`, và ngoài các file mà case
  cho phép sửa thì không file nào được thêm/sửa/xóa.

## 7. Quyết định của Claude (anh có thể đổi)

- Plan/spec mặc định nằm trong kho (`m365:plans`, `m365:specs`), không nằm trong repo; muốn đưa vào repo thì bảo Copilot
  lưu vào `docs/...` của dự án.
- Đổi tên cả gói Python (không chỉ tên hiển thị) cho nhất quán; giữ lớp chuyển tiếp `copilot_cli` + `copilot.bat`.
- Đường dẫn ảo `m365:` thay vì đưa đường dẫn tuyệt đối `C:\Users\...\.m365\...` vào prompt.
