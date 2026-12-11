"""Configuration discovery and loading."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir, user_data_dir

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib


APP_NAME = "cloudhopper"


@dataclass(frozen=True)
class AppConfig:
    config_file: Path
    data_dir: Path
    rclone_executable: str = "rclone"
    rclone_config: Path | None = None
    left: str = "."
    right: str = "~"
    vaultconfig_dir: Path | None = None


def default_config_file() -> Path:
    return Path(user_config_dir(APP_NAME)) / "config.toml"


def default_data_dir() -> Path:
    return Path(user_data_dir(APP_NAME))


def _get(data: dict[str, Any], section: str, key: str, default: Any = None) -> Any:
    value = data.get(section, {})
    return value.get(key, default) if isinstance(value, dict) else default


def load_config(
    path: str | Path | None = None, data_dir: str | Path | None = None
) -> AppConfig:
    config_file = Path(path).expanduser() if path else default_config_file()
    raw: dict[str, Any] = {}
    if config_file.is_file():
        with config_file.open("rb") as handle:
            raw = tomllib.load(handle)

    configured_data = data_dir or _get(raw, "app", "data_dir")
    resolved_data = (
        Path(configured_data).expanduser() if configured_data else default_data_dir()
    )

    rclone_config = _get(raw, "rclone", "config_path")
    vault_dir = _get(raw, "vaultconfig", "directory")

    return AppConfig(
        config_file=config_file,
        data_dir=resolved_data,
        rclone_executable=os.environ.get(
            "CLOUDHOPPER_RCLONE", _get(raw, "rclone", "executable", "rclone")
        ),
        rclone_config=Path(rclone_config).expanduser() if rclone_config else None,
        left=str(_get(raw, "app", "left", ".")),
        right=str(_get(raw, "app", "right", "~")),
        vaultconfig_dir=Path(vault_dir).expanduser() if vault_dir else None,
    )


def example_config() -> str:
    return (
        "# CloudHopper configuration\n"
        "[app]\n"
        'left = "."\n'
        'right = "~"\n\n'
        "[rclone]\n"
        'executable = "rclone"\n'
        '# config_path = "~/.config/rclone/rclone.conf"\n\n'
        "[vaultconfig]\n"
        '# directory = "~/.config/vaultconfig"\n'
    )
