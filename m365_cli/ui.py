"""Terminal UI: live status line while Copilot works, compact tool lines, confirmations."""
from __future__ import annotations

import os
import shutil
import sys

from .confirm import c, color_diff

SPIN = "|/-\\"
TOOL_LABEL = {
    "list_dir": "Liệt kê", "read_file": "Đọc", "search": "Tìm",
    "write_file": "Ghi", "edit_file": "Sửa", "run_command": "Chạy",
    "doc_search": "Tra tài liệu", "doc_read": "Đọc tài liệu", "todo": "Việc",
}


def _width() -> int:
    return max(40, shutil.get_terminal_size((100, 20)).columns)


class TerminalUI:
    def __init__(self, model_name=lambda: None, auto_yes: bool = False, input_fn=input,
                 out=sys.stdout, max_diff_lines: int = 80, max_cmd_lines: int = 12):
        self.model_name = model_name
        self.always = {"edit": auto_yes, "command": auto_yes}
        self.input_fn = input_fn
        self.out = out
        self.max_diff_lines = max_diff_lines
        self.max_cmd_lines = max_cmd_lines
        self._status_shown = False
        self._spin = 0
        self.live = out.isatty() if hasattr(out, "isatty") else False

    # ------------------------------------------------------------ status line
    def _write(self, s: str) -> None:
        self.out.write(s)
        self.out.flush()

    def clear_status(self) -> None:
        if self._status_shown:
            self._write("\r" + " " * (_width() - 1) + "\r")
            self._status_shown = False

    def progress(self, p) -> None:
        if not self.live:
            return
        if p.stage == "reasoning":   # one note a minute from the backend: why the wait is long
            self.status(f"Copilot vẫn đang suy nghĩ… ({p.elapsed / 60:.0f} phút)")
            return
        self._spin = (self._spin + 1) % len(SPIN)
        who = self.model_name() or "Copilot"
        if p.stage == "waiting":
            what = "đang suy nghĩ"
        elif p.stage == "writing":
            what = f"đang viết · {p.chars:,} ký tự".replace(",", ".")
        else:
            what = "đang lấy câu trả lời"
        line = f"{SPIN[self._spin]} {who} {what} · {p.elapsed:.0f}s  (Ctrl+C để dừng)"
        self._write("\r" + c(line[: _width() - 1], "2"))
        self._status_shown = True

    def status(self, text: str) -> None:
        self.clear_status()
        print(c(text, "2"), file=self.out)

    # ------------------------------------------------------------ events
    def prose(self, text: str) -> None:
        self.clear_status()
        print(c(text.strip(), "37"), file=self.out)

    def tool(self, name: str, label: str) -> None:
        self.clear_status()
        if name == "run_command":
            return  # printed together with its result
        self._pending = f"{TOOL_LABEL.get(name, name)} {label}".strip()

    def tool_result(self, name: str, ok: bool, summary: str) -> None:
        self.clear_status()
        dot = c("●", "32" if ok else "31")
        head, _, rest = summary.partition("\n")
        if name == "run_command":
            print(f"{dot} {c('Chạy', '1')} {head}", file=self.out)
            lines = [l for l in rest.rstrip().splitlines()]
            for l in lines[: self.max_cmd_lines]:
                print(c("  │ " + l[: _width() - 5], "2"), file=self.out)
            if len(lines) > self.max_cmd_lines:
                print(c(f"  │ … (+{len(lines) - self.max_cmd_lines} dòng)", "2"), file=self.out)
        elif name in ("write_file", "edit_file"):
            print(f"{dot} {c(TOOL_LABEL[name], '1')} {head}", file=self.out)
        else:
            label = getattr(self, "_pending", TOOL_LABEL.get(name, name))
            print(f"{dot} {c(label, '1')} {c('— ' + head, '2')}" if ok else f"{dot} {label} — {c(head, '31')}",
                  file=self.out)

    def tasks(self, text: str) -> None:
        self.clear_status()
        for line in text.splitlines():
            print(c("  " + line[: _width() - 3], "2" if line.startswith("☑") else "0"), file=self.out)

    # ------------------------------------------------------------ confirmation
    def confirm(self, kind: str, title: str, detail: str):
        """y = yes, n = no (+ optional instruction), a = yes for this kind for the rest of the session."""
        self.clear_status()
        print(c(f"\n┌ {title}", "33;1"), file=self.out)
        if kind == "edit":
            lines = detail.splitlines()
            shown = "\n".join(lines[: self.max_diff_lines])
            print(color_diff(shown), file=self.out)
            if len(lines) > self.max_diff_lines:
                print(c(f"… (+{len(lines) - self.max_diff_lines} dòng diff)", "2"), file=self.out)
        else:
            print(c("$ " + detail, "1"), file=self.out)
        if self.always.get(kind):
            print(c("└ (tự động đồng ý)", "2"), file=self.out)
            return True, ""
        while True:
            try:
                ans = self.input_fn(c("└ Đồng ý? [y]es / [n]o / [a]lways: ", "33")).strip().lower()
            except EOFError:
                return False, "người dùng không trả lời"
            if ans in ("y", "yes", "c", "có", ""):
                return True, ""
            if ans in ("a", "always"):
                self.always[kind] = True
                return True, ""
            if ans in ("n", "no", "k", "không"):
                try:
                    why = self.input_fn("  Chỉ dẫn cho Copilot (Enter để bỏ qua): ").strip()
                except EOFError:
                    why = ""
                return False, why


class PrefixedUI:
    """UI of a subagent: status, tool and tool_result lines and confirmation titles carry `prefix`; every
    other method (progress, prose, tasks, clear_status, future ones...) goes to the wrapped UI unchanged."""

    def __init__(self, ui, prefix: str):
        self._ui = ui
        self._prefix = prefix

    def __getattr__(self, name):
        return getattr(self._ui, name)

    def status(self, text):
        return self._ui.status(self._prefix + text)

    def tool(self, name, label):
        return self._ui.tool(name, self._prefix + label)

    def tool_result(self, name, ok, summary):
        return self._ui.tool_result(name, ok, self._prefix + summary)

    def confirm(self, kind, title, detail):
        return self._ui.confirm(kind, self._prefix + title, detail)
