# Agent notes

Killcam, an Overwatch death reviewer: finds deaths in OBS recordings, clips them, and serves a local
review UI (`python -m vod_analyzer ui`, http://127.0.0.1:8765). Python package in
`vod_analyzer/`, single-page UI in `vod_analyzer/ui.html`.

## Keep the README current

- Every user-facing feature, command, option, hotkey or setting goes in `README.md`
  in the same change that adds it. Describe what it does and how to use it, not how it is built.
- Changing or removing a feature: update or delete its README text too. The README
  describes the app as it is now.
- Log each change in the **Feature log** at the end of `README.md`: one line,
  newest first, `YYYY-MM-DD: what changed`.
- The **Feature log** is the changelog. When pushing changes for a new release, update it first:
  check that every user-facing change since the last release has a line, and put a
  `### <version> (YYYY-MM-DD)` heading above those lines, matching `__version__`. After
  `release.ps1` publishes, put the same lines in the GitHub release notes
  (`gh release edit v<version> --notes-file <file>`): the app's **What's new** link opens them.
- Ideas not built yet go in **Ideas / backlog** in `README.md`. Move an item out of the
  backlog when it is built.

## Working on the code

- Run the UI from the repo root: `.\.venv\Scripts\python -m vod_analyzer ui`. It writes
  `clips\` and `output\` relative to the working directory.
- Edits to `ui.html` reload open pages by themselves. Edits to Python files need a
  restart of the UI server.
- Detector test: `.\.venv\Scripts\python -m tests.test_detect` (no pytest installed).
  Debug report test: `.\.venv\Scripts\python -m tests.test_debug`.
- Recordings live in `%USERPROFILE%\Videos` (and `Videos\OBS`) (OBS, Fragmented MP4). Treat them as read-only.
- Caches: `output\<recording>\scan.npz` (health-bar scan plus VICTORY!/DEFEAT/summary-screen
  scores `res_*`), `output\<recording>\confirmed.json` (death-banner checks),
  `output\<recording>\ranks.json` (rank-screen reads), `clips\library.json` (deaths, results,
  ranks, AI tags, hand edits). Bump `SCAN_VERSION` in `cli.py` when `detect.frame_stats`
  changes, `RANKS_VERSION` in `library.py` when `rank.read_rank` changes.
- Packaged exe: `.\packaging\build.ps1` (PyInstaller, one folder) builds `dist\Killcam\Killcam.exe`;
  entry point `packaging\killcam.py`. New data files next to the code (like `ui.html`, `assets\`,
  `ocr.ps1`) must be added to the `--add-data` list there. The exe keeps its data in `%LOCALAPPDATA%\Killcam`.
- License: PolyForm Strict 1.0.0 (`LICENSE.md`). Don't add GPL/AGPL Python dependencies: they'd be
  bundled into Killcam.exe and conflict with it (ffmpeg is fine: it runs as a separate program). The
  build writes `THIRD-PARTY-NOTICES.txt` from `requirements.txt`, so new dependencies are covered.
- Tagging: `tagger_local.py` (Ollama, preferred) or `tagger.py` (Claude). It only runs out of a match.
