import asyncio
from types import SimpleNamespace

import pytest

from cloudhopper.backends.rclone import RcloneError
from cloudhopper.backends.rclone_config import RcloneRemoteProvisioner
from cloudhopper.errors import (
    BackupConflictError,
    DestinationResolutionError,
    DrimeServiceError,
    ProviderBindingError,
    VerificationError,
    WorkspaceNotFoundError,
)
from cloudhopper.executor import BackupExecutor
from cloudhopper.jobs.models import BackupProfile, DrimeDestination, LocalSource
from cloudhopper.models import Location
from cloudhopper.planner import (
    BackupPlan,
    PlannedAction,
    PlannedDeletion,
    PlannedFile,
)
from cloudhopper.providers.drime import (
    RemoteFileRef,
    RemoteFolderRef,
    WorkspaceRef,
)


class FakeDrime:
    def __init__(self, *, workspaces=None, existing_paths=None):
        self.workspaces = (
            [WorkspaceRef(123, "workspace")] if workspaces is None else list(workspaces)
        )
        self.existing_paths = set(existing_paths or {"backup", "backup/my_pc"})
        self.resolve_calls = []
        self.ensure_calls = []
        self.inventory_files = ()
        self.integrity_result = "unknown"
        self.mtime_calls = []
        self.mtime_error = False

        self.trash_calls = []

    async def list_workspaces(self):
        return self.workspaces

    async def resolve_folder(self, workspace_id, path):
        self.resolve_calls.append((workspace_id, path))
        if not path:
            return RemoteFolderRef(None, "", "", workspace_id)
        if path not in self.existing_paths:
            return None
        return RemoteFolderRef(77, path.rsplit("/", 1)[-1], path, workspace_id)

    async def ensure_folder(self, workspace_id, path):
        self.ensure_calls.append((workspace_id, path))
        self.existing_paths.add(path)
        return RemoteFolderRef(77, path.rsplit("/", 1)[-1], path, workspace_id)

    async def list_inventory_recursive(self, workspace_id, folder_id):
        return SimpleNamespace(files=self.inventory_files, folders=())

    async def verify_hash(self, entry_id, sha256):
        return self.integrity_result

    async def set_client_mtime(self, entry_id, epoch_ms):
        self.mtime_calls.append((entry_id, epoch_ms))
        if self.mtime_error:
            raise DrimeServiceError("metadata unavailable")

    async def trash_file_entries(self, workspace_id, entry_ids):
        self.trash_calls.append((workspace_id, tuple(entry_ids)))


class FakeRclone:
    config_path = None

    def __init__(self, *, fail=False):
        self.fail = fail
        self.list_calls = []
        self.copy_calls = []

    async def list_entries(self, location, *, extra_env=None):
        self.list_calls.append((location, dict(extra_env or {})))
        if self.fail:
            raise RcloneError("remote path unavailable")
        return []

    async def copy_selected_tree(
        self,
        source_root,
        destination,
        relative_paths,
        *,
        status_callback=None,
        extra_env=None,
    ):
        self.copy_calls.append(
            (source_root, destination, tuple(relative_paths), dict(extra_env or {}))
        )
        if status_callback is not None:
            await status_callback("rclone progress")


class FakeCredentialResolver:
    def __init__(self):
        self.references = []

    def resolve(self, reference, *, vault_password=None):
        self.references.append((reference, vault_password))
        return "secret-token"


def _profile(root):
    return BackupProfile(
        schema_version=1,
        profile_id="profile-1",
        name="nightly",
        source=LocalSource(root),
        destination=DrimeDestination(
            "env:DRIME_TOKEN", 123, "workspace", "backup/my_pc"
        ),
    )


def _upload_file(path):
    metadata = path.stat()
    return PlannedFile(
        relative_path="file.txt",
        local_path=path,
        size=metadata.st_size,
        action=PlannedAction.UPLOAD,
        reason="new file",
        mtime_ns=metadata.st_mtime_ns,
        ctime_ns=metadata.st_ctime_ns,
        device=metadata.st_dev,
        inode=metadata.st_ino,
        local_sha256="a" * 64,
    )


def _plan(profile, *, files=(), create_segments=(), deletion_candidates=()):
    files = tuple(files)
    return BackupPlan(
        profile=profile,
        files=files,
        source_files=len(files),
        source_bytes=sum(file.size for file in files),
        included_files=len(files),
        included_bytes=sum(file.size for file in files),
        excluded_files=0,
        excluded_bytes=0,
        scan_warnings=(),
        destination_create_segments=tuple(create_segments),
        conflicts=(),
        issues=(),
        sync=bool(deletion_candidates),
        deletion_candidates=tuple(deletion_candidates),
    )


