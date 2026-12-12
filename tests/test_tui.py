import asyncio
from pathlib import Path
from types import SimpleNamespace

from cloudhopper.config import load_config
from cloudhopper.jobs import BackupProfileStore
from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalEndpoint,
    LocalSource,
    RcloneEndpoint,
    RcloneSpec,
)
from cloudhopper.models import Location
from cloudhopper.remotes import RemoteAccount, RemoteAccountStore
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


def test_settings_screen_shows_machine_settings_without_pane_locations(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.mode = "settings"

    text = "".join(fragment[1] for fragment in app._render())

    assert "CloudHopper Settings" in text
    assert "Config directory:" in text
    assert "rclone executable" in text
    assert "rclone config" in text
    assert "VaultConfig directory" in text
    assert "Default provisioning" in text
    assert f"\n  {app.left.location.display}\n" not in text
    assert f"\n  {app.right.location.display}\n" not in text


def test_settings_save_persists_config_relative_paths_without_pane_state(tmp_path):
    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))

    app.settings_input_field = "rclone-executable"
    app.settings_input = "/custom/bin/rclone"
    app._submit_settings_input()
    app.settings_input_field = "rclone-config"
    app.settings_input = "managed/rclone.conf"
    app._submit_settings_input()
    app.settings_input_field = "vaultconfig-dir"
    app.settings_input = "vault"
    app._submit_settings_input()
    app.settings_index = 3
    app._start_settings_edit()
    app._save_settings()

    loaded = load_config(path=config_file)
    content = config_file.read_text(encoding="utf-8")
    assert loaded.rclone.executable == "/custom/bin/rclone"
    assert loaded.rclone.config_path == config_file.parent / "managed/rclone.conf"
    assert loaded.paths.vaultconfig_dir == config_file.parent / "vault"
    assert loaded.rclone.provision == "managed-config"
    assert "left =" not in content
    assert "right =" not in content
    assert "Settings saved" in app.status


def test_settings_rclone_check_uses_read_only_version_command(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    calls = []

    class FakeRunner:
        def __init__(self, executable, config_path):
            calls.append(("init", executable, config_path))

        async def run(self, *args, timeout=None):
            calls.append(("run", args, timeout))
            return SimpleNamespace(returncode=0, stdout="rclone v1.2.3\n", stderr="")

    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "RcloneRunner", FakeRunner)

    asyncio.run(app._test_rclone_settings())

    assert calls[-1] == ("run", ("--version",), 10)
    assert "rclone test passed: rclone v1.2.3" == app.status


def test_remote_account_creation_masks_token_and_saves_only_reference(
    tmp_path, monkeypatch
):
    import cloudhopper.tui.app as tui_app

    token = "very-secret-drime-token"
    calls = []
    tasks = []

    class FakeCredentialStore:
        def __init__(self, vaultconfig_dir):
            pass

        async def test_drime_token(self, value):
            calls.append(("test", value))
            return 3

        def create_drime_vaultconfig(self, account_id, value, **kwargs):
            calls.append(("save", account_id, value, kwargs))
            return f"vaultconfig:cloudhopper-{account_id}:token"

    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "CredentialStore", FakeCredentialStore)
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    app._open_remote_accounts()
    app._start_remote_account_add()
    app.account_input = "Drime Personal"
    app._submit_remote_account_input()
    app._select_account_storage("obfuscated")
    app.account_input = token
    screen = "".join(fragment[1] for fragment in app._render())
    assert "********" in screen
    assert token not in screen
    app._submit_remote_account_input()
    assert "Testing account..." in "".join(fragment[1] for fragment in app._render())
    asyncio.run(tasks.pop())

    saved = RemoteAccountStore(config_file.parent / "remotes.toml").list()
    registry = (config_file.parent / "remotes.toml").read_text(encoding="utf-8")
    assert [account.id for account in saved] == ["drime-personal"]
    assert saved[0].credential_ref == "vaultconfig:cloudhopper-drime-personal:token"
    assert calls[0] == ("test", token)
    assert calls[1][0:3] == ("save", "drime-personal", token)
    assert token not in registry
    assert token not in app.status
    assert token not in "".join(fragment[1] for fragment in app._render())
    assert "Authentication OK. 3 workspaces available" in app.status


def test_encrypted_account_creation_masks_token_and_passphrases(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    token = "encrypted-flow-token"
    passphrase = "private-vault-passphrase"
    saved_credentials = []
    tasks = []

    class FakeCredentialStore:
        def __init__(self, vaultconfig_dir):
            pass

        async def test_drime_token(self, value):
            return 1

        def create_drime_vaultconfig(self, account_id, value, **kwargs):
            saved_credentials.append((value, kwargs))
            return f"vaultconfig:cloudhopper-{account_id}:token"

    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "CredentialStore", FakeCredentialStore)
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    app._open_remote_accounts()
    app._start_remote_account_add()
    app.account_input = "Drime Work"
    app._submit_remote_account_input()
    app._select_account_storage("encrypted")
    app.account_input = token
    app._submit_remote_account_input()
    assert app.account_stage == "passphrase"
    app.account_input = passphrase
    assert passphrase not in "".join(fragment[1] for fragment in app._render())
    app._submit_remote_account_input()
    app.account_input = passphrase
    assert passphrase not in "".join(fragment[1] for fragment in app._render())
    app._submit_remote_account_input()
    asyncio.run(tasks.pop())

    assert saved_credentials == [
        (
            token,
            {
                "password": passphrase,
                "password_confirmation": passphrase,
            },
        )
    ]
    saved = RemoteAccountStore(config_file.parent / "remotes.toml").list()
    assert saved[0].credential_ref == "vaultconfig:cloudhopper-drime-work:token"
    assert token not in (config_file.parent / "remotes.toml").read_text()
    assert passphrase not in (config_file.parent / "remotes.toml").read_text()


