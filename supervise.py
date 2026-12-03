from __future__ import annotations

import argparse
import subprocess
import sys
import time
import webbrowser
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from app import DEFAULT_PORT, EXIT_ALREADY_RUNNING

ROOT = Path(__file__).parent
CHILD_CMD = [sys.executable, "app.py"]

RESTART_DELAY = 10
MAX_RAPID = 5
RAPID_WINDOW = 180
LONG_PAUSE = 300
STARTUP_TIMEOUT = 30
APP_URL = f"http://127.0.0.1:{DEFAULT_PORT}/"


def log(msg: str) -> None:
    print(f"[supervise {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main(*, open_browser: bool = False) -> None:
    try:
        _supervise(open_browser=open_browser)
    except KeyboardInterrupt:
        log("Ctrl+C — exiting")


def _wait_for_app(proc: subprocess.Popen) -> bool:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while proc.poll() is None and time.monotonic() < deadline:
        conn = HTTPConnection("127.0.0.1", DEFAULT_PORT, timeout=0.5)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            if response.status == 200 and b'<meta name="neu-mutation-token"' in response.read(4096):
                return proc.poll() is None
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.2)
    return False


def _supervise(*, open_browser: bool = False) -> None:
    restarts: list[float] = []
    attempt = 0
    while True:
        attempt += 1
        log(f"starting app.py (attempt {attempt})")
        try:
            proc = subprocess.Popen(CHILD_CMD, cwd=ROOT)
        except Exception as e:
            log(f"cannot even spawn app.py: {e} — retrying in {LONG_PAUSE}s")
            time.sleep(LONG_PAUSE)
            continue
        try:
            if open_browser:
                if _wait_for_app(proc):
                    open_browser = False
                    try:
                        opened = webbrowser.open(APP_URL)
                    except (OSError, webbrowser.Error):
                        opened = False
                    if not opened:
                        log(f"Open {APP_URL} in your browser.")
                elif proc.poll() is None:
                    log(f"DKTC_NEU is still starting. Open {APP_URL} when it is ready.")
            rc = proc.wait()
        except KeyboardInterrupt:
            log("Ctrl+C — waiting for the monitor to shut down")
            try:
                proc.wait(timeout=10)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                proc.kill()
                proc.wait()
            return
        if rc in (0, 2, EXIT_ALREADY_RUNNING):
            return
        now = time.time()
        restarts = [t for t in restarts if now - t < RAPID_WINDOW]
        restarts.append(now)
        if len(restarts) >= MAX_RAPID:
            log(f"monitor exited {MAX_RAPID}x within {RAPID_WINDOW}s (last rc={rc}) — "
                f"crash loop suspected, cooling down {LONG_PAUSE}s. Scroll up for the real error.")
            time.sleep(LONG_PAUSE)
            restarts.clear()
        else:
            log(f"app.py exited (rc={rc}) — restarting in {RESTART_DELAY}s "
                f"({len(restarts)}/{MAX_RAPID} rapid restarts)")
            time.sleep(RESTART_DELAY)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run and supervise DKTC_NEU.")
    parser.add_argument("--open-browser", action="store_true", help="Open the browser after the app is ready.")
    main(open_browser=parser.parse_args().open_browser)
