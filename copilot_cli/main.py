"""copilot-cli: a Claude-Code-like terminal agent backed by Microsoft 365 Copilot."""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path

from .agent import Agent
from .backends.base import BackendError
from .confirm import c
from .docs import DocError
from .tools import Workspace
from .ui import TerminalUI

APP_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = APP_DIR / "config.json"

HELP = """\
Lệnh trong phiên:
  /model [tên]   xem / đổi model (vd: /model Opus 5.5, /model Auto, /model GPT-6)
  /new           bắt đầu cuộc chat Copilot mới
  /compact       tóm tắt cuộc chat rồi chuyển sang chat mới (khi chat quá dài)
  /undo          hoàn tác thay đổi file gần nhất (gọi nhiều lần để lùi tiếp)
  /docs          xem các bộ tài liệu đã đính kèm; /docs add <thư mục> để thêm bộ mới
  /stats         thời gian và số lượt của các yêu cầu trong phiên
  /yes           tự đồng ý mọi thay đổi file và lệnh từ giờ (cẩn thận!)
  /help          trợ giúp
  /exit          thoát
Nhập nhiều dòng: kết thúc dòng bằng dấu \\ để xuống dòng tiếp.
Ctrl+C khi Copilot đang trả lời: dừng câu trả lời, quay về dấu nhắc.
"""


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def read_input(prompt: str) -> str:
    lines = []
    while True:
        line = input(prompt if not lines else c("… ", "2"))
        if line.endswith("\\"):
            lines.append(line[:-1])
            continue
        lines.append(line)
        return "\n".join(lines)


def agent_options(cfg: dict) -> dict:
    """Agent kwargs from config.json (chat limits) and selectors.json (error_patterns)."""
    opts = {}
    if "max_chat_chars" in cfg:
        opts["max_chat_chars"] = cfg["max_chat_chars"]
    if "max_chat_turns" in cfg:
        opts["max_chat_turns"] = cfg["max_chat_turns"]
    try:
        sel = json.loads((APP_DIR / "selectors.json").read_text(encoding="utf-8"))
        if sel.get("error_patterns"):
            opts["error_patterns"] = sel["error_patterns"]
    except (OSError, ValueError):
        pass
    return opts


def make_backend(cfg: dict, args):
    from .backends.edge import EdgeBackend
    return EdgeBackend(
        url=cfg.get("copilot_url", "https://m365.cloud.microsoft/chat"),
        profile_dir=str(Path(cfg.get("profile_dir") or APP_DIR / ".edge-profile")),
        headless=args.headless if args.headless is not None else cfg.get("headless", False),
        selectors_path=str(APP_DIR / "selectors.json"),
        reply_timeout=cfg.get("reply_timeout_sec", 300),
        max_message_chars=cfg.get("max_message_chars", 15000),
        model=args.model if args.model is not None else cfg.get("model", ""),
        channel=cfg.get("browser_channel", "msedge"),
        window=cfg.get("window", "normal"),
        account=cfg.get("account", ""),
        fallback_models=cfg.get("model_fallbacks", []),
    )


def format_collections(cols) -> str:
    if not cols:
        return "Chưa có tài liệu nào. Dùng /docs add <thư mục> hoặc --docs <thư mục>."
    rows = ["  #  tên                          file   chunk   bỏ qua   thời gian"]
    for i, s in enumerate(cols):
        rows.append(f"{i:>3}  {s.name[:28]:<28} {s.files:>5} {s.chunks:>7} {len(s.skipped):>8}   {s.secs:>6.1f}s")
    return "\n".join(rows)