def test_environment_account_creation_stores_name_reference_only(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    token = "environment-token-secret"
    monkeypatch.setenv("CLOUDHOPPER_TEST_DRIME_TOKEN", token)
    calls = []
    tasks = []

    class FakeCredentialStore:
        def __init__(self, vaultconfig_dir):
            pass

        def create_environment_reference(self, name):
            calls.append(("reference", name))
            return f"env:{name}"

        async def test_drime_token(self, value):
            calls.append(("test", value))
            return 2

    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "CredentialStore", FakeCredentialStore)
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    app._open_remote_accounts()
    app._start_remote_account_add()
    app.account_input = "Drime Environment"
    app._submit_remote_account_input()
    app._select_account_storage("environment")
    app.account_input = "CLOUDHOPPER_TEST_DRIME_TOKEN"
    app._submit_remote_account_input()
    asyncio.run(tasks.pop())

    saved = RemoteAccountStore(config_file.parent / "remotes.toml").list()
    registry = (config_file.parent / "remotes.toml").read_text(encoding="utf-8")
    assert calls == [
        ("reference", "CLOUDHOPPER_TEST_DRIME_TOKEN"),
        ("test", token),
    ]
    assert saved[0].credential_ref == "env:CLOUDHOPPER_TEST_DRIME_TOKEN"
    assert token not in registry
    assert token not in app.status


def test_remote_account_manager_edits_and_removes_only_account_record(
    tmp_path, monkeypatch
):
    config_file = tmp_path / "config" / "config.toml"
    config = load_config(path=config_file, data_dir=tmp_path / "data")
    store = RemoteAccountStore(config.paths.remotes_file)
    store.save(
        RemoteAccount(
            id="drime-work",
            label="Drime Work",
            provider="drime",
            credential_ref="env:DRIME_WORK_TOKEN",
        )
    )
    monkeypatch.setenv("DRIME_WORK_TOKEN", "unrendered-secret")
    app = CloudHopperTUI(config)

    app._open_remote_accounts()
    screen = "".join(fragment[1] for fragment in app._render())
    assert "credential available" in screen
    assert "unrendered-secret" not in screen
    app._start_remote_account_edit()
    app.account_input = "Work account"
    app._submit_remote_account_input()
    assert store.list()[0].label == "Work account"
    app._delete_selected_remote_account()

    assert store.list() == []
    assert "Stored credentials were not deleted" in app.status


def test_endpoint_picker_sets_local_and_raw_rclone_on_either_pane(
    tmp_path, monkeypatch
):
    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    tasks = []
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    class FakeBrowser:
        async def list_entries(self, location, *, extra_env=None):
            return []

    app.browser = FakeBrowser()

    app._start_endpoint_selection()
    app._endpoint_enter_selected()
    app.endpoint_input = str(tmp_path)
    app._submit_endpoint_input()
    assert app.left.location.path == str(tmp_path)
    asyncio.run(tasks.pop())
    assert app.left.endpoint.path == tmp_path

    async def list_remotes():
        return ["s3-backup"]

    monkeypatch.setattr(app.rclone, "list_remotes", list_remotes)
    app.active_index = 1
    app._start_endpoint_selection()
    app.endpoint_index = 1
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    app._endpoint_enter_selected()
    app.endpoint_input = "archive/notebook"
    app._submit_endpoint_input()
    asyncio.run(tasks.pop())

    assert app.right.location.display == "s3-backup:archive/notebook"
    assert app.right.endpoint.remote == "s3-backup"
    assert app.right.endpoint.path == "archive/notebook"


