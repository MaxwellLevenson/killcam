"""Render the analysis as a self-contained HTML page next to the frames."""

from __future__ import annotations

from html import escape
from pathlib import Path

from .coach import DeathReview, SessionSummary
from .detect import Death
from .video import fmt_time

CSS = """
:root { color-scheme: light dark; --bg:#f6f6f4; --card:#fff; --ink:#1d1d1f; --muted:#6b6b70; --line:#e3e3e0; --accent:#e8742a; }
@media (prefers-color-scheme: dark) { :root { --bg:#141416; --card:#1d1d20; --ink:#ececec; --muted:#9a9aa0; --line:#2c2c30; } }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 1100px; margin: 0 auto; padding: 32px 20px 80px; }
h1 { font-size: 26px; margin: 0 0 4px; } h2 { font-size: 19px; margin: 0 0 10px; }
.muted { color: var(--muted); }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 20px; margin: 18px 0; }
.focus { border-left: 3px solid var(--accent); padding-left: 12px; margin: 12px 0; }
.chips { display:flex; gap:8px; flex-wrap:wrap; margin: 6px 0 12px; }
.chip { font-size:12px; padding:2px 9px; border-radius:99px; border:1px solid var(--line); color:var(--muted); }
.frames { display:grid; grid-template-columns: repeat(auto-fill, minmax(190px, 1fr)); gap:6px; margin: 12px 0; }
.frames figure { margin:0; } .frames img { width:100%; border-radius:6px; display:block; cursor: zoom-in; }
.frames figcaption { font-size:12px; color:var(--muted); text-align:center; }
video { width:100%; max-height: 420px; border-radius:8px; background:#000; }
dl { display:grid; grid-template-columns: 130px 1fr; gap:6px 14px; margin: 8px 0; } dt { color:var(--muted); }
.error { color: #c0392b; }
.dim { opacity: .55; }
img.timeline { width:100%; border-radius:8px; border:1px solid var(--line); background:#fff; }
"""


def render(out_dir: Path, video: Path, deaths: list[Death], frames: dict[int, list[tuple[float, str]]],
           reviews: dict[int, DeathReview], errors: dict[int, str], summary: SessionSummary | None,
           context: str) -> Path:
    video_uri = video.resolve().as_uri()
    h: list[str] = [f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    f"<title>VOD review: {escape(video.name)}</title><style>{CSS}</style></head><body><main>"]
    h.append(f"<h1>VOD review</h1><p class='muted'>{escape(video.name)} · {len(deaths)} deaths detected · {escape(context).replace(chr(10), ' · ')}</p>")

    if summary:
        h.append("<section class='card'><h2>Session summary</h2>")
        h.append(f"<p>{escape(summary.overall)}</p>")
        for f in summary.focus_areas:
            h.append(f"<div class='focus'><strong>{escape(f.title)}</strong><br>{escape(f.why)}<br><span class='muted'>Drill:</span> {escape(f.drill)}</div>")
        if summary.patterns:
            h.append("<h3>Patterns</h3><ul>" + "".join(f"<li>{escape(p)}</li>" for p in summary.patterns) + "</ul>")
        h.append("</section>")

    if (out_dir / "timeline.png").exists():
        h.append("<section class='card'><h2>Timeline</h2><img class='timeline' src='timeline.png' alt='Saturation over time with detected deaths shaded'></section>")

    for d in deaths:
        r = reviews.get(d.index)
        dim = " dim" if r and not r.is_real_death else ""
        h.append(f"<section class='card{dim}' id='death-{d.index}'><h2>Death {d.index} · {fmt_time(d.t)}</h2>")
        if r:
            h.append("<div class='chips'>" + "".join(f"<span class='chip'>{escape(c)}</span>" for c in (
                r.cause.replace("_", " "), f"killed by {r.killed_by}", f"{r.confidence} confidence",
                *([] if r.is_real_death else ["possibly not a death"]))) + "</div>")
            h.append(f"<dl><dt>What happened</dt><dd>{escape(r.what_happened)}</dd>"
                     f"<dt>Mistake</dt><dd>{escape(r.mistake)}</dd>"
                     f"<dt>Do instead</dt><dd>{escape(r.do_instead)}</dd></dl>")
        elif d.index in errors:
            h.append(f"<p class='error'>Review failed: {escape(errors[d.index])}</p>")
        h.append("<div class='frames'>")
        for t, rel in frames.get(d.index, []):
            h.append(f"<figure><a href='{escape(rel)}' target='_blank'><img loading='lazy' src='{escape(rel)}' alt=''></a>"
                     f"<figcaption>{t - d.t:+.1f}s</figcaption></figure>")
        h.append("</div>")
        start = max(0.0, d.t - 12)
        h.append(f"<video controls preload='none' src='{escape(video_uri)}#t={start:.1f}'></video></section>")

    h.append("</main></body></html>")
    path = out_dir / "report.html"
    path.write_text("".join(h), encoding="utf-8")
    return path
