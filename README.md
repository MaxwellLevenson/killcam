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

**[Download Killcam.zip](https://github.com/MaxwellLevenson/killcam/releases/latest/download/Killcam.zip)** (latest release) to run Killcam on any Windows 10/11 PC. It holds everything (Python, OpenCV, ffmpeg) in one folder, about 290 MB unpacked:

1. Unzip it anywhere, open the `Killcam` folder and double-click **Killcam.exe**.
2. Windows may say "Windows protected your PC" because the exe isn't signed: click **More info → Run anyway**.
3. A console window opens and the death library opens in the browser. It reads recordings from `Videos` and from OBS-named recordings one folder down (e.g. `Videos\OBS`). Close the console window to quit. Double-clicking again while it runs just opens the browser.

Clips and caches go to `%LOCALAPPDATA%\Killcam` (clips take a few GB per long session). From a terminal, the exe takes the same commands as `python -m vod_analyzer`, e.g. `Killcam.exe ui --videos-dir D:\Recordings`. AI tagging works if Ollama is installed (see below) or `ANTHROPIC_API_KEY` is set. Reading the rank screen uses Windows' own OCR, which needs the English language pack (there by default on English Windows).

To build it: `.\packaging\build.ps1` from the repo root writes `dist\Killcam\` and `dist\Killcam.zip`.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
$env:ANTHROPIC_API_KEY = "sk-ant-..."   # from https://platform.claude.com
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
.\.venv\Scripts\python -m vod_analyzer ui
```

Opens `http://127.0.0.1:8765` and, in the background, processes every recording in your `Videos` folder (`%USERPROFILE%\Videos`, OBS's default) that it hasn't seen yet. It also looks one folder down (e.g. `Videos\OBS`) for files with OBS's default name (`2026-12-06 18-52-43.mp4`), so other apps' folders there are left alone. Moving or deleting a recording keeps its session, clips and edits; delete its folder in `clips\` to remove it from the library:

- finds each death (health bar + death banner, as below) and cuts a clip from **15s before the death to 6s after it** (the kill cam) into `clips\<recording>\`, plus a thumbnail;
- finds each **VICTORY!** / **DEFEAT** screen, so every session is split into games with a result, including games where you never died. This is free and offline;
- reads your **rank** from the competitive summary screen after each competitive game (the one with the rank emblem and the rank-progress bar): tier and division (e.g. Master 5), progress to the next division and this game's change (measured from the bar), role, modifiers such as Uphill Battle or Reversal, "higher ranked than X%", and the SR of each hero you played. It saves a full-size screenshot of the screen in `clips\<recording>\rank_<seconds>.jpg`. The game's header shows the rank (hover for the details, click for the screenshot), and **Stats** has a rank-over-time chart per role. The text is read with the OCR built into Windows, so it is free and offline. The screen has to be up for a second or two: click Continue right away and it may be missed. Quick Play games have no such screen;
- finds **your hero** for each death without AI. If the rank screen after the game lists a single hero, that's it. Otherwise it matches the ability icons at the bottom right of your HUD against deaths whose hero is already known, from those rank screens and from your own corrections. So **correct the hero once** in the player for each hero you play, and every other death on that hero is recognised automatically on the next pass (within 30 seconds). Deaths on a hero it hasn't learned yet show no hero rather than a guess;
- tags the **map**, and for each death the **hero you were playing** and **who killed you**, with an AI vision model. Tagging only runs while you're **out of a match** (after the VICTORY!/DEFEAT or rank screen, in the menus, or once the recording stops), never during one, and a few deaths at a time so it doesn't hold up live clips. It uses a **local model** if [Ollama](https://ollama.com) is running (free, offline, on your GPU), otherwise Claude if `ANTHROPIC_API_KEY` is set (2 frames per death, about $0.01 a death), otherwise it is skipped and everything else works. The pill at the top says which one is in use. Local setup, once:

  ```powershell
  winget install Ollama.Ollama
  ollama pull qwen2.5vl:3b        # ~3 GB; fits next to Overwatch on an 8 GB card
  ```

  Ollama then runs in the background; the UI notices it within 10 seconds. Answers are snapped to real hero and map names. The small model's **killer** and **map** are often wrong: check them in the player, or use the 7B model below. It also runs with Overwatch open in the menus, between matches. The model is unloaded from the GPU 20 seconds after its last death, so it never holds VRAM into your next match. To use another vision model, set `OW_LOCAL_MODEL` before starting the UI (e.g. `qwen2.5vl:7b`: better tags, but it needs about 6 GB of free VRAM, so close Overwatch first);
- groups deaths by session (one OBS recording = one session, so you can leave OBS recording across many games), newest first, with filters for hero, map, killer, mistake and result (wins / losses). Recordings with no VICTORY!/DEFEAT found fall back to splitting games wherever the AI-tagged map changes.

Click a clip to play it. You can correct or fill in the hero, map, killer and a note, and edits are kept across rescans.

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

**Stats** (toggle at the top): your win–loss record, deaths per game (also split into wins and losses), the median time between deaths within a game, how many deaths you've tagged, bar lists of your mistakes, who kills you, the hero you were playing and the map, and a table of sessions with each game's deaths. The filters apply to the stats too, e.g. pick a hero to see only those deaths. New recordings are picked up automatically every 30 seconds (`--rescan-every 0` turns this off), and "Scan for new recordings" starts a scan right away. A recording OBS is still writing is processed live if OBS records to **Fragmented MP4** or MKV (Settings → Output → Recording Format): while it records, the UI checks it every second and only reads what OBS has added, so a death shows up a few seconds after it happens, in a session marked **Live**. Live clips are cut fast (they may start a second or so early) and recut exactly once you stop recording. For the shortest delay, set OBS's recording **Keyframe Interval** to 1s (Settings → Output → Advanced → Recording): OBS writes the file in keyframe-sized chunks, so the default (about 4s) adds that much delay. A plain MP4 can't be read until recording stops, so it is skipped until then.

Recordings processed before results and ranks were detected are caught up in the background, newest first, but only while OBS isn't recording (it pauses as soon as a recording starts). It reads about 13× faster than real time, so a 2-hour session takes about 10 minutes; the results and ranks appear as each recording finishes.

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
```

Builds a synthetic video with two grey "death" stretches and a black fade, and checks the detector finds exactly the two deaths.

## Ideas / backlog

- Auto-open each new live death on a second monitor while you wait to respawn.
- "Why did I die?" button in the player that runs the `analyze` coaching on one death.
- Cross-session pattern summary from your tags, notes and killers (one Claude call).
- Montage export: join the deaths matching the current filters into one video.
- Bookmark hotkey during a game to clip moments that aren't deaths.
- Disk cleanup: delete raw recordings N days after they're clipped, show disk use.
- Learn hero / killer tags from your own labels (HUD icons, kill-banner portrait) instead of Claude: free, instant, works live.
- Track a rank-up / rank-down screen as its own event (not verified yet what those screens look like).
- Read the kill feed to detect fights as well as deaths.
- Browser caching of clips (revalidated, since live clips are recut under the same name). Thumbnails are already cached.
- Scan very long recordings without blocking live mode: a full scan of a 10-hour recording holds up live passes for about an hour.

## Feature log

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
