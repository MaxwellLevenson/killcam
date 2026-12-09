"""Killcam (Overwatch VOD analyzer): find deaths in your recordings and get coaching from Claude."""

import os

# This build's version. Bump it for each release and tag the release v<version>: the packaged
# app compares it with GitHub's latest release to show "Update available" (see update.py).
__version__ = "0.1.4"


def _quiet_ffmpeg() -> None:
    """Silence the FFmpeg inside OpenCV. Reading a recording OBS is still writing makes it print
    "[mov,mp4,...] stream 1, offset 0x...: partial file" at the unfinished end: harmless, since the
    next pass reads further. Set OPENCV_FFMPEG_LOGLEVEL yourself (e.g. 24) to see its messages again.

    OpenCV's FFmpeg plugin is a MinGW build that reads the variable through msvcrt.dll, whose copy
    of the environment is taken at process start, so os.environ alone doesn't reach it."""
    if "OPENCV_FFMPEG_LOGLEVEL" in os.environ:
        return
    os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
    try:
        import ctypes

        ctypes.cdll.msvcrt._putenv(b"OPENCV_FFMPEG_LOGLEVEL=-8")
    except (OSError, AttributeError):  # not Windows
        pass


_quiet_ffmpeg()
