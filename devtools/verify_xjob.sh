#!/usr/bin/env bash
# Kiểm một workspace gd32f303_xjob (bộ routeros_gd32) sau khi Copilot làm xong, trên Linux:
#   devtools/verify_xjob.sh <ws | thư mục job testruns/<id> | job.tgz của pack_job.sh> [slug]
# In các dòng:
#   DOC   PASS|FAIL|NONE  tài liệu docs/features/<slug>.md (>= 6 tiêu đề + nhóm từ khóa "required" của case)
#   LOGIC PASS|FAIL|NONE  <slug>_logic.c/.h có mặt và không include header phần cứng/FreeRTOS
#   RTOS  PASS|FAIL       không tự định nghĩa SVC_Handler/PendSV_Handler/SysTick_Handler, không gọi systick_config()
#                         (FreeRTOS giữ các ngắt này; bản gốc không có)
#   BUILD PASS|FAIL       cmake -G Ninja + build firmware bằng arm-none-eabi-gcc (kèm kích thước ELF)
#   HOST  PASS|FAIL|NONE  tests/host: build bằng gcc của máy rồi ctest
# Mã thoát 0 khi không có dòng FAIL nào. slug lấy từ job.json (case routeros) nếu không truyền.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"
if [ $# -lt 1 ]; then
  echo "Cách dùng: $0 <ws | thư mục job | job.tgz> [slug]" >&2
  exit 2
fi
arg="$1"
slug="${2:-}"
tmp=""
cleanup() { if [ -n "$tmp" ]; then rm -rf "$tmp"; fi; }
trap cleanup EXIT

jobdir=""
if [ -f "$arg" ]; then
  tmp="$(mktemp -d)"
  tar -xzf "$arg" -C "$tmp" || { echo "Không giải nén được $arg" >&2; exit 2; }
  jf="$(find "$tmp" -maxdepth 3 -name job.json | head -n 1)"
  [ -n "$jf" ] || { echo "$arg không có job.json" >&2; exit 2; }
  jobdir="$(dirname "$jf")"
  ws="$jobdir/ws"
elif [ -d "$arg/ws" ] && { [ -f "$arg/job.json" ] || [ -f "$arg/result.json" ]; }; then
  jobdir="$arg"
  ws="$arg/ws"
else
  ws="$arg"
fi
[ -d "$ws" ] || { echo "Không có thư mục workspace: $ws" >&2; exit 2; }
ws="$(cd "$ws" && pwd)"
name="$(basename "${jobdir:-$ws}")"
out="/tmp/vx/$name"
rm -rf "$out"
mkdir -p "$out"

# ---------------------------------------------------------------- DOC / LOGIC / RTOS (python3, thư viện chuẩn)
py_out="$(PYTHONPATH="$REPO" python3 - "$ws" "$jobdir" "$slug" <<'PY'
import json
import re
import sys
from pathlib import Path

from m365_cli import scenarios

ws, jobdir, slug = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
cases = scenarios.suite_cases("routeros_gd32")
case = None
if slug:
    case = next((c for c in cases if c["slug"] == slug), None)
elif jobdir:
    jf = Path(jobdir) / "job.json"
    job = json.loads(jf.read_text(encoding="utf-8")) if jf.is_file() else {"id": Path(jobdir).name}
    cid = job.get("case") or ""
    jid = job.get("id", "")
    case = next((c for c in cases if c["id"] == cid or jid == c["id"] or jid.startswith(c["id"] + "_")), None)
    slug = case["slug"] if case else ""
SKIP = {"build", "build_host", "Debug", "output", ".git"}


def files(pattern):
    return [p for p in ws.rglob(pattern) if not (set(p.relative_to(ws).parts) & SKIP)]


if slug:
    doc = ws / "docs" / "features" / f"{slug}.md"
    missing = scenarios.check_design_doc(doc, case["required"] if case else [])
    info = f"docs/features/{slug}.md"
    if doc.is_file():
        text = doc.read_text(encoding="utf-8", errors="replace")
        info += f" ({len(text.splitlines())} dòng)"
    print(("DOC FAIL " if missing else "DOC PASS ") + info + ("".join(f"; {m}" for m in missing)))
else:
    print("DOC NONE (không có slug)")

logic = files(f"{slug}_logic.[ch]") if slug else files("*_logic.[ch]")
bad_inc = re.compile(r"(gd32|freertos|task\.h|queue\.h|semphr\.h|timers\.h|event_groups\.h|systick\.h|cmsis|core_cm)", re.I)
problems = []
for p in logic:
    for inc in re.findall(r'(?m)^\s*#\s*include\s*[<"]([^>"]+)[>"]', p.read_text(encoding="utf-8", errors="replace")):
        if bad_inc.search(inc):
            problems.append(f"{p.relative_to(ws).as_posix()} include {inc}")
if slug and not ({p.suffix for p in logic} >= {".c", ".h"}):
    problems.append(f"thiếu {slug}_logic.c / {slug}_logic.h")
if not logic and not slug:
    print("LOGIC NONE")
else:
    names = ", ".join(sorted(p.relative_to(ws).as_posix() for p in logic)) or "-"
    print(("LOGIC FAIL " if problems else "LOGIC PASS ") + names + "".join(f"; {x}" for x in problems))

handler = re.compile(r"^\s*(?:void\s+)?(SVC_Handler|PendSV_Handler|SysTick_Handler)\s*\(\s*(?:void)?\s*\)\s*(?:\{.*)?$")
call = re.compile(r"\bsystick_config\s*\(\s*\)\s*;")
found = []
for p in files("*.c"):
    text = re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8", errors="replace"), flags=re.S)
    for n, line in enumerate(text.splitlines(), 1):
        line = line.split("//", 1)[0]
        if handler.match(line):
            found.append(f"{p.relative_to(ws).as_posix()}:{n} định nghĩa {handler.match(line).group(1)}")
        elif call.search(line) and not re.match(r"^\s*void\s+systick_config", line):
            found.append(f"{p.relative_to(ws).as_posix()}:{n} gọi systick_config()")
print(("RTOS FAIL " + "; ".join(found[:8])) if found else "RTOS PASS (không định nghĩa lại ngắt của FreeRTOS)")
PY
)"
py_rc=$?
echo "$py_out"
py_fail=0
if [ "$py_rc" -ne 0 ] || printf '%s\n' "$py_out" | grep -qE '^(DOC|LOGIC|RTOS) FAIL'; then
  py_fail=1
