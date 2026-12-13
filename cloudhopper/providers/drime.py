"""Native Drime workspace, folder, and metadata operations."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

from cloudhopper.errors import (
    DestinationResolutionError,
    DrimeDependencyError,
    DrimeResponseError,
    DrimeServiceError,
)
from cloudhopper.errors import (
    DrimeAuthenticationError as CloudDrimeAuthenticationError,
)
from cloudhopper.jobs.models import normalize_destination_path
from cloudhopper.models import Entry, Location
from cloudhopper.providers.base import ProviderCapabilities


@dataclass(frozen=True)
class WorkspaceRef:
    id: int
    name: str


@dataclass(frozen=True)
class RemoteFolderRef:
    id: int | None
    name: str
    path: str
    workspace_id: int


@dataclass(frozen=True)
class RemoteFileRef:
    id: int
    relative_path: str
    size: int
    # Provider-declared metadata, not authoritative integrity evidence.
    file_hash: str | None
    client_last_modified: int | None


@dataclass(frozen=True)
class RemoteInventory:
    files: tuple[RemoteFileRef, ...]
    folders: tuple[str, ...]


IntegrityStatusName = Literal["verified", "mismatch", "unverified"]


@dataclass(frozen=True)
class RemoteIntegrityVerification:
    entry_id: int
    expected_sha256: str
    server_sha256: str | None
    status: IntegrityStatusName
    reason: str | None = None

    @property
    def verified(self) -> bool:
        return self.status == "verified"


class DrimeService:
    def __init__(
        self,
        token: str | None = None,
        *,
        client: Any | None = None,
        manager_factory: Any | None = None,
        integrity_service_factory: Any | None = None,
    ) -> None:
        if client is None and not token:
            raise CloudDrimeAuthenticationError("Drime credential is empty")
        if client is None:
            try:
                from pydrime import DrimeClient
            except ImportError as exc:
                raise DrimeDependencyError(
                    "PyDrime is not installed; use cloudhopper[drime]"
                ) from exc
            client = DrimeClient(token=token)
        if manager_factory is None:
            try:
                from pydrime import FileEntriesManager
            except ImportError as exc:
                raise DrimeDependencyError(
                    "PyDrime is not installed; use cloudhopper[drime]"
                ) from exc
            manager_factory = FileEntriesManager
        self._client = client
        self._manager_factory = manager_factory
        self._integrity_service_factory = integrity_service_factory
        self._integrity_service_instance = None

    async def list_workspaces(self) -> list[WorkspaceRef]:
        response = await self._invoke(self._client.get_workspaces)
        if isinstance(response, list):
            items = response
        elif isinstance(response, Mapping):
            items = response.get("workspaces")
            if items is None and isinstance(response.get("data"), list):
                items = response["data"]
        else:
            items = None
        if not isinstance(items, list):
            raise DrimeResponseError("Drime returned an invalid workspace list")

        workspaces = [_workspace_ref(item) for item in items]
        workspaces.sort(key=lambda workspace: (workspace.name.casefold(), workspace.id))
        return workspaces

    async def list_folders(
        self,
        workspace_id: int,
        parent_id: int | None,
        *,
        parent_path: str = "",
    ) -> list[RemoteFolderRef]:
        path = normalize_destination_path(parent_path)
        entries = await self._invoke(
            self._list_folder_entries_sync, workspace_id, parent_id
        )
        folders = [
            _folder_ref(
                entry, workspace_id, _join_remote_path(path, _entry_name(entry))
            )
            for entry in entries
            if _is_folder(entry)
        ]
        folders.sort(key=lambda folder: (folder.name.casefold(), folder.id or 0))
        return folders

    async def resolve_folder(
        self, workspace_id: int, path: str
    ) -> RemoteFolderRef | None:
        normalized = normalize_destination_path(path)
        folder_id = await self._invoke(
            self._resolve_folder_id_sync, workspace_id, normalized
        )
        if normalized and folder_id is None:
            return None
        name = normalized.rsplit("/", 1)[-1] if normalized else ""
        return RemoteFolderRef(folder_id, name, normalized, workspace_id)

    async def ensure_folder(self, workspace_id: int, path: str) -> RemoteFolderRef:
        normalized = normalize_destination_path(path)
        folder_id = await self._invoke(
            self._ensure_folder_id_sync, workspace_id, normalized
        )
        if normalized and folder_id is None:
            raise DestinationResolutionError(
                "Drime did not resolve the created destination"
            )
        name = normalized.rsplit("/", 1)[-1] if normalized else ""
        return RemoteFolderRef(folder_id, name, normalized, workspace_id)

    async def list_files_recursive(
        self, workspace_id: int, folder_id: int | None
    ) -> list[RemoteFileRef]:
        entries = await self._invoke(
            self._list_files_recursive_sync, workspace_id, folder_id
        )
        return [
            _remote_file_ref(entry, relative_path) for entry, relative_path in entries
        ]

    async def list_inventory_recursive(
        self, workspace_id: int, folder_id: int | None
    ) -> RemoteInventory:
        raw_files, folders = await self._invoke(
            self._list_inventory_recursive_sync, workspace_id, folder_id
        )
        files = tuple(
            _remote_file_ref(entry, relative_path) for entry, relative_path in raw_files
        )
        return RemoteInventory(
            files=files,
            folders=tuple(sorted(folders, key=lambda path: (path.casefold(), path))),
        )

    async def get_file_entry(self, entry_id: int, workspace_id: int) -> RemoteFileRef:
        response = await self._invoke(
            self._client.get_file_entry, entry_id, workspace_id=workspace_id
        )
        entry = _unwrap_file_entry(response)
        return _remote_file_ref(entry, _entry_name(entry))

    async def verify_integrity(
        self, entry_id: int, expected_sha256: str
    ) -> RemoteIntegrityVerification:
        result = await self._invoke(
            self._get_integrity_service().verify_entry,
            entry_id,
            expected_sha256,
        )
        try:
            status = result.status.value
        except AttributeError:
            raise DrimeResponseError(
                "PyDrime returned an unsupported integrity status"
            ) from None
        if not isinstance(status, str) or status not in {
            "verified",
            "mismatch",
            "unverified",
        }:
            raise DrimeResponseError("PyDrime returned an unsupported integrity status")
        try:
            return RemoteIntegrityVerification(
                entry_id=result.entry_id,
                expected_sha256=result.expected_sha256,
                server_sha256=result.server_sha256,
                status=status,
                reason=result.reason,
            )
        except AttributeError:
            raise DrimeResponseError(
                "PyDrime returned an invalid integrity result"
            ) from None

    def _get_integrity_service(self) -> Any:
        if self._integrity_service_instance is None:
            factory = self._integrity_service_factory
            if factory is None:
                try:
                    from pydrime import IntegrityService
                except ImportError as exc:
                    raise DrimeDependencyError(
                        "PyDrime with integrity support is not installed; "
                        "use cloudhopper[drime]"
                    ) from exc
                factory = IntegrityService
            self._integrity_service_instance = factory(self._client)
        return self._integrity_service_instance

    async def set_client_mtime(self, entry_id: int, epoch_ms: int) -> None:
        await self._invoke(
            self._client.set_file_metadata, entry_id, last_modified=epoch_ms
        )

    async def trash_file_entries(
        self, workspace_id: int, entry_ids: tuple[int, ...] | list[int]
    ) -> None:
        if isinstance(workspace_id, bool) or not isinstance(workspace_id, int):
            raise TypeError("workspace_id must be an integer")
        if workspace_id <= 0:
            raise ValueError("workspace_id must be positive")
        ids = tuple(entry_ids)
        if any(
            isinstance(entry_id, bool) or not isinstance(entry_id, int) or entry_id <= 0
            for entry_id in ids
        ):
            raise ValueError("Drime entry IDs must be positive integers")
        if not ids:
            return
        await self._invoke(
            self._client.delete_file_entries,
            list(ids),
            delete_forever=False,
            workspace_id=workspace_id,
        )

    async def _invoke(self, function: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(function, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "DrimeAuthenticationError":
                raise CloudDrimeAuthenticationError(
                    "Drime authentication failed"
                ) from None
            if type(exc).__name__ in {
                "DrimeNotFoundError",
                "DrimeFileNotFoundError",
            }:
                raise DestinationResolutionError(
                    "Drime resource was not found"
                ) from None
            raise DrimeServiceError("Drime request failed") from None

    def _manager(self, workspace_id: int) -> Any:
        return self._manager_factory(self._client, workspace_id=workspace_id)

    def _list_folder_entries_sync(
        self, workspace_id: int, parent_id: int | None
    ) -> list[Any]:
        return self._manager(workspace_id).get_all_in_folder(
            folder_id=parent_id, use_cache=False
        )

    def _resolve_folder_id_sync(self, workspace_id: int, path: str) -> int | None:
        manager = self._manager(workspace_id)
        if not path:
            return manager.root_folder_id
        return manager.ensure_folder_path(path, create_if_missing=False)

    def _ensure_folder_id_sync(self, workspace_id: int, path: str) -> int | None:
        manager = self._manager(workspace_id)
        if not path:
            return manager.root_folder_id
        return manager.ensure_folder_path(path, create_if_missing=True)

    def _list_files_recursive_sync(
        self, workspace_id: int, folder_id: int | None
    ) -> list[tuple[Any, str]]:
        manager = self._manager(workspace_id)
        entries: list[tuple[Any, str]] = []
        for batch in manager.iter_all_recursive(folder_id=folder_id):
            entries.extend(batch)
        return entries

    def _list_inventory_recursive_sync(
        self, workspace_id: int, folder_id: int | None
    ) -> tuple[list[tuple[Any, str]], list[str]]:
        manager = self._manager(workspace_id)
        files: list[tuple[Any, str]] = []
        folders: list[str] = []
        visited: set[int] = set()

        def visit(parent_id: int | None, parent_path: str) -> None:
            if parent_id is not None:
                if parent_id in visited:
                    return
                visited.add(parent_id)
            entries = manager.get_all_in_folder(folder_id=parent_id, use_cache=False)
            for entry in entries:
                path = _join_remote_path(parent_path, _entry_name(entry))
                _validate_inventory_path(path)
                if _is_folder(entry):
                    entry_id = _field(entry, "id")
                    if isinstance(entry_id, bool) or not isinstance(entry_id, int):
                        raise DrimeResponseError("Drime folder has an invalid ID")
                    folders.append(path)
                    visit(entry_id, path)
                else:
                    files.append((entry, path))

        visit(folder_id, "")
        return files, folders


class DrimeEnhancement:
    name = "drime"

    def __init__(self, token: str, workspace_id: int = 0) -> None:
        try:
            from pydrime import DrimeClient
        except ImportError as exc:
            raise DrimeDependencyError(
                "PyDrime is not installed; use cloudhopper[drime]"
            ) from exc
        self._client = DrimeClient(token=token)
        self.workspace_id = workspace_id

    async def capabilities(self, location: Location) -> ProviderCapabilities:
        return ProviderCapabilities(
            metadata=True,
            trash=True,
            restore=True,
            sharing=True,
            history=True,
            workspaces=True,
        )

    async def workspaces(self) -> Any:
        return await asyncio.to_thread(self._client.get_workspaces)

    async def enrich(self, entry: Entry) -> tuple[Entry, dict[str, Any]]:
        return entry, {"provider": "drime", "status": "binding-required"}


def _workspace_ref(value: Any) -> WorkspaceRef:
    entry_id = _field(value, "id")
    name = _field(value, "name")
    if isinstance(entry_id, bool) or not isinstance(entry_id, int):
        raise DrimeResponseError("Drime workspace has an invalid ID")
    if not isinstance(name, str) or not name.strip():
        raise DrimeResponseError("Drime workspace has an invalid name")
    return WorkspaceRef(entry_id, name.strip())


def _folder_ref(value: Any, workspace_id: int, path: str) -> RemoteFolderRef:
    entry_id = _field(value, "id")
    if isinstance(entry_id, bool) or not isinstance(entry_id, int):
        raise DrimeResponseError("Drime folder has an invalid ID")
    return RemoteFolderRef(entry_id, _entry_name(value), path, workspace_id)


def _remote_file_ref(value: Any, relative_path: str) -> RemoteFileRef:
    entry = _unwrap_file_entry(value)
    entry_id = _field(entry, "id")
    size = _field(entry, "file_size", _field(entry, "size"))
    if isinstance(entry_id, bool) or not isinstance(entry_id, int):
        raise DrimeResponseError("Drime file has an invalid ID")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise DrimeResponseError("Drime file has an invalid size")
    path = PurePosixPath(relative_path)
    if path.is_absolute() or any(part in {".", ".."} for part in path.parts):
        raise DrimeResponseError("Drime returned an unsafe file path")
    digest = _field(entry, "file_hash")
    if not isinstance(digest, str) or not digest:
        digest = None
    modified = _field(entry, "client_last_modified")
    if isinstance(modified, bool) or not isinstance(modified, int):
        modified = None
    return RemoteFileRef(entry_id, path.as_posix(), size, digest, modified)


def _unwrap_file_entry(value: Any) -> Any:
    if isinstance(value, Mapping):
        for key in ("fileEntry", "data"):
            nested = value.get(key)
            if isinstance(nested, Mapping):
                return nested
    return value


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _entry_name(value: Any) -> str:
    name = _field(value, "name")
    if not isinstance(name, str) or not name:
        raise DrimeResponseError("Drime entry has an invalid name")
    return name


def _is_folder(value: Any) -> bool:
    is_folder = _field(value, "is_folder")
    if isinstance(is_folder, bool):
        return is_folder
    return _field(value, "type") == "folder"


def _join_remote_path(parent: str, name: str) -> str:
    return f"{parent}/{name}" if parent else name


def _validate_inventory_path(path: str) -> None:
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise DrimeResponseError("Drime returned an unsafe inventory path")
