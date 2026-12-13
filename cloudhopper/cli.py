"""Minimal command line entry point; the TUI is the main interface."""

from __future__ import annotations

import argparse
import asyncio
import getpass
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
    load_config,
)
from cloudhopper.credentials import CredentialResolutionError, CredentialResolver
from cloudhopper.doctor import run_checks
from cloudhopper.errors import CloudHopperError
from cloudhopper.executor import BackupEvent, BackupExecutor, BackupResult
from cloudhopper.jobs import BackupProfileStore, JobStore
from cloudhopper.jobs.models import (
    BackupProfile,
    DrimeEndpoint,
    LocalEndpoint,
    ProfileValidationError,
    RcloneEndpoint,
    UnboundLegacyDrimeEndpoint,
)
from cloudhopper.planner import BackupPlan, BackupPlanner
from cloudhopper.providers.drime import DrimeService
from cloudhopper.remotes import (
    RemoteAccount,
    RemoteAccountStore,
)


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
    account = sub.add_parser(
        "account", aliases=["remote"], help="Manage configured Drime accounts"
    )
    account_commands = account.add_subparsers(dest="account_command", required=True)
    account_commands.add_parser("list", help="List configured Drime accounts")
    add_account = account_commands.add_parser(
        "add", help="Add a Drime account reference"
    )
    add_account.add_argument("id")
    add_account.add_argument("label")
    add_account.add_argument("--credential-ref", required=True)
    add_account.add_argument("--rclone-name")
    add_account.add_argument("--provision", choices=("ephemeral", "managed-config"))
    remove_account = account_commands.add_parser(
        "remove", help="Remove a Drime account record"
    )
    remove_account.add_argument("id")
    remove_account.add_argument("--yes", action="store_true", help="Confirm removal")
    test_account = account_commands.add_parser("test", help="Test a Drime account")
    test_account.add_argument("id")

    rclone = sub.add_parser("rclone", help="Inspect rclone remotes")
    rclone_commands = rclone.add_subparsers(dest="rclone_command", required=True)
    rclone_remote = rclone_commands.add_parser("remote")
    rclone_remote_commands = rclone_remote.add_subparsers(
        dest="rclone_remote_command", required=True
    )
    rclone_remote_commands.add_parser("list", help="List configured rclone remotes")
    sub.add_parser("remotes", help="Deprecated alias for 'rclone remote list'")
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
    sub.add_parser(
        "config-example",
        help="Deprecated; use 'config init' and 'config show'",
    )
    job = sub.add_parser("job", help="Manage portable schema-v2 jobs")
    job_commands = job.add_subparsers(dest="job_command", required=True)
    job_locator_help = "Saved job path, profile ID, filename stem, or exact job name"
    validate = job_commands.add_parser(
        "validate", help="Validate a saved job or external TOML profile"
    )
    validate.add_argument("profile", type=Path, help=job_locator_help)
    job_show = job_commands.add_parser("show", help="Show a saved job")
    job_show.add_argument("profile", type=Path, help=job_locator_help)
    backup = sub.add_parser(
        "backup",
        help="Legacy schema-v1 backup compatibility commands",
        description=(
            "Compatibility-only commands for schema-v1 profiles. "
            "Use 'job' for portable schema-v2 jobs."
        ),
    )
    job_commands.add_parser("list", help="List saved jobs")
    job_import = job_commands.add_parser("import", help="Import a portable job TOML")
    job_import.add_argument("source", type=Path)
    job_import.add_argument("--overwrite", action="store_true")
    job_export = job_commands.add_parser("export", help="Export a portable job TOML")
    job_export.add_argument("profile", type=Path, help=job_locator_help)
    job_export.add_argument("output", type=Path)
    job_export.add_argument("--overwrite", action="store_true")
    job_plan = job_commands.add_parser("plan", help="Preview a portable job")
    job_plan.add_argument("profile", type=Path, help=job_locator_help)
    job_run = job_commands.add_parser("run", help="Run a portable job")
    job_run.add_argument("profile", type=Path, help=job_locator_help)
    job_run.add_argument(
        "--create-destination",
        action="store_true",
        help="Confirm creation of missing Drime destination folders",
    )
    job_run.add_argument(
        "--confirm-deletions",
        action="store_true",
        help="Confirm moving sync deletion candidates to Drime trash",
    )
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
    run.add_argument(
        "--confirm-deletions",
        action="store_true",
        help="Confirm moving sync deletion candidates to Drime trash",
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


def _warn_deprecated(command: str, guidance: str) -> None:
    print(f"warning: '{command}' is deprecated; {guidance}", file=sys.stderr)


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
        ("Account registry", config.paths.remotes_file),
        ("VaultConfig directory", config.paths.vaultconfig_dir),
        ("rclone executable", config.rclone.executable),
        ("rclone config", config.rclone.config_path),
        ("Default provisioning", config.rclone.provision),
        ("Confirm before run", config.ui.confirm_before_run),
        ("Confirm destructive sync", config.ui.confirm_destructive_sync),
        ("Show hidden files", config.ui.show_hidden),
    )
    for label, value in values:
        print(f"{label}: {value}")
    return 0