fi

# ---------------------------------------------------------------- BUILD (firmware)
build_ok=0
if cmake -S "$ws" -B "$out/build" -G Ninja -DCMAKE_BUILD_TYPE=Debug >"$out/build.log" 2>&1 \
   && cmake --build "$out/build" >>"$out/build.log" 2>&1; then
  sizes=""
  while IFS= read -r elf; do
    s="$(arm-none-eabi-size "$elf" 2>/dev/null | tail -n 1 | awk '{print "text=" $1 " data=" $2 " bss=" $3}')"
    sizes="$sizes ${elf##*/}: $s;"
  done < <(find "$out/build" -name '*.elf' 2>/dev/null)
  echo "BUILD PASS$sizes $(grep -ci 'warning:' "$out/build.log") cảnh báo (log: $out/build.log)"
else
  build_ok=1
  echo "BUILD FAIL (log: $out/build.log)"
  grep -E "error|Error|FAILED" "$out/build.log" | head -n 15 | sed 's/^/  /'
fi

# ---------------------------------------------------------------- HOST (unit test trên máy)
host_ok=0
if [ -f "$ws/tests/host/CMakeLists.txt" ]; then
  if cmake -S "$ws/tests/host" -B "$out/host" -G Ninja >"$out/host.log" 2>&1 \
     && cmake --build "$out/host" >>"$out/host.log" 2>&1 \
     && (cd "$out/host" && ctest --output-on-failure) >>"$out/host.log" 2>&1; then
    echo "HOST PASS $(grep -E 'tests passed' "$out/host.log" | tail -n 1)"
  else
    host_ok=1
    echo "HOST FAIL (log: $out/host.log)"
    tail -n 15 "$out/host.log" | sed 's/^/  /'
  fi
else
  echo "HOST NONE (không có tests/host/CMakeLists.txt)"
fi

exit $(( build_ok | host_ok | py_fail ))