def _executor(drime, rclone, credentials=None):
    return BackupExecutor(
        drime,
        rclone,
        credential_resolver=credentials or FakeCredentialResolver(),
    )


def test_stale_source_aborts_before_provider_mutation(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("original")
    profile = _profile(tmp_path)
    plan = _plan(profile, files=(_upload_file(source),))
    source.write_text("changed content")
    drime = FakeDrime()
    rclone = FakeRclone()

    with pytest.raises(BackupConflictError, match="source changed after planning"):
        asyncio.run(_executor(drime, rclone).preflight(plan, create_destination=True))

    assert drime.ensure_calls == []
    assert drime.resolve_calls == []
    assert rclone.list_calls == []


def test_missing_workspace_blocks_before_destination_creation(tmp_path):
    profile = _profile(tmp_path)
    plan = _plan(profile, create_segments=("backup/my_pc",))
    drime = FakeDrime(workspaces=[], existing_paths={"backup"})
    rclone = FakeRclone()

    with pytest.raises(WorkspaceNotFoundError):
        asyncio.run(_executor(drime, rclone).preflight(plan, create_destination=True))

    assert drime.ensure_calls == []
    assert drime.resolve_calls == []


def test_destination_creation_waits_for_explicit_run_confirmation(tmp_path):
    profile = _profile(tmp_path)
    plan = _plan(profile, create_segments=("backup/my_pc",))
    drime = FakeDrime(existing_paths={"backup"})
    rclone = FakeRclone()
    credentials = FakeCredentialResolver()
    executor = _executor(drime, rclone, credentials)

    with pytest.raises(DestinationResolutionError, match="explicit run confirmation"):
        asyncio.run(executor.preflight(plan))
    assert drime.ensure_calls == []
    assert rclone.list_calls == []

    binding = asyncio.run(executor.preflight(plan, create_destination=True))

    assert drime.ensure_calls == [(123, "backup/my_pc")]
    assert binding.destination_folder.path == "backup/my_pc"
    assert binding.workspace.id == 123
    assert len(rclone.list_calls) == 1
    location, environment = rclone.list_calls[0]
    assert location == Location.remote_path(binding.rclone_remote.name, "backup/my_pc")
    assert (
        environment[f"RCLONE_CONFIG_{binding.rclone_remote.name.upper()}_WORKSPACE_ID"]
        == "123"
    )
    assert credentials.references == [
        ("env:DRIME_TOKEN", None),
        ("env:DRIME_TOKEN", None),
    ]


def test_preflight_provisions_with_stable_account_identity(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("content")
    profile = _profile(tmp_path)
    plan = _plan(profile, files=(_upload_file(source),))
    executor = _executor(FakeDrime(), FakeRclone())

    binding = asyncio.run(
        executor.preflight(
            plan,
            resolved_token="token",
            account_id="drime-personal",
        )
    )

    assert binding.rclone_remote.name == RcloneRemoteProvisioner.remote_name(
        "drime-personal"
    )
    assert (
        binding.rclone_remote.extra_env[
            f"RCLONE_CONFIG_{binding.rclone_remote.name.upper()}_WORKSPACE_ID"
        ]
        == "123"
    )


def test_destination_missing_after_plan_is_not_created_unless_reviewed(tmp_path):
    profile = _profile(tmp_path)
    plan = _plan(profile)
    drime = FakeDrime(existing_paths={"backup"})
    rclone = FakeRclone()

    with pytest.raises(DestinationResolutionError, match="create a new plan"):
        asyncio.run(_executor(drime, rclone).preflight(plan, create_destination=True))

    assert drime.ensure_calls == []
    assert rclone.list_calls == []


def test_rclone_visibility_failure_is_a_binding_mismatch(tmp_path):
    profile = _profile(tmp_path)
    plan = _plan(profile)
    drime = FakeDrime()
    rclone = FakeRclone(fail=True)

    with pytest.raises(ProviderBindingError, match="not visible through rclone"):
        asyncio.run(_executor(drime, rclone).preflight(plan))

    assert len(rclone.list_calls) == 1
    assert drime.ensure_calls == []


def test_execute_zero_upload_plan_is_a_no_op(tmp_path):
    profile = _profile(tmp_path)
    plan = _plan(profile)
    drime = FakeDrime()
    rclone = FakeRclone()
    events = []

    result = asyncio.run(_executor(drime, rclone).execute(plan, on_event=events.append))

    assert result.status == "no_op"
    assert result.files == ()
    assert drime.resolve_calls == []
    assert rclone.list_calls == []
    assert rclone.copy_calls == []
    assert [event.phase.value for event in events] == ["DONE"]


def test_execute_verifies_upload_repairs_mtime_and_emits_phases(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("payload")
    profile = _profile(tmp_path)
    planned = _upload_file(source)
    plan = _plan(profile, files=(planned,))
    drime = FakeDrime()
    drime.inventory_files = (
        RemoteFileRef(55, "file.txt", planned.size, "a" * 64, None),
    )
    rclone = FakeRclone()
    events = []

    result = asyncio.run(_executor(drime, rclone).execute(plan, on_event=events.append))

    assert result.status == "completed"
    assert result.files[0].state == "metadata_repaired"
    assert result.files[0].verified is True
    assert result.files[0].metadata_repaired is True
    assert drime.mtime_calls == [(55, planned.mtime_ns // 1_000_000)]
    assert rclone.copy_calls[0][2] == ("file.txt",)
    phases = [event.phase.value for event in events]
    assert phases == [
        "VALIDATING",
        "VERIFYING_BINDING",
        "WRITING_TRANSFER_MANIFEST",
        "TRANSFERRING",
        "TRANSFERRING",
        "VERIFYING_UPLOADS",
        "RESTORING_METADATA",
        "DONE",
    ]
    assert any(event.message == "rclone progress" for event in events)


def test_execute_verification_mismatch_and_size_mismatch_fail(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("payload")
    profile = _profile(tmp_path)
    planned = _upload_file(source)
    plan = _plan(profile, files=(planned,))

    for remote in (
        RemoteFileRef(55, "file.txt", planned.size, "b" * 64, None),
        RemoteFileRef(55, "file.txt", planned.size + 1, "a" * 64, None),
    ):
        drime = FakeDrime()
        drime.inventory_files = (remote,)
        with pytest.raises(VerificationError):
            asyncio.run(_executor(drime, FakeRclone()).execute(plan))


def test_execute_reports_unknown_hash_and_mtime_repair_failure(tmp_path):
    source = tmp_path / "file.txt"
    source.write_text("payload")
    profile = _profile(tmp_path)
    planned = _upload_file(source)
    plan = _plan(profile, files=(planned,))
    drime = FakeDrime()
    drime.inventory_files = (RemoteFileRef(55, "file.txt", planned.size, None, None),)
    drime.mtime_error = True

    result = asyncio.run(_executor(drime, FakeRclone()).execute(plan))

    assert result.status == "completed_with_warnings"
    assert result.files[0].state == "metadata_repair_failed"
    assert result.files[0].verified is None
    assert result.files[0].metadata_repaired is False
    assert len(result.warnings) == 2


def test_preflight_reuses_the_builder_resolved_credential(tmp_path):
    profile = _profile(tmp_path)
    plan = _plan(profile)
    drime = FakeDrime()
    rclone = FakeRclone()
    credentials = FakeCredentialResolver()
    executor = _executor(drime, rclone, credentials)

    binding = asyncio.run(executor.preflight(plan, resolved_token="shared-token"))

    assert credentials.references == []
    token_key = f"RCLONE_CONFIG_{binding.rclone_remote.name.upper()}_ACCESS_TOKEN"
    assert rclone.list_calls[0][1][token_key] == "shared-token"


def test_sync_deletions_require_confirmation_and_use_recoverable_trash(tmp_path):
    candidate = PlannedDeletion("remote-only.txt", 90, 4)
    plan = _plan(_profile(tmp_path), deletion_candidates=(candidate,))
    drime = FakeDrime()
    drime.inventory_files = (RemoteFileRef(90, "remote-only.txt", 4, None, None),)
    rclone = FakeRclone()
    executor = _executor(drime, rclone)

    with pytest.raises(BackupConflictError, match="explicit confirmation"):
        asyncio.run(executor.execute(plan))
    assert drime.trash_calls == []

    result = asyncio.run(executor.execute(plan, confirm_deletions=True))

    assert result.status == "completed"
    assert [(file.relative_path, file.state) for file in result.files] == [
        ("remote-only.txt", "trashed")
    ]
    assert drime.trash_calls == [(123, (90,))]
    assert rclone.copy_calls == []


def test_sync_deletion_refuses_changed_remote_candidates(tmp_path):
    candidate = PlannedDeletion("remote-only.txt", 90, 4)
    plan = _plan(_profile(tmp_path), deletion_candidates=(candidate,))
    drime = FakeDrime()
    drime.inventory_files = (RemoteFileRef(91, "remote-only.txt", 4, None, None),)

    with pytest.raises(BackupConflictError, match="changed after planning"):
        asyncio.run(
            _executor(drime, FakeRclone()).execute(plan, confirm_deletions=True)
        )

    assert drime.trash_calls == []
