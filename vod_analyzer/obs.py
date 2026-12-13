"""What OBS is doing, without any setup in OBS: whether it is open (its process), whether it
is recording and to which file (its log, which says "Recording Start"/"Recording Stop"), and
where and in which format it records (the active profile's settings).

It can also start OBS already recording (OBS's --startrecording switch, no setup needed), and
start/stop recordings through OBS's built-in WebSocket server once that is turned on
(`enable_control`, using the password OBS already stores in its own settings)."""

from __future__ import annotations

import configparser
import json
import base64
import hashlib
import itertools
import os
import secrets
import re
import subprocess
from pathlib import Path

from . import proc

OBS_DIR = Path(os.environ.get("APPDATA", "")) / "obs-studio"
LIVE_FORMATS = {"fragmented_mp4", "fragmented_mov", "mkv"}  # can be read while OBS writes them
FORMAT_NAMES = {"fragmented_mp4": "Fragmented MP4", "fragmented_mov": "Fragmented MOV", "mkv": "MKV",
                "mp4": "MP4", "mov": "MOV", "hybrid_mp4": "Hybrid MP4", "hybrid_mov": "Hybrid MOV",
                "flv": "FLV", "ts": "MPEG-TS", "m3u8": "HLS"}
_WRITING = re.compile(r"Writing .*?file '(.+?)'")


WS_CONFIG = OBS_DIR / "plugin_config" / "obs-websocket" / "config.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
GAME_EXE = "overwatch.exe"


class ObsError(Exception):
    """Something the user can act on, e.g. "OBS isn't running"."""


def processes() -> set[str]:
    """Lower-case names of running programs (one `tasklist` call, ~0.3s)."""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=5,
                             creationflags=NO_WINDOW).stdout.lower()
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {line.split(",", 1)[0].strip('"') for line in out.splitlines() if line}


def running(procs: set[str] | None = None) -> bool:
    """True if OBS (obs64.exe or obs32.exe) is running."""
    procs = processes() if procs is None else procs
    return "obs64.exe" in procs or "obs32.exe" in procs


def exe_path() -> Path | None:
    """obs64.exe from OBS's install (registry), or the default install folder."""
    roots = []
    try:
        import winreg
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\OBS Studio", 0, winreg.KEY_READ | view) as k:
                    roots.append(Path(winreg.QueryValueEx(k, "")[0]))
            except OSError:
                pass
    except ImportError:
        pass
    roots.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "obs-studio")
    for r in roots:
        exe = r / "bin" / "64bit" / "obs64.exe"
        if exe.is_file():
            return exe
    return None


def launch(record: bool = True) -> None:
    """Start OBS minimized to the tray, recording right away if `record`. OBS must be started
    from its own folder or it can't find its files."""
    exe = exe_path()
    if not exe:
        raise ObsError("OBS isn't installed (no obs64.exe found).")
    args = [str(exe), "--minimize-to-tray", "--disable-shutdown-check"]  # no "safe mode?" prompt after a crash
    if record:
        args.append("--startrecording")
    proc.launch(args, cwd=exe.parent, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True)


