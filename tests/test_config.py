import os
from pathlib import Path

from cloudhopper.config import bootstrap_config, load_config, save_config


def test_load_machine_scoped_v2_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        (
            "[app]\n"
            'left = "/tmp/legacy-left"\n'
            'right = "/tmp/legacy-right"\n'
            "[rclone]\n"
            'executable = "my-rclone"\n'
        ),
        encoding="utf-8",
    )
    config = load_config(path, tmp_path / "data")

    assert config.schema_version == 2
    assert config.paths.config_dir == tmp_path
    assert config.paths.data_dir == tmp_path / "data"
    assert config.paths.jobs_dir == tmp_path / "jobs"
    assert config.paths.remotes_file == tmp_path / "remotes.toml"
    assert config.paths.vaultconfig_dir == tmp_path / "vaultconfig"
    assert config.rclone.executable == "my-rclone"
    assert config.rclone.provision == "ephemeral"
    assert config.ui.confirm_before_run is True
    assert not hasattr(config, "left")
    assert not hasattr(config, "right")
    assert config.migration_notice is not None
    assert "session defaults" in config.migration_notice


def test_relative_paths_use_config_directory_and_expand_environment(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CLOUDHOPPER_TEST_PATH", str(tmp_path / "external"))
    path = tmp_path / "config.toml"
    path.write_text(
        (
            "[paths]\n"
            'jobs_dir = "jobs"\n'
            'remotes_file = "$CLOUDHOPPER_TEST_PATH/remotes.toml"\n'
            'vaultconfig_dir = "vaultconfig"\n'
            "[rclone]\n"
            'config_path = "rclone.conf"\n'
        ),
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.paths.jobs_dir == tmp_path / "jobs"
    assert config.paths.remotes_file == tmp_path / "external" / "remotes.toml"
    assert config.paths.vaultconfig_dir == tmp_path / "vaultconfig"
    assert config.rclone.config_path == tmp_path / "rclone.conf"


def test_default_data_directory_comes_from_platformdirs(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "cloudhopper.config.user_data_dir",
        lambda app_name: str(tmp_path / "platform-data"),
    )

    config = load_config(tmp_path / "config.toml")

    assert config.paths.data_dir == tmp_path / "platform-data"


def test_absolute_config_path_overrides_remain_absolute(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        (
            "[paths]\n"
            'jobs_dir = "/var/lib/cloudhopper/jobs"\n'
            "[rclone]\n"
            'config_path = "/etc/cloudhopper/rclone.conf"\n'
        ),
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.paths.jobs_dir == Path("/var/lib/cloudhopper/jobs")
    assert config.rclone.config_path == Path("/etc/cloudhopper/rclone.conf")


def test_bootstrap_creates_private_config_jobs_and_registry(tmp_path):
    config_file = tmp_path / "config" / "config.toml"

    config = bootstrap_config(config_file)

    assert config.config_file == config_file
    assert config.startup_notice == (
        "CloudHopper initialized. Configure an endpoint with E, "
        "or open Accounts with A."
    )
    assert config_file.is_file()
    assert config.paths.jobs_dir.is_dir()
    assert (
        config.paths.remotes_file.read_text(encoding="utf-8") == "schema_version = 1\n"
    )
    config_text = config_file.read_text(encoding="utf-8")
    assert "schema_version = 2" in config_text
    assert "left" not in config_text
    assert "right" not in config_text
    if os.name != "nt":
        assert config_file.stat().st_mode & 0o777 == 0o600
        assert config.paths.remotes_file.stat().st_mode & 0o777 == 0o600
        assert config.paths.jobs_dir.stat().st_mode & 0o777 == 0o700


def test_bootstrap_does_not_overwrite_existing_remote_registry(tmp_path):
    config_file = tmp_path / "config" / "config.toml"
    config_file.parent.mkdir()
    config_file.write_text("schema_version = 2\n", encoding="utf-8")
    registry = config_file.parent / "remotes.toml"
    registry.write_text("schema_version = 1\n", encoding="utf-8")

    bootstrap_config(config_file)

    assert registry.read_text(encoding="utf-8") == "schema_version = 1\n"


def test_save_config_writes_v2_toml_atomically(tmp_path):
    config_file = tmp_path / "config" / "config.toml"
    config = load_config(config_file)

    save_config(config)

    content = config_file.read_text(encoding="utf-8")
    assert content.startswith("schema_version = 2")
    assert 'jobs_dir = "jobs"' in content
    assert 'config_path = "rclone.conf"' in content
    assert "left" not in content
    assert "right" not in content
    if os.name != "nt":
        assert config_file.stat().st_mode & 0o777 == 0o600
