from pathlib import Path
from types import SimpleNamespace

from cloudhopper import doctor
from cloudhopper.executor import BackupResult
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
from cloudhopper.planner import BackupPlan, PlannedDeletion


def _profile(source: Path) -> BackupProfile:
    return BackupProfile(
        schema_version=1,
        profile_id="cli-profile",
        name="cli-backup",
        source=LocalSource(source),
        destination=DrimeDestination(
            "env:DRIME_TOKEN", 123, "notebook", "backup/my_pc"
        ),
        filters=FilterSpec(),
        comparison=ComparisonSpec(),
    )


def _plan(
    profile: BackupProfile,
    *,
    create_segments=(),
    deletion_candidates=(),
) -> BackupPlan:
    return BackupPlan(
        profile=profile,
        files=(),
        source_files=0,
        source_bytes=0,
        included_files=0,
        included_bytes=0,
        excluded_files=0,
        excluded_bytes=0,
        scan_warnings=(),
        destination_create_segments=tuple(create_segments),
        conflicts=(),
        issues=(),
        sync=bool(deletion_candidates),
        deletion_candidates=tuple(deletion_candidates),
    )


def _save_profile(tmp_path: Path) -> tuple[Path, BackupProfile]:
    source = tmp_path / "source"
    source.mkdir()
    profile = _profile(source)
    path = BackupProfileStore(tmp_path / "jobs").save(profile)
    return path, profile


def test_job_validate_reports_profile_status(tmp_path, capsys):
    from cloudhopper.cli import main

    path, profile = _save_profile(tmp_path)

    result = main(["job", "validate", str(path)])

    output = capsys.readouterr().out
    assert result == 0
    assert f"Valid job profile: {profile.name}" in output
    assert f"Source: {profile.source.path}" in output


def test_account_cli_add_list_and_confirm_remove(tmp_path, capsys):
    from cloudhopper.cli import main
    from cloudhopper.config import load_config
    from cloudhopper.remotes import RemoteAccountStore

    prefix = ["--config", str(tmp_path / "config" / "config.toml")]
    add_args = [
        *prefix,
        "account",
        "add",
        "drime-work",
        "Drime Work",
        "--credential-ref",
        "env:DRIME_TOKEN",
        "--provision",
        "ephemeral",
    ]

    assert main(add_args) == 0
    config = load_config(prefix[1])
    store = RemoteAccountStore(config.paths.remotes_file)
    assert store.get("drime-work").credential_ref == "env:DRIME_TOKEN"

    assert main([*prefix, "account", "list"]) == 0
    assert "Drime Work" in capsys.readouterr().out
    assert main([*prefix, "account", "remove", "drime-work"]) == 2
    assert store.get("drime-work") is not None
    assert main([*prefix, "account", "remove", "drime-work", "--yes"]) == 0
    removed = capsys.readouterr().out
    assert "CloudHopper account record" in removed
    assert "credential storage was not changed" in removed
    assert store.get("drime-work") is None


def test_account_cli_test_resolves_credentials_without_displaying_them(
    tmp_path, monkeypatch, capsys
):
    from cloudhopper import cli
    from cloudhopper.config import load_config
    from cloudhopper.remotes import RemoteAccount, RemoteAccountStore

    config_path = tmp_path / "config" / "config.toml"
    config = load_config(config_path)
    RemoteAccountStore(config.paths.remotes_file).save(
        RemoteAccount(
            id="drime-work",
            label="Drime Work",
            provider="drime",
            credential_ref="env:DRIME_TOKEN",
        )
    )
    token = "resolved-secret-token"

    class FakeResolver:
        def __init__(self, _vaultconfig_dir):
            pass

        def resolve(self, reference):
            assert reference == "env:DRIME_TOKEN"
            return token

    class FakeDrime:
        async def list_workspaces(self):
            return [SimpleNamespace(id=123, name="workspace")]

    monkeypatch.setattr(cli, "CredentialResolver", FakeResolver)
    monkeypatch.setattr(cli, "DrimeService", lambda received_token: FakeDrime())

    result = cli.main(["--config", str(config_path), "account", "test", "drime-work"])

    output = capsys.readouterr().out
    assert result == 0
    assert "Drime account is reachable" in output
    assert "123: workspace" in output
    assert token not in output


