"""Secret-free TOML persistence for portable backup profiles."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli_w
from platformdirs import user_config_dir

from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalSource,
    ProfileValidationError,
    RcloneSpec,
)

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib


@dataclass(frozen=True)
class StoredProfileSummary:
    path: Path
    profile_id: str | None
    name: str
    source_path: Path | None
    destination_path: str | None
    error: str | None = None


def default_profile_dir() -> Path:
    return Path(user_config_dir("cloudhopper")) / "jobs"


class BackupProfileStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = (
            Path(directory) if directory is not None else default_profile_dir()
        )

    def list(self) -> list[StoredProfileSummary]:
        if not self.directory.is_dir():
            return []
        summaries: list[StoredProfileSummary] = []
        for path in sorted(
            self.directory.glob("*.toml"), key=lambda item: item.name.casefold()
        ):
            try:
                profile = self.load(path)
            except (OSError, ProfileValidationError) as exc:
                summaries.append(
                    StoredProfileSummary(
                        path=path,
                        profile_id=None,
                        name=path.stem,
                        source_path=None,
                        destination_path=None,
                        error=str(exc),
                    )
                )
            else:
                summaries.append(
                    StoredProfileSummary(
                        path=path,
                        profile_id=profile.profile_id,
                        name=profile.name,
                        source_path=profile.source.path,
                        destination_path=profile.destination.path,
                    )
                )
        return summaries

    def load(self, path: Path) -> BackupProfile:
        source = Path(path).expanduser()
        try:
            with source.open("rb") as handle:
                payload = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ProfileValidationError(
                f"profile is not valid TOML: {source}"
            ) from exc
        if not isinstance(payload, dict):
            raise ProfileValidationError("profile root must be a TOML table")
        return _profile_from_mapping(payload)

    def save(
        self,
        profile: BackupProfile,
        path: Path | None = None,
        *,
        overwrite: bool = False,
    ) -> Path:
        target = (
            Path(path).expanduser()
            if path is not None
            else self.directory / f"{_profile_slug(profile.name)}.toml"
        )
        self._write(profile, target, overwrite=overwrite)
        return target

    def import_file(self, external: Path) -> BackupProfile:
        return self.load(external)

    def export_file(
        self,
        profile: BackupProfile,
        target: Path,
        *,
        overwrite: bool = False,
    ) -> Path:
        destination = Path(target).expanduser()
        self._write(profile, destination, overwrite=overwrite)
        return destination

    def _write(self, profile: BackupProfile, target: Path, *, overwrite: bool) -> None:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists() and not overwrite:
            try:
                existing = self.load(target)
            except (OSError, ProfileValidationError):
                raise FileExistsError(
                    f"refusing to overwrite an unrelated file: {target}"
                ) from None
            if existing.profile_id != profile.profile_id:
                raise FileExistsError(
                    f"profile already exists with a different identity: {target}"
                )

        content = tomli_w.dumps(_profile_to_mapping(profile))
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, target)
        except BaseException:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise


def _profile_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "backup"


def _profile_to_mapping(profile: BackupProfile) -> dict[str, Any]:
    destination: dict[str, Any] = {
        "provider": "drime",
        "credential": profile.destination.credential_ref,
        "workspace_id": profile.destination.workspace_id,
        "path": profile.destination.path,
    }
    if profile.destination.workspace_name is not None:
        destination["workspace_name"] = profile.destination.workspace_name

    rclone: dict[str, Any] = {"provision": profile.rclone.provision}
    if profile.rclone.transfers is not None:
        rclone["transfers"] = profile.rclone.transfers
    if profile.rclone.checkers is not None:
        rclone["checkers"] = profile.rclone.checkers

    return {
        "schema_version": profile.schema_version,
        "profile_id": profile.profile_id,
        "name": profile.name,
        "kind": "backup",
        "source": {
            "type": "local",
            "path": str(profile.source.path),
            "follow_symlinks": profile.source.follow_symlinks,
        },
        "destination": destination,
        "filters": {"exclude": list(profile.filters.exclude)},
        "comparison": {
            "algorithm": profile.comparison.algorithm,
            "verify_after_upload": profile.comparison.verify_after_upload,
            "preserve_mtime": profile.comparison.preserve_mtime,
        },
        "rclone": rclone,
    }


def _profile_from_mapping(data: dict[str, Any]) -> BackupProfile:
    _check_keys(
        data,
        {
            "schema_version",
            "profile_id",
            "name",
            "kind",
            "source",
            "destination",
            "filters",
            "comparison",
            "rclone",
        },
        {"schema_version", "profile_id", "name", "kind", "source", "destination"},
        "profile",
    )
    if data["kind"] != "backup":
        raise ProfileValidationError("profile kind must be 'backup'")

    source = _table(data["source"], "source")
    _check_keys(source, {"type", "path", "follow_symlinks"}, {"type", "path"}, "source")
    if source["type"] != "local":
        raise ProfileValidationError("source type must be 'local'")

    destination = _table(data["destination"], "destination")
    _check_keys(
        destination,
        {"provider", "credential", "workspace_id", "workspace_name", "path"},
        {"provider", "credential", "workspace_id", "path"},
        "destination",
    )
    if destination["provider"] != "drime":
        raise ProfileValidationError("destination provider must be 'drime'")

    filters_data = _table(data.get("filters", {}), "filters")
    _check_keys(filters_data, {"exclude"}, set(), "filters")
    excludes = filters_data.get("exclude", [])
    if not isinstance(excludes, list):
        raise ProfileValidationError("filters.exclude must be an array of strings")

    comparison_data = _table(data.get("comparison", {}), "comparison")
    _check_keys(
        comparison_data,
        {"algorithm", "verify_after_upload", "preserve_mtime"},
        set(),
        "comparison",
    )
    rclone_data = _table(data.get("rclone", {}), "rclone")
    _check_keys(rclone_data, {"provision", "transfers", "checkers"}, set(), "rclone")

    return BackupProfile(
        schema_version=data["schema_version"],
        profile_id=data["profile_id"],
        name=data["name"],
        source=LocalSource(
            path=source["path"],
            follow_symlinks=source.get("follow_symlinks", False),
        ),
        destination=DrimeDestination(
            credential_ref=destination["credential"],
            workspace_id=destination["workspace_id"],
            workspace_name=destination.get("workspace_name"),
            path=destination["path"],
        ),
        filters=FilterSpec(tuple(excludes)),
        comparison=ComparisonSpec(
            algorithm=comparison_data.get("algorithm", "sha256"),
            verify_after_upload=comparison_data.get("verify_after_upload", True),
            preserve_mtime=comparison_data.get("preserve_mtime", True),
        ),
        rclone=RcloneSpec(
            provision=rclone_data.get("provision", "ephemeral"),
            transfers=rclone_data.get("transfers"),
            checkers=rclone_data.get("checkers"),
        ),
    )


def _table(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProfileValidationError(f"{name} must be a TOML table")
    return value


def _check_keys(
    value: dict[str, Any], allowed: set[str], required: set[str], context: str
) -> None:
    for key in value:
        if not isinstance(key, str):
            raise ProfileValidationError(f"{context} contains a non-string field name")
        lowered = key.casefold()
        if "token" in lowered or "password" in lowered or "secret" in lowered:
            raise ProfileValidationError(
                f"{context} schema cannot contain secret field {key!r}"
            )
    unknown = set(value) - allowed
    if unknown:
        raise ProfileValidationError(
            f"{context} contains unsupported field {min(unknown)!r}"
        )
    missing = required - set(value)
    if missing:
        raise ProfileValidationError(
            f"{context} is missing required field {min(missing)!r}"
        )
