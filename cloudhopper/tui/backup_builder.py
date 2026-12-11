"""State machine for the staged Drime backup job builder."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from cloudhopper.credentials import CredentialResolver
from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalSource,
    RcloneSpec,
    normalize_destination_path,
)
from cloudhopper.providers.drime import DrimeService, RemoteFolderRef, WorkspaceRef
from cloudhopper.tui.exclusions import BackupExclusionEditor


class BackupBuilderError(ValueError):
    pass


class BackupBuilderStage(str, Enum):
    SOURCE = "SOURCE"
    PROVIDER = "PROVIDER"
    CREDENTIAL = "CREDENTIAL"
    WORKSPACE = "WORKSPACE"
    DESTINATION = "DESTINATION"
    EXCLUSIONS = "EXCLUSIONS"
    REVIEW = "REVIEW"
    PLAN = "PLAN"
    RUN = "RUN"


_STAGES = tuple(BackupBuilderStage)


@dataclass
class BackupBuilder:
    source: Path
    stage: BackupBuilderStage = BackupBuilderStage.SOURCE
    provider: str = "drime"
    credential_ref: str = ""
    workspace_refs: list[WorkspaceRef] = field(default_factory=list)
    workspace_index: int = 0
    preferred_workspace_id: int | None = None
    profile_template: BackupProfile | None = field(default=None, repr=False)
    destination_path: str = ""
    destination_create_segments: tuple[str, ...] = ()
    folder_entries: list[RemoteFolderRef] = field(default_factory=list)
    folder_index: int = 0
    _folder_stack: list[RemoteFolderRef] = field(default_factory=list)
    _active_workspace_id: int | None = field(default=None, repr=False)
    _drime: Any = field(default=None, repr=False)
    _connected_credential_ref: str | None = field(default=None, repr=False)
    _resolved_token: str | None = field(default=None, repr=False)
    exclusion_editor: BackupExclusionEditor | None = field(default=None, repr=False)
    exclude_rules: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.source = Path(self.source).expanduser().absolute()

    @classmethod
    def from_profile(cls, profile: BackupProfile) -> BackupBuilder:
        builder = cls(profile.source.path)
        builder.credential_ref = profile.destination.credential_ref
        builder.preferred_workspace_id = profile.destination.workspace_id
        builder.destination_path = profile.destination.path
        builder.exclude_rules = profile.filters.exclude
        builder.profile_template = profile
        return builder

    @property
    def workspace(self) -> WorkspaceRef | None:
        if not self.workspace_refs:
            return None
        self.workspace_index = max(
            0, min(self.workspace_index, len(self.workspace_refs) - 1)
        )
        return self.workspace_refs[self.workspace_index]

    @property
    def drime_service(self) -> DrimeService:
        if self._drime is None:
            raise BackupBuilderError("resolve a Drime credential first")
        return self._drime

    @property
    def resolved_token(self) -> str | None:
        return self._resolved_token

    def build_profile(self) -> BackupProfile:
        workspace = self.workspace
        template = self.profile_template
        if workspace is None or not self.credential_ref or not self._resolved_token:
            raise BackupBuilderError(
                "complete the Drime credential and workspace stages"
            )
        if self.exclusion_editor is not None:
            self.exclude_rules = tuple(self.exclusion_editor.rules)
        return BackupProfile(
            schema_version=1,
            profile_id=template.profile_id if template else uuid.uuid4().hex,
            name=template.name if template else self.source.name or "backup",
            source=LocalSource(
                self.source,
                follow_symlinks=template.source.follow_symlinks if template else False,
            ),
            destination=DrimeDestination(
                self.credential_ref,
                workspace.id,
                workspace.name,
                self.destination_path,
            ),
            filters=FilterSpec(self.exclude_rules),
            comparison=template.comparison if template else ComparisonSpec(),
            rclone=template.rclone if template else RcloneSpec(),
        )

    @property
    def current_folder(self) -> RemoteFolderRef | None:
        return self._folder_stack[-1] if self._folder_stack else None

    @property
    def current_folder_path(self) -> str:
        return self.current_folder.path if self.current_folder is not None else ""

    def set_source(self, source: str | Path) -> None:
        self.source = Path(source).expanduser().absolute()

    def advance(self) -> BackupBuilderStage:
        if self.stage is BackupBuilderStage.SOURCE:
            if not self.source.is_dir():
                raise BackupBuilderError("source root must be an existing directory")
        elif self.stage is BackupBuilderStage.PROVIDER:
            if self.provider != "drime":
                raise BackupBuilderError("Drime is the only supported backup provider")
        elif self.stage is BackupBuilderStage.CREDENTIAL:
            if not self.credential_ref or self._drime is None:
                raise BackupBuilderError("resolve a Drime credential before continuing")
        elif self.stage is BackupBuilderStage.WORKSPACE:
            if self.workspace is None:
                raise BackupBuilderError("select a Drime workspace")
        elif self.stage is BackupBuilderStage.DESTINATION:
            if not self.destination_path and self.workspace is None:
                raise BackupBuilderError("select a Drime destination")
        elif (
            self.stage is BackupBuilderStage.EXCLUSIONS
            and self.exclusion_editor is not None
        ):
            self.exclude_rules = tuple(self.exclusion_editor.rules)
        index = _STAGES.index(self.stage)
        if index < len(_STAGES) - 1:
            self.stage = _STAGES[index + 1]
        return self.stage

    def back(self) -> BackupBuilderStage:
        index = _STAGES.index(self.stage)
        if index:
            self.stage = _STAGES[index - 1]
        return self.stage

    async def connect_credential(
        self,
        resolver: CredentialResolver,
        service_factory: Callable[[str], DrimeService] = DrimeService,
        *,
        vault_password: str | None = None,
    ) -> list[WorkspaceRef]:
        if not self.credential_ref:
            raise BackupBuilderError("enter a credential reference")
        token = resolver.resolve(self.credential_ref, vault_password=vault_password)
        if (
            self._connected_credential_ref is not None
            and self._connected_credential_ref != self.credential_ref
        ):
            self.workspace_refs = []
            self.workspace_index = 0
            self.preferred_workspace_id = None
            self._folder_stack.clear()
            self._active_workspace_id = None
            self.destination_path = ""
            self.destination_create_segments = ()
        self._connected_credential_ref = self.credential_ref
        self._drime = service_factory(token)
        self._resolved_token = token
        await self.refresh_workspaces()
        self.advance()
        return self.workspace_refs

    async def refresh_workspaces(self) -> list[WorkspaceRef]:
        if self._drime is None:
            raise BackupBuilderError("resolve a Drime credential first")
        selected = self.workspace
        selected_id = (
            selected.id if selected is not None else self.preferred_workspace_id
        )
        self.workspace_refs = await self._drime.list_workspaces()
        selected_index = next(
            (
                index
                for index, workspace in enumerate(self.workspace_refs)
                if workspace.id == selected_id
            ),
            None,
        )
        if selected_id is not None and selected_index is None:
            self.destination_path = ""
            self.destination_create_segments = ()
            self._folder_stack.clear()
            self._active_workspace_id = None
        self.workspace_index = selected_index or 0
        selected = self.workspace
        if selected is not None:
            self.preferred_workspace_id = selected.id
        return self.workspace_refs

    async def refresh_folders(self) -> list[RemoteFolderRef]:
        workspace = self.workspace
        if self._drime is None or workspace is None:
            raise BackupBuilderError("select a Drime workspace first")
        if self._active_workspace_id != workspace.id:
            preserve_saved_destination = (
                self._active_workspace_id is None
                and self.preferred_workspace_id == workspace.id
            )
            self._folder_stack.clear()
            if not preserve_saved_destination:
                self.destination_path = ""
                self.destination_create_segments = ()
            self._active_workspace_id = workspace.id
        self.preferred_workspace_id = workspace.id
        parent_id = self.current_folder.id if self.current_folder is not None else None
        self.folder_entries = await self._drime.list_folders(workspace.id, parent_id)
        self.folder_index = min(self.folder_index, max(0, len(self.folder_entries) - 1))
        return self.folder_entries

    async def enter_selected_folder(self) -> str:
        if not self.folder_entries:
            return self.current_folder_path
        self.folder_index = max(0, min(self.folder_index, len(self.folder_entries) - 1))
        self._folder_stack.append(self.folder_entries[self.folder_index])
        self.destination_path = self.current_folder_path
        self.destination_create_segments = ()
        await self.refresh_folders()
        return self.current_folder_path

    async def go_parent_folder(self) -> str:
        if self._folder_stack:
            self._folder_stack.pop()
        self.destination_path = self.current_folder_path
        self.destination_create_segments = ()
        await self.refresh_folders()
        return self.current_folder_path

    def select_current_destination(self) -> str:
        if self.destination_path == self.current_folder_path:
            self.destination_path = self.current_folder_path
            self.destination_create_segments = ()
        self.advance()
        return self.destination_path

    async def preview_destination(self, path: str) -> tuple[str, ...]:
        workspace = self.workspace
        if self._drime is None or workspace is None:
            raise BackupBuilderError("select a Drime workspace first")
        normalized = normalize_destination_path(path)
        segments = normalized.split("/") if normalized else []
        missing: list[str] = []
        prefix: list[str] = []
        for segment in segments:
            prefix.append(segment)
            if missing:
                missing.append("/".join(prefix))
                continue
            folder = await self._drime.resolve_folder(workspace.id, "/".join(prefix))
            if folder is None:
                missing.append("/".join(prefix))
        self.destination_path = normalized
        self.destination_create_segments = tuple(missing)
        return self.destination_create_segments

    async def setup_exclusions(self) -> BackupExclusionEditor:
        self.exclusion_editor = await asyncio.to_thread(
            BackupExclusionEditor, self.source, self.exclude_rules
        )
        return self.exclusion_editor
