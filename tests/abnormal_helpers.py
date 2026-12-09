"""Shared by the abnormal-session tests (test_abnormal_*.py, test_diag_log.py, test_runner_abnormal.py): a temporary
M365_HOME, child processes (a Python snippet or `python -m m365_cli ...`) with their own env, folder and stdin, a hard
kill (POSIX SIGKILL, Windows TerminateProcess) and a file barrier that lets several children start an operation at
the same moment. Importing this module does nothing else: children import it for barrier_wait() and report()."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHILD_TIMEOUT = 180.0       # generous (a slow Windows VM): a child that hangs fails its test instead of hanging the suite
PIPE = subprocess.PIPE      # start(stdin=PIPE): the child's input stays open, the test writes it with Child.send()


def wait_for(predicate, timeout: float = CHILD_TIMEOUT, interval: float = 0.005) -> bool:
    """Poll predicate() until it is true (True) or timeout seconds have passed (False)."""
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def child_env(home, **extra) -> dict:
    """The environment of a child: this one without M365_CLI_* (the test run's own switches), M365_HOME=home, the
    repo importable, UTF-8 output. extra adds variables (a value None removes one), e.g. M365_CLI_UNATTENDED="1"."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("M365_CLI_")}
    env["M365_HOME"] = str(home)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT)] + [p for p in [os.environ.get("PYTHONPATH")] if p])
    for key, value in extra.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


def kill_hard(proc, timeout: float = CHILD_TIMEOUT) -> None:
    """Kill like a crash, Task Manager or a closed console: no cleanup runs in the child (POSIX SIGKILL; Windows
    TerminateProcess, which is what Popen.kill does there). Returns once the process is gone."""
    if proc.poll() is None:
        if os.name == "nt":      # a venv's python.exe is a launcher: take its child (the interpreter) down with it
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            proc.kill()
        except OSError:
            pass                 # it ended meanwhile
    proc.wait(timeout)
    if proc.stdin is not None:   # started with stdin=PIPE
        try:
            proc.stdin.close()
        except OSError:
            pass


class Child:
    """A started child process. stdout and stderr go to one file, so a chatty child never blocks on a full pipe."""

    def __init__(self, proc: subprocess.Popen, log: Path):
        self.proc = proc
        self.log = Path(log)

    @property
    def pid(self) -> int:
        """Popen's pid: on a Windows venv that of the launcher (python.exe redirector), NOT the interpreter's. Use the
        pid the child reports itself (signal_ready / barrier_wait + FileBarrier.pid_of) wherever it is compared with
        a pid the child wrote."""
        return self.proc.pid

    def output(self) -> str:
        """What the child printed, with "\n" line ends (a Windows console program writes CRLF)."""
        try:
            return self.log.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n")
        except OSError:
            return ""

    def wait(self, timeout: float = CHILD_TIMEOUT) -> int:
        """Exit code; a child still running after timeout is killed and the test fails with its output."""
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            kill_hard(self.proc)
            raise AssertionError(f"tiến trình con {self.pid} vẫn chạy sau {timeout:g}s:\n{self.output()}")

    def kill(self) -> None:
        kill_hard(self.proc)

    def send(self, text: str) -> None:
        """More input for a child started with stdin=PIPE."""
        self.proc.stdin.write(text.encode("utf-8"))
        self.proc.stdin.flush()

    def interrupt(self) -> None:
        """(Popen's pid is used here on purpose: CTRL_BREAK goes to the child's process group, which a launcher and the
        interpreter behind it share.) Ctrl+C as a user presses it. POSIX: SIGINT. Windows: CTRL_BREAK_EVENT to the child's own process group
        (start it with new_group=True; a Ctrl+C event cannot be aimed at one process there), OSError when this
        process shares no console with it."""
        if os.name == "nt":
            os.kill(self.pid, signal.CTRL_BREAK_EVENT)
        else:
            self.proc.send_signal(signal.SIGINT)


