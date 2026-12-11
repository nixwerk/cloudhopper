"""Responsive dual-pane prompt_toolkit application."""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from typing import Literal

from prompt_toolkit import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from cloudhopper import __version__
from cloudhopper.backends.browser import BrowserService
from cloudhopper.backends.rclone import RcloneError, RcloneRunner
from cloudhopper.config import AppConfig
from cloudhopper.models import Entry, Location, TransferPlan, parse_location

Mode = Literal["go", "confirm", "help", "transfer"] | None


@dataclass
class PaneState:
    location: Location
    entries: list[Entry] = field(default_factory=list)
    cursor: int = 0
    marked: set[str] = field(default_factory=set)
    loading: bool = False
    error: str | None = None

    @property
    def current(self) -> Entry | None:
        if not self.entries:
            return None
        self.cursor = max(0, min(self.cursor, len(self.entries) - 1))
        return self.entries[self.cursor]


class CloudHopperTUI:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.rclone = RcloneRunner(config.rclone_executable, config.rclone_config)
        self.browser = BrowserService(self.rclone)
        self.known_remotes: set[str] = set()
        self.left = PaneState(Location.local(config.left))
        self.right = PaneState(Location.local(config.right))
        self.active_index = 0
        self.status = "Ready"
        self.mode: Mode = None
        self.go_buffer = ""
        self.pending_entries: list[Entry] = []
        self.pending_source: Location | None = None
        self.pending_destination: Location | None = None
        self._control = FormattedTextControl(self._render)
        self._window = Window(
            content=self._control, wrap_lines=False, always_hide_cursor=True
        )
        self._bindings = self._build_bindings()
        self.application: Application[None] = Application(
            layout=Layout(self._window),
            key_bindings=self._bindings,
            full_screen=True,
            mouse_support=False,
            refresh_interval=0.5,
        )

    @property
    def active(self) -> PaneState:
        return self.left if self.active_index == 0 else self.right

    @property
    def other(self) -> PaneState:
        return self.right if self.active_index == 0 else self.left

    def _build_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        go_mode = Condition(lambda: self.mode == "go")
        confirm_mode = Condition(lambda: self.mode == "confirm")
        help_mode = Condition(lambda: self.mode == "help")

        @kb.add("c-c")
        def _ctrl_c(event) -> None:  # type: ignore[no-untyped-def]
            event.app.exit()

        @kb.add("q", filter=normal)
        def _quit(event) -> None:  # type: ignore[no-untyped-def]
            event.app.exit()

        @kb.add("tab", filter=normal)
        def _tab(event) -> None:  # type: ignore[no-untyped-def]
            self.active_index = 1 - self.active_index
            event.app.invalidate()

        @kb.add("up", filter=normal)
        @kb.add("k", filter=normal)
        def _up(event) -> None:  # type: ignore[no-untyped-def]
            self.active.cursor = max(0, self.active.cursor - 1)
            event.app.invalidate()

        @kb.add("down", filter=normal)
        @kb.add("j", filter=normal)
        def _down(event) -> None:  # type: ignore[no-untyped-def]
            if self.active.entries:
                self.active.cursor = min(
                    len(self.active.entries) - 1, self.active.cursor + 1
                )
            event.app.invalidate()

        @kb.add("enter", filter=normal)
        def _enter(event) -> None:  # type: ignore[no-untyped-def]
            entry = self.active.current
            if entry is not None and entry.is_dir:
                self.active.location = self.active.location.child(entry.name)
                self.active.cursor = 0
                self.active.marked.clear()
                event.app.create_background_task(self._load(self.active))

        @kb.add("backspace", filter=normal)
        @kb.add("h", filter=normal)
        def _parent(event) -> None:  # type: ignore[no-untyped-def]
            self.active.location = self.active.location.parent()
            self.active.cursor = 0
            self.active.marked.clear()
            event.app.create_background_task(self._load(self.active))

        @kb.add(" ", filter=normal)
        def _mark(event) -> None:  # type: ignore[no-untyped-def]
            entry = self.active.current
            if entry is None:
                return
            if entry.name in self.active.marked:
                self.active.marked.remove(entry.name)
            else:
                self.active.marked.add(entry.name)
            if self.active.cursor < len(self.active.entries) - 1:
                self.active.cursor += 1
            event.app.invalidate()

        @kb.add("r", filter=normal)
        def _refresh(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._load(self.active))

        @kb.add("g", filter=normal)
        def _go(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "go"
            self.go_buffer = self.active.location.display
            event.app.invalidate()

        @kb.add("c", filter=normal)
        @kb.add("f5", filter=normal)
        def _copy(event) -> None:  # type: ignore[no-untyped-def]
            selected = [
                entry
                for entry in self.active.entries
                if entry.name in self.active.marked
            ]
            if not selected and self.active.current is not None:
                selected = [self.active.current]
            if not selected:
                self.status = "Nothing selected"
                event.app.invalidate()
                return
            self.pending_entries = selected
            self.pending_source = self.active.location
            self.pending_destination = self.other.location
            self.mode = "confirm"
            event.app.invalidate()

        @kb.add("?", filter=normal)
        def _help(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "help"
            event.app.invalidate()

        @kb.add("escape", filter=go_mode)
        def _go_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            self.status = "Go cancelled"
            event.app.invalidate()

        @kb.add("backspace", filter=go_mode)
        def _go_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.go_buffer = self.go_buffer[:-1]
            event.app.invalidate()

        @kb.add("enter", filter=go_mode)
        def _go_enter(event) -> None:  # type: ignore[no-untyped-def]
            try:
                location = parse_location(self.go_buffer, self.known_remotes)
            except ValueError as exc:
                self.status = str(exc)
                event.app.invalidate()
                return
            self.active.location = location
            self.active.cursor = 0
            self.active.marked.clear()
            self.mode = None
            event.app.create_background_task(self._load(self.active))

        @kb.add(Keys.Any, filter=go_mode)
        def _go_text(event) -> None:  # type: ignore[no-untyped-def]
            data = event.data
            if data and data.isprintable():
                self.go_buffer += data
                event.app.invalidate()

        @kb.add("y", filter=confirm_mode)
        def _copy_yes(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "transfer"
            event.app.create_background_task(self._execute_pending_copy())
            event.app.invalidate()

        @kb.add("n", filter=confirm_mode)
        @kb.add("escape", filter=confirm_mode)
        def _copy_no(event) -> None:  # type: ignore[no-untyped-def]
            self._clear_pending()
            self.mode = None
            self.status = "Copy cancelled"
            event.app.invalidate()

        @kb.add(Keys.Any, filter=help_mode)
        @kb.add("escape", filter=help_mode)
        def _help_close(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        return kb

    async def _discover_remotes(self) -> None:
        try:
            self.known_remotes = set(await self.rclone.list_remotes())
        except Exception:
            self.known_remotes = set()

    async def _load(self, pane: PaneState) -> None:
        pane.loading = True
        pane.error = None
        self.application.invalidate()
        try:
            pane.entries = await self.browser.list_entries(pane.location)
            pane.cursor = min(pane.cursor, max(0, len(pane.entries) - 1))
            pane.marked.intersection_update(entry.name for entry in pane.entries)
            self.status = (
                f"Loaded {len(pane.entries)} entries from {pane.location.display}"
            )
        except Exception as exc:
            pane.entries = []
            pane.cursor = 0
            pane.error = str(exc)
            self.status = f"Error: {exc}"
        finally:
            pane.loading = False
            self.application.invalidate()

    async def _execute_pending_copy(self) -> None:
        selected = list(self.pending_entries)
        source_root = self.pending_source
        destination_root = self.pending_destination
        if not selected or source_root is None or destination_root is None:
            self.status = "Copy plan disappeared"
            self.mode = None
            self._clear_pending()
            self.application.invalidate()
            return
        try:
            for index, entry in enumerate(selected, start=1):
                plan = TransferPlan(
                    source=source_root.child(entry.name),
                    destination=destination_root.child(entry.name),
                    is_dir=entry.is_dir,
                )
                self.status = f"[{index}/{len(selected)}] {plan.summary}"
                self.application.invalidate()
                await self.rclone.copy(plan, status_callback=self._set_status)
            self.status = f"Copy completed: {len(selected)} item(s)"
            self.active.marked.clear()
            await self._load(self.other)
        except RcloneError as exc:
            self.status = f"Copy failed: {exc}"
        finally:
            self._clear_pending()
            self.mode = None
            self.application.invalidate()

    def _clear_pending(self) -> None:
        self.pending_entries = []
        self.pending_source = None
        self.pending_destination = None

    def _set_status(self, text: str) -> None:
        # rclone's own stats/log line is displayed verbatim; no synthetic ETA/progress.
        self.status = text[-180:]
        self.application.invalidate()

    def _render(self) -> FormattedText:
        width = shutil.get_terminal_size((100, 24)).columns
        narrow = width < 90
        fragments: list[tuple[str, str]] = []
        fragments.append(("class:title", f" CloudHopper {__version__}  "))
        fragments.append(
            ("", "Tab panes | g go | Space mark | c/F5 copy | ? help | q quit\n")
        )
        fragments.append(("", "─" * max(20, width - 1) + "\n"))

        if narrow:
            label = "LEFT" if self.active_index == 0 else "RIGHT"
            fragments.extend(
                self._render_pane(self.active, label, max(24, width - 2), active=True)
            )
            fragments.append(("", f"\nOther: {self.other.location.display}\n"))
        else:
            half = max(32, (width - 3) // 2)
            left_lines = self._pane_lines(
                self.left, "LEFT", half, self.active_index == 0
            )
            right_lines = self._pane_lines(
                self.right, "RIGHT", half, self.active_index == 1
            )
            count = max(len(left_lines), len(right_lines))
            for index in range(count):
                left = left_lines[index] if index < len(left_lines) else ""
                right = right_lines[index] if index < len(right_lines) else ""
                fragments.append(("", f"{left:<{half}} │ {right:<{half}}\n"))

        fragments.append(("", "─" * max(20, width - 1) + "\n"))
        fragments.extend(self._modal_fragments(width))
        fragments.append(("class:status", f" {self.status[: max(20, width - 2)]}"))
        return FormattedText(fragments)

    def _modal_fragments(self, width: int) -> list[tuple[str, str]]:
        if self.mode == "go":
            remotes = ", ".join(sorted(self.known_remotes)) or "none"
            return [
                (
                    "class:dialog",
                    self._truncate(f" Go to [{remotes}]: {self.go_buffer}", width - 1)
                    + "\n",
                ),
                ("", " Enter accept | Esc cancel\n"),
            ]
        if self.mode == "confirm":
            destination = (
                self.pending_destination.display if self.pending_destination else "?"
            )
            names = ", ".join(entry.name for entry in self.pending_entries[:5])
            if len(self.pending_entries) > 5:
                names += f", +{len(self.pending_entries) - 5} more"
            return [
                (
                    "class:dialog",
                    self._truncate(f" COPY -> {destination}: {names}", width - 1)
                    + "\n",
                ),
                (
                    "",
                    " Existing destination files may be overwritten. y=yes | n/Esc=no\n",
                ),
            ]
        if self.mode == "help":
            return [
                (
                    "class:dialog",
                    " Keys: j/k or arrows navigate | Enter open | h parent | Tab pane | Space mark\n",
                ),
                (
                    "",
                    " g go | c/F5 review+copy | r refresh | q quit | any key closes help\n",
                ),
            ]
        if self.mode == "transfer":
            return [
                (
                    "class:dialog",
                    " Transfer running; rclone status below. Ctrl-C exits CloudHopper.\n",
                )
            ]
        return []

    def _render_pane(
        self, pane: PaneState, label: str, width: int, active: bool
    ) -> list[tuple[str, str]]:
        return [
            ("", line + "\n") for line in self._pane_lines(pane, label, width, active)
        ]

    def _pane_lines(
        self, pane: PaneState, label: str, width: int, active: bool
    ) -> list[str]:
        marker = ">" if active else " "
        header = f"{marker} {label}: {pane.location.display}"
        lines = [self._truncate(header, width)]
        if pane.loading:
            lines.append("  [loading]")
        if pane.error:
            lines.append(self._truncate(f"  ! {pane.error}", width))
        visible_rows = max(6, shutil.get_terminal_size((100, 24)).lines - 9)
        if pane.entries:
            start = max(0, pane.cursor - visible_rows // 2)
            end = min(len(pane.entries), start + visible_rows)
            start = max(0, end - visible_rows)
            for index in range(start, end):
                entry = pane.entries[index]
                cursor = ">" if index == pane.cursor and active else " "
                marked = "*" if entry.name in pane.marked else " "
                suffix = "/" if entry.is_dir else ""
                size = (
                    ""
                    if entry.is_dir or entry.size is None
                    else self._human_size(entry.size)
                )
                prefix = f"{cursor}{marked} "
                available_name = max(8, width - len(prefix) - 12)
                name = self._truncate(entry.name + suffix, available_name)
                lines.append(
                    self._truncate(f"{prefix}{name:<{available_name}} {size:>9}", width)
                )
        elif not pane.loading and not pane.error:
            lines.append("  [empty]")
        return lines

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        if len(text) <= width:
            return text
        if width <= 1:
            return text[:width]
        return text[: width - 1] + "…"

    @staticmethod
    def _human_size(size: int) -> str:
        value = float(size)
        for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
            if value < 1024 or unit == "TiB":
                return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
            value /= 1024
        return str(size)

    async def _run_async(self) -> None:
        await self._discover_remotes()
        await asyncio.gather(self._load(self.left), self._load(self.right))
        await self.application.run_async()

    def run(self) -> None:
        asyncio.run(self._run_async())


def run_tui(config: AppConfig) -> None:
    CloudHopperTUI(config).run()
