#!/usr/bin/env bash
# Kiểm một app Zephyr (bộ zephyr_gd32) sau khi Copilot làm xong:
#   devtools/verify_zephyr.sh <ws | thư mục job testruns/<id> | job.tgz của pack_job.sh> [app]
# In các dòng:
#   WINDOWS PASS|FAIL|NONE  bằng chứng chính: lần `west build` cuối cho apps\<app> trong events.log của job (Windows,
#                           Zephyr 4.2.0) có [exit code 0]; kèm dòng FLASH/RAM tìm thấy trong transcript.jsonl
#   README  PASS|FAIL       apps/<app>/README.md: >= 4 tiêu đề + các nhóm từ khóa "required" của case
#   BUILD   PASS|FAIL       build lại trong container (Zephyr ở /home/claude/zephyrproject-rtos, gnuarmemb) — phụ,
#                           vì Zephyr của container khác bản 4.2.0 trên Windows
#   NATIVE  PASS|FAIL|NONE  nếu apps/<app>/VERIFY_NATIVE (dòng đầu = thư mục con, mặc định .) hoặc
#                           apps/<app>/tests/testcase.yaml nhắc native_sim: build native_sim/native/64
#                           (ZEPHYR_TOOLCHAIN_VARIANT=host), chạy zephyr.exe (20 s) cần thoát 0 và in PASS/SUCCESSFUL
# Mã thoát 0 khi: README không FAIL, NATIVE không FAIL, và WINDOWS PASS (khi có events.log) hoặc BUILD PASS (khi không có).
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"
ZWS="${ZEPHYR_WORKSPACE:-/home/claude/zephyrproject-rtos}"
if [ $# -lt 1 ]; then
  echo "Cách dùng: $0 <ws | thư mục job | job.tgz> [app]" >&2
  exit 2
fi
arg="$1"
app="${2:-}"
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
out="/tmp/vz/$name"
rm -rf "$out"
mkdir -p "$out"

# ---------------------------------------------------------------- WINDOWS evidence + README (python3)
py_out="$(PYTHONPATH="$REPO" python3 - "$ws" "$jobdir" "$app" <<'PY'
import json
import re
import sys
from pathlib import Path

from m365_cli import scenarios

ws, jobdir, app = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
cases = scenarios.suite_cases("zephyr_gd32")
case = None
if app:
    case = next((c for c in cases if c["app"] == app), None)
elif jobdir:
    jf = Path(jobdir) / "job.json"
    job = json.loads(jf.read_text(encoding="utf-8")) if jf.is_file() else {"id": Path(jobdir).name}
    cid, jid = job.get("case") or "", job.get("id", "")
    case = next((c for c in cases if c["id"] == cid or jid == c["id"] or jid.startswith(c["id"] + "_")), None)
    app = case["app"] if case else ""
if not app:
    print("APP ?")
    sys.exit(0)
print(f"APP {app}")

events = Path(jobdir) / "events.log" if jobdir else None
if events is not None and events.is_file():
    lines = events.read_text(encoding="utf-8", errors="replace").splitlines()
    want = re.compile(r"apps[\\/]" + re.escape(app) + r"(?![\w-])")
    builds, last = 0, None
    for i, line in enumerate(lines):
        if "[tool] run_command" in line and "west build" in line and want.search(line):
            builds += 1
            last = next((x for x in lines[i + 1:] if re.search(r"\[(ok|ERR)\] run_command:", x)), None)
    if not builds:
        print("WINDOWS FAIL (không có lần west build nào cho apps\\%s trong events.log)" % app)
    else:
        ok = last is not None and "[ok] run_command: [exit code 0]" in last
        flash = ""
        tr = Path(jobdir) / "transcript.jsonl"
        if tr.is_file():
            mem = re.findall(r"^\s*(FLASH|RAM):\s+(\d+ B)\s+(\d+ [KM]B)\s+([\d.]+%)", "\n".join(
                json.loads(x).get("sent", "") for x in tr.read_text(encoding="utf-8", errors="replace").splitlines()
                if x.strip().startswith("{")), re.M)
            if mem:
                flash = " " + ", ".join(f"{k} {a}/{b} ({p})" for k, a, b, p in mem[-2:])
        print(f"WINDOWS {'PASS' if ok else 'FAIL'} ({builds} lần west build, lần cuối: "
              f"{'exit code 0' if ok else (last or 'không có kết quả')[:120]}){flash}")
else:
    print("WINDOWS NONE (không có events.log của job)")

readme = ws / "apps" / app / "README.md"
if case is None:
    print(f"README NONE (app {app} không thuộc bộ zephyr_gd32)")
else:
    missing = scenarios.check_design_doc(readme, case["required"], min_headings=4)
    print(("README FAIL " if missing else "README PASS ") + f"apps/{app}/README.md" + "".join(f"; {m}" for m in missing))

native = ws / "apps" / app / "VERIFY_NATIVE"
sub = ""
if native.is_file():
    sub = next((x.strip() for x in native.read_text(encoding="utf-8").splitlines() if x.strip()), ".")
elif (ws / "apps" / app / "tests" / "testcase.yaml").is_file() and \
        "native_sim" in (ws / "apps" / app / "tests" / "testcase.yaml").read_text(encoding="utf-8", errors="replace"):
    sub = "tests"
print(f"NATIVE_DIR {sub}")
PY
)"
app_line="$(printf '%s\n' "$py_out" | sed -n 's/^APP //p')"
native_dir="$(printf '%s\n' "$py_out" | sed -n 's/^NATIVE_DIR //p')"
printf '%s\n' "$py_out" | grep -vE '^(APP|NATIVE_DIR) '
if [ -z "$app_line" ] || [ "$app_line" = "?" ]; then
  echo "Không xác định được app (truyền tham số thứ hai hoặc dùng thư mục job có job.json)" >&2
  exit 2
