"""Entry point of the packaged Killcam.exe (see packaging/build.ps1).

Double-clicked (no arguments) it starts the UI and opens the browser. With arguments it is
the same command line as `python -m vod_analyzer` (e.g. `Killcam.exe clip match.mp4`).
The packaged app keeps its clips and caches in %LOCALAPPDATA%\\Killcam instead of the folder
it was started from, since a double-clicked exe's working folder is wherever the exe is.
"""

import os
import sys
import urllib.request
import webbrowser
from pathlib import Path

PORT = 8765


def _already_running() -> bool:
    """True if a Killcam UI already answers on the default port (e.g. a second double-click)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/build", timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def main() -> None:
    argv = sys.argv[1:]
    if getattr(sys, "frozen", False):
        data = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Killcam"
        data.mkdir(parents=True, exist_ok=True)
        os.chdir(data)  # clips\ and output\ go here
    if not argv:
        if _already_running():
            print("Killcam is already running: opening it in your browser.")
            webbrowser.open(f"http://127.0.0.1:{PORT}/")
            return
        argv = ["ui"]
    from vod_analyzer.cli import main as cli_main

    cli_main(argv)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # keep the console open so a double-click user can read the error
        import traceback

        traceback.print_exc()
        if getattr(sys, "frozen", False) and len(sys.argv) == 1:
            input(f"\nKillcam stopped: {e}\nPress Enter to close.")
        raise SystemExit(1)
