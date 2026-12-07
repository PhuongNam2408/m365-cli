"""Shared helpers of the hidden acceptance checks. A check runs with cwd = the job's project copy (verify_session.py
commands_ok), imports the project's modules from there and exits 0 (PASS) or 1 (FAIL, reasons printed)."""
import importlib
import os
import sys

sys.path.insert(0, os.getcwd())
FAILS = []


def eq(got, want, what):
    if got != want:
        FAILS.append(f"{what}: được {got!r}, cần {want!r}")


def near(got, want, what, tol=1e-6):
    try:
        ok = abs(float(got) - float(want)) <= tol
    except (TypeError, ValueError):
        ok = False
    if not ok:
        FAILS.append(f"{what}: được {got!r}, cần {want!r}")


def expect(cond, what):
    if not cond:
        FAILS.append(what)


def raises(exc, fn, what):
    try:
        fn()
    except exc:
        return
    except Exception as ex:  # noqa: BLE001
        FAILS.append(f"{what}: ném {type(ex).__name__}: {ex} (cần {exc})")
        return
    FAILS.append(f"{what}: không ném {exc}")


def call(fn, *args, what=None, **kw):
    """fn(*args, **kw); an exception becomes a failure (returns None)."""
    try:
        return fn(*args, **kw)
    except Exception as ex:  # noqa: BLE001
        FAILS.append(f"{what or fn.__name__}: ném {type(ex).__name__}: {ex}")
        return None


def need(module, *names):
    """The named attributes of a project module; a missing module or name ends the check with FAIL."""
    try:
        mod = importlib.import_module(module)
    except Exception as ex:  # noqa: BLE001
        FAILS.append(f"không import được {module}: {type(ex).__name__}: {ex}")
        finish(module)
    missing = [n for n in names if not hasattr(mod, n)]
    if missing:
        FAILS.append(f"{module} thiếu: {', '.join(missing)}")
        finish(module)
    return [getattr(mod, n) for n in names]


def finish(name):
    if FAILS:
        print(f"FAIL {name}")
        for f in FAILS:
            print("  -", f)
        sys.exit(1)
    print(f"PASS {name}")
    sys.exit(0)