def test_remote_alias_names_account_replacement(tmp_path, capsys):
    from cloudhopper.cli import main

    result = main(["--config", str(tmp_path / "config.toml"), "remote", "list"])
    captured = capsys.readouterr()

    assert result == 0
    assert (
        "warning: 'cloudhopper remote' is deprecated; use 'cloudhopper account'."
        in captured.err
    )


def test_rclone_remote_list_and_deprecated_remotes_alias(tmp_path, monkeypatch, capsys):
    from cloudhopper import cli

    class FakeRclone:
        async def list_remotes(self):
            return ["cloud-storage"]

    monkeypatch.setattr(cli, "RcloneRunner", lambda *_args: FakeRclone())
    prefix = ["--config", str(tmp_path / "config.toml")]

    assert cli.main([*prefix, "rclone", "remote", "list"]) == 0
    canonical = capsys.readouterr()
    assert "cloud-storage:" in canonical.out
    assert "warning:" not in canonical.err

    assert cli.main([*prefix, "remotes"]) == 0
    deprecated = capsys.readouterr()
    assert "cloud-storage:" in deprecated.out
    assert (
        "warning: 'cloudhopper remotes' is deprecated; "
        "use 'cloudhopper rclone remote list'."
    ) in deprecated.err


def test_config_example_only_prints_replacement_guidance(capsys):
    from cloudhopper.cli import main

    assert main(["config-example"]) == 0
    captured = capsys.readouterr()

    assert captured.out == ""
    assert (
        "warning: 'cloudhopper config-example' is deprecated; "
        "use 'cloudhopper config init' and 'cloudhopper config show'."
    ) in captured.err


def test_job_cli_import_export_list_and_validate_v2(tmp_path, capsys):
    from cloudhopper.cli import main
    from cloudhopper.jobs import JobStore

    source = tmp_path / "source"
    source.mkdir()
    profile = JobProfile(
        schema_version=2,
        profile_id="portable-job",
        name="portable job",
        left=LocalEndpoint(source),
        right=DrimeEndpoint("drime-work", 123, "workspace", "backup"),
        operation=OperationSpec(direction="left-to-right"),
    )
    external = JobStore(tmp_path / "external").save(profile)
    config_path = tmp_path / "config" / "config.toml"
    prefix = ["--config", str(config_path)]

    assert main([*prefix, "job", "import", str(external)]) == 0
    job_path = config_path.parent / "jobs" / "portable-job.toml"
    assert job_path.is_file()
    assert main([*prefix, "job", "list"]) == 0
    assert "portable job" in capsys.readouterr().out
    assert main([*prefix, "job", "validate", "portable-job"]) == 0
    assert "Operation: copy left-to-right" in capsys.readouterr().out

    exported = tmp_path / "exported.toml"
    assert main([*prefix, "job", "export", "portable job", str(exported)]) == 0
    assert JobStore(tmp_path / "verify").load(exported) == profile


def test_job_show_resolves_exact_name_without_displaying_credential(tmp_path, capsys):
    from dataclasses import replace

    from cloudhopper.cli import main
    from cloudhopper.jobs.models import RcloneSpec

    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "config" / "config.toml"
    jobs_dir = config_path.parent / "jobs"
    legacy = replace(
        _profile(source),
        filters=FilterSpec(("/.git/", "*.tmp")),
        comparison=ComparisonSpec(preserve_mtime=False),
        rclone=RcloneSpec(transfers=4, checkers=8),
    )
    BackupProfileStore(jobs_dir).save(legacy, jobs_dir / "saved-v1-profile.toml")

    result = main(["--config", str(config_path), "job", "show", "cli-backup"])
    captured = capsys.readouterr()

    assert result == 0
    assert "Job: cli-backup" in captured.out
    assert "Profile ID: cli-profile" in captured.out
    assert "Schema version: 2" in captured.out
    assert "Source: " in captured.out
    assert "Destination: Unbound Drime workspace" in captured.out
    assert "Operation: copy left-to-right" in captured.out
    assert "Exclusions: 2" in captured.out
    assert "Comparison: sha256" in captured.out
    assert "Post-transfer exact SHA-256 verification: required" in captured.out
    assert "preserve mtime: no" in captured.out
    assert "rclone tuning: transfers=4, checkers=8" in captured.out
    assert "Needs rebind: yes" in captured.out
    assert "env:DRIME_TOKEN" not in captured.out
    assert "credential" not in captured.out.lower()