fi
app="$app_line"
windows_state="$(printf '%s\n' "$py_out" | sed -n 's/^WINDOWS \([A-Z]*\).*/\1/p')"
readme_fail=0
printf '%s\n' "$py_out" | grep -q '^README FAIL' && readme_fail=1

# ---------------------------------------------------------------- BUILD trong container (phụ)
build_ok=1
if command -v west >/dev/null 2>&1 && [ -d "$ZWS" ]; then
  if (cd "$ZWS" && ZEPHYR_TOOLCHAIN_VARIANT="${ZEPHYR_TOOLCHAIN_VARIANT:-gnuarmemb}" \
      GNUARMEMB_TOOLCHAIN_PATH="${GNUARMEMB_TOOLCHAIN_PATH:-/usr}" \
      west build -p always -b gd32f303v_xjob "$ws/apps/$app" -d "$out/$app" -- -DBOARD_ROOT="$ws") \
      >"$out/$app.log" 2>&1; then
    build_ok=0
    echo "BUILD PASS $(grep -E '^\s*(FLASH|RAM):' "$out/$app.log" | awk '{print $1, $2, $3}' | tr '\n' ' ')(log: $out/$app.log)"
  else
    echo "BUILD FAIL (phụ: Zephyr của container khác bản 4.2.0 trên Windows; log: $out/$app.log)"
    grep -E "error|Error" "$out/$app.log" | head -n 10 | sed 's/^/  /'
  fi
else
  echo "BUILD FAIL (không có west hoặc $ZWS)"
fi

# ---------------------------------------------------------------- NATIVE (native_sim)
native_fail=0
if [ -n "$native_dir" ]; then
  nd="$ws/apps/$app/$native_dir"
  if (cd "$ZWS" && ZEPHYR_TOOLCHAIN_VARIANT=host west build -p always -b native_sim/native/64 "$nd" \
      -d "$out/$app-native") >"$out/$app-native.log" 2>&1 \
     && [ -x "$out/$app-native/zephyr/zephyr.exe" ]; then
    run_out="$(timeout 20 "$out/$app-native/zephyr/zephyr.exe" 2>&1)"
    rc=$?
    if [ $rc -eq 0 ] && printf '%s\n' "$run_out" | grep -qE 'PASS|SUCCESSFUL' \
       && ! printf '%s\n' "$run_out" | grep -qE 'PROJECT EXECUTION FAILED|FAIL - '; then
      echo "NATIVE PASS ($native_dir: $(printf '%s\n' "$run_out" | grep -E 'SUITE|PROJECT EXECUTION' | tail -n 1))"
    else
      native_fail=1
      echo "NATIVE FAIL ($native_dir: zephyr.exe rc=$rc)"
      printf '%s\n' "$run_out" | tail -n 15 | sed 's/^/  /'
    fi
  else
    native_fail=1
    echo "NATIVE FAIL ($native_dir: build native_sim lỗi, log: $out/$app-native.log)"
    grep -E "error|Error" "$out/$app-native.log" | head -n 10 | sed 's/^/  /'
  fi
else
  echo "NATIVE NONE (không có VERIFY_NATIVE hay tests/testcase.yaml cho native_sim)"
fi

primary=0
if [ "$windows_state" = "PASS" ]; then
  primary=0
elif [ "$windows_state" = "FAIL" ]; then
  primary=1
else
  primary=$build_ok
fi
exit $(( primary | readme_fail | native_fail ))
