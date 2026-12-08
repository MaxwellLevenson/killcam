"""Read your competitive rank from the end-of-game summary screen.

After a competitive game Overwatch shows a summary: role, rank emblem ("MASTER 5"),
a rank-progress bar, the modifiers that applied (e.g. "UPHILL BATTLE"), and the
rating of each hero you played. The scanner finds that screen (detect.summary_score);
this module picks a clean frame of it, saves it as a screenshot and reads it:

- rank progress and this game's change come from the bar's pixels (exact, no OCR);
- tier, role, hero ratings and modifiers come from the OCR engine built into Windows
  (ocr.ps1), which is offline and free.

All coordinates are for the frame scaled to 1920x1080.
"""

from __future__ import annotations

import difflib
import json
import re
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from . import detect
from .video import grab_frames

TIERS = ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Master", "Grandmaster", "Champion"]
ROLES = ["Tank", "Damage", "Support", "Open Queue"]
# Words shown under the bar; matched as phrases because OCR returns them as one line.
MODIFIERS = ["Uphill Battle", "Expected", "Reversal", "Consolation", "Win Streak", "Loss Streak", "Calibration",
             "Wide Match", "Demotion Protection", "Volatile", "Victory", "Defeat", "Draw"]
OCR_SCRIPT = Path(__file__).parent / "ocr.ps1"

BAR = (482, 1440, 852, 866)     # rank-progress bar: x0, x1, y0, y1
TIER_BOX = (820, 1100, 690, 765)  # "MASTER 5" under the emblem
MOD_ROWS = (880, 930)           # modifiers line under the bar ("UPHILL BATTLE", "REVERSAL")


def ocr(image: np.ndarray) -> list[dict]:
    """Text lines in `image`: [{"text", "x", "y", "w", "h"}]. Empty list if OCR isn't available."""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "ocr.png"
        cv2.imwrite(str(p), image)
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(OCR_SCRIPT), str(p)],
                                 capture_output=True, text=True, timeout=30)
            return json.loads(res.stdout)["lines"] if res.returncode == 0 and res.stdout.strip() else []
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError):
            return []


def bar_progress(frame: np.ndarray) -> tuple[float | None, float]:
    """(progress 0..100 after this game, change in percentage points) from the bar's colours.

    White is progress you keep, green is what this game added, pink/red is what it took away.
    """
    x0, x1, y0, y1 = BAR
    row = frame[y0:y1, x0:x1]
    h, s, v = (c.mean(axis=0) for c in cv2.split(cv2.cvtColor(row, cv2.COLOR_BGR2HSV)))
    white = (v > 170) & (s < 45)
    green = (h > 40) & (h < 85) & (s > 110) & (v > 110)
    red = ((h < 12) | (h > 160)) & (s > 50) & (v > 120)
    kept = np.nonzero(white | green)[0]
    if not len(kept):
        return None, 0.0
    width = x1 - x0
    progress = 100.0 * (kept.max() + 1) / width
    change = 100.0 * (green.sum() - red.sum()) / width
    return round(progress, 1), round(change, 1)


def _tier(frame: np.ndarray) -> tuple[str | None, int | None]:
    """Tier and division from the big italic text under the emblem.

    The full-frame OCR garbles it, but a cropped, inverted, upscaled copy reads cleanly.
    """
    x0, x1, y0, y1 = TIER_BOX
    gray = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    g = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    _, bw = cv2.threshold(g, 170, 255, cv2.THRESH_BINARY_INV)
    bw = cv2.copyMakeBorder(bw, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)
    text = " ".join(l["text"] for l in ocr(bw)).upper()
    m = re.search(r"([A-Z0-9]{3,})\s*([1-5])\b", text.replace("TOP 500", "CHAMPION 1"))
    if not m:
        return None, None
    word = m.group(1).replace("0", "O").replace("1", "I")
    tier = next((t for t in TIERS if t.upper() == word), None)
    if tier is None:
        close = difflib.get_close_matches(word, [t.upper() for t in TIERS], n=1, cutoff=0.5)
        tier = close[0].title() if close else None
    return tier, int(m.group(2))


def read_rank(frame: np.ndarray) -> dict:
    """Everything readable on the summary screen. Missing items are None / empty."""
    frame = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)
    progress, change = bar_progress(frame)
    tier, division = _tier(frame)
    lines = ocr(frame)
    texts = [l["text"].strip() for l in lines]
    upper = [t.upper() for t in texts]
    # The role line has an icon in front ("+ SUPPORT"), so match the last word(s).
    role = next((r for r in ROLES for t in upper if re.fullmatch(rf"(?:\W+\s*)?{r.upper()}", t)), None)
    pct = next((int(m.group(1)) for t in upper if (m := re.search(r"HIGHER RANKED THAN (\d+)%", t))), None)
    mod_text = " ".join(l["text"].upper() for l in lines if MOD_ROWS[0] <= l["y"] <= MOD_ROWS[1] and 600 < l["x"] < 1400)
    mods = [m for m in MODIFIERS if m.upper() in mod_text]
    # Hero ratings, right column: "ZENYATTA SR" then "v 3583" then "A 62" (a gain) on the lines below.
    right = sorted((l for l in lines if l["x"] > 1550 and 500 < l["y"] < 900), key=lambda l: l["y"])
    heroes = []
    for i, l in enumerate(right):
        m = re.fullmatch(r"(.+?)\s+SR", l["text"].strip(), re.I)
        if not m:
            continue
        sr = gain = None
        for nxt in right[i + 1:i + 3]:
            digits = re.sub(r"[^0-9]", "", nxt["text"])
            if not digits or nxt["text"].strip().upper().endswith(" SR"):
                break
            if sr is None:
                sr = int(digits)
            else:
                gain = int(digits) * (-1 if nxt["text"].strip()[:1] in "vV" else 1)
        heroes.append({"hero": m.group(1).title(), "sr": sr, "change": gain})
    return {
        "tier": tier, "division": division, "role": role.title() if role else None,
        "progress": progress, "change": change, "percentile": pct,
        "modifiers": [m for m in mods if m], "heroes": heroes,
    }


def rank_value(r: dict) -> float | None:
    """One number for charts, in divisions: each division is 1.0, Bronze 5 at 0% is 0.0."""
    if not r.get("tier") or r.get("division") is None or r["tier"] not in TIERS:
        return None
    return TIERS.index(r["tier"]) * 5 + (5 - r["division"]) + (r.get("progress") or 0) / 100.0


def best_frame(video: Path, first: float, last: float) -> tuple[float, np.ndarray] | None:
    """The clearest frame of a summary screen shown from `first` to `last` seconds.

    The screen animates in (bar filling) and can fade out when you click Continue, so
    take the frame matching the screen best, preferring ones after the first 4 seconds.
    """
    times = list(np.arange(first, last + 0.01, 0.5))
    frames = grab_frames(video, times, max_width=1920)
    if not frames:
        return None
    settle = first + min(4.0, (last - first) / 2)
    scored = [(detect.summary_score(f), t, f) for t, f in frames]
    later = [x for x in scored if x[1] >= settle] or scored
    sc, t, f = max(later, key=lambda x: x[0])
    return (t, f) if sc >= detect.SUMMARY_THRESHOLD else None
