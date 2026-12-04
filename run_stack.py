#!/usr/bin/env python3
"""Start or stop the OpenCode IP Rotator stack (proxy :8000 + rotator :8001).

Uses plain Python (no shell scripts) so the workflow matches this repo's tooling.
WARP must already be configured: `warp-cli --accept-tos proxy port 40000` and
`warp-cli --accept-tos mode proxy`, otherwise the proxy falls back to the direct
interface IP and rotation cannot change the egress address.

Usage:
    python run_stack.py start     # start both processes
    python run_stack.py stop      # stop them
    python run_stack.py status    # show health of both endpoints
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
VENV_PYTHON = PROJECT_ROOT / ".venv" / "bin" / "python"
DATA_DIR = PROJECT_ROOT / "data"
PID_FILE = DATA_DIR / "stack.pids"

PROXY_HEALTH = "http://127.0.0.1:8000/health"
ROTATOR_HEALTH = "http://127.0.0.1:8001/health"


def _ensure_python() -> str:
    return str(VENV_PYTHON if VENV_PYTHON.exists() else Path(sys.executable))


def _spawn(script: str, env_extra: dict[str, str] | None = None) -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    log_path = DATA_DIR / f"{Path(script).stem}.log"
    handle = open(log_path, "ab")
    process = subprocess.Popen(
        [_ensure_python(), script],
        cwd=str(PROJECT_ROOT),
        stdout=handle,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )
    return process.pid


def _read_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def _wait_healthy(url: str, attempts: int = 20) -> dict | None:
    for _ in range(attempts):
        try:
            return _read_json(url)
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(1)
    return None


def start() -> int:
    if PID_FILE.exists():
        print("Stack appears to be running. Run `stop` first.")
        return 1
    proxy_pid = _spawn("server.py")
    rotator_pid = _spawn("rotator.py", {"WARP_ROTATION_INTERVAL": "300"})
    PID_FILE.write_text(f"{proxy_pid}\n{rotator_pid}\n", encoding="utf-8")

    proxy_state = _wait_healthy(PROXY_HEALTH)
    rotator_state = _wait_healthy(ROTATOR_HEALTH)
    print(f"proxy :8000   pid={proxy_pid}  health={proxy_state}")
    print(f"rotator :8001 pid={rotator_pid}  health={rotator_state}")
    return 0 if proxy_state and rotator_state else 1


def stop() -> int:
    if not PID_FILE.exists():
        print("No PID file; nothing tracked for shutdown.")
        return 1
    for token in PID_FILE.read_text(encoding="utf-8").split():
        try:
            os.kill(int(token), signal.SIGTERM)
        except (ProcessLookupError, ValueError):
            continue
    PID_FILE.unlink(missing_ok=True)
    print("Stopped proxy and rotator.")
    return 0


def status() -> int:
    ok = True
    for label, url in (("proxy :8000", PROXY_HEALTH), ("rotator :8001", ROTATOR_HEALTH)):
        try:
            print(f"{label}: {_read_json(url)}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"{label}: DOWN ({exc})")
            ok = False
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["start", "stop", "status"])
    args = parser.parse_args()
    return {"start": start, "stop": stop, "status": status}[args.action]()


if __name__ == "__main__":
    raise SystemExit(main())
