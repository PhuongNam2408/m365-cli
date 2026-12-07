"""Text-based tool protocol between the CLI and Microsoft 365 Copilot.

Copilot has no native tool calling, so we ask it to emit tool calls as plain
text blocks with [[...]] markers, which survive markdown rendering:

    [[TOOL edit_file]]
    path: src/main.c
    [[OLD]]
    int x = 1;
    [[NEW]]
    int x = 2;
    [[END]]

Scalar args are "key: value" lines right after the [[TOOL name]] line.
Multi-line args are sections introduced by [[CONTENT]], [[OLD]] or [[NEW]].
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SECTION_NAMES = ("CONTENT", "OLD", "NEW")

TOOL_START_RE = re.compile(r"^[ \t>`*]*\[\[\s*TOOL\s+([A-Za-z_][A-Za-z0-9_]*)\s*\]\][ \t`*]*$", re.M | re.I)
END_RE = re.compile(r"^[ \t>`*]*\[\[\s*END\s*\]\][ \t`*]*$", re.M | re.I)
SECTION_RE = re.compile(r"^[ \t]*\[\[\s*(CONTENT|OLD|NEW)\s*\]\][ \t]*$", re.I)
KV_RE = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]?(.*)$")


@dataclass
class ToolCall:
    name: str
    args: dict = field(default_factory=dict)
    raw: str = ""


@dataclass
class ParseResult:
    calls: list
    text: str          # the reply with tool blocks removed (Copilot's prose)
    errors: list       # human-readable parse problems


def _strip_fence_lines(lines: list) -> list:
    """Drop markdown code-fence lines that Copilot may wrap around sections."""
    out = list(lines)
    while out and out[0].strip().startswith(("```", "~~~")):
        out.pop(0)
    # a trailing fence is a wrapper's closing one only if the fences left are unpaired
    while out and out[-1].strip().startswith(("```", "~~~")):
        if sum(1 for x in out if x.strip().startswith(("```", "~~~"))) % 2 == 0:
            break
        out.pop()
    return out


VISIBLE_INDENT_RE = re.compile(r"^[·→]+", re.M)
INLINE_DOTS_RE = re.compile(r"·{2,}")


def decode_indent(text: str) -> str:
    """'····x' -> '    x', '→x' -> '\\tx' (only at the start of each line); inside a line only
    a run of two or more '·' becomes spaces (a lone '·' and '→' are kept)."""
    text = VISIBLE_INDENT_RE.sub(lambda m: m.group(0).replace("·", " ").replace("→", "\t"), text)
    return INLINE_DOTS_RE.sub(lambda m: " " * len(m.group(0)), text)


def _clean_value(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'`":
        v = v[1:-1]
    return v


def parse_reply(reply: str) -> ParseResult:
    reply = reply.replace("\r\n", "\n").replace("\u00a0", " ")
    calls, errors, prose_parts = [], [], []
    pos = 0
    while True:
        m = TOOL_START_RE.search(reply, pos)
        if not m:
            prose_parts.append(reply[pos:])
            break
        prose_parts.append(reply[pos:m.start()])
        end = END_RE.search(reply, m.end())
        next_start = TOOL_START_RE.search(reply, m.end())
        if not end or (next_start and next_start.start() < end.start()):
            errors.append(f"Khối [[TOOL {m.group(1)}]] thiếu dòng [[END]].")
            pos = m.end()
            continue
        body = reply[m.end():end.start()].strip("\n")
        call = ToolCall(name=m.group(1).lower(), raw=reply[m.start():end.end()])
        section, buf = None, []
        pairs = []   # repeated [[OLD]]/[[NEW]] pairs of one edit_file block

        def close_section():
            value = decode_indent("\n".join(_strip_fence_lines(buf)))
            key = section.lower()
            if key == "old":
                pairs.append([value, None])
            elif key == "new":
                if pairs and pairs[-1][1] is None:
                    pairs[-1][1] = value
                else:
                    pairs.append(["", value])
            if key not in call.args:   # old/new keep the first pair, for compatibility
                call.args[key] = value

        for line in body.split("\n"):
            sm = SECTION_RE.match(line)
            if sm:
                if section:
                    close_section()
                section, buf = sm.group(1).upper(), []
                continue
            if section:
                buf.append(line)
                continue
            if line.strip().startswith(("```", "~~~")) or not line.strip():
                continue
            km = KV_RE.match(line)
            if km:
                call.args[km.group(1)] = _clean_value(km.group(2))
            else:
                errors.append(f"[[TOOL {call.name}]]: không hiểu dòng: {line.strip()[:80]}")
        if section:
            close_section()
        if len(pairs) > 1 and any(n is None for _, n in pairs):
            bad = [i for i, (_, n) in enumerate(pairs, 1) if n is None]
            errors.append(f"[[TOOL {call.name}]]: [[OLD]] thứ {', '.join(map(str, bad))} thiếu [[NEW]] đi kèm; "
                          "khối này chưa được chạy, hãy gửi lại đủ cặp [[OLD]]/[[NEW]].")
            pos = end.end()
            continue
        if len(pairs) > 1:
            call.args["edits"] = [(o, n or "") for o, n in pairs]
        calls.append(call)
        pos = end.end()
    text = "".join(prose_parts)
    # remove empty fences left over after cutting tool blocks out
    text = re.sub(r"```[a-zA-Z]*\s*```", "", text)
    return ParseResult(calls=calls, text=text.strip(), errors=errors)


def format_result(name: str, body: str, ok: bool = True) -> str:
    status = "OK" if ok else "ERROR"
    return f"[[RESULT {name} {status}]]\n{body}\n[[/RESULT]]"


SYSTEM_PROMPT = """\
Bạn đang đóng vai một trợ lý lập trình chạy trong terminal trên máy của tôi (giống Claude Code). \
Bạn KHÔNG tự truy cập được máy tôi, nhưng một chương trình trung gian sẽ thực hiện công cụ thay bạn \
và gửi kết quả lại. Thư mục làm việc: {cwd} (hệ điều hành: {os_name}, shell: {shell}).

