"""Immutable backup job models and their validation rules."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Literal


class ProfileValidationError(ValueError):
    """A backup profile contains an unsupported or unsafe value."""


def validate_credential_reference(reference: str) -> str:
    if not isinstance(reference, str) or not reference:
        raise ProfileValidationError("credential reference cannot be empty")
    if any(character.isspace() for character in reference):
        raise ProfileValidationError("credential reference cannot contain whitespace")

    if reference.startswith("env:"):
        name = reference[4:]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ProfileValidationError(
                "environment credential reference must use env:NAME"
            )
        return reference

    parts = reference.split(":", 2)
    if len(parts) == 3 and parts[0] == "vaultconfig" and parts[1] and parts[2]:
        return reference
    raise ProfileValidationError(
        "credential reference must use env:NAME or vaultconfig:PROFILE:KEY"
    )


def normalize_destination_path(path: str) -> str:
    if not isinstance(path, str):
        raise ProfileValidationError("destination path must be a string")
    if "\x00" in path or "\\" in path or ":" in path:
        raise ProfileValidationError(
            "destination path must use relative POSIX path syntax"
        )
    if path.startswith("//"):
        raise ProfileValidationError(
            "destination path cannot use workspace or remote syntax"
        )

    normalized = path
    normalized = normalized.removeprefix("/")
    normalized = normalized.removesuffix("/")
    if "//" in normalized:
        raise ProfileValidationError(
            "destination path cannot contain empty path segments"
        )
    if not normalized:
        return ""

    segments = normalized.split("/")
    if any(not segment for segment in segments):
        raise ProfileValidationError(
            "destination path cannot contain empty path segments"
        )
    if any(segment in {".", ".."} for segment in segments):
        raise ProfileValidationError(
            "destination path cannot contain '.' or '..' segments"
        )
    return "/".join(segments)


def _absolute_path(path: Path) -> bool:
    return path.is_absolute() or PureWindowsPath(str(path)).is_absolute()


@dataclass(frozen=True)
class LocalSource:
    path: Path
    follow_symlinks: bool = False

    def __post_init__(self) -> None:
        try:
            path = Path(os.path.expanduser(os.fspath(self.path)))
        except (TypeError, ValueError) as exc:
            raise ProfileValidationError(
                "source path must be a filesystem path"
            ) from exc
        if "\x00" in str(path):
            raise ProfileValidationError("source path cannot contain a NUL character")
        if not _absolute_path(path):
            raise ProfileValidationError("source path must be absolute")
        if not isinstance(self.follow_symlinks, bool):
            raise ProfileValidationError("follow_symlinks must be a boolean")
        if not PureWindowsPath(str(path)).is_absolute():
            path = Path(os.path.normpath(str(path)))
        object.__setattr__(self, "path", path)

    @property
    def needs_rebind(self) -> bool:
        return not self.path.exists()


@dataclass(frozen=True)
class LocalEndpoint(LocalSource):
    type: Literal["local"] = field(default="local", init=False)


@dataclass(frozen=True)
class DrimeDestination:
    credential_ref: str
    workspace_id: int
    workspace_name: str | None
    path: str

    def __post_init__(self) -> None:
        validate_credential_reference(self.credential_ref)
        if isinstance(self.workspace_id, bool) or not isinstance(
            self.workspace_id, int
        ):
            raise ProfileValidationError("workspace_id must be an integer")
        if self.workspace_id < 0:
            raise ProfileValidationError("workspace_id cannot be negative")
        if self.workspace_name is not None:
            if (
                not isinstance(self.workspace_name, str)
                or not self.workspace_name.strip()
            ):
                raise ProfileValidationError(
                    "workspace_name must be a non-empty string or null"
                )
            object.__setattr__(self, "workspace_name", self.workspace_name.strip())
        object.__setattr__(self, "path", normalize_destination_path(self.path))


@dataclass(frozen=True)
class RcloneEndpoint:
    remote: str
    path: str
    type: Literal["rclone"] = field(default="rclone", init=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.remote, str)
            or not self.remote
            or self.remote != self.remote.strip()
            or any(character in self.remote for character in ":/\\\r\n\x00[]")
        ):
            raise ProfileValidationError("rclone endpoint remote name is invalid")
        object.__setattr__(self, "path", normalize_destination_path(self.path))


@dataclass(frozen=True)
class DrimeEndpoint:
    account_id: str
    workspace_id: int
    workspace_name: str | None
    path: str
    type: Literal["drime"] = field(default="drime", init=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.account_id, str)
            or re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.account_id) is None
        ):
            raise ProfileValidationError("Drime endpoint account ID is invalid")
        if isinstance(self.workspace_id, bool) or not isinstance(
            self.workspace_id, int
        ):
            raise ProfileValidationError("workspace_id must be an integer")
        if self.workspace_id <= 0:
            raise ProfileValidationError("workspace_id must be positive")
        if self.workspace_name is not None:
            if (
                not isinstance(self.workspace_name, str)
                or not self.workspace_name.strip()
            ):
                raise ProfileValidationError(
                    "workspace_name must be a non-empty string or null"
                )
            object.__setattr__(self, "workspace_name", self.workspace_name.strip())
        object.__setattr__(self, "path", normalize_destination_path(self.path))


@dataclass(frozen=True)
class UnboundLegacyDrimeEndpoint:
    credential_ref: str = field(repr=False)
    workspace_id: int
    workspace_name: str | None
    path: str
    type: Literal["drime"] = field(default="drime", init=False)

    def __post_init__(self) -> None:
        validate_credential_reference(self.credential_ref)
        if isinstance(self.workspace_id, bool) or not isinstance(
            self.workspace_id, int
        ):
            raise ProfileValidationError("workspace_id must be an integer")
        if self.workspace_id < 0:
            raise ProfileValidationError("workspace_id cannot be negative")
        if self.workspace_name is not None:
            if (
                not isinstance(self.workspace_name, str)
                or not self.workspace_name.strip()
            ):
                raise ProfileValidationError(
                    "workspace_name must be a non-empty string or null"
                )
            object.__setattr__(self, "workspace_name", self.workspace_name.strip())
        object.__setattr__(self, "path", normalize_destination_path(self.path))

    @property
    def needs_rebind(self) -> bool:
        return True


JobEndpoint = (
    LocalEndpoint | RcloneEndpoint | DrimeEndpoint | UnboundLegacyDrimeEndpoint
)


JobMode = Literal["copy", "sync"]
JobDirection = Literal["left-to-right", "right-to-left"]


@dataclass(frozen=True)
class OperationSpec:
    mode: JobMode = "copy"
    direction: JobDirection = "left-to-right"
    create_destination: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.mode, str) or self.mode not in {"copy", "sync"}:
            raise ProfileValidationError("job mode must be copy or sync")
        if not isinstance(self.direction, str) or self.direction not in {
            "left-to-right",
            "right-to-left",
        }:
            raise ProfileValidationError(
                "job direction must be left-to-right or right-to-left"
            )
        if not isinstance(self.create_destination, bool):
            raise ProfileValidationError("create_destination must be a boolean")

    @property
    def source_side(self) -> Literal["left", "right"]:
        return "left" if self.direction == "left-to-right" else "right"

    @property
    def destination_side(self) -> Literal["left", "right"]:
        return "right" if self.direction == "left-to-right" else "left"


@dataclass(frozen=True)
class FilterSpec:
    exclude: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.exclude, str):
            raise ProfileValidationError("exclude must be a sequence of patterns")
        try:
            patterns = tuple(self.exclude)
        except TypeError as exc:
            raise ProfileValidationError(
                "exclude must be a sequence of patterns"
            ) from exc
        if any(not isinstance(pattern, str) for pattern in patterns):
            raise ProfileValidationError("exclusion patterns must be strings")
        object.__setattr__(self, "exclude", patterns)


@dataclass(frozen=True, init=False)
class ComparisonSpec:
    algorithm: Literal["sha256"] = "sha256"
    verify_after_transfer: bool = True
    preserve_mtime: bool = True

    def __init__(
        self,
        algorithm: Literal["sha256"] = "sha256",
        verify_after_transfer: bool = True,
        preserve_mtime: bool = True,
        *,
        verify_after_upload: bool | None = None,
    ) -> None:
        if verify_after_upload is not None:
            verify_after_transfer = verify_after_upload
        object.__setattr__(self, "algorithm", algorithm)
        object.__setattr__(self, "verify_after_transfer", verify_after_transfer)
        object.__setattr__(self, "preserve_mtime", preserve_mtime)
        self.__post_init__()

    def __post_init__(self) -> None:
        if self.algorithm != "sha256":
            raise ProfileValidationError("only sha256 comparison is supported")
        if not isinstance(self.verify_after_transfer, bool):
            raise ProfileValidationError("verify_after_transfer must be a boolean")
        if not isinstance(self.preserve_mtime, bool):
            raise ProfileValidationError("preserve_mtime must be a boolean")

    @property
    def verify_after_upload(self) -> bool:
        return self.verify_after_transfer


def _validate_rclone_tuning(transfers: int | None, checkers: int | None) -> None:
    for name, value in (("transfers", transfers), ("checkers", checkers)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 1
        ):
            raise ProfileValidationError(
                f"rclone {name} must be a positive integer or null"
            )


@dataclass(frozen=True)
class RcloneJobSpec:
    transfers: int | None = None
    checkers: int | None = None

    def __post_init__(self) -> None:
        _validate_rclone_tuning(self.transfers, self.checkers)


@dataclass(frozen=True)
class RcloneSpec:
    provision: Literal["ephemeral", "managed-config"] = "ephemeral"
    transfers: int | None = None
    checkers: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.provision, str) or self.provision not in {
            "ephemeral",
            "managed-config",
        }:
            raise ProfileValidationError(
                "rclone provision must be ephemeral or managed-config"
            )
        _validate_rclone_tuning(self.transfers, self.checkers)


@dataclass(frozen=True)
class BackupProfile:
    schema_version: int
    profile_id: str
    name: str
    source: LocalSource
    destination: DrimeDestination
    filters: FilterSpec = field(default_factory=FilterSpec)
    comparison: ComparisonSpec = field(default_factory=ComparisonSpec)
    rclone: RcloneSpec = field(default_factory=RcloneSpec)

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or self.schema_version != 1:
            raise ProfileValidationError(
                f"unsupported backup profile schema: {self.schema_version!r}"
            )
        if not isinstance(self.profile_id, str) or not self.profile_id.strip():
            raise ProfileValidationError("profile_id cannot be empty")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ProfileValidationError("profile name cannot be empty")
        if not isinstance(self.source, LocalSource):
            raise ProfileValidationError("source must be a LocalSource")
        if not isinstance(self.destination, DrimeDestination):
            raise ProfileValidationError("destination must be a DrimeDestination")
        if not isinstance(self.filters, FilterSpec):
            raise ProfileValidationError("filters must be a FilterSpec")
        if not isinstance(self.comparison, ComparisonSpec):
            raise ProfileValidationError("comparison must be a ComparisonSpec")
        if not isinstance(self.rclone, RcloneSpec):
            raise ProfileValidationError("rclone must be an RcloneSpec")
        object.__setattr__(self, "profile_id", self.profile_id.strip())
        object.__setattr__(self, "name", self.name.strip())

    @property
    def needs_source_rebind(self) -> bool:
        return self.source.needs_rebind


@dataclass(frozen=True)
class JobProfile:
    schema_version: int
    profile_id: str
    name: str
    left: JobEndpoint
    right: JobEndpoint
    operation: OperationSpec = field(default_factory=OperationSpec)
    filters: FilterSpec = field(default_factory=FilterSpec)
    comparison: ComparisonSpec = field(default_factory=ComparisonSpec)
    rclone: RcloneJobSpec = field(default_factory=RcloneJobSpec)

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != 2
        ):
            raise ProfileValidationError(
                f"unsupported job profile schema: {self.schema_version!r}"
            )
        if not isinstance(self.profile_id, str) or not self.profile_id.strip():
            raise ProfileValidationError("profile_id cannot be empty")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ProfileValidationError("profile name cannot be empty")
        if not isinstance(self.left, JobEndpoint) or not isinstance(
            self.right, JobEndpoint
        ):
            raise ProfileValidationError("left and right must be job endpoints")
        if not isinstance(self.operation, OperationSpec):
            raise ProfileValidationError("operation must be an OperationSpec")
        if not isinstance(self.filters, FilterSpec):
            raise ProfileValidationError("filters must be a FilterSpec")
        if not isinstance(self.comparison, ComparisonSpec):
            raise ProfileValidationError("comparison must be a ComparisonSpec")
        if not isinstance(self.rclone, RcloneJobSpec):
            raise ProfileValidationError("rclone must be an RcloneJobSpec")
        object.__setattr__(self, "profile_id", self.profile_id.strip())
        object.__setattr__(self, "name", self.name.strip())

    @property
    def source_endpoint(self) -> JobEndpoint:
        return self.left if self.operation.source_side == "left" else self.right

    @property
    def destination_endpoint(self) -> JobEndpoint:
        return self.left if self.operation.destination_side == "left" else self.right

    @property
    def needs_rebind(self) -> bool:
        return any(
            isinstance(endpoint, UnboundLegacyDrimeEndpoint)
            or (isinstance(endpoint, LocalEndpoint) and endpoint.needs_rebind)
            for endpoint in (self.left, self.right)
        )
