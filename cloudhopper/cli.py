"""Minimal command line entry point; the TUI is the main interface."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from rich.console import Console
from rich.table import Table

from cloudhopper import __version__
from cloudhopper.backends.rclone import RcloneError, RcloneRunner
from cloudhopper.config import (
    AppConfig,
    bootstrap_config,
    default_config_file,
    example_config,
    load_config,
)
from cloudhopper.credentials import CredentialResolutionError, CredentialResolver
from cloudhopper.doctor import run_checks
from cloudhopper.errors import CloudHopperError
from cloudhopper.executor import BackupEvent, BackupExecutor, BackupResult
from cloudhopper.jobs import BackupProfileStore
from cloudhopper.jobs.models import BackupProfile, ProfileValidationError
from cloudhopper.planner import BackupPlan, BackupPlanner
from cloudhopper.providers.drime import DrimeService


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
    config = sub.add_parser(
        "config", help="Manage machine-wide CloudHopper configuration"
    )
    config_commands = config.add_subparsers(dest="config_command", required=True)
    config_commands.add_parser("path", help="Show the configuration file path")
    config_commands.add_parser(
        "init", help="Create the configuration and local data files"
    )
    config_commands.add_parser("show", help="Show resolved machine configuration")
    config_commands.add_parser("validate", help="Validate the configuration file")
    sub.add_parser("config-example", help="Print a deprecated example configuration")
    job = sub.add_parser("job", help="Inspect saved backup job profiles")
    job_commands = job.add_subparsers(dest="job_command", required=True)
    validate = job_commands.add_parser(
        "validate", help="Validate a TOML backup profile"
    )
    validate.add_argument("profile", type=Path)
    backup = sub.add_parser("backup", help="Plan or run a Drime backup")
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    plan = backup_commands.add_parser("plan", help="Read-only backup plan preview")
    plan.add_argument("profile", type=Path)
    run = backup_commands.add_parser("run", help="Execute a backup profile")
    run.add_argument("profile", type=Path)
    run.add_argument(
        "--create-destination",
        action="store_true",
        help="Confirm creation of missing Drime destination folders",
    )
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


def _config_command(args: argparse.Namespace) -> int:
    if args.config_command == "path":
        path = (
            Path(args.config).expanduser().absolute()
            if args.config
            else default_config_file()
        )
        print(path)
        return 0
    try:
        config = (
            bootstrap_config(args.config, args.data_dir)
            if args.config_command == "init"
            else load_config(args.config, args.data_dir)
        )
    except (OSError, ValueError, TypeError) as exc:
        Console(stderr=True).print(f"Configuration error: {exc}", markup=False)
        return 2
    if args.config_command == "init":
        state = "initialized" if config.startup_notice else "ready"
        print(f"CloudHopper configuration {state}: {config.config_file}")
        return 0
    if args.config_command == "validate":
        if not config.config_file.is_file():
            Console(stderr=True).print(
                f"Configuration file does not exist: {config.config_file}", markup=False
            )
            return 2
        print(f"Configuration is valid: {config.config_file}")
        return 0

    values = (
        ("Config file", config.config_file),
        ("Config directory", config.paths.config_dir),
        ("Data directory", config.paths.data_dir),
        ("Jobs directory", config.paths.jobs_dir),
        ("Remote registry", config.paths.remotes_file),
        ("VaultConfig directory", config.paths.vaultconfig_dir),
        ("rclone executable", config.rclone.executable),
        ("rclone config", config.rclone.config_path),
        ("Default provisioning", config.rclone.provision),
    )
    for label, value in values:
        print(f"{label}: {value}")
    return 0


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


def _load_profile(path: Path) -> BackupProfile:
    return BackupProfileStore().load(path)


def _job_validate(path: Path) -> int:
    console = Console()
    try:
        profile = _load_profile(path)
    except (OSError, ProfileValidationError) as exc:
        Console(stderr=True).print(f"Invalid backup profile: {exc}", markup=False)
        return 2
    console.print(f"Valid backup profile: {profile.name}", markup=False)
    console.print(f"Profile ID: {profile.profile_id}", markup=False)
    console.print(f"Source: {profile.source.path}", markup=False, soft_wrap=True)
    console.print(
        f"Destination: Drime workspace {profile.destination.workspace_id}:"
        f"/{profile.destination.path}",
        markup=False,
    )
    if profile.needs_source_rebind:
        console.print(
            "Source path is unavailable on this machine; rebind before planning.",
            markup=False,
        )
    return 0


async def _prepare_backup_plan(
    profile: BackupProfile, config: AppConfig
) -> tuple[BackupPlan, DrimeService, CredentialResolver, str]:
    resolver = CredentialResolver(config.vaultconfig_dir)
    token = resolver.resolve(profile.destination.credential_ref)
    drime = DrimeService(token)
    plan = await BackupPlanner(drime).plan(profile)
    return plan, drime, resolver, token


def _print_backup_plan(plan: BackupPlan, console: Console) -> None:
    console.print(f"Source: {plan.profile.source.path}", markup=False)
    console.print(
        f"Destination: Drime workspace {plan.profile.destination.workspace_id}:"
        f"/{plan.profile.destination.path}",
        markup=False,
    )
    console.print(
        f"Scan: {plan.source_files} files / {plan.source_bytes} bytes; "
        f"included: {plan.included_files}; excluded: {plan.excluded_files}; "
        f"upload: {len(plan.upload_files)} files / {plan.upload_bytes} bytes; "
        f"skip: {len(plan.skip_files)} files / {plan.skip_bytes} bytes; "
        f"conflicts: {len(plan.conflicts) + len(plan.conflict_files)}; delete: 0 files",
        markup=False,
    )
    if plan.destination_create_segments:
        console.print(
            "Will create: " + ", ".join(plan.destination_create_segments),
            markup=False,
        )
    table = Table(title="Backup plan")
    table.add_column("Path")
    table.add_column("Action")
    table.add_column("Bytes", justify="right")
    table.add_column("Reason")
    for planned in plan.files:
        table.add_row(
            planned.relative_path,
            planned.action.value,
            str(planned.size),
            planned.reason,
        )
    console.print(table)
    for conflict in plan.conflicts:
        console.print(
            f"Conflict: {conflict.relative_path}: {conflict.reason}", markup=False
        )
    for issue in plan.issues:
        console.print(f"Issue: {issue.relative_path}: {issue.message}", markup=False)
    console.print(
        "Plan is runnable" if plan.can_run else "Plan is blocked", markup=False
    )


async def _backup_plan(
    path: Path, config_path: str | None, data_dir: str | None
) -> int:
    console = Console()
    try:
        profile = _load_profile(path)
        config = load_config(config_path, data_dir)
        plan, _drime, _resolver, _token = await _prepare_backup_plan(profile, config)
    except (
        OSError,
        ValueError,
        CredentialResolutionError,
        CloudHopperError,
    ) as exc:
        Console(stderr=True).print(f"Could not plan backup: {exc}", markup=False)
        return 2
    _print_backup_plan(plan, console)
    return 0 if plan.can_run else 2


async def _backup_run(
    path: Path,
    config_path: str | None,
    data_dir: str | None,
    *,
    create_destination: bool,
) -> int:
    console = Console()
    try:
        profile = _load_profile(path)
        config = load_config(config_path, data_dir)
        plan, drime, resolver, token = await _prepare_backup_plan(profile, config)
    except (
        OSError,
        ValueError,
        CredentialResolutionError,
        CloudHopperError,
    ) as exc:
        Console(stderr=True).print(f"Could not plan backup: {exc}", markup=False)
        return 2
    _print_backup_plan(plan, console)
    if not plan.can_run:
        return 2
    if plan.destination_create_segments and not create_destination:
        Console(stderr=True).print(
            "Destination creation requires --create-destination.", markup=False
        )
        return 2

    async def report(event: BackupEvent) -> None:
        console.print(f"{event.phase.value}: {event.message}", markup=False)

    executor = BackupExecutor(
        drime,
        RcloneRunner(config.rclone_executable, config.rclone_config),
        credential_resolver=resolver,
    )
    try:
        result: BackupResult = await executor.execute(
            plan,
            create_destination=create_destination,
            resolved_token=token,
            on_event=report,
        )
    except (RcloneError, CredentialResolutionError, CloudHopperError, OSError) as exc:
        Console(stderr=True).print(f"Backup failed: {exc}", markup=False)
        return 1
    console.print(f"Backup result: {result.status}", markup=False)
    for warning in result.warnings:
        console.print(f"Warning: {warning}", markup=False)
    return (
        0 if result.status in {"no_op", "completed", "completed_with_warnings"} else 1
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "config":
        return _config_command(args)
    if args.command == "doctor":
        return asyncio.run(_doctor(args.config, args.data_dir))
    if args.command == "remotes":
        return asyncio.run(_remotes(args.config, args.data_dir))
    if args.command == "config-example":
        Console(stderr=True).print(
            "config-example is deprecated; use cloudhopper config init.", markup=False
        )
        print(example_config(), end="")
        return 0
    if args.command == "job" and args.job_command == "validate":
        return _job_validate(args.profile)
    if args.command == "backup":
        if args.backup_command == "plan":
            return asyncio.run(_backup_plan(args.profile, args.config, args.data_dir))
        if args.backup_command == "run":
            return asyncio.run(
                _backup_run(
                    args.profile,
                    args.config,
                    args.data_dir,
                    create_destination=args.create_destination,
                )
            )

    config = bootstrap_config(args.config, args.data_dir)
    try:
        from cloudhopper.tui.app import run_tui

        run_tui(config)
    except KeyboardInterrupt:
        return 130
    except (OSError, RcloneError, CloudHopperError, ValueError) as exc:
        Console(stderr=True).print(f"[red]CloudHopper failed:[/red] {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