def test_endpoint_picker_browses_and_assigns_drime_workspace_and_folder(
    tmp_path, monkeypatch
):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.providers.drime import RemoteFolderRef, WorkspaceRef

    token = "drime-endpoint-secret"
    config_file = tmp_path / "config" / "config.toml"
    config = load_config(path=config_file, data_dir=tmp_path / "data")
    RemoteAccountStore(config.paths.remotes_file).save(
        RemoteAccount(
            id="drime-work",
            label="Drime Work",
            provider="drime",
            credential_ref="env:DRIME_ENDPOINT_TOKEN",
        )
    )
    app = CloudHopperTUI(config)
    tasks = []
    provision_calls = []
    browser_calls = []
    app.active_index = 1
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    class FakeResolver:
        def resolve(self, reference, *, vault_password=None):
            return token

    class FakeDrime:
        async def list_workspaces(self):
            return [WorkspaceRef(81, "Work")]

        async def list_folders(self, workspace_id, parent_id, *, parent_path=""):
            if parent_id is None:
                return [RemoteFolderRef(22, "backup", "backup", workspace_id)]
            return []

    class FakeBrowser:
        async def list_entries(self, location, *, extra_env=None):
            browser_calls.append((location, extra_env))
            return []

    class FakeProvisioned:
        def __init__(self):
            self.name = "cloudhopper_drime_account"
            self.extra_env = {
                "RCLONE_CONFIG_CLOUDHOPPER_DRIME_ACCOUNT_ACCESS_TOKEN": token
            }
            self.warning = None

    class FakeProvisioner:
        def __init__(self, runner):
            pass

        async def provision(self, profile, secret):
            provision_calls.append((profile, secret))
            return FakeProvisioned()

    app.credential_resolver = FakeResolver()
    app.drime_service_factory = lambda secret: FakeDrime()
    app.browser = FakeBrowser()
    monkeypatch.setattr(tui_app, "RcloneRemoteProvisioner", FakeProvisioner)

    app._start_endpoint_selection()
    app.endpoint_index = 2
    app._endpoint_enter_selected()
    assert app.endpoint_stage == "account-list"
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    assert app.endpoint_stage == "workspace-list"
    app.endpoint_index = 0
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    assert app.endpoint_stage == "folder-list"
    app.endpoint_index = 0
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    assert app.endpoint_builder.current_folder_path == "backup"

    asyncio.run(app._finish_drime_endpoint())

    endpoint = app.right.endpoint
    assert endpoint.account_id == "drime-work"
    assert endpoint.workspace_id == 81
    assert endpoint.workspace_name == "Work"
    assert endpoint.path == "backup"
    assert app.right.location.display == "cloudhopper_drime_account:backup"
    assert (
        app.right.rclone_env["RCLONE_CONFIG_CLOUDHOPPER_DRIME_ACCOUNT_ACCESS_TOKEN"]
        == token
    )
    assert provision_calls[0][0].profile_id == "drime-work"
    assert provision_calls[0][0].destination.workspace_id == 81
    assert provision_calls[0][1] == token
    assert browser_calls[0][1] == app.right.rclone_env
    assert token not in app.status
    assert token not in "".join(fragment[1] for fragment in app._render())


def test_job_builder_visual_exclusions_and_saves_portable_profile(tmp_path):
    source = tmp_path / "source"
    (source / "cache").mkdir(parents=True)
    (source / "cache" / "ignored.tmp").write_text("temporary")
    app = CloudHopperTUI(load_config(path=tmp_path / "config" / "config.toml"))
    app.left.location = Location.local(source)
    app.left.endpoint = LocalEndpoint(source)
    app.right.location = Location.remote_path("archive", "backups/project")
    app.right.endpoint = RcloneEndpoint("archive", "backups/project")

    app._start_job_builder()
    app.job_builder_input = "project-backup"
    app._submit_job_builder_input()
    app._job_builder_enter_selected()
    app._job_builder_enter_selected()
    assert app.job_builder.stage.value == "EXCLUSIONS"

    app.mode = "exclusions"
    app.exclusion_loading = True
    app._exclusion_return_mode = "job-builder"
    asyncio.run(app._load_job_builder_exclusions(source))
    assert app.exclusion_editor is not None
    assert app.exclusion_editor.root == source
    assert app.exclusion_editor.add_rule("/cache/")
    app._finish_job_builder_exclusions()
    app._job_builder_enter_selected()
    app._job_builder_continue()
    app._save_job_builder()

    saved_path = tmp_path / "config" / "jobs" / "project-backup.toml"
    profile = app.job_store.load(saved_path)
    assert profile.name == "project-backup"
    assert profile.filters.exclude == ("/cache/",)
    assert profile.left == LocalEndpoint(source)
    assert profile.right == RcloneEndpoint("archive", "backups/project")
    assert profile.operation.create_destination
    assert "secret" not in saved_path.read_text()


def test_job_builder_remote_source_supports_manual_exclusion_rules(tmp_path):
    app = CloudHopperTUI(load_config(path=tmp_path / "config" / "config.toml"))
    app.left.endpoint = LocalEndpoint(tmp_path / "destination")
    app.left.location = Location.local(tmp_path / "destination")
    app.right.endpoint = RcloneEndpoint("archive", "source")
    app.right.location = Location.remote_path("archive", "source")

    app._start_job_builder()
    app.job_builder_input = "remote-copy"
    app._submit_job_builder_input()
    app._job_builder_enter_selected()
    app.job_builder_index = 1
    app._job_builder_enter_selected()
    assert app.job_builder.source_endpoint == app.right.endpoint
    app.job_builder_input_field = "exclude"
    app.job_builder_input = "*.cache"
    app._submit_job_builder_input()

    assert app.job_builder.exclude_rules == ["*.cache"]
    app._job_builder_continue()
    assert app.job_builder.stage.value == "OPTIONS"
