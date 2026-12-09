"""Chạy test tự động, không cần người ngồi trước máy.

    m365-cli.bat daemon          # theo dõi testruns/queue/*.json, chạy lần lượt từng job
    m365-cli.bat job <file.json> # chạy 1 job (daemon gọi lệnh này trong tiến trình con)

Mỗi job chạy trên BẢN SAO của workspace (testruns/<id>/ws), tự đồng ý thay đổi file trong bản sao,
nhưng lệnh shell chỉ được chạy nếu nằm trong danh sách cho phép (build/test/đọc). Kết quả:
testruns/<id>/result.json, transcript.jsonl (mọi tin nhắn gửi/nhận), events.log, console.log.
Tạo file testruns/STOP để dừng daemon. Tạo testruns/cancel/<id> (hoặc ALL) để hủy job đang chạy.
Daemon tự khởi động lại khi mã nguồn đổi (lúc rảnh); trên Windows os.execv mở TIẾN TRÌNH MỚI rồi tiến trình cũ thoát.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import paths  # noqa: E402
from .proctree import kill_tree, popen_group, taskkill_command  # noqa: E402,F401

APP_DIR = paths.app_dir()
RUNS = APP_DIR / "testruns"
DEFAULT_EXCLUDE = ["Debug", "output", "build", ".git", ".vs", "__pycache__", ".m365-cli-cache",
                   ".copilot-cli-cache"]  # tên cũ, workspace cũ có thể còn thư mục này

# --------------------------------------------------------------------------- command guard
ALLOWED = {
    "cmake", "ninja", "make", "mingw32-make", "ctest", "west",
    "gcc", "g++", "cc", "clang", "arm-none-eabi-gcc", "arm-none-eabi-g++", "arm-none-eabi-size",
    "arm-none-eabi-objdump", "arm-none-eabi-objcopy", "arm-none-eabi-nm", "arm-none-eabi-readelf",
    "arm-zephyr-eabi-gcc", "arm-zephyr-eabi-size", "arm-zephyr-eabi-objdump",
    "dir", "ls", "cat", "type", "echo", "findstr", "grep", "where", "which", "pwd", "head", "tail", "wc",
    "get-childitem", "gci", "get-content", "gc", "select-string", "test-path", "write-output", "write-host",
    "cd", "set-location", "pushd", "popd", "mkdir", "md", "new-item", "measure-object", "sort-object",
    "select-object", "format-list", "format-table", "out-string", "true", "exit",
    "rg", "out-null", "get-command", "gcm", "get-item", "gi", "resolve-path", "split-path", "join-path",
    "get-location", "gl", "get-date", "ft", "fl",
}

GUARD_HINT = ("Gợi ý: chế độ tự động chỉ cho phép lệnh đơn giản: không dùng { }, $( ), ` , gọi phương thức .NET "
              "(.Method(), [Type]::), toán tử &; nối lệnh bằng ; . Shell là Windows PowerShell 5.1 nên không có "
              "&& và ||. Để đọc file ngoài thư mục làm việc (ví dụ mã nguồn Zephyr) hãy dùng "
              "read_file/list_dir/search với đường dẫn tuyệt đối trong các thư mục tham chiếu được liệt kê.")
DENY_PATTERNS = [r"\$\(", r"`", r"(?i)\binvoke-expression\b", r"(?i)\biex\b", r"(?i)remove-item",
                 r"(?i)\brm\b", r"(?i)\bdel\b", r"(?i)\brmdir\b", r"(?i)\bformat\b\s+[a-z]:",
                 r"(?i)invoke-webrequest", r"(?i)\bcurl\b", r"(?i)\bwget\b", r"(?i)start-process",
                 r"(?i)\bshutdown\b", r"(?i)\breg\b\s", r"(?i)set-executionpolicy", r"(?i)\s-e\s+(rm|remove)",
                 r"\{",                      # script blocks / calculated properties can run arbitrary code
                 r"\]::"]                    # static .NET call: [IO.File]::Delete


# member invocation (checked with quoted text masked): .'Delete'() .("Delete")() .Delete( chained calls
MEMBER_PATTERNS = [r"""\.\s*['"(]""", r"\.\s*[A-Za-z_]\w*\s*\("]


def _mask_quoted(text: str) -> str:
    """Replace the content of '...' and "..." spans with 'x' (doubled quote = escaped), keeping the quotes."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if text[j] == c:
                    if j + 1 < n and text[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            out.append(c + "x" * max(0, j - i - 1) + (c if j < n else ""))
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _quotes_balanced(text: str) -> bool:
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n:
                if text[j] == c:
                    if j + 1 < n and text[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                return False
            i = j
        i += 1
    return True


RG_DENIED_RE = re.compile(r"(?i)(?:^|\s)--(?:pre|pre-glob|hostname-bin)(?:[=\s]|$)")


def _split_segments(command: str) -> list:
    """Split on &&, ||, ; and | outside '...' and "..." (the quoted text is masked to find the operators)."""
    masked = _mask_quoted(command)
    out, last = [], 0
    for m in re.finditer(r"&&|\|\||;|\|", masked):
        out.append(command[last:m.start()])
        last = m.end()
    out.append(command[last:])
    return out


def check_command(command: str, workspace: Path) -> str | None:
    """Return None if the command may run unattended, else a Vietnamese reason."""
    if re.search("[\r\n\x0b\x0c\x85\u2028\u2029]", command):
        return "không được dùng xuống dòng (mỗi lệnh phải trên một dòng)"
    for pat in DENY_PATTERNS:
        if re.search(pat, command):
            return f"mẫu bị cấm '{pat}'"
    if re.search("[\u2018-\u201f]", command):
        return "không được dùng dấu nháy Unicode (‘ ’ “ ”); chỉ dùng dấu nháy ASCII ' và \""
    masked = _mask_quoted(command)
    if not _quotes_balanced(command):
        return "dấu nháy ' hoặc \" không được đóng đủ"
    if re.search(r"(?<![&>])&(?!&)", masked):   # call operator / background operator (2>&1 and && stay)
        return "không được dùng toán tử & đơn (gọi lệnh gián tiếp)"
    for pat in MEMBER_PATTERNS:
        if re.search(pat, masked):
            return f"không được gọi phương thức/thành viên .NET (mẫu '{pat}')"
    for mseg in _split_segments(masked):
        mseg = re.sub(r"^(?:\s|@?\()+", "", mseg)
        if "(" in mseg:
            return "không được dùng biểu thức con trong ngoặc ở vị trí đối số"
    for m in re.finditer(r">+\s*([^\s|;&]+)", command):
        target = m.group(1).strip("'\"")
        if re.match(r"^([a-zA-Z]:|\\\\|/|[~$])", target) or ".." in target:
            return f"không được ghi ra ngoài workspace ({target})"
    for seg in _split_segments(command):
        seg = seg.strip()
        if not seg:
            continue
        try:
            parts = shlex.split(seg, posix=False)
        except ValueError:
            parts = seg.split()
        first = parts[0].strip("'\"")
        first = re.sub(r"^(@?\()+", "", first) or first   # read-only PowerShell: (Get-Content x) / @(dir)
        name = re.split(r"[\\/]", first)[-1].lower()
        name = re.sub(r"\.(exe|cmd|bat|ps1)$", "", name)
        if name in ("python", "python3", "py"):
            rest = [p.strip("'\"") for p in parts[1:]]
            if rest[:2] in (["-m", "unittest"], ["-m", "pytest"], ["-m", "west"]) or rest[:1] == ["--version"]:
                continue
            if rest and rest[0].endswith(".py") and _inside(workspace, rest[0]):
                continue
            return "python chỉ được chạy file .py trong workspace hoặc -m unittest/pytest/west"
        if name == "git":
            if len(parts) > 1 and parts[1].lower() in ("status", "diff", "log", "show"):
                continue
            return "git chỉ được dùng status/diff/log/show"
        if name in ("new-item", "mkdir", "md"):
            for a in parts[1:]:
                a = a.strip("'\"")
                if a.startswith("-") and ":" in a:
                    a = a.split(":", 1)[1].strip("'\"")
                if re.match(r"^([a-zA-Z]:|\\\\|/|\\|[~$])", a) or ".." in a:
                    return f"{name} chỉ được tạo trong workspace ({a})"
        if name == "rg" and RG_DENIED_RE.search(seg.replace("'", "").replace('"', "")):
            return "rg không được dùng --pre/--pre-glob/--hostname-bin (chạy chương trình ngoài)"
        if name in ALLOWED:
            continue
        if re.search(r"[\\/]", first) and _inside(workspace, first):
            continue   # a program built inside the workspace (e.g. host unit tests)
        return f"lệnh '{name}' không nằm trong danh sách cho phép"
    return None


def _inside(workspace: Path, p: str) -> bool:
    p = p.strip("'\"")
    if os.name != "nt" and re.match(r"^([a-zA-Z]:|\\\\)", p):
        return False   # a Windows absolute path can never be inside a POSIX workspace
    try:
        q = Path(p)
        q = (workspace / q) if not q.is_absolute() else q
        q = q.resolve()
        return q == workspace or workspace in q.parents
    except (OSError, ValueError):
        return False


# --------------------------------------------------------------------------- tool detection
def detect_tool_dirs() -> list:
    home = Path.home()
    pats = [
        str(Path(sys.executable).parent),
        str(home / "zephyr-sdk-*" / "arm-zephyr-eabi" / "bin"),
        str(home / "zephyrproject" / ".venv" / "Scripts"),
        r"C:\Program Files (x86)\GNU Arm Embedded Toolchain\*\bin",
        r"C:\Program Files\Arm GNU Toolchain*\*\bin",
        r"C:\Program Files (x86)\Arm GNU Toolchain*\*\bin",
        r"C:\Program Files\Arm\GNU Toolchain*\*\bin",
        r"C:\ST\STM32CubeIDE*\STM32CubeIDE\plugins\com.st.stm32cube.ide.mcu.externaltools.gnu-tools-for-stm32*\tools\bin",
        r"C:\ST\STM32CubeIDE*\STM32CubeIDE\plugins\com.st.stm32cube.ide.mcu.externaltools.make*\tools\bin",
        r"C:\GD32EmbeddedBuilder*\Tools\*\bin", r"C:\GD32EmbeddedBuilder*\Tools\*\*\bin",
        r"D:\GD32EmbeddedBuilder*\Tools\*\bin", r"D:\GD32EmbeddedBuilder*\Tools\*\*\bin",
        str(home / "AppData" / "Local" / "Programs" / "GD32EmbeddedBuilder*" / "Tools" / "*" / "bin"),
        r"C:\Program Files\CMake\bin", r"C:\msys64\ucrt64\bin", r"C:\msys64\mingw64\bin", r"C:\MinGW\bin",
        r"C:\Program Files\Git\usr\bin",
    ]
    out = []
    for pat in pats:
        for d in sorted(glob.glob(pat)):
            if os.path.isdir(d) and d not in out:
                out.append(d)
    return out


def tool_env() -> tuple:
    env = dict(os.environ)
    dirs = detect_tool_dirs()
    env["PATH"] = os.pathsep.join(dirs + [env.get("PATH", "")])
    home = Path.home()
    sdk = sorted(glob.glob(str(home / "zephyr-sdk-*")))
    if sdk and "ZEPHYR_SDK_INSTALL_DIR" not in env:
        env["ZEPHYR_SDK_INSTALL_DIR"] = sdk[-1]
    if (home / "zephyrproject" / "zephyr").is_dir() and "ZEPHYR_BASE" not in env:
        env["ZEPHYR_BASE"] = str(home / "zephyrproject" / "zephyr")
    found = {}
    for exe in ("arm-none-eabi-gcc", "arm-zephyr-eabi-gcc", "gcc", "cmake", "ninja", "make", "west", "git"):
        found[exe] = shutil.which(exe, path=env["PATH"])
    return env, dirs, found


def env_facts_for(ws: Workspace, env: dict, found: dict) -> list:
    """Environment facts given to Copilot in the first message (jobs and interactive sessions alike)."""
    facts = []
    if ws.shell == "powershell" and os.name == "nt":
        facts.append("Shell: Windows PowerShell 5.1 (không có && và ||; nối lệnh bằng ;)")
    zb = env.get("ZEPHYR_BASE")
    if zb and Path(zb).is_dir():
        facts.append(f"ZEPHYR_BASE = {zb}")
    if ws.read_roots:
        facts.append("Thư mục tham chiếu chỉ đọc: " + ", ".join(str(r) for r in ws.read_roots))
    tools = [k for k, v in found.items() if v]
    if tools:
        facts.append("Công cụ: " + ", ".join(tools))
    return facts


# --------------------------------------------------------------------------- unattended UI
class UnattendedUI:
    def __init__(self, workspace: Path, log_path: Path):
        self.workspace = workspace
        self.log = open(log_path, "a", encoding="utf-8")

    def _w(self, kind, text):
        self.log.write(f"{time.strftime('%H:%M:%S')} [{kind}] {text}\n")
        self.log.flush()

    def progress(self, p):
        if p.stage == "reasoning":
            self._w("status", f"Copilot vẫn đang suy nghĩ… ({p.elapsed / 60:.0f} phút)")

    def prose(self, text):
        self._w("prose", text.replace("\n", " ")[:500])

    def status(self, text):
        self._w("status", text)

    def tool(self, name, label):
        self._w("tool", f"{name} {label}"[:300])

    def tool_result(self, name, ok, summary):
        self._w("ok" if ok else "ERR", f"{name}: {summary}".replace("\n", " | ")[:600])

    def confirm(self, kind, title, detail):
        why = guard_reason(kind, self.workspace, detail)
        if why:
            self._w("BLOCKED", f"{detail} — {why}")
            return False, blocked_message(why)
        self._w("approve", f"{title}: {detail.splitlines()[0][:200] if detail else ''}")
        return True, ""


def guard_reason(kind: str, workspace: Path, detail: str):
    """Why an unattended confirmation is refused (a Vietnamese reason), or None when it is approved:
    edits always (the tools keep them inside the workspace or the project store), a command only if check_command accepts it."""
    return check_command(detail, workspace) if kind == "command" else None


def blocked_message(why: str) -> str:
    return (f"Lệnh bị chặn trong chế độ test tự động: {why}. "
            "Hãy dùng lệnh build/test/đọc thông thường (cmake, ninja, west, gcc, python -m unittest...). " + GUARD_HINT)


def unattended_decision(kind: str, workspace: Path, detail: str) -> tuple:
    """(approved, message): the job runner's confirm logic, shared with sessions run under M365_CLI_UNATTENDED=1."""
    why = guard_reason(kind, workspace, detail)
    return (False, blocked_message(why)) if why else (True, "")


# --------------------------------------------------------------------------- one job
def _copy_workspace(src: Path, dst: Path, exclude) -> None:
    if not src.is_dir():
        raise FileNotFoundError(f"workspace nguồn không tồn tại: {src}")
    ignore = shutil.ignore_patterns(*exclude)
    shutil.copytree(src, dst, ignore=ignore)


CANCEL_POLL = 5.0          # seconds between looks for a cancel file
CANCEL_ERROR = "đã hủy theo yêu cầu (cancel file)"
RELOAD_MIN_GAP = 60.0      # a daemon re-executes itself at most once per this many seconds
_SAVE_LOCK = threading.RLock()   # result.json is written by the main thread and the cancel watcher
_exit = os._exit           # replaced in tests


def cancel_file(jid: str):
    """The cancel file asking to stop job `jid` (testruns/cancel/<id> or testruns/cancel/ALL), else None."""
    for name in (jid, "ALL"):
        f = RUNS / "cancel" / name
        if f.exists():
            return f
    return None


def _drop_cancel(f) -> None:
    if f is not None and f.name != "ALL":
        try:
            f.unlink()
        except OSError:
            pass


def should_reload(start_time: float, mtimes, last_reload, now: float) -> bool:
    """Pure decision: re-exec the idle daemon when any source file is newer than its start,
    but never more than once per RELOAD_MIN_GAP seconds."""
    if last_reload is not None and now - last_reload < RELOAD_MIN_GAP:
        return False
    return any(m > start_time for m in mtimes)


def _source_mtimes() -> list:
    out = []
    for pat in ("*.py", "backends/*.py"):
        for f in Path(__file__).resolve().parent.glob(pat):
            try:
                out.append(f.stat().st_mtime)
            except OSError:
                pass
    return out


def run_job(job_file: str) -> int:
    job = json.loads(Path(job_file).read_text(encoding="utf-8"))
    kind = job.get("kind", "agent")
    if kind in KIND_RUNNERS:
        return KIND_RUNNERS[kind](job)
    if kind != "agent":
        jid, out = _start_out(job)
        _write_json_atomic(out / "result.json", {"id": jid, "kind": kind, "error": f"kind không hợp lệ: {kind!r} "
                                                 f"(agent | {' | '.join(KIND_RUNNERS)})"})
        return 1
    return _run_agent_job(job)


class JobRefused(Exception):
    """An agent job cannot start: another m365-cli holds the Edge profile (message inside)."""


def _run_agent_job(job: dict) -> int:
    """An agent job; its diagnostic log is <job>/m365-cli.log (travels with the job's results)."""
    from . import log
    from .agent import Agent
    from .backends.base import BackendError, ModelLimitError
    from .main import load_config, make_backend, agent_options
    from .tools import Workspace

    jid, out = _start_out(job)
    log.setup(paths.user_dir(), log.level_for({}), path=out / "m365-cli.log")
    result = {"id": jid, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "requests": [], "error": None}
    transcript = open(out / "transcript.jsonl", "a", encoding="utf-8")
    t0 = time.time()

    def save():
        with _SAVE_LOCK:
            result["total_secs"] = round(time.time() - t0, 1)
            for attempt in range(3):   # the main thread may still add a key while we serialise a snapshot
                try:
                    data = json.dumps(result, ensure_ascii=False, indent=2)
                    break
                except RuntimeError:
                    if attempt == 2:
                        raise
            tmp = out / "result.json.tmp"
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, out / "result.json")

    backend = None
    ui = None
    lock = None                 # the Edge profile, held for this job only (a session job's program takes it itself)
    refused = False
    cancelled = threading.Event()
    done_evt = threading.Event()
    cur_req = [None]

    def ui_log(m):
        with open(out / "events.log", "a", encoding="utf-8") as lf:
            lf.write(f"{time.strftime('%H:%M:%S')} [warn] {m}\n")

    def watch_cancel():
        while not done_evt.wait(CANCEL_POLL):
            f = cancel_file(jid)
            if f is None:
                continue
            try:
                if f.name == "ALL":
                    print(time.strftime("%H:%M:%S"), "CẢNH BÁO: testruns/cancel/ALL đang tồn tại, job bị hủy; hãy xóa file này.")
                    ui_log("CẢNH BÁO: testruns/cancel/ALL đang tồn tại; xóa file này sau khi dừng job")
                cancelled.set()
                with _SAVE_LOCK:
                    if cur_req[0] is not None:
                        result["requests"].append({"request": cur_req[0], "answer": "", "error": CANCEL_ERROR,
                                                   "secs": 0, "turns": 0, "copilot_secs": 0, "format_errors": 0,
                                                   "finished": False,
                                                   "model": getattr(backend, "current_model", "")})
                    result["error"] = "cancelled"
                    result["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
                for attempt in range(5):   # Windows: a reader may briefly lock result.json
                    try:
                        save()
                        break
                    except Exception:  # noqa: BLE001
                        time.sleep(0.2)
                try:
                    transcript.flush()
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001 - nothing may stop the exit below
                cancelled.set()
            # no backend.close(): Playwright's sync API is bound to the main thread; process exit is the cleanup
            _drop_cancel(f)
            _exit(3)
            return
    threading.Thread(target=watch_cancel, daemon=True).start()
    try:
        src = Path(job["workspace"])
        if not src.is_absolute():
            src = APP_DIR / src
        ws_dir = out / "ws"
        _copy_workspace(src, ws_dir, job.get("exclude", DEFAULT_EXCLUDE))
        cfg = load_config(paths.config_path())
        log.started(cfg, None, ws_dir, extra=f"job agent {jid}: {len(job.get('requests') or [])} yêu cầu")
        from .startup import take_profile
        lock, holder = take_profile(paths.profile_dir(cfg), ws_dir)     # the same rules as chat / login / eval
        if lock is None and holder is None:
            ui_log("không tạo được file khóa của Edge profile; không kiểm tra được m365-cli khác")
        if holder is not None:            # another m365-cli uses the profile: no browser for this job
            lock, refused = None, True
            raise JobRefused(paths.instance_busy_message(holder))

        class A:  # argparse-like options for make_backend
            headless = job.get("headless")
            model = job.get("model")
        backend = make_backend(cfg, A)
        backend.debug_dir = str(out)
        if job.get("max_message_chars"):
            backend.max_message_chars = job["max_message_chars"]
        orig_send = backend.send
        turn = [0]

        def logged_send(text, progress=None):
            turn[0] += 1
            t = time.time()
            transcript.write(json.dumps({"turn": turn[0], "t": time.strftime("%H:%M:%S"), "sent": text},
                                        ensure_ascii=False) + "\n")
            transcript.flush()
            reply = orig_send(text, progress=progress)
            transcript.write(json.dumps({"turn": turn[0], "secs": round(time.time() - t, 1), "reply": reply},
                                        ensure_ascii=False) + "\n")
            transcript.flush()
            return reply
        backend.send = logged_send

        env, _dirs, found = tool_env()
        roots = [str(Path(r) if Path(r).is_absolute() else APP_DIR / r) for r in job.get("read_roots") or []]
        zb = env.get("ZEPHYR_BASE")
        if zb and Path(zb).is_dir() and str(Path(zb)) not in roots:
            roots.append(str(Path(zb)))
        ws = Workspace(str(ws_dir), shell=job.get("shell", cfg.get("shell", "auto")),
                       max_output=cfg.get("max_tool_output_chars", 12000), read_roots=roots)
        facts = env_facts_for(ws, env, found)
        ui = UnattendedUI(ws.root, out / "events.log")
        agent = Agent(backend, ws, ui, max_steps=job.get("max_steps", 40), env_facts=facts, allow_agent=False,
                      **agent_options(cfg))
        for d in job.get("docs", []):
            p = Path(d) if Path(d).is_absolute() else APP_DIR / d
            st = agent.attach_docs(str(p), cache_dir=str(APP_DIR / ".m365-cli-cache"))
            ui.status(f"docs {st.name}: {st.files} file, {st.chunks} chunk, {len(st.skipped)} bỏ qua")
        backend.start()
        agent.new_chat()
        result["model"] = backend.current_model
        result["model_warning"] = getattr(backend, "model_warning", None)
        streak = 0   # consecutive requests that ended in a backend error
        for req in job["requests"]:
            t = time.time()
            ui.status(f"YÊU CẦU: {req[:300]}")
            limit = None
            cur_req[0] = req
            try:
                answer = agent.ask(req)
                err = None
            except ModelLimitError as ex:
                answer, err, limit = "", f"ModelLimitError: {ex}", ex
                log.report("backend", err, ex)
            except BackendError as ex:
                answer, err = "", f"BackendError: {ex}"
                log.report("backend", err, ex)
            if cancelled.is_set():
                break
            cur_req[0] = None
            s = agent.stats[-1] if agent.stats else None
            result["requests"].append({
                "request": req, "answer": answer, "error": err, "secs": round(time.time() - t, 1),
                "turns": len(s.turns) if s else 0, "copilot_secs": round(s.copilot_secs, 1) if s else 0,
                "format_errors": s.format_errors if s else 0, "finished": bool(s and s.finished),
                "model": getattr(backend, "current_model", "")})
            if limit is not None:        # every model of the chain is used up: nothing more can be done
                result["error"] = str(limit)
                save()
                break
            streak = streak + 1 if err else 0
            if streak >= 2:
                result["error"] = "dừng: 2 yêu cầu liên tiếp lỗi backend"
                save()
                break
            save()
            if err:
                try:
                    agent.new_chat()     # fresh chat for the next request
                except Exception as ex:  # noqa: BLE001
                    result["error"] = f"{type(ex).__name__}: {ex}"
                    break
    except JobRefused as ex:
        result["error"] = str(ex)
    except Exception as ex:  # noqa: BLE001 - record everything for the post-mortem
        result["error"] = f"{type(ex).__name__}: {ex}"
        result["traceback"] = traceback.format_exc()
        log.report("start", f"job {jid} dừng vì lỗi: {result['error']}", ex)
    finally:
        done_evt.set()
        if ui is not None:
            ui.log.close()
        try:
            if backend:
                backend.close()
        except Exception as ex:  # noqa: BLE001
            log.get("backend").warning(f"đóng trình duyệt lỗi: {type(ex).__name__}: {log.exc_text(ex)}")
        if lock is not None:
            lock.release()
        if cancelled.is_set():
            result["error"] = "cancelled"
        result["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save()
        transcript.close()
        log.close()
    if cancelled.is_set():
        return 3
    return 2 if refused else (0 if not result["error"] else 1)


# --------------------------------------------------------------------------- job kinds: build_exe, session
BUILD_TIMEOUT_MIN = 30        # build_exe: fixed, no job field changes it
UNIT_TESTS_TIMEOUT_MIN = 60   # unit_tests: fixed too
SESSION_RUN_TIMEOUT_MIN = 30  # session: default timeout of one run
TIMEOUT_SLACK_MIN = 2         # the daemon waits this long beyond the work a job declares
TAIL_CHARS = 2000


def _start_out(job: dict) -> tuple:
    """Output folder testruns/<id> (an older run of the same id is renamed aside) with a copy of the job."""
    jid = job["id"]
    out = RUNS / jid
    if out.exists():
        out.rename(RUNS / f"{jid}.prev-{time.strftime('%Y%m%d-%H%M%S')}")
    out.mkdir(parents=True)
    (out / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    return jid, out


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _tail(path: Path, chars: int = TAIL_CHARS) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-chars:]
    except OSError:
        return ""


def _session_runs(job: dict) -> list:
    """The runs of a session job: `runs`, or the single run described by the top-level fields."""
    if job.get("runs"):
        return list(job["runs"])
    return [{k: job[k] for k in ("args", "inputs", "timeout_min", "kill_after_sec", "before_run", "background",
                                 "start_after_sec", "wait_profile_sec", "allow_rc") if k in job}]


def job_timeout(job: dict) -> float:
    """Seconds the daemon lets a job process live."""
    kind = job.get("kind", "agent")
    if kind == "build_exe":
        return (BUILD_TIMEOUT_MIN + TIMEOUT_SLACK_MIN) * 60.0
    if kind == "unit_tests":
        return (UNIT_TESTS_TIMEOUT_MIN + TIMEOUT_SLACK_MIN) * 60.0
    if kind == "session":
        default = job.get("timeout_min", SESSION_RUN_TIMEOUT_MIN)
        runs = _session_runs(job)
        work = sum(float(r.get("timeout_min", default)) for r in runs) * 60.0     # background runs overlap: an upper bound
        delays = sum(float(r.get("start_after_sec") or 0) + float(r.get("wait_profile_sec") or 0) for r in runs)
        return work + delays + TIMEOUT_SLACK_MIN * 60.0
    return float(job.get("timeout_min", 45)) * 60


def workspace_snapshot(ws: Path) -> dict:
    """{relative posix path: sha1} of every file under ws (the copy a session job works on)."""
    snap = {}
    for dp, dns, fns in os.walk(str(ws)):
        dns.sort()
        for fn in sorted(fns):
            f = Path(dp) / fn
            try:
                snap[f.relative_to(ws).as_posix()] = hashlib.sha1(f.read_bytes()).hexdigest()
            except OSError:
                continue
    return snap


def _leaves_folder(text: str) -> bool:
    """A path that can point outside the folder it is meant to be relative to: absolute in any OS's spelling
    (/x, \\x, C:x, C:\\x) or with a '..' segment."""
    return Path(text).is_absolute() or bool(re.match(r"^([a-zA-Z]:|[\\/])", text)) or ".." in re.split(r"[\\/]", text)


STEP_KEYS = ("glob", "write_text", "corrupt", "remove")
STEP_ENCODINGS = ("utf-8", "utf-16", "cp1258")
CORRUPT_MODES = ("truncate_half", "garbage")
GARBAGE = b"\x00\xff\xfe{ not json \x80\x81 ]]]"


def _confined(base: Path, target: Path) -> Path:
    """target, checked once more on the real file system before a step writes or removes it: resolved (links,
    junctions, '..', Windows' trailing dots and spaces), it must be base or lie inside base; else ValueError."""
    b, t = Path(base).resolve(), Path(target).resolve()
    if t != b and b not in t.parents:
        raise ValueError(f"before_run: {target} nằm ngoài {base}")
    return target


def _step_target(step: dict, key: str, ws: Path, store) -> tuple:
    """(base folder, path relative to it) of a before_run step's path: relative to the workspace copy, or to the
    job's project store with an `m365:` prefix. A path that can leave that folder raises ValueError; an empty
    path after `m365:` (the store itself) is only accepted for `remove`."""
    pat = step.get(key)
    if not isinstance(pat, str):
        raise ValueError(f"before_run: {key} phải là chuỗi ({pat!r})")
    base = ws
    if pat[:5].lower() == "m365:":
        pat, base = pat[5:], store
        if store is None:
            raise ValueError(f"before_run: m365: cần kho dự án ({step.get(key)!r})")
        if not pat and key == "remove":
            return base, ""
    if not pat or _leaves_folder(pat):
        raise ValueError(f"before_run: {key} phải là đường dẫn tương đối trong workspace hoặc kho dự án ({step.get(key)!r})")
    return base, pat


def check_step(step, where: str = "before_run") -> None:
    """Shape of one before_run step (exactly one of glob / write_text / corrupt / remove) and its path; ValueError if bad."""
    if not isinstance(step, dict):
        raise ValueError(f"{where} phải gồm các đối tượng")
    kinds = [k for k in STEP_KEYS if k in step]
    if len(kinds) != 1:
        raise ValueError(f"{where}: mỗi bước cần đúng một trong {', '.join(STEP_KEYS)} ({sorted(step)})")
    key = kinds[0]
    _step_target(step, key, Path("."), Path("."))
    if key == "write_text":
        if not isinstance(step.get("text"), str):
            raise ValueError(f"{where}: write_text cần 'text' là chuỗi")
        if step.get("encoding", "utf-8") not in STEP_ENCODINGS:
            raise ValueError(f"{where}: encoding phải là một trong {', '.join(STEP_ENCODINGS)} ({step.get('encoding')!r})")
    elif key == "corrupt" and step.get("mode") not in CORRUPT_MODES:
        raise ValueError(f"{where}: corrupt cần mode là một trong {', '.join(CORRUPT_MODES)} ({step.get('mode')!r})")


TONE_MARKS = "\u0300\u0301\u0303\u0309\u0323"


def _encode_text(text: str, encoding: str) -> bytes:
    """text in the encoding, byte-exact. cp1258 (Vietnamese ANSI) has few precomposed letters: a letter it cannot
    hold is written as its base letter + a combining tone mark, the way Windows' own editors save Vietnamese."""
    try:
        return text.encode(encoding)
    except UnicodeEncodeError:
        if encoding != "cp1258":
            raise
    import unicodedata
    out = bytearray()
    for ch in text:
        try:
            out += ch.encode(encoding)
            continue
        except UnicodeEncodeError:
            pass
        d = unicodedata.normalize("NFD", ch)
        tone = d[-1] if len(d) > 1 and d[-1] in TONE_MARKS else ""
        base = unicodedata.normalize("NFC", d[:-1] if tone else d)
        out += base.encode(encoding) + tone.encode(encoding)
    return bytes(out)


def _apply_file_step(step: dict, ws: Path, store) -> int:
    """write_text / corrupt / remove: returns how many files or folders were written, damaged or removed."""
    if "write_text" in step:
        base, rel = _step_target(step, "write_text", ws, store)
        target = _confined(base, base / rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_encode_text(step["text"], step.get("encoding", "utf-8")))
        return 1
    if "corrupt" in step:
        base, rel = _step_target(step, "corrupt", ws, store)
        n = 0
        for f in sorted(base.glob(rel)):
            if not f.is_file():
                continue
            _confined(base, f)
            if step.get("mode") == "garbage":
                f.write_bytes(GARBAGE)
            else:
                data = f.read_bytes()
                f.write_bytes(data[:len(data) // 2])
            n += 1
        return n
    base, rel = _step_target(step, "remove", ws, store)
    target = base / rel if rel else base
    if rel:                  # a link is removed itself (never what it points to): its own folder must be inside
        _confined(base, target.parent if target.is_symlink() else target)
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
        return 1
    if target.exists():
        target.unlink()
        return 1
    return 0


def apply_before_run(ws: Path, steps, store: Path | None = None) -> int:
    """Shape the workspace copy / project store before a run. A step is one of:
    - {"glob": ..., "json_set": {...}}: set keys in every JSON file matching the glob (relative to the workspace
      copy; a glob starting with `m365:` is relative to the job's project store instead). With "create": true and
      a plain path (no wildcard) that matches nothing, the file is created with the keys (e.g. the project's
      m365:config.json before the first run);
    - {"write_text": path, "text": ..., "encoding": utf-8|utf-16|cp1258}: write the file byte-exact in that encoding;
    - {"corrupt": path-or-glob, "mode": truncate_half|garbage}: damage the matching files;
    - {"remove": path}: delete a file or folder (`m365:` alone = the whole project store).
    Returns how many files were changed. A path that leaves the workspace (or the store) raises ValueError."""
    changed = 0
    for step in steps or []:
        if any(k in step for k in ("write_text", "corrupt", "remove")):
            check_step(step)
            changed += _apply_file_step(step, ws, store)
            continue
        base, pat = _step_target(step, "glob", ws, store)
        if step.get("create") and (re.search(r"[*?\[]", pat) or ":" in pat):
            raise ValueError(f"before_run: create cần một đường dẫn cụ thể trong workspace hoặc kho dự án ({pat!r})")
        if step.get("create") and not (base / pat).exists():
            target = _confined(base, base / pat)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(step.get("json_set") or {}, ensure_ascii=False, indent=2), encoding="utf-8")
            changed += 1
            continue
        for f in sorted(base.glob(pat)):
            _confined(base, f)
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            data.update(step.get("json_set") or {})
            f.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            changed += 1
    return changed


def _run_build_job(job: dict) -> int:
    """kind "build_exe": run packaging\build_exe.bat from the app dir. The command is fixed: no job field
    can change what runs."""
    jid, out = _start_out(job)
    t0 = time.time()
    result = {"id": jid, "kind": "build_exe", "started": time.strftime("%Y-%m-%d %H:%M:%S"), "error": None}
    exe = APP_DIR / "dist" / "m365-cli" / "m365-cli.exe"
    log_path = out / "build.log"
    rc = None
    try:
        cmd = ["cmd", "/c", str(APP_DIR / "packaging" / "build_exe.bat")]
        with open(log_path, "w", encoding="utf-8") as log:
            # the .bat builds with the interpreter the daemon runs on (it has Playwright); set here, never from the job
            env = dict(os.environ, M365_PYTHON=sys.executable)
            rc = run_job_process(cmd, jid, BUILD_TIMEOUT_MIN * 60.0, log, cwd=str(APP_DIR), env=env)
        if rc != 0:
            result["error"] = "cancelled" if rc == "cancelled" else f"build_exe lỗi: rc = {rc}"
        elif not any((exe.parent / sub / "playwright").is_dir() for sub in ("_internal", ".")):
            result["error"] = "Bản build thiếu Playwright (không có thư mục playwright trong dist\\m365-cli)"
        else:
            try:
                r = subprocess.run([str(exe), "--help"], capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=60, cwd=str(APP_DIR))
                help_rc, help_out = r.returncode, (r.stdout or "") + (r.stderr or "")
            except (OSError, subprocess.SubprocessError) as ex:
                help_rc, help_out = -1, f"{type(ex).__name__}: {ex}"
            result["exe_help_rc"] = help_rc
            result["exe_help_tail"] = help_out[-TAIL_CHARS:]
            if help_rc != 0:
                result["error"] = f"m365-cli.exe không chạy được (--help rc {help_rc})"
    except Exception as ex:  # noqa: BLE001
        result["error"] = f"{type(ex).__name__}: {ex}"
        result["traceback"] = traceback.format_exc()
    result.update({"rc": rc, "secs": round(time.time() - t0, 1), "exe_path": str(exe), "exe_exists": exe.exists(),
                   "log_tail": _tail(log_path), "finished": time.strftime("%Y-%m-%d %H:%M:%S")})
    _write_json_atomic(out / "result.json", result)
    return 3 if rc == "cancelled" else (0 if not result["error"] else 1)


def parse_unittest_summary(text: str) -> dict:
    """ran / failures / errors / skipped from unittest's last lines ("Ran N tests ...", "FAILED (failures=1, errors=2,
    skipped=3)" or "OK (skipped=3)"); None for what is not there (the run died before printing a summary)."""
    out = {"ran": None, "failures": None, "errors": None, "skipped": None}
    ran = list(re.finditer(r"^Ran (\d+) tests?\b", text, re.M))
    if not ran:
        return out
    out["ran"] = int(ran[-1].group(1))
    tail = text[ran[-1].start():]
    for key in ("failures", "errors", "skipped"):
        m = re.search(rf"\b{key}=(\d+)", tail)
        out[key] = int(m.group(1)) if m else 0
    return out


def _run_unit_tests_job(job: dict) -> int:
    """kind "unit_tests": the repo's own unittest suite, run by the daemon's Python in the app dir. The command is
    fixed: no job field can change what runs. M365_CLI_TEST_CHANNEL is removed (the suite then uses the default
    msedge channel, as on a user's machine) and M365_HOME is a temporary folder."""
    import tempfile
    jid, out = _start_out(job)
    t0 = time.time()
    result = {"id": jid, "kind": "unit_tests", "started": time.strftime("%Y-%m-%d %H:%M:%S"), "error": None}
    log_path = out / "unit_tests.log"
    rc = None
    try:
        cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"]
        with tempfile.TemporaryDirectory(prefix="m365_ut_home_") as tmp_home, open(log_path, "w", encoding="utf-8") as log:
            env = {k: v for k, v in os.environ.items() if k != "M365_CLI_TEST_CHANNEL"}
            env.update(M365_HOME=tmp_home, PYTHONUTF8="1")
            rc = run_job_process(cmd, jid, UNIT_TESTS_TIMEOUT_MIN * 60.0, log, cwd=str(APP_DIR), env=env)
        summary = parse_unittest_summary(_tail(log_path, 10 ** 7))
        result.update(summary)
        if rc == "cancelled":
            result["error"] = "cancelled"
        elif rc != 0:
            bits = [f"{k}={summary[k]}" for k in ("failures", "errors") if summary[k]]
            result["error"] = f"unit_tests lỗi: rc = {rc}" + (f" ({', '.join(bits)})" if bits else "")
    except Exception as ex:  # noqa: BLE001
        result["error"] = f"{type(ex).__name__}: {ex}"
        result["traceback"] = traceback.format_exc()
    result.update({"rc": rc, "secs": round(time.time() - t0, 1), "log_tail": _tail(log_path),
                   "finished": time.strftime("%Y-%m-%d %H:%M:%S")})
    _write_json_atomic(out / "result.json", result)
    return 3 if rc == "cancelled" else (0 if not result["error"] else 1)


LAST_SESSION = "@last_session"


def _newest_session_id(store: Path) -> str:
    """Id of the newest session folder in the store ("last" when there is none yet): ids start with their timestamp."""
    try:
        names = sorted(d.name for d in (store / "sessions").iterdir() if d.is_dir())
    except OSError:
        names = []
    return names[-1] if names else "last"


def _sleep_until(deadline: float, jid: str, stop=None) -> bool:
    """Wait until time.time() reaches deadline; False when a cancel file turned up (or `stop` was set) meanwhile."""
    while True:
        left = deadline - time.time()
        if left <= 0:
            return True
        if stop is not None and stop.is_set():
            return False
        f = cancel_file(jid)
        if f is not None:
            if stop is not None:
                stop.reason = "cancelled"
                stop.set()
                _drop_cancel(f)
            return False
        time.sleep(min(1.0, left))


def profile_held(home: Path) -> bool:
    """Has a m365-cli of this job taken the Edge profile? (a diagnostic log under <job>/home/logs says "giữ Edge profile")"""
    try:
        for f in (home / "logs").glob("m365-cli-*.log"):
            if paths.PROFILE_HELD in f.read_text(encoding="utf-8", errors="replace"):
                return True
    except OSError:
        pass
    return False


def _wait_profile_held(home: Path, cap: float, jid: str, stop=None) -> bool:
    """Wait until profile_held(home), at most `cap` seconds (then go on anyway: False); also ends on cancel/stop."""
    deadline = time.time() + cap
    while not profile_held(home):
        if time.time() >= deadline or not _sleep_until(min(deadline, time.time() + 0.5), jid, stop):
            return False
    return True


def _guarded(fn, call, result: dict, lock) -> None:
    """Body of a background run's thread: an exception becomes the job's error instead of a lost traceback."""
    try:
        fn(*call)
    except Exception as ex:  # noqa: BLE001
        with lock:
            result["error"] = result["error"] or f"{type(ex).__name__}: {ex}"
            result.setdefault("traceback", traceback.format_exc())


def _run_session_job(job: dict) -> int:
    """kind "session": drive the interactive program (python -m m365_cli, or `exe`) on a copy of the workspace,
    one or more runs in a row; inputs go to its stdin. Runs under M365_CLI_UNATTENDED=1 with the daemon's
    config and Edge profile (session_config.json), so the profile that is already signed in is reused.
    A run with "background": true is started and the job goes on with the next run (which may begin
    "start_after_sec" seconds after this one started); the job waits for every run before it finishes. The
    daemon never holds the profile lock itself: each child takes it, so two overlapping runs compete for it. A run
    with "wait_profile_sec" waits (at most that long) until an earlier run's m365-cli logged that it holds the Edge profile before it starts. A run whose rc is listed in its "allow_rc" is not a failure. "@last_session" in a run's args is the newest
    session id of the job's project store at the moment that run starts."""
    from .main import load_config
    jid, out = _start_out(job)
    t0 = time.time()
    result = {"id": jid, "kind": "session", "started": time.strftime("%Y-%m-%d %H:%M:%S"), "runs": [], "error": None}
    cancelled = False
    lock = threading.RLock()                     # result and result.json: written by the main thread and background runs
    threads = []
    stop = StopFlag()                            # one cancel stops every run
    live = []                                    # Popen of every run started: killed when the job itself fails
    try:
        src = Path(job["workspace"])
        src = src if src.is_absolute() else APP_DIR / src
        ws_dir = out / "ws"
        _copy_workspace(src, ws_dir, job.get("exclude", DEFAULT_EXCLUDE))
        cfg = load_config(paths.config_path())
        cfg["profile_dir"] = str(Path(paths.profile_dir(cfg)).resolve())
        cfg_file = out / "session_config.json"
        cfg_file.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        env, _dirs, _found = tool_env()
        home = out / "home"                      # the job's own ~/.m365: isolated, inspectable afterwards
        home.mkdir(parents=True, exist_ok=True)
        env.update(M365_CLI_UNATTENDED="1", PYTHONUTF8="1", M365_HOME=str(home))
        store = paths.project_store(ws_dir, home=home)
        _write_json_atomic(out / "ws_snapshot.json", workspace_snapshot(ws_dir))
        exe = resolve_session_exe(job.get("exe"))
        if not exe:
            env["PYTHONPATH"] = str(APP_DIR)
        runs = _session_runs(job)
        slots = [None] * len(runs)               # result entry of run n (filled when it ends; listed in run order)

        def finish(n, entry, log_path):
            nonlocal cancelled
            rc, allowed = entry["rc"], entry.get("allow_rc") or []
            with lock:
                slots[n - 1] = entry
                result["runs"] = [e for e in slots if e is not None]
                if len(runs) == 1:
                    shutil.copyfile(log_path, out / "session_stdout.txt")
                if n == max(i for i, e in enumerate(slots, 1) if e is not None):
                    result.update(rc=rc, secs=entry["secs"], inputs=entry["inputs"], stdout_tail=entry["stdout_tail"])
                if rc == "cancelled":
                    cancelled = True
                    result["error"] = "cancelled"
                elif rc not in (0, "killed") and rc not in allowed and not result["error"]:
                    result["error"] = f"lượt chạy {n}: rc = {rc}"
                _write_json_atomic(out / "result.json", dict(result, total_secs=round(time.time() - t0, 1)))

        def execute(n, cmd, timeout, log_path, run, inputs, args, kill_after, started):
            with open(log_path, "w", encoding="utf-8") as log:
                rc = run_job_process(cmd, jid, timeout, log, cwd=str(ws_dir), env=env, poll=1.0,
                                     stdin_text="\n".join(inputs) + "\n",
                                     kill_after=float(kill_after) if kill_after else None, stop=stop, registry=live)
            entry = {"args": args, "inputs": inputs, "rc": rc, "secs": round(time.time() - started, 1),
                     "t_start": round(started - t0, 1), "stdout_tail": _tail(log_path)}
            if run.get("allow_rc"):
                entry["allow_rc"] = list(run["allow_rc"])
            finish(n, entry, log_path)

        prev_start = None
        for n, run in enumerate(runs, 1):
            if run.get("start_after_sec") and prev_start is not None:
                if not _sleep_until(prev_start + float(run["start_after_sec"]), jid, stop):
                    cancelled = True
                    result["error"] = "cancelled"
            if run.get("wait_profile_sec"):          # the run before holds the profile: it is busy from now on
                _wait_profile_held(home, float(run["wait_profile_sec"]), jid, stop)
            with lock:
                if result["error"] or stop.is_set():     # an earlier run already failed (or was cancelled)
                    break
            kill_after = run.get("kill_after_sec")
            inputs = [str(x) for x in run.get("inputs", [])]
            if not kill_after and not (inputs and inputs[-1].strip() == "/exit"):
                inputs.append("/exit")
            args = ["--config", str(cfg_file)] + (["--yes"] if job.get("env_yes") else []) + [str(a) for a in run.get("args", [])]
            apply_before_run(ws_dir, run.get("before_run"), store)
            if LAST_SESSION in args:
                sid = _newest_session_id(store)
                args = [sid if a == LAST_SESSION else a for a in args]
            cmd = ([exe] if exe else [sys.executable, "-m", "m365_cli"]) + args
            timeout = float(run.get("timeout_min", job.get("timeout_min", SESSION_RUN_TIMEOUT_MIN))) * 60
            log_path = out / f"session_stdout_{n}.txt"
            prev_start = time.time()
            call = (n, cmd, timeout, log_path, run, inputs, args, kill_after, prev_start)
            if run.get("background"):
                th = threading.Thread(target=_guarded, args=(execute, call, result, lock), daemon=True)
                th.start()
                threads.append(th)
            else:
                execute(*call)
        for th in threads:
            th.join()
    except Exception as ex:  # noqa: BLE001
        result["error"] = f"{type(ex).__name__}: {ex}"
        result["traceback"] = traceback.format_exc()
        stop.reason = "aborted"                  # no run may outlive the job: kill every live tree (the browser holds the profile)
        stop.set()
        for proc in list(live):
            if proc.poll() is None:
                kill_tree(proc)
        for th in threads:
            th.join(timeout=30)
    result["total_secs"] = round(time.time() - t0, 1)
    result["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write_json_atomic(out / "result.json", result)
    return 3 if cancelled else (0 if not result["error"] else 1)


KIND_RUNNERS = {"build_exe": _run_build_job, "unit_tests": _run_unit_tests_job, "session": _run_session_job}


# --------------------------------------------------------------------------- daemon
def _heartbeat(state: str, current=None, tools=None, extra=None):
    info = {"pid": os.getpid(), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "state": state,
            "current_job": current, "python": sys.version.split()[0]}
    if tools is not None:
        info["tools"] = tools
    if extra:
        info.update(extra)
    (RUNS / "_daemon.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")


def _popen(cmd, **kw):
    return popen_group(cmd, **kw)


class StopFlag(threading.Event):
    """Shared by the concurrent runs of one session job: set once (by the first run that sees the cancel file, or by
    the job when it fails), after which every run kills its own process tree and returns `reason`."""

    def __init__(self):
        super().__init__()
        self.reason = "cancelled"


def run_job_process(cmd, jid: str, timeout: float, log, cwd=None, env=None, poll: float = 5.0,
                    stdin_text=None, kill_after=None, stop=None, registry=None):
    """Run the job subprocess; poll for a cancel file and the timeout. Returns its exit code,
    "timeout", "cancelled" or "killed" (killed on purpose after `kill_after` seconds, to simulate a crash).
    stdin_text is written to its stdin by a helper thread (a child that never reads cannot block the timeout);
    stdin is then closed, except with kill_after (the process stays waiting). Every kill takes the whole tree.
    registry (a list): the Popen is appended to it as soon as it exists."""
    proc = _popen(cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                  stdin=subprocess.PIPE if stdin_text is not None else None)
    if registry is not None:
        registry.append(proc)           # the job kills every tree listed here when it fails itself
    writer = None
    if stdin_text is not None:
        def feed():
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.flush()
                if kill_after is None:
                    proc.stdin.close()
            except (OSError, ValueError):
                pass     # the process ended before reading its input
        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
    try:
        return _wait_job_process(proc, jid, timeout, log, poll, kill_after, stop)
    finally:
        if proc.poll() is None:
            kill_tree(proc)
        if writer is not None:
            writer.join(timeout=5)
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass


def _wait_job_process(proc, jid: str, timeout: float, log, poll: float, kill_after, stop=None):
    t0 = time.time()
    warned = False
    while True:
        try:
            rc = proc.wait(timeout=poll)
            if stop is not None and stop.is_set() and stop.reason == "aborted" and rc != 0:
                return stop.reason        # the job itself failed and killed this tree through the registry
            return rc
        except subprocess.TimeoutExpired:
            pass
        if kill_after is not None and time.time() - t0 >= kill_after:
            kill_tree(proc)
            return "killed"
        if stop is not None and stop.is_set():          # another run saw the cancel file (or the job failed)
            kill_tree(proc)
            return stop.reason
        f = cancel_file(jid)
        if f is not None and f.name == "ALL" and not warned:
            warned = True
            print(time.strftime("%H:%M:%S"), "CẢNH BÁO: testruns/cancel/ALL đang tồn tại, job bị hủy; hãy xóa file này.")
            log.write("CẢNH BÁO: testruns/cancel/ALL đang tồn tại, job bị hủy\n")
            log.flush()
        reason = "cancelled" if f is not None else ("timeout" if time.time() - t0 > timeout else None)
        if reason is None:
            continue
        if reason == "cancelled" and stop is not None:
            stop.reason = "cancelled"
            stop.set()                                  # the other runs stop too; the file is dropped once, here
        kill_tree(proc)
        if reason == "cancelled":
            _drop_cancel(f)
        return reason


def resolve_session_exe(exe) -> str:
    """"" -> "" (python -m m365_cli). Otherwise the path of a m365-cli.exe inside the app dir, else ValueError."""
    if exe in (None, ""):
        return ""
    if not isinstance(exe, str):
        raise ValueError(f"exe phải là chuỗi ({exe!r})")
    p = Path(exe)
    p = (p if p.is_absolute() else APP_DIR / p)
    try:
        p = p.resolve()
        app = APP_DIR.resolve()
    except (OSError, ValueError) as ex:
        raise ValueError(f"exe không hợp lệ ({exe!r}): {ex}")
    if p.name.lower() != "m365-cli.exe" or not (p == app or app in p.parents):
        raise ValueError(f"exe chỉ được là m365-cli.exe nằm trong thư mục chương trình ({app}); nhận được {exe!r}")
    return str(p)


class _HelpOnly(Exception):
    pass


class _ArgsCheckParser(argparse.ArgumentParser):
    """The CLI's own parser, used to check a session job's args: it raises instead of printing and exiting."""

    def error(self, message):
        raise ValueError(message)

    def print_help(self, file=None):
        pass

    def exit(self, status=0, message=None):     # only -h/--help gets here: the run would do nothing else
        raise _HelpOnly()


def _check_session_args(args, where: str) -> None:
    """A session run stays in its workspace copy: -C/--workspace/--cwd only as a relative path without '..', and
    no --config of its own (the runner passes the daemon's). Parsed by the CLI's own parser, so every spelling
    it accepts (-Cx, --workspace=x, abbreviations such as --work) is seen."""
    from .main import build_parser
    try:
        ns = build_parser(_ArgsCheckParser).parse_args([str(a) for a in args])
    except _HelpOnly:
        return
    except ValueError as ex:
        raise ValueError(f"{where}: tham số không hợp lệ ({ex})")
    if ns.config is not None:
        raise ValueError(f"{where}: không được tự đặt --config (runner truyền config của daemon)")
    if _leaves_folder(str(ns.cwd)):
        raise ValueError(f"{where}: -C/--workspace/--cwd phải là đường dẫn tương đối bên trong bản sao workspace, "
                         f"không có '..' ({ns.cwd!r})")


RESERVED_IDS = {"queue", "running", "done", "cancel", "hold", "stop", "all"}


def safe_job_id(jid) -> bool:
    """A job id becomes folder and file names under testruns/: plain name characters only, not . or ..,
    not a folder the runner itself uses, not starting with _ (_console, _daemon.json)."""
    return (isinstance(jid, str) and re.fullmatch(r"[\w.-]+", jid) is not None and jid not in (".", "..")
            and not jid.startswith("_") and jid.lower() not in RESERVED_IDS)


def validate_job(job) -> float:
    """Check a queued job before anything runs; returns the daemon timeout in seconds. Raises ValueError
    (Vietnamese message) for a malformed job."""
    if not isinstance(job, dict):
        raise ValueError("job phải là một đối tượng JSON")
    if not safe_job_id(job.get("id")):
        raise ValueError(f"'id' không hợp lệ ({job.get('id')!r}): chỉ dùng chữ, số, _ . - ; không phải . hoặc .., "
                         "không bắt đầu bằng _, không trùng queue/running/done/cancel/hold")
    kind = job.get("kind", "agent")
    if kind not in ("agent", *KIND_RUNNERS):
        raise ValueError(f"kind không hợp lệ: {kind!r} (agent | {' | '.join(KIND_RUNNERS)})")

    def number(value, name):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{name} phải là số dương ({value!r})")
    try:
        if "timeout_min" in job:
            number(job["timeout_min"], "timeout_min")
        if kind == "unit_tests":
            bad = [k for k in ("command", "args", "argv", "cmd") if k in job]
            if bad:
                raise ValueError(f"job unit_tests có lệnh cố định, không nhận khóa {', '.join(bad)}")
        if kind == "session":
            resolve_session_exe(job.get("exe"))
            if "runs" in job and (not isinstance(job["runs"], list) or not job["runs"]):
                raise ValueError("runs phải là danh sách không rỗng")
            for i, r in enumerate(_session_runs(job), 1):
                if not isinstance(r, dict):
                    raise ValueError(f"runs[{i}] phải là một đối tượng")
                if "timeout_min" in r:
                    number(r["timeout_min"], f"runs[{i}].timeout_min")
                if r.get("kill_after_sec") is not None:
                    number(r["kill_after_sec"], f"runs[{i}].kill_after_sec")
                for key in ("args", "inputs", "before_run"):
                    if key in r and not isinstance(r[key], list):
                        raise ValueError(f"runs[{i}].{key} phải là danh sách")
                for st in r.get("before_run") or []:
                    check_step(st, f"runs[{i}].before_run")
                if "background" in r and not isinstance(r["background"], bool):
                    raise ValueError(f"runs[{i}].background phải là true/false ({r['background']!r})")
                if "start_after_sec" in r:
                    v = r["start_after_sec"]
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                        raise ValueError(f"runs[{i}].start_after_sec phải là số không âm ({v!r})")
                if "wait_profile_sec" in r:
                    number(r["wait_profile_sec"], f"runs[{i}].wait_profile_sec")
                if "allow_rc" in r and not (isinstance(r["allow_rc"], list) and all(
                        isinstance(x, int) and not isinstance(x, bool) for x in r["allow_rc"])):
                    raise ValueError(f"runs[{i}].allow_rc phải là danh sách số nguyên ({r['allow_rc']!r})")
                _check_session_args(r.get("args") or [], f"runs[{i}].args")
        return job_timeout(job)
    except (TypeError, AttributeError) as ex:
        raise ValueError(f"job không hợp lệ: {ex}")


def _complete_result(jid: str, reason: str, minutes) -> None:
    """The daemon stopped job `jid` ("timeout" or "cancelled"): make sure testruns/<id>/result.json exists. A result
    the job wrote itself is kept (its own `error` wins) and completed with `finished` and `events_tail`."""
    out = RUNS / jid
    try:
        out.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads((out / "result.json").read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data.setdefault("id", jid)
        if not data.get("error"):
            data["error"] = ("cancelled" if reason == "cancelled" else
                             f"timeout sau {minutes:g} phút (daemon đã dừng job và các tiến trình con)")
        data.setdefault("finished", time.strftime("%Y-%m-%d %H:%M:%S"))
        try:
            lines = (out / "events.log").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        data.setdefault("events_tail", lines[-20:])
        _write_json_atomic(out / "result.json", data)
    except OSError:
        pass


def _reject_job(jf: Path, job, why: str) -> None:
    """Move an invalid queued job to done/ and leave a result.json saying why: testruns/<id>/ when the id is a
    safe name, else done/<file>.invalid.error.json (the id cannot be used as a folder name)."""
    print(f"Job không hợp lệ {jf.name}: {why}")
    jid = job.get("id") if isinstance(job, dict) else None
    data = {"id": jid if isinstance(jid, str) else None, "error": f"job không hợp lệ: {why}",
            "finished": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        if safe_job_id(jid):
            (RUNS / jid).mkdir(parents=True, exist_ok=True)
            _write_json_atomic(RUNS / jid / "result.json", data)
        else:
            _write_json_atomic(RUNS / "done" / (jf.name + ".invalid.error.json"), data)
    except OSError:
        pass
    jf.replace(RUNS / "done" / (jf.name + ".invalid"))


DEFAULT_JOB_GAP_SEC = 20


def _gap_before_next(job: dict, queue_not_empty: bool, cfg: dict) -> float:
    """Seconds the daemon waits after `job` before starting the next one: only after Copilot jobs (agent,
    session), only when another job is waiting; `job_gap_sec` in config.json (default 20, 0 disables)."""
    if not queue_not_empty or job.get("kind", "agent") not in ("agent", "session"):
        return 0
    try:
        return max(0.0, float(cfg.get("job_gap_sec", DEFAULT_JOB_GAP_SEC)))
    except (TypeError, ValueError):
        return DEFAULT_JOB_GAP_SEC


def _sleep_gap(secs: float, interrupted) -> None:
    """Sleep `secs` in short slices; return early as soon as `interrupted()` is true (STOP file, reload)."""
    left = secs
    while left > 0 and not interrupted():
        step = min(1.0, left)
        time.sleep(step)
        left -= step


def daemon(poll_secs: float = 5.0) -> int:
    start_time = time.time()
    try:
        last_reload = float(os.environ.get("M365_CLI_RELOADED", "")) or None
    except ValueError:
        last_reload = None
    for d in ("queue", "running", "done"):
        (RUNS / d).mkdir(parents=True, exist_ok=True)
    env, dirs, found = tool_env()
    if not found.get("cmake") or not found.get("ninja"):
        print("Đang cài cmake + ninja vào .venv (một lần)...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "cmake", "ninja"], check=False)
        env, dirs, found = tool_env()
    tools = {"found": found, "dirs": dirs}
    print(f"m365-cli daemon · theo dõi {RUNS / 'queue'} · tạo file {RUNS / 'STOP'} để dừng")
    for k, v in found.items():
        print(f"  {k:<20} {v or '(không có)'}")
    _heartbeat("idle", tools=tools)
    while True:
        if (RUNS / "STOP").exists():
            _heartbeat("stopped", tools=tools)
            print("Thấy file STOP, dừng daemon.")
            return 0
        jobs = sorted((RUNS / "queue").glob("*.json"))
        if should_reload(start_time, _source_mtimes(), last_reload, time.time()):
            print(time.strftime("%H:%M:%S"), "mã nguồn đã đổi, daemon tự khởi động lại")
            try:
                (RUNS / "_console").mkdir(exist_ok=True)
                with open(RUNS / "_console" / "_daemon.log", "a", encoding="utf-8") as lf:
                    lf.write(time.strftime("%Y-%m-%d %H:%M:%S") + " reload: source changed\n")
            except OSError:
                pass
            sys.stdout.flush()
            os.environ["M365_CLI_RELOADED"] = str(time.time())
            os.execv(sys.executable, [sys.executable, "-m", "m365_cli", "daemon"])
        if not jobs:
            _heartbeat("idle", tools=tools)
            time.sleep(poll_secs)
            continue
        jf = jobs[0]
        try:
            job = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, ValueError) as ex:
            print(f"Job hỏng {jf.name}: {ex}")
            jf.replace(RUNS / "done" / (jf.name + ".invalid"))
            continue
        try:
            timeout = validate_job(job)
        except ValueError as ex:
            _reject_job(jf, job, str(ex))
            continue
        jid = job["id"]
        running = RUNS / "running" / jf.name
        jf.replace(running)
        _heartbeat("running", current=jid, tools=tools)
        print(time.strftime("%H:%M:%S"), "▶", jid)
        log_dir = RUNS / "_console"
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / f"{jid}.log", "w", encoding="utf-8") as log:
            rc = run_job_process([sys.executable, "-m", "m365_cli", "job", str(running)], jid, timeout, log,
                                 cwd=APP_DIR, env=dict(env, PYTHONPATH=str(APP_DIR), PYTHONUTF8="1"),
                                 poll=poll_secs)
        print(time.strftime("%H:%M:%S"), "■", jid, "rc =", rc)
        if rc in ("timeout", "cancelled"):
            _complete_result(jid, rc, timeout / 60)
        running.replace(RUNS / "done" / jf.name)
        try:
            from .main import load_config
            gap = _gap_before_next(job, bool(list((RUNS / "queue").glob("*.json"))), load_config(paths.config_path()))
        except (OSError, ValueError):
            gap = 0
        if gap:
            print(time.strftime("%H:%M:%S"), f"chờ {gap:g} giây trước job kế tiếp")
            _heartbeat("idle", tools=tools)
            _sleep_gap(gap, lambda: (RUNS / "STOP").exists() or should_reload(start_time, _source_mtimes(), last_reload, time.time()))
