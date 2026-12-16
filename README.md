# Killcam

Killcam is an Overwatch VOD analyzer. It finds every death in a recording of your own gameplay and asks Claude to explain what went wrong, then looks for patterns across the session.

It only reads video files you recorded (OBS, ShadowPlay, etc.). It never touches the game client.

## How it works

1. **Detect (local, free).** OpenCV samples the video twice a second and checks the first segment of your health bar (bottom left of the HUD). While you're alive it's solid white, cyan or orange, even at low health, because health drains from the right. When you die it turns empty and translucent until you respawn. An empty stretch of 5+ seconds counts as a death. Short HUD-less moments (spawn intro) and near-black screens are ignored.
2. **Extract.** 9 frames per death, from 10s before to just after (the death screen usually names the killer).
3. **Review (Claude).** Each death's frames go to Claude Opus 5.5 with vision, which returns a structured review: cause, killer, what happened, the mistake, and what to do instead.
4. **Summarise.** One more call finds recurring patterns and gives you 1-3 focus areas with drills.
5. **Report.** `output/<video>/report.html` shows the frames, the coaching, and a video player at each moment.

## Killcam.exe (no Python needed)

**[Download KillcamSetup.exe](https://github.com/MaxwellLevenson/killcam/releases/latest/download/KillcamSetup.exe)** (latest release) to install Killcam on any Windows 10/11 PC. It holds everything (Python, OpenCV, ffmpeg); no admin rights needed.

1. Run **KillcamSetup.exe**. Windows may say "Windows protected your PC" because Killcam isn't signed: click **More info → Run anyway**. It installs to `%LOCALAPPDATA%\Programs\Killcam`, adds Killcam to the Start menu and (ticked by default) a **Play Overwatch (Killcam)** shortcut to the desktop.
2. At the end, leave **Set up OBS recording for Killcam** ticked. The setup asks before each change and skips what's already done, so it's safe to run again (Start menu → **Killcam setup**):
   - installs OBS Studio (with winget) if it's missing, and opens it once if it has never been set up;
   - sets OBS to record **Fragmented MP4** into a folder Killcam watches (`Videos\OBS`), so deaths show up while you play;
   - turns on OBS control (see "Record from Killcam" below);
   - adds a **Game Capture** source for Overwatch if OBS captures nothing yet;
   - puts a **Play Overwatch (Killcam)** shortcut on the desktop.

   OBS has to be closed while its settings change; the setup offers to close it. OBS's own files are backed up first, as `<file>.killcam-backup`.
3. From then on, double-click **Play Overwatch (Killcam)** instead of Battle.net's or Steam's Play button: OBS starts recording, Killcam starts, and Overwatch launches. Quitting Overwatch stops the recording.

To look at your deaths, open http://127.0.0.1:8765 or start **Killcam** from the Start menu (it starts Killcam and opens the browser, or just opens the browser if Killcam is already running). Killcam reads recordings from `Videos` and from OBS-named recordings one folder down (e.g. `Videos\OBS`). Close its console window to quit.

Clips and caches go to `%LOCALAPPDATA%\Killcam` (clips take a few GB per long session). From a terminal, `Killcam.exe` takes the same commands as `python -m vod_analyzer`, e.g. `Killcam.exe ui --videos-dir D:\Recordings`. AI tagging works if Ollama is installed (see below) or `ANTHROPIC_API_KEY` is set. Reading the rank screen uses Windows' own OCR, which needs the English language pack (there by default on English Windows).

**Updating.** When a new release is out, **Update now** shows at the top of the page (Killcam checks GitHub every 5 minutes; set `KILLCAM_NO_UPDATE_CHECK=1` to turn that off; **What's new** opens the release notes). To check right away, click **↻** next to it, or **Check for updates** in Settings. **Update now** also checks again first, so you always get the newest version. Click it: Killcam downloads the new installer, checks it against the release, closes, installs it with just a progress window, and starts again by itself; the open page reloads on the new version. You can update while OBS is recording and Overwatch is open: only Killcam restarts, the recording carries on, and it still stops by itself when you quit Overwatch if Killcam started it. Deaths during the update show up after it. In a match it warns you first, since the download may cause some lag. Your clips, edits and settings are kept. You can also just run a newer KillcamSetup.exe over the installed one. Hover the Killcam logo to see your version.

**Uninstalling:** Windows Settings → Apps → Killcam. That removes the program, its Start menu entries and the Play shortcut; your clips and library in `%LOCALAPPDATA%\Killcam` stay (delete that folder too if you want them gone). Your OBS recordings are never touched.

**Portable zip, without installing:** [Killcam.zip](https://github.com/MaxwellLevenson/killcam/releases/latest/download/Killcam.zip). Unzip it somewhere permanent (e.g. `C:\Killcam`, not Downloads: the desktop shortcut points there) and double-click **Setup Killcam.cmd**. To update it, close Killcam, then delete the old `Killcam` folder and unzip the new one in its place; or click **Update now**, which moves you to the installed version (with a fresh Play shortcut; delete the old folder afterwards).

**Building and releasing.** `.\packaging\build.ps1` from the repo root writes `dist\Killcam\`, `dist\Killcam.zip` and the installer `dist\KillcamSetup.exe` (`-Dist <folder>` to build elsewhere, e.g. while OBS still runs from an old `dist`). Both include `LICENSE.md` and `THIRD-PARTY-NOTICES.txt` (the licenses of everything bundled, generated by `packaging\notices.py`). The installer needs [Inno Setup](https://jrsoftware.org/isinfo.php) on the build PC (`winget install JRSoftware.InnoSetup`); its script is `packaging\killcam.iss`. To release: bump `__version__` in `vod_analyzer\__init__.py`, then `.\packaging\release.ps1` builds and publishes GitHub release `v<version>` with both files. **Update now** looks for `KillcamSetup.exe` in the latest release, and compares its tag with `__version__`.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
$env:ANTHROPIC_API_KEY = "sk-ant-..."   # from https://platform.claude.com
.\.venv\Scripts\python -m vod_analyzer setup   # OBS settings, OBS control, game capture, Play shortcut (see Killcam.exe above)
```

## Usage

```powershell
# 1. Free: detect deaths and write a calibration chart. Do this first on a new recording setup.
.\.venv\Scripts\python -m vod_analyzer scan "D:\Videos\Overwatch\match.mp4"

# 2. Full analysis. Shows a cost estimate and asks before calling Claude.
.\.venv\Scripts\python -m vod_analyzer analyze "D:\Videos\Overwatch\match.mp4" --hero Ana --role support --rank "Plat 2" --notes "working on positioning"

# Only review some deaths, or cap how many
... analyze match.mp4 --only 3,7,9
... analyze match.mp4 --max-deaths 5
```

### Killcam UI: the death library (every game, grouped)

```powershell
.\run.cmd          # or: .\.venv\Scripts\python -m vod_analyzer ui, from the repo folder
```

`run.cmd` starts it from the repo folder with the project's venv, wherever you run it from (`run.cmd play`, `run.cmd library` and so on run the other commands). If Killcam won't start, the console says why:

- **Already running:** another Killcam is serving `http://127.0.0.1:8765` (often the installed Killcam.exe, or an old terminal). It says which one (installed app or source, version, folder, process id) and how to close it. Or run this one on another port with `--port 8766`.
- **Port taken by another program:** close that program or use `--port`.
- **Missing Python package:** you're using a Python other than the project's venv; it prints the command to use instead.

Opens `http://127.0.0.1:8765` and, in the background, processes every recording in your `Videos` folder (`%USERPROFILE%\Videos`, OBS's default) that it hasn't seen yet. It also looks one folder down (e.g. `Videos\OBS`) for files with OBS's default name (`2026-12-06 18-52-43.mp4`), so other apps' folders there are left alone. Moving or deleting a recording keeps its session, clips and edits; delete its folder in `clips\` to remove it from the library:

- finds each death (health bar + death banner, as below) and cuts a clip from **15s before the death to 6s after it** (the kill cam) into `clips\<recording>\`, plus a thumbnail;
- finds each **VICTORY!** / **DEFEAT** screen, so every session is split into games with a result, including games where you never died. This is free and offline;
- reads your **rank** from the competitive summary screen after each competitive game (the one with the rank emblem and the rank-progress bar): tier and division (e.g. Master 5), progress to the next division and this game's change (measured from the bar), role, modifiers such as Uphill Battle or Reversal, "higher ranked than X%", and the SR of each hero you played. It saves a full-size screenshot of the screen in `clips\<recording>\rank_<seconds>.jpg`. The game's header shows the rank (hover for the details, click for the screenshot), and **Stats** has a rank-over-time chart per role. The text is read with the OCR built into Windows, so it is free and offline. The screen has to be up for a second or two: click Continue right away and it may be missed. Quick Play games have no such screen;
- finds **your hero** for each death without AI. If the rank screen after the game lists a single hero, that's it. Otherwise it matches the ability icons at the bottom right of your HUD against deaths whose hero is already known, from those rank screens and from your own corrections. So **correct the hero once** in the player for each hero you play, and every other death on that hero is recognised automatically on the next pass (within 30 seconds). Deaths on a hero it hasn't learned yet show no hero rather than a guess;
- tags the **map**, and for each death the **hero you were playing** and **who killed you**, with an AI vision model. Tagging only runs while you're **out of a match** (after the VICTORY!/DEFEAT or rank screen, in the menus, or once the recording stops), never during one, and a few deaths at a time so it doesn't hold up live clips. It uses a **local model** if [Ollama](https://ollama.com) is running (free, offline, on your GPU), otherwise Claude if `ANTHROPIC_API_KEY` is set (2 frames per death, about $0.01 a death), otherwise it is skipped and everything else works. The **AI tagging** pill at the top says which one is in use. **Click it to pause tagging** (it turns yellow: "AI tagging paused"), and click again to resume. Pausing stops a run in progress after the death it's on and frees the GPU right away; it stays paused across restarts until you turn it back on. Untagged deaths wait and get tagged once you resume. Local setup, once:

  ```powershell
  winget install Ollama.Ollama
  ollama pull qwen2.5vl:3b        # ~3 GB; fits next to Overwatch on an 8 GB card
  ```

  Ollama then runs in the background; the UI notices it within 10 seconds. Answers are snapped to real hero and map names. The small model's **killer** and **map** are often wrong: check them in the player, or use the 7B model below. It also runs with Overwatch open in the menus, between matches. The model is unloaded from the GPU 20 seconds after its last death, so it never holds VRAM into your next match. To use another vision model, set `OW_LOCAL_MODEL` before starting the UI (e.g. `qwen2.5vl:7b`: better tags, but it needs about 6 GB of free VRAM, so close Overwatch first);
- groups deaths by session (one OBS recording = one session, so you can leave OBS recording across many games), newest first: the latest session on top, and inside it the latest game and the latest death first (games keep their numbers, so the top one may be Game 4). Prev/next in the player follow that order, with filters for hero, map, killer, mistake and result (wins / losses). Recordings with no VICTORY!/DEFEAT found fall back to splitting games wherever the AI-tagged map changes.

**Status at the top:** how many recordings Killcam found (hover for the folders it looks in and the newest files), and what OBS is doing: **OBS closed**, **OBS open, not recording**, or **● OBS recording** (hover for the file). This needs no setup in OBS: Killcam checks whether OBS is running and reads OBS's own log and settings. A yellow line under the filters warns about anything that would stop Killcam seeing your games: OBS recording to a folder Killcam doesn't watch, custom file names in a subfolder, or a recording format that can't be read until the recording stops (live clips need Fragmented MP4).

**Record from Killcam:** the **● Record** button next to the OBS status starts a recording (opening OBS minimized to the tray if it's closed), and **■ Stop recording** stops it. A recording started from Killcam stops by itself a few seconds after Overwatch closes, so the file is finished and gets its final clips.

Stopping, or starting while OBS is already open, uses OBS's built-in WebSocket server. Click **Turn on OBS control** once (in the yellow line under the filters) while OBS is closed: Killcam switches the server on in OBS's settings and uses the password OBS already has, so there's nothing to type. OBS then accepts remote control on port 4455 with that password. To turn it off again, untick Tools → WebSocket Server Settings → Enable WebSocket server in OBS. Your previous OBS setting is kept in `%APPDATA%\obs-studio\plugin_config\obs-websocket\config.json.killcam-backup`.

**Play shortcut:** `python -m vod_analyzer shortcut` (or `Killcam.exe shortcut`) puts a **Play Overwatch (Killcam)** shortcut with Overwatch's icon on your desktop. It runs `play`, which starts the OBS recording, starts Killcam if it isn't running (in a console window), opens Killcam in the browser (`--no-browser` to skip that), and launches Overwatch through Battle.net, or through Steam if that's where you installed it (any Steam library). OBS starts minimized to the tray, so check Killcam's header for "● OBS recording". When Overwatch closes, the recording stops. Use it instead of the Battle.net or Steam Play button.

**Settings** (⚙ at the top) has:
- **Recordings:** every recording in your videos folder with its size, and a checkbox to delete it. OBS recordings are big (several GB an hour) and your clips are small, so once a recording is processed you can delete it and keep its clips, edits and tags. Only recordings Killcam has finished with can be selected: not one OBS is still writing, not one whose live clips are still being finished, and not other videos it never processed. A note warns if some of its deaths aren't AI-tagged yet, since they can't be tagged without the recording. **Select older than N days** and **Select all that can be deleted** help clear space; deleting is permanent (not the Recycle Bin) and frees the space right away. Its scan caches in `output\` go too.
- **AI tagging** on or off (the same as clicking the AI tagging pill).
- **About:** your version, and **Check for updates**.

Click a clip to play it. Move the mouse over the video to show ‹ › arrows at its left and right edges for flipping to the previous / next clip (they fade out after 2 seconds). You can correct or fill in the hero, map, killer and a note, and edits are kept across rescans.

**Player hotkeys**

| Key | Does |
|---|---|
| ← / → | Previous / next clip |
| Space | Play / pause |
| , / . | One frame back / forward |
| [ / ] | Slower / faster (0.1× to 2×); `\` back to 1× |
| R | Replay from 3 seconds before the death |
| K | Kill cam on/off. Off stops the clip exactly at the death |
| L | Loop the clip (with kill cam off, it loops up to the death) |
| 1–9 | Toggle a mistake tag: 1 Out of position, 2 Overextended, 3 Caught alone, 4 Escape used early, 5 No cover, 6 Bad engage, 7 Focused / dove, 8 Got ulted, 9 Unavoidable |
| Esc | Close the player |

The speed, kill cam and loop settings are remembered. Mistake tags show on the clip cards, can be filtered on ("Not tagged yet" finds deaths left to review), and feed the stats.

**Video flickers, is black or stutters?** Open the clip, let the problem happen, then click **Save debug info** at the bottom right of the player. After about 10 to 20 seconds it saves a text file to your downloads to send with a bug report. It checks every frame of the clip and of the same part of the OBS recording, and its **Result** line says where the flicker starts: the OBS recording, Killcam's clip, or playback in the browser. It also lists your browser, graphics card, screen, OBS settings and the relevant lines of OBS's log. Your Windows user folder is left out of paths, and nothing is sent anywhere. Make it before deleting the recording, and outside a match, or the recording can't be checked.

**Stats** (toggle at the top): your win–loss record, deaths per game (also split into wins and losses), the median time between deaths within a game, how many deaths you've tagged, bar lists of your mistakes, who kills you, the hero you were playing and the map, and a table of sessions with each game's deaths. The filters apply to the stats too, e.g. pick a hero to see only those deaths. New recordings are picked up automatically every 30 seconds (`--rescan-every 0` turns this off), and "Scan for new recordings" starts a scan right away. A recording OBS is still writing is processed live if OBS records to **Fragmented MP4** or MKV (Settings → Output → Recording Format): while it records, the UI checks it every second and only reads what OBS has added, so a death shows up a few seconds after it happens, in a session marked **Live**. Live clips appear right away as a quick copy (it may start a second or so early); once the kill cam after the death is recorded, the clip is re-encoded at 720p (about 10 seconds, at low priority so the game comes first), which plays smoothly while you're still in the match. Every clip is recut exactly, at full quality, once you stop recording. For the shortest delay, set OBS's recording **Keyframe Interval** to 1s (Settings → Output → Advanced → Recording): OBS writes the file in keyframe-sized chunks, so the default (about 4s) adds that much delay. A plain MP4 can't be read until recording stops, so it is skipped until then.

**Never while you're in a match:** with Overwatch running, older recordings are only scanned in the menus. Killcam knows you're in a match from the recording OBS is writing (your HUD seen in the last 45 seconds, no VICTORY!/DEFEAT since). If Overwatch is running but isn't being recorded, it can't tell the menus from a match, so it waits until you quit. A long recording is scanned in 20-second slices, saved after each one, so a match starting mid-scan stops it within a few seconds (plus up to one slice) and it carries on from there later. The recording you're playing in is always processed live, so new deaths still show up during a match.

Recordings processed before results and ranks were detected are caught up in the background, newest first, but only while you're out of a match (it pauses as soon as one starts). It reads about 13× faster than real time, so a 2-hour session takes about 10 minutes; the results and ranks appear as each recording finishes.

Everything is stored in `clips\library.json`. If it is lost, the next scan rebuilds it from the caches and reuses the clips already in `clips\` instead of cutting them again; hand edits and AI tags can't be rebuilt, so back the file up if you care about them. `python -m vod_analyzer library` does the same processing without the UI. Options for both: `--videos-dir`, `--before 15`, `--after 6`, `--no-ai`.

### Death clips (free, no Claude)

```powershell
# Clip 15s before each death (+2s after, to see the killer) into clips\<recording name>\
.\.venv\Scripts\python -m vod_analyzer clip "$env:USERPROFILE\Videos\match.mp4"

# Several recordings at once: one folder per recording
.\.venv\Scripts\python -m vod_analyzer clip (Get-ChildItem "$env:USERPROFILE\Videos\*.mp4")

# Different window
... clip match.mp4 --before 20 --after 4
```

`clip` only keeps deaths where the "YOU WERE ELIMINATED BY" / "YOU HAVE DIED" banner shows up, so hero select, the scoreboard and victory/defeat screens are skipped, and it dates each death by the banner (to within ~0.1s). Clips are re-encoded to H.264 with audio so they start on the exact frame, and take a few seconds each. ffmpeg comes from the `imageio-ffmpeg` package, so there's nothing else to install.

The scan is cached in `output/<video>/scan.npz`, so re-running `analyze` with different options skips the slow part.

Cost is roughly $0.08-0.10 per death at the default `--effort medium` with 1280px frames. `--frame-width 960` lowers it, and `--effort high` makes the reviews more thorough but costs more.

## Calibrating detection

Open `output/<video>/timeline.png` after a `scan`. The grey line is how filled the health bar is, the red line is the "empty" threshold, and shaded areas are detected deaths. Compare against when you actually died:

| Symptom | Fix |
|---|---|
| Nothing detected, grey line near 0 the whole match | The health box is in the wrong place: you changed the HUD scale, or the recording isn't 16:9. Set `--hp-box` (below) |
| A death missed | Lower `--min-dead` (e.g. `3`) or raise `--threshold` (e.g. `0.25`) |
| False deaths (e.g. HUD hidden during cutscenes) | Raise `--min-dead` |
| One death split into two | Raise `--merge-gap` |
| Two quick deaths merged into one | Lower `--merge-gap` |

`--hp-box x0,y0,x1,y1` is the box over the first two health segments, as fractions of the frame width and height. The default `0.091,0.852,0.110,0.870` fits a 16:9 recording at the default HUD scale; it's resolution independent. To find your own, screenshot a frame and divide the pixel coordinates of those two segments by the frame width and height.

Claude also flags reviews where the frames don't show a real death (`possibly not a death` in the report).

## Tests

```powershell
.\.venv\Scripts\python -m tests.test_detect
.\.venv\Scripts\python -m tests.test_debug
```

Builds a synthetic video with two grey "death" stretches and a black fade, and checks the detector finds exactly the two deaths. `test_debug` does the same for the debug report's flicker check.

## License

Killcam is under the [PolyForm Strict License 1.0.0](LICENSE.md): free for any noncommercial use (personal use, hobby projects, study, and noncommercial organizations), but you may not sell it or use it commercially, redistribute it, or share changed versions. For commercial use, ask the author for a separate license.

`Killcam.zip` also contains third-party software under its own licenses (Python, OpenCV, NumPy, FFmpeg and others), listed with their license texts in `THIRD-PARTY-NOTICES.txt` next to `Killcam.exe`. Those licenses, not Killcam's, apply to those parts.

## Ideas / backlog

- Auto-open each new live death on a second monitor while you wait to respawn.
- "Why did I die?" button in the player that runs the `analyze` coaching on one death.
- Cross-session pattern summary from your tags, notes and killers (one Claude call).
- Montage export: join the deaths matching the current filters into one video.
- Bookmark hotkey during a game to clip moments that aren't deaths.
- Automatic disk cleanup: delete raw recordings N days after they're clipped (deleting them by hand is in Settings).
- Learn hero / killer tags from your own labels (HUD icons, kill-banner portrait) instead of Claude: free, instant, works live.
- Track a rank-up / rank-down screen as its own event (not verified yet what those screens look like).
- Read the kill feed to detect fights as well as deaths.
- Browser caching of clips (revalidated, since live clips are recut under the same name). Thumbnails are already cached.
- Scan very long recordings without blocking live mode: a full scan of a 10-hour recording holds up live passes for about an hour.

## Feature log

### 0.1.7 (2026-12-15)

- 2026-12-15: **Update now** works while OBS is recording and Overwatch is open, without restarting either; the recording still stops by itself when Overwatch closes.
- 2026-12-15: New versions are noticed within 5 minutes instead of 6 hours; **↻** and Settings → **Check for updates** check right away, and **Update now** always installs the newest version.
- 2026-12-15: Fixed mistake tags going to the wrong death, and Next skipping one, when tagging with the "Not tagged yet" filter on.

### 0.1.6 (2026-12-15)

- 2026-12-15: **Save debug info** in the player: a text file for reporting flickering, black or stuttering video, which checks whether the problem is in the recording, the clip or the browser.

### 0.1.5 (2026-12-13)

- 2026-12-13: Overwatch installed through Steam is found, and the Play shortcut launches it through Steam.
- 2026-12-13: Fixed clips cut while a recording is still going playing black video with sound.
- 2026-12-12: Updated the Killcam browser tab icon with a skull and a play button.
- 2026-12-12: Clips cut during a match are re-encoded at 720p once complete, so they play without the video freezing while the audio runs on.
- 2026-12-12: Fixed the player showing black instead of the clip (broken since Settings was added).
- 2026-12-12: Starting Killcam says why it can't start (another Killcam already running, port taken, wrong Python) instead of seeming to start while an old copy keeps answering. New `run.cmd` launcher for running from source.

### 0.1.4 (2026-12-08)

- 2026-12-08: **Settings** (⚙): delete old recordings and keep their clips, AI tagging switch, version.
- 2026-12-08: Windows installer (KillcamSetup.exe) with Start menu entries, uninstall, and one-click **Update now** in the page.
- 2026-12-08: OBS and Battle.net started from Killcam.exe no longer load DLLs from Killcam's folder (which locked it, so it couldn't be updated).
- 2026-12-08: Killcam.exe shows **Update available** when a newer release is on GitHub; README has update steps. Hover the logo for your version.
- 2026-12-08: Inside each session, the latest game and the latest death now come first.
- 2026-12-08: Click the **AI tagging** pill to pause or resume tagging; pausing stops a run in progress and frees the GPU.
- 2026-12-08: Player: ‹ › arrows at the sides of the video for the previous / next clip, shown while the mouse moves.
- 2026-12-08: Deaths with a quick respawn where you held Tab (dark scoreboard) while dead are no longer missed, and one death can no longer be counted twice. Every recording is checked again once.
- 2026-12-08: No more `[mov,mp4,...] partial file` lines in the console while a recording is still being written.
- 2026-12-08: Battle.net and Overwatch are found wherever they're installed (any drive or folder), not only in `C:\Program Files (x86)`.

### 0.1.3 and earlier

- 2026-12-07: Older recordings are never scanned while you're in a match, only in the menus or after you quit; long scans work in 20-second slices so live clips keep coming.
- 2026-12-07: OBS/game messages (e.g. "Overwatch closed: Recording stopped.") stay in the page log for 10 minutes instead of being cleared by the next scan.
- 2026-12-07: The Play shortcut (`play`) now opens Killcam in the browser too.
- 2026-12-07: Setup script (`Setup Killcam.cmd` / `Killcam.exe setup` / `python -m vod_analyzer setup`): installs and configures OBS for Killcam, turns on OBS control, adds a game capture and makes the Play shortcut.
- 2026-12-07: Licensed under PolyForm Strict 1.0.0 (noncommercial use only); Killcam.zip includes the licenses of all bundled software.
- 2026-12-07: Record / Stop recording in OBS from Killcam (one-time "Turn on OBS control"); `play` command and a desktop "Play Overwatch (Killcam)" shortcut that starts OBS recording, Killcam and Overwatch, and stops the recording when Overwatch closes.
- 2026-12-07: Header shows how many recordings were found and whether OBS is closed, open or recording, with warnings when OBS records somewhere or in a format Killcam can't follow.
- 2026-12-07: Killcam.exe: a one-folder Windows build (`packaging\build.ps1`) that runs without Python; double-click to open the UI, data in `%LOCALAPPDATA%\Killcam`.
- 2026-12-07: The app is now called Killcam (page title, header, startup message). Commands are unchanged: `python -m vod_analyzer ui`.

- 2026-12-07: Recordings in a subfolder of Videos (e.g. `Videos\OBS`) are found; moving or deleting a recording no longer drops its session; a lost library is rebuilt without re-cutting clips; the page only re-downloads the library when it changed and keeps thumbnails cached across redraws; a finished scan is no longer lost when Windows briefly locks its cache file.
- 2026-12-06: Your hero recognised from the HUD ability icons, learned from rank screens and your corrections; local model no longer stalls on empty answers.
- 2026-12-06: Local tags limited to real hero/map names; your hero is taken from the game's rank screen.
- 2026-12-06: Local tagging defaults to qwen2.5vl:3b and unloads from the GPU 20s after use, so it fits next to Overwatch.
- 2026-12-06: Rank tracking from the competitive summary screen: screenshot, tier/division, progress and change, role, hero SR; rank badge on games and a rank chart in Stats.
- 2026-12-06: Local AI tagging with Ollama (preferred over Claude when running), only while you're out of a match.
- 2026-12-06: VICTORY!/DEFEAT now found at every scan sample instead of only near "no HUD" stretches (it missed most games); older recordings are caught up in the background while not recording.
- 2026-12-06: Wins and losses: VICTORY!/DEFEAT screens split sessions into games with results; result filter.
- 2026-12-06: Mistake tags on keys 1–9, shown on cards and filterable.
- 2026-12-06: Stats view: W–L, deaths per game (wins vs losses), time between deaths, mistakes, killers, heroes, maps, sessions table.
- 2026-12-06: Player controls: frame step, speed, replay before death, loop, kill cam (clips now run 6s past the death).
- 2026-12-06: AI tagging waits until you're out of a match.
- 2026-12-06: Live recordings checked every second; deaths show up a few seconds after they happen (1s OBS keyframes recommended).
- 2026-12-06: Live processing of recordings OBS is still writing (Fragmented MP4 / MKV).
- 2026-12-06: Auto-rescan every 30s; page hot-reloads when `ui.html` changes; clip links (`#clip=<session>/<n>`).
- 2026-12-06: Near-fullscreen player with a slim details strip; favicon.
