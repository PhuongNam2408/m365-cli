#!/usr/bin/env python3
"""Kiểm một job E2E đã chạy xong (thư mục testruns/<id> hoặc file .tgz do devtools/pack_job.sh tạo).

    python3 devtools/verify_session.py <thư mục job | job.tgz> [--plan session_e2e|skills_e2e|tis_qa|<file plan .json>]

- Đọc job.json để biết suite/case; tìm kho dự án của job trong home/projects/*/project.json; chạy check_expectations
  (m365_cli/scenarios.py) với kỳ vọng của case; lệnh commands_ok chạy trong ws/ bằng python3 của máy này.
- Job tis_qa: chấm 10 câu trả lời trong result.json bằng check_qa.
- In PASS/FAIL kèm lý do, ghi verify.json (cạnh .tgz: <id>.verify.json), mã thoát 0 = PASS, 1 = FAIL, 2 = lỗi dùng.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from m365_cli import scenarios  # noqa: E402


def _safe_members(tf: tarfile.TarFile) -> list:
    out = []
    for m in tf.getmembers():
        name = m.name.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/") or not (m.isfile() or m.isdir()):
            continue                                   # no absolute paths, no escapes, no links or devices
        out.append(m)
    return out


def extract(tgz: Path, dest: Path) -> Path:
    """Extract a packed job and return the folder that holds job.json."""
    with tarfile.open(tgz) as tf:
        members = _safe_members(tf)
        if hasattr(tarfile, "data_filter"):
            tf.extractall(dest, members=members, filter="data")
        else:
            tf.extractall(dest, members=members)
    found = sorted(dest.glob("job.json")) + sorted(dest.glob("*/job.json")) + sorted(dest.glob("*/*/job.json"))
    if not found:
        raise ValueError(f"{tgz.name} không có job.json")
    return found[0].parent


def load_plan(arg, job: dict) -> dict:
    if arg and arg.endswith(".json"):
        return scenarios.load_plan_file(arg)
    name = arg or job.get("suite")
    if not name:
        raise ValueError("job.json không có 'suite'; dùng --plan")
    return scenarios.load_suite(name)


def find_case(plan: dict, job: dict, jid: str) -> dict:
    cid = job.get("case")
    if cid:
        return scenarios.get_case(plan, cid)
    cases = sorted(scenarios.suite_cases(plan), key=lambda c: -len(c["id"]))
    for c in cases:                                    # older job.json without "case": the id minus its tag
        if jid == c["id"] or jid.startswith(c["id"] + "_"):
            return c
    raise ValueError(f"không xác định được case của job {jid}")


def verify(job_dir: Path, plan_arg) -> dict:
    view = scenarios.load_job(job_dir)
    jid = view.ids[0] if view.ids else job_dir.name
    plan = load_plan(plan_arg, view.job)
    suite = plan.get("suite")
    notes = []
    if suite == "tis_qa":
        failures, ok = scenarios.check_tis(view)
        notes.append(f"TIS {ok}/{len(plan['qa'])} câu đúng")
        if view.result and view.result.get("error"):
            failures.append(f"job báo lỗi: {view.result['error']}")
        return {"id": jid, "suite": suite, "case": "tis_qa", "title": scenarios.TIS_TITLE, "pass": not failures,
                "failures": failures, "notes": notes}
    if suite not in scenarios.SESSION_SUITES:
        raise ValueError(f"bộ {suite}: hãy dùng devtools/verify_xjob.sh hoặc devtools/verify_zephyr.sh")
    case = find_case(plan, view.job, jid)
    if view.store_note:
        notes.append(view.store_note)
    if view.store is not None:
        notes.append(f"kho: home/projects/{view.store.name}")
    failures = scenarios.check_expectations(view, case.get("expect") or {})
    return {"id": jid, "suite": suite, "case": case["id"], "title": case.get("title", ""), "pass": not failures,
            "failures": failures, "notes": notes}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="verify_session.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("job", help="thư mục testruns/<id> hoặc file .tgz của pack_job.sh")
    ap.add_argument("--plan", default=None, help="tên bộ test hoặc file plan .json (mặc định: suite trong job.json)")
    args = ap.parse_args(argv)
    src = Path(args.job)
    tmp = None
    try:
        if src.is_file():
            tmp = Path(tempfile.mkdtemp(prefix="verify_job_"))
            job_dir = extract(src, tmp)
            out_file = src.with_name(f"{job_dir.name}.verify.json")
        elif (src / "job.json").is_file():
            job_dir, out_file = src, src / "verify.json"
        else:
            print(f"Không phải thư mục job (thiếu job.json) hay file .tgz: {src}", file=sys.stderr)
            return 2
        try:
            verdict = verify(job_dir, args.plan)
        except (ValueError, OSError, KeyError) as ex:
            print(f"Lỗi: {ex}", file=sys.stderr)
            return 2
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
    verdict["checked"] = time.strftime("%Y-%m-%d %H:%M:%S")
    head = "PASS" if verdict["pass"] else "FAIL"
    print(f"{head} {verdict['id']} ({verdict['suite']}/{verdict['case']}: {verdict['title']})")
    for f in verdict["failures"]:
        print(f"  - {f}")
    for n in verdict["notes"]:
        print(f"  · {n}")
    out_file.write_text(json.dumps(verdict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if verdict["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
