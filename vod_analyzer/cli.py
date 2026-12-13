"""Command line entry point: `python -m vod_analyzer scan|analyze|clip VIDEO`."""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np

from . import detect
from .video import cut_clip, fmt_time, grab_frames, probe


def _out_dir(video: Path, out: str | None) -> Path:
    d = Path(out) if out else Path("output") / video.stem
    d.mkdir(parents=True, exist_ok=True)
    return d


SCAN_VERSION = 2  # bump when frame_stats changes so old caches are ignored


def _load_or_scan(video: Path, out_dir: Path, hz: float, box: tuple, rescan: bool) -> detect.Timeline:
    """Scanning is the slow part, so cache it per video file."""
    cache = out_dir / "scan.npz"
    st = video.stat()
    key = np.array([SCAN_VERSION, st.st_size, st.st_mtime, hz, *box])
    if cache.exists() and not rescan:
        with np.load(cache) as data:
            if data["key"].shape == key.shape and np.allclose(data["key"], key):
                print("Using cached scan (pass --rescan to redo).")
                return detect.Timeline(hz, data["t"], data["filled"], data["brightness"])

    info = probe(video)
    print(f"Scanning {video.name} ({fmt_time(info.duration)}, {info.width}x{info.height} @ {info.fps:.0f}fps)...")
    tl = detect.scan(video, hz, box, progress=lambda t: print(f"  {fmt_time(t)} / {fmt_time(info.duration)}", end="\r"))
    print(" " * 40, end="\r")
    np.savez(cache, key=key, t=tl.t, filled=tl.filled, brightness=tl.brightness)
    return tl


def _detect(args, video: str | None = None) -> tuple[Path, Path, list[detect.Death], detect.Timeline, detect.DetectParams]:
    video = Path(video or args.video)
    if not video.exists():
        sys.exit(f"File not found: {video}")
    out_dir = _out_dir(video, args.out)
    box = tuple(float(x) for x in args.hp_box.split(",")) if args.hp_box else detect.HP_BOX
    if len(box) != 4:
        sys.exit("--hp-box needs four comma-separated fractions: x0,y0,x1,y1")
    tl = _load_or_scan(video, out_dir, args.hz, box, args.rescan)
    params = detect.DetectParams(threshold=args.threshold, min_dead=args.min_dead, merge_gap=args.merge_gap)
    deaths, empty = detect.find_deaths(tl, params)
    detect.write_timeline(tl, empty, deaths, params, out_dir)
    print(f"Detected {len(deaths)} deaths:")
    for d in deaths:
        print(f"  #{d.index:<3} {fmt_time(d.t)}  (health bar empty for {d.end - d.t:.1f}s)")
    print(f"Timeline for calibration: {(out_dir / 'timeline.png').resolve()}")
    return video, out_dir, deaths, tl, params


def cmd_scan(args) -> None:
    _detect(args)


