#!/usr/bin/env python3
"""Sinh file job JSON cho daemon (testruns/queue/ trên máy Windows) từ testplans/<suite>.json.

    python3 devtools/make_jobs.py --suite session_e2e --out /tmp/jobs [--tag r1] [--cases ss01_first_start,ss09_big_file_paging]
        [--app-dir C:\\Users\\Admin\\NamNP33\\M365_Github_Copilot_CLI_DIY] [--exe "" | --exe dist\\m365-cli\\m365-cli.exe]
        [--model "Opus 5.5"] [--gen-root testdata/e2e/_gen]

- Đường dẫn trong job là đường dẫn Windows dưới --app-dir (workspace = <app-dir>\\testdata\\e2e\\<fixture>, hoặc
  <app-dir>\\testdata\\e2e\\_gen\\<case> với case cần thư mục sinh ra).
- Case cần thư mục sinh ra (file lớn sinh tất định, ghép nhiều fixture) được ghi vào --gen-root/<case> (mặc định
  testdata/e2e/_gen của repo này): hãy chép testdata/e2e (kể cả _gen) sang <app-dir>\\testdata\\e2e trước khi chạy job.
- id job = <id case>[_<tag>]; mỗi job có "suite" và "case" để devtools/verify_session.py tìm lại kỳ vọng.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from m365_cli import scenarios  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="make_jobs.py", description="Sinh file job JSON từ testplans/<suite>.json")
    ap.add_argument("--suite", required=True, choices=scenarios.SUITES)
    ap.add_argument("--out", required=True, help="thư mục ghi các file <id>.json")
    ap.add_argument("--app-dir", default=scenarios.DEFAULT_APP_DIR, help="thư mục chương trình trên máy Windows")
    ap.add_argument("--exe", default="", help='"" (python -m m365_cli) hoặc dist\\m365-cli\\m365-cli.exe')
    ap.add_argument("--tag", default="", help="hậu tố id job, vd r1 -> ss01_first_start_r1")
    ap.add_argument("--cases", default="", help="chỉ các case này (id, cách nhau bằng dấu phẩy)")
    ap.add_argument("--model", default=None, help="đổi model của job agent (tis_qa, routeros_gd32, zephyr_gd32)")
    ap.add_argument("--gen-root", default=str(scenarios.GEN_DIR), help="nơi ghi thư mục sinh ra của case")
    args = ap.parse_args(argv)

    cases = scenarios.suite_cases(args.suite)
    if args.cases:
        wanted = [x.strip() for x in args.cases.split(",") if x.strip()]
        known = {c["id"] for c in cases}
        unknown = [x for x in wanted if x not in known]
        if unknown:
            print(f"Lỗi: bộ {args.suite} không có case: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c["id"] in wanted]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    generated, total_min = [], 0.0
    for case in cases:
        try:
            job = scenarios.make_job(args.suite, case, app_dir=args.app_dir, exe=args.exe, tag=args.tag,
                                     model=args.model)
        except ValueError as ex:
            print(f"Lỗi: {ex}", file=sys.stderr)
            return 2
        if job.get("kind") == "session" and scenarios.needs_gen(case):
            generated.append(scenarios.materialize(case, Path(args.gen_root)))
        (out / f"{job['id']}.json").write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if job.get("kind") == "session":
            mins = sum(float(r["timeout_min"]) for r in job["runs"])
            what = f"{len(job['runs'])} lượt chạy"
        else:
            mins = float(job["timeout_min"])
            what = f"{len(job['requests'])} yêu cầu"
        total_min += mins
        print(f"{job['id']:<34} {job.get('kind', 'agent'):<8} {what:<14} ≤ {mins:>4.0f} phút  {job['workspace']}")
    print(f"Đã ghi {len(cases)} job vào {out} (tổng thời gian tối đa ≈ {total_min / 60:.1f} giờ).")
    if generated:
        print(f"Đã sinh {len(generated)} thư mục trong {Path(args.gen_root)}: chép lên "
              f"{args.app_dir}\\testdata\\e2e\\_gen\\ trước khi đưa job vào hàng đợi.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
