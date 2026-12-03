from __future__ import annotations

import argparse
import hashlib
import logging
import logging.handlers
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from neu import adapter

ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 8788
ERROR_ALREADY_EXISTS = 183
EXIT_ALREADY_RUNNING = 78


def mutex_name(data_dir: Path | str) -> str:
    digest = hashlib.sha1(str(Path(data_dir).resolve()).lower().encode("utf-8"), usedforsecurity=False).hexdigest()[:16]
    return rf"Local\neu-monitor-v2-{digest}"


class InstanceMutex:

    def __init__(self, data_dir: Path | str):
        self.name = mutex_name(data_dir)
        self.handle = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        handle = k32.CreateMutexW(None, False, self.name)
        if not handle:
            return False
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(wintypes.HANDLE(handle))
            return False
        self.handle = handle
        return True

    def release(self) -> None:
        if self.handle and os.name == "nt":
            import ctypes
            from ctypes import wintypes
            ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(self.handle))
            self.handle = None


def setup_logging(data_dir: Path) -> None:
    logs = data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(logs / "app.log", maxBytes=2_000_000, backupCount=5,
                                                        encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, console])
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="DKTC_NEU")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--api-base", default=adapter.PORTAL_API_BASE,
                    help="URL API đích. Mặc định là cổng tín chỉ NEU.")
    ap.add_argument("--secret-store", choices=("keyring", "memory"), default="keyring",
                    help="memory: không đọc/ghi Windows Credential Manager (thử với simulator, test)")
    ap.add_argument("--read-only", action="store_true",
                    help="chỉ đọc quota, danh mục, ghế và lớp đã đăng ký; không gửi lệnh ghi nào tới portal")
    args = ap.parse_args(argv)
    data_dir = Path(args.data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    mutex = InstanceMutex(data_dir)
    if not mutex.acquire():
        print(f"Đã có một DKTC_NEU chạy với thư mục dữ liệu {data_dir}.", file=sys.stderr)
        return EXIT_ALREADY_RUNNING
    with ExitStack() as cleanup:
        cleanup.callback(mutex.release)
        setup_logging(data_dir)
        from werkzeug.serving import make_server

        from neu.api import create_app
        from neu.engine.runtime import Runtime

        from neu.secrets import MemorySecretStore

        secrets = MemorySecretStore() if args.secret_store == "memory" else None
        runtime = Runtime(data_dir, api_base=args.api_base, secrets=secrets, read_only=args.read_only)
        cleanup.callback(runtime.close)
        app = create_app(runtime, ui_dir=ROOT / "ui")
        server = make_server("127.0.0.1", args.port, app, threaded=True)
        cleanup.callback(server.server_close)
        cleanup.callback(runtime.begin_stop)
        runtime.start()
        logging.getLogger("neu.app").info("DKTC_NEU ở http://127.0.0.1:%d, portal %s, dữ liệu %s%s",
                                          args.port, args.api_base, data_dir, ", chỉ đọc" if args.read_only else "")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0

if __name__ == "__main__":
    sys.exit(main())
