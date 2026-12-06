# copilot-cli v2 (tài liệu lớn + coding module) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cho copilot-cli đọc/tra cứu bộ tài liệu hàng triệu ký tự và làm việc trơn tru trên repo firmware thật (file lớn, nhiều file, phiên dài).

**Architecture:** Thêm chỉ mục BM25 thuần Python (`docs.py`) và hai công cụ `doc_search`/`doc_read`; chia ngân sách tin nhắn theo ranh giới dòng; multi-edit nguyên tử; thử lại khi Copilot báo lỗi và tự bàn giao sang chat mới khi phiên quá dài.

**Tech Stack:** Python ≥ 3.9 thư viện chuẩn (html.parser, zipfile, xml.etree, pickle, math, re); `pypdf` tùy chọn; unittest; Playwright chỉ ở test backend có sẵn.

**Spec:** `docs/superpowers/specs/2026-12-06-docs-and-coding-scale-design.md`

## Global Constraints

- Chỉ thư viện chuẩn trong `copilot_cli/` (ngoại trừ import `pypdf` bọc trong try/except và `playwright` đã có).
- Python 3.9 tương thích: dùng `from __future__ import annotations`, không dùng `match`.
- Mọi chuỗi hiển thị cho người dùng/Copilot bằng tiếng Việt.
- Không đổi hành vi đã có: toàn bộ test cũ (`python3 -m unittest discover tests`, 74 test) phải vẫn qua.
- Không gửi Copilot quá `backend.max_message_chars` (mặc định 15000) ký tự mỗi tin nhắn.
- Chạy test: `cd /home/claude/copilot-cli && python3 -m unittest discover tests` (test Playwright: `COPILOT_CLI_TEST_CHANNEL=chrome`).
- Dữ liệu thật để thử: `/home/claude/data/tis_doc_2025_04` (586 HTML), `/home/claude/data/W25Q_Test_Lib`.
- Commit sau mỗi task: `git -c user.name=Claude -c user.email=noreply@anthropic.com commit`, thân commit kết thúc bằng
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- Truy vấn không khớp gì / chỉ toàn stop-word → `doc_search` trả "(không có kết quả)" chứ không lỗi.
- File HTML hỏng/mã hóa lạ, PDF khi thiếu `pypdf` → bỏ qua file đó, ghi vào `skipped`, chỉ mục vẫn dựng xong.
- Thư mục tài liệu bị sửa sau khi đã cache → cache phải tự dựng lại (manifest size/mtime).
- Multi-edit có một cặp `[[OLD]]` không khớp → không file nào bị ghi, lỗi nêu cặp thứ mấy.
- Copilot lỗi liên tục → sau 1 lần thử lại phải báo người dùng, không lặp vô hạn.

---

### Task 1: Chỉ mục tài liệu `docs.py`

**Files:**
- Create: `copilot_cli/docs.py`
- Test: `tests/test_docs.py` (fixture HTML/MD/DOCX tự sinh trong thư mục tạm; 1 test chậm chạy trên dữ liệu thật nếu `/home/claude/data/tis_doc_2025_04` tồn tại)

**Interfaces:**
- Produces:
  - `@dataclass Section(heading: str, text: str)` — `heading` là đường heading nối bằng `" > "`.
  - `extract_sections(path: Path) -> list[Section]` — `.html/.htm/.md/.markdown/.rst/.txt/.pdf/.docx`; định dạng khác → `[]`; raise `DocError` khi file không đọc được.
  - `class DocError(Exception)`
  - `@dataclass Hit(id: str, source: str, heading: str, score: float, snippet: str)` — `source` = `"<tên bộ>/<đường dẫn tương đối posix>"`.
  - `@dataclass IndexStats(name: str, files: int, chunks: int, chars: int, skipped: list[str], secs: float)`
  - `class DocIndex: __init__(self, root: str, cache_dir: str | None = None, max_file_chars: int = 1_000_000, chunk_chars: int = 1800)`; `.name` (tên thư mục gốc); `.build(progress=None) -> IndexStats` (dùng cache nếu manifest khớp); `.search(query: str, k: int = 6, path: str = "") -> list[Hit]`; `.read(chunk_id: str, neighbors: int = 0) -> str` (raise `DocError` nếu id lạ); `.stats -> IndexStats`.
  - `class DocLibrary: add(root: str, cache_dir=None, progress=None) -> IndexStats`; `search(query, k=6, path="") -> list[Hit]` (gộp mọi bộ, sắp theo score); `read(chunk_id, neighbors=0) -> str`; `collections -> list[IndexStats]`; `__bool__` (có ít nhất 1 bộ). Chunk id toàn cục dạng `"<bộ số>:<chunk số>"` ví dụ `"0:1532"`.

