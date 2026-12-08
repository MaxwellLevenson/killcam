"""Writes THIRD-PARTY-NOTICES.txt for Killcam.exe: the licenses of everything bundled with it
(Python, the Python packages from requirements.txt and their dependencies, including
OpenCV's own third-party components, and ffmpeg). Run by packaging/build.ps1:

    python packaging/notices.py dist/Killcam/THIRD-PARTY-NOTICES.txt
"""

import importlib.metadata as md
import subprocess
import sys
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
LICENSE_WORDS = ("license", "licence", "copying", "notice", "authors")


def bundled() -> list[md.Distribution]:
    """requirements.txt plus everything they depend on (extras left out, markers evaluated)."""
    env = default_environment()
    todo = [Requirement(l).name for l in (ROOT / "requirements.txt").read_text().splitlines() if l.strip() and not l.startswith("#")]
    seen: dict[str, md.Distribution] = {}
    while todo:
        name = todo.pop().lower().replace("_", "-")
        if name in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        seen[name] = dist
        for r in dist.requires or []:
            req = Requirement(r)
            if req.marker is None or req.marker.evaluate({**env, "extra": ""}):
                todo.append(req.name)
    return sorted(seen.values(), key=lambda d: d.metadata["Name"].lower())


def license_texts(dist: md.Distribution) -> list[tuple[str, str]]:
    out = []
    for f in dist.files or []:
        name = Path(str(f)).name.lower()
        in_meta = ".dist-info" in str(f)
        if any(w in name for w in LICENSE_WORDS) and (in_meta or "licenses" in str(f).lower()) and not name.endswith(".py"):
            p = Path(dist.locate_file(f))
            if p.is_file():
                out.append((str(f), p.read_text(encoding="utf-8", errors="replace")))
    return out


def main(dest: Path) -> None:
    rule = "=" * 78
    parts = [
        "Killcam bundles the third-party software below. Each part is under its own license, reproduced here.",
        "Killcam itself is under the PolyForm Strict License 1.0.0 (see LICENSE.md); that license does not apply",
        "to these parts.\n",
    ]

    # Python
    pylic = Path(sys.base_prefix) / "LICENSE.txt"
    parts += [rule, f"Python {sys.version.split()[0]} (PSF License)", rule,
              pylic.read_text(encoding="utf-8", errors="replace") if pylic.is_file() else "See https://docs.python.org/3/license.html"]

    # Python packages
    for dist in bundled():
        m = dist.metadata
        lic = m.get("License-Expression") or (m.get("License") or "").splitlines()[0:1] or ["see below"]
        lic = lic if isinstance(lic, str) else lic[0]
        parts += [rule, f"{m['Name']} {dist.version} ({lic})", m.get("Home-page") or "", rule]
        texts = license_texts(dist)
        parts += [f"--- {n} ---\n{t}" for n, t in texts] or [f"License: {lic}"]

    # (OpenCV's own bundled components, including its LGPL ffmpeg DLL, are in its
    # LICENSE-3RD-PARTY.txt above.)

    # ffmpeg executable (GPL-3.0), run by Killcam as a separate program to cut clips
    import imageio_ffmpeg

    exe = imageio_ffmpeg.get_ffmpeg_exe()
    ver = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True).stdout.splitlines()[0]
    number = ver.split()[2].split("-")[0]
    parts += [rule, f"FFmpeg ({Path(exe).name}): GNU General Public License version 3", rule,
              f"{ver}\n",
              "Killcam includes an unmodified FFmpeg executable, provided by the imageio-ffmpeg package from the",
              "\"essentials\" build at https://www.gyan.dev/ffmpeg/builds/ (mirrored at https://github.com/GyanD/codexffmpeg).",
              "Killcam runs it as a separate program; it is not part of Killcam's own code.\n",
              "Source code:",
              f"  FFmpeg {number}: https://ffmpeg.org/releases/ffmpeg-{number}.tar.xz",
              "  The build's configuration and the versions of the libraries it includes are listed at",
              "  https://www.gyan.dev/ffmpeg/builds/ (each library links to its source). On request to the Killcam",
              "  author (https://github.com/MaxwellLevenson/killcam/issues), the corresponding source for this",
              "  build will be provided for at least three years from the release that contains it.\n",
              (ROOT / "packaging" / "licenses" / "GPL-3.0.txt").read_text(encoding="utf-8")]

    dest.write_text("\n".join(parts), encoding="utf-8")
    print(f"Wrote {dest} ({dest.stat().st_size // 1024} KB, {len(bundled())} Python packages)")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