def test_job_plan_rejects_unsupported_endpoint_pair(tmp_path, capsys):
    from cloudhopper.cli import main
    from cloudhopper.config import load_config
    from cloudhopper.jobs import JobStore
    from cloudhopper.jobs.models import RcloneEndpoint

    config_path = tmp_path / "config" / "config.toml"
    config = load_config(config_path)
    profile = JobProfile(
        schema_version=2,
        profile_id="unsupported-job",
        name="unsupported job",
        left=RcloneEndpoint("archive", "source"),
        right=LocalEndpoint(tmp_path / "destination"),
        operation=OperationSpec("copy", "left-to-right"),
    )
    JobStore(config.paths.jobs_dir).save(profile)

    result = main(["--config", str(config_path), "job", "plan", "unsupported job"])
    captured = capsys.readouterr()

    assert result == 2
    assert (
        "job planning currently requires a local source and bound Drime destination"
        in " ".join(captured.err.split())
    )


def test_job_run_requires_explicit_destination_creation_confirmation(
    tmp_path, monkeypatch
):
    from cloudhopper import cli
    from cloudhopper.cli import main
    from cloudhopper.jobs import JobStore

    source = tmp_path / "source"
    source.mkdir()
    profile = JobProfile(
        schema_version=2,
        profile_id="create-destination-job",
        name="create destination job",
        left=LocalEndpoint(source),
        right=DrimeEndpoint("drime-work", 123, "workspace", "backup/new"),
        operation=OperationSpec("copy", "left-to-right"),
    )
    job_path = JobStore(tmp_path / "jobs").save(profile)
    planned = _plan(_profile(source), create_segments=("backup/new",))
    executor_calls = []

    async def prepare_job_plan(_path, _config):
        return (
            planned,
            object(),
            object(),
            "resolved-token",
            object(),
            SimpleNamespace(id="drime-work", provision=None),
        )

    class FakeExecutor:
        def __init__(self, *_args, **_kwargs):
            pass

        async def execute(self, _plan, **kwargs):
            executor_calls.append(kwargs)
            return BackupResult("completed", ())

    monkeypatch.setattr(cli, "_prepare_job_plan", prepare_job_plan)
    monkeypatch.setattr(cli, "BackupExecutor", FakeExecutor)
    monkeypatch.setattr(cli, "RcloneRunner", lambda *_args: object())
    prefix = ["--config", str(tmp_path / "config.toml")]

    assert main([*prefix, "job", "run", str(job_path)]) == 2
    assert executor_calls == []
    assert (
        main(
            [
                *prefix,
                "job",
                "run",
                str(job_path),
                "--create-destination",
            ]
        )
        == 0
    )
    assert executor_calls[0]["create_destination"] is True


