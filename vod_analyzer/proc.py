"""Starting other programs (OBS, Battle.net, the installer) from the packaged Killcam.exe.

PyInstaller's launcher points Windows' DLL search at Killcam's _internal folder, and programs
started from Killcam inherit that: OBS then loads its runtime DLLs from Killcam's folder, and
so does whatever it starts (Battle.net starts Overwatch). Those files are then locked while
OBS runs, so Killcam can't be updated, and the installer would have to close OBS mid-recording.
`launch` starts a program with Windows' normal DLL search instead. From source it's plain Popen.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading

_lock = threading.Lock()


def _bundle() -> str | None:
    return getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) and os.name == "nt" else None


def clean_env() -> dict:
    """os.environ without Killcam's own folder on PATH."""
    env = dict(os.environ)
    if b := _bundle():
        keep = [p for p in env.get("PATH", "").split(os.pathsep)
                if p and not os.path.normcase(os.path.abspath(p)).startswith(os.path.normcase(os.path.abspath(b)))]
        env["PATH"] = os.pathsep.join(keep)
    return env


def launch(args: list[str], **kw) -> subprocess.Popen:
    """subprocess.Popen, but the program doesn't inherit Killcam's DLL folder."""
    b = _bundle()
    if not b:
        return subprocess.Popen(args, **kw)
    import ctypes

    k32 = ctypes.windll.kernel32
    with _lock:
        k32.SetDllDirectoryW(None)  # children copy this setting when they're created
        try:
            return subprocess.Popen(args, env=kw.pop("env", None) or clean_env(), **kw)
        finally:
            k32.SetDllDirectoryW(b)
