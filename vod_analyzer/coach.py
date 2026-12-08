"""Send frames around each death to Claude and get structured coaching back."""

from __future__ import annotations

import base64
import json
from typing import Literal

import anthropic
import cv2
import numpy as np
from pydantic import BaseModel, Field

from .video import fmt_time

MODEL = "claude-opus-5-5"
# Seconds relative to the death at which frames are sent. The last one lands on
# the death screen, which usually shows who killed you.
FRAME_OFFSETS = [-10.0, -8.0, -6.0, -4.5, -3.0, -2.0, -1.0, -0.25, 0.75]

Cause = Literal[
    "positioning",
    "caught_out_alone",
    "flanked",
    "overextended",
    "out_of_cover",
    "focus_fired",
    "enemy_ultimate",
    "cooldown_misuse",
    "lost_duel",
    "environmental",
    "unclear",
]


class DeathReview(BaseModel):
    is_real_death: bool = Field(description="False if these frames do not show the player dying (menu, replay, spectating, detector misfire).")
    killed_by: str = Field(description="Enemy hero(es) responsible, or 'unknown' if not visible.")
    cause: Cause
    what_happened: str = Field(description="2-4 sentences describing the lead-up, grounded only in what is visible.")
    mistake: str = Field(description="The main decision or mechanical error the player made, or 'none apparent'.")
    do_instead: str = Field(description="One concrete, actionable alternative.")
    confidence: Literal["low", "medium", "high"]


class FocusArea(BaseModel):
    title: str
    why: str = Field(description="Which deaths show this, by number.")
    drill: str = Field(description="A specific practice exercise or in-game habit.")


class SessionSummary(BaseModel):
    overall: str = Field(description="2-3 sentence read on this session.")
    patterns: list[str]
    focus_areas: list[FocusArea] = Field(description="Top 1-3 things to work on, most important first.")


SYSTEM = """You are an experienced Overwatch 2 coach reviewing a player's own recorded gameplay (first-person POV).
You are given frames from the seconds before one of their deaths, each labelled with its offset from the moment of death. The last frame is usually the death screen, which may show the killer.

Ground every claim in what is visible in the frames: HUD (health, ultimate charge, cooldowns), kill feed, teammates' and enemies' positions, cover, high ground and sightlines. Frames are seconds apart, so say when you are inferring what happened in between. If something cannot be determined, say so and lower your confidence rather than guessing.
Coach the decision, not the outcome: focus on what the player could control. Keep advice specific to their hero and role when you can identify them."""

SUMMARY_SYSTEM = """You are an experienced Overwatch 2 coach. You will receive per-death reviews from one recorded session of a player's gameplay.
Find recurring patterns across deaths (not one-offs) and pick the few highest-leverage things for this player to practise next. Cite death numbers as evidence. Be direct and specific."""


def _jpeg_b64(frame: np.ndarray) -> str:
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise RuntimeError("JPEG encode failed")
    return base64.standard_b64encode(buf.tobytes()).decode("ascii")


def player_context(hero: str | None, role: str | None, rank: str | None, notes: str | None) -> str:
    parts = [f"Hero: {hero}" if hero else None, f"Role: {role}" if role else None,
             f"Rank: {rank}" if rank else None, f"Player notes: {notes}" if notes else None]
    parts = [p for p in parts if p]
    return "\n".join(parts) if parts else "No player context given; infer hero and role from the HUD."


class Coach:
    def __init__(self, effort: str = "medium"):
        self.client = anthropic.Anthropic()
        self.effort = effort

    def _parse(self, system: str, content: list[dict], schema: type[BaseModel]) -> BaseModel:
        resp = self.client.beta.messages.parse(
            model=MODEL,
            max_tokens=16000,
            # Server-side fallback: if a safety classifier declines, the API
            # retries on a fallback model inside the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": self.effort},
            system=system,
            messages=[{"role": "user", "content": content}],
            output_format=schema,
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError(f"Claude declined this request (request id {resp._request_id}).")
        if resp.stop_reason == "max_tokens" or resp.parsed_output is None:
            raise RuntimeError(f"No structured output returned (stop_reason={resp.stop_reason}).")
        return resp.parsed_output

    def review_death(self, number: int, death_t: float, frames: list[tuple[float, np.ndarray]], context: str) -> DeathReview:
        content: list[dict] = []
        for t, frame in frames:
            content.append({"type": "text", "text": f"Frame at {t - death_t:+.2f}s (video time {fmt_time(t)})"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg_b64(frame)}})
        content.append({"type": "text", "text": f"{context}\n\nThis is death #{number}. Review it."})
        return self._parse(SYSTEM, content, DeathReview)

    def summarize(self, reviews: dict[int, DeathReview], context: str) -> SessionSummary:
        payload = {str(n): r.model_dump() for n, r in sorted(reviews.items()) if r.is_real_death}
        text = f"{context}\n\nPer-death reviews (keyed by death number):\n{json.dumps(payload, indent=2)}"
        return self._parse(SUMMARY_SYSTEM, [{"type": "text", "text": text}], SessionSummary)


def estimate_cost(n_deaths: int, frame_w: int, frame_h: int) -> float:
    """Rough USD estimate: image tokens ~ w*h/750, Opus 5.5 at $4 / $20 per MTok."""
    per_image = frame_w * frame_h / 750
    input_tokens = n_deaths * (len(FRAME_OFFSETS) * (per_image + 30) + 600) + 2000
    output_tokens = n_deaths * 2500 + 3000
    return input_tokens * 4e-6 + output_tokens * 20e-6
