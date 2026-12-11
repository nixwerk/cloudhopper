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


@dataclass(frozen=True)
class ComparisonSpec:
    algorithm: Literal["sha256"] = "sha256"
    verify_after_upload: bool = True
    preserve_mtime: bool = True

    def __post_init__(self) -> None:
        if self.algorithm != "sha256":
            raise ProfileValidationError("only sha256 comparison is supported")
        if not isinstance(self.verify_after_upload, bool):
            raise ProfileValidationError("verify_after_upload must be a boolean")
        if not isinstance(self.preserve_mtime, bool):
            raise ProfileValidationError("preserve_mtime must be a boolean")


@dataclass(frozen=True)
class RcloneSpec:
    provision: Literal["ephemeral", "managed-config"] = "ephemeral"
    transfers: int | None = None
    checkers: int | None = None

    def __post_init__(self) -> None:
        if self.provision not in {"ephemeral", "managed-config"}:
            raise ProfileValidationError(
                "rclone provision must be ephemeral or managed-config"
            )
        for name, value in (("transfers", self.transfers), ("checkers", self.checkers)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ProfileValidationError(
                    f"rclone {name} must be a positive integer or null"
                )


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
