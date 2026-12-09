"""Death detection from the health bar.

While you are alive, the first segment of the health bar (bottom left of the
HUD) is solid: white for health, cyan for shields, orange for armour. Health
drains from the right, so that first segment stays filled even at low health.
When you die it turns empty and translucent until you respawn.

So we sample the video a few times a second, measure how much of that segment
is solidly filled, and call any long enough empty stretch a death. Near-black
frames (fades, "REPLAY ENDED") are ignored.

The box position assumes a 16:9 recording with the default HUD scale. If you
changed the HUD scale, pass --hp-box (see README) and check timeline.png.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .video import iter_samples

# First two health segments, as fractions of the frame (x0, y0, x1, y1).
# Measured on a 1920x1080 OBS recording with the default HUD scale.
HP_BOX = (0.091, 0.852, 0.110, 0.870)


@dataclass
class Timeline:
    hz: float
    t: np.ndarray
    filled: np.ndarray      # fraction of the health box that is solidly lit (0..1)
    brightness: np.ndarray  # mean brightness of the whole frame (0..255)
    # End-of-match screens, scored at every sample (their own time axis, res_t): the
    # VICTORY!/DEFEAT banner (res_v, res_d) and the competitive summary with your rank (res_s).
    # Empty for scans made before these existed; library.backfill fills them in.
    res_t: np.ndarray = field(default_factory=lambda: np.array([]))
    res_v: np.ndarray = field(default_factory=lambda: np.array([]))
    res_d: np.ndarray = field(default_factory=lambda: np.array([]))
    res_s: np.ndarray = field(default_factory=lambda: np.array([]))


@dataclass
class DetectParams:
    threshold: float = 0.15  # box counts as empty below this filled fraction
    min_dead: float = 5.0    # seconds the bar must stay empty (respawns take ~10s)
    merge_gap: float = 3.0   # empty stretches closer than this are one death
    dark_val: float = 40.0   # frames darker than this are fades/end screens
    max_dark_bridge: float = 12.0  # dark frames between empty stretches (Tab scoreboard while
                                   # dead) don't count toward merge_gap, up to this many seconds


@dataclass
class Death:
    index: int
    t: float    # first sample with an empty health bar
    end: float  # last sample with an empty health bar


def frame_stats(frame: np.ndarray, box: tuple[float, float, float, float] = HP_BOX) -> tuple[float, float]:
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = box
    region = frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)]
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    s, v = hsv[..., 1], hsv[..., 2]
    white = (v > 215) & (s < 50)       # health
    colored = (v > 190) & (s > 110)    # shields (cyan), armour (orange)
    filled = float((white | colored).mean())
    small = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
    brightness = float(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).mean())
    return filled, brightness


BANNER_TEMPLATE = Path(__file__).parent / "assets" / "death_banner.png"
BANNER_THRESHOLD = 0.75  # real banners score ~0.95+, menus/scoreboards stay below ~0.6


def _banner_score(frame: np.ndarray, tpl: np.ndarray) -> float:
    """How strongly the 'YOU WERE ELIMINATED BY' / 'YOU HAVE DIED' banner shows.

    The banner (warning triangle + "YOU") sits just below the crosshair. We match
    a template cropped from a 1280x720 frame against that area of the frame
    scaled to the same size, so it works at any 16:9 resolution.
    """
    small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
    region = cv2.cvtColor(small[475:560, 320:960], cv2.COLOR_BGR2GRAY)
    return float(cv2.minMaxLoc(cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED))[1])


def confirm_deaths(path: Path, deaths: list[Death], tl: Timeline, p: DetectParams | None = None,
                   threshold: float = BANNER_THRESHOLD, max_lookback: float = 15.0,
                   after: float = 3.0, step: float = 0.5) -> tuple[list[Death], list[Death]]:
    """Keep only deaths where the death banner appears, and date them by it.

    An empty health bar also happens on hero select, the scoreboard and end-of-match
    screens; the banner only shows when you actually die.

    The detected start can be late: dark frames (e.g. holding Tab for the
    scoreboard while dead) don't count as empty, so a run may begin several
    seconds after the death. So we search from the last sample where the health
    bar was visibly alive (capped at `max_lookback`) to `after` seconds past the
    detected start. Kept deaths are renumbered and their `t` is the first frame
    showing the banner, i.e. the moment of death to within ~0.1s.
    """
    p = p or DetectParams()
    tpl = cv2.imread(str(BANNER_TEMPLATE), cv2.IMREAD_GRAYSCALE)
    if tpl is None:
        raise FileNotFoundError(BANNER_TEMPLATE)
    # "Alive" needs ~1s of filled bar in a row; single samples flicker during death cams.
    alive = (tl.filled >= p.threshold) & (tl.brightness > p.dark_val)
    n = max(1, round(tl.hz))
    steady = np.convolve(alive.astype(int), np.ones(n + 1, int), "full")[: len(alive)] == n + 1
    alive_t = tl.t[steady]
    cap = cv2.VideoCapture(str(path))

    def shows_banner(t: float) -> bool:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, t) * 1000.0)
        ok, frame = cap.read()
        return ok and _banner_score(frame, tpl) >= threshold

    kept, rejected = [], []
    try:
        for d in deaths:
            before = alive_t[alive_t < d.t]
            start = max(d.t - max_lookback, (float(before[-1]) if len(before) else 0.0) - 1.0, 0.0)
            hit = next((float(t) for t in np.arange(start, d.t + after + 1e-9, step) if shows_banner(float(t))), None)
            if hit is None:
                rejected.append(d)
                continue
            # Refine: the banner appears at the moment of death.
            for t in np.arange(max(0.0, hit - step) + 0.1, hit, 0.1):
                if shows_banner(float(t)):
                    hit = float(t)
                    break
            kept.append(Death(len(kept) + 1, hit, d.end))
    finally:
        cap.release()
    return kept, rejected


RESULT_TEMPLATES = {k: Path(__file__).parent / "assets" / f"result_{k}.png" for k in ("victory", "defeat")}
RESULT_THRESHOLD = 0.6  # real banners score ~0.98+, gameplay stays below ~0.25


def _result_masks(frame: np.ndarray) -> dict[str, np.ndarray]:
    """Colour masks of the end-of-match banner area: yellow "VICTORY!", red "DEFEAT".

    Matching the text colour rather than the image ignores whatever scenery is behind it.
    Coordinates are for the frame scaled to 1280x720, so any 16:9 resolution works.
    """
    small = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)[220:390, 440:880]
    h, s, v = cv2.split(cv2.cvtColor(small, cv2.COLOR_BGR2HSV))
    yellow = (h >= 18) & (h <= 35) & (s > 120) & (v > 150)
    red = ((h <= 6) | (h >= 170)) & (s > 150) & (v > 150)
    return {"victory": yellow.astype(np.uint8) * 255, "defeat": red.astype(np.uint8) * 255}


SUMMARY_TEMPLATE = Path(__file__).parent / "assets" / "summary_tab.png"
SUMMARY_THRESHOLD = 0.7  # the summary screen's highlighted COMPETITIVE tab scores ~0.9; other screens < 0.6
_TPLS: dict[str, np.ndarray] = {}


def result_scores(frame: np.ndarray) -> tuple[float, float, float]:
    """(victory, defeat, summary) match scores for one frame, 0..1.

    summary: the competitive end-of-game screen (rank, rank progress), recognised by its
    highlighted COMPETITIVE tab at the top left. Only competitive games show it.
    """
    if not _TPLS:
        _TPLS.update({k: cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for k, p in RESULT_TEMPLATES.items()})
        _TPLS["summary"] = cv2.imread(str(SUMMARY_TEMPLATE), cv2.IMREAD_GRAYSCALE)
    m = _result_masks(frame)
    v, d = (float(cv2.minMaxLoc(cv2.matchTemplate(m[k], _TPLS[k], cv2.TM_CCOEFF_NORMED))[1]) for k in ("victory", "defeat"))
    return v, d, summary_score(frame)


def summary_score(frame: np.ndarray) -> float:
    if not _TPLS:
        result_scores(frame)
    h, w = frame.shape[:2]
    corner = frame[: int(h * 70 / 720), : int(w * 140 / 1280)]
    g = cv2.cvtColor(cv2.resize(corner, (140, 70), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return float(cv2.minMaxLoc(cv2.matchTemplate(g, _TPLS["summary"], cv2.TM_CCOEFF_NORMED))[1])


def summaries_from(res_t: np.ndarray, res_s: np.ndarray, gap: float = 3.0) -> list[tuple[float, float]]:
    """(first, last) seconds of each stretch showing the competitive summary screen."""
    out: list[list[float]] = []
    for t, sc in zip(res_t, res_s):
        if sc < SUMMARY_THRESHOLD:
            continue
        if out and float(t) - out[-1][1] <= gap:
            out[-1][1] = float(t)
        else:
            out.append([float(t), float(t)])
    return [(a, b) for a, b in out]


def results_from(res_t: np.ndarray, res_v: np.ndarray, res_d: np.ndarray, gap: float = 60.0) -> list[dict]:
    """Group frames showing a banner into results: [{"t": first frame, "result": ...}], oldest first."""
    out: list[dict] = []
    for t, v, d in zip(res_t, res_v, res_d):
        best = max(v, d)
        if best < RESULT_THRESHOLD:
            continue
        kind = "victory" if v >= d else "defeat"
        if out and float(t) - out[-1]["last"] <= gap:
            out[-1]["last"] = float(t)
            continue
        out.append({"t": float(t), "result": kind, "last": float(t)})
    return [{"t": r["t"], "result": r["result"]} for r in out]


def scan_results(path: Path, start: float = 0.0, end: float = float("inf"), hz: float = 2.0,
                 stop: Callable[[], bool] | None = None) -> tuple[np.ndarray, ...]:
    """End-of-match screen scores only (res_t, res_v, res_d, res_s), for recordings scanned
    before they were part of `scan`. `stop()` returning True ends it early."""
    ts, vs, ds, ss = [], [], [], []
    for t, frame in iter_samples(path, hz, start):
        if t >= end or (stop and len(ts) % 20 == 0 and stop()):
            break
        v, d, sm = result_scores(frame)
        ts.append(t); vs.append(v); ds.append(d); ss.append(sm)
    return np.array(ts), np.array(vs), np.array(ds), np.array(ss)


def find_result(path: Path, start: float, end: float, step: float = 1.0) -> tuple[str, float] | None:
    """Look for the VICTORY! / DEFEAT banner between `start` and `end` seconds.

    Returns ("victory" | "defeat", time) for the first frame showing it, or None.
    Reads sequentially (one decoded frame per `step`), which is cheaper than seeking.
    """
    tpls = {k: cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for k, p in RESULT_TEMPLATES.items()}
    for t, frame in iter_samples(path, 1.0 / step, max(0.0, start)):
        if t > end:
            break
        for k, m in _result_masks(frame).items():
            if float(cv2.minMaxLoc(cv2.matchTemplate(m, tpls[k], cv2.TM_CCOEFF_NORMED))[1]) >= RESULT_THRESHOLD:
                return k, float(t)
    return None


def scan(path: Path, hz: float = 2.0, box: tuple[float, float, float, float] = HP_BOX,
         progress: Callable[[float], None] | None = None, start: float = 0.0,
         stop: Callable[[], bool] | None = None) -> Timeline:
    """Sample the health bar from `start` seconds to the end of the file, and score the
    end-of-match screens (VICTORY!/DEFEAT, competitive summary) at the same samples.
    `stop()` is checked every 10 s of video; returning True ends the scan early."""
    ts, fills, brights = [], [], []
    rvs, rds, rss = [], [], []
    for t, frame in iter_samples(path, hz, start):
        f, b = frame_stats(frame, box)
        ts.append(t)
        fills.append(f)
        brights.append(b)
        v, d, sm = result_scores(frame)
        rvs.append(v); rds.append(d); rss.append(sm)
        if progress and len(ts) % int(hz * 30) == 0:
            progress(t)
        if stop and len(ts) % int(hz * 10) == 0 and stop():
            break
    t_arr = np.array(ts)
    return Timeline(hz, t_arr, np.array(fills), np.array(brights), t_arr.copy(), np.array(rvs), np.array(rds), np.array(rss))


def find_deaths(tl: Timeline, p: DetectParams | None = None) -> tuple[list[Death], np.ndarray]:
    """Return (deaths, empty_mask).

    Dark frames say nothing about the health bar, so they neither count as empty nor split a
    run: holding Tab while dead darkens the screen for seconds, and a quick respawn would
    otherwise break into pieces too short to count. Only the lit frames between two empty
    stretches count toward `merge_gap` (and at most `max_dark_bridge` seconds of dark).
    """
    p = p or DetectParams()
    dark = tl.brightness <= p.dark_val
    empty = (tl.filled < p.threshold) & ~dark
    step = 1.0 / tl.hz
    dark_before = np.concatenate([[0], np.cumsum(dark)])  # dark samples before index i

    runs: list[list[float]] = []
    last = -1
    for i in np.flatnonzero(empty):
        t = float(tl.t[i])
        if runs:
            n_dark = int(dark_before[i] - dark_before[last + 1])
            lit_gap = t - runs[-1][1] - n_dark * step
            if lit_gap <= p.merge_gap and n_dark * step <= p.max_dark_bridge:
                runs[-1][1] = t
                last = i
                continue
        runs.append([t, t])
        last = i
    runs = [r for r in runs if r[1] - r[0] + step >= p.min_dead]
    return [Death(i + 1, s, e) for i, (s, e) in enumerate(runs)], empty


def write_timeline(tl: Timeline, empty: np.ndarray, deaths: list[Death], p: DetectParams, out_dir: Path) -> None:
    """Write timeline.csv and timeline.png for calibrating thresholds."""
    with open(out_dir / "timeline.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["t", "health_filled", "brightness", "empty"])
        for t, fill, b, e in zip(tl.t, tl.filled, tl.brightness, empty):
            w.writerow([f"{t:.2f}", f"{fill:.3f}", f"{b:.1f}", int(e)])

    if len(tl.t) < 2:
        return
    W, H, pad = 1800, 360, 30
    img = np.full((H, W, 3), 255, np.uint8)
    dur = float(tl.t[-1]) or 1.0

    def xy(t, y):
        return int(pad + (W - 2 * pad) * t / dur), int(H - pad - (H - 2 * pad) * y)

    for d in deaths:
        x0, _ = xy(d.t, 0)
        x1, _ = xy(d.end, 0)
        cv2.rectangle(img, (x0, pad), (max(x1, x0 + 2), H - pad), (200, 200, 255), -1)
        cv2.putText(img, str(d.index), (x0 + 2, pad + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 180), 1)
    pts = np.array([xy(t, min(y, 1.0)) for t, y in zip(tl.t, tl.filled)], np.int32)
    cv2.polylines(img, [pts], False, (90, 90, 90), 1, cv2.LINE_AA)
    _, ty = xy(0, p.threshold)
    cv2.line(img, (pad, ty), (W - pad, ty), (0, 0, 220), 1)
    for m in range(0, int(dur) + 1, 60):
        x, _ = xy(m, 0)
        cv2.line(img, (x, H - pad), (x, H - pad + 5), (0, 0, 0), 1)
        cv2.putText(img, f"{m // 60}m", (x - 8, H - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 1)
    cv2.putText(img, "grey: health bar filled   red: empty threshold   shaded: detected deaths",
                (pad, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    cv2.imwrite(str(out_dir / "timeline.png"), img)
