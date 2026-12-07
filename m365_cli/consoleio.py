"""Console streams as UTF-8 in every entry point (frozen exe, python -m, shim): through a pipe Python otherwise
uses the ANSI code page and Vietnamese text crashes or is mangled."""
import sys


def ensure_utf8() -> None:
    """Switch stdin/stdout/stderr that are not UTF-8 to UTF-8 (errors=replace). Never raises."""
    for name in ("stdin", "stdout", "stderr"):
        try:
            stream = getattr(sys, name, None)
            if stream is None:
                continue
            enc = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
            if enc in ("utf-8", "utf8"):
                continue
            reconf = getattr(stream, "reconfigure", None)
            if reconf is not None:
                reconf(encoding="utf-8", errors="replace")
        except Exception:
            pass
