"""Local tools that Copilot can ask the CLI to run inside the workspace."""
from __future__ import annotations

import difflib
import fnmatch
import locale
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths
from .proctree import kill_tree, popen_group
from .protocol import decode_indent

ERROR_LINE_RE = re.compile(r"(?i:\berror\b|\bfatal\b|undefined reference|multiple definition|no such file|cannot find|ld returned)|FAILED:|\*\*\*|Error \d+")

ENCODINGS = ("utf-8", "cp932", "cp1258", "latin-1")
STORE_PREFIX = "m365:"
STORE_WRITABLE = ("plans", "specs", "skills")   # the only store folders Copilot may write
SKIP_DIRS = {".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vs"}
MAX_SEARCH_FILE_BYTES = 2_000_000
DOC_SUFFIXES = (".html", ".htm", ".pdf", ".docx")


class ToolError(Exception):
    pass


@dataclass
class TextFile:
    text: str        # content with "\n" newlines
    encoding: str
    newline: str     # "\r\n" or "\n"
    bom: bool


def read_text(path: Path) -> TextFile:
    data = path.read_bytes()
    if b"\x00" in data[:8000]:
        raise ToolError(f"{path.name} có vẻ là file nhị phân, không đọc được dạng văn bản.")
    bom = data.startswith(b"\xef\xbb\xbf")
    if bom:
        data = data[3:]
    for enc in ENCODINGS:
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    newline = "\r\n" if "\r\n" in text else "\n"
    return TextFile(text.replace("\r\n", "\n"), enc, newline, bom)


def write_text(path: Path, tf: TextFile) -> None:
    data = tf.text.replace("\n", tf.newline).encode(tf.encoding)
    if tf.bom:
        data = b"\xef\xbb\xbf" + data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def unified_diff(old: str, new: str, name: str, context: int = 3) -> str:
    return "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile=f"a/{name}", tofile=f"b/{name}", n=context))


LINE_NO_RE = re.compile(r"^\s*\d+\| ?", re.M)
INDENT_RE = re.compile(r"^[ \t]+")
INLINE_SPACES_RE = re.compile(r" {2,}")


def show_indent(line: str) -> str:
    """The Copilot web chat collapses whitespace, so leading indentation is sent as
    visible characters: '·' = one space, '→' = one tab. protocol.decode_indent reverses it."""
    m = INDENT_RE.match(line)
    head = m.group(0).replace(" ", "·").replace("\t", "→") if m else ""
    rest = line[m.end():] if m else line
    return head + INLINE_SPACES_RE.sub(lambda r: "·" * len(r.group(0)), rest)


class _PipeReader:
    """Daemon thread that reads a pipe to EOF into a list it owns; data() is what was read so far."""

    def __init__(self, pipe):
        self.chunks: list = []
        self.done = threading.Event()
        self._pipe = pipe          # keeps the fd alive as long as the thread: no hidden close while a read blocks
        self._fd = pipe.fileno()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            while True:
                chunk = os.read(self._fd, 65536)
                if not chunk:
                    break
                self.chunks.append(chunk)
        except (OSError, ValueError):
            pass
        finally:
            self.done.set()

    def data(self) -> bytes:
        return b"".join(list(self.chunks))


WAIT_SLICE = 0.25      # run_command waits in slices: on Windows Popen.wait is not woken by Ctrl+C, so the handler
                       # (StopOnCtrlC raises KeyboardInterrupt while a command runs) runs within a slice
_running = 0           # run_command calls in progress (main thread; a subagent's run in the parent's thread)


def command_running() -> bool:
    """A run_command is waiting for its command now: Ctrl+C must stop it (and its whole tree) at once."""
    return _running > 0


def _join_readers(readers, seconds: float) -> None:
    """Wait for the readers to reach EOF, for at most `seconds` in all."""
    end = time.monotonic() + seconds
    for r in readers:
        r.done.wait(max(0.0, end - time.monotonic()))


