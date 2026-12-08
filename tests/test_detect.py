"""Builds a synthetic 'gameplay' video with a HUD health bar that empties for
two deaths, plus a black fade, a short HUD-less intro and a dark end screen.
Checks the detector finds exactly the two deaths.

Run: .venv\\Scripts\\python -m tests.test_detect
"""

from pathlib import Path
import tempfile

import cv2
import numpy as np

from vod_analyzer import detect

FPS, W, H, DUR = 30, 640, 360, 90
INTRO = (0.0, 3.0)                     # no HUD yet: too short to count
DEATHS = [(20.0, 30.0), (55.0, 63.0)]  # second one has a 1s flicker at 58s
FLICKER = (58.0, 58.5)
FADE = (40.0, 41.0)
END = (84.0, 90.0)                     # dark "replay ended" screen


def make_video(path: Path) -> None:
    rng = np.random.default_rng(0)
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
    hue = rng.integers(0, 180, (H // 20, W // 20), dtype=np.uint8)
    x0, y0, x1, y1 = detect.HP_BOX
    box = (int(x0 * W) - 2, int(y0 * H) - 2, int(x1 * W) + 30, int(y1 * H) + 2)
    for i in range(FPS * DUR):
        t = i / FPS
        hsv = np.stack([((hue.astype(np.int32) + i // 3) % 180).astype(np.uint8),
                        np.full_like(hue, 170), np.full_like(hue, 200)], -1)
        frame = cv2.resize(cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR), (W, H), interpolation=cv2.INTER_NEAREST)
        dead = any(a <= t < b for a, b in DEATHS) and not (FLICKER[0] <= t < FLICKER[1])
        no_hud = INTRO[0] <= t < INTRO[1]
        if dead:  # empty segments: dark translucent overlay, as in the real HUD
            roi = frame[box[1]:box[3], box[0]:box[2]]
            frame[box[1]:box[3], box[0]:box[2]] = (roi * 0.45).astype(np.uint8)
        elif not no_hud:
            cv2.rectangle(frame, box[:2], box[2:], (245, 245, 245), -1)  # filled health segments
        if FADE[0] <= t < FADE[1] or END[0] <= t < END[1]:
            frame = (frame * 0.05).astype(np.uint8)
        out.write(frame)
    out.release()


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "synthetic.mp4"
        make_video(path)
        tl = detect.scan(path)
        deaths, _ = detect.find_deaths(tl)
    got = [(round(d.t, 1), round(d.end, 1)) for d in deaths]
    print("detected:", got)
    assert len(deaths) == 2, got
    for d, (start, end) in zip(deaths, DEATHS):
        assert abs(d.t - start) <= 0.5 and abs(d.end - end) <= 1.0, (d, start, end)
    print("OK")


if __name__ == "__main__":
    main()
