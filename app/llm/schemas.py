"""Pydantic models for every LLM step's JSON output."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..comic import BACKGROUNDS

Expression = Literal["neutral", "happy", "laughing", "angry", "shocked", "sad", "smug", "sleepy"]
Pose = Literal["standing", "pointing", "facepalm"]
Position = Literal["left", "center", "right"]
Facing = Literal["left", "right"]
Scene = Literal[tuple(BACKGROUNDS)]  # type: ignore[valid-type]


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ------------------------------------------------------------------ planner
class Beat(_M):
    panel: int = Field(ge=1, le=6)
    what_happens: str = Field(min_length=3, max_length=500)
    characters: list[int] = Field(default_factory=list, max_length=4)
    joke: str = Field(default="", max_length=300)


class PlannerOutput(_M):
    title: str = Field(min_length=2, max_length=60)
    main_member_id: int | None = None
    main_plot: str = Field(min_length=3, max_length=500)
    returning_gag: str | None = Field(default=None, max_length=200)
    skipped_members_treatment: str | None = Field(default=None, max_length=400)
    beats: list[Beat] = Field(min_length=4, max_length=6)
    cliffhanger: str = Field(min_length=3, max_length=220)
    next_week_directions: list[str] | None = None

    @field_validator("next_week_directions")
    @classmethod
    def _two_directions(cls, v):
        if v is None or len(v) == 0:
            return None
        if len(v) != 2:
            raise ValueError("next_week_directions must have exactly 2 options")
        for d in v:
            if not (3 <= len(d) <= 160):
                raise ValueError("each direction must be 3-160 characters")
        return v


# ------------------------------------------------------------------ writer
class PanelCharacter(_M):
    member_id: int
    expression: Expression = "neutral"
    pose: Pose = "standing"
    position: Position = "center"
    facing: Facing | None = None


class Bubble(_M):
    speaker_member_id: int | None = None
    text: str = Field(min_length=1, max_length=90)
    kind: Literal["speech", "thought", "shout"] = "speech"


class PanelOut(_M):
    scene: Scene
    characters: list[PanelCharacter] = Field(default_factory=list, max_length=4)
    bubbles: list[Bubble] = Field(default_factory=list, max_length=3)
    caption: str | None = Field(default=None, max_length=120)
    photo_answer_id: int | None = None
    sfx: str | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def _speakers_present(self):
        ids = [c.member_id for c in self.characters]
        if len(ids) != len(set(ids)):
            raise ValueError("a character appears twice in the same panel")
        for b in self.bubbles:
            if b.speaker_member_id is not None and b.speaker_member_id not in ids:
                raise ValueError(
                    f"bubble speaker {b.speaker_member_id} is not in the panel's characters; "
                    "add them to characters or set speaker_member_id to null for an off-screen voice"
                )
        if not self.bubbles and not self.caption:
            raise ValueError("every panel needs at least one bubble or a caption")
        return self


class WriterOutput(_M):
    title: str = Field(min_length=2, max_length=60)
    panels: list[PanelOut] = Field(min_length=4, max_length=6)
    cliffhanger: str = Field(min_length=3, max_length=220)


class SinglePanelOutput(_M):
    panel: PanelOut


# ------------------------------------------------------------------ safety
class Violation(_M):
    panel: int | None = None
    rule: str = Field(min_length=1, max_length=120)
    member_id: int | None = None
    explanation: str = Field(default="", max_length=500)


class SafetyOutput(_M):
    passed: bool
    violations: list[Violation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self):
        if not self.passed and not self.violations:
            raise ValueError("passed is false but no violations were listed")
        if self.passed and self.violations:
            # be conservative: any listed violation means fail
            self.passed = False
        return self


# ------------------------------------------------------------------ memory
class RunningGag(_M):
    key: str = Field(min_length=2, max_length=50)
    description: str = Field(min_length=3, max_length=240)
    member_ids: list[int] = Field(default_factory=list)
    times_used: int = Field(default=1, ge=0)
    last_used_episode: int | None = None

    @field_validator("key")
    @classmethod
    def _slug(cls, v: str) -> str:
        return re.sub(r"[^a-z0-9_]+", "_", v.lower()).strip("_") or "gag"


class CharacterNote(_M):
    member_id: int
    notes: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("notes")
    @classmethod
    def _short(cls, v: list[str]) -> list[str]:
        return [n[:160] for n in v if n.strip()]


class SeasonArc(_M):
    premise: str = Field(default="", max_length=400)
    stage: str = Field(default="", max_length=200)
    progress: list[str] = Field(default_factory=list, max_length=12)


class MemoryUpdateOutput(_M):
    episode_summary: str = Field(min_length=10, max_length=700)
    running_gags: list[RunningGag] = Field(default_factory=list, max_length=10)
    character_notes: list[CharacterNote] = Field(default_factory=list)
    season_arc: SeasonArc = Field(default_factory=SeasonArc)
    gags_used: list[str] = Field(default_factory=list)

    @field_validator("episode_summary")
    @classmethod
    def _three_sentences(cls, v: str) -> str:
        n = len([s for s in re.split(r"(?<=[.!?])\s+", v.strip()) if s])
        if n > 4:
            raise ValueError(f"episode_summary must be about 3 sentences, got {n}")
        return v
