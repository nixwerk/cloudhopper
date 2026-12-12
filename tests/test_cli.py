from pathlib import Path

from cloudhopper.executor import BackupResult
from cloudhopper.jobs import BackupProfileStore
from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    FilterSpec,
    LocalSource,
)
from cloudhopper.planner import BackupPlan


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


def _plan(profile: BackupProfile, *, create_segments=()) -> BackupPlan:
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
    assert f"Valid backup profile: {profile.name}" in output
    assert f"Source: {profile.source.path}" in output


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

    output = capsys.readouterr().out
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
        def __init__(self, drime, rclone, *, credential_resolver):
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