async def _rclone_remote_list(config_path: str | None, data_dir: str | None) -> int:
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


def _resolve_credential(resolver: CredentialResolver, reference: str) -> str:
    if reference.startswith("vaultconfig:"):
        password = getpass.getpass("VaultConfig passphrase: ")
        return resolver.resolve(reference, vault_password=password)
    return resolver.resolve(reference)


def _account_command(
    args: argparse.Namespace, config_path: str | None, data_dir: str | None
) -> int:
    try:
        config = load_config(config_path, data_dir)
        store = RemoteAccountStore(config.paths.remotes_file)
        if args.account_command == "list":
            table = Table(title="Drime accounts")
            for heading in ("ID", "Label", "Credential", "Provision"):
                table.add_column(heading)
            for account in store.list():
                table.add_row(
                    account.id,
                    account.label,
                    account.credential_ref,
                    account.provision or "default",
                )
            Console().print(table)
            return 0
        if args.account_command == "add":
            account = RemoteAccount(
                id=args.id,
                label=args.label,
                provider="drime",
                credential_ref=args.credential_ref,
                rclone_name=args.rclone_name,
                provision=args.provision,
            )
            store.save(account)
            print(f"Added Drime account: {account.id}")
            return 0
        if args.account_command == "remove":
            if not args.yes:
                Console(stderr=True).print(
                    "Account removal requires --yes.", markup=False
                )
                return 2
            if not store.remove(args.id):
                Console(stderr=True).print(
                    f"Drime account does not exist: {args.id}", markup=False
                )
                return 2
            print(
                f"Removed CloudHopper account record: {args.id} "
                "(credential storage was not changed)."
            )
            return 0
        account = store.get(args.id)
        if account is None:
            Console(stderr=True).print(
                f"Drime account does not exist: {args.id}", markup=False
            )
            return 2
        return asyncio.run(_test_remote_account(account, config))
    except (OSError, ValueError, CredentialResolutionError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Account command error: {exc}", markup=False)
        return 2


async def _test_remote_account(account: RemoteAccount, config: AppConfig) -> int:
    resolver = CredentialResolver(config.vaultconfig_dir)
    token = _resolve_credential(resolver, account.credential_ref)
    workspaces = await DrimeService(token).list_workspaces()
    print(f"Drime account is reachable: {account.id} ({len(workspaces)} workspace(s))")
    for workspace in workspaces:
        print(f"{workspace.id}: {workspace.name}")
    return 0


def _load_profile(path: Path) -> BackupProfile:
    return BackupProfileStore().load(path)


def _format_job_endpoint(endpoint: object) -> str:
    if isinstance(endpoint, LocalEndpoint):
        return str(endpoint.path)
    if isinstance(endpoint, DrimeEndpoint):
        return (
            f"Drime account {endpoint.account_id}, workspace {endpoint.workspace_id}:"
            f"/{endpoint.path}"
        )
    if isinstance(endpoint, RcloneEndpoint):
        return f"{endpoint.remote}:{endpoint.path}"
    if isinstance(endpoint, UnboundLegacyDrimeEndpoint):
        return f"Unbound Drime workspace {endpoint.workspace_id}:/{endpoint.path}"
    return "Unsupported endpoint"


def _job_store(config: AppConfig):
    remote_store = RemoteAccountStore(config.paths.remotes_file)
    accounts = remote_store.list()
    return JobStore(config.paths.jobs_dir, accounts=accounts), remote_store, accounts


def _job_validate(path: Path, config_path: str | None, data_dir: str | None) -> int:
    console = Console()
    try:
        config = load_config(config_path, data_dir)
        store, _remote_store, accounts = _job_store(config)
        profile = store.load(
            store.resolve_path(path, accounts=accounts), accounts=accounts
        )
    except (OSError, ValueError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Invalid job profile: {exc}", markup=False)
        return 2
    console.print(f"Valid job profile: {profile.name}", markup=False)
    console.print(f"Profile ID: {profile.profile_id}", markup=False)
    console.print(
        f"Source: {_format_job_endpoint(profile.source_endpoint)}",
        markup=False,
        soft_wrap=True,
    )
    console.print(
        f"Destination: {_format_job_endpoint(profile.destination_endpoint)}",
        markup=False,
        soft_wrap=True,
    )
    console.print(
        f"Operation: {profile.operation.mode} {profile.operation.direction}",
        markup=False,
    )
    if profile.needs_rebind:
        console.print("Job needs endpoint rebind before planning.", markup=False)
    return 0


def _job_show(locator: Path, config_path: str | None, data_dir: str | None) -> int:
    console = Console()
    try:
        config = load_config(config_path, data_dir)
        store, _remote_store, accounts = _job_store(config)
        path = store.resolve_path(locator, accounts=accounts)
        profile = store.load(path, accounts=accounts)
    except (OSError, ValueError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Could not show job: {exc}", markup=False)
        return 2

    console.print(f"Job: {profile.name}", markup=False)
    console.print(f"Profile ID: {profile.profile_id}", markup=False)
    console.print(f"Schema version: {profile.schema_version}", markup=False)
    console.print(
        f"Source: {_format_job_endpoint(profile.source_endpoint)}",
        markup=False,
        soft_wrap=True,
    )
    console.print(
        f"Destination: {_format_job_endpoint(profile.destination_endpoint)}",
        markup=False,
        soft_wrap=True,
    )
    console.print(
        f"Operation: {profile.operation.mode} {profile.operation.direction}",
        markup=False,
    )
    create_destination = "yes" if profile.operation.create_destination else "no"
    console.print(f"Create destination: {create_destination}", markup=False)
    exclusion_patterns = ", ".join(profile.filters.exclude) or "none"
    console.print(
        f"Exclusions: {len(profile.filters.exclude)} ({exclusion_patterns})",
        markup=False,
    )
    verify = "required" if profile.comparison.verify_after_transfer else "disabled"
    preserve_mtime = "yes" if profile.comparison.preserve_mtime else "no"
    console.print(
        f"Comparison: {profile.comparison.algorithm}; "
        f"preserve mtime: {preserve_mtime}",
        markup=False,
    )
    console.print(
        f"Post-transfer exact SHA-256 verification: {verify}",
        markup=False,
    )
    transfers = profile.rclone.transfers or "default"
    checkers = profile.rclone.checkers or "default"
    console.print(
        f"rclone tuning: transfers={transfers}, checkers={checkers}",
        markup=False,
    )
    console.print(
        f"Needs rebind: {'yes' if profile.needs_rebind else 'no'}", markup=False
    )
    if profile.operation.mode == "sync":
        console.print(
            "Deletion confirmation: required for deletion candidates", markup=False
        )
    return 0


def _job_list(config_path: str | None, data_dir: str | None) -> int:
    try:
        config = load_config(config_path, data_dir)
        store, _remote_store, accounts = _job_store(config)
        summaries = store.list(accounts=accounts)
    except (OSError, ValueError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Could not list jobs: {exc}", markup=False)
        return 2
    table = Table(title="Saved jobs")
    for heading in ("Name", "ID", "Status", "File"):
        table.add_column(heading)
    for summary in summaries:
        status = summary.error or ("needs rebind" if summary.needs_rebind else "ready")
        table.add_row(
            summary.name, summary.profile_id or "-", status, str(summary.path)
        )
    Console().print(table)
    return 0


def _job_import(
    source: Path, config_path: str | None, data_dir: str | None, *, overwrite: bool
) -> int:
    try:
        config = load_config(config_path, data_dir)
        store, _remote_store, accounts = _job_store(config)
        profile = store.import_file(source, accounts=accounts)
        path = store.save(profile, overwrite=overwrite)
    except (OSError, ValueError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Could not import job: {exc}", markup=False)
        return 2
    print(f"Imported job {profile.profile_id}: {path}")
    return 0


def _job_export(
    source: Path,
    output: Path,
    config_path: str | None,
    data_dir: str | None,
    *,
    overwrite: bool,
) -> int:
    try:
        config = load_config(config_path, data_dir)
        store, _remote_store, accounts = _job_store(config)
        profile = store.load(
            store.resolve_path(source, accounts=accounts), accounts=accounts
        )
        path = store.export_file(profile, output, overwrite=overwrite)
    except (OSError, ValueError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Could not export job: {exc}", markup=False)
        return 2
    print(f"Exported job {profile.profile_id}: {path}")
    return 0


async def _prepare_job_plan(
    path: Path, config: AppConfig
) -> tuple[
    BackupPlan,
    DrimeService,
    CredentialResolver,
    str,
    RemoteAccountStore,
    RemoteAccount,
]:
    store, remote_store, accounts = _job_store(config)
    profile = store.load(store.resolve_path(path, accounts=accounts), accounts=accounts)
    source = profile.source_endpoint
    destination = profile.destination_endpoint
    if not isinstance(source, LocalEndpoint) or not isinstance(
        destination, DrimeEndpoint
    ):
        raise ProfileValidationError(
            "job planning currently requires a local source and bound Drime destination"
        )
    account = remote_store.get(destination.account_id)
    if account is None:
        raise ProfileValidationError(
            f"Drime account is not configured: {destination.account_id}"
        )
    resolver = CredentialResolver(config.vaultconfig_dir)
    token = _resolve_credential(resolver, account.credential_ref)
    drime = DrimeService(token)
    plan = await BackupPlanner(drime).plan(
        profile, provision=account.provision or config.rclone.provision
    )
    return plan, drime, resolver, token, remote_store, account


async def _job_plan(path: Path, config_path: str | None, data_dir: str | None) -> int:
    console = Console()
    try:
        config = load_config(config_path, data_dir)
        (
            plan,
            _drime,
            _resolver,
            _token,
            _remote_store,
            _account,
        ) = await _prepare_job_plan(path, config)
    except (OSError, ValueError, CredentialResolutionError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Could not plan job: {exc}", markup=False)
        return 2
    _print_backup_plan(plan, console)
    return 0 if plan.can_run else 2


async def _job_run(
    path: Path,
    config_path: str | None,
    data_dir: str | None,
    *,
    create_destination: bool,
    confirm_deletions: bool,
) -> int:
    console = Console()
    try:
        config = load_config(config_path, data_dir)
        plan, drime, resolver, token, remote_store, account = await _prepare_job_plan(
            path, config
        )
    except (OSError, ValueError, CredentialResolutionError, CloudHopperError) as exc:
        Console(stderr=True).print(f"Could not plan job: {exc}", markup=False)
        return 2
    _print_backup_plan(plan, console)
    if not plan.can_run:
        return 2
    if plan.destination_create_segments and not create_destination:
        Console(stderr=True).print(
            "Destination creation requires --create-destination.", markup=False
        )
        return 2
    if plan.deletion_candidates and not confirm_deletions:
        Console(stderr=True).print(
            "Sync deletions require --confirm-deletions.", markup=False
        )
        return 2

    async def report(event: BackupEvent) -> None:
        console.print(f"{event.phase.value}: {event.message}", markup=False)

    executor = BackupExecutor(
        drime,
        RcloneRunner(config.rclone_executable, config.rclone_config),
        credential_resolver=resolver,
        remote_store=remote_store,
    )
    try:
        result = await executor.execute(
            plan,
            create_destination=create_destination,
            confirm_deletions=confirm_deletions,
            account_id=account.id,
            resolved_token=token,
            on_event=report,
        )
    except (RcloneError, CredentialResolutionError, CloudHopperError, OSError) as exc:
        Console(stderr=True).print(f"Job failed: {exc}", markup=False)
        return 1
    console.print(f"Job result: {result.status}", markup=False)
    for warning in result.warnings:
        console.print(f"Warning: {warning}", markup=False)
    return (
        0 if result.status in {"no_op", "completed", "completed_with_warnings"} else 1
    )


async def _prepare_backup_plan(
    profile: BackupProfile, config: AppConfig
) -> tuple[BackupPlan, DrimeService, CredentialResolver, str]:
    resolver = CredentialResolver(config.vaultconfig_dir)
    token = _resolve_credential(resolver, profile.destination.credential_ref)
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
        f"server-verified unchanged: {len(plan.skip_files)} files / "
        f"{plan.skip_bytes} bytes; "
        f"conflicts: {len(plan.conflicts) + len(plan.conflict_files)}; "
        f"delete: {len(plan.deletion_candidates)} files",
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
    for candidate in plan.deletion_candidates:
        table.add_row(
            candidate.relative_path,
            "trash",
            str(candidate.size),
            "sync deletion candidate",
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
    confirm_deletions: bool = False,
) -> int:
    console = Console()
    try:
        profile = _load_profile(path)
        config = load_config(config_path, data_dir)
        plan, drime, resolver, token = await _prepare_backup_plan(profile, config)
        remote_store = RemoteAccountStore(config.paths.remotes_file)
        account = remote_store.find_by_credential_ref(
            profile.destination.credential_ref
        )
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
        remote_store=remote_store,
    )
    try:
        result: BackupResult = await executor.execute(
            plan,
            create_destination=create_destination,
            account_id=account.id if account is not None else None,
            resolved_token=token,
            confirm_deletions=confirm_deletions,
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
    if args.command == "rclone":
        return asyncio.run(_rclone_remote_list(args.config, args.data_dir))
    if args.command == "remotes":
        _warn_deprecated("cloudhopper remotes", "use 'cloudhopper rclone remote list'.")
        return asyncio.run(_rclone_remote_list(args.config, args.data_dir))
    if args.command in {"account", "remote"}:
        if args.command == "remote":
            _warn_deprecated("cloudhopper remote", "use 'cloudhopper account'.")
        return _account_command(args, args.config, args.data_dir)
    if args.command == "config-example":
        _warn_deprecated(
            "cloudhopper config-example",
            "use 'cloudhopper config init' and 'cloudhopper config show'.",
        )
        return 0
    if args.command == "backup":
        _warn_deprecated(
            "cloudhopper backup",
            "use 'cloudhopper job' for portable schema-v2 jobs; "
            "backup remains available for schema-v1 compatibility.",
        )
    if args.command == "job":
        if args.job_command == "validate":
            return _job_validate(args.profile, args.config, args.data_dir)
        if args.job_command == "show":
            return _job_show(args.profile, args.config, args.data_dir)
        if args.job_command == "list":
            return _job_list(args.config, args.data_dir)
        if args.job_command == "import":
            return _job_import(
                args.source,
                args.config,
                args.data_dir,
                overwrite=args.overwrite,
            )
        if args.job_command == "export":
            return _job_export(
                args.profile,
                args.output,
                args.config,
                args.data_dir,
                overwrite=args.overwrite,
            )
        if args.job_command == "plan":
            return asyncio.run(_job_plan(args.profile, args.config, args.data_dir))
        if args.job_command == "run":
            return asyncio.run(
                _job_run(
                    args.profile,
                    args.config,
                    args.data_dir,
                    create_destination=args.create_destination,
                    confirm_deletions=args.confirm_deletions,
                )
            )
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
                    confirm_deletions=args.confirm_deletions,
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
