"""The eval checks must fail on the untouched fixtures and pass on a correct solution."""
try:  # M365_HOME -> temp dir, before any m365_cli import (dotted and discover runs)
    from tests import _isolate  # noqa: F401
except ImportError:
    import _isolate  # noqa: F401
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from m365_cli.evals import BY_NAME, TASKS, materialize, run_check

SOLUTIONS = {
    "fix_sum": ({"util.c": lambda t: t.replace("int i = 1; i <= n;", "int i = 0; i < n;")}, ""),
    "palindrome": ({"utils.py": lambda t: t + "\n\ndef is_palindrome(s: str) -> bool:\n"
                    "    t = [c.lower() for c in s if c.isalnum()]\n    return t == t[::-1]\n"}, ""),
    "rename": ({f: (lambda t: t.replace("gprs_init", "cell_init")) for f in ("gprs.h", "gprs.c", "main.c")}, ""),
    "explain": ({}, "modem_power_on gọi uart_send(UART_MODEM, \"AT+CFUN=1\\r\")"),
    "crlf_tabs": ({"checksum.c": lambda t: t.replace("{\r\n\tint sum", "{\r\n\tif (buf == NULL) {\r\n\t\treturn -1;\r\n\t}\r\n\tint sum", 1)}, ""),
    "new_module": ({"stats.py": lambda t: "def mean(xs):\n    if not xs:\n        raise ValueError\n    return sum(xs) / len(xs)\n\n"
                    "def median(xs):\n    if not xs:\n        raise ValueError\n    s = sorted(xs)\n    n = len(s)\n"
                    "    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2\n"}, ""),
    "debug_test": ({"parser_kv.py": lambda t: t.replace('key, value = part.split("=")\n        out[key] = value',
                    'key, value = part.split("=", 1)\n        if not key.strip():\n            continue\n'
                    '        out[key.strip()] = value.strip()').replace("if not part:", "if not part.strip():")}, ""),
    "big_file": ({"config.c": lambda t: t.replace("#define LTE_RETRY_MAX 3", "#define LTE_RETRY_MAX 5")}, ""),
}


class EvalChecks(unittest.TestCase):
    def test_every_task_has_a_solution(self):
        self.assertEqual(set(SOLUTIONS), set(BY_NAME))

    def test_checks(self):
        for task in TASKS:
            with self.subTest(task=task.name):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    orig = materialize(task, root)
                    ok, why = run_check(task, root, orig, "")
                    self.assertFalse(ok, f"{task.name} passes without any change")
                    edits, answer = SOLUTIONS[task.name]
                    for rel, fn in edits.items():
                        p = root / rel
                        old = p.read_bytes().decode() if p.exists() else ""
                        p.write_bytes(fn(old).encode())
                    ok, why = run_check(task, root, orig, answer)
                    self.assertTrue(ok, f"{task.name}: {why}")

    def test_wrong_solutions_are_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = BY_NAME["crlf_tabs"]
            orig = materialize(task, root)
            # adds the check but with LF line endings and spaces -> must fail
            p = root / "checksum.c"
            p.write_bytes(p.read_bytes().replace(b"{\r\n\tint sum", b"{\n    if (!buf) return -1;\n\tint sum", 1))
            self.assertFalse(run_check(task, root, orig, "")[0])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = BY_NAME["debug_test"]
            orig = materialize(task, root)
            (root / "test_parser_kv.py").write_text("import unittest\n")   # "fixing" by gutting the test
            self.assertFalse(run_check(task, root, orig, "")[0])


if __name__ == "__main__":
    unittest.main()
