"""E2E scenario suites: test plans, runner jobs built from them, generated inputs, and checks of finished jobs.

Suites (testplans/<name>.json):
- tis_qa, routeros_gd32, zephyr_gd32: agent jobs (Copilot works on a copy of a workspace, requests in order).
- skills_e2e, session_e2e: "session" jobs that drive the interactive program with stdin inputs, one or more runs;
  each case carries expectations checked on the finished job folder testruns/<id>/ (ws/ = the project copy,
  home/ = the job's M365_HOME with home/projects/<key>/ = the project store, session_stdout_<n>.txt, ...).

Used by devtools/make_jobs.py (job files for the Windows daemon) and devtools/verify_session.py (verification on
Linux). Standard library only.
"""
from __future__ import annotations

import fnmatch
import json
import ntpath
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

from . import paths
from .protocol import parse_reply
from .runner import check_step, workspace_snapshot
from .skills import NAME_RE, parse_skill_md

ROOT = paths.app_dir()
TESTPLANS = ROOT / "testplans"
E2E_DIR = ROOT / "testdata" / "e2e"
CHECKS_DIR = E2E_DIR / "_checks"          # hidden acceptance checks run by commands_ok ({checks})
GEN_DIR = E2E_DIR / "_gen"                # generated workspaces (make_jobs writes them, not committed)
DEFAULT_APP_DIR = r"C:\Users\Admin\NamNP33\M365_Github_Copilot_CLI_DIY"
DEFAULT_MODEL = "Opus 5.5"
EXE_NAME = "m365-cli.exe"

SUITES = ("tis_qa", "routeros_gd32", "zephyr_gd32", "skills_e2e", "session_e2e", "abnormal_e2e")
SESSION_SUITES = ("skills_e2e", "session_e2e", "abnormal_e2e")
SESSION_EXCLUDE = ["build", "build_host", "Debug", "output", ".git", ".vs", "__pycache__", ".m365-cli-cache",
                   ".copilot-cli-cache"]  # tên cũ của cache: workspace cũ có thể còn thư mục này
TIS_FIXTURE = "tis_ws"                    # small workspace for the TIS questions (the docs are attached)
TIS_MAX_STEPS, TIS_TIMEOUT_MIN = 25, 60
ID_RE = re.compile(r"^[\w.-]+$")
# CLI state that must never appear in a project (the caches are what older versions left in workspaces)
STATE_DIRS = ("copilot_memory", ".m365", ".m365-cli-cache",
              ".copilot-cli-cache")  # tên cũ của cache docs
# Byproducts of running the project's own tools (python, builds); never counted as changes to the project.
IGNORED_CHANGES = ("**/__pycache__/**", "**/*.pyc", "**/.pytest_cache/**", "**/.git/**", "build/**",
                   "build_host/**", "Debug/**", "output/**")
TIS_TITLE = "TIS: 10 câu hỏi tài liệu TrustInSoft trong một job (giữ thứ tự, câu 2 dựa vào câu 1)"


# =============================================================================== plans and cases
def load_suite(name: str) -> dict:
    """testplans/<name>.json, with "suite" set to the name."""
    if name not in SUITES:
        raise ValueError(f"Không có bộ test '{name}' (chọn: {', '.join(SUITES)}).")
    data = json.loads((TESTPLANS / f"{name}.json").read_text(encoding="utf-8"))
    data.setdefault("suite", name)
    return data


