from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from cloudhopper.backends.rclone_config import RcloneRemoteProvisioner
from cloudhopper.executor import BackupExecutor
from cloudhopper.jobs import BackupProfileStore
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
)
from cloudhopper.models import Location
from cloudhopper.planner import BackupPlanner, PlannedAction
from cloudhopper.providers.drime import (
    RemoteFileRef,
    RemoteFolderRef,
    RemoteIntegrityVerification,
    RemoteInventory,
    WorkspaceRef,
)


class FakeDrime:
    def __init__(self):
        self.workspaces = [WorkspaceRef(123, "workspace")]
        self.existing_paths = {"backup", "backup/my_pc"}
        self.contents = {"remote-only.txt": b"remote"}
        self.files = {
            "remote-only.txt": RemoteFileRef(
                90, "remote-only.txt", 6, hashlib.sha256(b"remote").hexdigest(), None
            )
        }
        self.ensure_calls = []
        self.inventory_calls = []
        self.mtime_calls = []
        self.next_file_id = 100

    async def list_workspaces(self):
        return self.workspaces

    async def resolve_folder(self, workspace_id: int, path: str):
        if path not in self.existing_paths:
            return None
        return RemoteFolderRef(
            77 if path else None,
            path.rsplit("/", 1)[-1] if path else "",
            path,
            workspace_id,
        )

    async def ensure_folder(self, workspace_id: int, path: str):
        self.ensure_calls.append((workspace_id, path))
        self.existing_paths.add(path)
        return RemoteFolderRef(77, path.rsplit("/", 1)[-1], path, workspace_id)

    async def list_inventory_recursive(self, workspace_id: int, folder_id: int | None):
        self.inventory_calls.append((workspace_id, folder_id))
        return RemoteInventory(tuple(self.files.values()), ())

    async def verify_integrity(self, entry_id: int, expected_sha256: str):
        remote = next(file for file in self.files.values() if file.id == entry_id)
        server_sha256 = hashlib.sha256(self.contents[remote.relative_path]).hexdigest()
        status = "verified" if server_sha256 == expected_sha256 else "mismatch"
        return RemoteIntegrityVerification(
            entry_id, expected_sha256, server_sha256, status
        )

    async def set_client_mtime(self, entry_id: int, epoch_ms: int):
        remote = next(file for file in self.files.values() if file.id == entry_id)
        self.files[remote.relative_path] = replace(
            remote, client_last_modified=epoch_ms
        )
        self.mtime_calls.append((entry_id, epoch_ms))


class FakeRclone:
    config_path = None

    def __init__(self, drime: FakeDrime):
        self.drime = drime
        self.list_calls = []
        self.copy_calls = []

    async def list_entries(self, location: Location, *, extra_env=None):
        self.list_calls.append((location, dict(extra_env or {})))
        return []

    async def copy_selected_tree(
        self,
        source_root: Path,
        destination: str,
        relative_paths,
        *,
        status_callback=None,
        extra_env=None,
    ):
        paths = tuple(relative_paths)
        self.copy_calls.append((source_root, destination, paths, dict(extra_env or {})))
        for relative_path in paths:
            content = (source_root / relative_path).read_bytes()
            self.drime.contents[relative_path] = content
            existing = self.drime.files.get(relative_path)
            if existing is None:
                file_id = self.drime.next_file_id
                self.drime.next_file_id += 1
            else:
                file_id = existing.id
            self.drime.files[relative_path] = RemoteFileRef(
                file_id,
                relative_path,
                len(content),
                hashlib.sha256(content).hexdigest(),
                None,
            )
        if status_callback is not None:
            await status_callback(f"copied {len(paths)} selected files")


class FakeCredentialResolver:
    def __init__(self):
        self.references = []

    def resolve(self, reference, *, vault_password=None):
        self.references.append((reference, vault_password))
        return "acceptance-token"


