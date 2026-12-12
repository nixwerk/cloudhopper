"""Deterministic, hash-aware backup planning."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Callable, Literal

from cloudhopper.errors import (
    DrimeAuthenticationError,
    DrimeDependencyError,
    DrimeServiceError,
    HashingError,
)
from cloudhopper.filters import ExclusionMatcher
from cloudhopper.hashing import HashSnapshot, hash_file
from cloudhopper.jobs.models import (
    BackupProfile,
    DrimeDestination,
    DrimeEndpoint,
    JobProfile,
    LocalEndpoint,
    LocalSource,
    ProfileValidationError,
    RcloneSpec,
)
from cloudhopper.providers.drime import DrimeService, RemoteFileRef, RemoteInventory
from cloudhopper.scanner import BackupScanner, ScannedEntry


class PlannedAction(str, Enum):
    UPLOAD = "upload"
    SKIP = "skip"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class PlannedFile:
    relative_path: str
    local_path: Path
    size: int
    action: PlannedAction
    reason: str
    mtime_ns: int
    ctime_ns: int
    device: int | None
    inode: int | None
    local_sha256: str | None = None
    remote_entry_id: int | None = None
    remote_sha256: str | None = None


@dataclass(frozen=True)
class PlanConflict:
    relative_path: str
    local_kind: Literal["file", "directory"]
    remote_kind: Literal["file", "directory"]
    reason: str


@dataclass(frozen=True)
class PlanIssue:
    relative_path: str
    message: str
    blocks_run: bool = True

@dataclass(frozen=True)
class PlannedDeletion:
    relative_path: str
    remote_entry_id: int
    size: int



@dataclass(frozen=True)
class BackupPlan:
    profile: BackupProfile
    files: tuple[PlannedFile, ...]
    source_files: int
    source_bytes: int
    included_files: int
    included_bytes: int
    excluded_files: int
    excluded_bytes: int
    scan_warnings: tuple[str, ...]
    destination_create_segments: tuple[str, ...]
    conflicts: tuple[PlanConflict, ...]
    issues: tuple[PlanIssue, ...]
    account_id: str | None = None
    sync: bool = False
    deletion_candidates: tuple[PlannedDeletion, ...] = ()

    @property
    def upload_files(self) -> tuple[PlannedFile, ...]:
        return tuple(file for file in self.files if file.action is PlannedAction.UPLOAD)

    @property
    def skip_files(self) -> tuple[PlannedFile, ...]:
        return tuple(file for file in self.files if file.action is PlannedAction.SKIP)

    @property
    def conflict_files(self) -> tuple[PlannedFile, ...]:
        return tuple(
            file for file in self.files if file.action is PlannedAction.CONFLICT
        )

    @property
    def upload_bytes(self) -> int:
        return sum(file.size for file in self.upload_files)

    @property
    def skip_bytes(self) -> int:
        return sum(file.size for file in self.skip_files)

    @property
    def can_run(self) -> bool:
        return (
            not self.conflicts
            and not self.conflict_files
            and not any(issue.blocks_run for issue in self.issues)
        )


class BackupPlanner:
    def __init__(
        self,
        drime: DrimeService,
        *,
        scanner_factory: Callable[[ExclusionMatcher], BackupScanner] = BackupScanner,
        hasher: Callable[[Path], HashSnapshot] = hash_file,
    ) -> None:
        self.drime = drime
        self.scanner_factory = scanner_factory
        self.hasher = hasher

    async def plan(
        self, profile: BackupProfile | JobProfile, *, provision: str = "ephemeral"
    ) -> BackupPlan:
        account_id = None
        sync = False
        if isinstance(profile, JobProfile):
            profile, account_id, sync = _backup_profile_for_job(
                profile, provision=provision
            )
        matcher = ExclusionMatcher(profile.filters.exclude)
        scanner = self.scanner_factory(matcher)
        scan = await asyncio.to_thread(scanner.scan, profile.source)
        issues = [
            PlanIssue(
                warning.relative_path,
                warning.message,
                blocks_run=warning.incomplete,
            )
            for warning in scan.warnings
        ]
        scan_warnings = tuple(
            f"{warning.relative_path or 'source root'}: {warning.message}"
            for warning in scan.warnings
        )

        folder_id, create_segments = await self._resolve_destination(profile)
        if create_segments:
            inventory = RemoteInventory(files=(), folders=())
        else:
            inventory = await self.drime.list_inventory_recursive(
                profile.destination.workspace_id, folder_id
            )

        remote_files, remote_directories, ambiguous_paths = self._normalize_inventory(
            inventory, issues
        )
        local_directories = {
            entry.relative_path
            for entry in scan.entries
            if entry.is_dir and not entry.excluded
        }
        conflicts = self._directory_conflicts(
            local_directories, remote_files, conflicts=[]
        )

        planned_files: list[PlannedFile] = []
        for entry in scan.included_files:
            planned_files.append(
                await self._plan_file(
                    entry,
                    remote_files,
                    remote_directories,
                    ambiguous_paths,
                    issues,
                    profile.comparison.verify_after_upload,
                )
            )

        deletion_candidates: tuple[PlannedDeletion, ...] = ()
        if (
            sync
            and not any(issue.blocks_run for issue in issues)
            and not conflicts
            and not any(
                file.action is PlannedAction.CONFLICT for file in planned_files
            )
        ):
            local_paths = {entry.relative_path for entry in scan.included_files}
            deletion_candidates = tuple(
                PlannedDeletion(path, remote.id, remote.size)
                for path, remote in sorted(remote_files.items())
                if path not in local_paths
                and not _path_is_excluded(matcher, path)
                and not any(
                    parent in local_paths for parent in _parent_paths(path)
                )
            )
        planned_files.sort(key=lambda file: file.relative_path)
        conflicts.sort(key=lambda conflict: (conflict.relative_path, conflict.reason))
        issues.sort(
            key=lambda issue: (issue.relative_path, issue.message, issue.blocks_run)
        )
        return BackupPlan(
            profile=profile,
            files=tuple(planned_files),
            source_files=len(scan.files),
            source_bytes=sum(entry.size for entry in scan.files),
            included_files=len(scan.included_files),
            included_bytes=scan.included_bytes,
            excluded_files=len(scan.excluded_files),
            excluded_bytes=scan.excluded_bytes,
            scan_warnings=scan_warnings,
            destination_create_segments=create_segments,
            conflicts=tuple(conflicts),
            issues=tuple(issues),
            account_id=account_id,
            sync=sync,
            deletion_candidates=deletion_candidates,
        )

    async def _resolve_destination(
        self, profile: BackupProfile
    ) -> tuple[int | None, tuple[str, ...]]:
        workspace_id = profile.destination.workspace_id
        path = profile.destination.path
        if not path:
            folder = await self.drime.resolve_folder(workspace_id, "")
            return (folder.id if folder is not None else None), ()

        segments = path.split("/")
        prefix: list[str] = []
        for index, segment in enumerate(segments):
            prefix.append(segment)
            folder = await self.drime.resolve_folder(workspace_id, "/".join(prefix))
            if folder is None:
                create_paths = tuple(
                    "/".join(segments[:end])
                    for end in range(index + 1, len(segments) + 1)
                )
                return None, create_paths
        return (folder.id if folder is not None else None), ()

    def _normalize_inventory(
        self, inventory: RemoteInventory, issues: list[PlanIssue]
    ) -> tuple[dict[str, RemoteFileRef], set[str], set[str]]:
        remote_files: dict[str, RemoteFileRef] = {}
        ambiguous_paths: set[str] = set()
        for remote_file in inventory.files:
            try:
                path = _safe_relative_path(remote_file.relative_path)
            except ValueError:
                issues.append(
                    PlanIssue(
                        remote_file.relative_path,
                        "Drime inventory contains an unsafe file path",
                    )
                )
                continue
            if path in remote_files:
                ambiguous_paths.add(path)
                issues.append(
                    PlanIssue(path, "Drime inventory contains a duplicate file path")
                )
            else:
                remote_files[path] = remote_file

        remote_directories: set[str] = set()
        for directory in inventory.folders:
            try:
                remote_directories.add(_safe_relative_path(directory))
            except ValueError:
                issues.append(
                    PlanIssue(
                        directory,
                        "Drime inventory contains an unsafe folder path",
                    )
                )
        for path in remote_files:
            remote_directories.update(_parent_paths(path))
        for path in remote_files:
            if path in remote_directories:
                issues.append(
                    PlanIssue(path, "Drime inventory has a file/folder path collision")
                )
                ambiguous_paths.add(path)
        return remote_files, remote_directories, ambiguous_paths

    def _directory_conflicts(
        self,
        local_directories: set[str],
        remote_files: dict[str, RemoteFileRef],
        conflicts: list[PlanConflict],
    ) -> list[PlanConflict]:
        for directory in sorted(local_directories):
            if directory in remote_files:
                conflicts.append(
                    PlanConflict(
                        directory,
                        "directory",
                        "file",
                        "local directory collides with a remote file",
                    )
                )
                continue
            blocking_file = next(
                (
                    parent
                    for parent in _parent_paths(directory)
                    if parent in remote_files
                ),
                None,
            )
            if blocking_file is not None:
                conflicts.append(
                    PlanConflict(
                        directory,
                        "directory",
                        "file",
                        f"remote file blocks the local directory at {blocking_file}",
                    )
                )
        return conflicts

    async def _plan_file(
        self,
        entry: ScannedEntry,
        remote_files: dict[str, RemoteFileRef],
        remote_directories: set[str],
        ambiguous_paths: set[str],
        issues: list[PlanIssue],
        verify_after_upload: bool,
    ) -> PlannedFile:
        path = entry.relative_path
        remote = remote_files.get(path)
        if path in ambiguous_paths:
            return self._planned(entry, PlannedAction.CONFLICT, "ambiguous remote path")
        if path in remote_directories:
            return self._planned(
                entry,
                PlannedAction.CONFLICT,
                "local file collides with a remote directory",
                remote=remote,
            )
        blocking_file = next(
            (parent for parent in _parent_paths(path) if parent in remote_files), None
        )
        if blocking_file is not None:
            return self._planned(
                entry,
                PlannedAction.CONFLICT,
                f"remote file blocks the required parent directory at {blocking_file}",
                remote=remote_files[blocking_file],
            )
        if remote is None:
            snapshot = await self._hash_if_needed(
                entry, issues, required=verify_after_upload
            )
            if verify_after_upload and snapshot is None:
                return self._planned(
                    entry,
                    PlannedAction.CONFLICT,
                    "local file hash unavailable",
                )
            return self._planned(
                entry,
                PlannedAction.UPLOAD,
                "new file",
                snapshot=snapshot,
            )

        if remote.size != entry.size:
            snapshot = await self._hash_if_needed(
                entry, issues, required=verify_after_upload
            )
            if verify_after_upload and snapshot is None:
                return self._planned(
                    entry,
                    PlannedAction.CONFLICT,
                    "local file hash unavailable",
                    remote=remote,
                )
            return self._planned(
                entry,
                PlannedAction.UPLOAD,
                "size mismatch",
                snapshot=snapshot,
                remote=remote,
            )

        snapshot = await self._hash_if_needed(entry, issues, required=True)
        if snapshot is None:
            return self._planned(
                entry,
                PlannedAction.CONFLICT,
                "local file hash unavailable",
                remote=remote,
            )

        remote_sha256 = _valid_sha256(remote.file_hash)
        if remote_sha256 is not None:
            if snapshot.sha256 == remote_sha256:
                return self._planned(
                    entry,
                    PlannedAction.SKIP,
                    "sha256 match",
                    snapshot=snapshot,
                    remote=remote,
                    remote_sha256=remote_sha256,
                )
            return self._planned(
                entry,
                PlannedAction.UPLOAD,
                "sha256 mismatch",
                snapshot=snapshot,
                remote=remote,
                remote_sha256=remote_sha256,
            )

        try:
            integrity = await self.drime.verify_hash(remote.id, snapshot.sha256)
        except (DrimeAuthenticationError, DrimeDependencyError):
            raise
        except DrimeServiceError:
            integrity = "unknown"
        if integrity == "match":
            return self._planned(
                entry,
                PlannedAction.SKIP,
                "provider integrity match",
                snapshot=snapshot,
                remote=remote,
            )
        reason = (
            "provider integrity mismatch"
            if integrity == "mismatch"
            else "remote equality unknown"
        )
        return self._planned(
            entry,
            PlannedAction.UPLOAD,
            reason,
            snapshot=snapshot,
            remote=remote,
        )

    async def _hash_if_needed(
        self,
        entry: ScannedEntry,
        issues: list[PlanIssue],
        *,
        required: bool,
    ) -> HashSnapshot | None:
        if not required:
            return None
        try:
            snapshot = await asyncio.to_thread(self.hasher, entry.path)
        except HashingError as exc:
            issues.append(PlanIssue(entry.relative_path, str(exc)))
            return None
        if not _matches_scanned_entry(snapshot, entry):
            issues.append(
                PlanIssue(
                    entry.relative_path,
                    "source changed after scan; create a new plan",
                )
            )
            return None
        return snapshot

    def _planned(
        self,
        entry: ScannedEntry,
        action: PlannedAction,
        reason: str,
        *,
        snapshot: HashSnapshot | None = None,
        remote: RemoteFileRef | None = None,
        remote_sha256: str | None = None,
    ) -> PlannedFile:
        return PlannedFile(
            relative_path=entry.relative_path,
            local_path=entry.path,
            size=entry.size,
            action=action,
            reason=reason,
            mtime_ns=entry.mtime_ns,
            ctime_ns=entry.ctime_ns,
            device=entry.device,
            inode=entry.inode,
            local_sha256=snapshot.sha256 if snapshot is not None else None,
            remote_entry_id=remote.id if remote is not None else None,
            remote_sha256=remote_sha256,
        )


def _backup_profile_for_job(
    job: JobProfile, *, provision: str
) -> tuple[BackupProfile, str, bool]:
    source = job.source_endpoint
    destination = job.destination_endpoint
    if not isinstance(source, LocalEndpoint) or not isinstance(
        destination, DrimeEndpoint
    ):
        raise ProfileValidationError(
            "Drime job planning requires a local source and Drime destination"
        )
    profile = BackupProfile(
        schema_version=1,
        profile_id=job.profile_id,
        name=job.name,
        source=LocalSource(source.path, source.follow_symlinks),
        destination=DrimeDestination(
            "env:DRIME_TOKEN",
            destination.workspace_id,
            destination.workspace_name,
            destination.path,
        ),
        filters=job.filters,
        comparison=job.comparison,
        rclone=RcloneSpec(
            provision=provision,
            transfers=job.rclone.transfers,
            checkers=job.rclone.checkers,
        ),
    )
    return profile, destination.account_id, job.operation.mode == "sync"


def _valid_sha256(value: str | None) -> str | None:
    if value is None or re.fullmatch(r"[0-9a-fA-F]{64}", value) is None:
        return None
    return value.lower()


def _safe_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("unsafe relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("unsafe relative path")
    return path.as_posix()


def _parent_paths(path: str) -> tuple[str, ...]:
    parts = path.split("/")
    return tuple("/".join(parts[:index]) for index in range(1, len(parts)))

def _path_is_excluded(matcher: ExclusionMatcher, path: str) -> bool:
    return matcher.is_excluded(path) or any(
        matcher.is_excluded(parent, is_dir=True) for parent in _parent_paths(path)
    )



def _matches_scanned_entry(snapshot: HashSnapshot, entry: ScannedEntry) -> bool:
    return (
        snapshot.size == entry.size
        and snapshot.mtime_ns == entry.mtime_ns
        and snapshot.ctime_ns == entry.ctime_ns
        and snapshot.device == entry.device
        and snapshot.inode == entry.inode
    )