def attach_docs(agent, root: str) -> bool:
    """Index a document folder and attach it; prints progress and stats. Returns success."""
    last = [0.0]

    def progress(done, total, name):
        if time.time() - last[0] > 0.3 or done == total:
            last[0] = time.time()
            print(c(f"\r  đang lập chỉ mục {done}/{total} {name[:40]}".ljust(78), "2"), end="", flush=True)

    try:
        print(c(f"Đang lập chỉ mục tài liệu: {root}", "2"))
        st = agent.attach_docs(root, cache_dir=str(APP_DIR / ".copilot-cli-cache"), progress=progress)
    except (DocError, OSError) as ex:
        print(c(f"\nLỗi tài liệu: {ex}", "31"))
        return False
    print(f"\r{' ' * 78}\r" + f"Đã đính kèm '{st.name}': {st.files} file, {st.chunks} chunk, "
          f"{len(st.skipped)} file bỏ qua, {st.secs:.1f}s")
    for s in st.skipped[:5]:
        print(c(f"  bỏ qua: {s}", "2"))
    return True


def format_stats(stats) -> str:
    if not stats:
        return "Chưa có yêu cầu nào."
    rows = ["  #  tổng    Copilot  công cụ  lượt  lỗi định dạng  yêu cầu"]
    for i, s in enumerate(stats, 1):
        req = s.request.replace("\n", " ")[:40]
        rows.append(f"{i:>3}  {s.total_secs:5.1f}s  {s.copilot_secs:6.1f}s  {s.tool_secs:6.1f}s  "
                    f"{len(s.turns):>4}  {s.format_errors:>13}  {req}")
    turns = [t.copilot_secs for s in stats for t in s.turns]
    rows.append(f"Trung bình mỗi lượt Copilot: {sum(turns) / len(turns):.1f}s ({len(turns)} lượt)")
    return "\n".join(rows)


