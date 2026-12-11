"""Responsive dual-pane prompt_toolkit application."""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from prompt_toolkit import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyBindingsBase, merge_key_bindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from cloudhopper import __version__
from cloudhopper.backends.browser import BrowserService
from cloudhopper.backends.rclone import RcloneError, RcloneRunner
from cloudhopper.config import AppConfig
from cloudhopper.credentials import CredentialResolutionError, CredentialResolver
from cloudhopper.errors import CloudHopperError, DrimeServiceError, SourceScanError
from cloudhopper.executor import BackupEvent, BackupExecutor, BackupResult
from cloudhopper.jobs import BackupProfileStore, StoredProfileSummary
from cloudhopper.jobs.models import ProfileValidationError
from cloudhopper.models import Entry, Location, TransferPlan, parse_location
from cloudhopper.planner import BackupPlan, BackupPlanner
from cloudhopper.providers.drime import DrimeService
from cloudhopper.tui.backup_builder import (
    BackupBuilder,
    BackupBuilderError,
    BackupBuilderStage,
)
from cloudhopper.tui.exclusions import BackupExclusionEditor

Mode = (
    Literal[
        "go",
        "confirm",
        "help",
        "transfer",
        "exclusions",
        "exclusion-manager",
        "exclusion-advanced",
        "job-library",
        "backup-builder",
    ]
    | None
)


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
        self.exclusion_editor: BackupExclusionEditor | None = None
        self.backup_builder: BackupBuilder | None = None
        self.backup_builder_input = ""
        self.profile_store = BackupProfileStore()
        self.saved_jobs: list[StoredProfileSummary] = []
        self.saved_job_index = 0
        self.job_library_input_mode: Literal["import", "export"] | None = None
        self.job_library_input = ""
        self.backup_builder_path_input = False
        self.backup_plan: BackupPlan | None = None
        self.backup_result: BackupResult | None = None
        self.backup_plan_loading = False
        self.backup_run_loading = False
        self.credential_resolver = CredentialResolver(config.vaultconfig_dir)
        self.exclusion_loading = False
        self._exclusion_return_mode = "exclusions"
        self._control = FormattedTextControl(self._render)
        self._window = Window(
            content=self._control, wrap_lines=False, always_hide_cursor=True
        )
        self._bindings = merge_key_bindings(
            [
                self._build_bindings(),
                self._build_backup_builder_bindings(),
                self._build_job_library_bindings(),
                self._build_exclusion_bindings(),
                self._build_exclusion_entry_bindings(),
            ]
        )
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

    def _build_bindings(self) -> KeyBindingsBase:
        return merge_key_bindings(
            [
                self._build_global_bindings(),
                self._build_navigation_bindings(),
                self._build_copy_key_bindings(),
                self._build_go_mode_bindings(),
                self._build_confirm_mode_bindings(),
                self._build_help_mode_bindings(),
            ]
        )

    def _build_global_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

        @kb.add("c-c")
        def _ctrl_c(event) -> None:  # type: ignore[no-untyped-def]
            event.app.exit()

        @kb.add("q", filter=normal)
        def _quit(event) -> None:  # type: ignore[no-untyped-def]
            event.app.exit()

        return kb

    def _build_backup_builder_bindings(self) -> KeyBindings:  # noqa: C901
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        builder_mode = Condition(lambda: self.mode == "backup-builder")
        builder_input = Condition(
            lambda: self.mode == "backup-builder"
            and self.backup_builder is not None
            and (
                self.backup_builder.stage is BackupBuilderStage.CREDENTIAL
                or self.backup_builder_path_input
            )
        )
        builder_active = Condition(
            lambda: builder_mode()
            and not builder_input()
            and not self.backup_plan_loading
            and not self.backup_run_loading
        )

        @kb.add("B", filter=normal)
        def _open_builder(event) -> None:  # type: ignore[no-untyped-def]
            if self.active.location.kind != "local":
                self.status = "Choose a local directory before starting a backup job"
            else:
                self.backup_builder = BackupBuilder(Path(self.active.location.path))
                self.mode = "backup-builder"
                self.status = "Backup job builder started"
            event.app.invalidate()

        @kb.add("escape", filter=builder_mode)
        def _builder_back(event) -> None:  # type: ignore[no-untyped-def]
            if self.backup_run_loading:
                return
            builder = self.backup_builder
            if self.backup_builder_path_input or (
                builder is not None
                and builder.stage is BackupBuilderStage.CREDENTIAL
                and self.backup_builder_input
            ):
                self.backup_builder_input = ""
                self.backup_builder_path_input = False
            elif builder is not None:
                if builder.stage is BackupBuilderStage.SOURCE:
                    self.mode = None
                    self.backup_builder = None
                else:
                    builder.back()
            event.app.invalidate()

        @kb.add("up", filter=builder_active)
        @kb.add("k", filter=builder_active)
        def _builder_up(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            if builder.stage is BackupBuilderStage.WORKSPACE and builder.workspace_refs:
                builder.workspace_index = max(0, builder.workspace_index - 1)
            elif (
                builder.stage is BackupBuilderStage.DESTINATION
                and builder.folder_entries
            ):
                builder.folder_index = max(0, builder.folder_index - 1)
            event.app.invalidate()

        @kb.add("down", filter=builder_active)
        @kb.add("j", filter=builder_active)
        def _builder_down(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            if builder.stage is BackupBuilderStage.WORKSPACE and builder.workspace_refs:
                builder.workspace_index = min(
                    len(builder.workspace_refs) - 1, builder.workspace_index + 1
                )
            elif (
                builder.stage is BackupBuilderStage.DESTINATION
                and builder.folder_entries
            ):
                builder.folder_index = min(
                    len(builder.folder_entries) - 1, builder.folder_index + 1
                )
            event.app.invalidate()

        @kb.add("r", filter=builder_active)
        def _builder_refresh(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            if builder.stage is BackupBuilderStage.WORKSPACE:
                event.app.create_background_task(self._refresh_builder_workspaces())
            elif builder.stage is BackupBuilderStage.DESTINATION:
                event.app.create_background_task(self._refresh_builder_folders())

        @kb.add("R", filter=builder_active)
        def _run_backup_plan(event) -> None:  # type: ignore[no-untyped-def]
            if (
                self.backup_builder is not None
                and self.backup_builder.stage is BackupBuilderStage.PLAN
            ):
                event.app.create_background_task(self._execute_backup_plan())
            event.app.invalidate()

        @kb.add("enter", filter=builder_mode)
        def _builder_enter(event) -> None:  # type: ignore[no-untyped-def]
            if self.backup_run_loading or self.backup_plan_loading:
                return
            builder = self.backup_builder
            if builder is None:
                return
            if self.backup_builder_path_input:
                self.backup_builder_path_input = False
                event.app.create_background_task(self._preview_builder_path())
                event.app.invalidate()
                return
            try:
                if builder.stage in {
                    BackupBuilderStage.SOURCE,
                    BackupBuilderStage.PROVIDER,
                }:
                    builder.advance()
                elif builder.stage is BackupBuilderStage.CREDENTIAL:
                    builder.credential_ref = self.backup_builder_input.strip()
                    event.app.create_background_task(self._connect_backup_builder())
                elif builder.stage is BackupBuilderStage.WORKSPACE:
                    builder.advance()
                    event.app.create_background_task(self._refresh_builder_folders())
                elif builder.stage is BackupBuilderStage.DESTINATION:
                    event.app.create_background_task(self._enter_builder_folder())
                elif builder.stage is BackupBuilderStage.EXCLUSIONS:
                    builder.advance()
                elif builder.stage is BackupBuilderStage.REVIEW:
                    self.backup_plan_loading = True
                    self.backup_plan = None
                    self.backup_result = None
                    event.app.create_background_task(self._create_backup_plan())
                self.status = (
                    "Calculating backup plan..."
                    if self.backup_plan_loading
                    else f"Backup builder: {builder.stage.value}"
                )
            except BackupBuilderError as exc:
                self.status = str(exc)
            event.app.invalidate()

        @kb.add("s", filter=builder_active)
        def _builder_select(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            try:
                if builder.stage is BackupBuilderStage.PLAN:
                    self._save_reviewed_backup_job()
                else:
                    if builder.stage is BackupBuilderStage.SOURCE:
                        builder.advance()
                    elif builder.stage is BackupBuilderStage.DESTINATION:
                        builder.select_current_destination()
                    self.status = f"Backup builder: {builder.stage.value}"
            except BackupBuilderError as exc:
                self.status = str(exc)
            event.app.invalidate()

        @kb.add("h", filter=builder_active)
        @kb.add("backspace", filter=builder_active)
        def _builder_parent(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.DESTINATION:
                event.app.create_background_task(self._builder_parent_folder())
            event.app.invalidate()

        @kb.add("p", filter=builder_active)
        def _builder_path_input(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.DESTINATION:
                self.backup_builder_input = builder.current_folder_path
                self.backup_builder_path_input = True
            event.app.invalidate()

        @kb.add("n", filter=builder_active)
        def _builder_new_folder(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.DESTINATION:
                path = builder.current_folder_path
                self.backup_builder_input = f"{path}/" if path else ""
                self.backup_builder_path_input = True
            event.app.invalidate()

        @kb.add("e", filter=builder_active)
        def _builder_exclusions(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.PLAN:
                builder.stage = BackupBuilderStage.EXCLUSIONS
                self.backup_plan = None
                self.backup_result = None
            if builder is not None and builder.stage is BackupBuilderStage.EXCLUSIONS:
                self.exclusion_loading = True
                event.app.create_background_task(self._open_builder_exclusions())
            event.app.invalidate()

        @kb.add("backspace", filter=builder_input)
        def _builder_input_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.backup_builder_input = self.backup_builder_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=builder_input)
        def _builder_input_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.backup_builder_input += event.data
                event.app.invalidate()

        return kb

    def _build_job_library_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        library_idle = Condition(
            lambda: self.mode == "job-library" and self.job_library_input_mode is None
        )
        library_input = Condition(
            lambda: (
                self.mode == "job-library" and self.job_library_input_mode is not None
            )
        )

        @kb.add("J", filter=normal)
        def _open_job_library(event) -> None:  # type: ignore[no-untyped-def]
            self._refresh_saved_jobs()
            self.mode = "job-library"
            self.status = f"Loaded {len(self.saved_jobs)} saved backup jobs"
            event.app.invalidate()

        @kb.add("up", filter=library_idle)
        @kb.add("k", filter=library_idle)
        def _saved_job_up(event) -> None:  # type: ignore[no-untyped-def]
            self.saved_job_index = max(0, self.saved_job_index - 1)
            event.app.invalidate()

        @kb.add("down", filter=library_idle)
        @kb.add("j", filter=library_idle)
        def _saved_job_down(event) -> None:  # type: ignore[no-untyped-def]
            self.saved_job_index = min(
                max(0, len(self.saved_jobs) - 1), self.saved_job_index + 1
            )
            event.app.invalidate()

        @kb.add("enter", filter=library_idle)
        def _load_selected_job(event) -> None:  # type: ignore[no-untyped-def]
            self._load_selected_saved_job()
            event.app.invalidate()

        @kb.add("i", filter=library_idle)
        def _begin_job_import(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input_mode = "import"
            self.job_library_input = ""
            self.status = "Enter a TOML file path to import"
            event.app.invalidate()

        @kb.add("e", filter=library_idle)
        def _begin_job_export(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input_mode = "export"
            self.job_library_input = ""
            self.status = "Enter a path for the exported TOML profile"
            event.app.invalidate()

        @kb.add("d", filter=library_idle)
        def _remove_saved_job(event) -> None:  # type: ignore[no-untyped-def]
            self._remove_selected_saved_job()
            event.app.invalidate()

        @kb.add("r", filter=library_idle)
        def _revalidate_saved_job(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._revalidate_selected_saved_job())

        @kb.add("escape", filter=library_idle)
        def _close_job_library(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        @kb.add("enter", filter=library_input)
        def _submit_job_library_input(event) -> None:  # type: ignore[no-untyped-def]
            input_mode = self.job_library_input_mode
            path = Path(self.job_library_input).expanduser()
            self.job_library_input_mode = None
            self.job_library_input = ""
            if input_mode == "import":
                self._import_saved_job(path)
            elif input_mode == "export":
                self._export_selected_saved_job(path)
            event.app.invalidate()

        @kb.add("escape", filter=library_input)
        def _cancel_job_library_input(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input_mode = None
            self.job_library_input = ""
            self.status = "Job library input cancelled"
            event.app.invalidate()

        @kb.add("backspace", filter=library_input)
        def _job_library_input_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input = self.job_library_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=library_input)
        def _job_library_input_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.job_library_input += event.data
                event.app.invalidate()

        return kb

    def _save_reviewed_backup_job(self) -> None:
        plan = self.backup_plan
        if plan is None:
            self.status = "No backup plan is ready to save"
            return
        try:
            path = self.profile_store.save(plan.profile)
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not save backup profile: {exc}"
            return
        self._refresh_saved_jobs()
        self.status = f"Saved backup profile to {path}"

    def _refresh_saved_jobs(self) -> None:
        self.saved_jobs = self.profile_store.list()
        self.saved_job_index = min(
            self.saved_job_index, max(0, len(self.saved_jobs) - 1)
        )

    def _selected_saved_job(self) -> StoredProfileSummary | None:
        if not self.saved_jobs:
            return None
        self.saved_job_index = min(self.saved_job_index, len(self.saved_jobs) - 1)
        return self.saved_jobs[self.saved_job_index]

    def _load_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "No saved backup jobs"
            return
        try:
            profile = self.profile_store.load(summary.path)
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not load saved job: {exc}"
            return
        self.backup_builder = BackupBuilder.from_profile(profile)
        self.backup_plan = None
        self.backup_result = None
        self.mode = "backup-builder"
        self.status = (
            f"Loaded {profile.name}. Review it before running; " "no transfer started"
        )

    def _import_saved_job(self, source: Path) -> None:
        try:
            profile = self.profile_store.import_file(source)
            destination = self.profile_store.save(profile)
        except (OSError, FileExistsError, ProfileValidationError) as exc:
            self.status = f"Could not import backup profile: {exc}"
            return
        self._refresh_saved_jobs()
        self.status = f"Imported {profile.name} to {destination}; it was not run"

    def _export_selected_saved_job(self, target: Path) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "Select a saved backup job to export"
            return
        try:
            profile = self.profile_store.load(summary.path)
            destination = self.profile_store.export_file(profile, target)
        except (OSError, FileExistsError, ProfileValidationError) as exc:
            self.status = f"Could not export backup profile: {exc}"
            return
        self.status = f"Exported {profile.name} to {destination}"

    def _remove_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "Select a saved backup job to remove"
            return
        try:
            summary.path.unlink()
        except OSError as exc:
            self.status = f"Could not remove local profile: {exc}"
            return
        self._refresh_saved_jobs()
        self.status = (
            f"Removed local profile {summary.path.name}; " "remote data was not changed"
        )

    async def _revalidate_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "Select a saved backup job to revalidate"
            return
        try:
            profile = self.profile_store.load(summary.path)
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not read saved profile: {exc}"
            self.application.invalidate()
            return
        if not profile.source.path.is_dir():
            self.status = f"Source directory is unavailable: {profile.source.path}"
            self.application.invalidate()
            return
        try:
            token = self.credential_resolver.resolve(profile.destination.credential_ref)
            service = DrimeService(token)
            workspaces = await service.list_workspaces()
            if not any(
                workspace.id == profile.destination.workspace_id
                for workspace in workspaces
            ):
                self.status = "Saved Drime workspace is unavailable"
            elif (
                await service.resolve_folder(
                    profile.destination.workspace_id, profile.destination.path
                )
                is None
            ):
                self.status = (
                    "Saved destination folder is unavailable; "
                    "review before creating it"
                )
            else:
                self.status = f"Revalidated {profile.name}; nothing was changed"
        except (CredentialResolutionError, DrimeServiceError) as exc:
            self.status = f"Could not revalidate saved job: {exc}"
        self.application.invalidate()

    def _render_job_library(self, width: int) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        if not self.saved_jobs:
            lines.append(("class:dim", " No saved backup jobs\n"))
        for index, summary in enumerate(self.saved_jobs):
            marker = ">" if index == self.saved_job_index else " "
            style = "class:selection" if index == self.saved_job_index else ""
            lines.append(
                (style, self._truncate(f"{marker} {summary.name}", width - 2) + "\n")
            )
            if summary.error is not None:
                detail = f"    Invalid profile: {summary.error}"
                lines.append(("class:dim", self._truncate(detail, width - 2) + "\n"))
            else:
                source_line = f"    Source: {summary.source_path}"
                destination_line = f"    Destination: Drime:{summary.destination_path}"
                lines.append(
                    ("class:dim", self._truncate(source_line, width - 2) + "\n")
                )
                lines.append(
                    (
                        "class:dim",
                        self._truncate(destination_line, width - 2) + "\n",
                    )
                )
        if self.job_library_input_mode is not None:
            label = (
                "Import TOML path"
                if self.job_library_input_mode == "import"
                else "Export TOML path"
            )
            lines.append(
                (
                    "class:status",
                    self._truncate(f"{label}: {self.job_library_input}", width - 2)
                    + "\n",
                )
            )
        help_text = (
            "Enter load | i import | e export | r revalidate | "
            "d remove local | Esc back\n"
        )
        lines.append(("class:dim", help_text))
        return lines

    async def _connect_backup_builder(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            await builder.connect_credential(self.credential_resolver)
        except (
            CredentialResolutionError,
            DrimeServiceError,
            BackupBuilderError,
        ) as exc:
            self.status = f"Could not resolve Drime credential: {exc}"
        else:
            self.backup_builder_input = ""
            self.status = f"Loaded {len(builder.workspace_refs)} Drime workspaces"
        self.application.invalidate()

    async def _refresh_builder_workspaces(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            await builder.refresh_workspaces()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not refresh Drime workspaces: {exc}"
        else:
            self.status = f"Loaded {len(builder.workspace_refs)} Drime workspaces"
        self.application.invalidate()

    async def _refresh_builder_folders(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            await builder.refresh_folders()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not browse Drime folders: {exc}"
        else:
            self.status = (
                f"Workspace: {builder.workspace.name}; "
                f"Path: /{builder.current_folder_path}"
            )
        self.application.invalidate()

    async def _enter_builder_folder(self) -> None:
        if self.backup_builder is None:
            return
        try:
            await self.backup_builder.enter_selected_folder()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not open Drime folder: {exc}"
        else:
            self.status = f"Path: /{self.backup_builder.current_folder_path}"
        self.application.invalidate()

    async def _builder_parent_folder(self) -> None:
        if self.backup_builder is None:
            return
        try:
            await self.backup_builder.go_parent_folder()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not open Drime parent: {exc}"
        else:
            self.status = f"Path: /{self.backup_builder.current_folder_path}"
        self.application.invalidate()

    async def _preview_builder_path(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            missing = await builder.preview_destination(self.backup_builder_input)
        except (DrimeServiceError, BackupBuilderError, ProfileValidationError) as exc:
            self.status = f"Invalid Drime path: {exc}"
        else:
            self.status = (
                "Will create: /" + ", /".join(missing)
                if missing
                else f"Destination exists: /{builder.destination_path}"
            )
        self.backup_builder_input = ""
        self.application.invalidate()

    async def _open_builder_exclusions(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            self.exclusion_editor = await builder.setup_exclusions()
        except SourceScanError as exc:
            self.status = str(exc)
        else:
            self.mode = "exclusions"
            self.status = "Toggle exclusions, then Esc to return to the job builder"
        finally:
            self.exclusion_loading = False
            self.application.invalidate()

    async def _create_backup_plan(self) -> None:
        builder = self.backup_builder
        if builder is None:
            self.backup_plan_loading = False
            return
        try:
            profile = builder.build_profile()
            plan = await BackupPlanner(builder.drime_service).plan(profile)
        except (
            CloudHopperError,
            BackupBuilderError,
            ProfileValidationError,
            SourceScanError,
        ) as exc:
            self.status = f"Could not build backup plan: {exc}"
        else:
            self.backup_plan = plan
            self.backup_result = None
            builder.destination_create_segments = plan.destination_create_segments
            builder.stage = BackupBuilderStage.PLAN
            self.status = (
                "Review blocked: conflicts or scan issues"
                if not plan.can_run
                else "Review ready. Press R to run. delete 0 files"
            )
        finally:
            self.backup_plan_loading = False
            self.application.invalidate()

    async def _execute_backup_plan(self) -> None:
        builder = self.backup_builder
        plan = self.backup_plan
        if builder is None or plan is None:
            self.status = "No backup plan is ready"
            self.application.invalidate()
            return
        if not plan.can_run:
            self.status = "Run blocked: resolve conflicts or incomplete scan issues"
            self.application.invalidate()
            return
        if builder.resolved_token is None:
            self.status = "Resolve the Drime credential again before running"
            self.application.invalidate()
            return

        self.backup_run_loading = True
        builder.stage = BackupBuilderStage.RUN
        self.backup_result = None
        self.application.invalidate()
        try:
            executor = BackupExecutor(
                builder.drime_service,
                self.rclone,
                credential_resolver=self.credential_resolver,
            )
            result = await executor.execute(
                plan,
                create_destination=True,
                resolved_token=builder.resolved_token,
                on_event=self._on_backup_event,
            )
        except (CloudHopperError, BackupBuilderError, ProfileValidationError) as exc:
            self.status = f"Backup failed: {exc}"
        else:
            self.backup_result = result
            self.status = f"Backup {result.status}"
            if result.warnings:
                self.status += f" ({len(result.warnings)} warning(s))"
        finally:
            self.backup_run_loading = False
            self.application.invalidate()

    def _on_backup_event(self, event: BackupEvent) -> None:
        details = event.message
        if event.completed_files is not None and event.total_files is not None:
            details += f" ({event.completed_files}/{event.total_files} files)"
        if event.completed_bytes is not None and event.total_bytes is not None:
            details += (
                f" ({self._human_size(event.completed_bytes)} / "
                f"{self._human_size(event.total_bytes)})"
            )
        self.status = f"{event.phase.value}: {details}"
        self.application.invalidate()

    def _build_navigation_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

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

        return kb

    def _build_copy_key_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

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

        return kb

    def _build_go_mode_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        go_mode = Condition(lambda: self.mode == "go")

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
            if event.data and event.data.isprintable():
                self.go_buffer += event.data
                event.app.invalidate()

        return kb

    def _build_confirm_mode_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        confirm_mode = Condition(lambda: self.mode == "confirm")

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

        return kb

    def _build_help_mode_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        help_mode = Condition(lambda: self.mode == "help")

        @kb.add(Keys.Any, filter=help_mode)
        @kb.add("escape", filter=help_mode)
        def _help_close(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        @kb.add("?", filter=Condition(lambda: self.mode is None))
        def _help(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "help"
            event.app.invalidate()

        return kb

    def _build_exclusion_bindings(self) -> KeyBindingsBase:
        return merge_key_bindings(
            [
                self._build_exclusion_navigation_bindings(),
                self._build_exclusion_tree_bindings(),
                self._build_exclusion_manager_bindings(),
                self._build_exclusion_advanced_bindings(),
            ]
        )

    def _build_exclusion_entry_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

        @kb.add("e", filter=normal)
        def _exclusion_editor(event) -> None:  # type: ignore[no-untyped-def]
            if self.active.location.kind != "local":
                self.status = "Exclusions can only be previewed from a local directory"
                event.app.invalidate()
                return
            self.mode = "exclusions"
            self.exclusion_loading = True
            event.app.create_background_task(self._open_exclusions())

        return kb

    def _build_exclusion_navigation_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        navigation = Condition(lambda: self.mode in {"exclusions", "exclusion-manager"})

        @kb.add("up", filter=navigation)
        @kb.add("k", filter=navigation)
        def _exclusion_up(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is None:
                return
            if self.mode == "exclusions":
                self.exclusion_editor.move_entry(-1)
            else:
                self.exclusion_editor.move_rule(-1)
            event.app.invalidate()

        @kb.add("down", filter=navigation)
        @kb.add("j", filter=navigation)
        def _exclusion_down(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is None:
                return
            if self.mode == "exclusions":
                self.exclusion_editor.move_entry(1)
            else:
                self.exclusion_editor.move_rule(1)
            event.app.invalidate()

        return kb

    def _build_exclusion_tree_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        tree = Condition(lambda: self.mode == "exclusions")

        @kb.add("x", filter=tree)
        def _toggle_exact_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            editor = self.exclusion_editor
            row = editor.selected_row if editor is not None else None
            if row is not None:
                editor.toggle_exact(row.entry.relative_path)
                self.status = editor.status
            event.app.invalidate()

        @kb.add("E", filter=tree)
        def _open_exclusion_manager(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.mode = "manager"
                self.mode = "exclusion-manager"
            event.app.invalidate()

        @kb.add("f", filter=tree)
        def _exclude_extension(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_extension()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("b", filter=tree)
        def _exclude_basename(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_basename()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("a", filter=tree)
        def _advanced_tree_rule(event) -> None:  # type: ignore[no-untyped-def]
            self._begin_advanced_exclusion()
            event.app.invalidate()

        @kb.add(
            "enter",
            filter=Condition(
                lambda: tree()
                and self.backup_builder is not None
                and self.backup_builder.stage is BackupBuilderStage.EXCLUSIONS
            ),
        )
        def _finish_builder_exclusions(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None:
                builder.advance()
                self.mode = "backup-builder"
                self.status = f"Backup builder: {builder.stage.value}"
            event.app.invalidate()

        @kb.add("escape", filter=tree)
        def _close_exclusion_editor(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if (
                builder is not None
                and builder.stage is BackupBuilderStage.EXCLUSIONS
                and self.exclusion_editor is not None
            ):
                builder.exclude_rules = tuple(self.exclusion_editor.rules)
                self.mode = "backup-builder"
                self.status = "Exclusions retained in the backup builder"
            else:
                self.mode = None
                self.status = "Temporary exclusion rules retained for this session only"
            event.app.invalidate()

        return kb

    def _build_exclusion_manager_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        manager = Condition(lambda: self.mode == "exclusion-manager")

        @kb.add("x", filter=manager)
        def _toggle_manager_exact(event) -> None:  # type: ignore[no-untyped-def]
            editor = self.exclusion_editor
            row = editor.selected_row if editor is not None else None
            if row is not None:
                editor.toggle_exact(row.entry.relative_path)
                self.status = editor.status
            event.app.invalidate()

        @kb.add("f", filter=manager)
        def _manager_extension(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_extension()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("b", filter=manager)
        def _manager_basename(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_basename()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("d", filter=manager)
        def _remove_exclusion_rule(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.remove_selected_rule()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("a", filter=manager)
        def _advanced_manager_rule(event) -> None:  # type: ignore[no-untyped-def]
            self._begin_advanced_exclusion()
            event.app.invalidate()

        @kb.add("escape", filter=manager)
        def _close_exclusion_manager(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.mode = "tree"
            self.mode = "exclusions"
            event.app.invalidate()

        return kb

    def _build_exclusion_advanced_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        advanced = Condition(lambda: self.mode == "exclusion-advanced")

        @kb.add("escape", filter=advanced)
        def _cancel_advanced_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.advanced_buffer = ""
            self.mode = self._exclusion_return_mode
            event.app.invalidate()

        @kb.add("enter", filter=advanced)
        def _accept_advanced_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            editor = self.exclusion_editor
            if editor is None:
                return
            if editor.add_rule(editor.advanced_buffer):
                editor.advanced_buffer = ""
                self.mode = self._exclusion_return_mode
            self.status = editor.status
            event.app.invalidate()

        @kb.add("backspace", filter=advanced)
        def _advanced_exclusion_backspace(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.advanced_buffer = (
                    self.exclusion_editor.advanced_buffer[:-1]
                )
            event.app.invalidate()

        @kb.add(Keys.Any, filter=advanced)
        def _advanced_exclusion_text(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None and event.data.isprintable():
                self.exclusion_editor.advanced_buffer += event.data
                event.app.invalidate()

        return kb

    async def _open_exclusions(self) -> None:
        root = Path(self.active.location.path)
        if self.exclusion_editor is not None and self.exclusion_editor.root == root:
            self.exclusion_loading = False
            self.application.invalidate()
            return
        try:
            self.exclusion_editor = await asyncio.to_thread(BackupExclusionEditor, root)
        except SourceScanError as exc:
            self.status = str(exc)
            self.mode = None
        else:
            self.status = "Temporary exclusion preview; rules are not saved to a job"
        finally:
            self.exclusion_loading = False
            self.application.invalidate()

    def _begin_advanced_exclusion(self) -> None:
        self._exclusion_return_mode = (
            self.mode
            if self.mode in {"exclusions", "exclusion-manager"}
            else "exclusions"
        )
        if self.exclusion_editor is not None:
            self.exclusion_editor.advanced_buffer = ""
        self.mode = "exclusion-advanced"

    async def _discover_remotes(self) -> None:
        try:
            self.known_remotes = set(await self.rclone.list_remotes())
        except (OSError, RcloneError):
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
        except (OSError, RcloneError) as exc:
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
        if self.mode in {"backup-builder", "job-library"} and narrow:
            fragments.append(("", "\n"))
        if self.mode == "exclusions":
            key_help = (
                "j/k move | x toggle exact | E rules | f extension | "
                "b basename | a advanced | Esc back\n"
            )
        elif self.mode == "job-library":
            key_help = (
                "Enter | i import | e export | r validate | d remove local | Esc back\n"
                if width >= 90
                else "Enter load | i import | e export | r | d | Esc back\n"
            )
        elif self.mode == "exclusion-manager":
            key_help = (
                "j/k select rule | x exact | f extension | b basename | "
                "d remove | a advanced | Esc back\n"
            )
        elif self.mode == "backup-builder":
            if width < 90:
                if (
                    self.backup_builder is not None
                    and self.backup_builder.stage is BackupBuilderStage.PLAN
                ):
                    key_help = "s save | R run | e rules | Esc back\n"
                else:
                    key_help = "j/k | Enter | s select | p/n path | Esc back\n"
            elif (
                self.backup_builder is not None
                and self.backup_builder.stage is BackupBuilderStage.PLAN
            ):
                key_help = "s save | R run | e edit exclusions | Esc back\n"
            else:
                key_help = (
                    "j/k select | Enter continue/browse | s use current | r refresh | "
                    "p/n enter path | e exclusions | Esc back\n"
                )
        elif self.mode == "exclusion-advanced":
            key_help = "Enter add rule | Esc cancel\n"
        else:
            key_help = (
                "Tab panes | g go | Space mark | c/F5 copy | B backup job | J jobs | "
                "e exclusions | ? help | q quit\n"
            )
        fragments.append(("", key_help))
        fragments.append(("", "─" * max(20, width - 1) + "\n"))
        if self.mode == "job-library":
            fragments.extend(self._render_job_library(width))
            fragments.append(("", "─" * max(20, width - 1) + "\n"))
            fragments.append(("class:status", f" {self.status[: max(20, width - 2)]}"))
            return FormattedText(fragments)
        if self.mode == "backup-builder":
            fragments.extend(self._render_backup_builder(width))
            fragments.append(("", "─" * max(20, width - 1) + "\n"))
            fragments.append(("class:status", f" {self.status[: max(20, width - 2)]}"))
            return FormattedText(fragments)
        if self.mode in {
            "exclusions",
            "exclusion-manager",
            "exclusion-advanced",
        }:
            fragments.extend(self._render_exclusion_editor(width))
            fragments.append(("", "─" * max(20, width - 1) + "\n"))
            fragments.append(("class:status", f" {self.status[: max(20, width - 2)]}"))
            return FormattedText(fragments)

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

    def _render_backup_builder(self, width: int) -> list[tuple[str, str]]:
        builder = self.backup_builder
        if builder is None:
            return [("", "No backup builder is active.\n")]
        lines = [
            f"Stage: {builder.stage.value}",
            f"Source root: {builder.source}",
            "Contents are copied, not the root directory name itself.",
        ]
        if builder.stage is BackupBuilderStage.PROVIDER:
            lines.extend(["Provider:", "  > Drime"])
        elif builder.stage is BackupBuilderStage.CREDENTIAL:
            lines.extend(
                [
                    "Credential reference (not the secret):",
                    f"  {self.backup_builder_input or builder.credential_ref}",
                    "Enter env:NAME or vaultconfig:PROFILE:KEY",
                ]
            )
        elif builder.stage is BackupBuilderStage.WORKSPACE:
            lines.append("Drime workspaces (r refresh):")
            if not builder.workspace_refs:
                lines.append("  [no workspaces]")
            for index, workspace in enumerate(builder.workspace_refs):
                pointer = ">" if index == builder.workspace_index else " "
                lines.append(f"{pointer} {workspace.name}  id={workspace.id}")
        elif builder.stage is BackupBuilderStage.DESTINATION:
            workspace = builder.workspace
            lines.extend(
                [
                    f"Workspace: {workspace.name if workspace else 'not selected'}",
                    f"Destination path: /{builder.destination_path}",
                    f"Browser path: /{builder.current_folder_path}",
                ]
            )
            if builder.destination_create_segments:
                lines.append(
                    "Will create: /" + ", /".join(builder.destination_create_segments)
                )
            if self.backup_builder_path_input:
                lines.append(f"Enter destination path: {self.backup_builder_input}")
            else:
                for index, folder in enumerate(builder.folder_entries):
                    pointer = ">" if index == builder.folder_index else " "
                    lines.append(f"{pointer} {folder.name}/")
                if not builder.folder_entries:
                    lines.append("  [no folders]")
        elif builder.stage is BackupBuilderStage.EXCLUSIONS:
            lines.append("Exclusions:")
            lines.extend(f"  {rule}" for rule in builder.exclude_rules)
            if not builder.exclude_rules:
                lines.append("  [none]")
        elif builder.stage in {
            BackupBuilderStage.REVIEW,
            BackupBuilderStage.PLAN,
            BackupBuilderStage.RUN,
        }:
            workspace = builder.workspace
            lines.extend(
                [
                    f"Provider: {builder.provider}",
                    f"Credential reference: {builder.credential_ref}",
                    (
                        f"Workspace: {workspace.name} (id={workspace.id})"
                        if workspace
                        else "Workspace: none"
                    ),
                    f"Destination: /{builder.destination_path}",
                    f"Exclusions: {len(builder.exclude_rules)} rule(s)",
                    "delete 0 files",
                ]
            )
            if builder.destination_create_segments:
                lines.append(
                    "Will create: /" + ", /".join(builder.destination_create_segments)
                )
        if builder.stage is BackupBuilderStage.REVIEW:
            lines.append("Press Enter to calculate the hash-aware backup plan.")
        elif builder.stage in {BackupBuilderStage.PLAN, BackupBuilderStage.RUN}:
            lines.extend(self._backup_plan_lines(self.backup_plan))
        if self.backup_plan_loading:
            lines.append("Calculating plan. No destination changes are made.")
        if self.backup_run_loading:
            lines.append("Backup is running. Progress appears in the status line.")
        return [("", self._truncate(line, width - 1) + "\n") for line in lines]

    def _backup_plan_lines(self, plan: BackupPlan | None) -> list[str]:
        if plan is None:
            return ["Plan not available."]
        conflict_count = len(plan.conflicts) + len(plan.conflict_files)
        lines = [
            f"Scan: {plan.source_files} files / {self._human_size(plan.source_bytes)}",
            (
                f"Included: {plan.included_files} files / "
                f"{self._human_size(plan.included_bytes)}"
            ),
            (
                f"Excluded: {plan.excluded_files} files / "
                f"{self._human_size(plan.excluded_bytes)}"
            ),
            (
                f"Unchanged by SHA-256: {len(plan.skip_files)} files / "
                f"{self._human_size(plan.skip_bytes)}"
            ),
            (
                f"Upload: {len(plan.upload_files)} files / "
                f"{self._human_size(plan.upload_bytes)}"
            ),
            f"Conflicts: {conflict_count}  |  Scan issues: {len(plan.issues)}",
            (
                "SHA-256 after upload: yes"
                if plan.profile.comparison.verify_after_upload
                else "SHA-256 after upload: no"
            ),
            (
                "Preserve client mtime: yes"
                if plan.profile.comparison.preserve_mtime
                else "Preserve client mtime: no"
            ),
            "Run blocked: resolve conflicts or incomplete scan issues"
            if not plan.can_run
            else "Press R to run this backup-only plan",
        ]
        for conflict in plan.conflicts[:5]:
            lines.append(f"Conflict: {conflict.relative_path}: {conflict.reason}")
        for planned in plan.conflict_files[:5]:
            lines.append(f"Conflict: {planned.relative_path}: {planned.reason}")
        for issue in plan.issues[:5]:
            lines.append(
                f"Issue: {issue.relative_path or 'source root'}: {issue.message}"
            )
        if self.backup_result is not None:
            lines.append(f"Result: {self.backup_result.status}")
            lines.extend(
                f"Warning: {warning}" for warning in self.backup_result.warnings
            )
        return lines

    def _render_exclusion_editor(self, width: int) -> list[tuple[str, str]]:
        editor = self.exclusion_editor
        if self.exclusion_loading:
            lines = ["Scanning local source tree..."]
        elif editor is None:
            lines = ["No local source scan is available."]
        elif self.mode == "exclusion-advanced":
            lines = [
                f"Advanced exclusion or negation rule: {editor.advanced_buffer}",
                (
                    "Type a syncengine ignore pattern. Start with ! to include "
                    "matching paths."
                ),
            ]
        elif self.mode == "exclusion-manager":
            lines = [f"Exclusion rules for {editor.root}"]
            selected_row = editor.selected_row
            if selected_row is not None:
                lines.append(f"Context item: {selected_row.entry.relative_path}")
            impacts = editor.rule_impacts
            if not impacts:
                lines.append("  [no rules]")
            else:
                for impact in impacts:
                    selected = ">" if impact.index == editor.rule_cursor else " "
                    if impact.newly_included_files:
                        result = (
                            f"remove: include {impact.newly_included_files} files / "
                            f"{self._human_size(impact.newly_included_bytes)}"
                        )
                    elif impact.newly_excluded_files:
                        result = (
                            f"remove: exclude {impact.newly_excluded_files} files / "
                            f"{self._human_size(impact.newly_excluded_bytes)}"
                        )
                    else:
                        result = "remove: no net file change"
                    lines.append(
                        self._truncate(
                            f"{selected} {impact.index + 1:>3} "
                            f"{impact.pattern}  {result}",
                            width - 1,
                        )
                    )
        else:
            lines = [f"Source tree: {editor.root}"]
            rows = editor.rows
            visible_rows = max(6, shutil.get_terminal_size((100, 24)).lines - 12)
            if rows:
                editor.cursor = max(0, min(editor.cursor, len(rows) - 1))
                start = max(0, editor.cursor - visible_rows // 2)
                end = min(len(rows), start + visible_rows)
                start = max(0, end - visible_rows)
                for index in range(start, end):
                    row = rows[index]
                    pointer = ">" if index == editor.cursor else " "
                    suffix = "/" if row.entry.is_dir else ""
                    size = (
                        f" {self._human_size(row.entry.size)}"
                        if row.entry.is_file
                        else ""
                    )
                    rule = (
                        f"  excluded by {row.matching_pattern}"
                        if row.matching_pattern
                        else ""
                    )
                    lines.append(
                        self._truncate(
                            f"{pointer}{row.marker} {row.entry.relative_path}{suffix}"
                            f"{size}{rule}",
                            width - 1,
                        )
                    )
            else:
                lines.append("  [empty source]")
            selected_row = editor.selected_row
            if selected_row is not None:
                lines.append(
                    self._truncate(
                        f"Selected: {selected_row.entry.relative_path}"
                        f"  matching rule: {selected_row.matching_pattern or 'none'}",
                        width - 1,
                    )
                )

        if editor is not None:
            summary = editor.summary
            lines.append(
                self._truncate(
                    f"Included: {summary.included_files} files / "
                    f"{self._human_size(summary.included_bytes)}  |  "
                    f"Excluded: {summary.excluded_files} files / "
                    f"{self._human_size(summary.excluded_bytes)}",
                    width - 1,
                )
            )
            lines.append(
                self._truncate(
                    f"Skipped symlinks: {summary.symlinks}  |  "
                    f"Unreadable paths: {summary.unreadable_paths}",
                    width - 1,
                )
            )
        return [("", line + "\n") for line in lines]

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
                    (
                        " Existing destination files may be overwritten. "
                        "y=yes | n/Esc=no\n"
                    ),
                ),
            ]
        if self.mode == "help":
            return [
                (
                    "class:dialog",
                    (
                        " Keys: j/k or arrows navigate | Enter open | h parent | "
                        "Tab pane | Space mark\n"
                    ),
                ),
                (
                    "",
                    (
                        " g go | c/F5 review+copy | r refresh | q quit | "
                        "any key closes help\n"
                    ),
                ),
            ]
        if self.mode == "transfer":
            return [
                (
                    "class:dialog",
                    (
                        " Transfer running; rclone status below. "
                        "Ctrl-C exits CloudHopper.\n"
                    ),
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