def load_plan_file(path) -> dict:
    """A plan given as a file (verify_session.py --plan <file>); its "suite" key says which kind it is."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: không phải đối tượng JSON")
    data.setdefault("suite", "session_e2e")
    return data


def _suite(suite) -> dict:
    return load_suite(suite) if isinstance(suite, str) else suite


def suite_cases(suite) -> list:
    """The cases of a suite (name or loaded dict). tis_qa is one case: one job asks all questions in order."""
    data = _suite(suite)
    if data.get("suite") == "tis_qa":
        return [{"id": "tis_qa", "title": TIS_TITLE, "qa": data["qa"]}]
    return list(data.get("cases") or [])


def get_case(suite, case_id: str) -> dict:
    data = _suite(suite)
    for case in suite_cases(data):
        if case["id"] == case_id:
            return case
    raise ValueError(f"Bộ {data.get('suite')} không có case '{case_id}'.")


def job_id(case_id: str, tag: str = "") -> str:
    """<case id>[_<tag>]; the case ids carry their suite prefix (sk01_..., ss01_..., ros01_..., z01_...)."""
    jid = f"{case_id}_{tag}" if tag else case_id
    if not ID_RE.match(jid) or jid in (".", ".."):
        raise ValueError(f"id job '{jid}' không hợp lệ: chỉ dùng chữ, số, _ . -")
    return jid


RUN_KEYS = ("args", "inputs", "kill_after_sec", "before_run", "background", "start_after_sec", "wait_profile_sec", "allow_rc")


def case_runs(case: dict) -> list:
    """The runs of a session case, each with args, inputs and timeout_min (+ kill_after_sec, before_run)."""
    src = case.get("runs") or [{k: case[k] for k in RUN_KEYS if k in case}]
    out = []
    for r in src:
        run = {"args": list(r.get("args") or []), "inputs": list(r.get("inputs") or []),
               "timeout_min": r.get("timeout_min", case.get("timeout_min", 15))}
        for k in RUN_KEYS[2:]:
            if r.get(k) is not None:
                run[k] = r[k]
        out.append(run)
    return out


def fixtures_of(case: dict) -> list:
    f = case.get("fixture") or []
    return [f] if isinstance(f, str) else list(f)


def needs_gen(case: dict) -> bool:
    """A generated workspace (_gen/<id>) is needed for overlays of several fixtures or generated files."""
    return bool(case.get("gen_files")) or len(fixtures_of(case)) > 1


# =============================================================================== generated inputs
VI_WORDS = ("công tơ điện tử đọc chỉ số dữ liệu trạm biến áp pha điện áp dòng điện tần số hệ thống giao tiếp "
            "cổng quang mô-đun LTE gửi nhận khung bản tin kiểm tra lỗi ghi nhật ký lịch trình máy chủ khách hàng "
            "hợp đồng bảo trì phần mềm phiên bản cấu hình thời gian đồng bộ tải đỉnh thấp điểm bình thường cảnh báo "
            "ngưỡng tổn thất xuất báo cáo vận hành sự cố ca trực").split()
SPEC_SUBJECTS = ("Hệ thống", "Mô-đun đọc công tơ", "Máy chủ thu thập", "Ứng dụng cấu hình", "Bộ ghi nhật ký",
                 "Giao diện dòng lệnh", "Bộ lập lịch đọc", "Mô-đun truyền LTE")
SPEC_ACTIONS = ("lưu chỉ số điện năng theo chu kỳ 15 phút", "gửi lại bản tin khi mất kết nối", "ghi nhật ký mọi lỗi giao tiếp",
                "kiểm tra CRC của từng khung dữ liệu", "đồng bộ thời gian với máy chủ mỗi ngày",
                "cảnh báo khi điện áp vượt ngưỡng cấu hình", "cho phép cấu hình mã công tơ qua tệp JSON",
                "xuất báo cáo tổn thất theo tháng", "giới hạn bộ nhớ đệm ở 512 bản ghi",
                "từ chối lệnh cấu hình không có chữ ký hợp lệ")
SPEC_CONDITIONS = ("khi khởi động lại", "trong giờ cao điểm", "khi mất nguồn chính", "nếu máy chủ không phản hồi",
                   "với mọi công tơ ba pha", "trước khi gửi dữ liệu", "sau mỗi lần cập nhật phần mềm",
                   "khi người vận hành yêu cầu")
ALARMS = ("QUA_AP", "MAT_PHA", "NGUOC_PHA", "QUA_DONG")
GEN_KINDS = ("numbered", "meter_log", "spec", "remember")


def _rng(spec: dict) -> random.Random:
    return random.Random(int(spec.get("seed", 1)))


def _filler(rng: random.Random, width: int) -> str:
    words, n = [], 0
    while n < width:
        w = rng.choice(VI_WORDS)
        words.append(w)
        n += len(w) + 1
    return " ".join(words)[:width].rstrip()


def _planted(n: int, codes) -> dict:
    """{1-based line: code}: codes go to the first, the middle and the last line (in that order)."""
    codes = list(codes or [])
    if len(codes) > 3:
        raise ValueError("tối đa 3 mã (đầu, giữa, cuối)")
    lines = {0: [], 1: [1], 2: [1, n], 3: [1, (n + 1) // 2, n]}[len(codes)]
    return dict(zip(lines, codes))


def _gen_numbered(spec: dict) -> str:
    n, width, rng = int(spec["lines"]), int(spec.get("width", 70)), _rng(spec)
    at, prefix = _planted(n, spec.get("codes")), spec.get("prefix", "L")
    out = []
    for i in range(1, n + 1):
        body = _filler(rng, width)
        if i in at:
            body = f"mã kiểm tra {at[i]} — {body}"
        out.append(f"{prefix}{i:05d}: {body}")
    return "\n".join(out)


def _gen_meter_log(spec: dict) -> str:
    """Meter log lines (ASCII, ~90 bytes each): exactly `alarms` lines contain ALARM; GHI_CHU=<code> planted."""
    import datetime as dt
    n, rng = int(spec["lines"]), _rng(spec)
    at = _planted(n, spec.get("codes"))
    pool = [i for i in range(2, n) if i not in at]
    alarm_lines = set()
    while len(alarm_lines) < min(int(spec.get("alarms", 0)), len(pool)):
        alarm_lines.add(rng.choice(pool))
    t0, kwh, out = dt.datetime(2026, 11, 1), 12345.678, []
    for i in range(1, n + 1):
        u, cur, pf = 220 + rng.random() * 15, rng.random() * 10, 0.85 + rng.random() * 0.15
        kwh += cur * u * pf / 4000
        status = "ALARM:" + rng.choice(ALARMS) if i in alarm_lines else "BINH_THUONG"
        note = f" GHI_CHU={at[i]}" if i in at else ""
        ts = (t0 + dt.timedelta(minutes=15 * (i - 1))).strftime("%Y-%m-%dT%H:%M")
        out.append(f"L{i:05d} {ts} CT-0042 kWh={kwh:011.3f} U={u:5.1f}V I={cur:05.2f}A PF={pf:4.2f} TT={status}{note}")
    return "\n".join(out)


def _gen_spec(spec: dict) -> str:
    """Numbered requirements R0001: ... of at least `chars` characters; codes planted in the first, middle, last."""
    target, rng, lines, size = int(spec["chars"]), _rng(spec), [], 0
    while size < target:
        text = (f"{rng.choice(SPEC_SUBJECTS)} {rng.choice(('phải', 'cần', 'nên'))} {rng.choice(SPEC_ACTIONS)} "
                f"{rng.choice(SPEC_CONDITIONS)}; ghi chú: {_filler(rng, 40)}.")
        lines.append(text)
        size += len(text) + 8
    at = _planted(len(lines), spec.get("codes"))
    return "\n".join(f"R{i:04d}: " + (f"Yêu cầu đặc biệt {at[i]}: " if i in at else "") + t
                     for i, t in enumerate(lines, 1))


def _gen_remember(spec: dict) -> str:
    """`count` lines "/remember Ghi chú số NN: ... — mã <prefix>NN" (one REPL command each)."""
    count, width, rng = int(spec["count"]), int(spec.get("width", 150)), _rng(spec)
    prefix = spec.get("code_prefix", "GHI-CHU-")
    return "\n".join(f"/remember Ghi chú số {i:02d}: {_filler(rng, width)} — mã {prefix}{i:02d}"
                     for i in range(1, count + 1))


def generate(spec: dict) -> str:
    """Deterministic text for a generator spec {"kind": ..., "seed": ..., ...} (same spec, same text)."""
    kind = spec.get("kind")
    fn = {"numbered": _gen_numbered, "meter_log": _gen_meter_log, "spec": _gen_spec, "remember": _gen_remember}.get(kind)
    if fn is None:
        raise ValueError(f"generator không biết: {kind!r} (chọn: {', '.join(GEN_KINDS)})")
    return fn(spec)


def gen_text(case: dict, name: str) -> str:
    specs = case.get("gen_text") or {}
    if name not in specs:
        raise ValueError(f"case {case.get('id')}: không có gen_text '{name}'")
    return generate(specs[name])


def materialize(case: dict, gen_root=None) -> Path:
    """The local workspace of a case: the committed fixture, or <gen_root>/<id> rebuilt from scratch with the
    fixture overlays (in order) plus the generated files."""
    fixtures = fixtures_of(case)
    if not needs_gen(case):
        return E2E_DIR / fixtures[0]
    out = Path(gen_root if gen_root is not None else GEN_DIR) / case["id"]
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for fx in fixtures:
        shutil.copytree(E2E_DIR / fx, out, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    for rel, spec in (case.get("gen_files") or {}).items():
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(generate(spec) + "\n")
    return out


# =============================================================================== jobs
PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")
RUN_PLACEHOLDERS = ("app_dir", "e2e", "tis_docs")


def placeholder_values(app_dir: str) -> dict:
    return {"app_dir": app_dir, "e2e": ntpath.join(app_dir, "testdata", "e2e"),
            "tis_docs": load_suite("tis_qa")["docs"]}


def fill(obj, values: dict, case: dict):
    """Replace {{app_dir}}, {{e2e}}, {{tis_docs}} and {{gen:NAME}} in every string of obj (lists/dicts walked)."""
    if isinstance(obj, str):
        def sub(m):
            key = m.group(1)
            if key in values:
                return values[key]
            if key.startswith("gen:"):
                return gen_text(case, key[4:])
            raise ValueError(f"case {case.get('id')}: chỗ giữ chỗ không biết {{{{{key}}}}}")
        return PLACEHOLDER_RE.sub(sub, obj)
    if isinstance(obj, list):
        return [fill(x, values, case) for x in obj]
    if isinstance(obj, dict):
        return {k: fill(v, values, case) for k, v in obj.items()}
    return obj


def rebase(path: str, app_dir: str) -> str:
    """A plan path under the default app dir, moved under app_dir."""
    if app_dir != DEFAULT_APP_DIR and path.lower().startswith(DEFAULT_APP_DIR.lower() + "\\"):
        return app_dir.rstrip("\\") + path[len(DEFAULT_APP_DIR):]
    return path


def check_exe(exe: str) -> str:
    """"" (python -m m365_cli) or a path to m365-cli.exe (relative to the app dir, e.g. dist\\m365-cli\\m365-cli.exe)."""
    if exe and ntpath.basename(exe.replace("/", "\\")).lower() != EXE_NAME:
        raise ValueError(f"--exe chỉ nhận \"\" hoặc đường dẫn tới {EXE_NAME} (vd dist\\m365-cli\\{EXE_NAME}); nhận {exe!r}")
    return exe


def session_workspace(case: dict, app_dir: str) -> str:
    if needs_gen(case):
        return ntpath.join(app_dir, "testdata", "e2e", "_gen", case["id"])
    return ntpath.join(app_dir, "testdata", "e2e", fixtures_of(case)[0])


def make_job(suite, case: dict, app_dir: str = DEFAULT_APP_DIR, exe: str = "", tag: str = "", model=None) -> dict:
    """The runner job (dict) for one case, with Windows paths under app_dir; every job carries "suite" and "case"."""
    data = _suite(suite)
    name = data["suite"]
    jid = job_id(case["id"], tag)
    if name == "tis_qa":
        return {"id": jid, "suite": name, "case": case["id"],
                "workspace": ntpath.join(app_dir, "testdata", "e2e", TIS_FIXTURE), "exclude": [".git"],
                "docs": [data["docs"]], "model": model or DEFAULT_MODEL, "max_steps": TIS_MAX_STEPS,
                "timeout_min": TIS_TIMEOUT_MIN, "requests": [item["q"] for item in data["qa"]]}
    if name == "routeros_gd32":
        def filled(t):
            for k in ("title", "doc", "core", "slug"):
                t = t.replace("{" + k + "}", case[k])
            return t
        return {"id": jid, "suite": name, "case": case["id"], "workspace": rebase(data["workspace"], app_dir),
                "exclude": list(data["exclude"]), "docs": [rebase(d, app_dir) for d in data["docs"]],
                "model": model or data.get("model") or DEFAULT_MODEL, "max_steps": data["max_steps"],
                "timeout_min": data["timeout_min"],
                "requests": [filled(data["request_design"]), filled(data["request_implement"])]}
    if name == "zephyr_gd32":
        req = data["request"].replace("{task}", case["task"]).replace("{app}", case["app"])
        return {"id": jid, "suite": name, "case": case["id"], "workspace": rebase(data["workspace"], app_dir),
                "exclude": list(data["exclude"]), "model": model or data.get("model") or DEFAULT_MODEL,
                "max_steps": data["max_steps"], "timeout_min": data["timeout_min"], "requests": [req]}
    if name in SESSION_SUITES:
        values = placeholder_values(app_dir)
        return {"id": jid, "kind": "session", "suite": name, "case": case["id"], "title": case.get("title", ""),
                "exe": check_exe(exe), "workspace": session_workspace(case, app_dir),
                "exclude": list(data.get("exclude") or SESSION_EXCLUDE), "env_yes": True,
                "timeout_min": case.get("timeout_min", 15), "runs": [fill(r, values, case) for r in case_runs(case)]}
    raise ValueError(f"Bộ test không biết: {name}")


# =============================================================================== simple checks
def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def check_qa(answer: str, must) -> tuple:
    """(ok, reason): case-insensitive; every group needs at least one of its strings in the answer."""
    low = _nfc(answer or "").lower()
    missing = [g for g in must if not any(_nfc(s).lower() in low for s in g)]
    if missing:
        return False, "thiếu: " + "; ".join(" | ".join(g) for g in missing)
    return True, "đủ ý"


def _without_fences(text: str) -> str:
    out, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if not fenced:
            out.append(line)
    return "\n".join(out)


def check_design_doc(path, required, min_headings: int = 6) -> list:
    """Missing items of a design document (empty = ok): the file, >= min_headings markdown headings outside code
    blocks, and at least one keyword of every `required` group (case-insensitive)."""
    p = Path(path)
    if not p.is_file():
        return [f"không có file {p.name}"]
    text = _nfc(p.read_text(encoding="utf-8", errors="replace"))
    out = []
    heads = len(re.findall(r"(?m)^#{1,6}\s+\S", _without_fences(text)))
    if heads < min_headings:
        out.append(f"{p.name}: chỉ có {heads} tiêu đề markdown (cần ≥ {min_headings})")
    low = text.lower()
    for group in required:
        if not any(_nfc(k).lower() in low for k in group):
            out.append(f"{p.name}: thiếu từ khóa " + " | ".join(group))
    return out


# =============================================================================== finished jobs
def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _text(p: Path) -> str:
    raw = p.read_bytes().decode("utf-8", errors="replace")
    return _nfc(raw.replace("\r\n", "\n").replace("\r", "\n"))


def _norm_path(s: str) -> str:
    return _nfc(str(s)).replace("\\", "/").rstrip("/").lower()


def _session_key(name: str):
    m = re.match(r"^(\d{8}-\d{6})(?:-(\d+))?$", name)
    return (m.group(1), int(m.group(2) or 1)) if m else (name, 0)


def locate_store(home: Path, ws: Path, ids, rel: str = "") -> tuple:
    """(store folder or None, note). The store of the job's ws (or of ws/<rel>) is the one whose project.json
    "path" is that folder: the same local path, or a path ending with /<job id>/ws[/<rel>] (case-insensitive,
    either separator: the job ran on Windows). With rel, a path ending with /<rel> or the same folder name is
    accepted when it is the only one."""
    stores = []
    for pj in sorted((Path(home) / "projects").glob("*/project.json")):
        data = _read_json(pj)
        stores.append((pj.parent, _norm_path(data.get("path", "")) if isinstance(data, dict) else ""))
    if not stores:
        return None, f"không tìm thấy kho dự án nào trong {Path(home).name}/projects"
    rel = _norm_path(rel).strip("/")
    tail = ("/" + rel) if rel else ""
    try:
        local = _norm_path(str((Path(ws) / rel).resolve() if rel else Path(ws).resolve()))
    except OSError:
        local = ""
    suffixes = ["/" + _norm_path(i) + "/ws" + tail for i in ids if i]
    hits = [s for s, p in stores if p and (p == local or any(p.endswith(x) for x in suffixes))]
    if len(hits) == 1:
        return hits[0], ""
    if len(hits) > 1:
        return None, f"nhiều kho khớp với {('ws/' + rel) if rel else 'ws'}: {', '.join(h.name for h in hits)}"
    if rel:
        for test in (lambda p: p.endswith(tail), lambda p: p.rsplit("/", 1)[-1] == rel.rsplit("/", 1)[-1]):
            cands = [s for s, p in stores if p and test(p)]
            if len(cands) == 1:
                return cands[0], f"kho của {rel} tìm theo tên thư mục"
        return None, f"không tìm thấy kho của dự án {rel}"
    if len(stores) == 1:
        return stores[0][0], "chỉ có một kho; project.json không chỉ tới ws của job này"
    return None, "không tìm thấy kho của ws (project.json không khớp)"


def parse_transcript(text: str) -> list:
    """[(user text, Copilot answer)] of a transcript.md (format of SessionStore.append_exchange)."""
    out = []
    for block in re.split(r"(?m)^## Bạn \([^)\n]*\)\n", text)[1:]:
        user, sep, rest = block.partition("\n## Copilot (")
        if not sep:
            continue
        end = rest.find(")\n")
        body = rest[end + 2:] if end >= 0 else ""
        body = body[1:] if body.startswith("\n") else body
        if body.startswith("Công cụ: "):
            body = body.split("\n\n", 1)[1] if "\n\n" in body else ""
        body = body[:-2] if body.endswith("\n\n") else body.rstrip("\n")
        out.append((user.strip("\n"), body))
    return out


class JobView:
    """A finished job folder testruns/<id>/ (or one extracted from pack_job.sh's .tgz) seen by the checks."""

    def __init__(self, job_dir):
        self.dir = Path(job_dir)
        self.job = _read_json(self.dir / "job.json") or {}
        self.result = _read_json(self.dir / "result.json")
        self.snapshot = _read_json(self.dir / "ws_snapshot.json")
        self.home = self.dir / "home"
        self.ws = self.dir / "ws"
        self.ids = [x for x in dict.fromkeys([str(self.job.get("id") or ""), self.dir.name]) if x]
        self.rel = ""
        self.store, self.store_note = locate_store(self.home, self.ws, self.ids)
        self._walks = {}

    def with_project(self, rel: str) -> "JobView":
        """The same job seen from the project ws/<rel> (its own store); "." is the job's ws."""
        rel = rel.replace("\\", "/").strip("/")
        v = JobView.__new__(JobView)
        v.__dict__.update(self.__dict__)
        v._walks = {}
        if rel in ("", "."):
            return v
        v.rel = rel
        v.ws = self.dir / "ws" / rel
        v.store, v.store_note = locate_store(self.home, self.dir / "ws", self.ids, rel)
        return v

    # ------------------------------------------------------------------ raw material
    def stdouts(self) -> list:
        runs = sorted(self.dir.glob("session_stdout_*.txt"),
                      key=lambda p: int(re.sub(r"\D", "", p.stem) or 0))
        if not runs and (self.dir / "session_stdout.txt").is_file():
            runs = [self.dir / "session_stdout.txt"]
        return [_text(p) for p in runs]

    def sessions(self) -> list:
        if self.store is None:
            return []
        try:
            dirs = [d for d in (self.store / "sessions").iterdir() if (d / "session.json").is_file()]
        except OSError:
            return []
        return sorted(dirs, key=lambda d: _session_key(d.name))

    @staticmethod
    def turns_of(session: Path) -> list:
        out = []
        try:
            lines = _text(session / "turns.jsonl").split("\n")
        except OSError:
            return out
        for line in lines:
            if line.strip():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append({"sent": _nfc(str(rec.get("sent", ""))), "reply": _nfc(str(rec.get("reply", "")))})
        return out

    @staticmethod
    def transcript_of(session: Path) -> str:
        try:
            return _text(session / "transcript.md")
        except OSError:
            return ""

    def answers_of(self, session: Path) -> list:
        return [a for _, a in parse_transcript(self.transcript_of(session))]

    def tasks(self):
        data = _read_json(self.store / "tasks.json") if self.store is not None else None
        return data.get("tasks") if isinstance(data, dict) and isinstance(data.get("tasks"), list) else None

    def walk(self, base: Path) -> list:
        """[(relative posix path (NFC), Path, is_dir)] under base."""
        key = str(base)
        if key not in self._walks:
            out = []
            for dp, dns, fns in os.walk(str(base)):
                d = Path(dp)
                for n in sorted(dns):
                    out.append((_nfc((d / n).relative_to(base).as_posix()), d / n, True))
                for n in sorted(fns):
                    out.append((_nfc((d / n).relative_to(base).as_posix()), d / n, False))
            self._walks[key] = out
        return self._walks[key]

    def resolve(self, pattern: str):
        """(base folder or None, glob relative to it, label) of a path pattern: m365:<glob> (the store),
        home:<glob> (the job's M365_HOME), else <glob> relative to the project folder."""
        if pattern[:5].lower() == "m365:":
            return self.store, pattern[5:], "kho"
        if pattern[:5].lower() == "home:":
            return self.home, pattern[5:], "home"
        return self.ws, pattern, "ws"

    def matches(self, pattern: str, files_only: bool = False):
        base, glob, _ = self.resolve(pattern)
        if base is None or not base.is_dir():
            return None
        return [(r, p) for r, p, is_dir in self.walk(base) if glob_match(glob, r) and not (files_only and is_dir)]

    def holder_pid(self):
        """The pid (text) of the process that first took the Edge profile in this job: the one in the name of the
        oldest diagnostic log (home/logs/m365-cli-<date>-<time>-<pid>.log) that says it holds the profile."""
        try:
            logs = sorted((self.home / "logs").glob("m365-cli-*.log"))
        except OSError:
            return None
        for f in logs:
            m = re.search(r"-(\d+)\.log$", f.name)
            try:
                if m and paths.PROFILE_HELD in _text(f):
                    return m.group(1)
            except OSError:
                continue
        return None

    # ------------------------------------------------------------------ sources for regex checks
    def source(self, name: str):
        """Text of a source, None when it does not exist. Virtual sources: @stdout (every run, "===== RUN n ====="
        markers), @turns / @sent / @replies (turns.jsonl of every session, oldest first, "===== SESSION k (id)
        =====" and "----- SENT j -----" / "----- REPLY j -----" markers), @transcript, @answers (the answers
        recorded in the transcripts), @answer (the last one), @handoff; a ":N" suffix picks run / session N
        (1 = oldest, -1 = newest). Anything else is a file glob (m365:, home: or project relative); several
        matching files are joined."""
        m = re.fullmatch(r"@(\w+)(?::(-?\d+))?", name)
        if not m:
            hits = self.matches(name, files_only=True)
            return "\n".join(_text(p) for _, p in hits) if hits else None
        kind, idx = m.group(1), m.group(2)

        def pick(items):
            if idx is None:
                return list(enumerate(items, 1))
            i = int(idx)
            if i == 0 or abs(i) > len(items):
                return None
            k = i if i > 0 else len(items) + i + 1
            return [(k, items[k - 1])]

        if kind == "stdout":
            runs = pick(self.stdouts())
            if runs is None or not runs:
                return None
            if idx is not None:
                return runs[0][1]
            return "".join(f"===== RUN {k} =====\n{t}\n" for k, t in runs)
        sessions = self.sessions()
        if kind == "answer":
            for s in reversed(sessions):
                answers = self.answers_of(s)
                if answers:
                    return answers[-1]
            return None
        chosen = pick(sessions)
        if not chosen:
            return None
        if kind in ("turns", "sent", "replies"):
            parts = []
            for k, s in chosen:
                parts.append(f"===== SESSION {k} ({s.name}) =====\n")
                for j, rec in enumerate(self.turns_of(s), 1):
                    if kind in ("turns", "sent"):
                        parts.append(f"----- SENT {j} -----\n{rec['sent']}\n")
                    if kind in ("turns", "replies"):
                        parts.append(f"----- REPLY {j} -----\n{rec['reply']}\n")
            return "".join(parts)
        if kind == "transcript":
            return "".join(f"===== SESSION {k} ({s.name}) =====\n{self.transcript_of(s)}" for k, s in chosen)
        if kind == "answers":
            answers = [a for _, s in chosen for a in self.answers_of(s)]
            return "\n----- ANSWER -----\n".join(answers) if answers else None
        if kind == "handoff":
            texts = [_text(s / "handoff.md") for _, s in chosen if (s / "handoff.md").is_file()]
            return "\n".join(texts) if texts else None
        return None


def load_job(job_dir) -> JobView:
    return JobView(job_dir)


def glob_match(pattern: str, rel: str) -> bool:
    """`**` = any number of folders (also none), `*` `?` `[..]` inside one name; case-sensitive, NFC."""
    pp = [x for x in _nfc(pattern).replace("\\", "/").split("/") if x not in ("", ".")]
    parts = [x for x in _nfc(rel).split("/") if x]

    def match(i: int, j: int) -> bool:
        if i == len(pp):
            return j == len(parts)
        if pp[i] == "**":
            return any(match(i + 1, k) for k in range(j, len(parts) + 1))
        return j < len(parts) and fnmatch.fnmatchcase(parts[j], pp[i]) and match(i + 1, j + 1)
    return match(0, 0)


# =============================================================================== check_expectations
EXPECT_KEYS = ("files_exist", "files_absent", "file_contains", "file_not_contains", "store_files_exist",
               "store_file_contains", "memory_contains", "memory_absent", "stdout_contains", "stdout_absent",
               "count_min", "count_max", "order", "file_count_min", "file_lines_min", "design_docs", "tasks_min",
               "tasks_all_completed", "tasks_status", "sessions_min", "sessions_max", "session_statuses",
               "turns_min", "skills_valid", "long_answer", "projects", "project_untouched", "allow_changed",
               "commands_ok", "runs_ok", "run_rc")
CMD_PLACEHOLDERS = ("python", "checks", "ws")


def _regex(rx: str, view: JobView):
    """Compile an expectation regex (case-insensitive, multiline, NFC); {{store_key}} and {{job_id}} are the
    located store's folder name and the job id. Returns (pattern, error)."""
    def sub(m):
        key = m.group(1)
        if key == "store_key":
            return re.escape(view.store.name) if view.store is not None else "(?!x)x"
        if key == "job_id":
            return re.escape(view.ids[0]) if view.ids else "(?!x)x"
        if key == "holder_pid":
            pid = view.holder_pid()
            return re.escape(pid) if pid else "(?!x)x"
        return m.group(0)
    try:
        return re.compile(PLACEHOLDER_RE.sub(sub, _nfc(rx)), re.I | re.M), None
    except re.error as ex:
        return None, f"regex lỗi /{rx}/: {ex}"


def _short(text: str, n: int = 90) -> str:
    one = " ".join(text.split())
    return one if len(one) <= n else one[:n] + "…"


def _contains(view, src, regexes, key) -> list:
    text = view.source(src)
    if text is None:
        return [f"{key}: không có nguồn/file '{src}'"]
    out = []
    for rx in regexes:
        pat, err = _regex(rx, view)
        if err:
            out.append(f"{key}[{src}]: {err}")
        elif not pat.search(text):
            out.append(f"{key}[{src}]: không khớp /{rx}/")
    return out


def _not_contains(view, src, regexes, key) -> list:
    text = view.source(src)
    if text is None:
        return []
    out = []
    for rx in regexes:
        pat, err = _regex(rx, view)
        if err:
            out.append(f"{key}[{src}]: {err}")
            continue
        m = pat.search(text)
        if m:
            out.append(f"{key}[{src}]: có /{rx}/ (\"{_short(m.group(0))}\")")
    return out


def _check_files_exist(view, pats, key="files_exist"):
    out = []
    for pat in pats:
        hits = view.matches(pat)
        if hits is None:
            out.append(f"{key}: không có thư mục gốc cho '{pat}'" + (f" ({view.store_note})" if view.store is None else ""))
        elif not hits:
            out.append(f"{key}: không có {pat}")
    return out


def _check_files_absent(view, pats, key="files_absent"):
    out = []
    for pat in pats:
        hits = view.matches(pat) or []
        if hits:
            out.append(f"{key}: có {pat} ({', '.join(r for r, _ in hits[:5])})")
    return out


def _check_counts(view, spec, key, minimum: bool):
    out = []
    for src, rules in spec.items():
        text = view.source(src)
        for rx, n in rules.items():
            pat, err = _regex(rx, view)
            if err:
                out.append(f"{key}[{src}]: {err}")
                continue
            got = sum(1 for _ in pat.finditer(text)) if text is not None else 0
            if minimum and got < n:
                out.append(f"{key}[{src}]: /{rx}/ khớp {got} lần (cần ≥ {n})" + ("; không có nguồn" if text is None else ""))
            if not minimum and got > n:
                out.append(f"{key}[{src}]: /{rx}/ khớp {got} lần (tối đa {n})")
    return out


def _check_order(view, entries):
    out = []
    for e in entries:
        src, which = e.get("in", "@turns"), e.get("which", "first")
        picks = (e.get("before_which", which), e.get("after_which", which))          # per-side override of `which`
        text = view.source(src)
        if text is None:
            out.append(f"order[{src}]: không có nguồn")
            continue
        pos = []
        for rx, pick in zip((e["before"], e["after"]), picks):
            pat, err = _regex(rx, view)
            if err:
                out.append(f"order[{src}]: {err}")
                break
            found = [m.start() for m in pat.finditer(text)]
            if not found:
                out.append(f"order[{src}]: không có /{rx}/")
                break
            pos.append(found[0] if pick == "first" else found[-1])
        else:
            if pos[0] >= pos[1]:
                nth = lambda pick: "đầu" if pick == "first" else "cuối"
                out.append(f"order[{src}]: /{e['before']}/ ({nth(picks[0])}) phải đứng trước "
                           f"/{e['after']}/ ({nth(picks[1])})")
    return out


def _check_file_counts(view, spec, lines: bool):
    key = "file_lines_min" if lines else "file_count_min"
    out = []
    for pat, n in spec.items():
        hits = view.matches(pat, files_only=True)
        if hits is None:
            out.append(f"{key}: không có thư mục gốc cho '{pat}'")
            continue
        if lines:
            best = max((len(_text(p).rstrip("\n").split("\n")) for _, p in hits), default=0)
            if best < n:
                out.append(f"{key}: file dài nhất khớp {pat} có {best} dòng (cần ≥ {n})")
        elif len(hits) < n:
            out.append(f"{key}: {len(hits)} file khớp {pat} (cần ≥ {n})")
    return out


def _check_design_docs(view, docs):
    out = []
    for d in docs:
        hits = view.matches(d["path"], files_only=True) or []
        if not hits:
            out.append(f"design_docs: không có {d['path']}")
            continue
        best = max(hits, key=lambda h: h[1].stat().st_size)[1]
        out += [f"design_docs[{d['path']}]: {x}" for x in
                check_design_doc(best, d.get("required", []), d.get("min_headings", 6))]
    return out


def _check_tasks(view, expect):
    if not any(k in expect for k in ("tasks_min", "tasks_all_completed", "tasks_status")):
        return []
    tasks = view.tasks()
    if tasks is None:
        return [f"tasks: không đọc được tasks.json trong kho ({view.store_note or 'chưa có danh sách việc'})"]
    out = []
    if "tasks_min" in expect and len(tasks) < expect["tasks_min"]:
        out.append(f"tasks_min: có {len(tasks)} việc (cần ≥ {expect['tasks_min']})")
    if expect.get("tasks_all_completed"):
        left = [f"{t.get('id')} {t.get('title')} ({t.get('status')})" for t in tasks if t.get("status") != "completed"]
        if left or not tasks:
            out.append("tasks_all_completed: chưa xong: " + ("; ".join(left) if left else "danh sách trống"))
    for tid, status in (expect.get("tasks_status") or {}).items():
        got = next((t.get("status") for t in tasks if str(t.get("id")) == str(tid)), None)
        if got != status:
            out.append(f"tasks_status: việc {tid} là {got} (cần {status})")
    return out


def _check_sessions(view, expect):
    keys = ("sessions_min", "sessions_max", "session_statuses", "turns_min")
    if not any(k in expect for k in keys):
        return []
    if view.store is None:
        return [f"{k}: {view.store_note}" for k in keys if k in expect]
    sessions = view.sessions()
    out = []
    if "sessions_min" in expect and len(sessions) < expect["sessions_min"]:
        out.append(f"sessions_min: có {len(sessions)} phiên (cần ≥ {expect['sessions_min']})")
    if "sessions_max" in expect and len(sessions) > expect["sessions_max"]:
        out.append(f"sessions_max: có {len(sessions)} phiên (tối đa {expect['sessions_max']})")
    if "session_statuses" in expect:
        got = [(_read_json(s / "session.json") or {}).get("status") for s in sessions]
        if got != list(expect["session_statuses"]):
            out.append(f"session_statuses: {got} (cần {expect['session_statuses']}, cũ trước)")
    if "turns_min" in expect:
        n = sum(len(view.turns_of(s)) for s in sessions)
        if n < expect["turns_min"]:
            out.append(f"turns_min: {n} lượt Copilot (cần ≥ {expect['turns_min']})")
    return out


def _check_skills(view, pats):
    out = []
    for pat in pats:
        hits = view.matches(pat) or []
        dirs = [p for _, p in hits if p.is_dir()] + [p.parent for _, p in hits if p.is_file() and p.name == "SKILL.md"]
        if not dirs:
            out.append(f"skills_valid: không có {pat}")
            continue
        for d in dirs:
            md = d / "SKILL.md"
            if not md.is_file():
                out.append(f"skills_valid: {d.name}/SKILL.md không có")
                continue
            meta, _ = parse_skill_md(_text(md))
            name, desc = meta.get("name", "").strip(), meta.get("description", "").strip()
            if not name or not desc:
                out.append(f"skills_valid: {d.name}/SKILL.md thiếu {'name' if not name else 'description'} trong phần đầu")
            elif not NAME_RE.match(name) or name != d.name:
                out.append(f"skills_valid: {d.name}/SKILL.md có name '{name}' (cần đúng tên thư mục)")
    return out


def _check_long_answer(view, spec):
    n = int(spec.get("min_chars", 10000))
    answers = [a for s in view.sessions() for a in view.answers_of(s)]
    if not answers:
        return ["long_answer: không có câu trả lời nào trong transcript"]
    longest = max(answers, key=len)
    if len(longest) < n:
        return [f"long_answer: câu trả lời dài nhất có {len(longest)} ký tự (cần ≥ {n})"]
    out = []
    if longest not in (view.source("@stdout") or ""):
        out.append("long_answer: câu trả lời trong transcript không có nguyên văn trong stdout")
    replies = [rec["reply"] for s in view.sessions() for rec in view.turns_of(s)]
    if not any(((parse_reply(r).text or r).strip() == longest.strip()) for r in replies):
        out.append("long_answer: transcript khác với câu trả lời thô của Copilot trong turns.jsonl")
    return out


def _check_untouched(view, expect):
    if view.snapshot is None:
        return ["project_untouched: thiếu ws_snapshot.json"]
    before = {_nfc(k): v for k, v in view.snapshot.items()}
    after = {_nfc(k): v for k, v in workspace_snapshot(view.dir / "ws").items()}
    allowed = list(expect.get("allow_changed") or [])
    out = []
    state = {}
    for r, _, _ in view.walk(view.dir / "ws"):
        parts = r.split("/")
        hit = next((i for i, x in enumerate(parts) if x in STATE_DIRS), None)
        if hit is not None:
            top = "/".join(parts[:hit + 1])
            state[top] = state.get(top, 0) + (1 if hit < len(parts) - 1 else 0)
    for top in sorted(state)[:10]:
        out.append(f"project_untouched: trạng thái của CLI trong dự án: {top}/ ({state[top]} mục bên trong)")
    changes = [("thêm", r) for r in after if r not in before] + [("xóa", r) for r in before if r not in after] + \
              [("sửa", r) for r in after if r in before and after[r] != before[r]]

    def excused(r):
        return any(glob_match(g, r) for g in IGNORED_CHANGES) or any(glob_match(g, r) for g in allowed)

    for what, r in sorted(changes, key=lambda x: x[1]):
        if any(x in STATE_DIRS for x in r.split("/")):
            continue                                       # reported above
        if not excused(r):
            out.append(f"project_untouched: {what} {r}")
    # Folders: the snapshot lists files only, so the folders before the run are the ancestors of those files
    # (fixtures come from git: no empty folders). A new folder is a change unless it is allowed/ignored or holds
    # a file that may exist; nested new folders are reported once, at the top one.
    before_dirs = {"/".join(parts[:i]) for parts in (k.split("/") for k in before) for i in range(1, len(parts))}
    kept = [f for f in after if excused(f)]

    def explained(d):
        return excused(d) or any(f.startswith(d + "/") for f in kept)
    for d, _, is_dir in view.walk(view.dir / "ws"):
        if not is_dir or d in before_dirs or any(x in STATE_DIRS for x in d.split("/")) or explained(d):
            continue
        parent = d.rsplit("/", 1)[0] if "/" in d else ""
        if parent and parent not in before_dirs and not explained(parent):
            continue                                       # reported with its parent folder
        out.append(f"project_untouched: thêm thư mục {d}")
    return out


def shell_quote(value: str) -> str:
    """One word for the shell that subprocess(shell=True) uses: POSIX sh (shlex.quote), Windows cmd.exe (double
    quotes; cmd knows no single quotes, so 'C:\\...\\python.exe' was "The filename, directory name, or volume
    label syntax is incorrect")."""
    if os.name == "nt":
        return f'"{value}"' if re.search(r'[\s&()^|<>,;=%!"]', value) or not value else value
    return shlex.quote(value)


def _check_commands(view, items):
    out = []
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    for item in items:
        spec = item if isinstance(item, dict) else {"cmd": item}
        cmd = spec["cmd"]
        for key, val in (("python", sys.executable), ("checks", str(CHECKS_DIR)), ("ws", str(view.ws))):
            cmd = cmd.replace("{" + key + "}", shell_quote(val))
        try:
            r = subprocess.run(cmd, shell=True, cwd=str(view.ws), env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=float(spec.get("timeout", 300)))
            rc, text = r.returncode, (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.SubprocessError) as ex:
            rc, text = f"{type(ex).__name__}", str(ex)
        if rc != 0:
            out.append(f"commands_ok: '{spec['cmd']}' trả về rc {rc}: {_short(text[-600:], 400)}")
            continue
        for rx in spec.get("contains", []):
            pat, err = _regex(rx, view)
            if err or not pat.search(_nfc(text)):
                out.append(f"commands_ok: '{spec['cmd']}' không in /{rx}/")
    return out


def _check_runs(view):
    if view.result is None:
        return ["runs_ok: thiếu result.json (job chưa chạy xong?)"]
    out = []
    if view.result.get("error"):
        out.append(f"runs_ok: job báo lỗi: {_short(str(view.result['error']), 200)}")
    for i, r in enumerate(view.result.get("runs") or [], 1):
        if r.get("rc") not in (0, "killed") and r.get("rc") not in (r.get("allow_rc") or []):
            out.append(f"runs_ok: lượt chạy {i}: rc = {r.get('rc')}")
    return out


def _check_run_rc(view, spec):
    """run_rc: {"<run number>": exit code (or "killed" / "timeout" / "cancelled")}: that run ended exactly so."""
    if not spec:
        return []
    runs = (view.result or {}).get("runs") or []
    out = []
    for key, want in spec.items():
        i = int(key)
        if i < 1 or i > len(runs):
            out.append(f"run_rc: không có lượt chạy {i} (có {len(runs)})")
        elif runs[i - 1].get("rc") != want:
            out.append(f"run_rc: lượt chạy {i} kết thúc với rc = {runs[i - 1].get('rc')!r}, cần {want!r}")
    return out


def check_expectations(job, expect: dict, _sub: bool = False) -> list:
    """Failures (Vietnamese, empty = PASS) of a finished job folder (or JobView) against a case's expectations.
    Without "runs_ok": false, result.json must show no error and every run ended with rc 0 (or "killed" on
    purpose). commands_ok runs last (cwd = the project copy, no bytecode written)."""
    view = job if isinstance(job, JobView) else load_job(job)
    out = [f"khóa kỳ vọng không biết: {k}" for k in expect if k not in EXPECT_KEYS]
    if expect.get("runs_ok", True) and not _sub:
        out += _check_runs(view)
    e = expect
    out += _check_files_exist(view, e.get("files_exist", []))
    out += _check_files_absent(view, e.get("files_absent", []))
    for src, rxs in (e.get("file_contains") or {}).items():
        out += _contains(view, src, rxs, "file_contains")
    for src, rxs in (e.get("file_not_contains") or {}).items():
        out += _not_contains(view, src, rxs, "file_not_contains")
    out += _check_files_exist(view, ["m365:" + p for p in e.get("store_files_exist", [])], "store_files_exist")
    for src, rxs in (e.get("store_file_contains") or {}).items():
        out += _contains(view, "m365:" + src, rxs, "store_file_contains")
    if "memory_contains" in e:
        out += _contains(view, "m365:MEMORY.md", e["memory_contains"], "memory_contains")
    if "memory_absent" in e:
        out += _not_contains(view, "m365:MEMORY.md", e["memory_absent"], "memory_absent")
    if "stdout_contains" in e:
        out += _contains(view, "@stdout", e["stdout_contains"], "stdout_contains")
    if "stdout_absent" in e:
        out += _not_contains(view, "@stdout", e["stdout_absent"], "stdout_absent")
    out += _check_counts(view, e.get("count_min") or {}, "count_min", True)
    out += _check_counts(view, e.get("count_max") or {}, "count_max", False)
    out += _check_order(view, e.get("order") or [])
    out += _check_file_counts(view, e.get("file_count_min") or {}, lines=False)
    out += _check_file_counts(view, e.get("file_lines_min") or {}, lines=True)
    out += _check_design_docs(view, e.get("design_docs") or [])
    out += _check_tasks(view, e)
    out += _check_sessions(view, e)
    out += _check_skills(view, e.get("skills_valid") or [])
    if "long_answer" in e:
        out += _check_long_answer(view, e["long_answer"])
    for rel, sub in (e.get("projects") or {}).items():
        sv = view.with_project(rel)
        if sv.store is None:
            out.append(f"projects[{rel}]: {sv.store_note}")
            continue
        out += [f"projects[{rel}]: {x}" for x in check_expectations(sv, sub, _sub=True)]
    if e.get("project_untouched") and not _sub:
        out += _check_untouched(view, e)
    out += _check_run_rc(view, e.get("run_rc") or {})
    out += _check_commands(view, e.get("commands_ok") or [])
    return out


def check_tis(view: JobView) -> tuple:
    """(failures, answered correctly) of a tis_qa job: answer i of result.json against question i's groups."""
    qa = load_suite("tis_qa")["qa"]
    reqs = (view.result or {}).get("requests") or []
    fails, ok = [], 0
    for i, item in enumerate(qa, 1):
        answer = reqs[i - 1].get("answer", "") if i - 1 < len(reqs) and isinstance(reqs[i - 1], dict) else ""
        good, why = check_qa(answer or "", item["must"])
        if good:
            ok += 1
        else:
            fails.append(f"Q{i}: {why} — câu hỏi: {_short(item['q'], 70)}")
    return fails, ok


# =============================================================================== validating the plans
def _walk_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, list):
        for x in obj:
            yield from _walk_strings(x)
    elif isinstance(obj, dict):
        for x in obj.values():
            yield from _walk_strings(x)


