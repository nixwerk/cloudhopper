import asyncio
from pathlib import Path

from cloudhopper.config import load_config
from cloudhopper.jobs import BackupProfileStore
from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalSource,
    RcloneSpec,
)
from cloudhopper.tui.app import CloudHopperTUI
from cloudhopper.tui.backup_builder import BackupBuilder, BackupBuilderStage
from cloudhopper.tui.exclusions import BackupExclusionEditor


def _saved_profile(source: Path) -> BackupProfile:
    return BackupProfile(
        schema_version=1,
        profile_id="saved-profile",
        name="saved-job",
        source=LocalSource(source),
        destination=DrimeDestination(
            "env:DRIME_TOKEN", 123, "notebook", "backup/my_pc"
        ),
        filters=FilterSpec(("*.tmp",)),
        comparison=ComparisonSpec(preserve_mtime=False),
        rclone=RcloneSpec(transfers=4, checkers=8),
    )


def test_tui_renders_without_running(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    rendered = app._render()
    text = "".join(fragment[1] for fragment in rendered)
    assert "CloudHopper" in text
    assert "LEFT:" in text or "RIGHT:" in text


def test_exclusion_screen_keeps_filtered_entries_visible_and_shows_totals(tmp_path):
    root = tmp_path / "source"
    (root / "vendor").mkdir(parents=True)
    (root / "vendor" / "dep.py").write_bytes(b"abc")
    (root / "README.md").write_bytes(b"hello")
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.exclusion_editor = BackupExclusionEditor(root, ("/vendor/",))
    app.mode = "exclusions"

    text = "".join(fragment[1] for fragment in app._render())

    assert "vendor/dep.py" in text
    assert "[~] vendor/dep.py" in text
    assert "excluded by /vendor/" in text
    assert "README.md" in text
    assert "Excluded: 1 files / 3B" in text


def test_exclusion_manager_renders_rule_impact_and_removal_help(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "scratch.tmp").write_bytes(b"12345")
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.exclusion_editor = BackupExclusionEditor(root, ("*.tmp",))
    app.mode = "exclusion-manager"

    text = "".join(fragment[1] for fragment in app._render())

    assert "*.tmp" in text
    assert "remove: include 1 files / 5B" in text
    assert "d remove" in text


def test_backup_builder_screen_shows_source_contents_semantics(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.backup_builder = BackupBuilder(tmp_path)
    app.mode = "backup-builder"

    text = "".join(fragment[1] for fragment in app._render())

    assert "Stage: SOURCE" in text
    assert f"Source root: {tmp_path}" in text
    assert "Contents are copied, not the root directory name itself." in text


def _review_app(tmp_path, *, conflicts=()):
    from cloudhopper.planner import BackupPlan
    from cloudhopper.providers.drime import WorkspaceRef

    builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.PLAN)
    builder.credential_ref = "env:DRIME_TOKEN"
    builder._resolved_token = "secret-token"
    builder._drime = object()
    builder.workspace_refs = [WorkspaceRef(123, "notebook")]
    builder.destination_path = "backup/my_pc"
    profile = builder.build_profile()
    plan = BackupPlan(
        profile=profile,
        files=(),
        source_files=3,
        source_bytes=30,
        included_files=2,
        included_bytes=20,
        excluded_files=1,
        excluded_bytes=10,
        scan_warnings=(),
        destination_create_segments=(),
        conflicts=tuple(conflicts),
        issues=(),
    )
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.backup_builder = builder
    app.backup_plan = plan
    app.mode = "backup-builder"
    return app


def test_backup_review_shows_totals_and_zero_deletions(tmp_path):
    app = _review_app(tmp_path)

    text = "".join(fragment[1] for fragment in app._render())

    assert "Scan: 3 files / 30B" in text
    assert "Included: 2 files / 20B" in text
    assert "Excluded: 1 files / 10B" in text
    assert "Upload: 0 files / 0B" in text
    assert "delete 0 files" in text
    assert "Press R to run this backup-only plan" in text


def test_reviewed_backup_profile_can_be_saved_without_resolved_token(tmp_path):
    app = _review_app(tmp_path)
    store = BackupProfileStore(tmp_path / "jobs")
    app.profile_store = store

    app._save_reviewed_backup_job()

    saved_path = app.saved_jobs[0].path
    saved = store.load(saved_path)
    content = saved_path.read_text(encoding="utf-8")
    assert saved == app.backup_plan.profile
    assert "secret-token" not in content
    assert app.saved_jobs[0].profile_id == saved.profile_id
    assert "Saved backup profile" in app.status


def test_conflicting_review_blocks_executor_invocation(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.planner import PlanConflict

    conflict = PlanConflict("file.txt", "file", "directory", "type conflict")
    app = _review_app(tmp_path, conflicts=(conflict,))
    called = []

    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            called.append("constructed")

    monkeypatch.setattr(tui_app, "BackupExecutor", FakeExecutor)
    asyncio.run(app._execute_backup_plan())

    assert called == []
    assert "Run blocked" in app.status


def test_run_uses_executor_and_reports_events(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.executor import BackupEvent, BackupPhase, BackupResult

    app = _review_app(tmp_path)
    calls = []

    class FakeExecutor:
        def __init__(self, drime, rclone, *, credential_resolver):
            calls.append(("init", drime, rclone))

        async def execute(self, plan, **kwargs):
            calls.append(("execute", plan, kwargs))
            kwargs["on_event"](BackupEvent(BackupPhase.TRANSFERRING, "upload progress"))
            return BackupResult("completed", ())

    monkeypatch.setattr(tui_app, "BackupExecutor", FakeExecutor)
    asyncio.run(app._execute_backup_plan())

    assert calls[1][0] == "execute"
    assert calls[1][2]["create_destination"] is True
    assert calls[1][2]["resolved_token"] == "secret-token"
    assert app.backup_builder.stage.value == "RUN"
    assert app.backup_result.status == "completed"
    assert app.status == "Backup completed"


def test_backup_review_is_usable_in_narrow_terminal(tmp_path, monkeypatch):
    import os

    import cloudhopper.tui.app as tui_app

    app = _review_app(tmp_path)
    monkeypatch.setattr(
        tui_app.shutil, "get_terminal_size", lambda fallback: os.terminal_size((50, 24))
    )

    text = "".join(fragment[1] for fragment in app._render())

    assert "delete 0 files" in text
    assert max(map(len, text.splitlines())) <= 50


def _job_library_app(tmp_path, profile=None):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    store = BackupProfileStore(tmp_path / "jobs")
    if profile is not None:
        store.save(profile)
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.profile_store = store
    app._refresh_saved_jobs()
    app.mode = "job-library"
    return app, store


def test_job_library_lists_saved_profiles(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    app, _store = _job_library_app(tmp_path, _saved_profile(source))

    text = "".join(fragment[1] for fragment in app._render())

    assert "saved-job" in text
    assert str(source) in text
    assert "Drime:backup/my_pc" in text
    assert "d remove local" in text


def test_loading_saved_job_prepares_review_without_running(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _saved_profile(source)
    app, _store = _job_library_app(tmp_path, profile)

    app._load_selected_saved_job()

    assert app.mode == "backup-builder"
    assert app.backup_builder.stage is BackupBuilderStage.SOURCE
    assert app.backup_builder.profile_template == profile
    assert app.backup_builder.destination_path == "backup/my_pc"
    assert app.backup_builder.exclude_rules == ("*.tmp",)
    assert app.backup_run_loading is False
    assert app.backup_result is None
    assert "no transfer started" in app.status


def test_import_adds_profile_to_library_without_running(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _saved_profile(source)
    external = tmp_path / "portable.toml"
    BackupProfileStore(tmp_path / "external").export_file(profile, external)
    app, store = _job_library_app(tmp_path)

    app._import_saved_job(external)

    assert len(app.saved_jobs) == 1
    assert store.load(app.saved_jobs[0].path) == profile
    assert app.mode == "job-library"
    assert app.backup_builder is None
    assert app.backup_run_loading is False
    assert "not run" in app.status


def test_export_writes_selected_profile(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _saved_profile(source)
    app, _store = _job_library_app(tmp_path, profile)
    target = tmp_path / "exported.toml"

    app._export_selected_saved_job(target)

    assert BackupProfileStore(tmp_path / "other").load(target) == profile
    assert "Exported saved-job" in app.status


def test_removal_deletes_only_local_profile(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    source = tmp_path / "source"
    source.mkdir()
    app, store = _job_library_app(tmp_path, _saved_profile(source))

    class ForbiddenDrime:
        def __init__(self, _token):
            raise AssertionError("local profile removal must not contact Drime")

    monkeypatch.setattr(tui_app, "DrimeService", ForbiddenDrime)
    profile_path = app.saved_jobs[0].path

    app._remove_selected_saved_job()

    assert not profile_path.exists()
    assert store.list() == []
    assert "remote data was not changed" in app.status


def test_revalidate_checks_source_and_remote_binding_without_mutation(
    tmp_path, monkeypatch
):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.providers.drime import RemoteFolderRef, WorkspaceRef

    source = tmp_path / "source"
    source.mkdir()
    app, _store = _job_library_app(tmp_path, _saved_profile(source))
    calls = []

    class FakeDrime:
        async def list_workspaces(self):
            calls.append("workspaces")
            return [WorkspaceRef(123, "notebook")]

        async def resolve_folder(self, workspace_id, path):
            calls.append((workspace_id, path))
            return RemoteFolderRef(7, "my_pc", path, workspace_id)

    class FakeCredentials:
        def resolve(self, reference):
            calls.append(reference)
            return "resolved-token"

    monkeypatch.setattr(tui_app, "DrimeService", lambda token: FakeDrime())
    app.credential_resolver = FakeCredentials()

    asyncio.run(app._revalidate_selected_saved_job())

    assert calls == ["env:DRIME_TOKEN", "workspaces", (123, "backup/my_pc")]
    assert "Revalidated saved-job" in app.status
