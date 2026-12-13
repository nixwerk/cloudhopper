"""TOML persistence for portable jobs and v1 backup profiles."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomli_w
from platformdirs import user_config_dir

from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    DrimeEndpoint,
    FilterSpec,
    JobEndpoint,
    JobProfile,
    LocalEndpoint,
    LocalSource,
    OperationSpec,
    ProfileValidationError,
    RcloneEndpoint,
    RcloneJobSpec,
    RcloneSpec,
    UnboundLegacyDrimeEndpoint,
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


@dataclass(frozen=True)
class StoredJobSummary:
    path: Path
    profile_id: str | None
    name: str
    needs_rebind: bool
    error: str | None = None


class JobStore:
    """Private persistence for portable schema-v2 jobs and v1 imports."""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        accounts: Iterable[Any] = (),
    ) -> None:
        self.directory = (
            Path(directory) if directory is not None else default_profile_dir()
        )
        self.accounts = tuple(accounts)

    def list(self, *, accounts: Iterable[Any] | None = None) -> list[StoredJobSummary]:
        if not self.directory.is_dir():
            return []
        account_records = self.accounts if accounts is None else tuple(accounts)
        summaries: list[StoredJobSummary] = []
        for path in sorted(
            self.directory.glob("*.toml"), key=lambda item: item.name.casefold()
        ):
            try:
                profile = self.load(path, accounts=account_records)
            except (OSError, ProfileValidationError) as exc:
                summaries.append(
                    StoredJobSummary(path, None, path.stem, False, str(exc))
                )
            else:
                summaries.append(
                    StoredJobSummary(
                        path, profile.profile_id, profile.name, profile.needs_rebind
                    )
                )
        return summaries

    def resolve_path(
        self,
        locator: str | Path,
        *,
        accounts: Iterable[Any] | None = None,
    ) -> Path:
        text = os.fspath(locator)
        path = Path(locator).expanduser()
        if path.is_file():
            return path

        summaries = self.list(accounts=accounts)
        match_groups = (
            [summary for summary in summaries if summary.profile_id == text],
            [summary for summary in summaries if summary.path.stem == text],
            [
                summary
                for summary in summaries
                if summary.name == text and not summary.error
            ],
        )
        for matches in match_groups:
            if len(matches) == 1:
                return matches[0].path
            if len(matches) > 1:
                matching_ids = ", ".join(
                    summary.profile_id or summary.path.stem for summary in matches
                )
                raise ProfileValidationError(
                    f"job locator is ambiguous; matching profile IDs: {matching_ids}"
                )
        raise FileNotFoundError("no saved job matches the locator")

    def load(
        self,
        path: Path,
        *,
        accounts: Iterable[Any] | None = None,
    ) -> JobProfile:
        source = Path(path).expanduser()
        try:
            with source.open("rb") as handle:
                payload = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise ProfileValidationError(
                f"job profile is not valid TOML: {source}"
            ) from exc
        if not isinstance(payload, dict):
            raise ProfileValidationError("job profile root must be a TOML table")
        if payload.get("schema_version") == 1:
            legacy = _profile_from_mapping(payload)
            return migrate_backup_profile(
                legacy, self.accounts if accounts is None else accounts
            )
        return _job_profile_from_mapping(payload)

    def save(
        self,
        profile: JobProfile,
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

    def import_file(
        self,
        external: Path,
        *,
        accounts: Iterable[Any] | None = None,
    ) -> JobProfile:
        return self.load(external, accounts=accounts)

    def export_file(
        self,
        profile: JobProfile,
        target: Path,
        *,
        overwrite: bool = False,
    ) -> Path:
        destination = Path(target).expanduser()
        self._write(profile, destination, overwrite=overwrite)
        return destination

    def _write(self, profile: JobProfile, target: Path, *, overwrite: bool) -> None:
        content = tomli_w.dumps(_job_profile_to_mapping(profile))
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
                    f"job already exists with a different identity: {target}"
                )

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


def migrate_backup_profile(
    profile: BackupProfile, accounts: Iterable[Any] = ()
) -> JobProfile:
    matches = [
        account
        for account in accounts
        if getattr(account, "provider", None) == "drime"
        and getattr(account, "credential_ref", None)
        == profile.destination.credential_ref
    ]
    if len(matches) > 1:
        raise ProfileValidationError(
            "multiple Drime accounts match the legacy credential reference"
        )
    if matches and profile.destination.workspace_id > 0:
        destination: JobEndpoint = DrimeEndpoint(
            account_id=matches[0].id,
            workspace_id=profile.destination.workspace_id,
            workspace_name=profile.destination.workspace_name,
            path=profile.destination.path,
        )
    else:
        destination = UnboundLegacyDrimeEndpoint(
            credential_ref=profile.destination.credential_ref,
            workspace_id=profile.destination.workspace_id,
            workspace_name=profile.destination.workspace_name,
            path=profile.destination.path,
        )
    return JobProfile(
        schema_version=2,
        profile_id=profile.profile_id,
        name=profile.name,
        left=LocalEndpoint(
            profile.source.path, follow_symlinks=profile.source.follow_symlinks
        ),
        right=destination,
        operation=OperationSpec(create_destination=True),
        filters=profile.filters,
        comparison=profile.comparison,
        rclone=RcloneJobSpec(
            transfers=profile.rclone.transfers,
            checkers=profile.rclone.checkers,
        ),
    )


def _job_profile_to_mapping(profile: JobProfile) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "profile_id": profile.profile_id,
        "name": profile.name,
        "operation": {
            "mode": profile.operation.mode,
            "direction": profile.operation.direction,
            "create_destination": profile.operation.create_destination,
        },
        "left": _endpoint_to_mapping(profile.left),
        "right": _endpoint_to_mapping(profile.right),
        "filters": {"exclude": list(profile.filters.exclude)},
        "comparison": {
            "algorithm": profile.comparison.algorithm,
            "verify_after_transfer": profile.comparison.verify_after_transfer,
            "preserve_mtime": profile.comparison.preserve_mtime,
        },
        "rclone": {
            key: value
            for key, value in (
                ("transfers", profile.rclone.transfers),
                ("checkers", profile.rclone.checkers),
            )
            if value is not None
        },
    }


def _endpoint_to_mapping(endpoint: JobEndpoint) -> dict[str, Any]:
    if isinstance(endpoint, LocalEndpoint):
        return {
            "type": "local",
            "path": str(endpoint.path),
            "follow_symlinks": endpoint.follow_symlinks,
        }
    if isinstance(endpoint, RcloneEndpoint):
        return {"type": "rclone", "remote": endpoint.remote, "path": endpoint.path}
    if isinstance(endpoint, DrimeEndpoint):
        mapping: dict[str, Any] = {
            "type": "drime",
            "account": endpoint.account_id,
            "workspace_id": endpoint.workspace_id,
            "path": endpoint.path,
        }
        if endpoint.workspace_name is not None:
            mapping["workspace_name"] = endpoint.workspace_name
        return mapping
    raise ProfileValidationError(
        "legacy Drime endpoint must be rebound before saving a job"
    )


def _job_profile_from_mapping(data: dict[str, Any]) -> JobProfile:
    _check_keys(
        data,
        {
            "schema_version",
            "profile_id",
            "name",
            "operation",
            "left",
            "right",
            "filters",
            "comparison",
            "rclone",
        },
        {"schema_version", "profile_id", "name", "operation", "left", "right"},
        "job profile",
    )
    operation_data = _table(data["operation"], "operation")
    _check_keys(
        operation_data,
        {"mode", "direction", "create_destination"},
        {"mode", "direction"},
        "operation",
    )
    filters_data = _table(data.get("filters", {}), "filters")
    _check_keys(filters_data, {"exclude"}, set(), "filters")
    excludes = filters_data.get("exclude", [])
    if not isinstance(excludes, list):
        raise ProfileValidationError("filters.exclude must be an array of strings")

    comparison_data = _table(data.get("comparison", {}), "comparison")
    _check_keys(
        comparison_data,
        {"algorithm", "verify_after_transfer", "preserve_mtime"},
        set(),
        "comparison",
    )
    rclone_data = _table(data.get("rclone", {}), "rclone")
    _check_keys(rclone_data, {"transfers", "checkers"}, set(), "rclone")

    return JobProfile(
        schema_version=data["schema_version"],
        profile_id=data["profile_id"],
        name=data["name"],
        left=_endpoint_from_mapping(data["left"], "left"),
        right=_endpoint_from_mapping(data["right"], "right"),
        operation=OperationSpec(
            mode=operation_data["mode"],
            direction=operation_data["direction"],
            create_destination=operation_data.get("create_destination", False),
        ),
        filters=FilterSpec(tuple(excludes)),
        comparison=ComparisonSpec(
            algorithm=comparison_data.get("algorithm", "sha256"),
            verify_after_transfer=comparison_data.get("verify_after_transfer", True),
            preserve_mtime=comparison_data.get("preserve_mtime", True),
        ),
        rclone=RcloneJobSpec(
            transfers=rclone_data.get("transfers"),
            checkers=rclone_data.get("checkers"),
        ),
    )


def _endpoint_from_mapping(data: Any, side: str) -> JobEndpoint:
    endpoint = _table(data, side)
    endpoint_type = endpoint.get("type")
    if endpoint_type == "local":
        _check_keys(
            endpoint,
            {"type", "path", "follow_symlinks"},
            {"type", "path"},
            side,
        )
        return LocalEndpoint(
            endpoint["path"], follow_symlinks=endpoint.get("follow_symlinks", False)
        )
    if endpoint_type == "rclone":
        _check_keys(endpoint, {"type", "remote", "path"}, {"type", "remote"}, side)
        return RcloneEndpoint(endpoint["remote"], endpoint.get("path", ""))
    if endpoint_type == "drime":
        _check_keys(
            endpoint,
            {"type", "account", "workspace_id", "workspace_name", "path"},
            {"type", "account", "workspace_id", "path"},
            side,
        )
        return DrimeEndpoint(
            account_id=endpoint["account"],
            workspace_id=endpoint["workspace_id"],
            workspace_name=endpoint.get("workspace_name"),
            path=endpoint["path"],
        )
    raise ProfileValidationError(f"{side} endpoint type is unsupported")
