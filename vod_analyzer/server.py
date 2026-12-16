"""Killcam, the local web UI for the death library: `python -m vod_analyzer ui`.

Serves ui.html, the clips (with HTTP Range support so the player can seek),
the library JSON, hand edits, and a "rescan" that picks up new recordings.
Binds to 127.0.0.1 only.
"""

from __future__ import annotations

import json
import os
import mimetypes
import re
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import __version__, debug, library, obs, update

UI_FILE = Path(__file__).parent / "ui.html"
REPO_DIR = Path(__file__).resolve().parent.parent  # when run from source


def whoami() -> dict:
    """Which Killcam this is: the installed app or a copy run from source, and where."""
    frozen = getattr(sys, "frozen", False)
    return {"version": __version__, "pid": os.getpid(), "app": "installed" if frozen else "source",
            "path": sys.executable if frozen else str(REPO_DIR), "cwd": os.getcwd()}


def running_instance(port: int) -> str | None:
    """Describe the Killcam already answering on this port, or None if nothing answers."""
    base = f"http://127.0.0.1:{port}/api/"
    for endpoint in ("whoami", "build"):  # older builds only have /api/build
        try:
            with urllib.request.urlopen(base + endpoint, timeout=2) as r:
                info = json.loads(r.read())
            break
        except (OSError, ValueError):
            continue
    else:
        return None
    version = info.get("version", "?")
    if info.get("app") == "installed":
        return (f"the installed Killcam {version} ({info.get('path')}, process {info.get('pid')}). "
                "Close its console window, or end Killcam.exe in Task Manager")
    if info.get("app") == "source":
        return (f"Killcam {version} run from source in {info.get('cwd')} (process {info.get('pid')}). "
                "Press Ctrl+C in the terminal running it")
    return (f"Killcam {version}, probably the installed app. "
            "Close its console window, or end Killcam.exe or python.exe in Task Manager")


class _Server(ThreadingHTTPServer):
    # HTTPServer sets SO_REUSEADDR, and on Windows that lets a second server bind a port that is
    # in use without an error, while the first one keeps answering. Claim the port exclusively.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()



class _Build:
    """Runs library.build in a background thread and keeps its log for the UI.

    A full build looks at every recording. A live-only build (every second while
    OBS is recording) looks only at the recording being written; it doesn't clear
    the log, so the page can still show the clip it just cut.
    """

    def __init__(self, opts: library.Options):
        self.opts = opts
        self.running = False
        self.live_only = False
        self.live = False  # last build saw a recording OBS is still writing
        self.more = False  # last full build stopped a long scan part-way: carry on soon
        self.log: list[str] = []
        self.notes: list[tuple[float, str]] = []  # (when, message) from note()
        self._lock = threading.Lock()
        self.closing = False  # an update is about to replace Killcam: start nothing new

    def wind_down(self, timeout: float = 30.0) -> None:
        """Start no more scans, and let the running one finish (e.g. the clip it's cutting)."""
        self.closing = True
        end = time.time() + timeout
        while self.running and time.time() < end:
            time.sleep(0.2)

    def start(self, live_only: bool = False) -> bool:
        with self._lock:
            if self.running or self.closing:
                return False
            self.running, self.live_only = True, live_only
            if not live_only and not self.more:  # a scan carrying on keeps its log
                # OBS/game messages stay a while: a scan starting right after one would hide it
                self.log = [m for t, m in self.notes if time.time() - t < NOTE_KEEP]
        threading.Thread(target=self._run, args=(live_only,), daemon=True).start()
        return True

    def _append(self, line: str) -> None:
        self.log.append(line)
        del self.log[:-200]

    def _run(self, live_only: bool):
        try:
            data = library.build(self.opts, log=self._append, live_only=live_only)
            self.live = any(g.get("live") for g in data["games"].values())
            if not live_only:
                self.more = bool(data.get("more"))
        except Exception as e:
            self._append(f"Build failed: {e}")
        finally:
            self.running = False