def _validate_expect(expect, where: str, top: bool) -> list:
    errs = [f"{where}: khóa kỳ vọng không biết: {k}" for k in expect if k not in EXPECT_KEYS]
    if top and expect.get("project_untouched") is not True:
        errs.append(f"{where}: project_untouched phải là true")
    if not top and "project_untouched" in expect:
        errs.append(f"{where}: project_untouched chỉ đặt ở mức case")

    def rx_ok(rx, label):
        if not isinstance(rx, str):
            errs.append(f"{where}.{label}: regex phải là chuỗi ({rx!r})")
            return
        try:
            re.compile(PLACEHOLDER_RE.sub("x", rx), re.I | re.M)
        except re.error as ex:
            errs.append(f"{where}.{label}: regex lỗi {rx!r}: {ex}")

    def src_ok(src, label):
        m = re.fullmatch(r"@(\w+)(?::(-?\d+))?", src)
        if src.startswith("@") and (not m or m.group(1) not in ("stdout", "turns", "sent", "replies", "transcript",
                                                                 "answers", "answer", "handoff")):
            errs.append(f"{where}.{label}: nguồn ảo không biết {src}")

    for key in ("files_exist", "files_absent", "store_files_exist", "skills_valid", "allow_changed"):
        if key in expect and not (isinstance(expect[key], list) and all(isinstance(x, str) for x in expect[key])):
            errs.append(f"{where}.{key}: phải là danh sách chuỗi")
    for key in ("file_contains", "file_not_contains", "store_file_contains"):
        for src, rxs in (expect.get(key) or {}).items():
            src_ok(src, key)
            if not isinstance(rxs, list):
                errs.append(f"{where}.{key}[{src}]: phải là danh sách regex")
                continue
            for rx in rxs:
                rx_ok(rx, f"{key}[{src}]")
    for key in ("memory_contains", "memory_absent", "stdout_contains", "stdout_absent"):
        for rx in expect.get(key) or []:
            rx_ok(rx, key)
    for key in ("count_min", "count_max"):
        for src, rules in (expect.get(key) or {}).items():
            src_ok(src, key)
            for rx, n in (rules or {}).items():
                rx_ok(rx, f"{key}[{src}]")
                if not isinstance(n, int):
                    errs.append(f"{where}.{key}[{src}]: số lần phải là số nguyên")
    for i, o in enumerate(expect.get("order") or []):
        if (not isinstance(o, dict) or "before" not in o or "after" not in o
                or any(o.get(k, "first") not in ("first", "last") for k in ("which", "before_which", "after_which"))):
            errs.append(f"{where}.order[{i}]: cần {{in, before, after, which|before_which|after_which: first|last}}")
            continue
        src_ok(o.get("in", "@turns"), "order")
        rx_ok(o["before"], "order")
        rx_ok(o["after"], "order")
    rc_spec = expect.get("run_rc") or {}
    if not isinstance(rc_spec, dict) or any(not (isinstance(k, str) and k.isdigit()) or isinstance(v, bool)
                                            or not (isinstance(v, int) or v in ("killed", "timeout", "cancelled"))
                                            for k, v in rc_spec.items()):
        errs.append(f"{where}.run_rc: phải là {{\"<số lượt>\": mã thoát | killed | timeout | cancelled}}")
    for d in expect.get("design_docs") or []:
        if not isinstance(d, dict) or not isinstance(d.get("path"), str):
            errs.append(f"{where}.design_docs: mỗi mục cần path")
    for item in expect.get("commands_ok") or []:
        cmd = item if isinstance(item, str) else (item.get("cmd") if isinstance(item, dict) else None)
        if not isinstance(cmd, str):
            errs.append(f"{where}.commands_ok: lệnh phải là chuỗi hoặc {{cmd, contains}}")
            continue
        for m in re.finditer(r"\{(\w+)\}", cmd):
            if m.group(1) not in CMD_PLACEHOLDERS:
                errs.append(f"{where}.commands_ok: chỗ giữ chỗ không biết {{{m.group(1)}}} trong {cmd!r}")
        for rx in (item.get("contains", []) if isinstance(item, dict) else []):
            rx_ok(rx, "commands_ok")
    for rel, sub in (expect.get("projects") or {}).items():
        if not isinstance(sub, dict):
            errs.append(f"{where}.projects[{rel}]: phải là đối tượng kỳ vọng")
        else:
            errs += _validate_expect(sub, f"{where}.projects[{rel}]", top=False)
    return errs


