from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    DrimeEndpoint,
    FilterSpec,
    JobEndpoint,
    LocalEndpoint,
    LocalSource,
    OperationSpec,
    ProfileValidationError,
    RcloneEndpoint,
    RcloneJobSpec,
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


def test_job_endpoints_validate_and_discriminate(tmp_path):
    local = LocalEndpoint(tmp_path / "data")
    rclone = RcloneEndpoint("s3-backup", "/archive/notebook/")
    drime = DrimeEndpoint("drime-personal", 123, "  Notebook  ", "/backup/my_pc/")

    assert local.type == "local"
    assert local.needs_rebind
    assert isinstance(local, JobEndpoint)
    assert rclone.type == "rclone"
    assert rclone.path == "archive/notebook"
    assert isinstance(rclone, JobEndpoint)
    assert drime.type == "drime"
    assert drime.workspace_name == "Notebook"
    assert drime.path == "backup/my_pc"
    assert isinstance(drime, JobEndpoint)


def test_job_endpoints_reject_invalid_bindings():
    with pytest.raises(ProfileValidationError, match="absolute"):
        LocalEndpoint(Path("relative"))
    with pytest.raises(ProfileValidationError, match="remote name"):
        RcloneEndpoint("bad:name", "archive")
    with pytest.raises(ProfileValidationError, match="account ID"):
        DrimeEndpoint("Drime Personal", 123, "Notebook", "backup")
    with pytest.raises(ProfileValidationError, match="positive"):
        DrimeEndpoint("drime-personal", 0, "Notebook", "backup")
    with pytest.raises(ProfileValidationError, match="workspace_name"):
        DrimeEndpoint("drime-personal", 123, " ", "backup")


def test_operation_spec_defaults_to_safe_left_to_right_copy():
    operation = OperationSpec()

    assert operation.mode == "copy"
    assert operation.direction == "left-to-right"
    assert operation.source_side == "left"
    assert operation.destination_side == "right"


def test_operation_spec_supports_sync_in_either_direction():
    operation = OperationSpec("sync", "right-to-left")

    assert operation.mode == "sync"
    assert operation.source_side == "right"
    assert operation.destination_side == "left"


@pytest.mark.parametrize("mode", ["two-way", "backup", None, []])
def test_operation_spec_rejects_unsupported_modes(mode):
    with pytest.raises(ProfileValidationError, match="mode"):
        OperationSpec(mode=mode)


@pytest.mark.parametrize("direction", ["both", "left_to_right", None, []])
def test_operation_spec_rejects_unsupported_directions(direction):
    with pytest.raises(ProfileValidationError, match="direction"):
        OperationSpec(direction=direction)


def test_comparison_uses_transfer_neutral_name_and_keeps_v1_alias():
    comparison = ComparisonSpec(verify_after_transfer=False)
    legacy_comparison = ComparisonSpec(verify_after_upload=False)

    assert comparison.verify_after_transfer is False
    assert comparison.verify_after_upload is False
    assert legacy_comparison.verify_after_transfer is False


def test_rclone_job_spec_contains_only_portable_tuning():
    tuning = RcloneJobSpec(transfers=4, checkers=8)

    assert tuning.transfers == 4
    assert tuning.checkers == 8
    assert not hasattr(tuning, "provision")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("transfers", 0),
        ("transfers", True),
        ("transfers", "4"),
        ("checkers", -1),
        ("checkers", False),
    ],
)
def test_rclone_job_spec_rejects_invalid_tuning(field, value):
    with pytest.raises(ProfileValidationError, match="positive integer"):
        RcloneJobSpec(**{field: value})


def test_operation_spec_requires_boolean_create_destination():
    with pytest.raises(ProfileValidationError, match="create_destination"):
        OperationSpec(create_destination="true")
