"""Backup execution preflight and API/rclone binding checks."""

from __future__ import annotations

import asyncio
import inspect
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from cloudhopper.backends.rclone import (
    RcloneCancelledError,
    RcloneError,
    RcloneRunner,
)
from cloudhopper.backends.rclone_config import (
    ProvisionedRcloneRemote,
    RcloneRemoteProvisioner,
)
from cloudhopper.credentials import CredentialResolutionError, CredentialResolver
from cloudhopper.errors import (
    BackupConflictError,
    DestinationResolutionError,
    DrimeAuthenticationError,
    DrimeServiceError,
    ProviderBindingError,
    VerificationError,
    WorkspaceNotFoundError,
)
from cloudhopper.models import Location
from cloudhopper.planner import BackupPlan
from cloudhopper.providers.drime import (
    DrimeService,
    RemoteFileRef,
    RemoteFolderRef,
    RemoteIntegrityVerification,
    RemoteInventory,
    WorkspaceRef,
)
from cloudhopper.remotes.store import RemoteAccountStore, RemoteRegistryError


def _remote_file_map(inventory: RemoteInventory) -> dict[str, RemoteFileRef]:
    remote_files: dict[str, RemoteFileRef] = {}
    for remote in inventory.files:
        path = remote.relative_path
        if (
            not isinstance(path, str)
            or not path
            or path.startswith("/")
            or "\\" in path
            or "\x00" in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise VerificationError("Drime inventory contains an unsafe file path")
        if path in remote_files:
            raise VerificationError(
                f"Drime inventory contains a duplicate file path: {path}"
            )
        remote_files[path] = remote
    return remote_files


@dataclass(frozen=True)
class ExecutionBinding:
    profile_id: str
    workspace: WorkspaceRef
    destination_folder: RemoteFolderRef
    rclone_remote: ProvisionedRcloneRemote


class BackupPhase(str, Enum):
    VALIDATING = "VALIDATING"
    CREATING_DESTINATION = "CREATING_DESTINATION"
    VERIFYING_BINDING = "VERIFYING_BINDING"
    WRITING_TRANSFER_MANIFEST = "WRITING_TRANSFER_MANIFEST"
    TRANSFERRING = "TRANSFERRING"
    VERIFYING_UPLOADS = "VERIFYING_UPLOADS"
    RESTORING_METADATA = "RESTORING_METADATA"
    TRASHING = "TRASHING"
    DONE = "DONE"


@dataclass(frozen=True)
class BackupEvent:
    phase: BackupPhase
    message: str
    completed_files: int | None = None
    total_files: int | None = None
    completed_bytes: int | None = None
    total_bytes: int | None = None


@dataclass(frozen=True)
class BackupFileResult:
    relative_path: str
    state: Literal[
        "uploaded_verified",
        "uploaded_unverified",
        "metadata_repaired",
        "metadata_repair_failed",
        "upload_failed",
        "trashed",
    ]
    verified: bool | None
    metadata_repaired: bool | None
    message: str | None = None


@dataclass(frozen=True)
class BackupResult:
    status: Literal[
        "no_op", "completed", "completed_with_warnings", "failed", "cancelled"
    ]
    files: tuple[BackupFileResult, ...]
    warnings: tuple[str, ...] = ()


EventCallback = Callable[[BackupEvent], Awaitable[None] | None]


class BackupExecutor:
    @staticmethod
    async def _emit(
        callback: EventCallback | None,
        event: BackupEvent,
    ) -> None:
        if callback is None:
            return
        result = callback(event)
        if inspect.isawaitable(result):
            await result

    def __init__(
        self,
        drime: DrimeService,
        rclone: RcloneRunner,
        *,
        credential_resolver: CredentialResolver | None = None,
        provisioner: RcloneRemoteProvisioner | None = None,
        remote_store: RemoteAccountStore | None = None,
    ) -> None:
        self.drime = drime
        self.rclone = rclone
        self.credential_resolver = credential_resolver or CredentialResolver()
        self.provisioner = provisioner or RcloneRemoteProvisioner(rclone)

        self.remote_store = remote_store

    async def preflight(
        self,
        plan: BackupPlan,
        *,
        create_destination: bool = False,
        vault_password: str | None = None,
        resolved_token: str | None = None,
        account_id: str | None = None,
        on_event: EventCallback | None = None,
    ) -> ExecutionBinding:
        await self._emit(
            on_event, BackupEvent(BackupPhase.VALIDATING, "Validating backup plan")
        )
        if not plan.can_run:
            raise BackupConflictError(
                "backup plan has conflicts or incomplete source-scan evidence"
            )
        await asyncio.to_thread(self._validate_upload_sources, plan)

        profile = plan.profile
        if resolved_token is None:
            credential_ref = profile.destination.credential_ref
            if plan.account_id is not None:
                if self.remote_store is None:
                    raise DrimeAuthenticationError(
                        "job account credentials require the remote-account registry"
                    )
                try:
                    account = self.remote_store.get(plan.account_id)
                except RemoteRegistryError as exc:
                    raise DrimeAuthenticationError(
                        "could not load the configured Drime account"
                    ) from exc
                if account is None:
                    raise DrimeAuthenticationError(
                        "the configured Drime account no longer exists"
                    )
                credential_ref = account.credential_ref
            try:
                token = self.credential_resolver.resolve(
                    credential_ref,
                    vault_password=vault_password,
                )
            except CredentialResolutionError as exc:
                raise DrimeAuthenticationError(
                    "could not resolve the configured Drime credential"
                ) from exc
        else:
            token = resolved_token

        workspaces = await self.drime.list_workspaces()
        workspace = next(
            (
                item
                for item in workspaces
                if item.id == profile.destination.workspace_id
            ),
            None,
        )
        if workspace is None:
            raise WorkspaceNotFoundError(
                "the selected Drime workspace is no longer available"
            )

        folder = await self.drime.resolve_folder(
            profile.destination.workspace_id, profile.destination.path
        )
        if folder is None:
            if not plan.destination_create_segments:
                raise DestinationResolutionError(
                    "destination changed after planning; create a new plan"
                )
            if not create_destination:
                raise DestinationResolutionError(
                    "destination creation requires explicit run confirmation"
                )
            await self._emit(
                on_event,
                BackupEvent(
                    BackupPhase.CREATING_DESTINATION,
                    "Creating reviewed Drime destination",
                ),
            )
            await self.drime.ensure_folder(
                profile.destination.workspace_id, profile.destination.path
            )
            folder = await self.drime.resolve_folder(
                profile.destination.workspace_id, profile.destination.path
            )
            if folder is None:
                raise DestinationResolutionError(
                    "Drime destination could not be resolved after creation"
                )
        if (
            folder.workspace_id != profile.destination.workspace_id
            or folder.path != profile.destination.path
        ):
            raise DestinationResolutionError(
                "resolved Drime destination does not match the reviewed path"
            )

        await self._emit(
            on_event,
            BackupEvent(BackupPhase.VERIFYING_BINDING, "Checking Drime/rclone binding"),
        )
        remote = await self.provisioner.provision(
            profile, token, account_id=account_id or plan.account_id
        )
        location = Location.remote_path(remote.name, profile.destination.path)
        try:
            await self.rclone.list_entries(location, extra_env=remote.extra_env)
        except RcloneError as exc:
            raise ProviderBindingError(
                "the selected Drime destination is not visible through rclone"
            ) from exc

        return ExecutionBinding(
            profile_id=profile.profile_id,
            workspace=workspace,
            destination_folder=folder,
            rclone_remote=remote,
        )

    async def execute(
        self,
        plan: BackupPlan,
        *,
        create_destination: bool = False,
        vault_password: str | None = None,
        resolved_token: str | None = None,
        account_id: str | None = None,
        confirm_deletions: bool = False,
        on_event: EventCallback | None = None,
    ) -> BackupResult:
        if not plan.can_run:
            raise BackupConflictError(
                "backup plan has conflicts or incomplete source-scan evidence"
            )
        if plan.deletion_candidates and not plan.sync:
            raise BackupConflictError("deletion candidates require a sync plan")
        if plan.deletion_candidates and confirm_deletions is not True:
            raise BackupConflictError("sync deletion requires explicit confirmation")
        if not plan.upload_files and not plan.deletion_candidates:
            await self._emit(
                on_event, BackupEvent(BackupPhase.DONE, "No files to upload")
            )
            return BackupResult("no_op", ())

        binding = await self.preflight(
            plan,
            create_destination=create_destination,
            vault_password=vault_password,
            resolved_token=resolved_token,
            account_id=account_id,
            on_event=on_event,
        )
        if not plan.upload_files:
            inventory = await self.drime.list_inventory_recursive(
                plan.profile.destination.workspace_id,
                binding.destination_folder.id,
            )
            remote_files = {file.relative_path: file for file in inventory.files}
            results = await self._trash_confirmed_deletions(
                plan, remote_files, on_event=on_event
            )
            await self._emit(on_event, BackupEvent(BackupPhase.DONE, "Sync completed"))
            return BackupResult("completed", results)
        if plan.deletion_candidates:
            inventory = await self.drime.list_inventory_recursive(
                plan.profile.destination.workspace_id,
                binding.destination_folder.id,
            )
            self._validate_deletion_candidates(
                plan, {file.relative_path: file for file in inventory.files}
            )
        await self._emit(
            on_event,
            BackupEvent(
                BackupPhase.WRITING_TRANSFER_MANIFEST,
                "Preparing planner-approved transfer manifest",
            ),
        )
        await self._emit(
            on_event,
            BackupEvent(
                BackupPhase.TRANSFERRING,
                f"Uploading {len(plan.upload_files)} selected files",
                total_files=len(plan.upload_files),
                total_bytes=sum(file.size for file in plan.upload_files),
            ),
        )

        async def report_progress(message: str) -> None:
            await self._emit(
                on_event,
                BackupEvent(
                    BackupPhase.TRANSFERRING,
                    message,
                    total_files=len(plan.upload_files),
                    total_bytes=sum(file.size for file in plan.upload_files),
                ),
            )

        try:
            await self.rclone.copy_selected_tree(
                plan.profile.source.path,
                binding.rclone_remote.destination,
                [file.relative_path for file in plan.upload_files],
                status_callback=report_progress,
                extra_env=binding.rclone_remote.extra_env,
            )
        except RcloneCancelledError:
            message = "backup transfer cancelled"
            files = tuple(
                BackupFileResult(
                    file.relative_path, "upload_failed", None, None, message
                )
                for file in plan.upload_files
            )
            await self._emit(on_event, BackupEvent(BackupPhase.DONE, message))
            return BackupResult("cancelled", files, (message,))
        except RcloneError:
            message = "rclone transfer failed"
            files = tuple(
                BackupFileResult(
                    file.relative_path, "upload_failed", None, None, message
                )
                for file in plan.upload_files
            )
            await self._emit(on_event, BackupEvent(BackupPhase.DONE, message))
            return BackupResult("failed", files, (message,))

        await self._emit(
            on_event,
            BackupEvent(
                BackupPhase.VERIFYING_UPLOADS,
                (
                    "Verifying uploaded files with Drime"
                    if plan.profile.comparison.verify_after_upload
                    else "Post-transfer verification disabled"
                ),
            ),
        )
        inventory = await self.drime.list_inventory_recursive(
            plan.profile.destination.workspace_id,
            binding.destination_folder.id,
        )
        remote_files = _remote_file_map(inventory)
        results: list[BackupFileResult] = []
        warnings: list[str] = []
        for planned in plan.upload_files:
            remote = remote_files.get(planned.relative_path)
            if remote is None:
                raise VerificationError(
                    f"uploaded file is missing from Drime: {planned.relative_path}"
                )
            if remote.size != planned.size:
                raise VerificationError(
                    f"uploaded file size mismatch: {planned.relative_path}"
                )
            if plan.profile.comparison.verify_after_upload:
                verification = await self._verify_uploaded_file(
                    remote, planned.local_sha256
                )
                if verification.status == "mismatch":
                    raise VerificationError(
                        f"uploaded file integrity mismatch: {planned.relative_path}\n"
                        f"entry ID: {remote.id}\n"
                        f"expected: {planned.local_sha256}\n"
                        f"server:   {verification.server_sha256 or 'unavailable'}"
                    )
                if verification.status == "unverified":
                    reason = (
                        verification.reason or "no trustworthy result was established"
                    )
                    raise VerificationError(
                        f"uploaded file could not be verified: "
                        f"{planned.relative_path}\n"
                        f"entry ID: {remote.id}\n"
                        f"reason: {reason}"
                    )
                if verification.status != "verified":
                    raise VerificationError(
                        "PyDrime returned an unsupported integrity status"
                    )
                verified = True
            else:
                verified = None
                warnings.append(
                    f"post-upload verification disabled: {planned.relative_path}"
                )
            metadata_repaired: bool | None = None
            state = "uploaded_verified" if verified else "uploaded_unverified"
            message = "verification disabled" if verified is None else None
            if plan.profile.comparison.preserve_mtime:
                await self._emit(
                    on_event,
                    BackupEvent(
                        BackupPhase.RESTORING_METADATA,
                        f"Restoring client mtime: {planned.relative_path}",
                    ),
                )
                try:
                    await self.drime.set_client_mtime(
                        remote.id, planned.mtime_ns // 1_000_000
                    )
                except DrimeServiceError:
                    metadata_repaired = False
                    state = "metadata_repair_failed"
                    message = f"client mtime repair failed: {planned.relative_path}"
                    warnings.append(message)
                else:
                    metadata_repaired = True
                    state = "metadata_repaired"
            results.append(
                BackupFileResult(
                    planned.relative_path,
                    state,
                    verified,
                    metadata_repaired,
                    message,
                )
            )

        if plan.deletion_candidates:
            results.extend(
                await self._trash_confirmed_deletions(
                    plan, remote_files, on_event=on_event
                )
            )
        status = "completed_with_warnings" if warnings else "completed"
        await self._emit(on_event, BackupEvent(BackupPhase.DONE, "Backup completed"))
        return BackupResult(status, tuple(results), tuple(warnings))

    async def _verify_uploaded_file(
        self, remote: RemoteFileRef, expected_sha256: str | None
    ) -> RemoteIntegrityVerification:
        if expected_sha256 is None:
            raise VerificationError(
                "post-transfer verification requires a local SHA-256"
            )
        return await self.drime.verify_integrity(remote.id, expected_sha256)

    async def _trash_confirmed_deletions(
        self,
        plan: BackupPlan,
        remote_files: dict[str, RemoteFileRef],
        *,
        on_event: EventCallback | None,
    ) -> tuple[BackupFileResult, ...]:
        self._validate_deletion_candidates(plan, remote_files)
        await self._emit(
            on_event,
            BackupEvent(
                BackupPhase.TRASHING,
                f"Moving {len(plan.deletion_candidates)} reviewed files to Drime trash",
                total_files=len(plan.deletion_candidates),
                total_bytes=sum(
                    candidate.size for candidate in plan.deletion_candidates
                ),
            ),
        )
        await self.drime.trash_file_entries(
            plan.profile.destination.workspace_id,
            tuple(candidate.remote_entry_id for candidate in plan.deletion_candidates),
        )
        return tuple(
            BackupFileResult(candidate.relative_path, "trashed", None, None)
            for candidate in plan.deletion_candidates
        )

    @staticmethod
    def _validate_deletion_candidates(
        plan: BackupPlan, remote_files: dict[str, RemoteFileRef]
    ) -> None:
        for candidate in plan.deletion_candidates:
            remote = remote_files.get(candidate.relative_path)
            if (
                remote is None
                or remote.id != candidate.remote_entry_id
                or remote.size != candidate.size
            ):
                raise BackupConflictError(
                    "sync deletion candidate changed after planning; create a new plan"
                )

    @staticmethod
    def _validate_upload_sources(plan: BackupPlan) -> None:
        source_root = plan.profile.source.path
        for planned in plan.upload_files:
            parts = planned.relative_path.split("/")
            if (
                not planned.relative_path
                or planned.relative_path.startswith("/")
                or any(part in {"", ".", ".."} for part in parts)
                or planned.local_path != source_root.joinpath(*parts)
            ):
                raise BackupConflictError(
                    f"source path changed after planning: {planned.relative_path}"
                )
            try:
                metadata = planned.local_path.lstat()
            except OSError as exc:
                raise BackupConflictError(
                    f"source changed after planning: {planned.relative_path}"
                ) from exc
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_size != planned.size
                or metadata.st_mtime_ns != planned.mtime_ns
                or metadata.st_ctime_ns != planned.ctime_ns
                or getattr(metadata, "st_dev", None) != planned.device
                or getattr(metadata, "st_ino", None) != planned.inode
            ):
                raise BackupConflictError(
                    f"source changed after planning: {planned.relative_path}"
                )