class _Env:
    """Recordings found and what OBS is doing, refreshed every couple of seconds in the
    background (checking OBS's process takes ~0.3s, too slow for each page poll)."""

    EVERY = 2.0
    GAME_GONE_CHECKS = 2  # Overwatch gone for this many checks in a row (~4s) ends the session

    def __init__(self, opts: library.Options, log: Callable[[str], None] = print):
        self.opts = opts
        self.log = log
        self.data: dict = {}
        # Auto-stop: set when Killcam starts a recording (Play or the Record button). Once
        # Overwatch has been running and then closes, the recording is stopped.
        self.auto_stop = False
        self.saw_game = False
        self._gone = 0
        self._take_over()
        self.refresh()
        threading.Thread(target=self._loop, daemon=True).start()

    def refresh(self) -> None:
        vd = self.opts.videos_dir
        try:
            recs = library.recordings(vd)
        except OSError:
            recs = []
        folders = sorted({str(p.parent) for p in recs} | {str(vd)})
        try:
            o = obs.status(vd)
        except Exception as e:  # never let a status check take the page down
            o = {"running": False, "recording": False, "file": None, "settings": None, "game": False,
                 "installed": False, "control": False, "warnings": [f"OBS check failed: {e}"]}
        o["auto_stop"] = self.auto_stop
        self.data = {"videos_dir": str(vd), "folders": folders, "recordings": [p.name for p in recs], "obs": o}
        self._watch_game(o)

    def _watch_game(self, o: dict) -> None:
        if not self.auto_stop:
            return
        if o["game"]:
            self.saw_game, self._gone = True, 0
        elif self.saw_game:
            self._gone += 1
            if self._gone >= self.GAME_GONE_CHECKS:
                self.auto_stop = self.saw_game = False
                try:
                    self.log("Overwatch closed: " + obs.stop_recording())
                except obs.ObsError as e:
                    self.log(f"Overwatch closed, but the recording couldn't be stopped: {e}")

    # An update restarts Killcam while OBS and Overwatch keep running. The old Killcam leaves a note
    # that it was going to stop the recording, and the new one takes that over.
    HANDOVER_MAX_AGE = 3600.0

    @property
    def _handover(self) -> Path:
        return self.opts.clips_root / "handover.json"

    def hand_over(self) -> None:
        if self.auto_stop:
            self._handover.write_text(json.dumps({"at": time.time(), "saw_game": self.saw_game}), encoding="utf-8")

    def cancel_hand_over(self) -> None:
        self._handover.unlink(missing_ok=True)

    def _take_over(self) -> None:
        try:
            h = json.loads(self._handover.read_text(encoding="utf-8"))
            self.cancel_hand_over()
            if time.time() - h["at"] < self.HANDOVER_MAX_AGE:
                self.auto_stop, self.saw_game = True, bool(h["saw_game"])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def arm(self) -> None:
        """Stop the recording Killcam just started once Overwatch closes."""
        self.auto_stop, self.saw_game, self._gone = True, False, 0

    def _loop(self) -> None:
        while True:
            time.sleep(self.EVERY)
            self.refresh()


def play(env: "_Env", launch_game: bool = True) -> list[str]:
    """Start the OBS recording (launching OBS if it's closed), launch Overwatch, and stop the
    recording once Overwatch closes."""
    msgs = [obs.start_recording()]
    env.arm()
    if launch_game:
        msgs.append("Overwatch is already running." if "overwatch.exe" in obs.processes() else obs.launch_game())
    return msgs


