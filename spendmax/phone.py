"""Connect your phone through Tailscale. Run it once, after signing in to
Tailscale on this Mac and turning on HTTPS certificates:

    python -m spendmax.phone          # set up, or check an existing setup
    python -m spendmax.phone --off    # stop sharing with the phone

It reads this Mac's private address and your login from Tailscale, saves them
in .env, points Tailscale at SpendMax and restarts the background app. Your
login is never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from spendmax import service
from spendmax.access import Phone
from spendmax.config import data_dir

CLI_PATHS = ("/usr/local/bin/tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale")


class SetupProblem(Exception):
    """Something to do first; the message says what."""


def find_cli() -> str:
    found = shutil.which("tailscale") or next((p for p in CLI_PATHS if os.access(p, os.X_OK)), None)
    if not found:
        raise SetupProblem("Tailscale isn't installed. Get the Mac app from https://tailscale.com/download, open it and sign in.")
    return found


def run(cli: str, *args: str) -> str:
    try:
        result = subprocess.run([cli, *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SetupProblem(f"`tailscale {args[0]}` didn't finish. Open the Tailscale app and check it's connected.") from None
    if result.returncode:
        raise SetupProblem(f"`tailscale {args[0]}` failed. Open the Tailscale app and check it's signed in and connected.")
    return result.stdout


def identify(status: dict) -> Phone:
    """This Mac's address and your login, from `tailscale status --json`."""
    if status.get("BackendState") != "Running":
        raise SetupProblem("Tailscale isn't connected. Open the Tailscale app, sign in and connect.")
    me = status["Self"]
    if me.get("Tags"):
        raise SetupProblem("This Mac is tagged in Tailscale, so it has no owner. Remove its tags in the Tailscale admin page.")
    if not status.get("CertDomains"):
        raise SetupProblem("HTTPS is off. At https://login.tailscale.com/admin/dns turn on MagicDNS, then HTTPS Certificates.")
    return Phone(host=me["DNSName"].rstrip(".").lower(), login=status["User"][str(me["UserID"])]["LoginName"])


def save_settings(path: Path, values: dict[str, str | None]) -> None:
    """Set (or, with None, remove) keys in .env, leaving every other line alone."""
    lines = path.read_text().splitlines() if path.exists() else []
    kept = [l for l in lines if l.partition("=")[0].strip() not in values]
    text = "\n".join(kept + [f"{k}={v}" for k, v in values.items() if v is not None]) + "\n"
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".env-")  # created 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def check(phone: Phone) -> str | None:
    """Ask for a page the way the phone will. None if it works."""
    try:
        with urllib.request.urlopen(f"https://{phone.host}/api/status", timeout=45) as r:
            return None if json.load(r).get("phone") else "SpendMax didn't recognize the request as coming through Tailscale."
    except urllib.error.HTTPError as err:
        return f"SpendMax or Tailscale refused the request (HTTP {err.code})."
    except (OSError, ValueError):
        return "No answer yet. The first certificate can take a few minutes: run this again shortly."


def set_up() -> Phone:
    cli = find_cli()
    phone = identify(json.loads(run(cli, "status", "--json")))
    if any(json.loads(run(cli, "serve", "status", "--json") or "{}").get("AllowFunnel", {}).values()):
        raise SetupProblem("Tailscale Funnel is on, which shares with the public internet. Turn it off with: tailscale funnel reset")
    save_settings(data_dir() / ".env", {"SPENDMAX_PHONE_HOST": phone.host, "SPENDMAX_PHONE_LOGIN": phone.login})
    if not service.install():
        raise SetupProblem(f"SpendMax didn't start in the background. See {data_dir() / 'service.log'}")
    run(cli, "serve", "--bg", "--https=443", f"http://127.0.0.1:{service.PORT}")
    return phone


def turn_off() -> None:
    save_settings(data_dir() / ".env", {"SPENDMAX_PHONE_HOST": None, "SPENDMAX_PHONE_LOGIN": None})
    service.restart()  # refuses the phone from here on, whatever Tailscale does
    run(find_cli(), "serve", "--https=443", "off")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m spendmax.phone", description="Connect your phone through Tailscale.")
    parser.add_argument("--off", action="store_true", help="stop sharing with the phone")
    args = parser.parse_args(argv)
    try:
        if args.off:
            turn_off()
            print("Off: SpendMax is only on this Mac again.")
            return
        phone = set_up()
        if problem := check(phone):
            raise SetupProblem(problem)
    except SetupProblem as err:
        sys.exit(f"Not ready: {err}")
    print(f"Ready. On your iPhone, with Tailscale connected, open this in Safari:\n\n    https://{phone.host}\n\n"
          "Then tap Share, Add to Home Screen.")


if __name__ == "__main__":
    main()