CÁCH GỌI CÔNG CỤ: viết đúng các khối sau, mỗi khối đặt trong một code block riêng, \
dòng đầu là [[TOOL tên]], dòng cuối là [[END]]. Mỗi code block phải mở bằng ``` ở ĐẦU DÒNG \
(không có chữ nào trước ```) và đóng bằng ``` ở đầu dòng. Không dùng ````. Nếu nội dung file có dòng ``` \
(ví dụ file Markdown có khối code), hãy dùng ~~~ thay cho ``` bên trong nội dung. \
Đường dẫn là tương đối so với thư mục làm việc.

[[TOOL list_dir]]
path: .
depth: 2
[[END]]

[[TOOL read_file]]
path: src/main.c
start: 1
end: 200
[[END]]

[[TOOL search]]
pattern: GprsMgr_Init
glob: *.c
context: 3
[[END]]
(pattern là biểu thức chính quy Python; glob và context (số dòng xung quanh) không bắt buộc. \
Kết quả search đã có thụt lề nên có thể edit_file ngay mà không cần read_file lại.)

[[TOOL write_file]]
path: notes/todo.txt
[[CONTENT]]
toàn bộ nội dung file
[[END]]

[[TOOL edit_file]]
path: src/main.c
[[OLD]]
····return 0;
}
[[NEW]]
····return 1;
}
[[END]]

[[TOOL run_command]]
command: git status
timeout: 120
[[END]]

[[TOOL remember]]
text: Dùng UART2 cho modem, baud 115200
[[END]]
(remember: lưu một ý ngắn vào bộ nhớ dự án (MEMORY.md) để các chat sau còn nhớ. Gọi khi tôi bảo "nhớ ..." \
hoặc khi bạn phát hiện một quy ước/quyết định quan trọng của dự án; mỗi lần một ý, không lưu bí mật hay mật khẩu.)

{agent}{skills}{tasks}{store}QUY TẮC:
1. Khi cần thông tin về code, hãy gọi công cụ thay vì đoán. Mỗi lượt trao đổi rất chậm, nên hãy GỘP \
nhiều công cụ vào cùng một lần trả lời (ví dụ đọc nhiều file một lúc, hoặc sửa file rồi chạy lệnh kiểm tra ngay).
2. Sau khi gọi công cụ thì DỪNG lại, không viết thêm và không bịa kết quả; tôi sẽ gửi kết quả dạng [[RESULT ...]].
3. Khung chat làm mất khoảng trắng, nên thụt lề đầu dòng VÀ mọi chuỗi từ hai dấu cách trở lên trong một dòng \
(căn cột trước chú thích, giá trị của #define, bảng) được hiển thị bằng '·' (mỗi '·' = 1 dấu cách); \
tab ở đầu dòng là '→'; một dấu cách đơn giữa các từ thì viết bình thường. \
Trong [[CONTENT]], [[OLD]], [[NEW]] LUÔN viết khoảng trắng bằng đúng các ký tự đó.
3b. read_file trả về mỗi dòng dạng "12| nội dung"; [[OLD]] và [[NEW]] KHÔNG được chứa phần "12| " đó.
4. [[OLD]] phải xuất hiện đúng một lần trong file; nếu cần, lấy thêm vài dòng xung quanh cho duy nhất.
5. Ưu tiên edit_file cho thay đổi nhỏ; chỉ dùng write_file để tạo file mới hoặc viết lại toàn bộ. \
Nhiều chỗ sửa trong cùng một file thì lặp [[OLD]]/[[NEW]] trong MỘT khối edit_file ([[OLD]] a [[NEW]] b [[OLD]] c [[NEW]] d [[END]]); \
các cặp áp dụng lần lượt và chỉ được ghi nếu tất cả đều khớp.
6. Khi đã xong việc và không cần công cụ nữa, trả lời bình thường, KHÔNG kèm khối [[TOOL]].
7. Trả lời bằng tiếng Việt. Câu trả lời cuối cùng (khi không còn công cụ) chỉ cần 1-4 câu tóm tắt.

{env}{docs}{memory}YÊU CẦU ĐẦU TIÊN CỦA TÔI:
{request}\
"""

SKILLS_PROMPT = """\
[[TOOL skill]]
name: systematic-debugging
file: reference.md
start: 1
[[END]]
(skill: đọc hướng dẫn của một skill; file (file phụ) và start (dòng bắt đầu, khi kết quả báo "còn tiếp") không bắt buộc.)

KỸ NĂNG (skill có sẵn):
{list}
Trước khi làm, nếu có skill phù hợp (dù chỉ 1%), gọi skill để đọc rồi làm theo; \
skill quy trình (brainstorming, systematic-debugging) trước skill kỹ thuật.

"""
SKILLS_SECTION_CHARS = 3000

TASKS_PROMPT = """\
[[TOOL todo]]
action: add
[[CONTENT]]
đọc mã nguồn
viết test
[[END]]

[[TOOL todo]]
action: done
id: 1
[[END]]
(todo: danh sách việc của phiên. action: add (mỗi dòng trong [[CONTENT]] là một việc, hoặc title: ...; note không bắt buộc), \
start (đang làm), done (xong), block (bị chặn), update (đổi title/note), list, clear (xóa hết; id: done chỉ xóa việc đã xong); \
start/done/block/update cần id. Với việc nhiều bước, hãy lập danh sách rồi cập nhật khi làm; mỗi lúc chỉ một việc đang làm.)

"""

STORE_PROMPT = (
    "KHO DỰ ÁN (đường dẫn ảo m365:, dùng được trong read_file, write_file, edit_file, list_dir, search): "
    "plan lưu ở m365:plans/<ngày>-<tên>.md, spec ở m365:specs/, skill của dự án ở m365:skills/<tên>/SKILL.md. "
    "Đọc được mọi thứ trong m365: (kể cả log phiên cũ m365:sessions/); chỉ ghi được dưới plans/, specs/, skills/ "
    "(MEMORY.md qua remember, danh sách việc qua todo). "
    "KHÔNG tạo thư mục trạng thái (copilot_memory, .m365...) trong thư mục dự án.\n\n")

AGENT_PROMPT = """\
[[TOOL agent]]
description: tìm nơi khởi tạo modem
[[CONTENT]]
Tìm trong src/ nơi modem được khởi tạo và cho biết tên hàm cùng file.
[[END]]
(agent: giao một việc độc lập cho subagent (một tab Copilot riêng, có đủ công cụ như bạn, tối đa 30 lượt); \
description là tiêu đề ngắn, [[CONTENT]] là yêu cầu ĐẦY ĐỦ và tự đủ ý (subagent không thấy cuộc trò chuyện này). \
Bạn nhận lại câu trả lời cuối của subagent. Chỉ dùng cho việc tách rời, tốn nhiều lượt (khảo sát, tìm kiếm rộng); \
mỗi lần gọi mất thêm thời gian.)

"""

FORMAT_REMINDER = (
    "Có lỗi định dạng khi đọc lệnh công cụ của bạn:\n{errors}\n"
    "Hãy gửi lại đúng định dạng: dòng [[TOOL tên]], các dòng 'khóa: giá trị', "
    "các mục [[CONTENT]]/[[OLD]]/[[NEW]] nếu cần, và kết thúc bằng dòng [[END]]. "
    "Mỗi khối mở và đóng bằng ``` ở đầu dòng; trong nội dung dùng ~~~ thay cho ```."
)

MANGLED_REMINDER = (
    "Câu trả lời vừa rồi bị khung chat hiển thị sai: các khối công cụ bị dính thành một dòng nên tôi "
    "không đọc được và CHƯA thực hiện gì. Hãy gửi lại đúng các khối đó: mỗi khối nằm trong một code block "
    "mở bằng ``` ở ĐẦU DÒNG (không có chữ nào đứng trước ```), đóng bằng ``` ở đầu dòng; không dùng ```` ; "
    "nếu nội dung file có dòng ``` (ví dụ Markdown có khối code) thì trong nội dung dùng ~~~ thay cho ```. "
    "Nếu cần ghi nhiều file lớn, chia ra nhiều lượt, mỗi lượt tối đa khoảng 2-3 file."
)