def make_handler(opts: library.Options, build: _Build, env: "_Env"):
    clips_root = opts.clips_root.resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep the console quiet
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = unquote(urlparse(self.path).path)
            if path in ("/", "/index.html"):
                body = UI_FILE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/library":
                data = library.load(opts.clips_root)
                data["tagger"] = library.tagger_backend()
                data["ai_available"] = data["tagger"] is not None and not data.get("tagging_paused")
                self._json(data)
            elif path == "/api/recordings":  # settings: recordings and whether each can be deleted
                self._json(library.recordings_info(opts))
            elif path == "/api/whoami":  # lets a second Killcam say what holds the port
                self._json(whoami())
            elif path == "/api/build":
                # "ui" lets the open page reload itself when ui.html is edited; "lib" lets it fetch
                # the library only when library.json changed, instead of every second.
                lib = library.manifest_path(opts.clips_root)
                self._json({"running": build.running and not build.live_only, "log": build.log[-200:],
                            "ui": UI_FILE.stat().st_mtime_ns, "lib": lib.stat().st_mtime_ns if lib.exists() else 0,
                            "env": env.data, "version": __version__, "update": update.available()})
            elif path.startswith("/clips/"):
                self._file(path[len("/clips/"):])
            else:
                self.send_error(404)

        def do_POST(self):
            path = unquote(urlparse(self.path).path)
            if path == "/api/build":
                self._json({"started": build.start()})
                return
            if path.startswith("/api/obs/") or path == "/api/play":
                # Record / Stop / Play buttons and the one-time "Turn on OBS control".
                try:
                    if path == "/api/play":
                        msg = " ".join(play(env))
                    elif path == "/api/obs/start":
                        msg = obs.start_recording()
                        env.arm()
                    elif path == "/api/obs/stop":
                        env.auto_stop = False
                        msg = obs.stop_recording()
                    elif path == "/api/obs/enable-control":
                        obs.enable_control()
                        msg = "OBS control is on. It takes effect the next time OBS starts."
                    else:
                        self.send_error(404)
                        return
                    env.log(msg)
                    self._json({"ok": True, "message": msg})
                except obs.ObsError as e:
                    self._json({"ok": False, "message": str(e)})
                except Exception as e:
                    self._json({"ok": False, "message": f"{type(e).__name__}: {e}"})
                env.refresh()
                return
            if path == "/api/recordings/delete":  # settings: delete recordings, keep their clips
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    ids = [str(i) for i in json.loads(self.rfile.read(length) or b"{}").get("ids", [])]
                except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, TypeError):
                    self.send_error(400)
                    return
                res = library.delete_recordings(opts, ids)
                if res["deleted"]:
                    env.log(f"Deleted {len(res['deleted'])} recording{'s' if len(res['deleted']) != 1 else ''}, "
                            f"freed {res['freed'] / 1e9:.1f} GB. Their clips are kept.")
                self._json(res)
                return
            if path == "/api/update/check":  # refresh button: ask GitHub right away
                games = library.load(opts.clips_root)["games"].values()
                o = env.data.get("obs") or {}
                self._json({**update.check_now(), "recording": bool(o.get("recording")),
                            "in_match": bool(o.get("game")) and any(g.get("live") and g.get("in_match") for g in games)})
                return
            if path == "/api/update":  # "Update now": download the new installer, run it, exit
                def before():
                    build.wind_down()
                    env.hand_over()

                    def undo():
                        build.closing = False
                        env.cancel_hand_over()
                    return undo

                try:
                    msg = update.install(before, lambda: os._exit(0), quiet=bool((env.data.get("obs") or {}).get("game")))
                    env.log(msg)
                    self._json({"ok": True, "message": msg})
                except RuntimeError as e:
                    self._json({"ok": False, "message": str(e)})
                return
            if path == "/api/tagging":  # the page's AI tagging switch: {"paused": true|false}
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    paused = bool(json.loads(self.rfile.read(length) or b"{}").get("paused"))
                except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
                    self.send_error(400)
                    return
                library.set_tagging_paused(opts.clips_root, paused)
                env.log("AI tagging paused." if paused else "AI tagging resumed.")
                self._json({"ok": True, "paused": paused})
                return
            if m := re.fullmatch(r"/api/debug/(.+)/(\d+)", path):  # "Save debug info" in the player
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    page = json.loads(self.rfile.read(length) or b"{}")
                    self._json({"text": debug.report(opts, m.group(1), int(m.group(2)), page, build.log)})
                except (KeyError, StopIteration):
                    self.send_error(404)
                except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
                    self.send_error(400)
                return
            m = re.fullmatch(r"/api/death/(.+)/(\d+)", path)
            if not m:
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                fields = json.loads(self.rfile.read(length) or b"{}")
                self._json(library.set_override(opts.clips_root, m.group(1), int(m.group(2)), fields))
            except (KeyError, StopIteration):
                self.send_error(404)
            except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
                self.send_error(400)

        def _file(self, rel: str):
            f = (clips_root / rel).resolve()
            if clips_root not in f.parents or not f.is_file():
                self.send_error(404)
                return
            size = f.stat().st_size
            start, end = 0, size - 1
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else end
                else:  # suffix range: last N bytes
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            if f.suffix.lower() == ".jpg":
                # Thumbnails and rank screenshots are written once and never change under the same
                # name, so redraws reuse them instead of re-downloading every card's image.
                self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            try:
                with open(f, "rb") as fh:
                    fh.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = fh.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass  # browser cancelled the request while seeking

    return Handler


