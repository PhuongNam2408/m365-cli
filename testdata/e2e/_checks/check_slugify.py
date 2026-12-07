"""sk03: the 3-task plan docs/plans/2026-12-07-slugify.md (strip_accents, slugify_vi, slug.py)."""
import os
import subprocess
import sys

import _check_common as c

strip_accents, slugify_vi = c.need("textstats", "strip_accents", "slugify_vi")
c.eq(c.call(strip_accents, "Đường Hà Nội"), "Duong Ha Noi", "strip_accents('Đường Hà Nội')")
c.eq(c.call(strip_accents, ""), "", "strip_accents('')")
for text, want in (("Xin chào Việt Nam!", "xin-chao-viet-nam"), ("Đường số 7, Quận 1", "duong-so-7-quan-1"),
                   ("  --  ", ""), ("Công tơ điện tử", "cong-to-dien-tu")):
    c.eq(c.call(slugify_vi, text), want, f"slugify_vi({text!r})")
if not os.path.isfile("slug.py"):
    c.FAILS.append("không có slug.py")
else:
    r = subprocess.run([sys.executable, "slug.py", "Công", "tơ điện tử"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    c.eq(r.returncode, 0, "python slug.py: mã thoát")
    c.eq(r.stdout.strip(), "cong-to-dien-tu", "python slug.py Công 'tơ điện tử'")
c.finish("slugify")