def start(cmd: list, home, log, cwd=None, env=None, stdin=None, new_group=False) -> Child:
    """Start cmd with child_env(home, **env) in cwd (default: the repo). stdin: None (empty input), a str that the
    child reads as its input (written to a file first, so a large input never blocks), or PIPE (kept open: the test
    writes more with Child.send). new_group: Windows CREATE_NEW_PROCESS_GROUP, for Child.interrupt."""
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    if stdin is None:
        source = subprocess.DEVNULL
    elif stdin is PIPE:
        source = PIPE
    else:
        feed = log.with_name(log.name + ".stdin")
        feed.write_bytes(stdin.encode("utf-8"))
        source = open(feed, "rb")
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if new_group and os.name == "nt" else {}
    try:
        with open(log, "wb") as out:
            proc = subprocess.Popen([str(c) for c in cmd], cwd=str(cwd or ROOT), env=child_env(home, **(env or {})),
                                    stdin=source, stdout=out, stderr=subprocess.STDOUT, **kw)
    finally:
        if isinstance(stdin, str):
            source.close()
    return Child(proc, log)


def start_python(code: str, *args, home, log, cwd=None, env=None, stdin=None) -> Child:
    """Run a Python snippet (dedented, saved next to the log as <log>.py) with args in sys.argv[1:]."""
    script = Path(log).with_suffix(".py")
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(textwrap.dedent(code), encoding="utf-8")
    return start([sys.executable, script, *args], home, log, cwd=cwd, env=env, stdin=stdin)


def start_cli(args, *, home, log, cwd, fake=None, unattended=True, config=None, env=None, stdin=None,
              new_group=False) -> Child:
    """`python -m m365_cli args...` in cwd (the project folder). fake: a fake-backend script (fake_backend()), so no
    browser is used; unattended: M365_CLI_UNATTENDED=1 (nobody is asked anything); config: a dict written next to
    the log and given as --config; None: an empty one (never the config.json next to the program: on the laptop that
    is the user's live config, whose profile_dir would put these children on his real Edge profile)."""
    extra = dict(env or {})
    if fake is not None:
        extra["M365_CLI_FAKE_BACKEND"] = str(fake)
    if unattended:
        extra["M365_CLI_UNATTENDED"] = "1"
    args = [str(a) for a in args]
    if "--config" not in args:
        cfg = Path(log).with_suffix(".config.json")
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(config if config is not None else {}, ensure_ascii=False), encoding="utf-8")
        args += ["--config", str(cfg)]
    return start([sys.executable, "-m", "m365_cli", *args], home, log, cwd=cwd, env=extra, stdin=stdin,
                 new_group=new_group)


def dead_pid() -> int:
    """The pid of a process that has finished (and was waited for): no process runs under it now."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def fake_backend(path, replies, **options) -> Path:
    """Write a script for M365_CLI_FAKE_BACKEND: replies are texts or {"sleep": secs, "wait_for": file, "text": "..."};
    options: start_sleep (secs), trace_dir (marks "start", "send-1", ... as they begin); see backends/fake.py."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"replies": [dict(r, **{k: str(v) for k, v in r.items() if isinstance(v, Path)}) if isinstance(r, dict)
                        else r for r in replies]}
    data.update({k: str(v) if isinstance(v, Path) else v for k, v in options.items()})
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


# ------------------------------------------------------------------------------------------- in the children
def barrier_wait(folder, name, timeout: float = CHILD_TIMEOUT) -> None:
    """Child side of FileBarrier: say "ready" (the file ready-<name> holds this process's own pid: on a Windows venv
    the pid of Popen is the launcher's, not the interpreter's), then wait for the test's go."""
    folder = Path(folder)
    tmp = folder / f"part-{name}.{os.getpid()}"
    tmp.write_text(str(os.getpid()), encoding="ascii")
    os.replace(tmp, folder / f"ready-{name}")
    if not wait_for((folder / "go").exists, timeout, interval=0.001):
        raise TimeoutError(f"barrier {folder}: no go after {timeout:g}s")


