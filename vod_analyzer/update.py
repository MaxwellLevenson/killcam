"""Newer Killcam releases: tells the page about them, and installs one on request.

Only the packaged Killcam.exe checks (from source you'd `git pull`). It asks GitHub for the
latest release every 5 minutes, in the background, and when the page's refresh button or
"Update now" is clicked (so it never installs a version that is no longer the newest); offline or any error just means no
notice. Set KILLCAM_NO_UPDATE_CHECK=1 to turn it off.

"Update now" downloads the release's KillcamSetup.exe, checks its size and SHA-256 against
what GitHub lists, starts it with a progress window only, and exits Killcam so its files can be
replaced. The installer starts Killcam again when it's done (packaging/killcam.iss, /RELAUNCH=1).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from . import __version__, proc

REPO = "MaxwellLevenson/killcam"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
INSTALLER = "KillcamSetup.exe"  # asset name packaging/release.ps1 uploads
EVERY = 5 * 60  # GitHub allows 60 requests an hour without a login

_lock = threading.Lock()
_checked = 0.0
# When newer than this build: {"version", "url": release page, "installer": {"url", "size", "sha256"} or None}
_latest: dict | None = None
# Progress of "Update now": {"state": "downloading" | "installing" | "error", "pct": 0..100, "message"}
status: dict | None = None


def _parse(v: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", v)[:3])


def enabled() -> bool:
    return getattr(sys, "frozen", False) and not os.environ.get("KILLCAM_NO_UPDATE_CHECK")


def _get(url: str, timeout: float):
    return urllib.request.urlopen(urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "User-Agent": f"Killcam/{__version__}"}), timeout=timeout)


def _check() -> bool:
    """Ask GitHub now. False if it couldn't be reached (what was known before is kept)."""
    global _latest
    try:
        with _get(LATEST_API, 10) as r:
            rel = json.loads(r.read())
        tag = str(rel.get("tag_name", ""))
        if _parse(tag) <= _parse(__version__):
            _latest = None
            return True
        asset = next((a for a in rel.get("assets", []) if a.get("name") == INSTALLER), None)
        digest = str((asset or {}).get("digest") or "")
        _latest = {
            "version": tag.lstrip("v"),
            "url": rel.get("html_url") or f"https://github.com/{REPO}/releases/latest",
            "installer": asset and {"url": asset["browser_download_url"], "size": int(asset.get("size") or 0),
                                    "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else None},
        }
        return True
    except Exception:  # offline, rate-limited, GitHub down: try again next time
        return False


def check_now() -> dict:
    """The page's refresh button: check right away and say what was found."""
    global _checked
    if not enabled():
        return {"ok": False, "message": "Only the packaged Killcam.exe checks for updates.", "update": None}
    if status and status["state"] != "error":
        return {"ok": False, "message": status["message"], "update": available()}
    with _lock:
        _checked = time.time()
    ok = _check()
    if not ok:
        msg = "Couldn't reach GitHub to check for updates. Try again in a few minutes."
    elif _latest:
        msg = f"Killcam {_latest['version']} is out."
    else:
        msg = f"You have the newest version, {__version__}."
    return {"ok": ok, "message": msg, "update": available()}


def available() -> dict | None:
    """The newer release, if any, plus the progress of an update. Starts a background check
    when the last one is old."""
    global _checked
    if not enabled():
        return None
    with _lock:
        if time.time() - _checked >= EVERY and not status:
            _checked = time.time()
            threading.Thread(target=_check, daemon=True).start()
    if not _latest:
        return None
    return {**{k: v for k, v in _latest.items() if k != "installer"},
            "can_install": bool(_latest.get("installer")), "status": status}


def install(before, exit_app, quiet: bool = False) -> str:
    """Download and start the installer in the background. `before()` is called just before it
    starts (finish work, save what the next Killcam needs) and returns a function that undoes that
    if it can't start; `exit_app()` is called once it runs. `quiet`: no progress window, so a
    running game keeps the focus. OBS and Overwatch aren't touched: only Killcam restarts.
    Returns a message for the page. Raises RuntimeError if there's nothing to install."""
    global status
    rel = _latest
    if not enabled() or not rel or not rel.get("installer"):
        raise RuntimeError("No update to install. Download the new version from the release page instead.")
    with _lock:
        if status and status["state"] in ("downloading", "installing"):
            return "The update is already on its way."
        status = {"state": "downloading", "pct": 0, "message": f"Downloading Killcam {rel['version']}…"}
    threading.Thread(target=_download_and_run, args=(rel, before, exit_app, quiet), daemon=True).start()
    return status["message"]


def _download_and_run(rel: dict, before, exit_app, quiet: bool) -> None:
    global status
    inst = rel["installer"]
    dest = Path(tempfile.gettempdir()) / "Killcam-update" / f"KillcamSetup-{rel['version']}.exe"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        h, got = hashlib.sha256(), 0
        tmp = dest.with_suffix(".part")
        with _get(inst["url"], 30) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if inst["size"]:
                    status = {**status, "pct": min(99, round(100 * got / inst["size"]))}
        if inst["size"] and got != inst["size"]:
            raise RuntimeError(f"download incomplete ({got} of {inst['size']} bytes)")
        if inst["sha256"] and h.hexdigest() != inst["sha256"]:
            raise RuntimeError("the download doesn't match the release's checksum")
        os.replace(tmp, dest)
        status = {"state": "installing", "pct": 100,
                  "message": f"Installing Killcam {rel['version']}… Killcam restarts by itself in a minute."}
        undo = before()
        try:
            proc.launch([str(dest), "/VERYSILENT" if quiet else "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"],
                        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)
        except OSError:
            undo()
            raise
        time.sleep(2)  # let the page see "installing" before this process goes away
        exit_app()
    except Exception as e:
        status = {"state": "error", "pct": 0, "message": f"Update failed: {e}. Try again, or download it from the release page."}