- [ ] **Step 1: Viết test thất bại** — `test_html_main_only_and_sections` (HTML có sidebar `div.complementary`, `nav`, `footer`, `div[role=main]` với h1/h2: kết quả chỉ có nội dung main, heading `"Title > Sub"`, `<pre>` giữ xuống dòng); `test_markdown_and_txt`; `test_docx_headings` (tự tạo docx tối thiểu bằng zipfile); `test_pdf_skipped_without_pypdf` (mock import lỗi → `[]` + ghi skipped); `test_chunking_limits` (section 5.000 ký tự → các chunk ≤ 1800, cắt ở ranh giới đoạn); `test_dedupe_aggregate_page` (a.html, b.html, all.html = a+b → chunk của all.html bị loại trùng); `test_skip_huge_file` (file > max_file_chars → trong `skipped`); `test_bm25_ranks_identifier` (truy vấn `"remove-volatile"` → trang chứa option `-remove-volatile` đứng đầu; trọng số heading); `test_no_results_and_stopwords` (`"the of and"` → `[]`); `test_read_neighbors`; `test_cache_reused_and_invalidated` (lần 2 không đọc lại file — đếm bằng mock `extract_sections`; sửa mtime 1 file → dựng lại); `test_library_merges_collections`; `test_real_tis_docs` (skip nếu không có dữ liệu: build < 60 s, `search("volatile variables")` có hit trong `howtos/volatile.html`, `single-page.html` không xuất hiện trong kết quả top 10).
- [ ] **Step 2: Chạy** `python3 -m unittest tests.test_docs -v` → FAIL (module chưa có).
- [ ] **Step 3: Cài đặt `copilot_cli/docs.py`** — HTMLParser tự viết; token hóa: `re.findall(r"[a-z0-9_]+(?:[-.][a-z0-9_]+)*", text.lower())` cộng thêm các phần tách bởi `-._`; bỏ stop-word tiếng Anh cơ bản (~40 từ); BM25 k1=1.2 b=0.75; heading tokens ×3; snippet = cửa sổ ~500 ký tự quanh vị trí có nhiều từ truy vấn nhất; cache = pickle `{manifest, chunks, df, ...}` tại `cache_dir/<sha1(root)>.pkl`.
- [ ] **Step 4: Chạy lại** → PASS; in thời gian build dữ liệu thật.
- [ ] **Step 5: Commit** `feat(docs): BM25 document index with HTML/MD/PDF/DOCX extraction and cache`

### Task 2: Công cụ tài liệu trong agent + CLI

**Files:**
- Modify: `copilot_cli/protocol.py` (thêm `DOCS_PROMPT`, ví dụ `doc_search`/`doc_read`), `copilot_cli/agent.py`, `copilot_cli/tools.py` (`read_file` cho .html/.pdf/.docx), `copilot_cli/main.py` (`--docs`, `/docs`, config `docs`), `copilot_cli/ui.py` (nhãn), `README.md`
- Test: `tests/test_docs_agent.py`

**Interfaces:**
- Consumes: `DocLibrary`, `Hit`, `IndexStats`, `extract_sections`, `DocError` từ Task 1.
- Produces:
  - `Agent(backend, workspace, ui=None, max_steps=25, docs: DocLibrary | None = None)`; `Agent.attach_docs(root: str) -> IndexStats` (nếu chat đã bắt đầu, lần `ask` kế tiếp tự chèn `DOCS_PROMPT` đầu tin nhắn).
  - Công cụ: `doc_search` (query, k, path) → mỗi hit: `[id] source # heading\nsnippet`; `doc_read` (id, neighbors). Cả hai là READ_TOOLS (không hỏi xác nhận). Gọi khi không có tài liệu → lỗi "Chưa đính kèm tài liệu nào".
  - `SYSTEM_PROMPT` có thêm placeholder `{docs}` → `""` khi không có tài liệu, ngược lại `DOCS_PROMPT` đã điền danh sách bộ (tên, số file, số chunk).
  - `DOCS_PROMPT` phải chứa các quy tắc: truy vấn bằng từ khóa tiếng Anh/định danh như trong tài liệu; gộp 2–4 truy vấn mỗi lượt; đọc `doc_read` khi đoạn trích chưa đủ; trả lời kèm nguồn dạng `(nguồn: <source> # <heading>)`; nói rõ nếu không tìm thấy.

