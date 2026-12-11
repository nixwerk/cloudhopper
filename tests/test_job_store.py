import os
from pathlib import Path

import pytest

from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalSource,
    RcloneSpec,
)
from cloudhopper.jobs.store import BackupProfileStore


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