def control_config() -> dict | None:
    """OBS's WebSocket server settings (enabled, port, password), or None if OBS never made them."""
    try:
        return json.loads(WS_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def control_on() -> bool:
    c = control_config()
    return bool(c and c.get("server_enabled"))


def enable_control() -> None:
    """Turn on OBS's WebSocket server (needs OBS closed: OBS rewrites this file when it exits).
    Keeps the existing password, or makes one if there is none. The old file is kept as
    config.json.killcam-backup."""
    if running():
        raise ObsError("Close OBS first: it rewrites its settings when it exits. Or turn it on in OBS: "
                       "Tools → WebSocket Server Settings → Enable WebSocket server.")
    c = control_config() or {"server_port": 4455}
    if WS_CONFIG.exists() and not WS_CONFIG.with_name("config.json.killcam-backup").exists():
        WS_CONFIG.with_name("config.json.killcam-backup").write_bytes(WS_CONFIG.read_bytes())
    c["server_enabled"] = True
    c.setdefault("server_port", 4455)
    if c.get("auth_required", True) and not c.get("server_password"):
        c["auth_required"], c["server_password"] = True, secrets.token_urlsafe(12)
    c["first_load"] = False  # don't show OBS's "here is your password" dialog
    WS_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    WS_CONFIG.write_text(json.dumps(c, indent=4), encoding="utf-8")


class ObsRequestError(ObsError):
    def __init__(self, request: str, code: int, comment: str | None):
        super().__init__(f"OBS refused {request} (code {code}{': ' + comment if comment else ''}).")
        self.code = code


class _Obs:
    """Minimal client for OBS's WebSocket server (protocol v5, built into OBS 28+): connect,
    authenticate with the password from OBS's settings, send requests one at a time."""

    _ids = itertools.count(1)

    def __init__(self, port: int, password: str, timeout: float = 3.0):
        import websocket  # websocket-client

        try:
            self.ws = websocket.create_connection(f"ws://127.0.0.1:{port}", timeout=timeout,
                                                  subprotocols=["obswebsocket.json"])
        except Exception as e:
            raise ObsError(f"Couldn't connect to OBS ({type(e).__name__}). If OBS was already open when control was "
                           "turned on, restart OBS.") from e
        try:
            hello = self._recv(0)
            ident = {"rpcVersion": 1, "eventSubscriptions": 0}  # requests only, no events
            if auth := hello.get("authentication"):
                secret = base64.b64encode(hashlib.sha256((password + auth["salt"]).encode()).digest())
                ident["authentication"] = base64.b64encode(hashlib.sha256(secret + auth["challenge"].encode()).digest()).decode()
            self.ws.send(json.dumps({"op": 1, "d": ident}))
            self._recv(2)  # Identified
        except ObsError:
            self.close()
            raise
        except Exception as e:  # OBS closes the socket on a wrong password
            self.close()
            raise ObsError("OBS didn't accept Killcam's login. Its WebSocket password may have changed: "
                           "restart OBS, or turn OBS control off and on again.") from e

    def _recv(self, op: int) -> dict:
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("op") == op:
                return msg.get("d", {})

    def request(self, kind: str, data: dict | None = None) -> dict:
        """Send one request; OBS answers "not ready" (207) for a few seconds after it opens, so wait that out."""
        import time

        for attempt in range(10):
            try:
                return self._request(kind, data)
            except ObsRequestError as e:
                if e.code != 207 or attempt == 9:
                    raise
                time.sleep(0.5)
        raise AssertionError("unreachable")

    def _request(self, kind: str, data: dict | None = None) -> dict:
        rid = str(next(self._ids))
        self.ws.send(json.dumps({"op": 6, "d": {"requestType": kind, "requestId": rid, "requestData": data or {}}}))
        while True:
            d = self._recv(7)
            if d.get("requestId") == rid:
                break
        st = d.get("requestStatus", {})
        if not st.get("result"):
            raise ObsRequestError(kind, st.get("code", 0), st.get("comment"))
        return d.get("responseData") or {}

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


def _client() -> _Obs:
    c = control_config()
    if not (c and c.get("server_enabled")):
        raise ObsError("OBS control is off: click “Turn on OBS control” (with OBS closed).")
    return _Obs(int(c.get("server_port", 4455)), c.get("server_password", "") if c.get("auth_required", True) else "")


def start_recording() -> str:
    """Start recording: launch OBS recording if it is closed, otherwise ask it over WebSocket."""
    if not running():
        launch(record=True)
        return "Starting OBS and recording…"
    cl = _client()
    try:
        if cl.request("GetRecordStatus").get("outputActive"):
            return "OBS is already recording."
        cl.request("StartRecord")
    except ObsRequestError as e:
        if e.code == 500:  # OutputRunning: started meanwhile
            return "OBS is already recording."
        raise
    finally:
        cl.close()
    return "Recording started."


def stop_recording() -> str:
    if not running():
        return "OBS isn't running."
    cl = _client()
    try:
        if not cl.request("GetRecordStatus").get("outputActive"):
            return "OBS isn't recording."
        cl.request("StopRecord")
    except ObsRequestError as e:
        if e.code == 501:  # OutputNotRunning: already stopping/stopped
            return "OBS isn't recording."
        raise
    finally:
        cl.close()
    return "Recording stopped."


def _reg_value(path: str, name: str) -> str | None:
    """A string from HKLM (32- or 64-bit view) or HKCR, or None."""
    import winreg

    for root, views in ((winreg.HKEY_LOCAL_MACHINE, (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY)),
                        (winreg.HKEY_CURRENT_USER, (0,)), (winreg.HKEY_CLASSES_ROOT, (0,))):
        for view in views:
            try:
                with winreg.OpenKey(root, path, 0, winreg.KEY_READ | view) as k:
                    v = winreg.QueryValueEx(k, name)[0]
                    if isinstance(v, str) and v:
                        return v
            except OSError:
                pass
    return None


def _exe_in(value: str | None) -> Path | None:
    """The first ...exe path in a registry value like '"C:\\x\\a.exe" --uri="%1"' or 'C:\\x\\a.exe,0'."""
    m = re.search(r'"?([A-Za-z]:\\[^"]*?\.exe)', value or "", re.I)
    return Path(m.group(1)) if m and Path(m.group(1)).is_file() else None


def _install_dir(product: str) -> Path | None:
    """InstallLocation of a Blizzard product from its uninstall entry (works on any drive)."""
    loc = _reg_value(rf"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{product}", "InstallLocation")
    return Path(loc) if loc and Path(loc).is_dir() else None


def battlenet_exe() -> Path | None:
    """Battle.net.exe wherever it is installed: uninstall entry, battlenet:// handler, then default folders."""
    if (d := _install_dir("Battle.net")) and (exe := d / "Battle.net.exe").is_file():
        return exe
    for path, name in ((r"SOFTWARE\Blizzard Entertainment\Battle.net\Capabilities", "ApplicationIcon"),
                       (r"battlenet\shell\open\command", ""),
                       (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Battle.net", "DisplayIcon")):
        if (exe := _exe_in(_reg_value(path, name))) and exe.name.lower().startswith("battle.net"):
            return exe.with_name("Battle.net.exe") if exe.with_name("Battle.net.exe").is_file() else exe
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base and (exe := Path(base) / "Battle.net" / "Battle.net.exe").is_file():
            return exe
    return None


STEAM_APP = "2357570"  # Overwatch's Steam app id


def steam_exe() -> Path | None:
    """steam.exe, from the path Steam keeps in the registry."""
    for path, name in ((r"Software\Valve\Steam", "SteamExe"), (r"Software\Valve\Steam", "SteamPath"),
                       (r"SOFTWARE\Valve\Steam", "InstallPath")):
        v = _reg_value(path, name)
        if not v:
            continue
        p = Path(v)
        exe = p if p.suffix.lower() == ".exe" else p / "steam.exe"
        if exe.is_file():
            return exe
    return None


def _steam_overwatch_dir() -> Path | None:
    """Overwatch's folder if it's installed through Steam, in any Steam library."""
    if (d := _install_dir(f"Steam App {STEAM_APP}")):
        return d
    steam = steam_exe()
    if not steam:
        return None
    libs = [steam.parent]
    vdf = steam.parent / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        text = vdf.read_text(encoding="utf-8", errors="replace")
        libs += [Path(m.replace("\\\\", "\\")) for m in re.findall(r'"path"\s+"([^"]+)"', text)]
    for lib in libs:
        acf = lib / "steamapps" / f"appmanifest_{STEAM_APP}.acf"
        if acf.is_file():
            m = re.search(r'"installdir"\s+"([^"]+)"', acf.read_text(encoding="utf-8", errors="replace"))
            d = lib / "steamapps" / "common" / (m.group(1) if m else "Overwatch")
            if d.is_dir():
                return d
    return None


def overwatch_exe() -> Path | None:
    """Overwatch.exe wherever it is installed: Battle.net (uninstall entry, then the default
    folder), then Steam."""
    if (d := _install_dir("Overwatch")) and (exe := d / "_retail_" / "Overwatch.exe").is_file():
        return exe
    if exe := _exe_in(_reg_value(r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Overwatch", "DisplayIcon")):
        return exe
    exe = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Overwatch" / "_retail_" / "Overwatch.exe"
    if exe.is_file():
        return exe
    if d := _steam_overwatch_dir():
        for exe in (d / "_retail_" / "Overwatch.exe", d / "Overwatch.exe"):
            if exe.is_file():
                return exe
        return next(d.rglob("Overwatch.exe"), None)
    return None


def game_launcher() -> str | None:
    """Where Overwatch is launched from: "Battle.net", "Steam", or None if neither has it.
    Steam when Overwatch is installed there and not through Battle.net."""
    steam = _steam_overwatch_dir() is not None and steam_exe() is not None
    if steam and not _install_dir("Overwatch"):
        return "Steam"
    if battlenet_exe():
        return "Battle.net"
    return "Steam" if steam else None


def launch_game() -> str:
    """Launch Overwatch through Battle.net ("Pro" is Overwatch's Battle.net product code) or Steam."""
    flags = dict(creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)
    launcher = game_launcher()
    if launcher == "Battle.net":
        exe = battlenet_exe()
        proc.launch([str(exe), "--exec=launch Pro"], cwd=exe.parent, **flags)
    elif launcher == "Steam":
        exe = steam_exe()
        proc.launch([str(exe), "-applaunch", STEAM_APP], cwd=exe.parent, **flags)
    else:
        raise ObsError("Couldn't find Overwatch in Battle.net or Steam, so it can't be launched from here. "
                       "Start it yourself; Killcam still records and reviews it.")
    return f"Launching Overwatch through {launcher}…"


_log_cache: tuple[tuple, tuple[bool, str | None]] = ((), (False, None))


def recording_from_log() -> tuple[bool, str | None]:
    """(recording, file) from the newest OBS log: recording if its last "Recording Start" has no
    "Recording Stop" after it. Only meaningful while OBS is running."""
    global _log_cache
    logs = sorted((OBS_DIR / "logs").glob("*.txt"), key=lambda p: p.stat().st_mtime) if (OBS_DIR / "logs").is_dir() else []
    if not logs:
        return False, None
    st = logs[-1].stat()
    sig = (str(logs[-1]), st.st_size, st.st_mtime)
    if _log_cache[0] == sig:
        return _log_cache[1]
    rec, path = False, None
    for line in logs[-1].read_text(encoding="utf-8", errors="replace").splitlines():
        if "==== Recording Start" in line:
            rec, path = True, None
        elif "==== Recording Stop" in line:
            rec = False
        elif rec and path is None and (m := _WRITING.search(line)):
            path = m.group(1)
    if not rec:
        path = None
    _log_cache = (sig, (rec, path))
    return rec, path


def settings() -> dict | None:
    """Recording folder and format of the active OBS profile, or None if OBS isn't set up here."""
    prof = None
    for ini in ("user.ini", "global.ini"):  # OBS 31+ keeps the active profile in user.ini
        cp = configparser.RawConfigParser(strict=False)
        try:
            cp.read(OBS_DIR / ini, encoding="utf-8-sig")
        except (configparser.Error, UnicodeDecodeError):
            continue
        prof = cp.get("Basic", "ProfileDir", fallback=None)
        if prof:
            break
    if not prof:
        return None
    cp = configparser.RawConfigParser(strict=False)
    cp.optionxform = str
    try:
        cp.read(OBS_DIR / "basic" / "profiles" / prof / "basic.ini", encoding="utf-8-sig")
    except (configparser.Error, UnicodeDecodeError):
        return None
    if cp.get("Output", "Mode", fallback="Simple") == "Advanced":
        folder = cp.get("AdvOut", "RecFilePath", fallback=None)
        fmt = cp.get("AdvOut", "RecFormat2", fallback=cp.get("AdvOut", "RecFormat", fallback=None))
    else:
        folder = cp.get("SimpleOutput", "FilePath", fallback=None)
        fmt = cp.get("SimpleOutput", "RecFormat2", fallback=cp.get("SimpleOutput", "RecFormat", fallback=None))
    return {"profile": prof, "folder": folder.replace("\\\\", "\\") if folder else None, "format": fmt,
            "custom_names": bool(cp.get("Output", "FilenameFormatting", fallback="").strip()
                                 not in ("", "%CCYY-%MM-%DD %hh-%mm-%ss"))}


def status(videos_dir: Path, procs: set[str] | None = None) -> dict:
    """Everything the UI shows about OBS, plus problems that would stop Killcam seeing recordings."""
    procs = processes() if procs is None else procs
    s = {"running": running(procs), "recording": False, "file": None, "settings": settings(), "warnings": [],
         "installed": exe_path() is not None, "control": control_on(), "game": GAME_EXE in procs}
    if s["running"]:
        s["recording"], s["file"] = recording_from_log()
    cfg = s["settings"]
    if cfg and cfg["folder"]:
        folder = Path(cfg["folder"])
        try:
            top = folder.resolve() == videos_dir.resolve()
            sub = folder.resolve().parent == videos_dir.resolve()
        except OSError:
            top = sub = False
        if not top and not sub:
            s["warnings"].append(f"OBS records to {folder}, which Killcam doesn't watch "
                                 f"(it reads {videos_dir} and its folders). Start Killcam with --videos-dir \"{folder}\".")
        elif sub and cfg["custom_names"]:
            s["warnings"].append(f"OBS records to {folder} with custom file names: in a folder inside {videos_dir.name}, "
                                 "Killcam only picks up OBS's default names (2026-12-06 18-52-43.mp4).")
    if cfg and cfg["format"] and cfg["format"] not in LIVE_FORMATS:
        s["warnings"].append(f"OBS records {FORMAT_NAMES.get(cfg['format'], cfg['format'])}, which can't be read until "
                             "the recording stops, so deaths only show up afterwards. For live clips choose Fragmented MP4 "
                             "(Settings → Output → Recording Format).")
    return s
