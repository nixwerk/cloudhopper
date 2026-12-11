from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalSource,
    ProfileValidationError,
    RcloneSpec,
    normalize_destination_path,
    validate_credential_reference,
)


def _destination(path="backup/my_pc"):
    return DrimeDestination(
        credential_ref="vaultconfig:drime:token",
        workspace_id=12345,
        workspace_name="notebook",
        path=path,
    )


def _profile(source_path: Path, **kwargs):
    return BackupProfile(
        schema_version=1,
        profile_id="profile-1",
        name="  my-pc  ",
        source=LocalSource(source_path),
        destination=_destination(),
        **kwargs,
    )


def test_backup_profile_is_immutable_and_normalizes_paths(tmp_path):
    profile = _profile(tmp_path / "source")

    assert profile.name == "my-pc"
    assert profile.source.path == tmp_path / "source"
    assert profile.destination.path == "backup/my_pc"
    assert profile.destination.credential_ref == "vaultconfig:drime:token"
    assert profile.needs_source_rebind
    with pytest.raises(FrozenInstanceError):
        profile.name = "other"


def test_source_path_must_be_absolute():
    with pytest.raises(ProfileValidationError, match="absolute"):
        LocalSource(Path("relative/source"))


def test_missing_source_is_valid_and_marked_for_rebind(tmp_path):
    profile = _profile(tmp_path / "not-created")

    assert profile.needs_source_rebind
    assert profile.source.path.is_absolute()


def test_destination_path_normalizes_ui_path_to_relative_posix():
    assert normalize_destination_path("/backup/my_pc/") == "backup/my_pc"
    assert normalize_destination_path("/") == ""
    assert normalize_destination_path("backup") == "backup"


@pytest.mark.parametrize(
    "path",
    [
        "backup//my_pc",
        "backup/./my_pc",
        "backup/../my_pc",
        "drime:backup/my_pc",
        "notebook:/backup/my_pc",
        "backup\\my_pc",
        "//notebook/backup",
    ],
)
def test_destination_path_rejects_noncanonical_or_unsafe_syntax(path):
    with pytest.raises(ProfileValidationError):
        normalize_destination_path(path)


@pytest.mark.parametrize(
    "reference",
    ["", "env:", "env:bad-name", "env:HAS SPACE", "vaultconfig:", "vaultconfig:drime:"],
)
def test_invalid_credential_reference_is_rejected(reference):
    with pytest.raises(ProfileValidationError):
        validate_credential_reference(reference)


def test_credential_reference_syntax_is_preserved():
    assert validate_credential_reference("env:DRIME_TOKEN") == "env:DRIME_TOKEN"
    assert (
        validate_credential_reference("vaultconfig:drime:token")
        == "vaultconfig:drime:token"
    )


@pytest.mark.parametrize("workspace_id", [True, -1, "123"])
def test_workspace_id_requires_a_nonnegative_integer(workspace_id):
    with pytest.raises(ProfileValidationError):
        DrimeDestination("env:DRIME_TOKEN", workspace_id, None, "backup")


def test_profile_rejects_unsupported_schema_and_invalid_settings(tmp_path):
    with pytest.raises(ProfileValidationError, match="unsupported"):
        BackupProfile(2, "id", "name", LocalSource(tmp_path), _destination())
    with pytest.raises(ProfileValidationError, match="sha256"):
        ComparisonSpec(algorithm="md5")
    with pytest.raises(ProfileValidationError, match="positive integer"):
        RcloneSpec(transfers=0)


def test_filter_patterns_are_immutable_strings():
    filters = FilterSpec(["/.git/", "*.tmp"])

    assert filters.exclude == ("/.git/", "*.tmp")
    with pytest.raises(ProfileValidationError, match="strings"):
        FilterSpec(["/.git/", 2])