def test_job_plan_and_run_resolve_name_locator_with_deletion_confirmation(
    tmp_path, monkeypatch
):
    from cloudhopper import cli
    from cloudhopper.config import load_config
    from cloudhopper.jobs import JobStore
    from cloudhopper.remotes import RemoteAccount, RemoteAccountStore

    source = tmp_path / "source"
    source.mkdir()
    config_path = tmp_path / "config" / "config.toml"
    config = load_config(config_path)
    accounts = RemoteAccountStore(config.paths.remotes_file)
    accounts.save(
        RemoteAccount(
            id="drime-work",
            label="Drime Work",
            provider="drime",
            credential_ref="env:DRIME_TOKEN",
        )
    )
    profile = JobProfile(
        schema_version=2,
        profile_id="sync-job-id",
        name="Sync job by name",
        left=LocalEndpoint(source),
        right=DrimeEndpoint("drime-work", 123, "workspace", "backup"),
        operation=OperationSpec("sync", "left-to-right"),
    )
    JobStore(config.paths.jobs_dir).save(
        profile, config.paths.jobs_dir / "different-filename.toml"
    )
    planned = SimpleNamespace(
        can_run=True, destination_create_segments=(), deletion_candidates=("old.txt",)
    )
    planner_calls = []
    executor_calls = []

    class FakeResolver:
        def __init__(self, _vaultconfig_dir):
            pass

        def resolve(self, _reference):
            return "resolved-token"

    class FakePlanner:
        def __init__(self, _drime):
            pass

        async def plan(self, received_profile, *, provision):
            planner_calls.append((received_profile, provision))
            return planned

    class FakeExecutor:
        def __init__(self, *_args, **_kwargs):
            pass

        async def execute(self, _plan, **kwargs):
            executor_calls.append(kwargs)
            return BackupResult("completed", ())

    monkeypatch.setattr(cli, "CredentialResolver", FakeResolver)
    monkeypatch.setattr(cli, "DrimeService", lambda _token: object())
    monkeypatch.setattr(cli, "BackupPlanner", FakePlanner)
    monkeypatch.setattr(cli, "BackupExecutor", FakeExecutor)
    monkeypatch.setattr(cli, "RcloneRunner", lambda *_args: object())
    monkeypatch.setattr(cli, "_print_backup_plan", lambda *_args: None)
    prefix = ["--config", str(config_path)]

    assert cli.main([*prefix, "job", "plan", "Sync job by name"]) == 0
    assert planner_calls[0][0] == profile
    assert cli.main([*prefix, "job", "run", "Sync job by name"]) == 2
    assert executor_calls == []
    assert (
        cli.main([*prefix, "job", "run", "Sync job by name", "--confirm-deletions"])
        == 0
    )
    assert executor_calls[0]["confirm_deletions"] is True


def test_job_sync_run_requires_explicit_deletion_confirmation(tmp_path, monkeypatch):
    from cloudhopper import cli
    from cloudhopper.cli import main

    path, profile = _save_profile(tmp_path)
    planned = _plan(
        profile,
        deletion_candidates=(PlannedDeletion("old.txt", 41, 5),),
    )
    calls = []

    async def prepare_job_plan(_path, _config):
        return (
            planned,
            object(),
            object(),
            "resolved-token",
            object(),
            SimpleNamespace(id="drime-work"),
        )

    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, received_plan, **kwargs):
            calls.append((received_plan, kwargs))
            return BackupResult("completed", ())

    monkeypatch.setattr(cli, "_prepare_job_plan", prepare_job_plan)
    monkeypatch.setattr(cli, "BackupExecutor", FakeExecutor)
    monkeypatch.setattr(cli, "RcloneRunner", lambda *args: object())
    prefix = ["--config", str(tmp_path / "config.toml")]

    assert main([*prefix, "job", "run", str(path)]) == 2
    assert calls == []
    assert main([*prefix, "job", "run", str(path), "--confirm-deletions"]) == 0
    assert calls[0][1]["confirm_deletions"] is True


def test_backup_plan_is_read_only(tmp_path, monkeypatch, capsys):
    from cloudhopper import cli
    from cloudhopper.providers.drime import RemoteInventory

    path, _profile_data = _save_profile(tmp_path)
    calls = []

    class FakeDrime:
        async def resolve_folder(self, workspace_id, remote_path):
            calls.append(("resolve", workspace_id, remote_path))

        async def list_inventory_recursive(self, workspace_id, folder_id):
            calls.append(("inventory", workspace_id, folder_id))
            return RemoteInventory(files=(), folders=())

    class FakeCredentials:
        def __init__(self, _vault_dir):
            pass

        def resolve(self, reference):
            calls.append(("credential", reference))
            return "resolved-token"

    monkeypatch.setattr(cli, "CredentialResolver", FakeCredentials)
    monkeypatch.setattr(cli, "DrimeService", lambda token: FakeDrime())

    result = cli.main(
        ["--config", str(tmp_path / "config.toml"), "backup", "plan", str(path)]
    )

    captured = capsys.readouterr()
    output = captured.out
    assert (
        "warning: 'cloudhopper backup' is deprecated; use 'cloudhopper job' "
        "for portable schema-v2 jobs; backup remains available for "
        "schema-v1 compatibility."
    ) in captured.err
    assert result == 0
    assert "Will create: backup, backup/my_pc" in output
    assert "delete: 0 files" in output
    assert calls == [("credential", "env:DRIME_TOKEN"), ("resolve", 123, "backup")]