class StopOnCtrlC:
    """While Copilot is busy, Ctrl+C asks the backend to stop (a 2nd Ctrl+C within 2s aborts)."""

    def __init__(self, backend):
        self.backend = backend
        self.busy = False
        self.last = 0.0
        signal.signal(signal.SIGINT, self._handler)

    def _handler(self, signum, frame):
        now = time.time()
        if not self.busy or now - self.last < 2:
            raise KeyboardInterrupt
        self.last = now
        self.backend.stop()


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "daemon":
        from .runner import daemon
        return daemon()
    if argv and argv[0] == "job":
        from .runner import run_job
        return run_job(argv[1])
    if argv and argv[0] == "eval":
        from .evals import main as eval_main
        return eval_main(argv[1:])
    ap = argparse.ArgumentParser(prog="copilot-cli", description=__doc__)
    ap.add_argument("command", nargs="?", default="chat", choices=["chat", "login", "eval"],
                    help="chat (mặc định), login (đăng nhập lần đầu) hoặc eval (chạy bộ đánh giá)")
    ap.add_argument("-C", "--cwd", default=".", help="thư mục làm việc (repo). Mặc định: thư mục hiện tại")
    ap.add_argument("-p", "--prompt", help="chạy một yêu cầu rồi thoát")
    ap.add_argument("-m", "--model", help="model trên Copilot, vd 'Opus 5.5', 'Auto', 'GPT-6'")
    ap.add_argument("--headless", dest="headless", action="store_true", default=None, help="ẩn trình duyệt")
    ap.add_argument("--show", dest="headless", action="store_false", help="hiện trình duyệt")
    ap.add_argument("--docs", action="append", default=[], metavar="THƯ_MỤC",
                    help="thư mục tài liệu để Copilot tra cứu (lặp lại được; thêm vào khóa docs trong config)")
    ap.add_argument("--yes", action="store_true", help="tự đồng ý mọi thay đổi (không khuyến khích)")
    ap.add_argument("--shell", help="powershell | cmd | bash")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = ap.parse_args(argv)

    cfg = load_config(Path(args.config))
    if args.command == "login":
        args.headless = False
    backend = make_backend(cfg, args)

    if args.command == "login":
        try:
            backend.login()
        except BackendError as ex:
            print(c(f"Lỗi: {ex}", "31"))
            return 1
        finally:
            backend.close()
        return 0

    ws = Workspace(args.cwd, shell=args.shell or cfg.get("shell", "auto"),
                   max_output=cfg.get("max_tool_output_chars", 12000), read_roots=cfg.get("read_roots") or [])
    ui = TerminalUI(model_name=lambda: backend.current_model, auto_yes=args.yes)
    agent = Agent(backend, ws, ui, max_steps=cfg.get("max_steps", 25), **agent_options(cfg))

    print(c("copilot-cli", "1;35"), c(f"· {ws.root} · shell {ws.shell}", "2"))
    for d in list(cfg.get("docs") or []) + args.docs:
        attach_docs(agent, d)
    t = time.time()
    try:
        ui.status("Đang mở Copilot…")
        backend.start()
        agent.new_chat()
    except BackendError as ex:
        print(c(f"Lỗi: {ex}", "31"))
        backend.close()
        return 1
    ui.status(f"Sẵn sàng sau {time.time() - t:.1f}s · model: {backend.current_model or 'mặc định'}")
    if getattr(backend, "model_warning", None):
        print(c(f"Cảnh báo: {backend.model_warning} — đang dùng model mặc định của Copilot.", "33"))

    guard = StopOnCtrlC(backend)

    def run(text: str) -> None:
        guard.busy = True
        try:
            answer = agent.ask(text)
            ui.clear_status()
            print("\n" + answer)
            s = agent.stats[-1]
            print(c(f"\n({s.total_secs:.1f}s · {len(s.turns)} lượt Copilot)", "2"))
        except KeyboardInterrupt:
            ui.clear_status()
            print(c("\n(Đã dừng. Copilot có thể còn dở dang — gõ tiếp để nói nó làm gì.)", "33"))
        except BackendError as ex:
            ui.clear_status()
            print(c(f"Lỗi Copilot: {ex}", "31"))
        finally:
            guard.busy = False

    try:
        if args.prompt:
            run(args.prompt)
            return 0
        print(c("Gõ /help để xem lệnh.", "2"))
        while True:
            try:
                text = read_input(c("\n› ", "1;32")).strip()
            except EOFError:
                break
            if not text:
                continue
            cmd, _, arg = text.partition(" ")
            if cmd in ("/exit", "/quit"):
                break
            elif cmd == "/help":
                print(HELP)
            elif cmd == "/new":
                agent.new_chat()
                ui.status(f"Đã mở cuộc chat mới · model: {backend.current_model or 'mặc định'}")
            elif cmd == "/compact":
                if not agent.started:
                    print(c("Chưa có gì để tóm tắt (chat còn trống).", "33"))
                else:
                    try:
                        ui.status("Đang nhờ Copilot tóm tắt…")
                        summary = agent.compact()
                        ui.clear_status()
                        print(f"Đã chuyển sang chat mới. Bản tóm tắt ({len(summary)} ký tự):\n{summary}")
                    except BackendError as ex:
                        ui.clear_status()
                        print(c(f"Lỗi Copilot: {ex}", "31"))
            elif cmd == "/model":
                if not arg.strip():
                    print(f"Model hiện tại: {backend.current_model or 'mặc định'}")
                else:
                    try:
                        print(f"Đã chọn: {backend.set_model(arg.strip())}")
                    except BackendError as ex:
                        print(c(str(ex), "31"))
            elif cmd == "/docs":
                sub, _, rest = arg.strip().partition(" ")
                if not sub:
                    print(format_collections(agent.docs.collections))
                elif sub == "add" and rest.strip():
                    attach_docs(agent, rest.strip().strip('"'))
                else:
                    print(c("Cú pháp: /docs  hoặc  /docs add <thư mục>", "33"))
            elif cmd == "/undo":
                print(agent.undo())
            elif cmd == "/stats":
                print(format_stats(agent.stats))
            elif cmd == "/yes":
                ui.always = {"edit": True, "command": True}
                print(c("Đã bật tự đồng ý cho phiên này.", "33"))
            elif cmd.startswith("/"):
                print(c(f"Không có lệnh {cmd}. Gõ /help.", "33"))
            else:
                run(text)
    except KeyboardInterrupt:
        print()
    finally:
        backend.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
