"""Environment diagnostics."""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import sys
from dataclasses import dataclass

from cloudhopper.backends.rclone import RcloneRunner
from cloudhopper.config import AppConfig


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


async def run_checks(config: AppConfig) -> list[Check]:
    runner = RcloneRunner(config.rclone_executable, config.rclone_config)
    checks = [
        Check("Python", sys.version_info >= (3, 10), platform.python_version()),
        Check("Platform", True, f"{platform.system()} {platform.release()}"),
        Check(
            "TTY stdin",
            sys.stdin.isatty(),
            "interactive" if sys.stdin.isatty() else "not a TTY",
        ),
        Check(
            "TTY stdout",
            sys.stdout.isatty(),
            "interactive" if sys.stdout.isatty() else "not a TTY",
        ),
        Check(
            "prompt_toolkit",
            importlib.util.find_spec("prompt_toolkit") is not None,
            "required",
        ),
        Check(
            "pydrime",
            importlib.util.find_spec("pydrime") is not None,
            "optional extra: drime",
        ),
        Check(
            "vaultconfig",
            importlib.util.find_spec("vaultconfig") is not None,
            "optional extra: vaultconfig",
        ),
    ]
    executable = runner.resolved_executable()
    if executable is None:
        checks.append(Check("rclone", False, f"not found: {config.rclone_executable}"))
    else:
        try:
            version = await runner.version()
        except Exception as exc:  # diagnostics must keep going
            checks.append(Check("rclone", False, str(exc)))
        else:
            checks.append(Check("rclone", True, f"{version} ({executable})"))
    if config.rclone_config is not None:
        checks.append(
            Check(
                "rclone config",
                config.rclone_config.is_file(),
                str(config.rclone_config),
            )
        )
    checks.append(
        Check(
            "shell rclone",
            shutil.which("rclone") is not None,
            shutil.which("rclone") or "not on PATH",
        )
    )
    checks.append(Check("config", True, str(config.config_file)))
    checks.append(
        Check(
            "data",
            os.access(config.data_dir.parent, os.W_OK)
            if config.data_dir.parent.exists()
            else True,
            str(config.data_dir),
        )
    )
    return checks
