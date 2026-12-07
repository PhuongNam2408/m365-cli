#!/usr/bin/env bash
# Đóng gói một job đã chạy (testruns/<id>) thành .tgz để mang sang máy kiểm tra.
#   devtools/pack_job.sh <testruns/<id>> <out.tgz>
# Bỏ: thư mục build trong ws (build, build_host, Debug, output), mọi .git và __pycache__, hồ sơ Edge
# (home/edge-profile) và cache tài liệu (home/.m365-cli-cache, home/docs-cache). Giữ: job.json, result.json,
# ws_snapshot.json, session_stdout_*.txt, events.log, transcript.jsonl, ws/, home/ (kho dự án, phiên).
# Các script kiểm tra (verify_session.py, verify_xjob.sh, verify_zephyr.sh) nhận file .tgz này hoặc thư mục đã giải nén.
set -euo pipefail

if [ $# -ne 2 ]; then
  echo "Cách dùng: $0 <testruns/<id>> <out.tgz>" >&2
  exit 2
fi
src="${1%/}"
if [ ! -d "$src" ]; then
  echo "Không có thư mục job: $src" >&2
  exit 2
fi
[ -f "$src/job.json" ] || echo "Cảnh báo: $src không có job.json (verify cần file này)" >&2
parent="$(cd "$(dirname "$src")" && pwd)"
name="$(basename "$src")"
out="$2"
case "$out" in
  /*) ;;
  *) out="$(pwd)/$out" ;;
esac
mkdir -p "$(dirname "$out")"

tar -C "$parent" -czf "$out" \
  --exclude="$name/ws/build" --exclude="$name/ws/build_host" \
  --exclude="$name/ws/Debug" --exclude="$name/ws/output" \
  --exclude=".git" --exclude="__pycache__" \
  --exclude="$name/home/edge-profile" --exclude="$name/home/.m365-cli-cache" --exclude="$name/home/docs-cache" \
  "$name"

size="$(du -h "$out" | cut -f1)"
echo "Đã đóng gói $name -> $out ($size)"
