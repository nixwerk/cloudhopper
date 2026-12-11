"""Minimal command line entry point; the TUI is the main interface."""

from __future__ import annotations

import argparse
import asyncio
import sys

from rich.console import Console
from rich.table import Table

from cloudhopper import __version__
from cloudhopper.backends.rclone import RcloneError, RcloneRunner
from cloudhopper.config import example_config, load_config
from cloudhopper.doctor import run_checks


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cloudhopper", description="TUI cloud file manager powered by rclone"
    )
    parser.add_argument(
        "--version", action="version", version=f"cloudhopper {__version__}"
    )
    parser.add_argument("--config", help="CloudHopper TOML configuration file")
    parser.add_argument("--data-dir", help="Override platform data directory")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser(
        "doctor", help="Check Python, terminal, rclone and optional integrations"
    )
    sub.add_parser("remotes", help="List configured rclone remotes")
    sub.add_parser("config-example", help="Print an example CloudHopper config")
    return parser


async def _doctor(config_path: str | None, data_dir: str | None) -> int:
    config = load_config(config_path, data_dir)
    checks = await run_checks(config)
    table = Table(title="CloudHopper doctor")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Detail")
    for check in checks:
        table.add_row(check.name, "OK" if check.ok else "WARN", check.detail)
    Console().print(table)
    return (
        0
        if all(check.ok for check in checks if check.name in {"Python", "rclone"})
        else 1
    )


async def _remotes(config_path: str | None, data_dir: str | None) -> int:
    config = load_config(config_path, data_dir)
    runner = RcloneRunner(config.rclone_executable, config.rclone_config)
    try:
        remotes = await runner.list_remotes()
    except RcloneError as exc:
        Console(stderr=True).print(f"[red]rclone error:[/red] {exc}")
        return 2
    for remote in remotes:
        print(f"{remote}:")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "doctor":
        return asyncio.run(_doctor(args.config, args.data_dir))
    if args.command == "remotes":
        return asyncio.run(_remotes(args.config, args.data_dir))
    if args.command == "config-example":
        print(example_config(), end="")
        return 0

    config = load_config(args.config, args.data_dir)
    try:
        from cloudhopper.tui.app import run_tui

        run_tui(config)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        Console(stderr=True).print(f"[red]CloudHopper failed:[/red] {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