def _wait_until(proc, deadline: float) -> bool:
    """Wait for proc to end by `deadline` (time.monotonic()), in WAIT_SLICE steps so that a Ctrl+C is handled
    within one step on every OS. False when the deadline passed first."""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            proc.wait(timeout=min(WAIT_SLICE, left))
            return True
        except subprocess.TimeoutExpired:
            continue


class Workspace:
    def __init__(self, root: str, shell: str = "auto", max_output: int = 12000,
                 read_roots: list | None = None, env: dict | None = None, store: Path | None = None):
        self.store = Path(store).resolve() if store is not None else None   # project store (m365: paths)
        self.env = env          # environment for run_command (None = this process's)
        self.root = Path(root).resolve()
        self.read_roots = [Path(r).resolve() for r in (read_roots or []) if r]
        self.max_output = max_output
        if shell == "auto":
            shell = "powershell" if os.name == "nt" else "bash"
        self.shell = shell

    # ---------- helpers ----------
    @staticmethod
    def is_store_path(rel: str) -> bool:
        return isinstance(rel, str) and rel[:len(STORE_PREFIX)].lower() == STORE_PREFIX

    def _store_path(self, rel: str, write: bool) -> Path:
        """m365:<path> -> inside the project store. Reads: anything in the store; writes: only plans/ specs/ skills/."""
        if self.store is None:
            raise ToolError(f"Đường dẫn '{rel}': phiên này không có kho dự án (m365:).")
        sub = rel[len(STORE_PREFIX):].strip().replace("\\", "/")
        if sub.startswith("/") or re.match(r"^[A-Za-z]:", sub):
            raise ToolError(f"Đường dẫn '{rel}': sau m365: chỉ được dùng đường dẫn tương đối trong kho dự án.")
        parts = [x for x in sub.split("/") if x not in ("", ".")]
        if ".." in parts:
            raise ToolError(f"Đường dẫn '{rel}': không được dùng '..' để thoát ra ngoài kho dự án.")
        if any(":" in x for x in parts):   # C:x, C:/x inside a path: older pathlib drops what precedes it
            raise ToolError(f"Đường dẫn '{rel}': không được có dấu ':' sau m365:.")
        if write and (len(parts) < 2 or parts[0] not in STORE_WRITABLE):
            raise ToolError(f"Không được ghi '{rel}': chỉ ghi được file dưới "
                            + ", ".join(f"m365:{d}/" for d in STORE_WRITABLE)
                            + " (MEMORY.md qua remember/forget, danh sách việc qua todo).")
        p = self.store.joinpath(*parts).resolve()
        limit = (self.store / parts[0]).resolve() if write else self.store
        if p != limit and limit not in p.parents:
            raise ToolError(f"Đường dẫn '{rel}' trỏ ra ngoài vùng cho phép của kho dự án, bị chặn.")
        return p

    @staticmethod
    def _refuse_user_dir(rel: str, p: Path) -> None:
        ud = paths.user_dir().resolve()
        if p == ud or ud in p.parents:
            raise ToolError(f"Đường dẫn '{rel}' nằm trong thư mục dữ liệu của m365-cli ({ud}); "
                            "hãy dùng đường dẫn m365: (m365:plans/..., m365:specs/..., m365:skills/...).")

    def resolve(self, rel: str) -> Path:
        if not rel:
            raise ToolError("Thiếu tham số path.")
        if self.is_store_path(rel):
            return self._store_path(rel, write=True)
        p = Path(rel)
        if not p.is_absolute():
            p = self.root / p
        p = p.resolve()
        if p != self.root and self.root not in p.parents:
            raise ToolError(f"Đường dẫn '{rel}' nằm ngoài thư mục làm việc, bị chặn.")
        self._refuse_user_dir(rel, p)
        return p

    def resolve_read(self, rel: str) -> Path:
        """Like resolve, but an absolute path inside a read-only reference root is accepted too,
        and m365: paths may point at anything in the project store."""
        if rel and self.is_store_path(rel):
            return self._store_path(rel, write=False)
        try:
            return self.resolve(rel)
        except ToolError:
            if rel and self.read_roots and Path(rel).is_absolute():
                p = Path(rel).resolve()
                if any(p == r or r in p.parents for r in self.read_roots):
                    self._refuse_user_dir(rel, p)      # a read root holding ~/.m365 must not open other stores
                    return p
                raise ToolError(f"Đường dẫn '{rel}' nằm ngoài thư mục làm việc và các thư mục tham chiếu "
                                f"({', '.join(str(r) for r in self.read_roots)}), bị chặn.")
            raise

    def rel(self, p: Path) -> str:
        if self.store is not None and (p == self.store or self.store in p.parents):
            return STORE_PREFIX + (p.relative_to(self.store).as_posix() if p != self.store else "")
        if p != self.root and self.root not in p.parents:
            return p.as_posix()   # inside a read-only reference root: show the absolute path
        return p.relative_to(self.root).as_posix() or "."

    def truncate(self, s: str, limit: int | None = None) -> str:
        limit = limit or self.max_output
        if len(s) <= limit:
            return s
        head = s[: limit * 2 // 3]
        tail = s[-limit // 3:]
        return f"{head}\n... [đã cắt {len(s) - len(head) - len(tail)} ký tự] ...\n{tail}"

    # ---------- read-only tools ----------
    def list_dir(self, path: str = ".", depth: str | int = 2) -> str:
        base = self.resolve_read(path or ".")
        if not base.is_dir():
            raise ToolError(f"'{path}' không phải thư mục.")
        depth = max(1, min(int(depth or 2), 6))
        ud = paths.user_dir().resolve()
        # one full relative path per line: the chat UI collapses indentation, so no tree drawing
        lines = []
        for dirpath, dirnames, filenames in os.walk(base):
            d = Path(dirpath)
            level = len(d.relative_to(base).parts)
            dirnames[:] = sorted(x for x in dirnames if x not in SKIP_DIRS and d / x != ud)   # never into ~/.m365
            if level + 1 >= depth:
                for x in dirnames:
                    lines.append(self.rel(d / x) + "/ (chưa liệt kê)")
                dirnames[:] = []
            for f in sorted(filenames):
                lines.append(self.rel(d / f))
                if len(lines) >= 800:
                    lines.append("... (quá nhiều file, hãy liệt kê thư mục con cụ thể hơn)")
                    return "\n".join(lines)
        return "\n".join(lines) or "(thư mục trống)"

    def read_file(self, path: str, start: str | int = 1, end: str | int | None = None) -> str:
        p = self.resolve_read(path)
        if not p.is_file():
            raise ToolError(f"Không tìm thấy file '{path}'.")
        kind = p.suffix.lower()
        extracted = kind in DOC_SUFFIXES
        if extracted:
            lines = self._extracted_lines(p)
        else:
            text = read_text(p).text
            lines = text.split("\n")
            if text.endswith("\n"):
                lines.pop()
        total = len(lines)
        if total == 0:
            return f"[{self.rel(p)}: file rỗng]"
        s = max(1, int(start or 1))
        e = min(total, int(end) if end else s + 399)
        if s > total:
            raise ToolError(f"start={s} vượt quá tổng {total} dòng của {path}.")
        what = f"văn bản trích từ {kind[1:].upper()}, " if extracted else ""
        head_room = len(self.rel(p)) + len(what) + 120   # the note line, with margin
        budget = max(200, self.max_output - head_room)
        rows, used, long_line = [], 0, None
        for i in range(s, e + 1):
            row = f"{i}| {show_indent(lines[i - 1])}"
            if used + len(row) + 1 > budget:
                if not rows:   # a single line longer than the budget: keep its head
                    rows.append(row[:budget])
                    e = long_line = i
                else:
                    e = i - 1
                break
            rows.append(row)
            used += len(row) + 1
        note = f"[{self.rel(p)}: {what}dòng {s}-{e} / tổng {total} dòng]"
        if long_line:
            note += f" (dòng {long_line} bị cắt vì quá dài)"
        if e < total:
            note += f" — còn tiếp, đọc tiếp bằng start: {e + 1}"
        return f"{note}\n" + "\n".join(rows)

    def _extracted_lines(self, p: Path) -> list:
        from .docs import DocError, extract_sections
        try:
            sections = extract_sections(p)
        except DocError as ex:
            raise ToolError(str(ex))
        lines = []
        for sec in sections:
            if sec.heading:
                lines.append("## " + sec.heading)
            lines.extend(sec.text.split("\n"))
        return lines

    def search(self, pattern: str, glob: str = "", path: str = ".", context: str | int = 0) -> str:
        """grep-like: 'file:line: text' for hits, 'file-line- text' for context lines.
        Indentation is shown with the visible markers so Copilot can edit straight from the results."""
        if not pattern:
            raise ToolError("Thiếu tham số pattern.")
        try:
            rx = re.compile(pattern)
        except re.error as ex:
            raise ToolError(f"Biểu thức chính quy không hợp lệ: {ex}")
        ctx = max(0, min(int(context or 0), 10))
        base = self.resolve_read(path or ".")
        files = [base] if base.is_file() else None
        out, hits = [], 0
        ud = paths.user_dir().resolve()
        walker = ((str(base.parent), [], [base.name]),) if files else os.walk(base)
        for dirpath, dirnames, filenames in walker:
            dirnames[:] = sorted(x for x in dirnames if x not in SKIP_DIRS and Path(dirpath) / x != ud)
            for f in sorted(filenames):
                if glob and not fnmatch.fnmatch(f, glob):
                    continue
                fp = Path(dirpath) / f
                try:
                    if fp.stat().st_size > MAX_SEARCH_FILE_BYTES:
                        continue
                    text = read_text(fp).text
                except (ToolError, OSError):
                    continue
                lines = text.split("\n")
                if text.endswith("\n"):
                    lines.pop()
                rel = self.rel(fp)
                matched = [i for i, line in enumerate(lines) if rx.search(line)]
                if not matched:
                    continue
                shown = set()
                for i in matched:
                    lo, hi = max(0, i - ctx), min(len(lines), i + ctx + 1)
                    if ctx and out and lo not in shown and (lo - 1) not in shown:
                        out.append("--")
                    for j in range(lo, hi):
                        if j in shown:
                            continue
                        shown.add(j)
                        sep = ":" if j == i or j in matched else "-"
                        out.append(f"{rel}{sep}{j + 1}{sep} {show_indent(lines[j].rstrip())[:240]}")
                    hits += 1
                    if hits >= 200:
                        out.append("... (hơn 200 kết quả, hãy thu hẹp pattern/glob)")
                        return "\n".join(out)
        return "\n".join(out) or "(không có kết quả)"

    # ---------- write tools: prepare (for confirmation) then apply ----------
    def prepare_write(self, path: str, content: str):
        p = self.resolve(path)
        if p.exists():
            tf = read_text(p)
            old = tf.text
            new_tf = TextFile(content, tf.encoding, tf.newline, tf.bom)
        else:
            old = ""
            new_tf = TextFile(content, "utf-8", "\r\n" if os.name == "nt" else "\n", False)
        if content and not content.endswith("\n"):
            new_tf.text += "\n"
        diff = unified_diff(old, new_tf.text, self.rel(p)) or "(không thay đổi)"
        return p, new_tf, diff

    def prepare_edit(self, path: str, old: str, new: str):
        p = self.resolve(path)
        if not p.is_file():
            raise ToolError(f"Không tìm thấy file '{path}'.")
        if old is None or old == "":
            raise ToolError("Thiếu mục [[OLD]].")
        tf = read_text(p)
        text = tf.text
        new_text = self._edit_text(text, old, new or "", path)
        new_tf = TextFile(new_text, tf.encoding, tf.newline, tf.bom)
        return p, new_tf, unified_diff(text, new_text, self.rel(p))

    def prepare_multi_edit(self, path: str, edits):
        """Apply several (old, new) pairs in order on the in-memory text; all or nothing."""
        p = self.resolve(path)
        if not p.is_file():
            raise ToolError(f"Không tìm thấy file '{path}'.")
        if not edits:
            raise ToolError("Thiếu mục [[OLD]].")
        tf = read_text(p)
        text = tf.text
        for i, (old, new) in enumerate(edits, 1):
            try:
                text = self._edit_text(text, old, new or "", path)
            except ToolError as ex:
                raise ToolError(f"cặp thứ {i}: {ex} (chưa sửa gì cả)")
        new_tf = TextFile(text, tf.encoding, tf.newline, tf.bom)
        return p, new_tf, unified_diff(tf.text, text, self.rel(p))

    def _edit_text(self, text: str, old: str, new: str, path: str) -> str:
        """Replace one [[OLD]] by [[NEW]] in text, with the fuzzy fallbacks."""
        if old is None or old == "":
            raise ToolError("Thiếu mục [[OLD]].")
        candidates = [(old, new)]
        stripped_old = decode_indent(LINE_NO_RE.sub("", old))
        if stripped_old != old:   # Copilot copied the line-number prefixes
            candidates.append((stripped_old, decode_indent(LINE_NO_RE.sub("", new))))
        for o, n in candidates:
            cnt = text.count(o)
            if cnt == 1:
                return text.replace(o, n, 1)
            if cnt > 1:
                raise ToolError(f"[[OLD]] xuất hiện {cnt} lần trong {path}; hãy thêm dòng xung quanh cho duy nhất.")
        return self._fuzzy_edit(text, candidates[-1][0], candidates[-1][1], path)

    @staticmethod
    def _fuzzy_edit(text: str, old: str, new: str, path: str) -> str:
        """Fallbacks when [[OLD]] is not found verbatim:
        1) ignore trailing whitespace; 2) ignore leading indentation too, then re-indent [[NEW]];
        3) ignore the size of every whitespace run (the chat collapses them), same re-indenting."""
        lines = text.split("\n")
        olines = old.strip("\n").split("\n")
        nlines = new.strip("\n").split("\n") if new.strip("\n") else []
        n = len(olines)
        for key in (str.rstrip, str.strip, lambda l: " ".join(l.split())):
            want = [key(l) for l in olines]
            matches = [i for i in range(len(lines) - n + 1) if [key(l) for l in lines[i:i + n]] == want]
            if len(matches) > 1:
                raise ToolError(f"[[OLD]] khớp {len(matches)} chỗ trong {path}; hãy thêm dòng xung quanh cho duy nhất.")
            if len(matches) == 1:
                break
        else:
            raise ToolError(f"Không tìm thấy [[OLD]] trong {path}. Hãy read_file lại và chép chính xác "
                            "(nhớ viết thụt lề đầu dòng và mọi chuỗi từ hai dấu cách trở lên trong dòng bằng '·').")
        i = matches[0]
        if key is not str.rstrip:  # indentation was lost: rebuild it from the file
            block = lines[i:i + n]
            file_line = {key(l): l for l in block if l.strip()}   # same key that matched
            base = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
            fixed, prev = [], base
            for j, l in enumerate(nlines):
                if l and l == l.lstrip():  # line came without indentation
                    if key(l) in file_line:   # unchanged line: keep the file's own text
                        l = file_line[key(l)]
                    elif len(nlines) == n and block[j].strip():   # changed line: indent of the line it replaces
                        l = block[j][: len(block[j]) - len(block[j].lstrip())] + l
                    else:
                        l = prev + l
                prev = l[: len(l) - len(l.lstrip())] if l.strip() else prev
                fixed.append(l)
            nlines = fixed
        lines[i:i + n] = nlines
        return "\n".join(lines)

    def apply_write(self, p: Path, tf: TextFile) -> str:
        write_text(p, tf)
        return f"Đã ghi {self.rel(p)} ({len(tf.text.splitlines())} dòng)."

    def shell_argv(self, command: str):
        if self.shell == "powershell":
            return ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command]
        if self.shell == "cmd":
            if os.name == "nt":
                # One string, as cmd wants it: /s /c "<command>" runs the command between the outer quotes as it
                # is (a list would go through list2cmdline, whose \" escapes cmd does not understand: a quoted
                # interpreter path such as "C:\...\python.exe" became '\"C:\...\python.exe\"').
                return f'cmd /d /s /c "{command}"'
            return ["cmd", "/d", "/s", "/c", command]
        return ["bash", "-lc", command]

    def run_command(self, command: str, timeout: str | int = 120) -> str:
        global _running
        if not command:
            raise ToolError("Thiếu tham số command.")
        timeout = max(1, min(int(timeout or 120), 1800))
        try:
            proc = popen_group(self.shell_argv(command), cwd=self.root, stdin=subprocess.DEVNULL, env=self.env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError as ex:
            raise ToolError(f"Không chạy được shell '{self.shell}': {ex}")
        # Our own reader threads (daemon, os.read on the fd): nothing depends on communicate()'s internals, partial
        # output survives, and no pipe is ever close()d while a read may be blocked (on Windows BufferedReader.close()
        # waits for the blocked read, i.e. for the process holding the pipe).
        readers = [_PipeReader(proc.stdout), _PipeReader(proc.stderr)]
        _running += 1
        try:
            try:
                if not _wait_until(proc, time.monotonic() + timeout):
                    # Killing only the shell would leave build tools holding the pipes: take the whole tree down,
                    # then collect output for at most 5 s more and stop waiting.
                    kill_tree(proc)
                    _join_readers(readers, 5.0)
                    out = _decode(readers[0].data()) + _decode(readers[1].data())
                    return self.truncate_with_errors(
                        f"[Hết thời gian {timeout}s: đã dừng lệnh và mọi tiến trình con]", out)
                # up to 5 s extra after a normal exit when a background descendant keeps the pipes open
                _join_readers(readers, 5.0)       # a descendant that outlives the shell may still hold the pipes
            except BaseException:      # Ctrl+C (or any abort) during the wait: no orphans, then re-raise
                kill_tree(proc)
                raise
        finally:
            _running -= 1
        if all(r.done.is_set() for r in readers):
            for pipe in (proc.stdout, proc.stderr):      # safe: no read is blocked
                try:
                    pipe.close()
                except (OSError, ValueError):
                    pass
        out = _decode(readers[0].data())
        err = _decode(readers[1].data())
        body = out
        if err.strip():
            body += f"\n[stderr]\n{err}"
        return self.truncate_with_errors(f"[exit code {proc.returncode}]", body)

    def truncate_with_errors(self, header: str, body: str) -> str:
        """header + body, cut to max_output; error lines of a long body are kept in a section up front."""
        full = f"{header}\n{body}"
        if len(full) <= self.max_output:
            return full
        lines = body.split("\n")
        hits = [i for i, ln in enumerate(lines) if ERROR_LINE_RE.search(ln)]
        if not hits:
            return self.truncate(full)
        take, seen = [], set()
        for i in hits:
            for j in (i, i + 1):
                if j < len(lines) and j not in seen:
                    seen.add(j)
                    take.append(lines[j][:300])
        section = f"[Các dòng lỗi quan trọng: {len(hits)} dòng khớp]\n" + "\n".join(take)
        cap = self.max_output // 3
        if len(section) > cap:
            more = "... (còn dòng lỗi khác)"
            kept = [f"[Các dòng lỗi quan trọng: {len(hits)} dòng khớp]"]
            size = len(kept[0]) + 1 + len(more)
            for ln in take:
                if size + 1 + len(ln) > cap:
                    break
                kept.append(ln)
                size += 1 + len(ln)
            section = "\n".join(kept + [more])
        prefix = f"{header}\n{section}\n\n"
        limit = self.max_output - len(prefix) - 40   # room for the cut marker
        tail = self.truncate(body, max(limit, 3))
        while len(prefix) + len(tail) > self.max_output and limit > 3:
            limit -= 20
            tail = self.truncate(body, max(limit, 3))
        return prefix + tail


def _decode(b: bytes) -> str:
    """A command's output as text with "\n" line ends (Windows programs write CRLF)."""
    for enc in ("utf-8", locale.getpreferredencoding(False), "cp932", "latin-1"):
        try:
            return b.decode(enc).replace("\r\n", "\n")
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace").replace("\r\n", "\n")