def cmd_analyze(args) -> None:
    import anthropic

    from .coach import FRAME_OFFSETS, Coach, estimate_cost, player_context
    from .report import render

    video, out_dir, deaths, _, _ = _detect(args)
    if args.only:
        wanted = {int(x) for x in args.only.split(",")}
        deaths = [d for d in deaths if d.index in wanted]
    if args.max_deaths:
        deaths = deaths[: args.max_deaths]
    if not deaths:
        print("Nothing to review.")
        return

    # Extract and save frames for every death first (cheap, local).
    frames: dict[int, list[tuple[float, np.ndarray]]] = {}
    frame_files: dict[int, list[tuple[float, str]]] = {}
    for d in deaths:
        got = grab_frames(video, [d.t + o for o in FRAME_OFFSETS], max_width=args.frame_width)
        frames[d.index] = got
        ddir = out_dir / "deaths" / f"{d.index:02d}"
        ddir.mkdir(parents=True, exist_ok=True)
        frame_files[d.index] = []
        for t, f in got:
            name = f"{t - d.t:+06.2f}.jpg".replace("+", "p").replace("-", "m")
            cv2.imwrite(str(ddir / name), f, [cv2.IMWRITE_JPEG_QUALITY, 85])
            frame_files[d.index].append((t, f"deaths/{d.index:02d}/{name}"))

    h, w = next(iter(frames.values()))[0][1].shape[:2]
    cost = estimate_cost(len(deaths), w, h)
    print(f"\nAbout to send {len(deaths)} deaths x {len(FRAME_OFFSETS)} frames to Claude. Rough cost: ${cost:.2f}")
    if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
        print("Stopped. Frames are saved in", out_dir / "deaths")
        return

    try:
        coach = Coach(effort=args.effort)
    except anthropic.AnthropicError as e:
        sys.exit(f"Could not create the Claude client: {e}\nSet ANTHROPIC_API_KEY (get one at https://platform.claude.com).")

    context = player_context(args.hero, args.role, args.rank, args.notes)
    reviews, errors = {}, {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(coach.review_death, d.index, d.t, frames[d.index], context): d for d in deaths}
        for fut in as_completed(futures):
            d = futures[fut]
            try:
                reviews[d.index] = fut.result()
                r = reviews[d.index]
                print(f"  #{d.index} {fmt_time(d.t)}: {r.cause.replace('_', ' ')} - {r.mistake}")
            except (anthropic.APIError, RuntimeError) as e:
                errors[d.index] = str(e)
                print(f"  #{d.index} {fmt_time(d.t)}: failed - {e}")

    summary = None
    if sum(r.is_real_death for r in reviews.values()) >= 2:
        print("Summarising the session...")
        try:
            summary = coach.summarize(reviews, context)
        except (anthropic.APIError, RuntimeError) as e:
            print(f"Summary failed: {e}")

    (out_dir / "results.json").write_text(json.dumps({
        "video": str(video.resolve()),
        "context": context,
        "deaths": [{"index": d.index, "t": d.t, "end": d.end,
                    "review": reviews[d.index].model_dump() if d.index in reviews else None,
                    "error": errors.get(d.index)} for d in deaths],
        "summary": summary.model_dump() if summary else None,
    }, indent=2), encoding="utf-8")

    path = render(out_dir, video, deaths, frame_files, reviews, errors, summary, context)
    print(f"\nReport: {path.resolve()}")


def _clip_name(d: detect.Death) -> str:
    m, s = divmod(int(d.t), 60)
    return f"death_{d.index:02d}_at_{m}m{s:02d}s.mp4"


def cmd_clip(args) -> None:
    clips_root = Path(args.clips_dir)
    for video_arg in args.videos:
        print(f"\n=== {Path(video_arg).name} ===")
        video, _, deaths, tl, params = _detect(args, video_arg)
        if not args.keep_unconfirmed:
            deaths, rejected = detect.confirm_deaths(video, deaths, tl, params)
            for d in rejected:
                print(f"  skipped {fmt_time(d.t)}: no death banner (menu, scoreboard or end screen)")
        if args.max_deaths:
            deaths = deaths[: args.max_deaths]
        if not deaths:
            print("No deaths to clip.")
            continue
        game_dir = clips_root / video.stem
        game_dir.mkdir(parents=True, exist_ok=True)
        print(f"Clipping {len(deaths)} deaths ({args.before:g}s before, {args.after:g}s after) into {game_dir.resolve()}")
        for d in deaths:
            out = game_dir / _clip_name(d)
            try:
                cut_clip(video, d.t - args.before, d.t + args.after, out)
                print(f"  #{d.index} {fmt_time(d.t)} -> {out.name}")
            except RuntimeError as e:
                print(f"  #{d.index} {fmt_time(d.t)}: {e}")


DEFAULT_VIDEOS_DIR = Path.home() / "Videos"  # OBS's default recording folder


def _library_opts(args):
    from .library import Options

    videos = Path(args.videos_dir)
    if not videos.is_dir():
        sys.exit(f"Not a folder: {videos}")
    return Options(videos_dir=videos, clips_root=Path(args.clips_dir), before=args.before, after=args.after,
                   annotate=not args.no_ai)


