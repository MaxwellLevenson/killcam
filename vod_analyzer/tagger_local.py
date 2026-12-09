"""Tag deaths with a local vision model through Ollama (https://ollama.com): free, offline.

Same fields as tagger.py (hero, map, killer, short summary), one request per death with
the same two frames. Runs on your GPU, so the library only calls it while you're out of
a match (see library.build).

Setup: install Ollama, then `ollama pull qwen2.5vl:3b`. Another vision model can be
picked with the OW_LOCAL_MODEL environment variable (e.g. qwen2.5vl:7b, better but needs
about 6 GB of free VRAM, more than an 8 GB card has spare with Overwatch open).

A small model invents names, so answers are snapped to the closest real hero or map
("unknown" if none is close). Your own hero mostly comes from hero_id (HUD icons) or the
rank screen instead; see library._heroes.

The model is unloaded from the GPU 20 seconds after its last request (keep_alive), so
it never sits in VRAM into the next match.
Ollama's address comes from OLLAMA_HOST (default http://127.0.0.1:11434).
"""

from __future__ import annotations

import difflib
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from .coach import _jpeg_b64
from .tagger import OFFSETS, DeathTag, GameTags
from .video import grab_frames

MODEL = os.environ.get("OW_LOCAL_MODEL", "qwen2.5vl:3b")
KEEP_ALIVE = "20s"
HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not HOST.startswith("http"):
    HOST = "http://" + HOST
FRAME_WIDTH = 1024

# A hero or map released after these lists were written comes back as "unknown": add it here.
HEROES = ["Ana", "Ashe", "Baptiste", "Bastion", "Brigitte", "Cassidy", "D.Va", "Doomfist", "Echo", "Freja",
          "Genji", "Hanzo", "Hazard", "Illari", "Junker Queen", "Junkrat", "Juno", "Kiriko", "Lifeweaver", "Lúcio",
          "Mauga", "Mei", "Mercy", "Moira", "Orisa", "Pharah", "Ramattra", "Reaper", "Reinhardt", "Roadhog",
          "Sigma", "Sojourn", "Soldier: 76", "Sombra", "Symmetra", "Torbjörn", "Tracer", "Vendetta", "Venture",
          "Widowmaker", "Winston", "Wrecking Ball", "Wuyang", "Zarya", "Zenyatta"]
MAPS = ["Aatlis", "Antarctic Peninsula", "Blizzard World", "Busan", "Circuit Royal", "Colosseo", "Dorado",
        "Eichenwalde", "Esperança", "Hanaoka", "Havana", "Hollywood", "Ilios", "Junkertown", "King's Row",
        "Lijiang Tower", "Midtown", "Nepal", "New Junk City", "New Queen Street", "Numbani", "Oasis", "Paraíso",
        "Rialto", "Route 66", "Runasapi", "Samoa", "Shambali Monastery", "Suravasa", "Throne of Anubis",
        "Watchpoint: Gibraltar"]

PROMPT = """These are two frames from an Overwatch 2 recording, from the player's own first-person view:
the first about 2 seconds before the player dies, the second just after (the kill cam or death screen).

hero: the hero the PLAYER is playing. Tell it from the weapon and hands in view and the ability icons
at the bottom right of the HUD.{hint}
killed_by: the HERO that killed the player. Use the hero portrait on the "eliminated by" banner or the
kill feed at the top right. Always a hero name, never a player name; "unknown" if you can't see it.
map: the map, from the scenery. "unknown" if unsure; don't guess.
summary: one short sentence on how the player died.
confidence: high, medium or low.
Answer with JSON only. Use 1 for the death number."""


def _post(path: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(HOST + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def available() -> bool:
    """True if Ollama is running and has the model pulled."""
    try:
        with urllib.request.urlopen(HOST + "/api/tags", timeout=1.5) as r:
            names = {m["name"] for m in json.loads(r.read()).get("models", [])}
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return MODEL in names or f"{MODEL}:latest" in names


def _snap(name: str, choices: list[str]) -> str:
    """The real name closest to the model's answer, or "unknown". (Not a JSON-schema enum:
    Ollama's grammar engine sometimes fails on enums and returns an empty answer.)"""
    if not name:
        return "unknown"
    low = {c.lower(): c for c in choices}
    n = name.strip().lower()
    if n in low:
        return low[n]
    hit = difflib.get_close_matches(n, list(low), n=1, cutoff=0.75)
    return low[hit[0]] if hit else "unknown"


def tag_death(video: Path, t: float, heroes_played: list[str] | None = None) -> DeathTag:
    """`heroes_played`: heroes the rank screen after this game lists, if known."""
    frames = grab_frames(video, [t + o for o in OFFSETS], max_width=FRAME_WIDTH)
    played = [h for h in (heroes_played or []) if h in HEROES]
    hint = f" The player played {' or '.join(played)} this game, so it is one of those." if played else ""
    try:
        resp = _post("/api/chat", {
            "model": MODEL, "stream": False, "format": DeathTag.model_json_schema(), "keep_alive": KEEP_ALIVE,
            "options": {"temperature": 0},
            "messages": [{"role": "user", "content": PROMPT.format(hint=hint),
                          "images": [_jpeg_b64(f) for _, f in frames]}],
        }, timeout=300)
        tag = DeathTag.model_validate_json(resp["message"]["content"])
    except ValueError:  # empty or broken answer: record it as unknown rather than retry forever
        return DeathTag(death=1, hero="unknown", map="unknown", killed_by="unknown",
                        summary="The local model gave no answer for this death.", confidence="low")
    return tag.model_copy(update={"hero": _snap(tag.hero, played or HEROES),
                                  "killed_by": _snap(tag.killed_by, HEROES), "map": _snap(tag.map, MAPS)})


def unload() -> None:
    """Free the GPU now instead of after KEEP_ALIVE (tagging was just paused)."""
    try:
        _post("/api/generate", {"model": MODEL, "keep_alive": 0}, timeout=10)
    except (OSError, ValueError, urllib.error.URLError):
        pass


def tag_game(video: Path, death_times: list[float], heroes: list[list[str]] | None = None,
             stop: Callable[[], bool] | None = None) -> GameTags:
    """Same shape as tagger.tag_game: one DeathTag per death, numbered from 1.
    `heroes`: per death, the heroes played that game (from the rank screen), if known.
    `stop()` returning True ends it before the next death (fewer tags come back)."""
    tags = []
    for n, t in enumerate(death_times, start=1):
        if stop and stop():
            break
        tag = tag_death(video, t, heroes[n - 1] if heroes else None)
        tags.append(tag.model_copy(update={"death": n}))
    maps = [x.map for x in tags if x.map and x.map != "unknown"]
    return GameTags(map=max(set(maps), key=maps.count) if maps else "unknown", mode="unknown", deaths=tags)