def validate_case(case: dict, suite_name: str = "session_e2e") -> list:
    """Problems of a session/skills case (empty = ok): fields, fixtures, runs, placeholders, generators, and
    expectations (known keys, regexes that compile, sources that exist)."""
    cid = case.get("id", "?")
    where = f"{suite_name}/{cid}"
    errs = []
    if not isinstance(case.get("id"), str) or not ID_RE.match(case["id"]):
        errs.append(f"{where}: id không hợp lệ")
    for key in ("title", "why"):
        if not isinstance(case.get(key), str) or not case[key].strip():
            errs.append(f"{where}: thiếu {key}")
    fixtures = fixtures_of(case)
    if not fixtures:
        errs.append(f"{where}: thiếu fixture")
    for fx in fixtures:
        if not (E2E_DIR / fx).is_dir() or fx.startswith("_"):
            errs.append(f"{where}: fixture {fx} không có trong testdata/e2e")
    for name, specs in (("gen_text", case.get("gen_text") or {}), ("gen_files", case.get("gen_files") or {})):
        for key, spec in specs.items():
            if not isinstance(spec, dict) or spec.get("kind") not in GEN_KINDS:
                errs.append(f"{where}: {name}[{key}] cần kind trong {GEN_KINDS}")
    t = case.get("timeout_min")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or t <= 0:
        errs.append(f"{where}: timeout_min phải là số dương")
    if "runs" in case and (not isinstance(case["runs"], list) or not case["runs"]):
        errs.append(f"{where}: runs phải là danh sách không rỗng")
    if "runs" not in case and "inputs" not in case:
        errs.append(f"{where}: cần runs hoặc inputs")
    for i, r in enumerate(case.get("runs") or [{k: case[k] for k in RUN_KEYS if k in case}], 1):
        if not isinstance(r, dict):
            errs.append(f"{where}: runs[{i}] phải là đối tượng")
            continue
        for key in ("args", "inputs"):
            if key in r and not (isinstance(r[key], list) and all(isinstance(x, str) for x in r[key])):
                errs.append(f"{where}: runs[{i}].{key} phải là danh sách chuỗi")
        for key in ("timeout_min", "kill_after_sec"):
            v = r.get(key)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0):
                errs.append(f"{where}: runs[{i}].{key} phải là số dương")
        for st in r.get("before_run") or []:
            try:
                check_step(st, f"{where}: runs[{i}].before_run")
            except ValueError as ex:
                errs.append(str(ex))
        for text in _walk_strings({k: r.get(k) for k in ("args", "inputs", "before_run")}):
            for m in PLACEHOLDER_RE.finditer(text):
                key = m.group(1)
                if key.startswith("gen:"):
                    if key[4:] not in (case.get("gen_text") or {}):
                        errs.append(f"{where}: {{{{{key}}}}} chưa khai báo trong gen_text")
                elif key not in RUN_PLACEHOLDERS:
                    errs.append(f"{where}: chỗ giữ chỗ không biết {{{{{key}}}}}")
    expect = case.get("expect")
    if not isinstance(expect, dict) or not expect:
        errs.append(f"{where}: thiếu expect")
    else:
        errs += _validate_expect(expect, where, top=True)
    return errs
