"""Killcam, the local web UI for the death library: `python -m vod_analyzer ui`.

Serves ui.html, the clips (with HTTP Range support so the player can seek),
the library JSON, hand edits, and a "rescan" that picks up new recordings.
Binds to 127.0.0.1 only.
"""

from __future__ import annotations

import json
import mimetypes
import re
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import library

UI_FILE = Path(__file__).parent / "ui.html"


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
        self.log: list[str] = []
        self._lock = threading.Lock()

    def start(self, live_only: bool = False) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running, self.live_only = True, live_only
            if not live_only:
                self.log = []
        threading.Thread(target=self._run, args=(live_only,), daemon=True).start()
        return True

    def _append(self, line: str) -> None:
        self.log.append(line)
        del self.log[:-200]

    def _run(self, live_only: bool):
        try:
            data = library.build(self.opts, log=self._append, live_only=live_only)
            self.live = any(g.get("live") for g in data["games"].values())
        except Exception as e:
            self._append(f"Build failed: {e}")
        finally:
            self.running = False


def make_handler(opts: library.Options, build: _Build):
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
                data["ai_available"] = data["tagger"] is not None
                self._json(data)
            elif path == "/api/build":
                # "ui" lets the open page reload itself when ui.html is edited; "lib" lets it fetch
                # the library only when library.json changed, instead of every second.
                lib = library.manifest_path(opts.clips_root)
                self._json({"running": build.running and not build.live_only, "log": build.log[-200:],
                            "ui": UI_FILE.stat().st_mtime_ns, "lib": lib.stat().st_mtime_ns if lib.exists() else 0})
            elif path.startswith("/clips/"):
                self._file(path[len("/clips/"):])
            else:
                self.send_error(404)

        def do_POST(self):
            path = unquote(urlparse(self.path).path)
            if path == "/api/build":
                self._json({"started": build.start()})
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


LIVE_TICK = 1.0  # seconds between passes over a recording OBS is still writing


def _auto_rescan(build: _Build, every: float) -> None:
    """A full scan every `every` seconds, and while OBS is recording, a live-only pass
    every second. A tick is skipped while a scan is still running."""
    last_full = time.time()
    while True:
        time.sleep(LIVE_TICK)
        if time.time() - last_full >= every:
            if build.start():
                last_full = time.time()
        elif build.live:
            build.start(live_only=True)


def _backfill(opts: library.Options, build: _Build) -> None:
    """Out of game only (nothing recording, no scan running): look through older recordings
    for match results and rank screens they were scanned without. One recording at a time;
    it stops as soon as OBS starts recording."""
    stop = lambda: library.recording_now(opts)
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
          rescan_every: float = 30.0) -> None:
    build = _Build(opts)
    if build_first:
        build.start()  # runs in the background; the page shows progress
    if rescan_every > 0:
        threading.Thread(target=_auto_rescan, args=(build, rescan_every), daemon=True).start()
    threading.Thread(target=_backfill, args=(opts, build), daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(opts, build))
    url = f"http://127.0.0.1:{port}/"
    print(f"Killcam: {url}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