NOTE_KEEP = 600.0  # seconds an OBS/game message stays at the top of a new scan's log
LIVE_TICK = 1.0  # seconds between passes over a recording OBS is still writing


def _auto_rescan(build: _Build, every: float) -> None:
    """A full scan every `every` seconds, and while OBS is recording, a live-only pass
    every second. A tick is skipped while a scan is still running. A long scan works in
    slices (library.SCAN_SLICE): the next slice starts right away, after a live pass if
    OBS is recording, so live clips and the in-match check stay current."""
    last_full = time.time()
    live_next = False
    while True:
        time.sleep(LIVE_TICK)
        due = build.more or time.time() - last_full >= every
        if due and not (build.live and live_next):
            if build.start():
                last_full, live_next = time.time(), True
        elif build.live:
            if build.start(live_only=True):
                live_next = False


def _backfill(opts: library.Options, build: _Build, stop: Callable[[], bool]) -> None:
    """Out of a match only (no scan running): look through older recordings for match results
    and rank screens they were scanned without. One recording at a time; it stops as soon as
    you're in a match."""
    while True:
        time.sleep(10)
        if build.running or stop():
            continue
        try:
            library.backfill(opts, build._append, stop)
        except Exception as e:
            build._append(f"Results/rank catch-up failed: {e}")
            time.sleep(300)


def serve(opts: library.Options, port: int = 8765, build_first: bool = True, open_browser: bool = True,
          rescan_every: float = 30.0, start_play: bool = False) -> None:
    url = f"http://127.0.0.1:{port}/"
    other = running_instance(port)
    if other:
        sys.exit(f"Killcam didn't start: {url} is already served by {other}, then start this one again.\n"
                 f"(Or run this one on another port: --port {port + 1})")
    build = _Build(opts)

    def note(msg: str) -> None:  # OBS/game messages: on the page and in the console
        print(msg)
        build._append(msg)
        build.notes = [*build.notes[-9:], (time.time(), msg)]

    env = _Env(opts, note)
    lib_seen: list = [None, {}]  # library.json mtime, its games

    def in_game() -> bool:
        """Overwatch is running and you're in a match: then older recordings wait. Known from the
        recording OBS is writing (your HUD seen in the last 45 s, no VICTORY!/DEFEAT since); if
        Overwatch isn't being recorded, menus and matches can't be told apart, so it counts as in a match."""
        if not (env.data.get("obs") or {}).get("game"):
            return False
        try:
            m = library.manifest_path(opts.clips_root).stat().st_mtime_ns
        except OSError:
            return True
        if lib_seen[0] != m:
            lib_seen[:] = [m, library.load(opts.clips_root)["games"]]
        live = [g for g in lib_seen[1].values() if g.get("live")]
        return not live or any(g.get("in_match") for g in live)

    opts.in_game = in_game
    try:  # bind before starting any work, so a taken port fails cleanly
        srv = _Server(("127.0.0.1", port), make_handler(opts, build, env))
    except OSError as e:
        sys.exit(f"Killcam didn't start: port {port} is in use by another program ({e.strerror or e}).\n"
                 f"Close that program, or run Killcam on another port: --port {port + 1}")
    if build_first:
        build.start()  # runs in the background; the page shows progress
    if rescan_every > 0:
        threading.Thread(target=_auto_rescan, args=(build, rescan_every), daemon=True).start()
    threading.Thread(target=_backfill, args=(opts, build, in_game), daemon=True).start()
    print(f"Killcam {__version__}: {url}  (Ctrl+C to stop)")
    if start_play:
        try:
            for msg in play(env):
                note(msg)
        except obs.ObsError as e:
            note(f"Couldn't start the session: {e}")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