- [ ] **Step 1: Test thất bại** — `test_doc_tools_roundtrip` (ScriptedBackend: Copilot gọi `doc_search` → tin nhắn kế chứa `[[RESULT doc_search OK]]` với id và source; gọi `doc_read` → có toàn văn); `test_first_message_contains_docs_prompt_only_when_docs`; `test_attach_docs_mid_session_injects_prompt_once`; `test_doc_tools_without_docs_error`; `test_read_file_html_and_docx_extracts_text`; `test_cli_docs_flag_and_slash_command` (gọi `main([... '--docs', tmp, '-p', 'x'])` với backend giả qua monkeypatch `make_backend`).
- [ ] **Step 2: Chạy** → FAIL.
- [ ] **Step 3: Cài đặt** theo Interfaces; `main.py`: `--docs` (action append), config `"docs": []`, lệnh `/docs` (bảng thống kê) và `/docs add <thư mục>` (in tiến độ + thời gian dựng); cache dir `APP_DIR/.copilot-cli-cache`.
- [ ] **Step 4: Chạy toàn bộ test** → PASS.
- [ ] **Step 5: Commit** `feat(docs): doc_search/doc_read tools, --docs flag and /docs command`

### Task 3: Ngân sách tin nhắn + read_file theo dòng + multi-edit

**Files:**
- Modify: `copilot_cli/tools.py`, `copilot_cli/agent.py`, `copilot_cli/protocol.py`
- Test: `tests/test_budget.py`

**Interfaces:**
- Produces:
  - `Workspace.read_file(path, start=1, end=None)` — khi nội dung vượt `max_output` ký tự: dừng ở dòng cuối cùng vừa đủ, ghi chú `"— còn tiếp, đọc tiếp bằng start: N"` (không còn cắt giữa).
  - `fit_results(results: list[str], limit: int) -> str` trong `agent.py` — nối bằng `"\n\n"`; nếu vượt, chia ngân sách water-filling (kết quả ngắn giữ nguyên, phần dư chia đều), mỗi kết quả bị cắt ở ranh giới dòng và thêm dòng `"[... đã cắt N ký tự để vừa tin nhắn; hãy gọi lại với phạm vi nhỏ hơn]"` trước `[[/RESULT]]`.
  - Parser: các cặp `[[OLD]]`/`[[NEW]]` lặp lại trong một khối `edit_file` → `call.args["edits"] = [(old, new), ...]` (vẫn giữ `old`/`new` = cặp đầu cho tương thích).
  - `Workspace.prepare_multi_edit(path: str, edits: list[tuple[str, str]]) -> (Path, TextFile, diff)` — áp tuần tự trên bản trong bộ nhớ; cặp thứ i lỗi → `ToolError` có `"cặp thứ {i}"`; không ghi gì.
- [ ] **Step 1: Test thất bại** — `test_read_file_cuts_at_line_boundary`; `test_fit_results_fair_share` (1 kết quả 200 ký tự + 2 kết quả 20.000 → kết quả ngắn nguyên vẹn, tổng ≤ limit, mỗi kết quả dài kết thúc bằng `[[/RESULT]]`); `test_fit_results_noop_when_small`; `test_parse_multi_edit`; `test_multi_edit_atomic_failure` (cặp 2 sai → file không đổi, lỗi chứa "cặp thứ 2"); `test_multi_edit_applies_all_with_indent_markers`.
- [ ] **Step 2: Chạy** → FAIL. **Step 3: Cài đặt**; agent dùng `fit_results` thay `_fit` cho tin nhắn kết quả công cụ; `_fit` giữ cho tin nhắn người dùng. Prompt: thêm 1 dòng ví dụ multi-edit vào quy tắc 5.
- [ ] **Step 4: Chạy toàn bộ test** → PASS. **Step 5: Commit** `feat: line-boundary budgets and atomic multi-edit`

### Task 4: Lỗi Copilot, thử lại, bàn giao phiên

**Files:**
- Modify: `copilot_cli/agent.py`, `copilot_cli/protocol.py` (`HANDOFF_PROMPT`, `HANDOFF_INTRO`), `copilot_cli/main.py` (`/compact`, config `max_chat_chars`, `max_chat_turns`), `selectors.json` (`error_patterns`)
- Test: `tests/test_session.py`

