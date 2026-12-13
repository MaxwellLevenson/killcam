"""Death library: every death in every recording, clipped and tagged.

`build()` walks the OBS folder, and for each recording (= one game):
  1. detects deaths (cached health-bar scan + death-banner confirmation),
  2. cuts a clip from `before` seconds before each death up to the death, plus a poster image,
  3. if an Anthropic API key is available, asks Claude once per game to tag
     the map, and for each death the hero you were playing and who killed you.

Everything is recorded in clips/library.json, so re-running only processes new
or changed recordings. Hand edits made in the UI live in each death's
"override" field and survive rebuilds.
"""

from __future__ import annotations

import json
import re
import os
import shutil
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from . import detect
from .video import cut_clip, fmt_time, grab_frames

VIDEO_EXTS = {".mp4", ".mkv", ".mov"}
LIBRARY_VERSION = 1
SETTLE_SECONDS = 20  # a file written to this recently is still being recorded
TAG_BATCH = 20  # deaths per Claude call (2 frames each)
TAG_PER_PASS = {"local": 3, "claude": 20}  # deaths tagged per pass, so a backlog never holds up live passes long

Log = Callable[[str], None]

_OBS_NAME = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2}")  # OBS's default file name


def recordings(videos_dir: Path) -> list[Path]:
    """Recordings in the videos folder, oldest first. Any video directly in it, plus videos with
    OBS's default "YYYY-MM-DD HH-MM-SS" name one folder down (e.g. Videos/OBS), so other apps'
    folders there (Apple TV, Captures) aren't treated as Overwatch."""
    found = {}
    for p in videos_dir.iterdir():
        if p.is_dir():
            for q in p.iterdir():
                if q.suffix.lower() in VIDEO_EXTS and _OBS_NAME.fullmatch(q.stem) and q.is_file():
                    found.setdefault(q.stem, q)
    for p in videos_dir.iterdir():
        if p.suffix.lower() in VIDEO_EXTS and p.is_file():
            found[p.stem] = p  # top level wins if the same name is in both
    return sorted(found.values(), key=lambda p: p.stem)


@dataclass
class Options:
    videos_dir: Path
    clips_root: Path = Path("clips")
    before: float = 15.0
    after: float = 6.0  # kill cam: seconds after the death
    annotate: bool = True
    hz: float = 2.0
    params: detect.DetectParams = field(default_factory=detect.DetectParams)
    # Returns True while you're playing a match: older recordings then wait (the UI server sets it).
    in_game: Callable[[], bool] | None = None


class Paused(Exception):
    """A scan of a finished recording stopped part-way (its progress is saved) and carries on later."""


_backend_cache: tuple[float, str | None] = (0.0, None)


def tagger_backend() -> str | None:
    """Which tagger to use: "local" (Ollama running with the model pulled), else "claude"
    (an Anthropic API key is set), else None (tagging off; everything else still works).
    Checked at most every 10 seconds (the page asks on every refresh)."""
    global _backend_cache
    if time.time() - _backend_cache[0] < 10:
        return _backend_cache[1]
    b = _tagger_backend()
    _backend_cache = (time.time(), b)
    return b


def _tagger_backend() -> str | None:
    from . import tagger_local

    if tagger_local.available():
        return "local"
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "claude"
    return None


def ai_available() -> bool:
    return tagger_backend() is not None


# Set while AI tagging is paused from the page: a tag run in progress stops before its next death.
_tag_stop = threading.Event()


def set_tagging_paused(clips_root: Path, paused: bool) -> None:
    """Pause or resume AI tagging (the page's "AI tagging" switch). Kept in library.json."""
    with _lock:
        data = load(clips_root)
        if paused:
            data["tagging_paused"] = True
        else:
            data.pop("tagging_paused", None)
        save(clips_root, data)
    if paused:
        _tag_stop.set()
        from . import tagger_local
        tagger_local.unload()  # free the GPU now, not 20s after the last request
    else:
        _tag_stop.clear()


def manifest_path(clips_root: Path) -> Path:
    return clips_root / "library.json"


_lock = threading.Lock()  # guards library.json between the builder and UI edits


def load(clips_root: Path) -> dict:
    p = manifest_path(clips_root)
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
        if data.get("version") == LIBRARY_VERSION:
            return data
    return {"version": LIBRARY_VERSION, "games": {}}


