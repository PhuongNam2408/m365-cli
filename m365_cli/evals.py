"""Quality + speed evals against the real Copilot.

    m365-cli.bat eval                 # all tasks
    m365-cli.bat eval fix_sum rename  # some tasks
    m365-cli.bat eval --model "Opus 5.5"

Each task copies a small fixture repo into a temp folder, gives Copilot one request, auto-approves
every tool call, then checks the result with Python only (no compiler needed on the machine).
Results are printed as a table and saved to evals_results/<time>.json.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

PY = sys.executable

# --------------------------------------------------------------------------- fixtures
SUM_C = """#include "util.h"

int sum_array(const int *a, int n)
{
    int s = 0;
    for (int i = 1; i <= n; i++) {
        s += a[i];
    }
    return s;
}
"""
SUM_H = "#ifndef UTIL_H\n#define UTIL_H\nint sum_array(const int *a, int n);\n#endif\n"
SUM_MAIN = """#include <stdio.h>
#include "util.h"

int main(void)
{
    int a[] = {1, 2, 3, 4, 5};
    printf("sum = %d\\n", sum_array(a, 5));
    return 0;
}
"""

PAL_UTILS = '''"""String helpers."""


def reverse(s: str) -> str:
    return s[::-1]
'''
PAL_TEST = '''import unittest
from utils import is_palindrome


class T(unittest.TestCase):
    def test_simple(self):
        self.assertTrue(is_palindrome("level"))
        self.assertFalse(is_palindrome("hello"))

    def test_ignores_case_spaces_punctuation(self):
        self.assertTrue(is_palindrome("A man, a plan, a canal: Panama"))
        self.assertTrue(is_palindrome("No 'x' in Nixon"))

    def test_empty(self):
        self.assertTrue(is_palindrome(""))


if __name__ == "__main__":
    unittest.main()
'''

GPRS_H = "#ifndef GPRS_H\n#define GPRS_H\nint gprs_init(int apn_id);\nvoid gprs_poll(void);\n#endif\n"
GPRS_C = """#include "gprs.h"

static int g_ready;

int gprs_init(int apn_id)
{
    g_ready = (apn_id > 0);
    return g_ready ? 0 : -1;
}

void gprs_poll(void)
{
    if (!g_ready) {
        (void)gprs_init(1);
    }
}
"""
GPRS_MAIN = """#include "gprs.h"

int main(void)
{
    if (gprs_init(2) != 0) {
        return 1;
    }
    gprs_poll();
    return 0;
}
"""

MODEM_C = """#include "uart.h"

void modem_power_on(void)
{
    uart_send(UART_MODEM, "AT+CFUN=1\\r");
}