def cmd_library(args) -> None:
    from .library import build

    build(_library_opts(args))


def cmd_ui(args) -> None:
    from .server import serve

    serve(_library_opts(args), port=args.port, build_first=not args.no_scan, open_browser=not args.no_browser,
          rescan_every=args.rescan_every)


def cmd_play(args) -> None:
    """Start the OBS recording, Killcam and Overwatch; the recording stops when Overwatch closes.
    If Killcam is already running, ask it to do this instead of starting a second one."""
    import urllib.request
    import webbrowser

    url = f"http://127.0.0.1:{args.port}/"
    try:
        with urllib.request.urlopen(urllib.request.Request(url + "api/play", method="POST", data=b""), timeout=15) as r:
            res = json.loads(r.read())
        print(res["message"])
        from .server import running_instance

        other = running_instance(args.port)
        if other:
            print(f"(Handled by the Killcam already running: {other.split('. ')[0]}.)")
        if not args.no_browser:
            webbrowser.open(url)
        return
    except OSError:
        pass  # not running: start it here
    from .server import serve

    serve(_library_opts(args), port=args.port, open_browser=not args.no_browser,
          rescan_every=args.rescan_every, start_play=True)


def cmd_shortcut(args) -> None:
    """Desktop shortcut "Play Overwatch (Killcam)" that runs `play`, with Overwatch's icon."""
    import subprocess

    from . import obs

    if getattr(sys, "frozen", False):
        target, arguments, workdir = sys.executable, "play", str(Path(sys.executable).parent)
    else:  # from source: this venv's Python, run from the repo so clips\ and output\ stay put
        target, arguments, workdir = sys.executable, "-m vod_analyzer play", str(Path.cwd())
    bnet = obs.battlenet_exe()
    game = obs.overwatch_exe()
    icon = str(game) if game else (str(bnet) if bnet else target)
    q = lambda v: "'" + str(v).replace("'", "''") + "'"
    ps = (f"$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut("
          f"(Join-Path $d {q(args.name + '.lnk')})); $s.TargetPath={q(target)}; $s.Arguments={q(arguments)}; "
          f"$s.WorkingDirectory={q(workdir)}; $s.IconLocation={q(icon + ',0')}; "
          f"$s.Description='Start OBS recording, Killcam and Overwatch'; $s.Save(); Join-Path $d {q(args.name + '.lnk')}")
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    if res.returncode:
        sys.exit(f"Couldn't create the shortcut: {res.stderr.strip()}")
    print(f"Created {res.stdout.strip()}")