def signal_ready(path) -> None:
    """Child side: create `path` (the test waits for it) holding this process's own pid, in one step. Tests that kill
    a child and then look at what it left behind (temp files named with its pid) compare with this pid: on a Windows
    venv Child.pid (Popen's) is the launcher's, not the interpreter's."""
    path = Path(path)
    tmp = path.with_name(path.name + f".{os.getpid()}.part")
    tmp.write_text(str(os.getpid()), encoding="ascii")
    os.replace(tmp, path)


def report(path, data) -> None:
    """Child side: hand a JSON result to the test in one step (the test never reads half of it)."""
    path = Path(path)
    tmp = path.with_name(path.name + f".{os.getpid()}.part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_report(path, child: Child = None, timeout: float = CHILD_TIMEOUT):
    """Test side of report(): wait for the file and parse it. A child that dies first fails the test with its output."""
    path = Path(path)
    wait_for(lambda: path.exists() or (child is not None and child.proc.poll() is not None), timeout)
    if not path.exists():
        raise AssertionError(f"không có kết quả {path.name}"
                             + (f"; tiến trình con:\n{child.output()}" if child else ""))
    return json.loads(path.read_text(encoding="utf-8"))


class FileBarrier:
    """Several children start an operation at the same moment: each calls barrier_wait(folder, name) in its code;
    the test calls release() once, which waits until all `parties` are ready, then lets them go together."""

    def __init__(self, folder, parties: int):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.parties = parties

    def pid_of(self, name: str) -> int:
        """The pid a child saw for itself (os.getpid()) when it reached the barrier under `name`."""
        return int((self.folder / f"ready-{name}").read_text(encoding="ascii"))

    def release(self, children=(), timeout: float = CHILD_TIMEOUT) -> None:
        def ready():
            return len(list(self.folder.glob("ready-*"))) >= self.parties
        if not wait_for(lambda: ready() or any(c.proc.poll() is not None for c in children), timeout) or not ready():
            raise AssertionError(f"barrier: {len(list(self.folder.glob('ready-*')))}/{self.parties} sẵn sàng\n"
                                 + "\n".join(f"--- {c.pid}:\n{c.output()}" for c in children))
        (self.folder / "go").touch()


def big_text(k: int, size: int = 200_000) -> str:
    """A deterministic text of `size` characters, different for each k (Vietnamese letters; CRLF for odd k)."""
    line = f"phiên bản {k}: dữ liệu tiếng Việt — ghi đè cả file một lần" + ("\r\n" if k % 2 else "\n")
    return (line * (size // len(line) + 1))[:size]


# ------------------------------------------------------------------------------------------- in the tests
class AbnormalCase(unittest.TestCase):
    """setUp gives self.tmp (removed afterwards), self.home (an empty M365_HOME for the children) and self.work (a
    project folder). self.python()/self.cli() start children that are killed at the end of the test if still running."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="m365_abn_")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.children = []
        self._n = 0
        self.addCleanup(self._stop_children)          # runs before the folder is removed

    def _stop_children(self):
        for child in self.children:
            kill_hard(child.proc)

    def _log(self) -> Path:
        self._n += 1
        return self.tmp / "children" / f"c{self._n:03d}.log"

    def python(self, code: str, *args, **kw) -> Child:
        child = start_python(code, *args, home=kw.pop("home", self.home), log=self._log(), **kw)
        self.children.append(child)
        return child

    def cli(self, *args, **kw) -> Child:
        child = start_cli(list(args), home=kw.pop("home", self.home), log=self._log(), cwd=kw.pop("cwd", self.work),
                          **kw)
        self.children.append(child)
        return child

    def barrier(self, parties: int) -> FileBarrier:
        self._n += 1
        return FileBarrier(self.tmp / f"barrier{self._n:03d}", parties)
