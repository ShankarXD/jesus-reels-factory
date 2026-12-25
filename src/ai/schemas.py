"""The exact JSON shapes the language model must return. Shared by every LLM provider."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Voice = Literal["man", "woman", "boy", "girl", "old_man", "old_woman"]
Camera = Literal["push_in", "pull_out", "orbit_left", "orbit_right", "crane_up", "crane_down", "drift"]
Shot = Literal["wide", "medium", "close"]
Beat = Literal["hook", "conflict", "build", "payoff", "ending"]
Mood = Literal["tender", "tense", "sorrowful", "hopeful"]
Sfx = Literal["wind", "rain", "thunder", "fire", "crowd", "water", "footsteps", "door", "birds", "heartbeat", "chime", "coins"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Character(Strict):
    key: str = Field(description="lowercase_id, never 'jesus' or 'narrator'")
    name: str
    role: str
    visual_dna: str = Field(description="30-50 words of fixed appearance: age, skin, hair, face, build, one exact outfit with colors. No mood, no pose")
    personality: str
    relationships: str
    voice: Voice


class Location(Strict):
    key: str
    description: str = Field(description="25-40 words of fixed visual detail: architecture, materials, landmarks, palette")


class PartOutline(Strict):
    title: str
    outline: str = Field(description="3-4 sentences: what changes in this part")
    ending: str = Field(description="the cliffhanger, or the resolution for the final part")


class SeriesPlan(Strict):
    title: str
    premise: str
    moral: str
    characters: list[Character]
    locations: list[Location]
    parts: list[PartOutline]


class Line(Strict):
    speaker: str = Field(description="jesus or a character key (or narrator, in narrated stories only)")
    text: str
    emotion: str = Field(description="how it is spoken, 1-4 words")


class Scene(Strict):
    beat: Beat = Field(description="which step of the story arc this shot belongs to. In order: hook (scene 1 only), conflict, build, payoff, ending")
    shot: Shot
    same_picture_as: int = Field(description="0 for a new picture, or the 1-based number of an EARLIER scene whose picture is shown again (same person, place and expression)")
    visual: str = Field(description="45-70 words. One frozen, readable moment: who is where, body language, facial expression, key object, light, foreground and background. "
                        "In medium and close shots one face is large, front or three-quarter view, lips gently closed, eyes and mouth not covered by anything")
    motion: str = Field(description="one sentence: what moves if this were a 5-second shot")
    location: str = Field(description="location key")
    time_of_day: str
    characters: list[str] = Field(description="keys of everyone visible, 'jesus' included when present. At most 3")
    camera: Camera
    mood: Mood
    sfx: list[Sfx] = Field(description="0-2 sounds")
    lines: list[Line] = Field(description="spoken lines of this shot, all by one speaker in dialogue stories. Empty for a silent shot")
    silence_after: float = Field(description="0 to 1.2 seconds of silence after the lines. For a shot without lines: its whole length, 1.2 to 3.0 seconds")
    key_scene: bool = Field(description="true for the opening and the emotional peak only")


class BibleUpdate(Strict):
    events: list[str]
    current_conflict: str
    important_objects: list[str]
    open_questions: list[str]
    resolved_questions: list[str]
    future_hints: list[str]


class EpisodeScript(Strict):
    title: str
    hooks: list[str] = Field(description="3 different versions of the very first spoken line, max 14 words each. Each must lead into scene 2 without other changes")
    new_characters: list[Character] = Field(description="only people not already in the story bible")
    new_locations: list[Location]
    scenes: list[Scene]
    summary: str = Field(description="4-5 factual sentences for the writer of the next part")
    lesson: str = Field(description="one plain sentence")
    cover_text: str = Field(description="2-6 words for the cover and the first two seconds: the open question of the story in plain words, no spoiler, no clickbait")
    caption: str = Field(description="1-2 sentences. The first 8 words must make someone want to watch. No hashtags, no part number, no emojis")
    question: str = Field(description="one honest question to viewers about their own life that this story raises, max 14 words. Never ask for likes, shares, tags or 'amen'")
    hashtags: list[str] = Field(description="3-5 specific hashtags")
    bible: BibleUpdate


class Review(Strict):
    story_score: int = Field(description="0-10: hook, tension, twist, satisfying ending or cliffhanger, clarity on first viewing")
    continuity_score: int = Field(description="0-10: agrees with the story bible in facts, names, looks, personalities")
    faith_score: int = Field(description="0-10: Jesus is portrayed respectfully and in character with the Gospels; no invented scripture or doctrine presented as fact")
    clarity_score: int = Field(description="0-10: after the first line alone, does a stranger know who this is, what is happening and what can be lost? Is every later line understood on first hearing?")
    twist_score: int = Field(description="0-10: does a late reveal truly flip what the first line made us believe, fairly and memorably? For a part that is not the last: is the cliffhanger a shock?")
    dialogue_score: int = Field(description="0-10: sounds like real people talking: specific, imperfect, no speeches, no therapy-speak, no greeting-card lines")
    issues: list[str] = Field(description="specific problems with the fix for each. Empty if none")