def cmd_setup(args) -> None:
    from . import setup

    setup.run(Path(args.videos_dir))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="vod_analyzer", description="Find your deaths in an Overwatch recording and get coaching on them.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, many: bool = False):
        if many:
            p.add_argument("videos", nargs="+", help="One or more recordings (.mp4/.mkv); each gets its own clips folder")
        else:
            p.add_argument("video", help="Path to a recording (.mp4/.mkv) of your own gameplay")
            p.add_argument("--out", help="Output folder (default: output/<video name>)")
        p.add_argument("--hz", type=float, default=2.0, help="Samples per second for detection (default 2)")
        p.add_argument("--threshold", type=float, default=0.15, help="Health box counts as empty below this filled fraction (default 0.15)")
        p.add_argument("--min-dead", type=float, default=5.0, help="Seconds the health bar must stay empty (default 5)")
        p.add_argument("--merge-gap", type=float, default=3.0, help="Merge empty stretches closer than this many seconds (default 3)")
        p.add_argument("--hp-box", help="Health box as x0,y0,x1,y1 frame fractions (default 0.091,0.852,0.110,0.870)")
        p.add_argument("--rescan", action="store_true", help="Ignore the cached scan")

    p_scan = sub.add_parser("scan", help="Detect deaths only (free, local). Use to calibrate.")
    common(p_scan)
    p_scan.set_defaults(func=cmd_scan)

    p_an = sub.add_parser("analyze", help="Detect deaths and get Claude's coaching on each")
    common(p_an)
    p_an.add_argument("--hero"), p_an.add_argument("--role"), p_an.add_argument("--rank")
    p_an.add_argument("--notes", help="Anything Claude should know, e.g. 'working on positioning'")
    p_an.add_argument("--only", help="Comma-separated death numbers to review, e.g. 2,5,7")
    p_an.add_argument("--max-deaths", type=int, help="Review at most this many deaths")
    p_an.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    p_an.add_argument("--frame-width", type=int, default=1280, help="Width of frames sent to Claude (default 1280)")
    p_an.add_argument("--workers", type=int, default=4, help="Parallel Claude requests (default 4)")
    p_an.add_argument("-y", "--yes", action="store_true", help="Skip the cost confirmation")
    p_an.set_defaults(func=cmd_analyze)

    p_clip = sub.add_parser("clip", help="Save a short video clip of each death (free, local)")
    common(p_clip, many=True)
    p_clip.add_argument("--before", type=float, default=15.0, help="Seconds before the death to include (default 15)")
    p_clip.add_argument("--after", type=float, default=2.0, help="Seconds after the death to include, so you see who killed you (default 2)")
    p_clip.add_argument("--clips-dir", default="clips", help="Root folder for clips; each recording gets a subfolder (default: clips)")
    p_clip.add_argument("--max-deaths", type=int, help="Clip at most this many deaths per recording")
    p_clip.add_argument("--keep-unconfirmed", action="store_true", help="Also clip detections without a death banner")
    p_clip.set_defaults(func=cmd_clip, out=None)

    def lib_common(p):
        p.add_argument("--videos-dir", default=str(DEFAULT_VIDEOS_DIR), help=f"Folder of recordings (default: {DEFAULT_VIDEOS_DIR})")
        p.add_argument("--clips-dir", default="clips", help="Where clips and library.json go (default: clips)")
        p.add_argument("--before", type=float, default=15.0, help="Seconds before each death to clip (default 15)")
        p.add_argument("--after", type=float, default=6.0, help="Seconds after the death to include, for the kill cam (default 6)")
        p.add_argument("--no-ai", action="store_true", help="Don't tag map/hero with Claude even if a key is set")

    p_lib = sub.add_parser("library", help="Clip every death in every recording in the OBS folder and tag map/hero")
    lib_common(p_lib)
    p_lib.set_defaults(func=cmd_library)

    p_ui = sub.add_parser("ui", help="Open Killcam, the death library, in your browser (scans for new recordings first)")
    lib_common(p_ui)
    p_ui.add_argument("--port", type=int, default=8765)
    p_ui.add_argument("--no-scan", action="store_true", help="Don't look for new recordings on startup")
    p_ui.add_argument("--no-browser", action="store_true", help="Don't open a browser tab")
    p_ui.add_argument("--rescan-every", type=float, default=30.0,
                      help="Look for new recordings every N seconds while the UI runs; 0 turns it off (default 30)")
    p_ui.set_defaults(func=cmd_ui)

    p_play = sub.add_parser("play", help="Start OBS recording, Killcam and Overwatch; stop recording when Overwatch closes")
    lib_common(p_play)
    p_play.add_argument("--port", type=int, default=8765)
    p_play.add_argument("--no-browser", action="store_true", help="Don't open Killcam in the browser")
    p_play.add_argument("--rescan-every", type=float, default=30.0, help=argparse.SUPPRESS)
    p_play.set_defaults(func=cmd_play)

    p_sc = sub.add_parser("shortcut", help="Put a \"Play Overwatch (Killcam)\" shortcut on the desktop that runs `play`")
    p_sc.add_argument("--name", default="Play Overwatch (Killcam)")
    p_sc.set_defaults(func=cmd_shortcut)

    p_setup = sub.add_parser("setup", help="One-time setup: OBS recording settings, OBS control, game capture, Play shortcut")
    p_setup.add_argument("--videos-dir", default=str(DEFAULT_VIDEOS_DIR), help=argparse.SUPPRESS)
    p_setup.set_defaults(func=cmd_setup)

    args = ap.parse_args(argv)
    args.func(args)
