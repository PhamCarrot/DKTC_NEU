from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent
CHILD_CMD = [sys.executable, "app.py"]

RESTART_DELAY = 10
MAX_RAPID = 5
RAPID_WINDOW = 180
LONG_PAUSE = 300


def log(msg: str) -> None:
    print(f"[supervise {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main() -> None:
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
            rc = proc.wait()
        except KeyboardInterrupt:
            log("Ctrl+C — terminating monitor and exiting for real")
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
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
            try:
                time.sleep(RESTART_DELAY)
            except KeyboardInterrupt:
                log("Ctrl+C during restart wait — exiting")
                return


if __name__ == "__main__":
    main()
