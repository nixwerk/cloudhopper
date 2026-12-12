"""Semantic prompt_toolkit styles for the CloudHopper TUI."""

from __future__ import annotations

from prompt_toolkit.styles import BaseStyle, Style

_COLOR_STYLES = {
    "app-title": "bold ansicyan",
    "mode-badge": "bold ansiwhite bg:ansiblue",
    "mode-input": "bold ansiblack bg:ansiyellow",
    "separator": "ansibrightblack",
    "muted": "ansibrightblack",
    "key": "bold ansicyan",
    "key-action": "ansibrightblack",
    "pane-active-header": "bold ansiwhite bg:ansiblue",
    "pane-inactive-header": "bold ansibrightblack",
    "selection": "bold ansiwhite bg:ansiblue",
    "marked": "bold ansimagenta",
    "directory": "bold ansicyan",
    "input-border": "ansiyellow",
    "input-label": "bold ansiyellow",
    "input-field": "reverse",
    "input-caret": "bold ansiblack bg:ansiyellow",
    "input-hint": "ansibrightblack",
    "status": "reverse",
    "warning": "bold ansiyellow",
    "error": "bold ansired",
    "success": "bold ansigreen",
    "dialog": "bold ansiwhite bg:ansiblue",
}

_MONOCHROME_STYLES = {
    "app-title": "bold",
    "mode-badge": "reverse",
    "mode-input": "bold reverse",
    "separator": "",
    "muted": "",
    "key": "bold",
    "key-action": "",
    "pane-active-header": "bold reverse",
    "pane-inactive-header": "bold",
    "selection": "bold reverse",
    "marked": "bold",
    "directory": "bold",
    "input-border": "bold",
    "input-label": "bold",
    "input-field": "reverse",
    "input-caret": "bold reverse",
    "input-hint": "",
    "status": "reverse",
    "warning": "bold",
    "error": "bold reverse",
    "success": "bold",
    "dialog": "bold reverse",
}


def build_cloudhopper_style(*, color: bool = True) -> BaseStyle:
    """Build the semantic color or monochrome application style."""
    return Style.from_dict(_COLOR_STYLES if color else _MONOCHROME_STYLES)
