"""User input helpers: pasted blocks, @file mentions, splitting long messages (no I/O but reading mentioned files)."""
from __future__ import annotations

import re
from typing import Callable

from .tools import ToolError, Workspace

BLOCK_MARK = '"""'
_TRAIL = ".,;:!?)]}'\""
_MENTION = re.compile(r'(?<![\w.@])@(?:"([^"\n]+)"|([^\s"@]+))')


def read_block(read_line: Callable[[str], str], first: str) -> str:
    """`first` is the first line already read. A line of just three double quotes opens a pasted block that
    runs until another such line; otherwise a trailing backslash continues the message on the next line."""
    if first.strip() == BLOCK_MARK:
        lines = []
        while True:
            try:
                line = read_line("… ")
            except EOFError:
                break
            if line.strip() == BLOCK_MARK:
                break
            lines.append(line)
        return "\n".join(lines)
    lines = []
    line = first
    while line.endswith("\\"):
        lines.append(line[:-1])
        line = read_line("… ")
    lines.append(line)
    return "\n".join(lines)


def _read_mention(ws: Workspace, path: str, per_file: int) -> str:
    try:
        p = ws.resolve_read(path)
    except ToolError as ex:
        raise ValueError(str(ex))
    if not p.is_file():
        raise ValueError("không tìm thấy file")
    size = p.stat().st_size
    with open(p, "rb") as f:
        data = f.read(per_file * 4 + 1)
    if b"\0" in data[:8192]:
        raise ValueError("file nhị phân, bỏ qua")
    lines = 0
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            lines += chunk.count(b"\n")
    if size and not data.endswith(b"\n") and size <= len(data):
        lines += 1
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")    # a Windows file's CRLF: plain lines
    if len(text) > per_file or size > len(data):
        text = text[:per_file] + f"\n(đã cắt: chỉ gửi {per_file} ký tự đầu của file; dùng read_file để đọc tiếp)"
    return f"\n--- @{path} ({lines} dòng) ---\n{text}\n--- hết @{path} ---\n"


def expand_mentions(text: str, ws: Workspace, per_file: int = 20000) -> tuple[str, list[str]]:
    """Replace each @path (or @"a b.txt") by the file's content. Returns (text, warnings); a token that cannot be
    read (outside the workspace, missing, binary) is kept unchanged with a warning."""
    warnings: list[str] = []

    def sub(m: "re.Match[str]") -> str:
        if m.group(1) is not None:
            path, rest = m.group(1), ""
        else:
            raw = m.group(2)
            path = raw.rstrip(_TRAIL)
            rest = raw[len(path):]
        if not path:
            return m.group(0)
        try:
            block = _read_mention(ws, path, per_file)
        except (ValueError, OSError) as ex:
            warnings.append(f"@{path}: {ex}")
            return m.group(0)
        return block + rest

    return _MENTION.sub(sub, text), warnings


def make_recap(text: str) -> str:
    """The request on one line; a long one is shortened to its first 400 and last 200 chars."""
    one = " ".join(text.split())
    if len(one) > 600:
        one = one[:400] + " … " + one[-200:]
    return one


def part_prefix(i: int, n: int, recap: str = "") -> str:
    if i == n:
        if recap:
            return f"[PHẦN {n}/{n} — đây là phần cuối. Nhắc lại yêu cầu gốc: «{recap}» — hãy thực hiện yêu cầu]\n"
        return f"[PHẦN {n}/{n} — đây là phần cuối, hãy thực hiện yêu cầu]\n"
    return f'[PHẦN {i}/{n} — chỉ ghi nhận, CHƯA trả lời; trả lời đúng một câu "Đã nhận phần {i}/{n}"]\n'


def _chunks(text: str, cap: int) -> list[str]:
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if len(cur) + len(line) <= cap:
            cur += line
            continue
        if cur:
            out.append(cur)
            cur = ""
        while len(line) > cap:          # a single line longer than a part: hard split
            out.append(line[:cap])
            line = line[cap:]
        cur = line
    if cur:
        out.append(cur)
    return out


def split_message(text: str, budget: int, recap: str = "", lead: int = 0) -> list[str]:
    """Parts of at most `budget` chars (prefix included); bodies concatenate back to `text`. The last prefix
    restates `recap` when given. `lead` = number of parts sent before these (numbering only); with lead > 0
    even a text that fits gets a prefix."""
    if len(text) <= budget and not lead:
        return [text]
    n = 1 if lead else 2
    while True:
        t = n + lead
        longest = max(len(part_prefix(t - 1, t)), len(part_prefix(t, t, recap)))
        cap = budget - longest
        if cap < 1:
            raise ValueError("budget too small to split")
        chunks = _chunks(text, cap) or [""]
        if len(chunks) <= n:
            n = len(chunks)
            break
        n = len(chunks)
    t = n + lead
    return [part_prefix(i + lead, t, recap) + body for i, body in enumerate(chunks, 1)]
