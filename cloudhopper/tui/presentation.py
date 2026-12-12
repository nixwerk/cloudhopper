"""Data-only presentation models shared by the TUI renderers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PaneRow:
    style: str
    text: str


@dataclass(frozen=True)
class InputPrompt:
    label: str
    value: str
    secret: bool = False
    placeholder: str = ""
    enter_action: str = "accept"
    hint: str | None = None
