import asyncio
from pathlib import Path

from cloudhopper.providers.drime import RemoteFolderRef, WorkspaceRef
from cloudhopper.tui.backup_builder import BackupBuilder, BackupBuilderStage


class FakeDrime:
    def __init__(self):
        self.workspaces = [WorkspaceRef(10, "notebook"), WorkspaceRef(20, "archive")]
        self.folders = {
            None: [RemoteFolderRef(1, "backup", "backup", 10)],
            1: [RemoteFolderRef(2, "projects", "backup/projects", 10)],
            2: [],
        }
        self.created = []
        self.folder_calls = []

    async def list_workspaces(self):
        return self.workspaces

    async def list_folders(self, workspace_id, parent_id):
        self.folder_calls.append((workspace_id, parent_id))
        return self.folders.get(parent_id, [])

    async def resolve_folder(self, workspace_id, path):
        paths = {folder.path for folders in self.folders.values() for folder in folders}
        return next(
            (
                RemoteFolderRef(99, path.rsplit("/", 1)[-1], path, workspace_id)
                for path_item in paths
                if path_item == path
            ),
            None,
        )

    async def ensure_folder(self, workspace_id, path):
        self.created.append((workspace_id, path))


class FakeResolver:
    def __init__(self):
        self.references = []

    def resolve(self, reference, *, vault_password=None):
        self.references.append((reference, vault_password))
        return "secret-token"


def test_stage_navigation_retains_choices_when_moving_backward(tmp_path):
    builder = BackupBuilder(tmp_path)
    builder.advance()
    builder.advance()
    builder.credential_ref = "env:DRIME_TOKEN"
    builder.stage = BackupBuilderStage.WORKSPACE
    builder.workspace_refs = [WorkspaceRef(10, "notebook")]
    builder.workspace_index = 0
    builder.destination_path = "backup/projects"

    assert builder.back() is BackupBuilderStage.CREDENTIAL
    assert builder.back() is BackupBuilderStage.PROVIDER
    assert builder.credential_ref == "env:DRIME_TOKEN"
    assert builder.destination_path == "backup/projects"
    assert builder.workspace.id == 10


def test_credential_connection_and_workspace_refresh_preserve_selection(tmp_path):
    builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.CREDENTIAL)
    builder.credential_ref = "env:DRIME_TOKEN"
    service = FakeDrime()
    resolver = FakeResolver()

    received_tokens = []

    def service_factory(token):
        received_tokens.append(token)
        return service

    workspaces = asyncio.run(builder.connect_credential(resolver, service_factory))
    assert builder.stage is BackupBuilderStage.WORKSPACE
    assert [workspace.id for workspace in workspaces] == [10, 20]
    builder.workspace_index = 1
    service.workspaces = [WorkspaceRef(10, "notebook"), WorkspaceRef(20, "renamed")]
    refreshed = asyncio.run(builder.refresh_workspaces())

    assert refreshed[1].name == "renamed"
    assert builder.workspace.id == 20
    assert received_tokens == ["secret-token"]
    assert resolver.references == [("env:DRIME_TOKEN", None)]
    assert "secret-token" not in repr(builder)


def test_credential_change_clears_workspace_and_destination_binding(tmp_path):
    builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.CREDENTIAL)
    builder.credential_ref = "env:DRIME_TOKEN"
    service = FakeDrime()
    asyncio.run(builder.connect_credential(FakeResolver(), lambda token: service))
    builder.workspace_index = 1
    builder.destination_path = "backup/projects"
    builder.stage = BackupBuilderStage.CREDENTIAL
    builder.credential_ref = "env:OTHER_DRIME_TOKEN"

    asyncio.run(builder.connect_credential(FakeResolver(), lambda token: service))

    assert builder.workspace.id == 10
    assert builder.destination_path == ""
    assert builder.current_folder_path == ""


def test_loading_profile_preserves_workspace_destination_and_options(tmp_path):
    from cloudhopper.jobs.models import (
        BackupProfile,
        ComparisonSpec,
        DrimeDestination,
        FilterSpec,
        LocalSource,
        RcloneSpec,
    )

    profile = BackupProfile(
        schema_version=1,
        profile_id="saved-id",
        name="saved-name",
        source=LocalSource(tmp_path),
        destination=DrimeDestination("env:DRIME_TOKEN", 20, "archive", "backup/saved"),
        filters=FilterSpec(("*.tmp",)),
        comparison=ComparisonSpec(preserve_mtime=False),
        rclone=RcloneSpec(transfers=4, checkers=8),
    )
    builder = BackupBuilder.from_profile(profile)
    builder.stage = BackupBuilderStage.CREDENTIAL
    service = FakeDrime()

    asyncio.run(builder.connect_credential(FakeResolver(), lambda _token: service))
    builder.advance()
    asyncio.run(builder.refresh_folders())

    assert builder.workspace.id == 20
    assert builder.destination_path == "backup/saved"
    assert builder.build_profile() == profile

    stale_builder = BackupBuilder.from_profile(profile)
    stale_builder.stage = BackupBuilderStage.CREDENTIAL
    service.workspaces = [WorkspaceRef(10, "notebook")]
    asyncio.run(
        stale_builder.connect_credential(FakeResolver(), lambda _token: service)
    )
    assert stale_builder.workspace.id == 10
    assert stale_builder.destination_path == ""


def test_native_destination_browsing_and_uncreated_path_preview(tmp_path):
    builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.WORKSPACE)
    service = FakeDrime()
    builder._drime = service
    builder.workspace_refs = [
        WorkspaceRef(10, "notebook"),
        WorkspaceRef(20, "archive"),
    ]

    asyncio.run(builder.refresh_folders())
    assert builder.folder_entries[0].name == "backup"
    asyncio.run(builder.enter_selected_folder())
    assert builder.current_folder_path == "backup"
    assert service.folder_calls[-1] == (10, 1)
    asyncio.run(builder.enter_selected_folder())
    assert builder.current_folder_path == "backup/projects"
    assert asyncio.run(builder.go_parent_folder()) == "backup"

    missing = asyncio.run(builder.preview_destination("backup/new/deep"))
    assert missing == ("backup/new", "backup/new/deep")
    assert service.created == []
    assert builder.destination_path == "backup/new/deep"

    builder.workspace_index = 1
    asyncio.run(builder.refresh_folders())
    assert builder.current_folder_path == ""
    assert builder.destination_path == ""
    assert service.folder_calls[-1] == (20, None)


def test_exclusion_stage_retains_rules_and_advances_to_review(tmp_path):
    (tmp_path / "ignored.tmp").write_text("data")
    builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.EXCLUSIONS)
    builder.exclude_rules = ("*.tmp",)
    editor = asyncio.run(builder.setup_exclusions())

    assert editor.rules == ["*.tmp"]
    assert builder.advance() is BackupBuilderStage.REVIEW
    assert builder.exclude_rules == ("*.tmp",)
    assert Path(builder.source) == tmp_path
