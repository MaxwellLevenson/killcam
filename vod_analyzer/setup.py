"""`Killcam.exe setup` / `python -m vod_analyzer setup`: one-time setup on a new PC.

Walks through everything Killcam needs, asks before each change and skips what is already
done (safe to run again): OBS installed, OBS recording Fragmented MP4 into a folder Killcam
watches, OBS control (WebSocket) on, a Game Capture source for Overwatch, and the desktop
"Play Overwatch (Killcam)" shortcut. OBS's own files are backed up before they are changed.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from . import obs, proc

GAME_WINDOW = "Overwatch:TankWindowClass:Overwatch.exe"  # OBS Game Capture target for Overwatch
CAPTURE_KINDS = {"game_capture", "monitor_capture", "window_capture"}


def ask(question: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        try:
            a = input(f"  {question} {hint} ").strip().lstrip("﻿").lower()
        except EOFError:  # no console input (piped/closed): take the default
            print()
            return default
        if not a:
            return default
        if a in ("y", "yes", "n", "no"):
            return a.startswith("y")


def step(n: int, title: str) -> None:
    print(f"\n{n}. {title}")


def ok(msg: str) -> None:
    print(f"   [ok] {msg}")


def note(msg: str) -> None:
    print(f"   [!] {msg}")


def close_obs(seconds: float = 20) -> bool:
    """Ask OBS to exit (like clicking X, so it saves its settings). A request sent while OBS is
    still starting can be lost, so it is repeated every 2 s."""
    end = time.time() + seconds
    while obs.running():
        if time.time() > end:
            return False
        subprocess.run(["taskkill", "/IM", "obs64.exe"], capture_output=True, creationflags=obs.NO_WINDOW)
        for _ in range(4):
            time.sleep(0.5)
            if not obs.running():
                break
    return True


def wait_obs_closed() -> bool:
    """OBS rewrites its settings when it exits, so it must be closed while they are changed."""
    if not obs.running():
        return True
    note("OBS is open. It has to be closed while its settings are changed.")
    if ask("Close OBS now?") and close_obs():
        return True
    input("   Close OBS yourself (if it asks about an active recording, stop it first), then press Enter... ")
    return not obs.running()


def set_ini(path: Path, section: str, values: dict[str, str]) -> None:
    """Set keys in one section of an OBS .ini, keeping everything else as it is (OBS writes
    key=value with a UTF-8 BOM; configparser would change that)."""
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    lines = raw.decode("utf-8-sig").splitlines()
    todo, out, cur, seen = dict(values), [], None, False
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if cur == section:  # leaving the section: add keys it didn't have
                out += [f"{k}={v}" for k, v in todo.items()]
                todo = {}
            cur = s[1:-1]
            seen |= cur == section
        elif cur == section and "=" in line and line.split("=", 1)[0] in todo:
            k = line.split("=", 1)[0]
            line = f"{k}={todo.pop(k)}"
        out.append(line)
    if todo:
        if not seen:
            out.append(f"[{section}]")
        out += [f"{k}={v}" for k, v in todo.items()]
    nl = "\r\n" if b"\r\n" in raw else "\n"
    text = nl.join(out) + nl
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))


def backup(path: Path) -> None:
    b = path.with_name(path.name + ".killcam-backup")
    if path.exists() and not b.exists():
        shutil.copy2(path, b)


def install_obs() -> bool:
    note("OBS Studio isn't installed. Killcam needs it to record your games.")
    if not shutil.which("winget"):
        note("Install it from https://obsproject.com, then run this setup again.")
        return False
    if not ask("Install OBS Studio now (with winget)?"):
        return False
    res = subprocess.run(["winget", "install", "-e", "--id", "OBSProject.OBSStudio",
                          "--accept-source-agreements", "--accept-package-agreements"])
    if res.returncode or not obs.exe_path():
        note("The install didn't finish. Install OBS from https://obsproject.com, then run this setup again.")
        return False
    ok("OBS Studio installed.")
    return True


def first_run_obs() -> bool:
    """A fresh OBS has no settings until it has been opened once (it shows a setup wizard)."""
    note("OBS hasn't been set up yet: it needs to be opened once.")
    input("   Press Enter to open OBS. Click through or cancel its setup wizard, then close OBS... ")
    exe = obs.exe_path()
    proc.launch([str(exe)], cwd=exe.parent)
    time.sleep(5)
    while obs.running():
        time.sleep(1)
    return obs.settings() is not None


def recording_settings(videos_dir: Path) -> None:
    cfg = obs.settings()
    prof = obs.OBS_DIR / "basic" / "profiles" / cfg["profile"] / "basic.ini"
    import configparser

    cp = configparser.RawConfigParser(strict=False)
    cp.optionxform = str
    cp.read(prof, encoding="utf-8-sig")
    advanced = cp.get("Output", "Mode", fallback="Simple") == "Advanced"
    if advanced and cp.get("AdvOut", "RecType", fallback="Standard") != "Standard":
        note("OBS records with a custom FFmpeg output; Killcam can't change that. In OBS: Settings → Output → "
             "Recording → Type: Standard, then run this setup again.")
        return
    section, path_key = ("AdvOut", "RecFilePath") if advanced else ("SimpleOutput", "FilePath")
    changes, folder = {}, Path(cfg["folder"]) if cfg["folder"] else None

    watched = folder is not None and (folder.resolve() == videos_dir.resolve() or folder.resolve().parent == videos_dir.resolve())
    if watched and folder.resolve() != videos_dir.resolve() and cfg["custom_names"]:
        watched = False  # in a subfolder Killcam only picks up OBS's default file names
    if watched:
        ok(f"OBS records to {folder}, which Killcam watches.")
    else:
        target = videos_dir / "OBS"
        note(f"OBS records to {folder or '(not set)'}, which Killcam doesn't watch.")
        if ask(f"Record to {target} instead?"):
            target.mkdir(parents=True, exist_ok=True)
            changes[path_key] = str(target).replace("\\", "/")

    if cfg["format"] in obs.LIVE_FORMATS:
        ok(f"OBS records {obs.FORMAT_NAMES.get(cfg['format'], cfg['format'])}, which Killcam can read while you play.")
    else:
        note(f"OBS records {obs.FORMAT_NAMES.get(cfg['format'], cfg['format'] or 'the default format')}: deaths would only "
             "show up after the recording stops.")
        if ask("Switch to Fragmented MP4 (same quality, readable while recording)?"):
            changes["RecFormat2"] = "fragmented_mp4"

    if changes:
        if not wait_obs_closed():
            note("OBS is still open, so its recording settings weren't changed.")
            return
        backup(prof)
        set_ini(prof, section, changes)
        ok(f"Recording settings saved (backup: {prof.name}.killcam-backup).")


def control() -> None:
    if obs.control_on():
        ok("OBS control is on.")
        return
    note("OBS control lets Killcam stop the recording when Overwatch closes. It turns on OBS's built-in "
         "WebSocket server (port 4455, password-protected; the password stays in OBS's own settings).")
    if not ask("Turn on OBS control?"):
        return
    if not wait_obs_closed():
        note("OBS is still open, so control wasn't turned on.")
        return
    obs.enable_control()
    ok("OBS control is on.")


def capture_source() -> None:
    """Add a Game Capture for Overwatch to the current scene if OBS captures nothing yet. Done
    through OBS itself (WebSocket), so its scene file stays valid."""
    if not obs.control_on():
        note("Skipped: needs OBS control. Add a Game Capture source for Overwatch in OBS yourself.")
        return
    opened = False
    if not obs.running():
        obs.launch(record=False)
        opened = True
    cl = None
    try:
        for _ in range(40):
            try:
                cl = obs._client()
                break
            except obs.ObsError:
                time.sleep(0.5)
        if cl is None:
            note("Couldn't reach OBS. Add a Game Capture source for Overwatch in OBS yourself.")
            return
        inputs = cl.request("GetInputList").get("inputs", [])
        have = [i["inputName"] for i in inputs if i.get("inputKind") in CAPTURE_KINDS]
        if have:
            ok(f"OBS already captures: {', '.join(have)}.")
            return
        cur = cl.request("GetCurrentProgramScene")
        scene = cur.get("sceneName") or cur.get("currentProgramSceneName")
        note(f"OBS's scene \"{scene}\" has nothing that captures the game.")
        if ask("Add a Game Capture source for Overwatch?"):
            try:
                cl.request("CreateInput", {"sceneName": scene, "inputName": "Overwatch Game Capture", "inputKind": "game_capture",
                                           "inputSettings": {"capture_mode": "window", "window": GAME_WINDOW},
                                           "sceneItemEnabled": True})
            except obs.ObsError as e:
                note(f"{e} Add a Game Capture source for Overwatch in OBS yourself.")
                return
            ok("Added \"Overwatch Game Capture\". It shows the game once Overwatch is running.")
    finally:
        if cl:
            cl.close()
        if opened:  # close it again; OBS saves the scene as it exits
            close_obs()


def shortcut() -> None:
    from .cli import cmd_shortcut

    name = "Play Overwatch (Killcam)"
    desktop = subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
                             capture_output=True, text=True).stdout.strip()
    lnk = Path(desktop) / f"{name}.lnk"
    if lnk.exists() and not ask("The desktop shortcut already exists. Recreate it (e.g. if Killcam moved)?", default=False):
        ok("Desktop shortcut is there.")
        return
    if not lnk.exists() and not ask(f"Put a \"{name}\" shortcut on the desktop?"):
        return
    try:
        cmd_shortcut(SimpleNamespace(name=name))
    except SystemExit as e:
        note(str(e))


def run(videos_dir: Path) -> None:
    try:
        sys.stdout.reconfigure(errors="replace")  # never crash on an odd console code page
    except Exception:
        pass
    print("Killcam setup: gets OBS ready to record Overwatch for Killcam. It asks before changing anything\n"
          "and can be run again any time.")
    if getattr(sys, "frozen", False) and "\\downloads\\" in sys.executable.lower():
        note("Killcam is running from Downloads. Move the Killcam folder somewhere permanent (e.g. C:\\Killcam) "
             "first if you want to: the desktop shortcut points to where it is now.")

    step(1, "Overwatch")
    launcher = obs.game_launcher()
    ok(f"Overwatch found ({launcher}).") if launcher else note(
        "Couldn't find Overwatch in Battle.net or Steam: the Play shortcut needs one of them to launch it.")

    step(2, "OBS Studio")
    if obs.exe_path():
        ok("OBS Studio is installed.")
    elif not install_obs():
        print("\nSetup stopped: OBS is needed for the rest.")
        return
    if obs.settings() is None and not first_run_obs():
        print("\nSetup stopped: OBS has no settings yet. Open OBS once, then run this setup again.")
        return

    step(3, "Recording settings")
    recording_settings(videos_dir)

    step(4, "OBS control")
    control()

    step(5, "Game capture")
    capture_source()

    step(6, "Desktop shortcut")
    shortcut()

    print("\nDone. Double-click \"Play Overwatch (Killcam)\" on the desktop to start OBS recording, Killcam and\n"
          "Overwatch together; the recording stops when you quit Overwatch. Your deaths are at\n"
          "http://127.0.0.1:8765 (or double-click Killcam.exe).\n"
          "Optional, for AI tags (map, hero, killer): install Ollama from https://ollama.com and run\n"
          "    ollama pull qwen2.5vl:3b")
