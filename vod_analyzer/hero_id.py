"""Recognise the hero you're playing from the ability icons at the bottom right of the HUD.

Each hero's ability icons are fixed images in a fixed place, so a death whose hero is
already known (from a single-hero rank screen, or your own edit in the player) becomes a
reference: its icon strip is saved to output/hero_refs/<hero>/. Another death is matched
against every reference; a close match names the hero. No AI, about 10 ms a death, and
it gets better as more of your heroes are known.

Frames come from 2 seconds before the death (the HUD is still up). Coordinates are for
the frame scaled to 1280x720.
"""

from __future__ import annotations

import re
from pathlib import Path

import cv2
import numpy as np

from .video import grab_frames

REFS = Path("output") / "hero_refs"
ICONS = (1005, 1115, 600, 665)   # x0, x1, y0, y1: the ability icons (not the ammo count)
SLACK = 12                       # search this many px around it (HUD scale, small offsets)
MATCH = 0.88                     # best of LEADS: the same hero scores 0.97+, another hero at most ~0.77
MAX_REFS = 12                    # per hero
LEAD = 2.0                       # seconds before the death, for references
LEADS = (1.5, 2.5, 3.5, 4.5)     # frames tried per death: effects often cover the HUD in one of them


def _small(frame: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)


def icons(frame: np.ndarray) -> np.ndarray:
    x0, x1, y0, y1 = ICONS
    return _small(frame)[y0:y1, x0:x1]


def _area(frame: np.ndarray) -> np.ndarray:
    x0, x1, y0, y1 = ICONS
    return _small(frame)[y0 - SLACK:y1 + SLACK, x0 - SLACK:x1 + SLACK]


def _safe(name: str) -> str:
    return re.sub(r"[^\w.-]+", "_", name)


def load_refs() -> dict[str, list[np.ndarray]]:
    refs: dict[str, list[np.ndarray]] = {}
    if REFS.exists():
        for d in REFS.iterdir():
            hero = (d / "hero.txt").read_text(encoding="utf-8").strip() if (d / "hero.txt").exists() else d.name
            refs[hero] = [cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for p in sorted(d.glob("*.png"))]
    return refs


def add_ref(hero: str, video: Path, t: float) -> bool:
    """Save the icon strip of a death whose hero is known. False if there are enough already."""
    d = REFS / _safe(hero)
    key = f"{_safe(video.stem)}_{t:.1f}.png"
    if (d / key).exists() or len(list(d.glob("*.png"))) >= MAX_REFS:
        return False
    got = grab_frames(video, [max(0.0, t - LEAD)], max_width=1280)
    if not got:
        return False
    d.mkdir(parents=True, exist_ok=True)
    (d / "hero.txt").write_text(hero, encoding="utf-8")
    cv2.imwrite(str(d / key), icons(got[0][1]))
    return True


def refs_signature(refs: dict[str, list[np.ndarray]]) -> str:
    """Changes whenever a reference is added, so deaths get matched again."""
    return ",".join(f"{h}:{len(v)}" for h, v in sorted(refs.items()))


def areas(video: Path, t: float, cache_dir: Path) -> list[np.ndarray]:
    """The HUD icon area of the frames before a death, cached as one small PNG strip."""
    p = cache_dir / f"{t:.2f}.png"
    h = ICONS[3] - ICONS[2] + 2 * SLACK
    if p.exists():
        strip = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if strip is not None:
            return [strip[i:i + h] for i in range(0, strip.shape[0], h)]
    got = grab_frames(video, [max(0.0, t - x) for x in LEADS], max_width=1280)
    out = [_area(f) for _, f in got]
    if out:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(p), np.vstack(out))
    return out


def identify(area_list: list[np.ndarray], refs: dict[str, list[np.ndarray]],
             allowed: list[str] | None = None) -> tuple[str, float] | None:
    """(hero, score) of the reference best matching any of the areas, or None if nothing
    matches well. `allowed` limits it to those heroes (e.g. the ones the rank screen lists)."""
    best: tuple[str, float] | None = None
    for area in area_list:
        for hero, imgs in refs.items():
            if allowed and hero not in allowed:
                continue
            for ref in imgs:
                if ref is None or ref.shape[0] > area.shape[0] or ref.shape[1] > area.shape[1]:
                    continue
                sc = float(cv2.minMaxLoc(cv2.matchTemplate(area, ref, cv2.TM_CCOEFF_NORMED))[1])
                if best is None or sc > best[1]:
                    best = (hero, sc)
    return best if best and best[1] >= MATCH else None


