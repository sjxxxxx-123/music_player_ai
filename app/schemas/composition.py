from __future__ import annotations

from pydantic import BaseModel, Field


class CompositionProgressionItem(BaseModel):
    name: str
    style: str
    mood: str
    section: str
    progression: list[str] = Field(default_factory=list)
    roman_numerals: list[str] = Field(default_factory=list)
    tempo_range: str | None = None
    feel: str | None = None
    description: str
    arrangement_tip: str | None = None


class CompositionProgressionResponse(BaseModel):
    items: list[CompositionProgressionItem] = Field(default_factory=list)


class CompositionDemoAnalysisResponse(BaseModel):
    conversation_id: str
    filename: str
    format: str
    key_signature: str | None = None
    mode: str | None = None
    time_signature: str | None = None
    tempo_bpm: float | None = None
    measure_count: int | None = None
    note_count: int = 0
    pitch_range: str | None = None
    top_pitches: list[str] = Field(default_factory=list)
    top_intervals: list[str] = Field(default_factory=list)
    primary_chords: list[str] = Field(default_factory=list)
    roman_numerals: list[str] = Field(default_factory=list)
    instruments: list[str] = Field(default_factory=list)
    analysis_markdown: str
    suggested_progressions: list[CompositionProgressionItem] = Field(default_factory=list)
    conversation_kb_id: int | None = None
    conversation_kb_ingested: bool = False
    document_id: int | None = None
