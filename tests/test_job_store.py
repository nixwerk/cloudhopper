import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    DrimeEndpoint,
    FilterSpec,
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
from cloudhopper.jobs.store import BackupProfileStore, JobStore


def _profile(source: Path, *, profile_id="profile-1", name="my-pc"):
    return BackupProfile(
        schema_version=1,
        profile_id=profile_id,
        name=name,
        source=LocalSource(source),
        destination=DrimeDestination(
            credential_ref="env:DRIME_TOKEN",
            workspace_id=12345,
            workspace_name="notebook",
            path="/backup/my_pc/",
        ),
        filters=FilterSpec(("/.git/", "*.tmp")),
        comparison=ComparisonSpec(preserve_mtime=False),
        rclone=RcloneSpec(transfers=4, checkers=8),
    )


def _job_profile(source: Path, *, profile_id: str, name: str) -> JobProfile:
    return JobProfile(
        schema_version=2,
        profile_id=profile_id,
        name=name,
        left=LocalEndpoint(source),
        right=DrimeEndpoint("drime-personal", 123, "notebook", "backup"),
    )


def test_store_saves_canonical_toml_and_round_trips(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    store = BackupProfileStore(tmp_path / "jobs")
    profile = _profile(source)

    saved = store.save(profile)
    content = saved.read_text(encoding="utf-8")
    loaded = store.load(saved)

    assert saved.name == "my-pc.toml"
    assert loaded == profile
    assert content.index("schema_version") < content.index("profile_id")
    assert content.index("profile_id") < content.index("[source]")
    assert 'path = "backup/my_pc"' in content
    if os.name == "posix":
        assert saved.stat().st_mode & 0o777 == 0o600


def test_profile_store_lists_valid_and_invalid_profiles(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    store = BackupProfileStore(tmp_path / "jobs")
    saved = store.save(_profile(source))
    (store.directory / "broken.toml").write_text("not = [toml", encoding="utf-8")

    summaries = store.list()

    assert [summary.name for summary in summaries] == ["broken", "my-pc"]
    assert summaries[0].error
    assert summaries[1].profile_id == "profile-1"
    assert summaries[1].source_path == source
    assert summaries[1].path == saved


def test_import_keeps_missing_source_for_tui_rebind(tmp_path):
    external = tmp_path / "portable.toml"
    store = BackupProfileStore(tmp_path / "jobs")
    store.export_file(_profile(tmp_path / "missing"), external)

    imported = store.import_file(external)

    assert imported.source.path == tmp_path / "missing"
    assert imported.needs_source_rebind


def test_export_never_serializes_resolved_access_token(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    token = "resolved-access-token-must-not-leak"
    monkeypatch.setenv("DRIME_TOKEN", token)
    store = BackupProfileStore(tmp_path / "jobs")
    target = tmp_path / "portable.toml"

    store.export_file(_profile(source), target)
    content = target.read_text(encoding="utf-8")

    assert "env:DRIME_TOKEN" in content
    assert token not in content
    assert "access_token" not in content


@pytest.mark.parametrize(
    "content, message",
    [
        (
            '''schema_version = 2
profile_id = "id"
name = "x"
kind = "backup"
[source]
type = "local"
path = "/source"
[destination]
provider = "drime"
credential = "env:TOKEN"
workspace_id = 1
path = "backup"''',
            "unsupported",
        ),
        (
            '''schema_version = 1
profile_id = "id"
name = "x"
kind = "backup"
[source]
type = "local"
path = "/source"
[destination]
provider = "drime"
credential = "env:TOKEN"
workspace_id = 1
path = "backup/../outside"''',
            "cannot contain",
        ),
        (
            '''schema_version = 1
profile_id = "id"
name = "x"
kind = "backup"
token = "plaintext"''',
            "secret field",
        ),
    ],
)
def test_import_rejects_unsupported_or_unsafe_profile(tmp_path, content, message):
    external = tmp_path / "invalid.toml"
    external.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        BackupProfileStore(tmp_path / "jobs").load(external)


def test_save_refuses_to_overwrite_an_unrelated_profile(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    store = BackupProfileStore(tmp_path / "jobs")
    target = store.save(_profile(source, profile_id="first"))
    original = target.read_bytes()

    with pytest.raises(FileExistsError, match="different identity"):
        store.save(_profile(source, profile_id="second"), target)

    assert target.read_bytes() == original


def test_save_can_update_same_profile_identity_and_explicitly_overwrite(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    store = BackupProfileStore(tmp_path / "jobs")
    target = store.save(_profile(source, name="first"))
    updated = _profile(source, name="second")

    assert store.save(updated, target) == target
    assert store.load(target).name == "second"
    store.save(_profile(source, profile_id="other"), target, overwrite=True)
    assert store.load(target).profile_id == "other"


def test_failed_atomic_replace_cleans_temporary_file(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    store = BackupProfileStore(tmp_path / "jobs")

    def fail_replace(_source, _target):
        raise OSError("replace failed")

    monkeypatch.setattr("cloudhopper.jobs.store.os.replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        store.save(_profile(source))

    assert list(store.directory.iterdir()) == []


def test_job_store_round_trips_v2_and_exports_only_account_bindings(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = JobProfile(
        schema_version=2,
        profile_id="job-1",
        name="notebook-backup",
        left=LocalEndpoint(source),
        right=DrimeEndpoint("drime-personal", 123, "Notebook", "backup/my_pc"),
        operation=OperationSpec("sync", "left-to-right", create_destination=True),
        filters=FilterSpec([".git/", "*.tmp"]),
        comparison=ComparisonSpec(verify_after_transfer=False),
        rclone=RcloneJobSpec(transfers=4, checkers=8),
    )
    store = JobStore(tmp_path / "jobs")

    saved = store.save(profile)
    content = saved.read_text(encoding="utf-8")
    loaded = store.load(saved)

    assert loaded == profile
    assert loaded.source_endpoint == profile.left
    assert loaded.destination_endpoint == profile.right
    assert 'account = "drime-personal"' in content
    assert "verify_after_transfer = false" in content
    assert "credential" not in content
    assert "provision" not in content
    if os.name == "posix":
        assert saved.stat().st_mode & 0o777 == 0o600


def test_job_store_round_trips_raw_rclone_endpoints(tmp_path):
    profile = JobProfile(
        schema_version=2,
        profile_id="job-rclone",
        name="remote-copy",
        left=RcloneEndpoint("s3-backup", "archive/notebook"),
        right=LocalEndpoint(tmp_path),
        operation=OperationSpec(direction="right-to-left"),
    )
    store = JobStore(tmp_path / "jobs")

    saved = store.save(profile)
    loaded = store.load(saved)

    assert loaded == profile
    assert loaded.source_endpoint == profile.right
    assert loaded.destination_endpoint == profile.left


def test_job_store_migrates_v1_profile_to_matching_account(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    legacy_path = tmp_path / "legacy.toml"
    BackupProfileStore(tmp_path / "old-jobs").export_file(_profile(source), legacy_path)
    account = SimpleNamespace(
        id="drime-personal",
        provider="drime",
        credential_ref="env:DRIME_TOKEN",
    )

    migrated = JobStore().import_file(legacy_path, accounts=[account])
    exported = JobStore(tmp_path / "jobs").save(migrated)
    content = exported.read_text(encoding="utf-8")

    assert isinstance(migrated.right, DrimeEndpoint)
    assert migrated.right.account_id == "drime-personal"
    assert migrated.operation.mode == "copy"
    assert migrated.operation.direction == "left-to-right"
    assert migrated.operation.create_destination is True
    assert migrated.rclone == RcloneJobSpec(transfers=4, checkers=8)
    assert "env:DRIME_TOKEN" not in content
    assert "credential" not in content


def test_job_store_keeps_unmatched_v1_credential_unbound_and_unexportable(tmp_path):
    legacy_path = tmp_path / "legacy.toml"
    BackupProfileStore(tmp_path / "old-jobs").export_file(
        _profile(tmp_path / "missing"), legacy_path
    )
    store = JobStore(tmp_path / "jobs")

    imported = store.import_file(legacy_path)

    assert isinstance(imported.right, UnboundLegacyDrimeEndpoint)
    assert imported.needs_rebind
    assert "env:DRIME_TOKEN" not in repr(imported.right)
    with pytest.raises(ProfileValidationError, match="rebound"):
        store.save(imported)
    assert legacy_path.exists()


def test_v2_job_import_rejects_credential_fields(tmp_path):
    external = tmp_path / "job.toml"
    external.write_text(
        """schema_version = 2
profile_id = "job-1"
name = "job"
[operation]
mode = "copy"
direction = "left-to-right"
[left]
type = "local"
path = "/source"
[right]
type = "drime"
account = "drime-personal"
workspace_id = 123
path = "backup"
credential = "env:DRIME_TOKEN"
""",
        encoding="utf-8",
    )

    with pytest.raises(ProfileValidationError, match="unsupported field"):
        JobStore().load(external)


def test_job_store_failed_atomic_replace_cleans_temporary_file(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    profile = JobProfile(
        schema_version=2,
        profile_id="job-1",
        name="job",
        left=LocalEndpoint(tmp_path),
        right=DrimeEndpoint("drime-personal", 123, None, "backup"),
    )

    def fail_replace(_source, _target):
        raise OSError("replace failed")

    monkeypatch.setattr("cloudhopper.jobs.store.os.replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        store.save(profile)

    assert list(store.directory.iterdir()) == []


@pytest.mark.parametrize("schema_version", [True, 2.0, "2"])
def test_job_profile_requires_integer_schema_version(tmp_path, schema_version):
    with pytest.raises(ProfileValidationError, match="schema"):
        JobProfile(
            schema_version=schema_version,
            profile_id="job-1",
            name="job",
            left=LocalEndpoint(tmp_path),
            right=DrimeEndpoint("drime-personal", 123, None, "backup"),
        )


def test_job_store_resolves_locators_in_precedence_order(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    directory = tmp_path / "jobs"
    store = JobStore(directory)

    path_target = directory / "existing-path.toml"
    store.save(
        _job_profile(source, profile_id="path-target", name="Path target"),
        path_target,
    )
    id_collision = directory / "id-collision.toml"
    store.save(
        _job_profile(source, profile_id=str(path_target), name="ID collision"),
        id_collision,
    )
    assert store.resolve_path(path_target) == path_target

    id_target = store.save(
        _job_profile(source, profile_id="lookup", name="ID target"),
        directory / "id-target.toml",
    )
    store.save(
        _job_profile(source, profile_id="stem-collision", name="Stem collision"),
        directory / "lookup.toml",
    )
    assert store.resolve_path("lookup") == id_target

    stem_target = store.save(
        _job_profile(source, profile_id="stem-target", name="Other name"),
        directory / "same.toml",
    )
    store.save(
        _job_profile(source, profile_id="name-collision", name="same"),
        directory / "name-target.toml",
    )
    assert store.resolve_path("same") == stem_target

    name_target = store.save(
        _job_profile(source, profile_id="friendly-id", name="Friendly job"),
        directory / "friendly-file.toml",
    )
    assert store.resolve_path("Friendly job") == name_target


def test_job_store_rejects_ambiguous_exact_names(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    directory = tmp_path / "jobs"
    store = JobStore(directory)
    store.save(
        _job_profile(source, profile_id="first", name="Duplicate job"),
        directory / "first.toml",
    )
    store.save(
        _job_profile(source, profile_id="second", name="Duplicate job"),
        directory / "second.toml",
    )

    with pytest.raises(ProfileValidationError, match="locator is ambiguous") as error:
        store.resolve_path("Duplicate job")
    assert "first" in str(error.value)
    assert "second" in str(error.value)
