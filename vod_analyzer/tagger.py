"""Tag each death's map, hero and killer with Claude vision (one call per batch of deaths in a session).

Only used when an Anthropic API key is set. Per death we send two frames:
  - 2s before: your HUD (hero abilities, weapon, your team-bar portrait) and the map scenery
  - just after: the "YOU WERE ELIMINATED BY <name>" banner and the kill feed
Cost is roughly 2,000-2,500 input tokens per death (about $0.01 with Opus 5.5).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from .coach import _jpeg_b64
from .video import fmt_time, grab_frames

MODEL = "claude-opus-5-5"
FRAME_WIDTH = 1280
OFFSETS = (-2.0, 0.6)


class DeathTag(BaseModel):
    death: int = Field(description="Death number as given in the prompt.")
    hero: str = Field(description="Official name of the hero the player was playing, e.g. 'Zenyatta', 'Soldier: 76'. 'unknown' if unsure.")
    map: str = Field(description="Official Overwatch 2 map name for this death, e.g. 'Ilios', 'King's Row'. 'unknown' if unsure.")
    killed_by: str = Field(description="Enemy hero that got the final blow (hero name, not player name), or 'unknown'.")
    summary: str = Field(description="At most 10 words on how the player died, e.g. 'Booped off the Well ledge by Lúcio'.")
    confidence: Literal["low", "medium", "high"]


class GameTags(BaseModel):
    map: str = Field(description="The map most of these deaths happened on.")  # kept for older library entries
    mode: str = Field(description="Game mode if identifiable (Control, Escort, Hybrid, Push, Flashpoint, Clash), else 'unknown'.")
    deaths: list[DeathTag]


SYSTEM = """You label Overwatch 2 gameplay recorded from the player's own first-person view.

For each death you get two frames: one about 2s before the death and one just after it.

Hero: the player's name is on the nameplate at the bottom left of the HUD. When the team bar is shown at the top left, their hero is the portrait above that same name. The team bar is often hidden, so rely mainly on the first-person weapon/hands and the ability icons at the bottom right. Players can switch heroes between deaths, so judge each death separately.
Map: identify it from the scenery and architecture for each death separately. Use the official map name. A recording is a whole play session and usually spans several matches on different maps, so do not assume consecutive deaths share a map.
Killer: the banner under the crosshair reads "YOU WERE ELIMINATED BY <player name>". Map that player name to a hero using the enemy team bar (top right) or the kill-feed entry (top right) that shows the killer's portrait next to the player's name. Report the hero, not the player name. Write 'environment' for a fall or knockback death with no named killer.

Use 'unknown' rather than guessing, and lower your confidence when the frames are unclear."""


def tag_game(video: Path, death_times: list[float]) -> GameTags:
    content: list[dict] = []
    for n, t in enumerate(death_times, start=1):
        frames = grab_frames(video, [t + o for o in OFFSETS], max_width=FRAME_WIDTH)
        for ft, f in frames:
            content.append({"type": "text", "text": f"Death {n} (video time {fmt_time(t)}), frame at {ft - t:+.1f}s"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg_b64(f)}})
    content.append({"type": "text", "text": f"Label all {len(death_times)} deaths, numbered as above."})

    client = anthropic.Anthropic()
    resp = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low"},
        system=SYSTEM,
        messages=[{"role": "user", "content": content}],
        output_format=GameTags,
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined (request id {resp._request_id})")
    if resp.parsed_output is None:
        raise RuntimeError(f"No structured output (stop_reason={resp.stop_reason})")
    return resp.parsed_output