def test_backup_run_requires_destination_confirmation_and_uses_shared_services(
    tmp_path, monkeypatch
):
    from cloudhopper import cli

    path, profile = _save_profile(tmp_path)
    planned = _plan(profile, create_segments=("backup", "backup/my_pc"))
    planner_calls = []
    executor_calls = []

    class FakeCredentials:
        def __init__(self, _vault_dir):
            pass

        def resolve(self, _reference):
            return "resolved-token"

    class FakePlanner:
        def __init__(self, drime):
            self.drime = drime

        async def plan(self, received_profile):
            planner_calls.append((self.drime, received_profile))
            return planned

    class FakeExecutor:
        def __init__(self, drime, rclone, *, credential_resolver, remote_store=None):
            executor_calls.append(("init", drime, rclone, credential_resolver))

        async def execute(self, received_plan, **kwargs):
            executor_calls.append(("execute", received_plan, kwargs))
            return BackupResult("completed", ())

    monkeypatch.setattr(cli, "CredentialResolver", FakeCredentials)
    monkeypatch.setattr(cli, "DrimeService", lambda _token: object())
    monkeypatch.setattr(cli, "BackupPlanner", FakePlanner)
    monkeypatch.setattr(cli, "BackupExecutor", FakeExecutor)
    monkeypatch.setattr(cli, "RcloneRunner", lambda *args: "rclone")
    prefix = ["--config", str(tmp_path / "config.toml")]

    blocked = cli.main([*prefix, "backup", "run", str(path)])
    assert blocked == 2
    assert executor_calls == []

    result = cli.main([*prefix, "backup", "run", str(path), "--create-destination"])

    assert result == 0
    assert len(planner_calls) == 2
    assert executor_calls[1][0] == "execute"
    assert executor_calls[1][1] is planned
    assert executor_calls[1][2]["create_destination"] is True
    assert executor_calls[1][2]["resolved_token"] == "resolved-token"


def test_config_cli_path_init_show_and_validate(tmp_path, capsys):
    from cloudhopper.cli import main

    config_file = tmp_path / "settings" / "config.toml"
    prefix = ["--config", str(config_file)]

    assert main([*prefix, "config", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(config_file)
    assert not config_file.exists()

    assert main([*prefix, "config", "init"]) == 0
    assert config_file.is_file()
    assert (config_file.parent / "jobs").is_dir()
    assert (config_file.parent / "remotes.toml").is_file()
    assert "initialized" in capsys.readouterr().out

    assert main([*prefix, "config", "show"]) == 0
    shown = capsys.readouterr().out
    assert "rclone executable: rclone" in shown
    assert "VaultConfig directory:" in shown
    assert "Confirm before run: True" in shown
    assert "Confirm destructive sync: True" in shown
    assert "Show hidden files: True" in shown
    assert "left" not in shown
    assert "right" not in shown

    assert main([*prefix, "config", "validate"]) == 0
    assert "Configuration is valid" in capsys.readouterr().out


def test_config_validate_reports_invalid_schema(tmp_path, capsys):
    from cloudhopper.cli import main

    config_file = tmp_path / "config.toml"
    config_file.write_text("schema_version = 99\n", encoding="utf-8")

    result = main(["--config", str(config_file), "config", "validate"])

    assert result == 2
    assert "unsupported CloudHopper config schema version" in capsys.readouterr().err


def test_doctor_reports_missing_pydrime_integrity_api(monkeypatch):
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda _name: None)

    check = doctor._pydrime_integrity_api_check()

    assert check.name == "PyDrime integrity API"
    assert not check.ok
    assert "not installed" in check.detail


def test_doctor_reports_old_pydrime_integrity_api(monkeypatch):
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(
        doctor.importlib,
        "import_module",
        lambda _name: SimpleNamespace(IntegrityService=object),
    )

    check = doctor._pydrime_integrity_api_check()

    assert not check.ok
    assert "too old" in check.detail
    assert "IntegrityStatus" in check.detail


def test_doctor_reports_available_pydrime_integrity_api(monkeypatch):
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(
        doctor.importlib,
        "import_module",
        lambda _name: SimpleNamespace(
            IntegrityService=object,
            IntegrityStatus=object,
            IntegrityVerification=object,
        ),
    )

    check = doctor._pydrime_integrity_api_check()

    assert check.ok
    assert check.detail == "available"