ESCAPED_MARKER_RE = re.compile(r"\\\[TOOL|\\\[\\\[(?:CONTENT|END|OLD|NEW)")
INLINE_CODE_RE = re.compile(r"(?<!`)`[^`\n]+`(?!`)")
MARKER_RE = re.compile(r"\[\[TOOL |\[\[END\]\]")


def looks_mangled(reply: str) -> bool:
    """True when a reply that held no parsable tool call looks like a tool call the chat UI garbled:
    markdown-escaped markers, markers in the middle of a line, or TOOL and END on the same line."""
    if ESCAPED_MARKER_RE.search(reply):
        return True
    text = INLINE_CODE_RE.sub("", reply.replace("\r\n", "\n"))
    has_end = "[[END]]" in text
    for line in text.split("\n"):
        if "[[TOOL" in line and "[[END]]" in line:
            return True
        for m in MARKER_RE.finditer(line if has_end else ""):
            if line[:m.start()].strip(" \t"):
                return True
    return False


DOCS_PROMPT = """\
TÀI LIỆU: tôi đã đính kèm bộ tài liệu đã được lập chỉ mục sẵn (chương trình trung gian tìm kiếm giúp bạn):
{collections}
Có thêm hai công cụ, dùng cùng cách gọi như trên:

[[TOOL doc_search]]
query: remove-volatile option
k: 6
path: howtos
[[END]]

[[TOOL doc_read]]
id: 0:1532
neighbors: 1
[[END]]
(doc_search: k là số kết quả, tối đa 10; path không bắt buộc, chỉ tìm trong file/thư mục có đường dẫn bắt đầu như vậy. \
Mỗi kết quả có dạng "[id] nguồn # tiêu đề" kèm đoạn trích. doc_read: đọc toàn văn đoạn có id đó, \
neighbors (tối đa 3) lấy thêm các đoạn liền trước và sau.)

QUY TẮC VỀ TÀI LIỆU:
D1. Truy vấn doc_search bằng TỪ KHÓA tiếng Anh hoặc định danh đúng như viết trong tài liệu (tên tùy chọn, mã lỗi, tên hàm), \
không dùng câu hỏi dài; tìm theo từ khóa, không theo nghĩa.
D2. Mỗi lượt hãy GỘP 2-4 truy vấn doc_search khác nhau (từ đồng nghĩa, tên khác của cùng khái niệm) trong cùng một lần trả lời.
D3. Khi đoạn trích chưa đủ để trả lời chắc chắn, gọi doc_read (có thể thêm neighbors) rồi mới kết luận.
D4. Trả lời kèm nguồn dạng (nguồn: <source> # <heading>) cho từng ý lấy từ tài liệu.
D5. Nếu không tìm thấy trong tài liệu thì nói rõ là không tìm thấy, đừng bịa.

"""


HANDOFF_PROMPT = (
    "Cuộc chat này đã dài nên tôi sẽ chuyển sang cuộc chat mới. Hãy viết BẢN TÓM TẮT BÀN GIAO "
    "tối đa 2.500 ký tự, bằng tiếng Việt, gồm: (1) mục tiêu hiện tại của tôi; (2) các file đã sửa hoặc tạo "
    "(đường dẫn + thay đổi chính); (3) các quyết định quan trọng và lý do; (4) việc còn dở / bước tiếp theo. "
    "KHÔNG dùng khối [[TOOL]] và không gọi công cụ; chỉ viết bản tóm tắt."
)

HANDOFF_INTRO = (
    "Đây là cuộc chat MỚI, tiếp nối một cuộc chat trước đó đã quá dài. Bản tóm tắt bàn giao của cuộc chat trước:\n"
    "-----\n"
)
