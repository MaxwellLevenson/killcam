"""Debug report for one clip ("Save debug info" in the player), for "the video flickers / is black /
stutters" reports from other PCs. It checks the frames of the clip and of the same stretch of the
OBS recording, which tells where a problem starts: OBS's capture, Killcam's clip, or the browser.

Plain text, made only when asked for, and never sent anywhere: the page saves it as a file.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from . import __version__, library, obs
from .video import fmt_time

# A "flash" is 1-3 frames that differ from both neighbours while those two match each other, over
# at least this share of the picture. Normal gameplay clips have 0 or 1 of them.
FLASH_AREA = 0.25
FLASHES_BAD = 3
BLACK = 8  # mean brightness (0-255) below which a frame counts as black

# Only these lines of OBS's log are copied: it also lists audio devices and other things we don't need.
_OBS_LINES = re.compile(
    r"CPU Name|Windows Version|\bOBS \d|Adapter \d|Driver Version|HAGS Status|base resolution|output resolution"
    r"|\bfps:|\bformat:|YUV mode|rate_control|keyint|\bcodec:|\bpreset:|\[game-capture|_capture\)|\[obs-nvenc|\[.*encoder: 'simple_video|\[.*encoder: 'advanced_video"
    r"|lagged frames|skipped frames|Recording St|device (?:removed|lost)", re.I)


def check_frames(path: Path, start: float = 0.0, length: float | None = None) -> dict:
    """Decode every frame of a stretch of video and count flashes and black frames."""
    cap = cv2.VideoCapture(str(path))
    small = []
    try:
        if not cap.isOpened():
            raise ValueError("could not be opened")
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        if start > 0:
            cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
        while length is None or len(small) < length * fps:
            ok, f = cap.read()
            if not ok:
                break
            small.append(cv2.cvtColor(cv2.resize(f, (64, 36), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY))
    finally:
        cap.release()
    if not small:
        raise ValueError("no frames could be read")
    a = np.array(small, dtype=np.int16)
    hit = np.zeros(len(a), dtype=bool)
    for w in (1, 2, 3):  # flash length in frames
        if len(a) < w + 2:
            break
        before, after = a[:-w - 1], a[w + 1:]
        odd = np.abs(before - after) < 15
        for k in range(1, w + 1):
            mid = a[k:len(a) - w - 1 + k]
            odd &= (np.abs(mid - before) > 40) & (np.abs(mid - after) > 40)
        for i in np.flatnonzero(odd.mean(axis=(1, 2)) >= FLASH_AREA):
            hit[i + 1:i + 1 + w] = True
    dark = a.mean(axis=(1, 2)) < BLACK
    starts = lambda m: np.flatnonzero(m & ~np.r_[False, m[:-1]])
    return {"fps": fps, "frames": len(a), "flashes": [round(float(i / fps), 2) for i in starts(hit)],
            "black": int(dark.sum()), "black_runs": len(starts(dark))}


def verdict(clip: dict | None, rec: dict | None) -> str:
    bad = lambda r: len(r["flashes"]) >= FLASHES_BAD
    if clip is None:
        return "The clip couldn't be checked."
    if rec is None:
        return ("The clip flashes; the recording wasn't checked, so this could be OBS's capture or Killcam's clip."
                if bad(clip) else "The clip's frames look steady, which points at playback (browser, GPU driver, display).")
    if bad(rec):
        return "The OBS recording itself flashes: look at OBS's capture (source, overlays, HDR), not Killcam."
    if bad(clip):
        return "The recording is steady but the clip flashes: look at how Killcam cut the clip."
    return ("Recording and clip both look steady, which points at playback (browser, GPU driver, display). "
            f"Flicker covering under {FLASH_AREA:.0%} of the picture isn't detected.")


def _check_text(r: dict | None, err: str) -> str:
    if r is None:
        return f"not checked: {err}"
    at = ", ".join(f"{t:.2f}s" for t in r["flashes"][:20]) + (" …" if len(r["flashes"]) > 20 else "")
    return (f"{r['frames']} frames at {r['fps']:.2f} fps · flashes: {len(r['flashes'])}{f' (at {at})' if at else ''} · "
            f"black frames: {r['black']} in {r['black_runs']} stretch(es)")


def _streams(path: Path) -> list[str]:
    """ffmpeg's description of a file: codec, pixel format, color space, size, frame rate."""
    import imageio_ffmpeg

    res = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                         encoding="utf-8", errors="replace", timeout=30, creationflags=obs.NO_WINDOW)
    return [s.strip() for s in res.stderr.splitlines() if re.match(r"\s*(Duration|Stream #)", s)]


