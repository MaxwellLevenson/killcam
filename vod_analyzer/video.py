"""Thin OpenCV helpers for reading recorded gameplay files."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np


@dataclass
class VideoInfo:
    path: Path
    fps: float
    frame_count: int
    width: int
    height: int

    @property
    def duration(self) -> float:
        return self.frame_count / self.fps if self.fps else 0.0


def _open(path: Path) -> cv2.VideoCapture:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f"Could not open video: {path}")
    return cap


def probe(path: Path) -> VideoInfo:
    cap = _open(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        return VideoInfo(
            path=path,
            fps=fps,
            frame_count=int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0),
            width=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            height=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
        )
    finally:
        cap.release()


def iter_samples(path: Path, hz: float, start: float = 0.0) -> Iterator[tuple[float, np.ndarray]]:
    """Yield (seconds, BGR frame) roughly `hz` times per second of video, from `start` on.

    Frames in between are grabbed but not decoded into images, which keeps a
    full sequential pass much faster than seeking. Samples land on the same
    frames whatever `start` is, so a resumed scan lines up with an earlier one.
    """
    cap = _open(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        step = max(1, round(fps / hz))
        idx = 0
        if start > 0:
            idx = -(-round(start * fps) // step) * step  # first sample frame at or after `start`
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        while True:
            if idx % step == 0:
                ok, frame = cap.read()
                if not ok:
                    break
                yield idx / fps, frame
            elif not cap.grab():
                break
            idx += 1
    finally:
        cap.release()


def grab_frames(path: Path, times: list[float], max_width: int = 1280) -> list[tuple[float, np.ndarray]]:
    """Return frames at the given timestamps (seconds), downscaled to max_width."""
    cap = _open(path)
    out: list[tuple[float, np.ndarray]] = []
    try:
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000.0)
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            if w > max_width:
                frame = cv2.resize(frame, (max_width, round(h * max_width / w)), interpolation=cv2.INTER_AREA)
            out.append((t, frame))
    finally:
        cap.release()
    return out


def cut_clip(path: Path, start: float, end: float, out: Path, fast: bool = False,
             preview: bool = False) -> float:
    """Write [start, end] seconds of `path` to `out` as H.264/AAC, keeping audio.

    By default re-encodes so the clip starts on the exact frame (OBS keyframes can
    be seconds apart); that takes a few seconds per clip. `fast` copies the streams
    instead (a fraction of a second): the clip then starts at the keyframe at or
    before `start`, so it can run up to one keyframe interval longer, but it still
    ends at `end`.

    `preview` re-encodes small and quick instead (720p, at below-normal priority) for clips cut
    during a match: OBS's own stream is heavy for the browser to decode while the game and OBS
    share the GPU, and stutters. It starts on the exact frame, like the default.

    Writes to a temporary file and swaps it in, so a clip being replaced is never
    seen half-written. Returns where the clip really starts in the source (seconds).
    """
    import subprocess

    import imageio_ffmpeg

    start = max(0.0, start)
    tmp = out.with_name(out.stem + ".part.mp4")
    if fast:
        # -copyts keeps source timestamps so -to is an absolute end, not "duration from the keyframe".
        # -use_editlist 0: with -copyts the muxer writes a video edit list that shows a fraction of
        # a second from far into the track, so browsers (which honor edit lists) play black video.
        cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-copyts",
               "-ss", f"{start:.3f}", "-i", str(path), "-to", f"{end:.3f}",
               "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
               "-avoid_negative_ts", "make_zero", "-use_editlist", "0",
               "-movflags", "+faststart", str(tmp)]
    else:
        video = (["-vf", "scale=-2:720", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-threads", "4"]
                 if preview else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"])
        cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
               "-ss", f"{start:.3f}", "-i", str(path), "-t", f"{end - start:.3f}",
               "-map", "0:v:0", "-map", "0:a?", *video, "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp)]
    flags = 0
    if preview and os.name == "nt":  # keep the game ahead of it
        flags = subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
    res = subprocess.run(cmd, capture_output=True, text=True, creationflags=flags)
    if res.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed for {out.name}: {res.stderr.strip()[-500:]}")
    actual_start = max(0.0, end - probe(tmp).duration) if fast else start
    import time

    for attempt in range(20):  # Windows refuses while the browser has the old clip open for a moment
        try:
            os.replace(tmp, out)
            break
        except PermissionError:
            if attempt == 19:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.1)
    return actual_start


def fmt_time(t: float) -> str:
    t = max(0.0, t)
    m, s = divmod(int(t), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
