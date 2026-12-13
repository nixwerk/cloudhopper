"""Machine-wide configuration discovery and loading."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from platformdirs import user_config_dir, user_data_dir

from cloudhopper.persistence import (
    atomic_write_text,
    atomic_write_toml,
    ensure_private_directory,
)

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib


APP_NAME = "cloudhopper"
ProvisionMode = Literal["ephemeral", "managed-config"]


@dataclass(frozen=True)
class PathsConfig:
    config_dir: Path
    data_dir: Path
    jobs_dir: Path
    remotes_file: Path
    vaultconfig_dir: Path


@dataclass(frozen=True)
class RcloneConfig:
    executable: str = "rclone"
    config_path: Path | None = None
    provision: ProvisionMode = "ephemeral"


@dataclass(frozen=True)
class UiConfig:
    confirm_before_run: bool = True
    confirm_destructive_sync: bool = True
    show_hidden: bool = True


@dataclass(frozen=True)
class AppConfig:
    config_file: Path
    paths: PathsConfig
    rclone: RcloneConfig
    ui: UiConfig = UiConfig()
    schema_version: int = 2
    migration_notice: str | None = None
    startup_notice: str | None = None

    @property
    def data_dir(self) -> Path:
        return self.paths.data_dir

    @property
    def rclone_executable(self) -> str:
        return self.rclone.executable

    @property
    def rclone_config(self) -> Path | None:
        return self.rclone.config_path

    @property
    def vaultconfig_dir(self) -> Path:
        return self.paths.vaultconfig_dir


def default_config_dir() -> Path:
    return Path(user_config_dir(APP_NAME))


def default_config_file() -> Path:
    return default_config_dir() / "config.toml"


def default_data_dir() -> Path:
    return Path(user_data_dir(APP_NAME))


def _get(data: dict[str, Any], section: str, key: str, default: Any = None) -> Any:
    value = data.get(section, {})
    return value.get(key, default) if isinstance(value, dict) else default


def _validate_config_data(data: dict[str, Any]) -> None:
    version = data.get("schema_version", 1)
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version not in {1, 2}
    ):
        raise ValueError(f"unsupported CloudHopper config schema version: {version!r}")
    for section in ("app", "paths", "rclone", "vaultconfig", "ui"):
        value = data.get(section, {})
        if not isinstance(value, dict):
            raise TypeError(f"{section} must be a TOML table")
    rclone = data.get("rclone", {})
    provision = rclone.get("provision", "ephemeral")
    if not isinstance(provision, str) or provision not in {
        "ephemeral",
        "managed-config",
    }:
        raise ValueError("rclone.provision must be ephemeral or managed-config")
    if "executable" in rclone and (
        not isinstance(rclone["executable"], str) or not rclone["executable"].strip()
    ):
        raise ValueError("rclone.executable must be a non-empty string")
    for section, keys in (
        ("paths", ("data_dir", "jobs_dir", "remotes_file", "vaultconfig_dir")),
        ("rclone", ("config_path",)),
        ("vaultconfig", ("directory",)),
        ("app", ("data_dir",)),
    ):
        values = data.get(section, {})
        for key in keys:
            if key in values and not isinstance(values[key], str):
                raise ValueError(f"{section}.{key} must be a path string")
    ui = data.get("ui", {})
    for key in ("confirm_before_run", "confirm_destructive_sync", "show_hidden"):
        if key in ui and not isinstance(ui[key], bool):
            raise ValueError(f"ui.{key} must be a boolean")


def _resolve_path(value: str | Path, base: Path) -> Path:
    expanded = Path(os.path.expandvars(os.path.expanduser(os.fspath(value))))
    return expanded if expanded.is_absolute() else base / expanded


def load_config(
    path: str | Path | None = None, data_dir: str | Path | None = None
) -> AppConfig:
    config_file = (
        Path(os.path.expandvars(os.fspath(path))).expanduser()
        if path
        else default_config_file()
    ).absolute()
    raw: dict[str, Any] = {}
    if config_file.is_file():
        with config_file.open("rb") as handle:
            raw = tomllib.load(handle)
    _validate_config_data(raw)
    migration_notice = (
        "Legacy configuration loaded. Pane locations are now session defaults."
        if raw and raw.get("schema_version", 1) == 1
        else None
    )

    config_dir = config_file.parent
    configured_paths = raw.get("paths", {})
    if not isinstance(configured_paths, dict):
        configured_paths = {}
    configured_data = (
        data_dir or configured_paths.get("data_dir") or _get(raw, "app", "data_dir")
    )
    resolved_data = (
        _resolve_path(configured_data, config_dir)
        if configured_data
        else default_data_dir()
    )
    vault_dir = configured_paths.get("vaultconfig_dir") or _get(
        raw, "vaultconfig", "directory"
    )
    rclone_config = _get(raw, "rclone", "config_path")
    rclone = RcloneConfig(
        executable=os.environ.get(
            "CLOUDHOPPER_RCLONE", _get(raw, "rclone", "executable", "rclone")
        ),
        config_path=(
            _resolve_path(rclone_config, config_dir)
            if rclone_config
            else config_dir / "rclone.conf"
        ),
        provision=_get(raw, "rclone", "provision", "ephemeral"),
    )
    ui_data = raw.get("ui", {})
    if not isinstance(ui_data, dict):
        ui_data = {}
    return AppConfig(
        config_file=config_file,
        paths=PathsConfig(
            config_dir=config_dir,
            data_dir=resolved_data,
            jobs_dir=_resolve_path(
                configured_paths.get("jobs_dir", "jobs"), config_dir
            ),
            remotes_file=_resolve_path(
                configured_paths.get("remotes_file", "remotes.toml"), config_dir
            ),
            vaultconfig_dir=(
                _resolve_path(vault_dir, config_dir)
                if vault_dir
                else config_dir / "vaultconfig"
            ),
        ),
        rclone=rclone,
        ui=UiConfig(
            confirm_before_run=ui_data.get("confirm_before_run", True),
            confirm_destructive_sync=ui_data.get("confirm_destructive_sync", True),
            show_hidden=ui_data.get("show_hidden", True),
        ),
        schema_version=2,
        migration_notice=migration_notice,
    )


def example_config() -> str:
    """Return a v2 example for the deprecated config-example command."""
    return (
        "schema_version = 2\n\n"
        "[paths]\n"
        'jobs_dir = "jobs"\n'
        'remotes_file = "remotes.toml"\n'
        'vaultconfig_dir = "vaultconfig"\n\n'
        "[rclone]\n"
        'executable = "rclone"\n'
        'config_path = "rclone.conf"\n'
        'provision = "ephemeral"\n\n'
        "[ui]\n"
        "confirm_before_run = true\n"
        "confirm_destructive_sync = true\n"
        "show_hidden = true\n"
    )


def _config_path_value(path: Path, config_dir: Path) -> str:
    try:
        return path.relative_to(config_dir).as_posix()
    except ValueError:
        return str(path)


def _config_mapping(config: AppConfig) -> dict[str, Any]:
    paths: dict[str, str] = {
        "jobs_dir": _config_path_value(config.paths.jobs_dir, config.paths.config_dir),
        "remotes_file": _config_path_value(
            config.paths.remotes_file, config.paths.config_dir
        ),
        "vaultconfig_dir": _config_path_value(
            config.paths.vaultconfig_dir, config.paths.config_dir
        ),
    }
    if config.paths.data_dir != default_data_dir():
        paths["data_dir"] = _config_path_value(
            config.paths.data_dir, config.paths.config_dir
        )
    rclone: dict[str, str] = {
        "executable": config.rclone.executable,
        "provision": config.rclone.provision,
    }
    if config.rclone.config_path is not None:
        rclone["config_path"] = _config_path_value(
            config.rclone.config_path, config.paths.config_dir
        )
    return {
        "schema_version": 2,
        "paths": paths,
        "rclone": rclone,
        "ui": {
            "confirm_before_run": config.ui.confirm_before_run,
            "confirm_destructive_sync": config.ui.confirm_destructive_sync,
            "show_hidden": config.ui.show_hidden,
        },
    }


def save_config(config: AppConfig) -> None:
    """Atomically save machine settings without pane or credential values."""
    atomic_write_toml(config.config_file, _config_mapping(config))


def bootstrap_config(
    path: str | Path | None = None, data_dir: str | Path | None = None
) -> AppConfig:
    """Create the config, job directory, and empty account registry when missing."""
    config_file = (
        Path(os.path.expandvars(os.fspath(path))).expanduser()
        if path
        else default_config_file()
    ).absolute()
    first_run = not config_file.exists()
    config = load_config(config_file, data_dir)
    ensure_private_directory(config.paths.config_dir)
    if first_run:
        save_config(config)
    ensure_private_directory(config.paths.jobs_dir)
    if not config.paths.remotes_file.exists():
        atomic_write_text(config.paths.remotes_file, "schema_version = 1\n")
    if first_run:
        return replace(
            config,
            startup_notice=(
                "CloudHopper initialized. Configure an endpoint with E, "
                "or open Accounts with A."
            ),
        )
    return config