def _obs_log(recording_id: str) -> list[str]:
    """The useful lines of the OBS log the recording was made under (logs are named by start time)."""
    logs = sorted((obs.OBS_DIR / "logs").glob("*.txt"), key=lambda p: p.name)
    if not logs:
        return ["no OBS logs found"]
    before = [p for p in logs if p.stem <= recording_id]
    p = before[-1] if before else logs[-1]
    out = [f"log {p.name}" + ("" if before else " (newest; the one from this recording is gone)")]
    seen: dict[str, int] = {}
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        if _OBS_LINES.search(line):
            body = line.split(": ", 1)[-1].strip()
            seen[body] = seen.get(body, 0) + 1  # hook retries repeat for as long as the game is closed
            if seen[body] <= 2:
                out.append(line.rstrip())
    return out if len(out) <= 150 else out[:100] + ["…"] + out[-50:]


def _redact(text: str) -> str:
    """Take the Windows user name out of paths."""
    home = str(Path.home())
    for h in (home, home.replace("\\", "/"), home.replace("\\", "\\\\")):
        text = re.sub(re.escape(h), "~", text, flags=re.I)
    return text


def report(opts: library.Options, game_id: str, index: int, page: dict, log: list[str]) -> str:
    """The report for one death. KeyError/StopIteration if there's no such death."""
    game = library.load(opts.clips_root)["games"][game_id]
    d = next(x for x in game["deaths"] if x["index"] == index)
    clip, video = opts.clips_root / d["clip"], Path(game["video"])
    length = d["clip_end"] - d["clip_start"]

    def attempt(fn, *args):
        try:
            return fn(*args), ""
        except Exception as e:  # a report with a gap beats no report
            return None, f"{type(e).__name__}: {e}"

    in_match = game.get("live") and game.get("in_match")
    with ThreadPoolExecutor(2) as pool:
        job = None if in_match or not video.is_file() else pool.submit(attempt, check_frames, video, d["clip_start"], length)
        c, c_err = attempt(check_frames, clip)
        r, r_err = job.result() if job else (None, "you're in a match" if in_match else "the recording was deleted or moved")

    out = [f"Killcam debug info · {datetime.now():%Y-%m-%d %H:%M}",
           f"Killcam {__version__} · {platform.platform()}", "",
           "== Result", verdict(c, r), "",
           f"== Clip {d['clip']} (death at {fmt_time(d['t'])})",
           "kind: " + ("cut while recording (draft)" if d.get("draft") else "final"),
           f"span: {d['clip_start']:.2f} to {d['clip_end']:.2f}s of the recording",
           _check_text(c, c_err), *(attempt(_streams, clip)[0] or ["no stream info"]), "",
           f"== Recording {video.name}, same stretch", _check_text(r, r_err)]
    if video.is_file():
        out += attempt(_streams, video)[0] or ["no stream info"]
    out += ["", "== Playback in the browser"]
    out += [f"{str(k)[:60]}: {json.dumps(v, ensure_ascii=False)[:600]}" for k, v in list(page.items())[:40]]
    lines, err = attempt(_obs_log, game_id)
    out += ["", "== OBS", f"settings: {attempt(obs.settings)[0]}", *(lines or [err])]
    out += ["", "== Killcam log", *(log[-30:] or ["empty"])]
    return _redact("\n".join(out)) + "\n"
