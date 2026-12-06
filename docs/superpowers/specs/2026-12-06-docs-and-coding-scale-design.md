# copilot-cli v2 — đọc tài liệu lớn + coding quy mô module — Thiết kế

Ngày: 2026-12-06. Người dùng (Phương Nam) đã bỏ qua bước duyệt ("cứ làm, tự tung tự tác") và đang ngủ;
các quyết định dưới đây là của Claude, ghi lại để anh xem khi dậy.

## Mục đích

Hai kịch bản thật người dùng yêu cầu, chạy bằng Copilot thật (Opus 5.5):

1. **Coding quy mô module trên repo có sẵn**: `W25Q_Test_Lib` (GD32F303VET6, Eclipse/GD32 Embedded Builder,
   không có git) — thiết kế kiến trúc rồi viết code tích hợp **bootloader dùng external flash W25Q**.
2. **Đọc lượng tài liệu lớn**: `tis_doc_2025_04` (tài liệu TrustInSoft Analyzer, Sphinx HTML: 586 trang,
   2 PDF, ~10,6 triệu ký tự) rồi trả lời ~10 câu hỏi liên tiếp, mượt, có dẫn nguồn.

## Ràng buộc đã đo được

- Copilot web: ~15.000 ký tự/tin nhắn gửi đi là an toàn; mỗi lượt Copilot ~5–12 s.
- Không thể gửi 10,6M ký tự cho Copilot → phải **tìm kiếm cục bộ (retrieval)**; Copilot tự đặt câu truy vấn.
- Câu hỏi của người dùng bằng tiếng Việt, tài liệu tiếng Anh → Copilot phải truy vấn bằng từ khóa tiếng Anh.
- `single-page.html` (2,8M ký tự) là bản gộp các trang khác; `_downloads/*.tar.gz.html` là danh sách file
  (2,7M ký tự) → phải loại trùng / bỏ file quá lớn.
- Máy công ty: Windows, Python có sẵn, không chắc có internet cho pip → chỉ phụ thuộc thư viện chuẩn;
  `pypdf` là tùy chọn (thiếu thì bỏ qua PDF, báo rõ).
- Repo GD32: CRLF/LF lẫn lộn, thụt lề tab/space, file lớn (`gd32f30x.h` ~ hàng nghìn dòng).

## Các cách đã cân nhắc (tài liệu)

| Cách | Ưu | Nhược |
|---|---|---|
| A. Upload file lên Copilot (nút đính kèm) | Copilot tự đọc | Giới hạn số file/dung lượng, 586 file không khả thi, phải tự động hóa UI upload |
| **B. Chỉ mục BM25 cục bộ + công cụ `doc_search`/`doc_read` (chọn)** | Không giới hạn kích thước, nhanh, chỉ dùng thư viện chuẩn, có dẫn nguồn | Chất lượng phụ thuộc câu truy vấn của Copilot |
| C. Embedding/vector | Tìm theo nghĩa, đa ngôn ngữ | Cần model + thư viện nặng, không chạy được offline trên máy công ty |

## Thiết kế

### 1. `copilot_cli/docs.py` — chỉ mục tài liệu
- Trích văn bản: HTML (ưu tiên `[role=main]`/`<main>`; bỏ script/style/nav/aside/footer/header, các phần tử
  có class chứa `sidebar`, `headerlink`, `navbar`; giữ xuống dòng trong `<pre>`; chia section theo h1–h4),
  Markdown/RST/TXT (theo heading), PDF (pypdf, mỗi trang một section), DOCX (zip + XML, heading theo style).
- Chunk ≤ 1.800 ký tự theo ranh giới đoạn; loại chunk trùng (sha1 văn bản chuẩn hóa); xử lý file nhỏ trước
  để bản gộp bị loại trùng; bỏ file có > 1.000.000 ký tự văn bản (ghi vào danh sách bỏ qua).
- BM25 (k1=1.2, b=0.75), token hóa giữ định danh code (`-val`, `__tis_volatile`, `tis_config.json`) và
  tách thêm thành phần; từ trong tiêu đề/heading được tính trọng số ×3.
- Cache trên đĩa (`<app>/.copilot-cli-cache/`), khóa theo đường dẫn gốc + manifest (path,size,mtime).

### 2. Công cụ mới cho Copilot
- `doc_search` (query, k≤10, path) → các hit: `id`, nguồn `bộ/đường/dẫn.html#Heading`, đoạn trích ~500 ký tự.
- `doc_read` (id, neighbors 0–3) → toàn văn chunk + chunk liền kề cùng file.
- `read_file` đọc được `.html/.pdf/.docx` (trả văn bản đã trích).
- Prompt hệ thống có mục "TÀI LIỆU" (chỉ khi có tài liệu): danh sách bộ tài liệu, quy tắc: truy vấn bằng
  tiếng Anh, nhiều truy vấn/lượt, trả lời có trích nguồn, nói rõ khi tài liệu không có.
- CLI: `--docs <thư mục>` (lặp lại được), `/docs add <thư mục>`, `/docs` (thống kê), config `"docs": []`.

### 3. Ngân sách tin nhắn & file lớn
- `read_file` cắt ở ranh giới dòng khi vượt ngân sách (không cắt giữa), báo "đọc tiếp bằng start: N".
- Nhiều kết quả công cụ trong một lượt: chia ngân sách công bằng (water-filling), mỗi kết quả cắt ở ranh giới dòng.
- `edit_file` nhận nhiều cặp `[[OLD]]/[[NEW]]` trong một khối, áp dụng nguyên tử (tất cả hoặc không gì).

### 4. Phiên dài & lỗi Copilot
- Nhận diện câu trả lời lỗi của Copilot (mẫu trong `selectors.json > error_patterns`, Anh + Việt) → chờ 5 s,
  gửi lại một lần; vẫn lỗi thì báo người dùng.
- Tự "bàn giao": khi chat hiện tại vượt `max_chat_chars` (mặc định 250.000 ký tự đã gửi) hoặc `max_chat_turns`
  (mặc định 60), trước yêu cầu tiếp theo: xin Copilot tóm tắt phiên → mở chat mới → gửi prompt hệ thống +
  tóm tắt + yêu cầu. Lệnh `/compact` làm việc này thủ công.

### 5. Kiểm thử
- Offline (unittest): extractor, chunk, BM25, cache, công cụ mới, ngân sách, multi-edit, retry, bàn giao.
- Kịch bản thật (relay qua trình duyệt) `scenarios`: (a) bootloader W25Q — kiểm tra bằng build thật với
  `arm-none-eabi-gcc` + soát thiết kế; (b) 10 câu hỏi TIS — đáp án kiểm chứng bằng grep tài liệu.

## Không làm
- Upload file lên Copilot, vector search, flash/chạy firmware trên phần cứng thật.