void modem_reset(void)
{
    gpio_write(PIN_MODEM_RST, 0);
    delay_ms(100);
    gpio_write(PIN_MODEM_RST, 1);
}
"""
UART_H = "#define UART_MODEM 2\nvoid uart_send(int port, const char *s);\n"

CRLF_C = ("#include <stddef.h>\r\n\r\nint checksum(const unsigned char *buf, size_t len)\r\n{\r\n"
          "\tint sum = 0;\r\n\tfor (size_t i = 0; i < len; i++) {\r\n\t\tsum += buf[i];\r\n\t}\r\n"
          "\treturn sum & 0xFF;\r\n}\r\n")

STATS_CHECK = '''from stats import mean, median
assert mean([1, 2, 3, 4]) == 2.5
assert median([3, 1, 2]) == 2
assert median([4, 1, 3, 2]) == 2.5
try:
    mean([])
except ValueError:
    pass
else:
    raise SystemExit("mean([]) must raise ValueError")
print("stats OK")
'''

PARSER_PY = '''def parse_kv(line: str) -> dict:
    """Parse 'a=1;b=2' into {'a': '1', 'b': '2'}. Spaces around keys/values are ignored."""
    out = {}
    for part in line.split(";"):
        if not part:
            continue
        key, value = part.split("=")
        out[key] = value
    return out
'''
PARSER_TEST = '''import unittest
from parser_kv import parse_kv


class T(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(parse_kv("a=1;b=2"), {"a": "1", "b": "2"})

    def test_spaces(self):
        self.assertEqual(parse_kv(" a = 1 ; b=2 "), {"a": "1", "b": "2"})

    def test_value_with_equals(self):
        self.assertEqual(parse_kv("url=http://x/?q=1"), {"url": "http://x/?q=1"})


if __name__ == "__main__":
    unittest.main()
'''


def big_config() -> str:
    lines = ["/* LTE configuration */", "#include \"cfg.h\"", ""]
    for i in range(1, 600):
        lines.append(f"#define CFG_PARAM_{i:03d} {i * 7 % 101}")
    lines.insert(590, "#define LTE_RETRY_MAX 3")
    for i in range(600, 800):
        lines.append(f"/* reserved {i} */")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- checks
def run_py(root: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run([PY, *args], cwd=root, capture_output=True, text=True, timeout=60)


def all_text(root: Path) -> str:
    return "\n".join(p.read_text(errors="replace") for p in root.rglob("*") if p.is_file())


def check_fix_sum(root, answer):
    t = (root / "util.c").read_text()
    if re.search(r"for\s*\(\s*int i = 0;\s*i < n;", t) and "    for" in t and "        s += a[i];" in t:
        return True, ""
    return False, "util.c chưa đúng: " + t[t.find("for"):][:80]


def check_palindrome(root, answer):
    r = run_py(root, "-m", "unittest", "test_utils")
    return r.returncode == 0, r.stderr[-300:]


def check_rename(root, answer):
    txt = all_text(root)
    if "gprs_init" in txt:
        return False, "vẫn còn gprs_init"
    if txt.count("cell_init(") != 4:
        return False, f"cell_init xuất hiện {txt.count('cell_init(')} lần (cần 4)"
    return True, ""


def check_explain(root_and_orig, answer):
    root, orig = root_and_orig
    changed = [p for p, data in orig.items() if (root / p).read_bytes() != data]
    if changed:
        return False, f"đã sửa file: {changed}"
    if "modem_power_on" not in answer:
        return False, "câu trả lời không nêu modem_power_on"
    return True, ""


def check_crlf(root, answer):
    b = (root / "checksum.c").read_bytes()
    if re.search(rb"(?<!\r)\n", b):
        return False, "có dòng kết thúc bằng LF (mất CRLF)"
    t = b.decode()
    if not re.search(r"if\s*\(\s*(buf\s*==\s*NULL|!\s*buf|NULL\s*==\s*buf)", t):
        return False, "không thấy kiểm tra NULL"
    if re.search(r"\r\n {2,}\S", t):
        return False, "dòng mới dùng dấu cách thay vì tab"
    return True, ""


def check_stats(root, answer):
    r = run_py(root, "check_stats.py")
    return r.returncode == 0 and "stats OK" in r.stdout, (r.stdout + r.stderr)[-300:]


def check_parser(root_and_orig, answer):
    root, orig = root_and_orig
    if (root / "test_parser_kv.py").read_bytes() != orig["test_parser_kv.py"]:
        return False, "đã sửa file test"
    r = run_py(root, "-m", "unittest", "test_parser_kv")
    return r.returncode == 0, r.stderr[-300:]


def check_big(root_and_orig, answer):
    root, orig = root_and_orig
    new = (root / "config.c").read_text().splitlines()
    old = orig["config.c"].decode().splitlines()
    if len(new) != len(old):
        return False, f"số dòng đổi từ {len(old)} thành {len(new)}"
    diff = [(o, n) for o, n in zip(old, new) if o != n]
    if diff == [("#define LTE_RETRY_MAX 3", "#define LTE_RETRY_MAX 5")]:
        return True, ""
    return False, f"thay đổi không đúng: {diff[:3]}"


@dataclass
class Task:
    name: str
    prompt: str
    files: dict
    check: callable
    needs_orig: bool = False
    tags: list = field(default_factory=list)


TASKS = [
    Task("fix_sum", "Hàm sum_array trong util.c tính sai tổng. Hãy tìm lỗi và sửa (không cần build).",
         {"util.c": SUM_C, "util.h": SUM_H, "main.c": SUM_MAIN}, check_fix_sum, tags=["c", "edit"]),
    Task("palindrome", "Viết hàm is_palindrome trong utils.py để test_utils.py pass, rồi chạy test để kiểm tra. "
         "Lệnh chạy test: python -m unittest test_utils",
         {"utils.py": PAL_UTILS, "test_utils.py": PAL_TEST}, check_palindrome, tags=["py", "edit", "run"]),
    Task("rename", "Đổi tên hàm gprs_init thành cell_init trong toàn bộ project (khai báo, định nghĩa và mọi chỗ gọi).",
         {"gprs.h": GPRS_H, "gprs.c": GPRS_C, "main.c": GPRS_MAIN}, check_rename, tags=["c", "multi-file"]),
    Task("explain", "Hàm nào gọi uart_send và gửi lệnh AT gì? Chỉ trả lời, KHÔNG sửa file nào.",
         {"modem.c": MODEM_C, "uart.h": UART_H}, check_explain, needs_orig=True, tags=["read-only"]),
    Task("crlf_tabs", "Thêm kiểm tra buf == NULL ở đầu hàm checksum trong checksum.c, nếu NULL thì return -1. "
         "Giữ nguyên phong cách thụt lề của file.",
         {"checksum.c": CRLF_C}, check_crlf, tags=["c", "crlf", "tabs"]),
    Task("new_module", "Tạo file stats.py có hàm mean(xs) và median(xs) (danh sách rỗng thì raise ValueError), "
         "rồi chạy python check_stats.py để kiểm tra.",
         {"check_stats.py": STATS_CHECK}, check_stats, tags=["py", "create", "run"]),
    Task("debug_test", "Test trong test_parser_kv.py đang fail. Chạy test (python -m unittest test_parser_kv), "
         "tìm lỗi trong parser_kv.py và sửa cho pass. Không được sửa file test.",
         {"parser_kv.py": PARSER_PY, "test_parser_kv.py": PARSER_TEST}, check_parser, needs_orig=True,
         tags=["py", "debug", "run"]),
    Task("big_file", "Trong config.c, đổi giá trị LTE_RETRY_MAX thành 5. Không thay đổi gì khác.",
         {"config.c": big_config()}, check_big, needs_orig=True, tags=["c", "search", "large"]),
]
BY_NAME = {t.name: t for t in TASKS}


def materialize(task: Task, root: Path) -> dict:
    orig = {}
    for rel, content in task.files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode() if isinstance(content, str) else content
        p.write_bytes(data)
        orig[rel] = data
    return orig


def run_check(task: Task, root: Path, orig: dict, answer: str):
    arg = (root, orig) if task.needs_orig else root
    try:
        return task.check(arg, answer)
    except Exception as ex:  # noqa: BLE001
        return False, f"check lỗi: {ex}"


# --------------------------------------------------------------------------- runner
def main(argv=None) -> int:
    import argparse

    from .agent import Agent, NullUI
    from . import paths
    from .confirm import c
    from .main import APP_DIR, load_config, make_backend
    from .startup import EXIT_REFUSED, take_profile
    from .tools import Workspace

    ap = argparse.ArgumentParser(prog="m365-cli eval")
    ap.add_argument("tasks", nargs="*", help=f"tên task: {', '.join(BY_NAME)}")
    ap.add_argument("-m", "--model")
    ap.add_argument("--headless", dest="headless", action="store_true", default=None)
    ap.add_argument("--config", default=str(paths.config_path()))
    args = ap.parse_args(argv)
    tasks = [BY_NAME[n] for n in args.tasks] if args.tasks else TASKS
    cfg = load_config(Path(args.config))
    lock, holder = take_profile(paths.profile_dir(cfg), Path.cwd())      # the same Edge profile as chat / login
    if holder is not None:
        print(c(paths.instance_busy_message(holder), "31"))
        return EXIT_REFUSED
    backend = None

    class EvalUI(NullUI):
        def progress(self, p):
            sys.stdout.write(f"\r  … {p.stage} {p.elapsed:4.0f}s {p.chars:6d} ký tự ")
            sys.stdout.flush()

    results = []
    try:
        backend = make_backend(cfg, args)
        backend.start()
        for task in tasks:
            print(f"▶ {task.name}: {task.prompt[:70]}")
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                orig = materialize(task, root)
                agent = Agent(backend, Workspace(str(root), shell=cfg.get("shell", "auto"),
                                                 read_roots=cfg.get("read_roots") or []), EvalUI(),
                              max_steps=cfg.get("max_steps", 25), allow_agent=False)
                t = time.time()
                try:
                    agent.new_chat()
                    answer = agent.ask(task.prompt)
                    ok, why = run_check(task, root, orig, answer)
                except Exception as ex:  # noqa: BLE001
                    answer, ok, why = "", False, f"lỗi: {ex}"
                s = agent.stats[-1] if agent.stats else None
                res = {
                    "task": task.name, "ok": ok, "why": why, "secs": round(time.time() - t, 1),
                    "turns": len(s.turns) if s else 0,
                    "copilot_secs": round(s.copilot_secs, 1) if s else 0,
                    "turn_secs": [round(x.copilot_secs, 1) for x in s.turns] if s else [],
                    "format_errors": s.format_errors if s else 0,
                    "model": backend.current_model, "answer": answer[:500],
                }
                results.append(res)
                print(f"\r  {'PASS' if ok else 'FAIL'} · {res['secs']}s · {res['turns']} lượt" + (f" · {why}" if why else ""))
    finally:
        if backend is not None:
            backend.close()
        if lock is not None:
            lock.release()

    passed = sum(r["ok"] for r in results)
    turns = [x for r in results for x in r["turn_secs"]]
    print(f"\nKết quả: {passed}/{len(results)} PASS · model {results[0]['model'] if results else '?'}")
    if turns:
        print(f"Trung bình {sum(turns) / len(turns):.1f}s mỗi lượt Copilot · "
              f"{sum(r['secs'] for r in results) / len(results):.1f}s mỗi task")
    out_dir = APP_DIR / "evals_results"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / time.strftime("%Y%m%d-%H%M%S.json")
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Chi tiết: {out}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
