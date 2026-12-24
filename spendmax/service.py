"""Keep SpendMax running in the background for your phone.

    python -m spendmax.service install     # start now, and at every login
    python -m spendmax.service restart     # after updating the code
    python -m spendmax.service status
    python -m spendmax.service uninstall

Uses its own port, so `python -m spendmax` still works beside it. It is a macOS
LaunchAgent: it runs as you, once you've logged in to the Mac.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from spendmax.config import data_dir

LABEL = "local.spendmax"
PORT = 8010
PROJECT = Path(__file__).resolve().parent.parent


def agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def agent() -> dict:
    log = str(data_dir() / "service.log")
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "spendmax", "--no-browser", "--no-request-log", f"--port={PORT}"],
        "WorkingDirectory": str(PROJECT),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,  # if it can't start, don't spin
        "Umask": 0o077,          # the log and anything else it creates is yours alone
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def target() -> str:
    return f"gui/{os.getuid()}/{LABEL}"


def answers(timeout: float = 2) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def wait_until_up(seconds: int = 20) -> bool:
    for _ in range(seconds):
        if answers():
            return True
        time.sleep(1)
    return False


def install() -> bool:
    path = agent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(agent()))
    if launchctl("bootout", target()).returncode == 0:
        time.sleep(2)  # the old one needs a moment to let go of the port
    result = launchctl("bootstrap", f"gui/{os.getuid()}", str(path))
    if result.returncode:
        print(f"launchctl: {result.stderr.strip()}")
        return False
    return wait_until_up()


def restart() -> bool:
    return launchctl("kickstart", "-k", target()).returncode == 0 and wait_until_up()


def uninstall() -> None:
    launchctl("bootout", target())
    agent_path().unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m spendmax.service", description="Run SpendMax in the background.")
    parser.add_argument("action", choices=("install", "restart", "status", "uninstall"))
    action = parser.parse_args(argv).action
    if action == "uninstall":
        uninstall()
        print("Stopped, and won't start at login any more.")
        return
    up = {"install": install, "restart": restart, "status": answers}[action]()
    print(f"SpendMax is running in the background on port {PORT}." if up
          else f"SpendMax isn't answering on port {PORT}. See {data_dir() / 'service.log'}")
    sys.exit(0 if up else 1)


if __name__ == "__main__":
    main()
