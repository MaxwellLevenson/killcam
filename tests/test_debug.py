"""Checks the debug report's flicker check: a steady moving video has no flashes, the same video
with a few one-frame black flashes has exactly those, and the verdict names the right culprit.

Run: .venv\\Scripts\\python -m tests.test_debug
"""

from pathlib import Path
import tempfile

import cv2
import numpy as np

from vod_analyzer import debug

FPS, W, H, N = 30, 640, 360, 150
FLASHES = (30, 60, 61, 100, 130)  # 60-61 is one two-frame flash


def make_video(path: Path, flashes=()) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    for i in range(N):
        f = np.full((H, W, 3), 130, np.uint8)
        cv2.circle(f, (40 + i * 3, 180), 30, (40, 200, 240), -1)
        out.write(np.zeros_like(f) if i in flashes else f)
    out.release()


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "steady.mp4", Path(tmp) / "flicker.mp4"
        make_video(a)
        make_video(b, FLASHES)
        steady, flicker = debug.check_frames(a), debug.check_frames(b)
    print(steady, flicker, sep="\n")
    assert steady["flashes"] == [] and steady["black"] == 0
    assert flicker["flashes"] == [1.0, 2.0, 3.33, 4.33] and flicker["black"] == 5
    assert "OBS recording itself" in debug.verdict(flicker, flicker)
    assert "how Killcam cut" in debug.verdict(flicker, steady)
    assert "points at playback" in debug.verdict(steady, steady)
    print("OK")


if __name__ == "__main__":
    main()