def save(clips_root: Path, data: dict) -> None:
    p = manifest_path(clips_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _swap(tmp, p)


def _swap(tmp: Path, dest: Path) -> None:
    """Move tmp over dest. Windows refuses while something (the page, an antivirus scanning the
    new file) has either open for a moment: retry for up to 10 seconds."""
    for attempt in range(100):
        try:
            tmp.replace(dest)
            return
        except PermissionError:
            if attempt == 99:
                raise
            time.sleep(0.1)


def set_override(clips_root: Path, game_id: str, index: int, fields: dict) -> dict:
    """Store hand corrections for one death (hero, map, killed_by, note) and its mistake tags."""
    allowed = {"hero", "map", "killed_by", "note"}
    with _lock:
        data = load(clips_root)
        death = next(d for d in data["games"][game_id]["deaths"] if d["index"] == index)
        ov = death.setdefault("override", {})
        for k, v in fields.items():
            if k == "tags":  # list of mistake tags, e.g. ["Out of position"]
                tags = [str(t).strip() for t in (v or []) if str(t).strip()]
                if tags:
                    ov["tags"] = sorted(set(tags))
                else:
                    ov.pop("tags", None)
            elif k in allowed:
                v = (v or "").strip()
                if v:
                    ov[k] = v
                else:
                    ov.pop(k, None)
        save(clips_root, data)
        video = Path(data["games"][game_id]["video"])
    if ov.get("hero"):
        # Your correction teaches the HUD matcher this hero (picked up on the next pass).
        from . import hero_id
        try:
            hero_id.add_ref(ov["hero"], video, death["t"])
        except Exception:
            pass
    return death


def _recorded_at(video: Path) -> str:
    # OBS default filename: "2026-12-01 21-29-48"
    try:
        return datetime.strptime(video.stem, "%Y-%m-%d %H-%M-%S").isoformat()
    except ValueError:
        return datetime.fromtimestamp(video.stat().st_mtime).isoformat(timespec="seconds")


def _clip_name(index: int, t: float) -> str:
    m, s = divmod(int(t), 60)
    return f"death_{index:02d}_at_{m}m{s:02d}s"


LIVE_OVERLAP = 1.0  # seconds re-scanned at the end of a live recording (its last fragment may be partial)
LIVE_MIN_EMPTY = 1.0  # live: check for the death banner once the health bar has been empty this long


def _readable(video: Path) -> bool:
    """True if the file can be read now. A plain MP4 can't be until OBS stops recording;
    fragmented MP4 and MKV can be read while they grow."""
    cap = cv2.VideoCapture(str(video))
    try:
        return cap.isOpened() and cap.get(cv2.CAP_PROP_FRAME_COUNT) > 0 and cap.grab()
    finally:
        cap.release()


def _load_tl(data, hz: float) -> detect.Timeline:
    get = lambda k: data[k] if k in data else np.array([])
    res_t = get("res_t")
    fit = lambda a: a if len(a) == len(res_t) else np.zeros(len(res_t))  # older caches lack some scores
    return detect.Timeline(hz, data["t"], data["filled"], data["brightness"],
                           res_t, fit(get("res_v")), fit(get("res_d")), fit(get("res_s")))


def _save_tl(cache: Path, key: np.ndarray, tl: detect.Timeline, size: int) -> None:
    """Write scan.npz atomically: the backfill thread may read it while it is written."""
    tmp = cache.with_name("scan.tmp.npz")
    np.savez(tmp, key=key, t=tl.t, filled=tl.filled, brightness=tl.brightness,
             res_t=tl.res_t, res_v=tl.res_v, res_d=tl.res_d, res_s=tl.res_s, size=size)
    _swap(tmp, cache)  # a lost swap would throw away a scan that can take an hour


SCAN_SLICE = 20.0  # seconds of work on a finished recording per pass, so live passes keep their turn


def _scan(video: Path, out_dir: Path, hz: float, box: tuple, live: bool, log: Log,
          in_game: Callable[[], bool] | None = None) -> detect.Timeline:
    """Health-bar scan, cached in out_dir/scan.npz (same file and format as `scan`/`clip` use).

    A finished recording is keyed by its size and mtime. A live one is saved with a
    "partial" key, and the next pass scans only what was added since (minus a few
    seconds of overlap), so a 3-hour session isn't rescanned every second.
    The scan also holds the once-a-second VICTORY!/DEFEAT scores (res_*); scans made
    before those existed are completed by `backfill`, not here.

    With `in_game` (the UI server), a finished recording is scanned SCAN_SLICE seconds at a
    time: the progress is saved and `Paused` raised, so live passes run in between and the
    scan stops as soon as you're in a match. The next pass carries on where it stopped.
    """
    from .cli import SCAN_VERSION

    cache = out_dir / "scan.npz"
    st = video.stat()
    full_key = np.array([SCAN_VERSION, st.st_size, st.st_mtime, hz, *box])
    partial_key = np.array([SCAN_VERSION, -1, -1, hz, *box])
    old = detect.Timeline(hz, np.array([]), np.array([]), np.array([]))
    if cache.exists():
        # Read it all and close the file: Windows won't replace scan.npz below while it is open.
        with np.load(cache) as data:
            k, cached = data["key"], _load_tl(data, hz)
            stored_size = int(data["size"]) if "size" in data else -1
        same_params = k.shape == full_key.shape and k[0] == SCAN_VERSION and np.allclose(k[3:], full_key[3:])
        if same_params and np.allclose(k[1:3], full_key[1:3]):
            return cached
        # Partial (live) scan, or a recording that kept growing since: carry on where it stopped.
        # A file that got smaller was replaced, so it is scanned from the start.
        if same_params and 0 <= stored_size <= st.st_size:
            old = cached
            if live and stored_size == st.st_size:
                return old  # OBS hasn't written a new fragment yet

    start = max(0.0, float(old.t[-1]) - LIVE_OVERLAP) if len(old.t) else 0.0
    stopped = False
    stop = None
    if in_game and not live:
        deadline = time.time() + SCAN_SLICE

        def stop() -> bool:
            nonlocal stopped
            stopped = time.time() > deadline or in_game()
            return stopped
    new = detect.scan(video, hz, box, start=start, stop=stop)
    if start == 0.0 and not stopped:
        log("  Scanning health bar" + (" (live)" if live else ""))
    keep, rkeep = old.t < start, old.res_t < start
    tl = detect.Timeline(hz, np.concatenate([old.t[keep], new.t]),
                         np.concatenate([old.filled[keep], new.filled]),
                         np.concatenate([old.brightness[keep], new.brightness]),
                         np.concatenate([old.res_t[rkeep], new.res_t]),
                         np.concatenate([old.res_v[rkeep], new.res_v]),
                         np.concatenate([old.res_d[rkeep], new.res_d]),
                         np.concatenate([old.res_s[rkeep], new.res_s]))
    _save_tl(cache, partial_key if live or stopped else full_key, tl, st.st_size)
    if stopped:
        raise Paused(float(tl.t[-1]) if len(tl.t) else 0.0)
    return tl


def backfill_needed(tl: detect.Timeline) -> float:
    """Seconds at the start of a scan with no VICTORY!/DEFEAT scores (scans from before they existed)."""
    if not len(tl.t):
        return 0.0
    first = float(tl.res_t[0]) if len(tl.res_t) else float(tl.t[-1])
    return first if first > 5.0 else 0.0


def _confirm(video: Path, out_dir: Path, candidates: list[detect.Death], tl: detect.Timeline,
             opts: Options, provisional: frozenset[str] = frozenset()) -> tuple[list[detect.Death], list[detect.Death]]:
    """Death-banner check, remembered per candidate in out_dir/confirmed.json.

    Each check seeks dozens of frames, so on a live recording only candidates not
    seen before are checked. A candidate is identified by when its empty-health run
    starts, which doesn't move as the recording grows.

    Candidates in `provisional` (live, health bar empty for only ~1s so far) get a
    quick check of the 2s around the start of the run, where the banner shows for a
    real death. A hit is final. A miss is remembered separately and doesn't count:
    once the run is long enough to be a normal candidate it gets the full check.
    """
    cache_file = out_dir / "confirmed.json"
    p = opts.params
    key = [detect.BANNER_THRESHOLD, p.threshold, p.min_dead, p.merge_gap, p.dark_val, opts.hz]
    cache, quick_misses = {}, set()
    if cache_file.exists():
        saved = json.loads(cache_file.read_text())
        if saved.get("key") == key:
            cache, quick_misses = saved["hits"], set(saved.get("quick_misses", []))
    out, rejected, changed = [], [], False
    for c in candidates:
        k = f"{c.t:.2f}"
        if k in provisional and k not in cache:
            if k in quick_misses:
                continue
            kept, _ = detect.confirm_deaths(video, [c], tl, p, max_lookback=2.0)
            changed = True
            if not kept:
                quick_misses.add(k)
                continue
            cache[k] = kept[0].t
        elif k not in cache:
            kept, _ = detect.confirm_deaths(video, [c], tl, p)
            cache[k] = kept[0].t if kept else None
            changed = True
        if cache[k] is None:
            rejected.append(c)
        elif out and cache[k] - out[-1].t < detect.DetectParams().min_dead:
            continue  # same banner found again from a later piece of the same death
        else:
            out.append(detect.Death(len(out) + 1, cache[k], c.end))
    if changed:
        cache_file.write_text(json.dumps({"key": key, "hits": cache, "quick_misses": sorted(quick_misses)}))
    return out, rejected


RESULTS_VERSION = 3  # bump to rebuild match results / ranks in every recording
DETECT_VERSION = 2  # bump when detect.find_deaths changes, to find deaths in every recording again
RANKS_VERSION = 1  # bump when rank.read_rank changes, to read every summary screen again
IN_MATCH_HUD = 45.0  # live: you count as in a match if your HUD was up this recently


@dataclass
class _Detected:
    deaths: list[detect.Death]
    results: list[dict]
    summaries: list[tuple[float, float]]  # competitive summary screens shown (first, last seconds)
    end: float        # how far the recording has been read (seconds)
    in_match: bool    # live, and you're still playing a match


def _detect(video: Path, opts: Options, live: bool, log: Log) -> _Detected:
    out_dir = Path("output") / video.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    tl = _scan(video, out_dir, opts.hz, detect.HP_BOX, live, log, opts.in_game)
    candidates, empty = detect.find_deaths(tl, opts.params)
    provisional: frozenset[str] = frozenset()
    if live and len(tl.t):
        # A death shows up as a normal candidate only after 5s of empty health bar. Live, also
        # check the run still going at the end of the recording as soon as it is 1s long.
        # Same merging rules, so its start (its identity) matches the candidate it becomes.
        short, _ = detect.find_deaths(tl, replace(opts.params, min_dead=LIVE_MIN_EMPTY))
        known = {f"{c.t:.2f}" for c in candidates}
        tail = [c for c in short if c.end >= float(tl.t[-1]) - 1.0 / tl.hz and f"{c.t:.2f}" not in known]
        provisional = frozenset(f"{c.t:.2f}" for c in tail)
        candidates = sorted(candidates + tail, key=lambda c: c.t)
    else:  # the calibration plot isn't worth redrawing every second
        detect.write_timeline(tl, empty, candidates, opts.params, out_dir)
    deaths, rejected = _confirm(video, out_dir, candidates, tl, opts, provisional)
    results = detect.results_from(tl.res_t, tl.res_v, tl.res_d)
    summaries = detect.summaries_from(tl.res_t, tl.res_s)
    end = float(tl.t[-1]) if len(tl.t) else 0.0
    in_match = False
    if live and len(tl.t):
        p = opts.params
        alive = tl.t[(tl.filled >= p.threshold) & (tl.brightness > p.dark_val)]
        last_alive = float(alive[-1]) if len(alive) else -1e9
        # HUD up recently, and no VICTORY!/DEFEAT or summary screen since (the banner shows
        # with the HUD still up).
        over = max([r["t"] for r in results] + [b for _, b in summaries] + [-1e9])
        in_match = end - last_alive < IN_MATCH_HUD and not over >= last_alive - 15
    if not live:
        log(f"  {len(deaths)} deaths, {len(results)} match results "
            f"({len(rejected)} menu/scoreboard false alarms skipped)")
    return _Detected(deaths, results, summaries, end, in_match)


def _exact_clip(clip: Path, length: float) -> bool:
    """True if `clip` exists and is `length` seconds long, as an exact cut is (a fast live cut
    starts at an earlier keyframe, so it runs longer)."""
    if not clip.exists():
        return False
    cap = cv2.VideoCapture(str(clip))
    try:
        fps, n = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
        return fps > 0 and abs(n / fps - length) < 0.1
    finally:
        cap.release()


def _process_video(video: Path, opts: Options, prev: dict | None, live: bool, log: Log) -> dict:
    st = video.stat()
    key = {"size": st.st_size, "mtime": st.st_mtime, "before": opts.before, "after": opts.after,
           "results": RESULTS_VERSION, "detect": DETECT_VERSION}
    if prev and prev.get("key") == key and all(
            (opts.clips_root / d["clip"]).exists() for d in prev["deaths"]):
        return prev

    if not live:
        log(f"Processing {video.name}")
    det = _detect(video, opts, live, log)
    game_dir = opts.clips_root / video.stem
    game_dir.mkdir(parents=True, exist_ok=True)
    old = {round(d["t"], 1): d for d in (prev or {}).get("deaths", [])}
    out = []
    for d in det.deaths:
        name = _clip_name(d.index, d.t)
        clip, poster = game_dir / f"{name}.mp4", game_dir / f"{name}.jpg"
        start = max(0.0, d.t - opts.before)
        # Live, the kill cam after the death may not be recorded yet: cut what there is,
        # and the clip grows on later passes.
        end = full_end = d.t + opts.after
        if live:
            end = min(end, max(d.t, det.end - 0.5))
        # Recut only if this clip is new or its span changed (a growing recording keeps its old clips).
        # Live clips are marked draft and recut exactly once the recording is finished. While one is
        # still growing it is stream-copied (instant, may start a little early); once its kill cam is
        # all recorded it is re-encoded once at 720p, which the browser plays smoothly mid-match.
        same = old.get(round(d.t, 1))
        if (clip.exists() and same and same["clip"] == f"{video.stem}/{clip.name}"
                and abs(same.get("clip_from", same["clip_start"]) - start) < 0.05
                and abs(same["clip_end"] - end) < 0.05 and (live or not same.get("draft"))):
            actual_start, draft = same["clip_start"], same.get("draft", False)
        elif not live and not same and _exact_clip(clip, end - start):
            # Already cut on an earlier run whose library entry was lost: reuse it instead of re-encoding.
            actual_start, draft = start, False
        else:
            complete = end >= full_end - 0.05
            actual_start = cut_clip(video, start, end, clip, fast=live and not complete, preview=live and complete)
            draft = live
            if not same or same.get("clip") != f"{video.stem}/{clip.name}":
                log(f"  #{d.index} {fmt_time(d.t)} -> {clip.name}" + (" (live)" if live else ""))
        if not poster.exists():
            got = grab_frames(video, [max(0.0, d.t - 1.5)], max_width=480)
            if got:
                cv2.imwrite(str(poster), got[0][1], [cv2.IMWRITE_JPEG_QUALITY, 80])
        entry = {
            "index": d.index, "t": d.t,
            "clip": f"{video.stem}/{clip.name}", "poster": f"{video.stem}/{poster.name}",
            # clip_from: the start asked for; clip_start: where the clip really starts (a fast cut
            # starts at the keyframe before), so the death is at t - clip_start seconds into the clip.
            "clip_from": start, "clip_start": actual_start, "clip_end": end,
        }
        if draft:
            entry["draft"] = True
        # Keep earlier AI tags / hand edits for the same death (same timestamp).
        if same:
            for k in ("ai", "override", "hero_auto", "hud_sig"):
                if k in same:
                    entry[k] = same[k]
        out.append(entry)

    # Remove clips from a previous run that no longer match a death.
    keep = {Path(e["clip"]).name for e in out} | {Path(e["poster"]).name for e in out}
    for f in game_dir.glob("death_*"):
        if f.name not in keep:
            f.unlink()

    ranks = _ranks(video, Path("output") / video.stem, game_dir, det, live, log)
    game = {
        "id": video.stem, "video": str(video.resolve()), "recorded_at": _recorded_at(video),
        "key": key, "deaths": out, "results": det.results, "ranks": ranks, "live": live, "in_match": det.in_match,
    }
    if prev:
        for k in ("ai_game", "ai_error"):
            if k in prev and all("ai" in d for d in out):
                game[k] = prev[k]
    return game


def _ranks(video: Path, out_dir: Path, game_dir: Path, det: _Detected, live: bool, log: Log) -> list[dict]:
    """Rank read from each competitive summary screen, with a screenshot saved next to the clips.

    Cached per screen in out_dir/ranks.json. Live, a screen still showing at the end of
    what's been recorded is left for a later pass. Each entry is linked to the
    VICTORY!/DEFEAT it follows (result_t), if any.
    """
    from . import rank

    cache_file = out_dir / "ranks.json"
    cache: dict = {}
    if cache_file.exists():
        saved = json.loads(cache_file.read_text())
        if saved.get("version") == RANKS_VERSION:
            cache = saved["ranks"]
    changed, out = False, []
    for a, b in det.summaries:
        k = f"{a:.1f}"
        if k not in cache:
            if live and b > det.end - 3:
                continue
            got = rank.best_frame(video, a, b)
            changed = True
            if not got:
                cache[k] = None
                continue
            _, frame = got
            shot = game_dir / f"rank_{int(a)}.jpg"
            cv2.imwrite(str(shot), frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
            info = rank.read_rank(frame)
            info.update(t=a, shot=f"{video.stem}/{shot.name}", value=rank.rank_value(info))
            cache[k] = info
            tier = f"{info['tier']} {info['division']}" if info["tier"] else "rank unreadable"
            log(f"  Rank at {fmt_time(a)}: {tier}, {info['progress']}% ({info['change']:+.0f})")
        if cache[k]:
            r = dict(cache[k])
            before = [x for x in det.results if 0 <= a - x["t"] <= 300]
            r["result_t"] = before[-1]["t"] if before else None
            out.append(r)
    if changed:
        cache_file.write_text(json.dumps({"version": RANKS_VERSION, "ranks": cache}))
    return out


def _heroes_played(game: dict, t: float) -> list[str]:
    """Heroes on the rank screen of the game a death at `t` belongs to (the first rank
    screen after it, within 30 minutes), or [] if there isn't one."""
    for r in game.get("ranks", []):
        if t <= r["t"] <= t + 1800:
            return [h["hero"] for h in r.get("heroes", []) if h.get("hero")]
    return []


def _heroes(video: Path, game: dict, log: Log) -> bool:
    """Your hero for each death without AI: the rank screen's hero if it lists only one,
    otherwise a match of the HUD's ability icons against deaths whose hero is known
    (see hero_id). Those known deaths (rank screen, your edits) become new references.
    A death is matched again only when the references change. True if anything changed."""
    from . import hero_id

    added = False
    for d in game["deaths"]:
        known = (d.get("override") or {}).get("hero") or (
            d.get("hero_auto", {}).get("hero") if d.get("hero_auto", {}).get("by") == "rank" else None)
        if not known:
            played = _heroes_played(game, d["t"])
            if len(played) == 1:
                d["hero_auto"] = {"hero": played[0], "by": "rank"}
                known = played[0]
        if known:
            added |= hero_id.add_ref(known, video, d["t"])
    refs = hero_id.load_refs()
    sig = hero_id.refs_signature(refs)
    changed, cache = added, Path("output") / video.stem / "hud"
    for d in game["deaths"]:
        if d.get("hud_sig") == sig or d.get("hero_auto", {}).get("by") == "rank":
            continue
        m = hero_id.identify(hero_id.areas(video, d["t"], cache), refs, _heroes_played(game, d["t"]) or None) if refs else None
        if m:
            d["hero_auto"] = {"hero": m[0], "by": "hud", "score": round(m[1], 2)}
        else:
            d.pop("hero_auto", None)
        d["hud_sig"] = sig
        changed = True
    return changed


def _annotate(video: Path, game: dict, log: Log, backend: str) -> None:
    if backend == "local":
        from .tagger_local import MODEL, tag_game
        who = f"local model {MODEL}"
    else:
        from .tagger import tag_game
        who = "Claude"

    # Only deaths not tagged yet, so a live session pays once per new death, not once per rescan.
    # At most TAG_PER_PASS per pass: the rest wait for the next pass.
    todo = [d for d in game["deaths"] if "ai" not in d][:TAG_PER_PASS[backend]]
    if not todo and ("ai_game" in game or not game["deaths"]):
        return
    todo = todo or game["deaths"][:TAG_BATCH]  # all tagged but no game-level map yet
    log(f"  Tagging map/hero with {who} ({len(todo)} deaths)...")
    results = []
    try:
        # A session can be hours long; batch so each request stays well under the image limit.
        for i in range(0, len(todo), TAG_BATCH):
            chunk = todo[i:i + TAG_BATCH]
            times = [d["t"] for d in chunk]
            if _tag_stop.is_set():
                break
            if backend == "local":
                results.append((chunk, tag_game(video, times, [_heroes_played(game, t) for t in times],
                                                stop=_tag_stop.is_set)))
            else:
                results.append((chunk, tag_game(video, times)))
    except Exception as e:  # network, auth, refusal: clips are still usable
        game["ai_error"] = str(e)
        log(f"  Tagging failed: {e}")
        return
    game.pop("ai_error", None)
    if not any(r.deaths for _, r in results):  # paused before the first answer
        log("  Tagging paused.")
        return
    modes = [r.mode for _, r in results if r.mode and r.mode != "unknown"]
    if "ai_game" not in game or all("ai" in d for d in game["deaths"]):
        game["ai_game"] = {"map": results[0][1].map if results else "unknown",
                           "mode": modes[0] if len(set(modes)) == 1 else "unknown"}
    for chunk, result in results:
        by_n = {t.death: t for t in result.deaths}
        for i, d in enumerate(chunk, start=1):
            t = by_n.get(i)
            if t:
                d["ai"] = {"hero": t.hero, "map": t.map, "killed_by": t.killed_by,
                           "summary": t.summary, "confidence": t.confidence, "by": backend}
    maps = [d["ai"]["map"] for d in todo if "ai" in d]
    log(f"  Maps: {', '.join(dict.fromkeys(maps)) or 'unknown'}")


def _store(opts: Options, game: dict) -> dict:
    """Write one game into library.json, keeping hand edits made in the UI meanwhile."""
    with _lock:
        data = load(opts.clips_root)
        cur = data["games"].get(game["id"])
        if cur:
            ovs = {round(d["t"], 1): d["override"] for d in cur["deaths"] if d.get("override")}
            for d in game["deaths"]:
                if round(d["t"], 1) in ovs:
                    d["override"] = ovs[round(d["t"], 1)]
        data["games"][game["id"]] = game
        save(opts.clips_root, data)
        return data["games"]


def _same_but_key(a: dict | None, b: dict) -> bool:
    return a is not None and {k: v for k, v in a.items() if k != "key"} == {k: v for k, v in b.items() if k != "key"}


_proc_lock = threading.Lock()  # one recording processed at a time (builds and the backfill thread)


def build(opts: Options, log: Log = print, live_only: bool = False) -> dict:
    """Process every recording in the OBS folder, or with `live_only` just the ones
    OBS is still writing (the server does that every second while you play)."""
    videos = recordings(opts.videos_dir)
    with _lock:
        data = load(opts.clips_root)
    paused = bool(data.get("tagging_paused"))
    _tag_stop.set() if paused else _tag_stop.clear()
    backend = tagger_backend() if opts.annotate and not paused else None
    use_ai = backend is not None
    if opts.annotate and not use_ai and not paused and not live_only:
        log("Tagging is off: start Ollama with a vision model (see README), or set ANTHROPIC_API_KEY.")
    games = data["games"]
    waiting = sliced = False  # older recordings put off: you're in a match / a scan used its slice
    for video in videos:
        # Still being written: process it live if the format allows reading it now
        # (fragmented MP4 / MKV), otherwise wait until OBS stops recording.
        live = time.time() - video.stat().st_mtime < SETTLE_SECONDS
        if live_only and not live:
            continue
        if live and not _readable(video):
            if not live_only:
                log(f"Skipping {video.name}: still being written (plain MP4 can't be read until recording stops)")
            continue
        prev = games.get(video.stem)
        if not live and (waiting or sliced):
            continue
        if not live and opts.in_game and opts.in_game():
            waiting = True
            log("Paused: you're in a match. Older recordings are scanned in the menus or after you quit.")
            continue
        try:
            with _proc_lock:
                game = _process_video(video, opts, prev, live, log)
                # A live pass usually finds nothing new: don't rewrite library.json (and redraw the page) for it.
                if not (live and _same_but_key(prev, game)):
                    games = _store(opts, game)  # saved before tagging, so a new death shows up right away
        except Paused as p:
            sliced = True
            if opts.in_game():
                waiting = True
                log(f"Paused: you're in a match. {video.name} carries on from {fmt_time(p.args[0])} in the menus.")
            else:
                log(f"  Scanned {fmt_time(p.args[0])} of {video.name} so far")
            continue
        except Exception as e:
            log(f"Failed on {video.name}: {e}")
            continue
        needs_tags = any("ai" not in d for d in game["deaths"]) or ("ai_game" not in game and bool(game["deaths"]))
        # Only while you're out of a match, in any recording: the local model needs the GPU the
        # game is using, and Claude calls aren't worth the distraction. Deaths wait until a
        # VICTORY!/DEFEAT or summary screen, the menus, or the end of the recording.
        # Live, a failed tagging call isn't retried every second: only when a new death comes in.
        playing = any(g.get("live") and g.get("in_match") for g in games.values()) or bool(opts.in_game and opts.in_game())
        if not playing:
            try:
                if _heroes(video, game, log):
                    games = _store(opts, game)
            except Exception as e:
                log(f"Hero matching failed on {video.name}: {e}")
        if use_ai and needs_tags and not playing and not (live and "ai_error" in game):
            try:
                _annotate(video, game, log, backend)
            except Exception as e:
                log(f"Tagging failed on {video.name}: {e}")
            games = _store(opts, game)
    if live_only:
        return {"games": games}
    more = sliced and not waiting  # a scan stopped only to give live passes a turn
    # A recording that was moved or deleted keeps its session: the clips (and your edits) are still
    # there. Only a session whose clips folder is gone too is dropped.
    with _lock:
        data = load(opts.clips_root)
        before = json.dumps(data, sort_keys=True, default=str)
        present = {v.stem for v in videos}
        for gid in [g for g in data["games"] if g not in present and not (opts.clips_root / g).is_dir()]:
            del data["games"][gid]
        for gid, g in data["games"].items():
            if gid not in present and g.get("live"):
                g["live"] = g["in_match"] = False  # can't still be recording if the file is gone
        data["ai_enabled"] = use_ai
        data["tagger"] = backend
        if json.dumps(data, sort_keys=True, default=str) != before:  # unchanged: keep the page from reloading it
            save(opts.clips_root, data)
    n = sum(len(g["deaths"]) for g in data["games"].values())
    if not more:
        log(f"Library: {len(data['games'])} sessions, {n} deaths.")
    return {**data, "more": more}


def recording_now(opts: Options) -> bool:
    """True if OBS is writing a recording in the videos folder right now."""
    return any(time.time() - p.stat().st_mtime < SETTLE_SECONDS
               for p in recordings(opts.videos_dir))


def backfill(opts: Options, log: Log, stop: Callable[[], bool]) -> bool:
    """Catch up on end-of-match screens (VICTORY!/DEFEAT, rank) in recordings scanned before
    the scanner looked for them. Reads the start of one recording that still needs it, then
    refreshes its games and ranks. `stop()` returning True (e.g. OBS started recording) ends
    it early without saving. Returns True if it finished a recording."""
    videos = sorted(recordings(opts.videos_dir), key=lambda p: p.stat().st_mtime, reverse=True)  # newest first
    for video in videos:
        if time.time() - video.stat().st_mtime < SETTLE_SECONDS:
            continue
        cache = Path("output") / video.stem / "scan.npz"
        if not cache.exists():
            continue
        with np.load(cache) as data:
            tl = _load_tl(data, opts.hz)
            key, size = data["key"], int(data["size"]) if "size" in data else video.stat().st_size
        need = backfill_needed(tl)
        if need <= 0:
            continue
        log(f"Looking for match results and ranks in {video.name} (first {fmt_time(need)})")
        rt, rv, rd, rs = detect.scan_results(video, 0.0, need, hz=opts.hz, stop=stop)
        if stop():
            log("  Paused: you're in a match. It will carry on later.")
            return False
        keep = tl.res_t >= need
        tl = detect.Timeline(tl.hz, tl.t, tl.filled, tl.brightness,
                             np.concatenate([rt, tl.res_t[keep]]), np.concatenate([rv, tl.res_v[keep]]),
                             np.concatenate([rd, tl.res_d[keep]]), np.concatenate([rs, tl.res_s[keep]]))
        _save_tl(cache, key, tl, size)
        with _proc_lock:
            prev = load(opts.clips_root)["games"].get(video.stem)
            if prev:
                game = _process_video(video, opts, {**prev, "key": None}, False, log)
                _store(opts, game)
        return True
    return False


# ---- settings: delete recordings once they're clipped ----

def _deletable(video: Path, game: dict | None, tagging: bool) -> tuple[bool, str]:
    """(can delete, why not / what to know) for one recording."""
    if not game:
        return False, "Not processed by Killcam yet"
    if game.get("live"):
        return False, "OBS is still recording it"
    st = video.stat()
    key = game.get("key") or {}
    if key.get("size") != st.st_size or key.get("mtime") != st.st_mtime or time.time() - st.st_mtime < 60:
        return False, "Not fully processed yet"
    if any(d.get("draft") for d in game["deaths"]):
        return False, "Clips are still being finished"
    untagged = sum(1 for d in game["deaths"] if "ai" not in d) if tagging else 0
    return True, f"{untagged} death{'s' if untagged != 1 else ''} not AI-tagged yet: they can't be tagged once it's deleted" if untagged else ""


def recordings_info(opts: Options) -> dict:
    """Recordings in the videos folder for the settings page, newest first, with what deleting
    each would free and whether it's safe (its clips are cut and final)."""
    games = load(opts.clips_root)["games"]
    tagging = tagger_backend() is not None and not load(opts.clips_root).get("tagging_paused")
    out = []
    for v in reversed(recordings(opts.videos_dir)):
        try:
            size = v.stat().st_size
            ok, note = _deletable(v, games.get(v.stem), tagging)
        except OSError:
            continue
        g = games.get(v.stem)
        out.append({"id": v.stem, "path": str(v), "size": size, "deaths": len(g["deaths"]) if g else None,
                    "deletable": ok, "note": note})
    clips = sum(f.stat().st_size for f in opts.clips_root.rglob("*") if f.is_file()) if opts.clips_root.exists() else 0
    return {"recordings": out, "clips_size": clips, "clips_dir": str(opts.clips_root.resolve())}


def delete_recordings(opts: Options, ids: list[str]) -> dict:
    """Delete these recordings (permanently, to free the space), keeping their clips, edits and
    tags. Each is checked again first; ones that aren't safe to delete are skipped."""
    deleted, freed, skipped = [], 0, []
    if not _proc_lock.acquire(timeout=60):  # never while a recording is being processed
        return {"deleted": [], "freed": 0, "skipped": [{"id": i, "why": "Killcam is busy, try again"} for i in ids]}
    try:
        games = load(opts.clips_root)["games"]
        videos = {v.stem: v for v in recordings(opts.videos_dir)}
        for i in ids:
            v = videos.get(i)
            if not v:
                skipped.append({"id": i, "why": "Not found"})
                continue
            ok, why = _deletable(v, games.get(i), False)
            if not ok:
                skipped.append({"id": i, "why": why})
                continue
            size = v.stat().st_size
            try:
                v.unlink()
            except OSError as e:
                skipped.append({"id": i, "why": str(e)})
                continue
            shutil.rmtree(Path("output") / i, ignore_errors=True)  # its scan caches are no use without it
            deleted.append(i)
            freed += size
    finally:
        _proc_lock.release()
    return {"deleted": deleted, "freed": freed, "skipped": skipped}