def test_saved_profile_backup_skips_unchanged_files_and_uploads_same_size_change(
    tmp_path,
):
    source = tmp_path / "source"
    (source / "nested").mkdir(parents=True)
    (source / "data.txt").write_bytes(b"alpha")
    (source / "nested" / "report.txt").write_bytes(b"daily report")
    (source / "ignored.tmp").write_bytes(b"excluded")
    profile = BackupProfile(
        schema_version=1,
        profile_id="acceptance-profile",
        name="acceptance-job",
        source=LocalSource(source),
        destination=DrimeDestination(
            "env:DRIME_TOKEN", 123, "workspace", "backup/my_pc"
        ),
        filters=FilterSpec(("*.tmp",)),
        comparison=ComparisonSpec(),
    )
    store = BackupProfileStore(tmp_path / "jobs")
    stored_path = store.save(profile)
    loaded_profile = store.load(stored_path)

    drime = FakeDrime()
    rclone = FakeRclone(drime)
    credentials = FakeCredentialResolver()
    planner = BackupPlanner(drime)
    executor = BackupExecutor(drime, rclone, credential_resolver=credentials)

    first_plan = asyncio.run(planner.plan(loaded_profile))
    assert [file.relative_path for file in first_plan.upload_files] == [
        "data.txt",
        "nested/report.txt",
    ]
    assert first_plan.excluded_files == 1
    assert first_plan.upload_bytes == len(b"alpha") + len(b"daily report")
    first_result = asyncio.run(executor.execute(first_plan))

    assert first_result.status == "completed"
    assert all(result.verified is True for result in first_result.files)
    assert all(result.metadata_repaired is True for result in first_result.files)
    assert rclone.copy_calls[0][2] == ("data.txt", "nested/report.txt")
    remote_name = RcloneRemoteProvisioner.remote_name(profile.profile_id)
    expected_location = Location.remote_path(remote_name, "backup/my_pc")
    assert rclone.copy_calls[0][1] == f"{remote_name}:backup/my_pc"
    assert rclone.list_calls[0][0] == expected_location
    assert (
        rclone.list_calls[0][1][f"RCLONE_CONFIG_{remote_name.upper()}_ACCESS_TOKEN"]
        == "acceptance-token"
    )
    assert all("remote-only.txt" not in call[2] for call in rclone.copy_calls)
    assert (
        drime.files["remote-only.txt"].file_hash
        == hashlib.sha256(b"remote").hexdigest()
    )
    assert drime.mtime_calls

    second_plan = asyncio.run(planner.plan(loaded_profile))
    assert second_plan.upload_files == ()
    assert second_plan.upload_bytes == 0
    assert len(second_plan.skip_files) == 2
    second_result = asyncio.run(executor.execute(second_plan))

    assert second_result.status == "no_op"
    assert len(rclone.copy_calls) == 1

    (source / "data.txt").write_bytes(b"bravo")
    drime.files["data.txt"] = replace(
        drime.files["data.txt"],
        file_hash=hashlib.sha256(b"bravo").hexdigest(),
    )
    assert drime.contents["data.txt"] == b"alpha"
    changed_plan = asyncio.run(planner.plan(loaded_profile))
    assert [file.relative_path for file in changed_plan.upload_files] == ["data.txt"]
    assert changed_plan.files[0].remote_sha256 == hashlib.sha256(b"alpha").hexdigest()
    assert changed_plan.files[0].action is PlannedAction.UPLOAD
    changed_result = asyncio.run(executor.execute(changed_plan))

    assert changed_result.status == "completed"
    assert all(result.verified is True for result in changed_result.files)
    assert rclone.copy_calls[1][2] == ("data.txt",)
    assert len(rclone.list_calls) == 2
    assert drime.ensure_calls == []
    assert "remote-only.txt" in drime.files
    assert drime.files["data.txt"].file_hash == hashlib.sha256(b"bravo").hexdigest()
    assert credentials.references == [
        ("env:DRIME_TOKEN", None),
        ("env:DRIME_TOKEN", None),
    ]


def test_v2_job_execution_uses_selected_direction_and_account_identity(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "data.txt").write_bytes(b"job data")
    profile = JobProfile(
        schema_version=2,
        profile_id="job-acceptance",
        name="portable-job",
        left=DrimeEndpoint("drime-primary", 123, "workspace", "backup/my_pc"),
        right=LocalEndpoint(source),
        operation=OperationSpec(direction="right-to-left"),
    )
    drime = FakeDrime()
    rclone = FakeRclone(drime)
    plan = asyncio.run(BackupPlanner(drime).plan(profile))
    credentials = FakeCredentialResolver()

    class AccountStore:
        @staticmethod
        def get(account_id):
            assert account_id == "drime-primary"
            return SimpleNamespace(credential_ref="env:ACCOUNT_TOKEN")

    executor = BackupExecutor(
        drime,
        rclone,
        credential_resolver=credentials,
        remote_store=AccountStore(),
    )

    result = asyncio.run(executor.execute(plan))
    assert credentials.references == [("env:ACCOUNT_TOKEN", None)]

    remote_name = RcloneRemoteProvisioner.remote_name("drime-primary")
    assert plan.account_id == "drime-primary"
    assert result.status == "completed"
    assert rclone.copy_calls[0][2] == ("data.txt",)
    assert rclone.copy_calls[0][1] == f"{remote_name}:backup/my_pc"
    assert rclone.list_calls[0][0] == Location.remote_path(remote_name, "backup/my_pc")
    assert drime.files["data.txt"].file_hash == hashlib.sha256(b"job data").hexdigest()