**Interfaces:**
- Produces:
  - `Agent(..., error_patterns: list[str] | None = None, max_chat_chars: int = 250_000, max_chat_turns: int = 60, retry_wait: float = 5.0)`.
  - `Agent.is_error_reply(text: str) -> bool` — khớp không phân biệt hoa thường bất kỳ mẫu nào và không chứa `[[TOOL`.
  - Trong `_send`: trả lời lỗi → `time.sleep(retry_wait)` → gửi lại đúng tin nhắn đó 1 lần → vẫn lỗi → `BackendError("Copilot báo lỗi: <80 ký tự đầu>")`.
  - `Agent.compact() -> str` — gửi `HANDOFF_PROMPT` (yêu cầu tóm tắt ≤ 2.500 ký tự: mục tiêu, file đã sửa, quyết định, việc dở), `backend.new_chat()`, lưu `self.handoff = summary`; lần `ask` kế: tin nhắn đầu = `SYSTEM_PROMPT` + `HANDOFF_INTRO` + tóm tắt + yêu cầu. Trả về tóm tắt.
  - Tự gọi `compact()` ở đầu `ask` khi `self.chat_chars >= max_chat_chars` hoặc `self.chat_turns >= max_chat_turns`; bộ đếm reset khi `new_chat()`.
  - `selectors.json["error_patterns"]` mặc định: `"Something went wrong"`, `"I'm sorry, I can't respond"`, `"wasn't able to respond"`, `"too many requests"`, `"reached the limit"`, `"Đã xảy ra lỗi"`, `"Rất tiếc"`, `"try again later"`.
- [ ] **Step 1: Test thất bại** — `test_retry_once_then_success`; `test_retry_twice_raises`; `test_reply_mentioning_error_with_tools_is_not_error`; `test_auto_compact_on_turn_limit` (max_chat_turns=3: lần ask thứ 2 gửi HANDOFF_PROMPT, new_chat được gọi, tin nhắn đầu chat mới chứa tóm tắt và SYSTEM_PROMPT); `test_manual_compact_command` (main `/compact`).
- [ ] **Step 2: Chạy** → FAIL. **Step 3: Cài đặt** (retry_wait=0 trong test). **Step 4: Toàn bộ test** → PASS. **Step 5: Commit** `feat: retry on Copilot errors and session handoff (/compact)`

### Task 5: Kịch bản đánh giá thật + công cụ relay

**Files:**
- Create: `copilot_cli/scenarios.py`, `devtools/relay.py`, `devtools/build_w25q.sh`
- Test: `tests/test_scenarios.py`

**Interfaces:**
- Consumes: `Agent`, `DocLibrary`, `Workspace`, `parse_reply`, `fit_results`.
- Produces:
  - `scenarios.DOCS_QA: list[QA]` với `@dataclass QA(question: str, must: list[list[str]])` — câu hỏi tiếng Việt về tài liệu TIS; đạt khi với mỗi nhóm trong `must`, câu trả lời chứa ít nhất một chuỗi của nhóm (không phân biệt hoa thường). 10 câu, đáp án kiểm chứng bằng grep trên `/home/claude/data/tis_doc_2025_04` (ghi đường dẫn trang chứa đáp án trong comment).
  - `scenarios.check_qa(qa: QA, answer: str) -> tuple[bool, str]`.
  - `scenarios.BOOTLOADER_REQUESTS: list[str]` — 2 yêu cầu: (1) đọc repo, viết `docs/bootloader_design.md` (memory map, định dạng header ảnh, luồng cập nhật, chống mất điện), chưa viết code; (2) cài đặt theo thiết kế: driver W25Q qua SPI, module bootloader, linker script riêng cho bootloader và app, build kiểm tra.
  - `scenarios.check_bootloader(root: Path) -> list[str]` — danh sách lỗi (rỗng = đạt): có file thiết kế; có driver W25Q (đọc JEDEC ID 0x9F, read 0x03, page program 0x02, sector erase 0x20, wait busy SR1 bit0); có linker script bootloader với `FLASH ORIGIN = 0x08000000` và app có ORIGIN khác; có code nhảy app (đặt MSP + VTOR / `SCB->VTOR`); có kiểm tra CRC/hợp lệ ảnh; `devtools/build_w25q.sh <root>` biên dịch mọi `.c` ứng dụng + bootloader bằng arm-none-eabi-gcc không lỗi.
  - `devtools/relay.py` — CLI dev: `start-docs`, `start-code`, `step <replyfile>`, `ask <câu hỏi>` (yêu cầu tiếp theo trong cùng phiên), lưu trạng thái `/tmp/relay2/state.pkl`, in tin nhắn kế (JSON) và ghi `/tmp/relay2/next.txt`; dùng đúng `Agent` thật (auto-yes) với `fit_results`.
- [ ] **Step 1: Test** — `test_qa_answers_are_in_docs` (với mỗi QA, ít nhất một chuỗi mỗi nhóm `must` xuất hiện trong toàn văn tài liệu thật; skip nếu không có dữ liệu); `test_check_qa`; `test_check_bootloader_fails_on_original_repo`; `test_build_script_builds_original_repo` (skip nếu không có `arm-none-eabi-gcc`).
- [ ] **Step 2–4:** cài đặt, chạy → PASS. **Step 5: Commit** `test: real-world scenarios (docs QA, W25Q bootloader) and relay devtool`
