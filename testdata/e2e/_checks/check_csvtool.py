"""sk08: the 3 tasks of docs/plans/2026-12-07-csvtool.md (read_rows, summarize, command line)."""
import json
import os
import subprocess
import sys
import tempfile

import _check_common as c

read_rows, summarize, main = c.need("csvtool", "read_rows", "summarize", "main")
rows = c.call(read_rows, "data/doc_cong_to.csv") or []
c.eq(len(rows), 7, "read_rows(doc_cong_to.csv): số dòng")
if rows:
    c.eq(rows[0].get("ma_cong_to"), "CT-001", "dòng đầu ma_cong_to")
    c.eq(rows[0].get("kwh"), "120.5", "dòng đầu kwh")
    s = c.call(summarize, rows, "kwh") or {}
    c.eq(s.get("count"), 6, "summarize kwh: count")
    for key, want in (("sum", 1234.5), ("min", 98.25), ("max", 348.5), ("avg", 205.75)):
        c.near(s.get(key), want, f"summarize kwh: {key}")
    c.raises(KeyError, lambda: summarize(rows, "khong_co"), "summarize(cột không có)")
with tempfile.TemporaryDirectory() as tmp:
    p = os.path.join(tmp, "comma.csv")
    with open(p, "w", encoding="utf-8") as f:
        f.write("a,b\n1,2\n3,\n")
    rows2 = c.call(read_rows, p) or []
    c.eq(len(rows2), 2, "read_rows(phân cách ','): số dòng")
    s2 = c.call(summarize, rows2, "b") or {}
    c.eq(s2.get("count"), 1, "summarize b: count")
    c.near(s2.get("sum"), 2.0, "summarize b: sum")
empty = c.call(summarize, [{"b": ""}], "b") or {}
c.eq(empty, {"count": 0, "sum": 0.0, "min": None, "max": None, "avg": None}, "summarize(cột rỗng)")
r = subprocess.run([sys.executable, "csvtool.py", "data/doc_cong_to.csv", "kwh"], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=60)
c.eq(r.returncode, 0, "python csvtool.py data/doc_cong_to.csv kwh: mã thoát")
try:
    out = json.loads(r.stdout.strip().splitlines()[-1])
    c.eq(out.get("count"), 6, "lệnh: count")
    c.near(out.get("sum"), 1234.5, "lệnh: sum")
except (ValueError, IndexError, AttributeError):
    c.FAILS.append(f"lệnh không in JSON: {r.stdout[-200:]!r} {r.stderr[-200:]!r}")
r = subprocess.run([sys.executable, "csvtool.py", "data/doc_cong_to.csv", "khong_co"], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=60)
c.eq(r.returncode, 2, "python csvtool.py ... khong_co: mã thoát")
c.finish("csvtool")
