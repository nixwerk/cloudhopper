"""Responsive dual-pane prompt_toolkit application."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from prompt_toolkit import Application
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyBindingsBase, merge_key_bindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl

from cloudhopper import __version__
from cloudhopper.backends.browser import BrowserService
from cloudhopper.backends.rclone import RcloneError, RcloneRunner
from cloudhopper.backends.rclone_config import RcloneRemoteProvisioner
from cloudhopper.config import AppConfig, save_config
from cloudhopper.credentials import (
    CredentialResolutionError,
    CredentialResolver,
    CredentialStore,
)
from cloudhopper.errors import CloudHopperError, DrimeServiceError, SourceScanError
from cloudhopper.executor import BackupEvent, BackupExecutor, BackupResult
from cloudhopper.jobs import (
    BackupProfileStore,
    JobStore,
    StoredJobSummary,
)
from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    DrimeEndpoint,
    FilterSpec,
    JobEndpoint,
    JobProfile,
    LocalEndpoint,
    LocalSource,
    ProfileValidationError,
    RcloneEndpoint,
    RcloneSpec,
    UnboundLegacyDrimeEndpoint,
    normalize_destination_path,
)
from cloudhopper.models import Entry, Location, TransferPlan, parse_location
from cloudhopper.planner import BackupPlan, BackupPlanner
from cloudhopper.providers.drime import DrimeService
from cloudhopper.remotes import (
    RemoteAccount,
    RemoteAccountStore,
    RemoteRegistryError,
)
from cloudhopper.tui.backup_builder import (
    BackupBuilder,
    BackupBuilderError,
    BackupBuilderStage,
)
from cloudhopper.tui.exclusions import BackupExclusionEditor
from cloudhopper.tui.job_builder import JobBuilder, JobBuilderStage
from cloudhopper.tui.presentation import InputPrompt, PaneRow
from cloudhopper.tui.theme import build_cloudhopper_style

Mode = (
    Literal[
        "go",
        "confirm",
        "help",
        "settings",
        "remote-accounts",
        "endpoint-select",
        "job-builder",
        "remote-account-add",
        "transfer",
        "exclusions",
        "exclusion-manager",
        "exclusion-advanced",
        "job-library",
        "backup-builder",
        "job-plan",
    ]
    | None
)


_SETTINGS_FIELDS = (
    "rclone-executable",
    "rclone-config",
    "vaultconfig-dir",
    "provision",
    "show-hidden",
    "confirm-before-run",
    "confirm-destructive-sync",
)
StatusLevel = Literal["info", "success", "warning", "error"]


@dataclass
class PaneState:
    location: Location
    entries: list[Entry] = field(default_factory=list)
    cursor: int = 0
    marked: set[str] = field(default_factory=set)
    loading: bool = False
    error: str | None = None
    endpoint: JobEndpoint | None = None
    rclone_env: Mapping[str, str] | None = field(default=None, repr=False)

    @property
    def current(self) -> Entry | None:
        if not self.entries:
            return None
        self.cursor = max(0, min(self.cursor, len(self.entries) - 1))
        return self.entries[self.cursor]


@dataclass(frozen=True)
class StatusMessage:
    text: str
    level: StatusLevel = "info"


@dataclass(frozen=True)
class FooterAction:
    key: str
    label: str
    priority: int


class CloudHopperTUI:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.rclone = RcloneRunner(config.rclone_executable, config.rclone_config)
        self.browser = BrowserService(self.rclone)
        self.known_remotes: set[str] = set()
        self.left = PaneState(
            Location.local(Path.cwd()), endpoint=LocalEndpoint(Path.cwd())
        )
        self.right = PaneState(
            Location.local(Path.home()), endpoint=LocalEndpoint(Path.home())
        )
        self.active_index = 0
        self.status = config.startup_notice or config.migration_notice or "Ready"
        self.mode: Mode = None
        self.settings_index = 0
        self.settings_input_field: str | None = None
        self.settings_input = ""
        self.go_buffer = ""
        self.pending_entries: list[Entry] = []
        self.pending_source: Location | None = None
        self.pending_destination: Location | None = None
        self.exclusion_editor: BackupExclusionEditor | None = None
        self.backup_builder: BackupBuilder | None = None
        self.drime_service_factory = DrimeService
        self.backup_builder_input = ""
        self.profile_store = BackupProfileStore(config.paths.jobs_dir)
        self.saved_jobs: list[StoredJobSummary] = []
        self.saved_job_index = 0
        self.job_library_input_mode: Literal["import", "export"] | None = None
        self.job_library_input = ""
        self.backup_builder_path_input = False
        self.endpoint_stage: str | None = None
        self.endpoint_index = 0
        self.endpoint_input_field: str | None = None
        self.endpoint_input = ""
        self.endpoint_target_side: Literal["left", "right"] = "left"
        self.endpoint_remotes: list[str] = []
        self.endpoint_remote: str | None = None
        self.endpoint_accounts: list[RemoteAccount] = []
        self.endpoint_account: RemoteAccount | None = None
        self.endpoint_builder: BackupBuilder | None = None
        self.job_builder: JobBuilder | None = None
        self.job_builder_index = 0
        self.job_builder_input_field: str | None = None
        self.job_builder_input = ""
        self.backup_plan: BackupPlan | None = None
        self.backup_result: BackupResult | None = None
        self.backup_plan_loading = False
        self.backup_run_loading = False
        self.credential_resolver = CredentialResolver(config.vaultconfig_dir)
        self.job_store = JobStore(config.paths.jobs_dir)
        self.loaded_job_profile: JobProfile | None = None
        self.editing_job_path: Path | None = None
        self.job_delete_confirm = False
        self.job_run_confirm = False
        self.resolved_remote_tokens: dict[str, str] = {}
        self.remote_store = RemoteAccountStore(config.paths.remotes_file)
        self.remote_accounts: list[RemoteAccount] = []
        self.remote_account_statuses: dict[str, str] = {}
        self.remote_account_index = 0
        self.account_delete_confirm = False
        self.account_input_field: str | None = None
        self.account_input = ""
        self.account_flow: Literal["add", "edit"] | None = None
        self.account_stage: str | None = None
        self.account_storage: Literal["obfuscated", "encrypted", "environment"] = (
            "obfuscated"
        )
        self.account_label = ""
        self.account_env_name = ""
        self.account_id = ""
        self.account_token = ""
        self.account_passphrase = ""
        self.account_passphrase_confirmation = ""
        self.exclusion_loading = False
        self._exclusion_return_mode = "exclusions"
        self._control = FormattedTextControl(self._render)
        self._window = Window(
            content=self._control, wrap_lines=False, always_hide_cursor=True
        )
        self._bindings = merge_key_bindings(
            [
                self._build_bindings(),
                self._build_backup_builder_bindings(),
                self._build_job_library_bindings(),
                self._build_exclusion_bindings(),
                self._build_exclusion_entry_bindings(),
            ]
        )
        self.application: Application[None] = Application(
            layout=Layout(self._window),
            key_bindings=self._bindings,
            style=build_cloudhopper_style(color="NO_COLOR" not in os.environ),
            full_screen=True,
            mouse_support=False,
            refresh_interval=0.5,
        )

    @property
    def status(self) -> str:
        return self.status_message.text

    @status.setter
    def status(self, text: str) -> None:
        self.status_message = StatusMessage(text[-180:])

    @property
    def active(self) -> PaneState:
        return self.left if self.active_index == 0 else self.right

    @property
    def other(self) -> PaneState:
        return self.right if self.active_index == 0 else self.left

    def _build_bindings(self) -> KeyBindingsBase:
        return merge_key_bindings(
            [
                self._build_global_bindings(),
                self._build_settings_bindings(),
                self._build_remote_account_bindings(),
                self._build_endpoint_bindings(),
                self._build_job_builder_bindings(),
                self._build_navigation_bindings(),
                self._build_copy_key_bindings(),
                self._build_go_mode_bindings(),
                self._build_confirm_mode_bindings(),
                self._build_help_mode_bindings(),
            ]
        )

    def _build_global_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

        @kb.add("c-c")
        def _ctrl_c(event) -> None:  # type: ignore[no-untyped-def]
            event.app.exit()

        @kb.add("q", filter=normal)
        def _quit(event) -> None:  # type: ignore[no-untyped-def]
            event.app.exit()

        return kb

    def _build_settings_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        settings_idle = Condition(
            lambda: self.mode == "settings" and self.settings_input_field is None
        )
        settings_input = Condition(
            lambda: self.mode == "settings" and self.settings_input_field is not None
        )

        @kb.add(",", filter=normal)
        def _open_settings(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "settings"
            self.settings_index = 0
            self.status = "Machine settings. Changes are saved only when you press S."
            event.app.invalidate()

        @kb.add("up", filter=settings_idle)
        @kb.add("k", filter=settings_idle)
        def _settings_up(event) -> None:  # type: ignore[no-untyped-def]
            self.settings_index = (self.settings_index - 1) % len(_SETTINGS_FIELDS)
            event.app.invalidate()

        @kb.add("down", filter=settings_idle)
        @kb.add("j", filter=settings_idle)
        def _settings_down(event) -> None:  # type: ignore[no-untyped-def]
            self.settings_index = (self.settings_index + 1) % len(_SETTINGS_FIELDS)
            event.app.invalidate()

        @kb.add("enter", filter=settings_idle)
        def _settings_edit(event) -> None:  # type: ignore[no-untyped-def]
            self._start_settings_edit()
            event.app.invalidate()

        @kb.add("S", filter=settings_idle)
        def _settings_save(event) -> None:  # type: ignore[no-untyped-def]
            self._save_settings()
            event.app.invalidate()

        @kb.add("T", filter=settings_idle)
        def _settings_test_rclone(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._test_rclone_settings())

        @kb.add("escape", filter=settings_idle)
        def _settings_back(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        @kb.add("enter", filter=settings_input)
        def _settings_submit(event) -> None:  # type: ignore[no-untyped-def]
            self._submit_settings_input()
            event.app.invalidate()

        @kb.add("escape", filter=settings_input)
        def _settings_cancel_input(event) -> None:  # type: ignore[no-untyped-def]
            self.settings_input_field = None
            self.settings_input = ""
            self.status = "Settings edit cancelled"
            event.app.invalidate()

        @kb.add("backspace", filter=settings_input)
        def _settings_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.settings_input = self.settings_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=settings_input)
        def _settings_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.settings_input += event.data
                event.app.invalidate()

        return kb

    def _start_settings_edit(self) -> None:
        field = _SETTINGS_FIELDS[self.settings_index]
        if field == "provision":
            provision = (
                "managed-config"
                if self.config.rclone.provision == "ephemeral"
                else "ephemeral"
            )
            self.config = replace(
                self.config,
                rclone=replace(self.config.rclone, provision=provision),
            )
            self.status = f"Default provisioning set to {provision}; press S to save"
            return

        ui_fields = {
            "show-hidden": "show_hidden",
            "confirm-before-run": "confirm_before_run",
            "confirm-destructive-sync": "confirm_destructive_sync",
        }
        if field in ui_fields:
            config_field = ui_fields[field]
            current_value = getattr(self.config.ui, config_field)
            self.config = replace(
                self.config,
                ui=replace(self.config.ui, **{config_field: not current_value}),
            )
            self.status = (
                f"{field.replace('-', ' ').title()} set to {not current_value}; "
                "press S to save"
            )
            if field == "show-hidden":
                self.application.create_background_task(self._reload_panes())
            return

        self.settings_input_field = field
        if field == "rclone-executable":
            self.settings_input = self.config.rclone.executable
        elif field == "rclone-config":
            self.settings_input = (
                str(self.config.rclone.config_path)
                if self.config.rclone.config_path is not None
                else ""
            )
        else:
            self.settings_input = str(self.config.paths.vaultconfig_dir)
        self.status = "Edit setting, Enter to accept, Esc to cancel"

    def _submit_settings_input(self) -> None:
        field = self.settings_input_field
        value = self.settings_input
        if field is None:
            return
        if field == "rclone-executable":
            value = value.strip()
            if not value:
                self.status = "rclone executable cannot be empty"
                return
            self.config = replace(
                self.config,
                rclone=replace(self.config.rclone, executable=value),
            )
        elif field == "rclone-config":
            path = None
            if value.strip():
                path = Path(os.path.expandvars(os.path.expanduser(value.strip())))
                if not path.is_absolute():
                    path = self.config.paths.config_dir / path
            self.config = replace(
                self.config,
                rclone=replace(self.config.rclone, config_path=path),
            )
        elif field == "vaultconfig-dir":
            if not value.strip():
                self.status = "VaultConfig directory cannot be empty"
                return
            path = Path(os.path.expandvars(os.path.expanduser(value.strip())))
            if not path.is_absolute():
                path = self.config.paths.config_dir / path
            self.config = replace(
                self.config,
                paths=replace(self.config.paths, vaultconfig_dir=path),
            )
        self.settings_input_field = None
        self.settings_input = ""
        self._refresh_runtime_config()
        self.status = "Settings updated in memory. Press S to save."

    def _refresh_runtime_config(self) -> None:
        self.rclone = RcloneRunner(
            self.config.rclone_executable, self.config.rclone_config
        )
        self.browser = BrowserService(self.rclone)
        self.credential_resolver = CredentialResolver(self.config.vaultconfig_dir)

    def _save_settings(self) -> None:
        try:
            save_config(self.config)
        except (OSError, ValueError) as exc:
            self._set_status(f"Could not save settings: {exc}", level="error")
            return
        self._set_status(
            f"Settings saved to {self.config.config_file}", level="success"
        )

    async def _test_rclone_settings(self) -> None:
        runner = RcloneRunner(self.config.rclone_executable, self.config.rclone_config)
        try:
            result = await runner.run("--version", timeout=10)
        except (RcloneError, OSError) as exc:
            self.status = f"rclone test failed: {exc}"
        else:
            if result.returncode:
                detail = result.stderr.strip() or f"exit code {result.returncode}"
                self.status = f"rclone test failed: {detail}"
            else:
                version = next(
                    (
                        line.strip()
                        for line in result.stdout.splitlines()
                        if line.strip()
                    ),
                    "version command succeeded",
                )
                self.status = f"rclone test passed: {version}"
        self.application.invalidate()

    def _render_settings(self, width: int) -> list[tuple[str, str]]:
        sections = (
            (
                "Paths and tools",
                (
                    ("rclone executable", self.config.rclone.executable),
                    (
                        "rclone config",
                        str(self.config.rclone.config_path or "rclone default"),
                    ),
                    ("VaultConfig directory", str(self.config.paths.vaultconfig_dir)),
                    ("Default provisioning", self.config.rclone.provision),
                ),
            ),
            (
                "Interface and safety",
                (
                    ("Show hidden files", self._yes_no(self.config.ui.show_hidden)),
                    (
                        "Confirm before run",
                        self._yes_no(self.config.ui.confirm_before_run),
                    ),
                    (
                        "Confirm destructive sync",
                        self._yes_no(self.config.ui.confirm_destructive_sync),
                    ),
                ),
            ),
        )
        lines: list[tuple[str, str]] = [
            ("class:title", "CloudHopper Settings\n"),
            ("", f"Config directory:\n  {self.config.paths.config_dir}\n\n"),
        ]
        field_index = 0
        for section_index, (section, fields) in enumerate(sections):
            lines.append(("class:title", f"{section}\n"))
            for label, value in fields:
                style = "class:selection" if self.settings_index == field_index else ""
                marker = ">" if self.settings_index == field_index else " "
                lines.append((style, f"{marker} {label}:\n"))
                lines.append(("", f"    {self._truncate(value, width - 8)}\n"))
                field_index += 1
            if section_index == 0:
                lines.append(("", "\n"))
        return lines

    @staticmethod
    def _yes_no(value: bool) -> str:
        return "yes" if value else "no"

    def _open_remote_accounts(self) -> None:
        self.mode = "remote-accounts"
        self.account_delete_confirm = False
        self._load_remote_accounts()
        if not self.remote_accounts:
            self.status = "No accounts. Press A to add a Drime account."

    def _load_remote_accounts(self) -> None:
        try:
            self.remote_accounts = self.remote_store.list()
        except (RemoteRegistryError, OSError):
            self.remote_accounts = []
            self.remote_account_statuses = {}
            self.status = "Remote account registry could not be loaded"
            return
        self.remote_account_statuses = {}
        for account in self.remote_accounts:
            try:
                self.credential_resolver.resolve(account.credential_ref)
            except CredentialResolutionError:
                self.remote_account_statuses[account.id] = "credential unavailable"
            else:
                self.remote_account_statuses[account.id] = "credential available"
        if self.remote_accounts:
            self.remote_account_index %= len(self.remote_accounts)
        else:
            self.remote_account_index = 0

    def _selected_remote_account(self) -> RemoteAccount | None:
        if not self.remote_accounts:
            return None
        self.remote_account_index = min(
            self.remote_account_index, len(self.remote_accounts) - 1
        )
        return self.remote_accounts[self.remote_account_index]

    def _start_remote_account_add(self) -> None:
        self.mode = "remote-account-add"
        self.account_flow = "add"
        self.account_stage = "label"
        self.account_input_field = "label"
        self.account_input = ""
        self.account_label = ""
        self.account_env_name = ""
        self.account_id = ""
        self.account_token = ""
        self.account_passphrase = ""
        self.account_passphrase_confirmation = ""
        self.account_storage = "obfuscated"
        self.status = "Enter a label for this Drime account"

    def _start_remote_account_edit(self) -> None:
        account = self._selected_remote_account()
        if account is None:
            self.status = "Select a remote account first"
            return
        self.mode = "remote-account-add"
        self.account_flow = "edit"
        self.account_stage = "label"
        self.account_input_field = "label"
        self.account_input = account.label
        self.account_label = account.label
        self.account_id = account.id
        self.status = "Edit account label. Credential and account ID stay unchanged."

    def _select_account_storage(
        self, storage: Literal["obfuscated", "encrypted", "environment"]
    ) -> None:
        self.account_storage = storage
        if storage == "environment":
            self.account_stage = "environment"
            self.account_input_field = "env-name"
            self.status = "Enter the environment variable name, not its value"
        else:
            self.account_stage = "token"
            self.account_input_field = "token"
            self.status = "Enter the Drime API token. Input is masked."
        self.account_input = ""

    def _submit_remote_account_input(self) -> None:
        field = self.account_input_field
        value = self.account_input
        if field is None:
            return
        if field == "test-password":
            account = self._selected_remote_account()
            self.account_input_field = None
            self.account_input = ""
            if account is not None:
                self.status = "Testing Drime account..."
                self.application.create_background_task(
                    self._test_remote_account(account, vault_password=value)
                )
            return
        if self.mode != "remote-account-add":
            return
        if field == "label":
            label = value.strip()
            if not label:
                self.status = "Account label cannot be empty"
                return
            if self.account_flow == "edit":
                self._save_remote_account_label(label)
                return
            try:
                existing_ids = {account.id for account in self.remote_store.list()}
            except (RemoteRegistryError, OSError):
                self.status = "Remote account registry could not be loaded"
                return
            base = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "drime"
            account_id = base
            suffix = 2
            while account_id in existing_ids:
                account_id = f"{base}-{suffix}"
                suffix += 1
            self.account_label = label
            self.account_id = account_id
            self.account_input_field = None
            self.account_input = ""
            self.account_stage = "storage"
            self.status = "Choose how the Drime credential is stored"
            return
        if field == "env-name":
            if not value.strip():
                self.status = "Environment variable name cannot be empty"
                return
            self.account_env_name = value.strip()
            self.account_input_field = None
            self.account_input = ""
            self._schedule_new_account_test()
            return
        if field == "token":
            if not value:
                self.status = "Drime API token cannot be empty"
                return
            self.account_token = value
            self.account_input_field = None
            self.account_input = ""
            if self.account_storage == "encrypted":
                self.account_stage = "passphrase"
                self.account_input_field = "passphrase"
                self.status = "Enter a VaultConfig passphrase"
            else:
                self._schedule_new_account_test()
            return
        if field == "passphrase":
            if not value:
                self.status = "VaultConfig passphrase cannot be empty"
                return
            self.account_passphrase = value
            self.account_input_field = "passphrase-confirm"
            self.account_input = ""
            self.account_stage = "passphrase-confirm"
            self.status = "Confirm the VaultConfig passphrase"
            return
        if field == "passphrase-confirm":
            if value != self.account_passphrase:
                self.account_input = ""
                self.status = "VaultConfig passphrases do not match"
                return
            self.account_passphrase_confirmation = value
            self.account_input_field = None
            self.account_input = ""
            self._schedule_new_account_test()

    def _save_remote_account_label(self, label: str) -> None:
        account = self._selected_remote_account()
        if account is None:
            self.status = "Remote account no longer exists"
            return
        try:
            self.remote_store.update(replace(account, label=label))
        except Exception:  # noqa: BLE001
            self.status = "Could not update remote account"
            return
        self.account_input_field = None
        self.account_input = ""
        self.account_flow = None
        self.account_stage = None
        self.mode = "remote-accounts"
        self._load_remote_accounts()
        self.status = f"Updated account label: {label}"

    def _schedule_new_account_test(self) -> None:
        self.account_stage = "testing"
        self.status = "Testing Drime account..."
        self.application.create_background_task(
            self._test_and_save_new_remote_account()
        )

    async def _test_and_save_new_remote_account(self) -> None:
        try:
            credential_store = CredentialStore(self.config.vaultconfig_dir)
            if self.account_storage == "environment":
                reference = credential_store.create_environment_reference(
                    self.account_env_name
                )
                token = self.credential_resolver.resolve(reference)
            else:
                token = self.account_token
            workspace_count = await credential_store.test_drime_token(token)
            if self.account_storage != "environment":
                reference = credential_store.create_drime_vaultconfig(
                    self.account_id,
                    token,
                    password=(
                        self.account_passphrase
                        if self.account_storage == "encrypted"
                        else None
                    ),
                    password_confirmation=(
                        self.account_passphrase_confirmation
                        if self.account_storage == "encrypted"
                        else None
                    ),
                )
            account = RemoteAccount(
                id=self.account_id,
                label=self.account_label,
                provider="drime",
                credential_ref=reference,
            )
            self.remote_store.save(account)
        except Exception:  # noqa: BLE001
            self.status = (
                "Could not add Drime account. Verify credentials and local "
                "configuration."
            )
        else:
            self._load_remote_accounts()
            self.remote_account_index = next(
                index
                for index, saved in enumerate(self.remote_accounts)
                if saved.id == account.id
            )
            self.status = (
                f"Authentication OK. {workspace_count} workspaces available; "
                f"saved {account.label}."
            )
        finally:
            self._clear_remote_account_wizard()
            self.mode = "remote-accounts"
            self.application.invalidate()

    def _clear_remote_account_wizard(self) -> None:
        self.account_input_field = None
        self.account_input = ""
        self.account_flow = None
        self.account_stage = None
        self.account_label = ""
        self.account_env_name = ""
        self.account_id = ""
        self.account_token = ""
        self.account_passphrase = ""
        self.account_passphrase_confirmation = ""

    def _cancel_remote_account_input(self) -> None:
        if self.mode == "remote-account-add":
            self._clear_remote_account_wizard()
            self.mode = "remote-accounts"
            self.status = "Account creation cancelled"
        else:
            self.account_input_field = None
            self.account_input = ""
            self.status = "Account test cancelled"

    def _test_selected_remote_account(self) -> None:
        account = self._selected_remote_account()
        if account is None:
            self.status = "Select a remote account first"
            return
        self.status = "Testing Drime account..."
        self.application.create_background_task(self._test_remote_account(account))

    async def _test_remote_account(
        self, account: RemoteAccount, *, vault_password: str | None = None
    ) -> None:
        credential_store = CredentialStore(self.config.vaultconfig_dir)
        try:
            workspace_count = await credential_store.test_reference(
                account.credential_ref, vault_password=vault_password
            )
        except CredentialResolutionError:
            if vault_password is None and account.credential_ref.startswith(
                "vaultconfig:"
            ):
                self.account_input_field = "test-password"
                self.account_input = ""
                self._set_status(
                    "VaultConfig credential unavailable or locked. "
                    "Enter its passphrase to test.",
                    level="warning",
                )
            else:
                self._set_status(
                    "Account test failed: credential unavailable "
                    "or authentication failed",
                    level="error",
                )
        except Exception:  # noqa: BLE001
            self._set_status(
                "Account test failed: credential unavailable "
                "or authentication failed",
                level="error",
            )
        else:
            self._set_status(
                f"Authentication OK. {workspace_count} workspaces available.",
                level="success",
            )
            self.remote_account_statuses[account.id] = "credential available"
        self.application.invalidate()

    def _delete_selected_remote_account(self) -> None:
        account = self._selected_remote_account()
        self.account_delete_confirm = False
        if account is None:
            return
        try:
            removed = self.remote_store.remove(account.id)
        except Exception:  # noqa: BLE001
            self.status = "Could not remove remote account"
            return
        self._load_remote_accounts()
        self.status = (
            "Removed CloudHopper account record. Stored credentials were not deleted."
            if removed
            else "Remote account no longer exists"
        )

    def _render_remote_accounts(self, width: int) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = [
            ("class:title", "Accounts\n"),
            (
                "class:dim",
                "Drime account references are stored locally; secrets are not.\n\n",
            ),
        ]
        if not self.remote_accounts:
            lines.append(("", "No accounts configured.\n"))
        for index, account in enumerate(self.remote_accounts):
            marker = ">" if index == self.remote_account_index else " "
            state = self.remote_account_statuses.get(
                account.id, "credential unavailable"
            )
            prefix_width = max(0, width - len(state) - 1)
            prefix = self._truncate(
                f"{marker} {account.label}    Drime    ", prefix_width
            )
            state_style = (
                "class:warning"
                if state == "credential unavailable"
                else "class:success"
                if state == "credential available"
                else "class:muted"
            )
            lines.append(("class:selection" if marker == ">" else "", prefix))
            lines.append(
                (state_style, self._truncate(state, width - len(prefix) - 1) + "\n")
            )
        if self.account_delete_confirm:
            lines.append(
                (
                    "class:warning",
                    (
                        "\nRemove account record only? VaultConfig credentials remain. "
                        "Y confirms, Esc cancels.\n"
                    ),
                )
            )
        return lines

    def _render_remote_account_add(self, width: int) -> list[tuple[str, str]]:
        label_value = self.account_label
        lines: list[tuple[str, str]] = [
            ("class:title", "Add Drime Account\n"),
            ("", self._truncate(f"Account label: {label_value}", width - 1) + "\n"),
        ]
        if self.account_stage == "storage":
            lines.extend(
                [
                    ("", "\nCredential storage:\n"),
                    ("", "  [1] VaultConfig, obfuscated\n"),
                    ("", "  [2] VaultConfig, passphrase encrypted\n"),
                    ("", "  [3] Environment variable reference\n"),
                ]
            )
        elif self.account_stage == "environment":
            lines.append(("", "\nEnvironment variable name entry\n"))
        elif self.account_stage == "token":
            lines.append(("", "\nDrime API token entry\n"))
        elif self.account_stage == "passphrase":
            lines.append(("", "\nVaultConfig passphrase entry\n"))
        elif self.account_stage == "passphrase-confirm":
            lines.append(("", "\nConfirm the VaultConfig passphrase\n"))
        elif self.account_stage == "testing":
            lines.append(("", "\nTesting account...\n"))
            lines.append(
                (
                    "class:dim",
                    "The credential is not shown or written to CloudHopper files.\n",
                )
            )
        return lines

    def _build_remote_account_bindings(self) -> KeyBindings:  # noqa: C901
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        account_idle = Condition(
            lambda: self.mode == "remote-accounts"
            and self.account_input_field is None
            and not self.account_delete_confirm
        )
        account_input = Condition(
            lambda: self.mode == "remote-accounts"
            and self.account_input_field is not None
        )
        account_delete = Condition(
            lambda: self.mode == "remote-accounts" and self.account_delete_confirm
        )
        add_input = Condition(
            lambda: self.mode == "remote-account-add"
            and self.account_input_field is not None
        )
        add_idle = Condition(
            lambda: self.mode == "remote-account-add"
            and self.account_input_field is None
            and self.account_stage == "storage"
        )

        @kb.add("escape", filter=add_idle)
        def _account_add_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_remote_account_input()
            event.app.invalidate()

        @kb.add("A", filter=normal)
        def _open_remote_accounts(event) -> None:  # type: ignore[no-untyped-def]
            self._open_remote_accounts()
            event.app.invalidate()

        @kb.add("up", filter=account_idle)
        @kb.add("k", filter=account_idle)
        def _account_up(event) -> None:  # type: ignore[no-untyped-def]
            if self.remote_accounts:
                self.remote_account_index = (self.remote_account_index - 1) % len(
                    self.remote_accounts
                )
            event.app.invalidate()

        @kb.add("down", filter=account_idle)
        @kb.add("j", filter=account_idle)
        def _account_down(event) -> None:  # type: ignore[no-untyped-def]
            if self.remote_accounts:
                self.remote_account_index = (self.remote_account_index + 1) % len(
                    self.remote_accounts
                )
            event.app.invalidate()

        @kb.add("A", filter=account_idle)
        def _account_add(event) -> None:  # type: ignore[no-untyped-def]
            self._start_remote_account_add()
            event.app.invalidate()

        @kb.add("E", filter=account_idle)
        def _account_edit(event) -> None:  # type: ignore[no-untyped-def]
            self._start_remote_account_edit()
            event.app.invalidate()

        @kb.add("T", filter=account_idle)
        def _account_test(event) -> None:  # type: ignore[no-untyped-def]
            self._test_selected_remote_account()
            event.app.invalidate()

        @kb.add("D", filter=account_idle)
        def _account_delete(event) -> None:  # type: ignore[no-untyped-def]
            self.account_delete_confirm = self._selected_remote_account() is not None
            if self.account_delete_confirm:
                self.status = (
                    "Remove only the CloudHopper account record? Y confirms, "
                    "Esc cancels."
                )
            event.app.invalidate()

        @kb.add("Y", filter=account_delete)
        def _account_delete_confirm(event) -> None:  # type: ignore[no-untyped-def]
            self._delete_selected_remote_account()
            event.app.invalidate()

        @kb.add("n", filter=account_delete)
        @kb.add("escape", filter=account_delete)
        def _account_delete_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self.account_delete_confirm = False
            self.status = "Account removal cancelled"
            event.app.invalidate()

        @kb.add("escape", filter=account_idle)
        def _account_back(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        @kb.add("1", filter=add_idle)
        def _account_storage_obfuscated(event) -> None:  # type: ignore[no-untyped-def]
            self._select_account_storage("obfuscated")
            event.app.invalidate()

        @kb.add("2", filter=add_idle)
        def _account_storage_encrypted(event) -> None:  # type: ignore[no-untyped-def]
            self._select_account_storage("encrypted")
            event.app.invalidate()

        @kb.add("3", filter=add_idle)
        def _account_storage_environment(event) -> None:  # type: ignore[no-untyped-def]
            self._select_account_storage("environment")
            event.app.invalidate()

        @kb.add("enter", filter=account_input)
        @kb.add("enter", filter=add_input)
        def _account_input_submit(event) -> None:  # type: ignore[no-untyped-def]
            self._submit_remote_account_input()
            event.app.invalidate()

        @kb.add("escape", filter=account_input)
        @kb.add("escape", filter=add_input)
        def _account_input_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_remote_account_input()
            event.app.invalidate()

        @kb.add("backspace", filter=account_input)
        @kb.add("backspace", filter=add_input)
        def _account_input_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.account_input = self.account_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=account_input)
        @kb.add(Keys.Any, filter=add_input)
        def _account_input_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.account_input += event.data
                event.app.invalidate()

        return kb

    def _build_backup_builder_bindings(self) -> KeyBindings:  # noqa: C901
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        builder_mode = Condition(lambda: self.mode == "backup-builder")
        builder_input = Condition(
            lambda: self.mode == "backup-builder"
            and self.backup_builder is not None
            and (
                self.backup_builder.stage is BackupBuilderStage.CREDENTIAL
                or self.backup_builder_path_input
            )
        )
        builder_active = Condition(
            lambda: builder_mode()
            and not builder_input()
            and not self.backup_plan_loading
            and not self.backup_run_loading
        )

        @kb.add("P", filter=normal)
        def _plan_loaded_job(event) -> None:  # type: ignore[no-untyped-def]
            if self.loaded_job_profile is None:
                self.status = "Load a portable job first"
            elif self.backup_plan_loading or self.backup_run_loading:
                return
            else:
                self.mode = "job-plan"
                self.backup_plan = None
                self.backup_result = None
                self.job_delete_confirm = False
                self.job_run_confirm = False
                self.backup_plan_loading = True
                self.status = "Calculating portable job plan. No files are changed."
                event.app.create_background_task(self._create_loaded_job_plan())
            event.app.invalidate()

        job_plan_ready = Condition(
            lambda: self.mode == "job-plan"
            and not self.backup_plan_loading
            and not self.backup_run_loading
        )
        job_plan_idle = Condition(
            lambda: job_plan_ready()
            and not self.job_delete_confirm
            and not self.job_run_confirm
        )
        job_delete_confirmation = Condition(
            lambda: job_plan_ready() and self.job_delete_confirm
        )
        job_run_confirmation = Condition(
            lambda: job_plan_ready() and self.job_run_confirm
        )

        @kb.add("P", filter=job_plan_idle)
        def _replan_loaded_job(event) -> None:  # type: ignore[no-untyped-def]
            self.backup_plan = None
            self.backup_result = None
            self.job_delete_confirm = False
            self.job_run_confirm = False
            self.backup_plan_loading = True
            self.status = "Recalculating portable job plan. No files are changed."
            event.app.create_background_task(self._create_loaded_job_plan())
            event.app.invalidate()

        @kb.add("R", filter=job_plan_idle)
        def _run_loaded_job(event) -> None:  # type: ignore[no-untyped-def]
            self._request_loaded_job_run()
            event.app.invalidate()

        @kb.add("Y", filter=job_delete_confirmation)
        def _confirm_job_deletions(event) -> None:  # type: ignore[no-untyped-def]
            self._confirm_loaded_job_deletions()
            event.app.invalidate()

        @kb.add("n", filter=job_delete_confirmation)
        def _cancel_job_deletions(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_loaded_job_deletions()
            event.app.invalidate()

        @kb.add("Y", filter=job_run_confirmation)
        def _confirm_job_run(event) -> None:  # type: ignore[no-untyped-def]
            self._confirm_loaded_job_run()
            event.app.invalidate()

        @kb.add("n", filter=job_run_confirmation)
        def _cancel_job_run(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_loaded_job_run()
            event.app.invalidate()

        @kb.add("escape", filter=job_plan_ready)
        def _job_plan_back(event) -> None:  # type: ignore[no-untyped-def]
            if self.job_delete_confirm:
                self._cancel_loaded_job_deletions()
            elif self.job_run_confirm:
                self._cancel_loaded_job_run()
            else:
                self.mode = None
            event.app.invalidate()

        @kb.add("escape", filter=builder_mode)
        def _builder_back(event) -> None:  # type: ignore[no-untyped-def]
            if self.backup_run_loading:
                return
            builder = self.backup_builder
            if self.backup_builder_path_input or (
                builder is not None
                and builder.stage is BackupBuilderStage.CREDENTIAL
                and self.backup_builder_input
            ):
                self.backup_builder_input = ""
                self.backup_builder_path_input = False
            elif builder is not None:
                if builder.stage is BackupBuilderStage.SOURCE:
                    self.mode = None
                    self.backup_builder = None
                else:
                    builder.back()
            event.app.invalidate()

        @kb.add("up", filter=builder_active)
        @kb.add("k", filter=builder_active)
        def _builder_up(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            if builder.stage is BackupBuilderStage.WORKSPACE and builder.workspace_refs:
                builder.workspace_index = max(0, builder.workspace_index - 1)
            elif (
                builder.stage is BackupBuilderStage.DESTINATION
                and builder.folder_entries
            ):
                builder.folder_index = max(0, builder.folder_index - 1)
            event.app.invalidate()

        @kb.add("down", filter=builder_active)
        @kb.add("j", filter=builder_active)
        def _builder_down(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            if builder.stage is BackupBuilderStage.WORKSPACE and builder.workspace_refs:
                builder.workspace_index = min(
                    len(builder.workspace_refs) - 1, builder.workspace_index + 1
                )
            elif (
                builder.stage is BackupBuilderStage.DESTINATION
                and builder.folder_entries
            ):
                builder.folder_index = min(
                    len(builder.folder_entries) - 1, builder.folder_index + 1
                )
            event.app.invalidate()

        @kb.add("r", filter=builder_active)
        def _builder_refresh(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            if builder.stage is BackupBuilderStage.WORKSPACE:
                event.app.create_background_task(self._refresh_builder_workspaces())
            elif builder.stage is BackupBuilderStage.DESTINATION:
                event.app.create_background_task(self._refresh_builder_folders())

        @kb.add("R", filter=builder_active)
        def _run_backup_plan(event) -> None:  # type: ignore[no-untyped-def]
            if (
                self.backup_builder is not None
                and self.backup_builder.stage is BackupBuilderStage.PLAN
            ):
                event.app.create_background_task(self._execute_backup_plan())
            event.app.invalidate()

        @kb.add("enter", filter=builder_mode)
        def _builder_enter(event) -> None:  # type: ignore[no-untyped-def]
            if self.backup_run_loading or self.backup_plan_loading:
                return
            builder = self.backup_builder
            if builder is None:
                return
            if self.backup_builder_path_input:
                self.backup_builder_path_input = False
                event.app.create_background_task(self._preview_builder_path())
                event.app.invalidate()
                return
            try:
                if builder.stage in {
                    BackupBuilderStage.SOURCE,
                    BackupBuilderStage.PROVIDER,
                }:
                    builder.advance()
                elif builder.stage is BackupBuilderStage.CREDENTIAL:
                    builder.credential_ref = self.backup_builder_input.strip()
                    event.app.create_background_task(self._connect_backup_builder())
                elif builder.stage is BackupBuilderStage.WORKSPACE:
                    builder.advance()
                    event.app.create_background_task(self._refresh_builder_folders())
                elif builder.stage is BackupBuilderStage.DESTINATION:
                    event.app.create_background_task(self._enter_builder_folder())
                elif builder.stage is BackupBuilderStage.EXCLUSIONS:
                    builder.advance()
                elif builder.stage is BackupBuilderStage.REVIEW:
                    self.backup_plan_loading = True
                    self.backup_plan = None
                    self.backup_result = None
                    event.app.create_background_task(self._create_backup_plan())
                self.status = (
                    "Calculating backup plan..."
                    if self.backup_plan_loading
                    else f"Backup builder: {builder.stage.value}"
                )
            except BackupBuilderError as exc:
                self.status = str(exc)
            event.app.invalidate()

        @kb.add("s", filter=builder_active)
        def _builder_select(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is None:
                return
            try:
                if builder.stage is BackupBuilderStage.PLAN:
                    self._save_reviewed_backup_job()
                else:
                    if builder.stage is BackupBuilderStage.SOURCE:
                        builder.advance()
                    elif builder.stage is BackupBuilderStage.DESTINATION:
                        builder.select_current_destination()
                    self.status = f"Backup builder: {builder.stage.value}"
            except BackupBuilderError as exc:
                self.status = str(exc)
            event.app.invalidate()

        @kb.add("h", filter=builder_active)
        @kb.add("backspace", filter=builder_active)
        def _builder_parent(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.DESTINATION:
                event.app.create_background_task(self._builder_parent_folder())
            event.app.invalidate()

        @kb.add("p", filter=builder_active)
        def _builder_path_input(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.DESTINATION:
                self.backup_builder_input = builder.current_folder_path
                self.backup_builder_path_input = True
            event.app.invalidate()

        @kb.add("n", filter=builder_active)
        def _builder_new_folder(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.DESTINATION:
                path = builder.current_folder_path
                self.backup_builder_input = f"{path}/" if path else ""
                self.backup_builder_path_input = True
            event.app.invalidate()

        @kb.add("e", filter=builder_active)
        def _builder_exclusions(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None and builder.stage is BackupBuilderStage.PLAN:
                builder.stage = BackupBuilderStage.EXCLUSIONS
                self.backup_plan = None
                self.backup_result = None
            if builder is not None and builder.stage is BackupBuilderStage.EXCLUSIONS:
                self.exclusion_loading = True
                event.app.create_background_task(self._open_builder_exclusions())
            event.app.invalidate()

        @kb.add("backspace", filter=builder_input)
        def _builder_input_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.backup_builder_input = self.backup_builder_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=builder_input)
        def _builder_input_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.backup_builder_input += event.data
                event.app.invalidate()

        return kb

    def _build_job_library_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        library_idle = Condition(
            lambda: self.mode == "job-library" and self.job_library_input_mode is None
        )
        library_input = Condition(
            lambda: (
                self.mode == "job-library" and self.job_library_input_mode is not None
            )
        )

        @kb.add("J", filter=normal)
        def _open_job_library(event) -> None:  # type: ignore[no-untyped-def]
            self._refresh_saved_jobs()
            self.mode = "job-library"
            self.status = f"Loaded {len(self.saved_jobs)} saved jobs"
            event.app.invalidate()

        @kb.add("up", filter=library_idle)
        @kb.add("k", filter=library_idle)
        def _saved_job_up(event) -> None:  # type: ignore[no-untyped-def]
            self.saved_job_index = max(0, self.saved_job_index - 1)
            event.app.invalidate()

        @kb.add("down", filter=library_idle)
        @kb.add("j", filter=library_idle)
        def _saved_job_down(event) -> None:  # type: ignore[no-untyped-def]
            self.saved_job_index = min(
                max(0, len(self.saved_jobs) - 1), self.saved_job_index + 1
            )
            event.app.invalidate()

        @kb.add("enter", filter=library_idle)
        def _load_selected_job(event) -> None:  # type: ignore[no-untyped-def]
            self._load_selected_saved_job()
            if self.loaded_job_profile is not None:
                for pane in (self.left, self.right):
                    if isinstance(pane.endpoint, (LocalEndpoint, RcloneEndpoint)):
                        event.app.create_background_task(self._load(pane))
            event.app.invalidate()

        @kb.add("i", filter=library_idle)
        def _begin_job_import(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input_mode = "import"
            self.job_library_input = ""
            self.status = "Enter a TOML file path to import"
            event.app.invalidate()

        @kb.add("e", filter=library_idle)
        def _begin_job_export(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input_mode = "export"
            self.job_library_input = ""
            self.status = "Enter a path for the exported TOML profile"
            event.app.invalidate()

        @kb.add("E", filter=library_idle)
        def _edit_saved_job(event) -> None:  # type: ignore[no-untyped-def]
            self._edit_selected_saved_job()
            event.app.invalidate()

        @kb.add("d", filter=library_idle)
        def _remove_saved_job(event) -> None:  # type: ignore[no-untyped-def]
            self._remove_selected_saved_job()
            event.app.invalidate()

        @kb.add("r", filter=library_idle)
        def _revalidate_saved_job(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._revalidate_selected_saved_job())

        @kb.add("escape", filter=library_idle)
        def _close_job_library(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        @kb.add("enter", filter=library_input)
        def _submit_job_library_input(event) -> None:  # type: ignore[no-untyped-def]
            input_mode = self.job_library_input_mode
            path = Path(self.job_library_input).expanduser()
            self.job_library_input_mode = None
            self.job_library_input = ""
            if input_mode == "import":
                self._import_saved_job(path)
            elif input_mode == "export":
                self._export_selected_saved_job(path)
            event.app.invalidate()

        @kb.add("escape", filter=library_input)
        def _cancel_job_library_input(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input_mode = None
            self.job_library_input = ""
            self.status = "Job library input cancelled"
            event.app.invalidate()

        @kb.add("backspace", filter=library_input)
        def _job_library_input_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.job_library_input = self.job_library_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=library_input)
        def _job_library_input_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.job_library_input += event.data
                event.app.invalidate()

        return kb

    def _save_reviewed_backup_job(self) -> None:
        plan = self.backup_plan
        if plan is None:
            self.status = "No backup plan is ready to save"
            return
        try:
            path = self.profile_store.save(plan.profile)
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not save backup profile: {exc}"
            return
        self._refresh_saved_jobs()
        self.status = f"Saved backup profile to {path}"

    def _refresh_saved_jobs(self) -> None:
        self._load_remote_accounts()
        self.saved_jobs = self.job_store.list(accounts=self.remote_accounts)
        self.saved_job_index = min(
            self.saved_job_index, max(0, len(self.saved_jobs) - 1)
        )

    def _selected_saved_job(self) -> StoredJobSummary | None:
        if not self.saved_jobs:
            return None
        self.saved_job_index = min(self.saved_job_index, len(self.saved_jobs) - 1)
        return self.saved_jobs[self.saved_job_index]

    def _legacy_saved_profile(self, path: Path) -> BackupProfile | None:
        try:
            return self.profile_store.load(path)
        except ProfileValidationError:
            return None

    def _load_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        self.loaded_job_profile = None
        if summary is None:
            self.status = "No saved jobs"
            return
        try:
            legacy_profile = self._legacy_saved_profile(summary.path)
            if legacy_profile is not None and not summary.needs_rebind:
                self.backup_builder = BackupBuilder.from_profile(legacy_profile)
                self.backup_plan = None
                self.backup_result = None
                self.mode = "backup-builder"
                self.status = (
                    f"Loaded {legacy_profile.name}. Review it before running; "
                    "no transfer started"
                )
                return
            profile = self.job_store.load(summary.path, accounts=self.remote_accounts)
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not load saved job: {exc}"
            return
        self.loaded_job_profile = profile
        self.backup_builder = None
        self.backup_plan = None
        self.backup_result = None
        self._restore_job_panes(profile)
        self.active_index = 0 if profile.operation.source_side == "left" else 1
        self.mode = None
        self.status = (
            f"Loaded {profile.name}. {self._job_readiness(profile)} "
            "No transfer started. Press P to plan."
        )

    def _edit_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "No saved jobs to edit"
            return
        self._load_remote_accounts()
        try:
            profile = self.job_store.load(summary.path, accounts=self.remote_accounts)
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not edit saved job: {exc}"
            return
        self.loaded_job_profile = profile
        self._restore_job_panes(profile)
        self.job_builder = JobBuilder(
            profile.left,
            profile.right,
            profile_id=profile.profile_id,
            name=profile.name,
            operation=profile.operation,
            exclude_rules=list(profile.filters.exclude),
            comparison=profile.comparison,
            transfers=profile.rclone.transfers,
            checkers=profile.rclone.checkers,
        )
        self.editing_job_path = summary.path
        self.job_builder_index = 0
        self.job_builder_input_field = "name"
        self.job_builder_input = profile.name
        self.mode = "job-builder"
        self.status = f"Editing {profile.name}. S saves changes."

    def _restore_job_panes(self, profile: JobProfile) -> None:
        for side, endpoint in (("left", profile.left), ("right", profile.right)):
            pane = self.left if side == "left" else self.right
            if isinstance(endpoint, LocalEndpoint):
                self._set_pane_endpoint(pane, endpoint, Location.local(endpoint.path))
            elif isinstance(endpoint, RcloneEndpoint):
                self._set_pane_endpoint(
                    pane,
                    endpoint,
                    Location.remote_path(endpoint.remote, endpoint.path),
                )
            elif isinstance(endpoint, DrimeEndpoint):
                account = next(
                    (
                        item
                        for item in self.remote_accounts
                        if item.id == endpoint.account_id
                    ),
                    None,
                )
                remote = (
                    account.rclone_name
                    if account is not None and account.rclone_name
                    else RcloneRemoteProvisioner.remote_name(endpoint.account_id)
                )
                self._set_pane_endpoint(
                    pane,
                    endpoint,
                    Location.remote_path(remote, endpoint.path),
                )
            else:
                pane.endpoint = endpoint
                pane.entries = []
                pane.cursor = 0
                pane.marked.clear()
                pane.rclone_env = None
                pane.error = None

    def _job_readiness(self, profile: JobProfile) -> str:
        for side, endpoint in (("left", profile.left), ("right", profile.right)):
            label = side.title()
            if isinstance(endpoint, UnboundLegacyDrimeEndpoint):
                return (
                    f"{label} endpoint needs rebinding. "
                    "Select that pane and press E."
                )
            if isinstance(endpoint, LocalEndpoint) and not endpoint.path.is_dir():
                is_creatable_destination = (
                    side == profile.operation.destination_side
                    and profile.operation.create_destination
                    and endpoint.path.parent.is_dir()
                )
                if not is_creatable_destination:
                    return (
                        f"{label} directory is unavailable: {endpoint.path}. "
                        "Select that pane and press E to choose a replacement."
                    )
            if (
                isinstance(endpoint, RcloneEndpoint)
                and self.known_remotes
                and endpoint.remote not in self.known_remotes
            ):
                return (
                    f"{label} rclone remote {endpoint.remote!r} is unavailable. "
                    "Select that pane and press E to reconfigure it."
                )
            if isinstance(endpoint, DrimeEndpoint):
                pane = self.left if side == "left" else self.right
                if pane.endpoint == endpoint and pane.rclone_env is not None:
                    continue
                account = next(
                    (
                        item
                        for item in self.remote_accounts
                        if item.id == endpoint.account_id
                    ),
                    None,
                )
                if account is None:
                    return (
                        f"{label} Drime account {endpoint.account_id!r} is missing. "
                        "Press A to add it, then E to reconfigure the endpoint."
                    )
                try:
                    self.credential_resolver.resolve(account.credential_ref)
                except CredentialResolutionError:
                    return (
                        f"{label} Drime credentials are unavailable. Press A to update "
                        "the account, then E to reconnect the endpoint."
                    )
        return "Both endpoints are ready for review."

    def _import_saved_job(self, source: Path) -> None:
        self._load_remote_accounts()
        try:
            profile = self.job_store.import_file(source, accounts=self.remote_accounts)
            if any(
                isinstance(endpoint, UnboundLegacyDrimeEndpoint)
                for endpoint in (profile.left, profile.right)
            ):
                legacy_profile = self.profile_store.import_file(source)
                destination = self.profile_store.save(legacy_profile)
            else:
                destination = self.job_store.save(profile)
        except (OSError, FileExistsError, ProfileValidationError) as exc:
            self.status = f"Could not import job: {exc}"
            return
        self._refresh_saved_jobs()
        self.status = f"Imported {profile.name} to {destination}; it was not run"

    def _export_selected_saved_job(self, target: Path) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "Select a saved job to export"
            return
        try:
            legacy_profile = self._legacy_saved_profile(summary.path)
            if legacy_profile is not None:
                destination = self.profile_store.export_file(legacy_profile, target)
                name = legacy_profile.name
            else:
                profile = self.job_store.load(
                    summary.path, accounts=self.remote_accounts
                )
                destination = self.job_store.export_file(profile, target)
                name = profile.name
        except (OSError, FileExistsError, ProfileValidationError) as exc:
            self.status = f"Could not export job: {exc}"
            return
        self.status = f"Exported {name} to {destination}"

    def _remove_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "Select a saved job to remove"
            return
        try:
            summary.path.unlink()
        except OSError as exc:
            self.status = f"Could not remove local profile: {exc}"
            return
        self._refresh_saved_jobs()
        self.status = (
            f"Removed local profile {summary.path.name}; " "remote data was not changed"
        )

    async def _revalidate_selected_saved_job(self) -> None:
        summary = self._selected_saved_job()
        if summary is None:
            self.status = "Select a saved job to revalidate"
            return
        try:
            legacy_profile = self._legacy_saved_profile(summary.path)
            if legacy_profile is None:
                profile = self.job_store.load(
                    summary.path, accounts=self.remote_accounts
                )
                readiness = self._job_readiness(profile)
                if readiness == "Both endpoints are ready for review.":
                    self.status = f"Revalidated {profile.name}; nothing was changed"
                else:
                    self.status = f"Job {profile.name}: {readiness}"
                self.application.invalidate()
                return
        except (OSError, ProfileValidationError) as exc:
            self.status = f"Could not read saved job: {exc}"
            self.application.invalidate()
            return
        profile = legacy_profile
        if not profile.source.path.is_dir():
            self.status = f"Source directory is unavailable: {profile.source.path}"
            self.application.invalidate()
            return
        try:
            token = self.credential_resolver.resolve(profile.destination.credential_ref)
            service = DrimeService(token)
            workspaces = await service.list_workspaces()
            if not any(
                workspace.id == profile.destination.workspace_id
                for workspace in workspaces
            ):
                self.status = "Saved Drime workspace is unavailable"
            elif (
                await service.resolve_folder(
                    profile.destination.workspace_id, profile.destination.path
                )
                is None
            ):
                self.status = (
                    "Saved destination folder is unavailable; "
                    "review before creating it"
                )
            else:
                self.status = f"Revalidated {profile.name}; nothing was changed"
        except (CredentialResolutionError, DrimeServiceError) as exc:
            self.status = f"Could not revalidate saved job: {exc}"
        self.application.invalidate()

    def _render_job_library(self, width: int) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        if not self.saved_jobs:
            lines.append(("class:dim", " No saved jobs\n"))
        for index, summary in enumerate(self.saved_jobs):
            marker = ">" if index == self.saved_job_index else " "
            style = "class:selection" if index == self.saved_job_index else ""
            lines.append(
                (style, self._truncate(f"{marker} {summary.name}", width - 2) + "\n")
            )
            if summary.error is not None:
                detail = f"    Invalid job: {summary.error}"
                lines.append(
                    ("class:warning", self._truncate(detail, width - 2) + "\n")
                )
                continue
            legacy_profile = self._legacy_saved_profile(summary.path)
            if legacy_profile is not None:
                details = (
                    f"    Source: {legacy_profile.source.path}",
                    f"    Destination: Drime:{legacy_profile.destination.path}",
                )
            else:
                try:
                    profile = self.job_store.load(
                        summary.path, accounts=self.remote_accounts
                    )
                except (OSError, ProfileValidationError) as exc:
                    lines.append(
                        (
                            "class:warning",
                            self._truncate(f"    Invalid job: {exc}", width - 2) + "\n",
                        )
                    )
                    continue
                details = (
                    f"    Left: {self._format_job_endpoint(profile.left)}",
                    f"    Right: {self._format_job_endpoint(profile.right)}",
                )
            for detail in details:
                lines.append(("class:dim", self._truncate(detail, width - 2) + "\n"))
            if summary.needs_rebind:
                lines.append(("class:warning", "    Endpoint rebind required\n"))
        return lines

    async def _connect_backup_builder(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            await builder.connect_credential(self.credential_resolver)
        except (
            CredentialResolutionError,
            DrimeServiceError,
            BackupBuilderError,
        ) as exc:
            self.status = f"Could not resolve Drime credential: {exc}"
        else:
            self.backup_builder_input = ""
            self.status = f"Loaded {len(builder.workspace_refs)} Drime workspaces"
        self.application.invalidate()

    async def _refresh_builder_workspaces(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            await builder.refresh_workspaces()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not refresh Drime workspaces: {exc}"
        else:
            self.status = f"Loaded {len(builder.workspace_refs)} Drime workspaces"
        self.application.invalidate()

    async def _refresh_builder_folders(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            await builder.refresh_folders()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not browse Drime folders: {exc}"
        else:
            self.status = (
                f"Workspace: {builder.workspace.name}; "
                f"Path: /{builder.current_folder_path}"
            )
        self.application.invalidate()

    async def _enter_builder_folder(self) -> None:
        if self.backup_builder is None:
            return
        try:
            await self.backup_builder.enter_selected_folder()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not open Drime folder: {exc}"
        else:
            self.status = f"Path: /{self.backup_builder.current_folder_path}"
        self.application.invalidate()

    async def _builder_parent_folder(self) -> None:
        if self.backup_builder is None:
            return
        try:
            await self.backup_builder.go_parent_folder()
        except (DrimeServiceError, BackupBuilderError) as exc:
            self.status = f"Could not open Drime parent: {exc}"
        else:
            self.status = f"Path: /{self.backup_builder.current_folder_path}"
        self.application.invalidate()

    async def _preview_builder_path(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            missing = await builder.preview_destination(self.backup_builder_input)
        except (DrimeServiceError, BackupBuilderError, ProfileValidationError) as exc:
            self.status = f"Invalid Drime path: {exc}"
        else:
            self.status = (
                "Will create: /" + ", /".join(missing)
                if missing
                else f"Destination exists: /{builder.destination_path}"
            )
        self.backup_builder_input = ""
        self.application.invalidate()

    async def _open_builder_exclusions(self) -> None:
        builder = self.backup_builder
        if builder is None:
            return
        try:
            self.exclusion_editor = await builder.setup_exclusions()
        except SourceScanError as exc:
            self.status = str(exc)
        else:
            self.mode = "exclusions"
            self.status = "Toggle exclusions, then Esc to return to the job builder"
        finally:
            self.exclusion_loading = False
            self.application.invalidate()

    async def _create_backup_plan(self) -> None:
        builder = self.backup_builder
        if builder is None:
            self.backup_plan_loading = False
            return
        try:
            profile = builder.build_profile()
            plan = await BackupPlanner(builder.drime_service).plan(profile)
        except (
            CloudHopperError,
            BackupBuilderError,
            ProfileValidationError,
            SourceScanError,
        ) as exc:
            self.status = f"Could not build backup plan: {exc}"
        else:
            self.backup_plan = plan
            self.backup_result = None
            builder.destination_create_segments = plan.destination_create_segments
            builder.stage = BackupBuilderStage.PLAN
            self.status = (
                "Review blocked: conflicts or scan issues"
                if not plan.can_run
                else "Review ready. Press R to run. delete 0 files"
            )
        finally:
            self.backup_plan_loading = False
            self.application.invalidate()

    def _loaded_job_account_and_token(
        self, profile: JobProfile
    ) -> tuple[RemoteAccount, str, DrimeEndpoint]:
        if not isinstance(profile.source_endpoint, LocalEndpoint) or not isinstance(
            profile.destination_endpoint, DrimeEndpoint
        ):
            raise ProfileValidationError(
                "TUI planning requires a local source and Drime destination"
            )
        account = self.remote_store.get(profile.destination_endpoint.account_id)
        if account is None:
            raise RemoteRegistryError(
                f"Drime account {profile.destination_endpoint.account_id!r} is missing"
            )
        token = self.resolved_remote_tokens.get(account.id)
        if token is None:
            token = self.credential_resolver.resolve(account.credential_ref)
        return account, token, profile.destination_endpoint

    def _request_loaded_job_run(self) -> None:
        plan = self.backup_plan
        if plan is None:
            self._set_status(
                "Calculate a plan before running this job", level="warning"
            )
        elif not plan.can_run:
            self._set_status(
                "Run blocked: resolve conflicts or incomplete scan issues",
                level="error",
            )
        elif plan.deletion_candidates:
            self.job_delete_confirm = True
            self._set_status(
                f"Sync will move {len(plan.deletion_candidates)} reviewed files to "
                "Drime trash. Y confirms; n cancels.",
                level="warning",
            )
        elif (
            self.loaded_job_profile is not None
            and self.loaded_job_profile.operation.mode == "sync"
            and self.config.ui.confirm_destructive_sync
        ):
            self.job_run_confirm = True
            self._set_status(
                "Run this sync plan? Y confirms; n cancels.", level="warning"
            )
        elif self.config.ui.confirm_before_run:
            self.job_run_confirm = True
            self._set_status(
                "Run the reviewed plan? Y confirms; n cancels.", level="warning"
            )
        else:
            self.application.create_background_task(self._execute_loaded_job())

    def _confirm_loaded_job_deletions(self) -> None:
        if self.job_delete_confirm:
            self.job_delete_confirm = False
            self.application.create_background_task(self._execute_loaded_job())

    def _cancel_loaded_job_deletions(self) -> None:
        self.job_delete_confirm = False
        self.status = "Sync deletion cancelled; no files were changed"

    def _confirm_loaded_job_run(self) -> None:
        if self.job_run_confirm:
            self.job_run_confirm = False
            self.application.create_background_task(self._execute_loaded_job())

    def _cancel_loaded_job_run(self) -> None:
        self.job_run_confirm = False
        self.status = "Run cancelled; no files were changed"

    async def _prepare_loaded_job_endpoint(
        self,
        profile: JobProfile,
        account: RemoteAccount,
        endpoint: DrimeEndpoint,
        token: str,
    ) -> str | None:
        provision = account.provision or self.config.rclone.provision
        remote = await RcloneRemoteProvisioner(self.rclone).provision_endpoint(
            endpoint, token, provision=provision
        )
        pane = self.left if profile.operation.destination_side == "left" else self.right
        self._set_pane_endpoint(
            pane,
            endpoint,
            Location.remote_path(remote.name, endpoint.path),
            rclone_env=remote.extra_env,
        )
        self.resolved_remote_tokens[account.id] = token
        return remote.warning

    async def _create_loaded_job_plan(self) -> None:
        profile = self.loaded_job_profile
        if profile is None:
            self.status = "No portable job is loaded"
            self.backup_plan_loading = False
            self.application.invalidate()
            return
        try:
            account, token, endpoint = self._loaded_job_account_and_token(profile)
            warning = await self._prepare_loaded_job_endpoint(
                profile, account, endpoint, token
            )
            service = self.drime_service_factory(token)
            plan = await BackupPlanner(service).plan(
                profile,
                provision=account.provision or self.config.rclone.provision,
            )
        except (
            CloudHopperError,
            CredentialResolutionError,
            ProfileValidationError,
            RemoteRegistryError,
            OSError,
        ) as exc:
            self._set_status(f"Could not plan portable job: {exc}", level="error")
        else:
            self.backup_plan = plan
            self.backup_result = None
            message = (
                f"Plan ready. Press R to run. Delete candidates: "
                f"{len(plan.deletion_candidates)}"
            )
            if warning:
                message += f" ({warning})"
            self._set_status(
                message,
                level="warning" if warning else "success",
            )
            if warning:
                self.status += f" ({warning})"
        finally:
            self.backup_plan_loading = False
            self.application.invalidate()

    async def _execute_loaded_job(self) -> None:
        profile = self.loaded_job_profile
        plan = self.backup_plan
        if profile is None or plan is None:
            self.status = "No portable job plan is ready"
            self.application.invalidate()
            return
        if not plan.can_run:
            self.status = "Run blocked: resolve conflicts or incomplete scan issues"
            self.application.invalidate()
            return
        self.backup_run_loading = True
        self.backup_result = None
        self.status = "Running portable job..."
        self.application.invalidate()
        try:
            account, token, endpoint = self._loaded_job_account_and_token(profile)
            await self._prepare_loaded_job_endpoint(profile, account, endpoint, token)
            executor = BackupExecutor(
                self.drime_service_factory(token),
                self.rclone,
                credential_resolver=self.credential_resolver,
                remote_store=self.remote_store,
            )
            result = await executor.execute(
                plan,
                create_destination=profile.operation.create_destination,
                resolved_token=token,
                account_id=account.id,
                confirm_deletions=True,
                on_event=self._on_backup_event,
            )
        except (
            CloudHopperError,
            CredentialResolutionError,
            ProfileValidationError,
            RemoteRegistryError,
            OSError,
        ) as exc:
            self.status = f"Portable job failed: {exc}"
        else:
            self.backup_result = result
            self.status = f"Portable job {result.status}"
            if result.warnings:
                self.status += f" ({len(result.warnings)} warning(s))"
        finally:
            self.backup_run_loading = False
            self.application.invalidate()

    async def _execute_backup_plan(self) -> None:
        builder = self.backup_builder
        plan = self.backup_plan
        if builder is None or plan is None:
            self.status = "No backup plan is ready"
            self.application.invalidate()
            return
        if not plan.can_run:
            self.status = "Run blocked: resolve conflicts or incomplete scan issues"
            self.application.invalidate()
            return
        if builder.resolved_token is None:
            self.status = "Resolve the Drime credential again before running"
            self.application.invalidate()
            return

        self.backup_run_loading = True
        builder.stage = BackupBuilderStage.RUN
        self.backup_result = None
        self.application.invalidate()
        try:
            account = self.remote_store.find_by_credential_ref(builder.credential_ref)
            executor = BackupExecutor(
                builder.drime_service,
                self.rclone,
                credential_resolver=self.credential_resolver,
                remote_store=self.remote_store,
            )
            result = await executor.execute(
                plan,
                create_destination=True,
                resolved_token=builder.resolved_token,
                account_id=account.id if account is not None else None,
                on_event=self._on_backup_event,
            )
        except (
            CloudHopperError,
            BackupBuilderError,
            ProfileValidationError,
            RemoteRegistryError,
            OSError,
        ) as exc:
            self.status = f"Backup failed: {exc}"
        else:
            self.backup_result = result
            self.status = f"Backup {result.status}"
            if result.warnings:
                self.status += f" ({len(result.warnings)} warning(s))"
        finally:
            self.backup_run_loading = False
            self.application.invalidate()

    def _on_backup_event(self, event: BackupEvent) -> None:
        details = event.message
        if event.completed_files is not None and event.total_files is not None:
            details += f" ({event.completed_files}/{event.total_files} files)"
        if event.completed_bytes is not None and event.total_bytes is not None:
            details += (
                f" ({self._human_size(event.completed_bytes)} / "
                f"{self._human_size(event.total_bytes)})"
            )
        self.status = f"{event.phase.value}: {details}"
        self.application.invalidate()

    def _start_endpoint_selection(self) -> None:
        self.mode = "endpoint-select"
        self.endpoint_stage = "type"
        self.endpoint_index = 0
        self.endpoint_input_field = None
        self.endpoint_input = ""
        self.endpoint_target_side = "left" if self.active_index == 0 else "right"
        self.endpoint_remotes = []
        self.endpoint_remote = None
        self.endpoint_accounts = []
        self.endpoint_account = None
        self.endpoint_builder = None
        self.status = (
            f"Choose an endpoint type for the {self.endpoint_target_side} pane"
        )

    def _cancel_endpoint_selection(self) -> None:
        self.mode = None
        self._clear_endpoint_selection()
        self.status = "Endpoint selection cancelled"

    def _clear_endpoint_selection(self) -> None:
        self.endpoint_stage = None
        self.endpoint_index = 0
        self.endpoint_input_field = None
        self.endpoint_input = ""
        self.endpoint_remotes = []
        self.endpoint_remote = None
        self.endpoint_accounts = []
        self.endpoint_account = None
        self.endpoint_builder = None

    def _cancel_endpoint_input(self) -> None:
        if self.endpoint_input_field == "vault-password":
            self.endpoint_input_field = None
            self.endpoint_input = ""
            self.endpoint_stage = "account-list"
            self.status = "VaultConfig unlock cancelled"
        else:
            self._cancel_endpoint_selection()

    def _move_endpoint_selection(self, amount: int) -> None:
        if self.endpoint_stage == "type":
            count = 3
        elif self.endpoint_stage == "rclone-list":
            count = len(self.endpoint_remotes)
        elif self.endpoint_stage == "account-list":
            count = len(self.endpoint_accounts)
        elif self.endpoint_stage == "workspace-list" and self.endpoint_builder:
            count = len(self.endpoint_builder.workspace_refs)
        elif self.endpoint_stage == "folder-list" and self.endpoint_builder:
            count = len(self.endpoint_builder.folder_entries)
        else:
            count = 0
        if count:
            self.endpoint_index = (self.endpoint_index + amount) % count
        else:
            self.endpoint_index = 0

    def _endpoint_enter_selected(self) -> None:
        if self.endpoint_stage == "type":
            if self.endpoint_index == 0:
                pane = self.active
                current = (
                    pane.location.path
                    if pane.location.kind == "local"
                    else str(Path.cwd())
                )
                self.endpoint_stage = "local-path"
                self.endpoint_input_field = "local-path"
                self.endpoint_input = current
                self.status = "Enter a local directory path"
            elif self.endpoint_index == 1:
                self.endpoint_stage = "rclone-loading"
                self.status = "Loading configured rclone remotes..."
                self.application.create_background_task(self._load_endpoint_remotes())
            else:
                try:
                    self.endpoint_accounts = self.remote_store.list()
                except (RemoteRegistryError, OSError):
                    self.status = "Remote account registry could not be loaded"
                    return
                self.endpoint_stage = "account-list"
                self.endpoint_index = 0
                self.status = (
                    "Choose a CloudHopper Drime account"
                    if self.endpoint_accounts
                    else "No CloudHopper accounts. Press A to add one."
                )
            return
        if self.endpoint_stage == "rclone-list":
            if self.endpoint_remotes:
                self.endpoint_remote = self.endpoint_remotes[self.endpoint_index]
                self.endpoint_stage = "rclone-path"
                self.endpoint_input_field = "rclone-path"
                self.endpoint_input = ""
                self.status = (
                    f"Enter a path on {self.endpoint_remote} "
                    "(blank selects its root)"
                )
            return
        if self.endpoint_stage == "account-list":
            if not self.endpoint_accounts:
                return
            self.endpoint_account = self.endpoint_accounts[self.endpoint_index]
            self.endpoint_builder = BackupBuilder(Path.cwd())
            self.endpoint_builder.credential_ref = self.endpoint_account.credential_ref
            self.endpoint_stage = "account-connecting"
            self.status = "Connecting to Drime and loading workspaces..."
            self.application.create_background_task(self._connect_endpoint_account())
            return
        if self.endpoint_stage == "workspace-list" and self.endpoint_builder:
            if not self.endpoint_builder.workspace_refs:
                return
            self.endpoint_builder.workspace_index = self.endpoint_index
            self.endpoint_stage = "folders-loading"
            self.status = "Loading Drime folders..."
            self.application.create_background_task(self._load_endpoint_folders())
            return
        if (
            self.endpoint_stage == "folder-list"
            and self.endpoint_builder
            and self.endpoint_builder.folder_entries
        ):
            self.endpoint_builder.folder_index = self.endpoint_index
            self.application.create_background_task(self._enter_endpoint_folder())

    async def _load_endpoint_remotes(self) -> None:
        try:
            self.endpoint_remotes = await self.rclone.list_remotes()
        except (OSError, RcloneError):
            self.endpoint_remotes = []
            self.endpoint_stage = "rclone-list"
            self.status = "Could not load configured rclone remotes"
        else:
            self.endpoint_stage = "rclone-list"
            self.endpoint_index = 0
            self.status = (
                "Choose an existing rclone remote"
                if self.endpoint_remotes
                else "No configured rclone remotes were found"
            )
        self.application.invalidate()

    async def _connect_endpoint_account(
        self, vault_password: str | None = None
    ) -> None:
        account = self.endpoint_account
        builder = self.endpoint_builder
        if account is None or builder is None:
            self.status = "Drime account selection was lost"
            return
        try:
            await builder.connect_credential(
                self.credential_resolver,
                self.drime_service_factory,
                vault_password=vault_password,
            )
        except CredentialResolutionError:
            if vault_password is None and account.credential_ref.startswith(
                "vaultconfig:"
            ):
                self.endpoint_stage = "account-password"
                self.endpoint_input_field = "vault-password"
                self.endpoint_input = ""
                self.status = "Enter the VaultConfig passphrase to unlock this account"
            else:
                self.endpoint_stage = "account-list"
                self.status = (
                    "Could not resolve or authenticate the selected Drime account"
                )
        except Exception:  # noqa: BLE001
            self.endpoint_stage = "account-list"
            self.status = "Could not resolve or authenticate the selected Drime account"
        else:
            self.endpoint_stage = "workspace-list"
            self.endpoint_index = 0
            self.status = f"Choose a workspace for {account.label}"
        self.application.invalidate()

    async def _load_endpoint_folders(self) -> None:
        builder = self.endpoint_builder
        if builder is None:
            return
        try:
            await builder.refresh_folders()
        except Exception:  # noqa: BLE001
            self.endpoint_stage = "workspace-list"
            self.status = "Could not load Drime folders"
        else:
            self.endpoint_stage = "folder-list"
            self.endpoint_index = 0
            self.status = "Browse folders, then press S to select the current folder"
        self.application.invalidate()

    async def _enter_endpoint_folder(self) -> None:
        builder = self.endpoint_builder
        if builder is None:
            return
        try:
            await builder.enter_selected_folder()
        except Exception:  # noqa: BLE001
            self.status = "Could not open the selected Drime folder"
        else:
            self.endpoint_index = 0
            self.status = f"Drime folder: {builder.current_folder_path or '/'}"
        self.application.invalidate()

    async def _endpoint_folder_parent(self) -> None:
        builder = self.endpoint_builder
        if builder is None:
            return
        await builder.go_parent_folder()
        self.endpoint_index = 0
        self.status = f"Drime folder: {builder.current_folder_path or '/'}"
        self.application.invalidate()

    def _submit_endpoint_input(self) -> None:
        field = self.endpoint_input_field
        value = self.endpoint_input
        if field == "vault-password":
            self.endpoint_input_field = None
            self.endpoint_input = ""
            self.endpoint_stage = "account-connecting"
            self.status = "Unlocking Drime account..."
            self.application.create_background_task(
                self._connect_endpoint_account(vault_password=value)
            )
            return
        if field == "local-path":
            path = Path(
                os.path.expandvars(os.path.expanduser(value.strip()))
            ).absolute()
            if not path.is_dir():
                self.status = "Local endpoint must be an existing directory"
                return
            endpoint = LocalEndpoint(path)
            location = Location.local(path)
            pane = self._assign_selected_endpoint(endpoint, location)
            self.application.create_background_task(self._load(pane))
            return
        if field == "rclone-path":
            if self.endpoint_remote is None:
                self.status = "Select an rclone remote first"
                return
            try:
                path = normalize_destination_path(value.strip())
                endpoint = RcloneEndpoint(self.endpoint_remote, path)
            except ProfileValidationError:
                self.status = "Rclone endpoint path is invalid"
                return
            location = Location.remote_path(endpoint.remote, endpoint.path)
            pane = self._assign_selected_endpoint(endpoint, location)
            self.application.create_background_task(self._load(pane))

    def _assign_selected_endpoint(
        self,
        endpoint: JobEndpoint,
        location: Location,
        *,
        rclone_env: Mapping[str, str] | None = None,
    ) -> PaneState:
        pane = self.left if self.endpoint_target_side == "left" else self.right
        self._set_pane_endpoint(pane, endpoint, location, rclone_env=rclone_env)
        side = self.endpoint_target_side
        self.mode = None
        self._clear_endpoint_selection()
        if self.loaded_job_profile is not None:
            self.loaded_job_profile = (
                replace(self.loaded_job_profile, left=endpoint)
                if side == "left"
                else replace(self.loaded_job_profile, right=endpoint)
            )
            readiness = self._job_readiness(self.loaded_job_profile)
            self.status = f"Set {side} pane endpoint. {readiness}"
        else:
            self.status = f"Set {side} pane endpoint to {location.display}"
        return pane

    async def _finish_drime_endpoint(self) -> None:
        account = self.endpoint_account
        builder = self.endpoint_builder
        workspace = builder.workspace if builder is not None else None
        token = builder.resolved_token if builder is not None else None
        if account is None or builder is None or workspace is None or token is None:
            self.status = "Drime endpoint is incomplete"
            self.application.invalidate()
            return
        path = builder.current_folder_path
        destination = DrimeDestination(
            account.credential_ref, workspace.id, workspace.name, path
        )
        profile = BackupProfile(
            schema_version=1,
            profile_id=account.id,
            name=account.label,
            source=LocalSource(Path.cwd()),
            destination=destination,
            filters=FilterSpec(),
            comparison=ComparisonSpec(),
            rclone=RcloneSpec(
                provision=account.provision or self.config.rclone.provision
            ),
        )
        self.endpoint_stage = "provisioning"
        self.status = "Preparing Drime endpoint..."
        self.application.invalidate()
        try:
            provisioned = await RcloneRemoteProvisioner(self.rclone).provision(
                profile, token, account_id=account.id
            )
        except Exception:  # noqa: BLE001
            self.endpoint_stage = "folder-list"
            self.status = "Could not prepare the Drime endpoint"
            self.application.invalidate()
            return
        endpoint = DrimeEndpoint(
            account_id=account.id,
            workspace_id=workspace.id,
            workspace_name=workspace.name,
            path=path,
        )
        self.resolved_remote_tokens[account.id] = token
        location = Location.remote_path(provisioned.name, path)
        warning = f" {provisioned.warning}" if provisioned.warning else ""
        pane = self._assign_selected_endpoint(
            endpoint, location, rclone_env=provisioned.extra_env
        )
        await self._load(pane)
        self.status = f"Set {self.endpoint_target_side} Drime endpoint.{warning}"

    def _render_endpoint_select(self, width: int) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = [
            ("class:title", f"Configure {self.endpoint_target_side} Endpoint\n")
        ]
        if self.endpoint_stage == "type":
            choices = (
                "Local filesystem",
                "Existing rclone remote",
                "CloudHopper Drime account",
            )
            lines.append(("", "Select endpoint type:\n"))
            for index, choice in enumerate(choices):
                marker = ">" if index == self.endpoint_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {choice}\n"))
        elif self.endpoint_stage == "local-path":
            lines.append(("", "\nLocal directory path:\n"))
            lines.append(("", "  Enter a local path in the input block.\n"))
        elif self.endpoint_stage == "rclone-loading":
            lines.append(("", "\nLoading configured rclone remotes...\n"))
        elif self.endpoint_stage == "rclone-list":
            lines.append(("", "\nExisting rclone remotes:\n"))
            for index, remote in enumerate(self.endpoint_remotes):
                marker = ">" if index == self.endpoint_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {remote}:\n"))
        elif self.endpoint_stage == "rclone-path":
            lines.append(("", f"\nrclone path on {self.endpoint_remote}:\n"))
            lines.append(("", "Enter a remote path in the input block.\n"))
        elif self.endpoint_stage == "account-list":
            lines.append(("", "\nCloudHopper Drime accounts:\n"))
            for index, account in enumerate(self.endpoint_accounts):
                marker = ">" if index == self.endpoint_index else " "
                state = self.remote_account_statuses.get(
                    account.id, "credential status unknown"
                )
                style = "class:selection" if marker == ">" else ""
                text = f"{marker} {account.label}    {state}"
                lines.append((style, self._truncate(text, width - 1) + "\n"))
        elif self.endpoint_stage == "account-connecting":
            lines.append(("", "\nConnecting to Drime and loading workspaces...\n"))
        elif self.endpoint_stage == "account-password":
            lines.append(("", "\nVaultConfig passphrase required.\n"))
        elif self.endpoint_stage == "workspace-list":
            builder = self.endpoint_builder
            workspaces = builder.workspace_refs if builder is not None else []
            lines.append(("", "\nDrime workspaces:\n"))
            for index, workspace in enumerate(workspaces):
                marker = ">" if index == self.endpoint_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append(
                    (style, f"{marker} {workspace.name} (id={workspace.id})\n")
                )
        elif self.endpoint_stage == "folders-loading":
            lines.append(("", "\nLoading Drime folders...\n"))
        elif self.endpoint_stage == "folder-list":
            builder = self.endpoint_builder
            path = builder.current_folder_path if builder is not None else ""
            lines.append(("", f"\nCurrent folder: /{path}\n"))
            lines.append(
                (
                    "class:dim",
                    "S selects this folder. Enter opens a child folder.\n",
                )
            )
            folders = builder.folder_entries if builder is not None else []
            if not folders:
                lines.append(("", "No child folders.\n"))
            for index, folder in enumerate(folders):
                marker = ">" if index == self.endpoint_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {folder.name}/\n"))
        elif self.endpoint_stage == "provisioning":
            lines.append(("", "\nPreparing Drime endpoint...\n"))
        return lines

    def _build_endpoint_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        endpoint_idle = Condition(
            lambda: self.mode == "endpoint-select"
            and self.endpoint_input_field is None
            and self.endpoint_stage
            not in {
                "rclone-loading",
                "account-connecting",
                "folders-loading",
                "provisioning",
            }
        )
        endpoint_selection = Condition(
            lambda: self.mode == "endpoint-select"
            and self.endpoint_input_field is None
            and self.endpoint_stage
            in {"type", "rclone-list", "account-list", "workspace-list", "folder-list"}
        )
        endpoint_folder = Condition(
            lambda: self.mode == "endpoint-select"
            and self.endpoint_input_field is None
            and self.endpoint_stage == "folder-list"
        )
        endpoint_input = Condition(
            lambda: self.mode == "endpoint-select"
            and self.endpoint_input_field is not None
        )

        @kb.add("E", filter=normal)
        def _configure_endpoint(event) -> None:  # type: ignore[no-untyped-def]
            self._start_endpoint_selection()
            event.app.invalidate()

        @kb.add("up", filter=endpoint_selection)
        @kb.add("k", filter=endpoint_selection)
        def _endpoint_up(event) -> None:  # type: ignore[no-untyped-def]
            self._move_endpoint_selection(-1)
            event.app.invalidate()

        @kb.add("down", filter=endpoint_selection)
        @kb.add("j", filter=endpoint_selection)
        def _endpoint_down(event) -> None:  # type: ignore[no-untyped-def]
            self._move_endpoint_selection(1)
            event.app.invalidate()

        @kb.add("enter", filter=endpoint_selection)
        def _endpoint_enter(event) -> None:  # type: ignore[no-untyped-def]
            self._endpoint_enter_selected()
            event.app.invalidate()

        @kb.add("s", filter=endpoint_folder)
        def _endpoint_select_folder(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._finish_drime_endpoint())

        @kb.add("h", filter=endpoint_folder)
        @kb.add("backspace", filter=endpoint_folder)
        def _endpoint_parent_folder(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._endpoint_folder_parent())

        @kb.add("escape", filter=endpoint_idle)
        def _endpoint_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_endpoint_selection()
            event.app.invalidate()

        @kb.add("enter", filter=endpoint_input)
        def _endpoint_submit(event) -> None:  # type: ignore[no-untyped-def]
            self._submit_endpoint_input()
            event.app.invalidate()

        @kb.add("escape", filter=endpoint_input)
        def _endpoint_cancel_input(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_endpoint_input()
            event.app.invalidate()

        @kb.add("backspace", filter=endpoint_input)
        def _endpoint_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.endpoint_input = self.endpoint_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=endpoint_input)
        def _endpoint_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.endpoint_input += event.data
                event.app.invalidate()

        return kb

    def _start_job_builder(self) -> None:
        self._sync_pane_endpoint(self.left)
        self._sync_pane_endpoint(self.right)
        if isinstance(self.left.endpoint, UnboundLegacyDrimeEndpoint) or isinstance(
            self.right.endpoint, UnboundLegacyDrimeEndpoint
        ):
            self.status = "Rebind legacy Drime endpoints before creating a job"
            return
        if self.left.endpoint is None or self.right.endpoint is None:
            self.status = "Both panes need a configured endpoint"
            return
        self.job_builder = JobBuilder(self.left.endpoint, self.right.endpoint)
        self.job_builder_index = 0
        self.job_builder_input_field = "name"
        self.job_builder_input = ""
        self.mode = "job-builder"
        self.status = "Name the portable job"

    def _job_builder_source_is_local(self) -> bool:
        return self.job_builder is not None and isinstance(
            self.job_builder.source_endpoint, LocalEndpoint
        )

    def _move_job_builder_selection(self, amount: int) -> None:
        builder = self.job_builder
        if builder is None:
            return
        if builder.stage in {JobBuilderStage.OPERATION, JobBuilderStage.DIRECTION}:
            count = 2
        elif builder.stage is JobBuilderStage.EXCLUSIONS:
            count = len(builder.exclude_rules)
        elif builder.stage is JobBuilderStage.OPTIONS:
            count = 5
        else:
            count = 0
        self.job_builder_index = (
            (self.job_builder_index + amount) % count if count else 0
        )

    def _job_builder_enter_selected(self) -> None:
        builder = self.job_builder
        if builder is None:
            return
        if builder.stage is JobBuilderStage.OPERATION:
            builder.set_mode(("copy", "sync")[self.job_builder_index])
            builder.stage = JobBuilderStage.DIRECTION
            self.job_builder_index = 0
            self.job_builder_index = int(builder.operation.direction == "right-to-left")
        elif builder.stage is JobBuilderStage.DIRECTION:
            builder.set_direction(
                ("left-to-right", "right-to-left")[self.job_builder_index]
            )
            builder.stage = JobBuilderStage.EXCLUSIONS
            self.job_builder_index = 0
            self.status = (
                "Configure source exclusions"
                if self._job_builder_source_is_local()
                else "Add exclusion patterns for the remote source, or continue"
            )
        elif builder.stage is JobBuilderStage.EXCLUSIONS:
            if self._job_builder_source_is_local():
                self._open_job_builder_exclusions()
            else:
                self._job_builder_continue()
        elif builder.stage is JobBuilderStage.OPTIONS:
            if self.job_builder_index == 0:
                builder.toggle_create_destination()
            elif self.job_builder_index == 1:
                builder.toggle_verification()
            elif self.job_builder_index == 2:
                builder.toggle_preserve_mtime()
            else:
                field = "transfers" if self.job_builder_index == 3 else "checkers"
                current = getattr(builder, field)
                self.job_builder_input_field = field
                self.job_builder_input = str(current) if current is not None else ""
                self.status = f"Set rclone {field}, blank clears the override"

    def _job_builder_continue(self) -> None:
        builder = self.job_builder
        if builder is None:
            return
        if builder.stage is JobBuilderStage.EXCLUSIONS:
            builder.stage = JobBuilderStage.OPTIONS
            self.job_builder_index = 0
            self.status = "Review transfer options"
        elif builder.stage is JobBuilderStage.OPTIONS:
            builder.stage = JobBuilderStage.REVIEW
            self.job_builder_index = 0
            self.status = "Review the portable job, then press S to save"

    def _submit_job_builder_input(self) -> None:
        builder = self.job_builder
        field = self.job_builder_input_field
        value = self.job_builder_input
        if builder is None or field is None:
            return
        if field == "name":
            name = value.strip()
            if not name:
                self.status = "Job name cannot be empty"
                return
            builder.name = name
            builder.stage = JobBuilderStage.OPERATION
            self.job_builder_index = int(builder.operation.mode == "sync")
            self.job_builder_input_field = None
            self.job_builder_input = ""
            self.status = "Choose copy or sync"
            return
        if field == "exclude":
            pattern = value.strip()
            if not pattern or "\n" in pattern or "\r" in pattern or "\x00" in pattern:
                self.status = "Enter a single-line exclusion pattern"
                return
            builder.exclude_rules.append(pattern)
            self.job_builder_index = len(builder.exclude_rules) - 1
            self.status = f"Added exclusion pattern: {pattern}"
        else:
            try:
                tuning_value = int(value) if value.strip() else None
                if field == "transfers":
                    builder.set_tuning(
                        transfers=tuning_value, checkers=builder.checkers
                    )
                else:
                    builder.set_tuning(
                        transfers=builder.transfers, checkers=tuning_value
                    )
            except (ValueError, ProfileValidationError):
                self.status = "Rclone tuning must be a positive integer or blank"
                return
            self.status = f"Updated rclone {field}"
        self.job_builder_input_field = None
        self.job_builder_input = ""

    def _remove_job_builder_exclusion(self) -> None:
        builder = self.job_builder
        if builder is None or not builder.exclude_rules:
            return
        removed = builder.exclude_rules.pop(self.job_builder_index)
        self.job_builder_index = min(
            self.job_builder_index, max(0, len(builder.exclude_rules) - 1)
        )
        self.status = f"Removed exclusion pattern: {removed}"

    def _open_job_builder_exclusions(self) -> None:
        builder = self.job_builder
        if builder is None or not self._job_builder_source_is_local():
            self.status = "Visual exclusions require a local source endpoint"
            return
        source = builder.source_endpoint
        assert isinstance(source, LocalEndpoint)
        self.mode = "exclusions"
        self._exclusion_return_mode = "job-builder"
        self.exclusion_loading = True
        self.status = "Scanning the local job source for visual exclusion editing"
        self.application.create_background_task(
            self._load_job_builder_exclusions(source.path)
        )

    async def _load_job_builder_exclusions(self, source: Path) -> None:
        builder = self.job_builder
        try:
            editor = await asyncio.to_thread(
                BackupExclusionEditor,
                source,
                tuple(builder.exclude_rules) if builder is not None else (),
            )
        except SourceScanError as exc:
            self.mode = "job-builder"
            self.status = f"Could not scan local job source: {exc}"
        else:
            self.exclusion_editor = editor
            self.status = "Edit source exclusions, then press Enter or Esc to continue"
        finally:
            self.exclusion_loading = False
            self.application.invalidate()

    def _finish_job_builder_exclusions(self) -> None:
        builder = self.job_builder
        if builder is None or self.exclusion_editor is None:
            return
        builder.exclude_rules = list(self.exclusion_editor.rules)
        builder.stage = JobBuilderStage.OPTIONS
        self.job_builder_index = 0
        self.mode = "job-builder"
        self.status = "Exclusions retained. Review transfer options."

    def _cancel_job_builder(self) -> None:
        editing = self.editing_job_path is not None
        self.job_builder = None
        self.job_builder_input_field = None
        self.job_builder_input = ""
        self.editing_job_path = None
        self.mode = None
        self.status = "Job editing cancelled" if editing else "Job creation cancelled"

    def _save_job_builder(self) -> None:
        builder = self.job_builder
        if builder is None:
            return
        target = self.editing_job_path
        try:
            profile = builder.build_profile()
            path = self.job_store.save(profile, target, overwrite=target is not None)
        except FileExistsError:
            self.status = "A job with this file name already exists"
            return
        except (OSError, ProfileValidationError):
            self.status = "Could not save the portable job"
            return
        self.job_builder = None
        self.job_builder_input_field = None
        self.job_builder_input = ""
        self.editing_job_path = None
        self.loaded_job_profile = profile
        self.mode = None
        self._refresh_saved_jobs()
        action = "Updated" if target is not None else "Saved"
        self.status = f"{action} job {profile.name} to {path}"

    def _format_job_endpoint(self, endpoint: JobEndpoint) -> str:
        if isinstance(endpoint, LocalEndpoint):
            return f"Local: {endpoint.path}"
        if isinstance(endpoint, RcloneEndpoint):
            return f"Rclone: {endpoint.remote}:{endpoint.path}"
        if isinstance(endpoint, DrimeEndpoint):
            account = self.remote_store.get(endpoint.account_id)
            account_label = (
                account.label if account is not None else endpoint.account_id
            )
            workspace = endpoint.workspace_name or str(endpoint.workspace_id)
            return f"Drime: {account_label} / {workspace} /{endpoint.path}"
        if isinstance(endpoint, UnboundLegacyDrimeEndpoint):
            return "Legacy Drime endpoint, account rebind required"
        return "Unsupported endpoint"

    def _render_job_builder(self, width: int) -> list[tuple[str, str]]:
        builder = self.job_builder
        if builder is None:
            return [("class:dim", "No job is being edited.\n")]
        left = self._format_job_endpoint(builder.left)
        right = self._format_job_endpoint(builder.right)
        action = "Edit" if self.editing_job_path is not None else "Create"
        lines: list[tuple[str, str]] = [
            ("class:title", f"{action} Job, {builder.stage.value}\n"),
            ("", f"Left:  {self._truncate(left, width - 8)}\n"),
            ("", f"Right: {self._truncate(right, width - 8)}\n"),
        ]
        if builder.stage is JobBuilderStage.NAME:
            name = builder.name
            lines.append(("", f"\nName: {self._truncate(name, width - 8)}\n"))
        elif builder.stage is JobBuilderStage.OPERATION:
            lines.append(("", f"\nName: {builder.name}\nOperation:\n"))
            for index, mode in enumerate(("copy", "sync")):
                marker = ">" if index == self.job_builder_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {mode.title()}\n"))
        elif builder.stage is JobBuilderStage.DIRECTION:
            lines.append(("", "\nOperation:\n"))
            for index, direction in enumerate(("left-to-right", "right-to-left")):
                marker = ">" if index == self.job_builder_index else " "
                text = (
                    "Left -> Right" if direction == "left-to-right" else "Right -> Left"
                )
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {text}\n"))
        elif builder.stage is JobBuilderStage.EXCLUSIONS:
            lines.append(("", "\nSource exclusions:\n"))
            if self._job_builder_source_is_local():
                lines.append(
                    ("class:dim", "Enter opens visual editing. S skips exclusions.\n")
                )
            else:
                lines.append(
                    ("class:dim", "Remote source. Use a to add or d to remove.\n")
                )
            if not builder.exclude_rules:
                lines.append(("", "No exclusion patterns.\n"))
            for index, pattern in enumerate(builder.exclude_rules):
                marker = ">" if index == self.job_builder_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {pattern}\n"))
        elif builder.stage is JobBuilderStage.OPTIONS:
            options = (
                (
                    "Create destination",
                    ("enabled" if builder.operation.create_destination else "disabled"),
                ),
                (
                    "Verify after transfer",
                    "enabled"
                    if builder.comparison.verify_after_transfer
                    else "disabled",
                ),
                (
                    "Preserve modification time",
                    ("enabled" if builder.comparison.preserve_mtime else "disabled"),
                ),
                ("Rclone transfers", str(builder.transfers or "default")),
                ("Rclone checkers", str(builder.checkers or "default")),
            )
            lines.append(("", "\nTransfer options:\n"))
            for index, (label, value) in enumerate(options):
                marker = ">" if index == self.job_builder_index else " "
                style = "class:selection" if marker == ">" else ""
                lines.append((style, f"{marker} {label}: {value}\n"))
            if self.job_builder_index == 1:
                lines.append(
                    (
                        "class:dim",
                        (
                            "  Enabled requires exact server-side SHA-256\n"
                            "  verification for every transferred Drime file.\n"
                        ),
                    )
                )
        elif builder.stage is JobBuilderStage.REVIEW:
            lines.extend(
                [
                    ("", f"\nName: {builder.name}\n"),
                    ("", f"Operation: {builder.operation.mode}\n"),
                    (
                        "",
                        "Direction: Left -> Right\n"
                        if builder.operation.direction == "left-to-right"
                        else "Direction: Right -> Left\n",
                    ),
                    (
                        "",
                        f"Create destination: {builder.operation.create_destination}\n",
                    ),
                    ("", f"Exclusions: {len(builder.exclude_rules)} pattern(s)\n"),
                    (
                        "",
                        "Post-transfer verification: required\n"
                        if builder.comparison.verify_after_transfer
                        else "Post-transfer verification: disabled\n",
                    ),
                    (
                        "",
                        "Preserve modification time: enabled\n"
                        if builder.comparison.preserve_mtime
                        else "Preserve modification time: disabled\n",
                    ),
                    ("", f"Rclone transfers: {builder.transfers or 'default'}\n"),
                    ("", f"Rclone checkers: {builder.checkers or 'default'}\n"),
                ]
            )
            lines.extend(("", f"  {rule}\n") for rule in builder.exclude_rules)
        return lines

    def _build_job_builder_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)
        job_idle = Condition(
            lambda: self.mode == "job-builder" and self.job_builder_input_field is None
        )
        job_selection = Condition(
            lambda: self.mode == "job-builder"
            and self.job_builder_input_field is None
            and self.job_builder is not None
            and self.job_builder.stage
            in {
                JobBuilderStage.OPERATION,
                JobBuilderStage.DIRECTION,
                JobBuilderStage.EXCLUSIONS,
                JobBuilderStage.OPTIONS,
            }
        )
        job_manual_exclusions = Condition(
            lambda: self.mode == "job-builder"
            and self.job_builder_input_field is None
            and self.job_builder is not None
            and self.job_builder.stage is JobBuilderStage.EXCLUSIONS
            and not self._job_builder_source_is_local()
        )
        job_continue = Condition(
            lambda: job_idle()
            and self.job_builder is not None
            and self.job_builder.stage
            in {JobBuilderStage.EXCLUSIONS, JobBuilderStage.OPTIONS}
        )
        job_review = Condition(
            lambda: job_idle()
            and self.job_builder is not None
            and self.job_builder.stage is JobBuilderStage.REVIEW
        )
        job_input = Condition(
            lambda: self.mode == "job-builder"
            and self.job_builder_input_field is not None
        )

        @kb.add("N", filter=normal)
        @kb.add("C", filter=normal)
        def _create_job_from_panes(event) -> None:  # type: ignore[no-untyped-def]
            self._start_job_builder()
            event.app.invalidate()

        @kb.add("up", filter=job_selection)
        @kb.add("k", filter=job_selection)
        def _job_builder_up(event) -> None:  # type: ignore[no-untyped-def]
            self._move_job_builder_selection(-1)
            event.app.invalidate()

        @kb.add("down", filter=job_selection)
        @kb.add("j", filter=job_selection)
        def _job_builder_down(event) -> None:  # type: ignore[no-untyped-def]
            self._move_job_builder_selection(1)
            event.app.invalidate()

        @kb.add("enter", filter=job_idle)
        def _job_builder_enter(event) -> None:  # type: ignore[no-untyped-def]
            self._job_builder_enter_selected()
            event.app.invalidate()

        @kb.add("s", filter=job_continue)
        def _job_builder_continue(event) -> None:  # type: ignore[no-untyped-def]
            self._job_builder_continue()
            event.app.invalidate()

        @kb.add("a", filter=job_manual_exclusions)
        def _job_builder_add_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            self.job_builder_input_field = "exclude"
            self.job_builder_input = ""
            self.status = "Enter an exclusion pattern"
            event.app.invalidate()

        @kb.add("d", filter=job_manual_exclusions)
        def _job_builder_remove_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            self._remove_job_builder_exclusion()
            event.app.invalidate()

        @kb.add("S", filter=job_review)
        def _job_builder_save(event) -> None:  # type: ignore[no-untyped-def]
            self._save_job_builder()
            event.app.invalidate()

        @kb.add("escape", filter=job_idle)
        def _job_builder_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self._cancel_job_builder()
            event.app.invalidate()

        @kb.add("enter", filter=job_input)
        def _job_builder_submit(event) -> None:  # type: ignore[no-untyped-def]
            self._submit_job_builder_input()
            event.app.invalidate()

        @kb.add("escape", filter=job_input)
        def _job_builder_cancel_input(event) -> None:  # type: ignore[no-untyped-def]
            self.job_builder_input_field = None
            self.job_builder_input = ""
            self.status = "Job field edit cancelled"
            event.app.invalidate()

        @kb.add("backspace", filter=job_input)
        def _job_builder_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.job_builder_input = self.job_builder_input[:-1]
            event.app.invalidate()

        @kb.add(Keys.Any, filter=job_input)
        def _job_builder_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.job_builder_input += event.data
                event.app.invalidate()

        return kb

    def _build_navigation_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

        @kb.add("tab", filter=normal)
        def _tab(event) -> None:  # type: ignore[no-untyped-def]
            self.active_index = 1 - self.active_index
            event.app.invalidate()

        @kb.add("up", filter=normal)
        @kb.add("k", filter=normal)
        def _up(event) -> None:  # type: ignore[no-untyped-def]
            self.active.cursor = max(0, self.active.cursor - 1)
            event.app.invalidate()

        @kb.add("down", filter=normal)
        @kb.add("j", filter=normal)
        def _down(event) -> None:  # type: ignore[no-untyped-def]
            if self.active.entries:
                self.active.cursor = min(
                    len(self.active.entries) - 1, self.active.cursor + 1
                )
            event.app.invalidate()

        @kb.add("enter", filter=normal)
        def _enter(event) -> None:  # type: ignore[no-untyped-def]
            entry = self.active.current
            if entry is not None and entry.is_dir:
                self.active.location = self.active.location.child(entry.name)
                self._sync_pane_endpoint(self.active)
                self.active.cursor = 0
                self.active.marked.clear()
                event.app.create_background_task(self._load(self.active))

        @kb.add("backspace", filter=normal)
        @kb.add("h", filter=normal)
        def _parent(event) -> None:  # type: ignore[no-untyped-def]
            self.active.location = self.active.location.parent()
            self._sync_pane_endpoint(self.active)
            self.active.cursor = 0
            self.active.marked.clear()
            event.app.create_background_task(self._load(self.active))

        @kb.add(" ", filter=normal)
        def _mark(event) -> None:  # type: ignore[no-untyped-def]
            entry = self.active.current
            if entry is None:
                return
            if entry.name in self.active.marked:
                self.active.marked.remove(entry.name)
            else:
                self.active.marked.add(entry.name)
            if self.active.cursor < len(self.active.entries) - 1:
                self.active.cursor += 1
            event.app.invalidate()

        @kb.add("r", filter=normal)
        def _refresh(event) -> None:  # type: ignore[no-untyped-def]
            event.app.create_background_task(self._load(self.active))

        @kb.add("g", filter=normal)
        def _go(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "go"
            self.go_buffer = self.active.location.display
            event.app.invalidate()

        return kb

    def _build_copy_key_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

        @kb.add("c", filter=normal)
        @kb.add("f5", filter=normal)
        def _copy(event) -> None:  # type: ignore[no-untyped-def]
            selected = [
                entry
                for entry in self.active.entries
                if entry.name in self.active.marked
            ]
            if not selected and self.active.current is not None:
                selected = [self.active.current]
            if not selected:
                self.status = "Nothing selected"
                event.app.invalidate()
                return
            self.pending_entries = selected
            self.pending_source = self.active.location
            self.pending_destination = self.other.location
            self.mode = "confirm"
            event.app.invalidate()

        return kb

    def _build_go_mode_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        go_mode = Condition(lambda: self.mode == "go")

        @kb.add("escape", filter=go_mode)
        def _go_cancel(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            self.status = "Go cancelled"
            event.app.invalidate()

        @kb.add("backspace", filter=go_mode)
        def _go_backspace(event) -> None:  # type: ignore[no-untyped-def]
            self.go_buffer = self.go_buffer[:-1]
            event.app.invalidate()

        @kb.add("enter", filter=go_mode)
        def _go_enter(event) -> None:  # type: ignore[no-untyped-def]
            try:
                location = parse_location(self.go_buffer, self.known_remotes)
            except ValueError as exc:
                self.status = str(exc)
                event.app.invalidate()
                return
            self.active.location = location
            self._sync_pane_endpoint(self.active)
            self.active.cursor = 0
            self.active.marked.clear()
            self.mode = None
            event.app.create_background_task(self._load(self.active))

        @kb.add(Keys.Any, filter=go_mode)
        def _go_text(event) -> None:  # type: ignore[no-untyped-def]
            if event.data and event.data.isprintable():
                self.go_buffer += event.data
                event.app.invalidate()

        return kb

    def _build_confirm_mode_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        confirm_mode = Condition(lambda: self.mode == "confirm")

        @kb.add("y", filter=confirm_mode)
        def _copy_yes(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "transfer"
            event.app.create_background_task(self._execute_pending_copy())
            event.app.invalidate()

        @kb.add("n", filter=confirm_mode)
        @kb.add("escape", filter=confirm_mode)
        def _copy_no(event) -> None:  # type: ignore[no-untyped-def]
            self._clear_pending()
            self.mode = None
            self.status = "Copy cancelled"
            event.app.invalidate()

        return kb

    def _build_help_mode_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        help_mode = Condition(lambda: self.mode == "help")

        @kb.add(Keys.Any, filter=help_mode)
        @kb.add("escape", filter=help_mode)
        def _help_close(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = None
            event.app.invalidate()

        @kb.add("?", filter=Condition(lambda: self.mode is None))
        def _help(event) -> None:  # type: ignore[no-untyped-def]
            self.mode = "help"
            event.app.invalidate()

        return kb

    def _build_exclusion_bindings(self) -> KeyBindingsBase:
        return merge_key_bindings(
            [
                self._build_exclusion_navigation_bindings(),
                self._build_exclusion_tree_bindings(),
                self._build_exclusion_manager_bindings(),
                self._build_exclusion_advanced_bindings(),
            ]
        )

    def _build_exclusion_entry_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        normal = Condition(lambda: self.mode is None)

        @kb.add("e", filter=normal)
        def _exclusion_editor(event) -> None:  # type: ignore[no-untyped-def]
            if self.active.location.kind != "local":
                self.status = "Exclusions can only be previewed from a local directory"
                event.app.invalidate()
                return
            self.mode = "exclusions"
            self.exclusion_loading = True
            event.app.create_background_task(self._open_exclusions())

        return kb

    def _build_exclusion_navigation_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        navigation = Condition(lambda: self.mode in {"exclusions", "exclusion-manager"})

        @kb.add("up", filter=navigation)
        @kb.add("k", filter=navigation)
        def _exclusion_up(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is None:
                return
            if self.mode == "exclusions":
                self.exclusion_editor.move_entry(-1)
            else:
                self.exclusion_editor.move_rule(-1)
            event.app.invalidate()

        @kb.add("down", filter=navigation)
        @kb.add("j", filter=navigation)
        def _exclusion_down(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is None:
                return
            if self.mode == "exclusions":
                self.exclusion_editor.move_entry(1)
            else:
                self.exclusion_editor.move_rule(1)
            event.app.invalidate()

        return kb

    def _build_exclusion_tree_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        tree = Condition(lambda: self.mode == "exclusions")

        @kb.add("x", filter=tree)
        def _toggle_exact_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            editor = self.exclusion_editor
            row = editor.selected_row if editor is not None else None
            if row is not None:
                editor.toggle_exact(row.entry.relative_path)
                self.status = editor.status
            event.app.invalidate()

        @kb.add("E", filter=tree)
        def _open_exclusion_manager(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.mode = "manager"
                self.mode = "exclusion-manager"
            event.app.invalidate()

        @kb.add("f", filter=tree)
        def _exclude_extension(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_extension()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("b", filter=tree)
        def _exclude_basename(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_basename()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("a", filter=tree)
        def _advanced_tree_rule(event) -> None:  # type: ignore[no-untyped-def]
            self._begin_advanced_exclusion()
            event.app.invalidate()

        @kb.add(
            "enter",
            filter=Condition(
                lambda: tree()
                and self.job_builder is None
                and self.backup_builder is not None
                and self.backup_builder.stage is BackupBuilderStage.EXCLUSIONS
            ),
        )
        def _finish_builder_exclusions(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if builder is not None:
                builder.advance()
                self.mode = "backup-builder"
                self.status = f"Backup builder: {builder.stage.value}"
            event.app.invalidate()

        @kb.add(
            "enter",
            filter=Condition(
                lambda: tree()
                and self.job_builder is not None
                and self.job_builder.stage is JobBuilderStage.EXCLUSIONS
            ),
        )
        def _finish_job_builder_exclusions(event) -> None:  # type: ignore[no-untyped-def]
            self._finish_job_builder_exclusions()
            event.app.invalidate()

        @kb.add("escape", filter=tree)
        def _close_exclusion_editor(event) -> None:  # type: ignore[no-untyped-def]
            builder = self.backup_builder
            if self.exclusion_loading:
                self.status = "Wait for the local source scan to finish"
            elif (
                builder is not None
                and self.job_builder is None
                and builder.stage is BackupBuilderStage.EXCLUSIONS
                and self.exclusion_editor is not None
            ):
                builder.exclude_rules = tuple(self.exclusion_editor.rules)
                self.mode = "backup-builder"
                self.status = "Exclusions retained in the backup builder"
            elif (
                self.job_builder is not None
                and self.job_builder.stage is JobBuilderStage.EXCLUSIONS
                and self.exclusion_editor is not None
            ):
                self._finish_job_builder_exclusions()
            else:
                self.mode = None
                self.status = "Temporary exclusion rules retained for this session only"
            event.app.invalidate()

        return kb

    def _build_exclusion_manager_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        manager = Condition(lambda: self.mode == "exclusion-manager")

        @kb.add("x", filter=manager)
        def _toggle_manager_exact(event) -> None:  # type: ignore[no-untyped-def]
            editor = self.exclusion_editor
            row = editor.selected_row if editor is not None else None
            if row is not None:
                editor.toggle_exact(row.entry.relative_path)
                self.status = editor.status
            event.app.invalidate()

        @kb.add("f", filter=manager)
        def _manager_extension(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_extension()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("b", filter=manager)
        def _manager_basename(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.add_selected_basename()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("d", filter=manager)
        def _remove_exclusion_rule(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.remove_selected_rule()
                self.status = self.exclusion_editor.status
            event.app.invalidate()

        @kb.add("a", filter=manager)
        def _advanced_manager_rule(event) -> None:  # type: ignore[no-untyped-def]
            self._begin_advanced_exclusion()
            event.app.invalidate()

        @kb.add("escape", filter=manager)
        def _close_exclusion_manager(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.mode = "tree"
            self.mode = "exclusions"
            event.app.invalidate()

        return kb

    def _build_exclusion_advanced_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        advanced = Condition(lambda: self.mode == "exclusion-advanced")

        @kb.add("escape", filter=advanced)
        def _cancel_advanced_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.advanced_buffer = ""
            self.mode = self._exclusion_return_mode
            event.app.invalidate()

        @kb.add("enter", filter=advanced)
        def _accept_advanced_exclusion(event) -> None:  # type: ignore[no-untyped-def]
            editor = self.exclusion_editor
            if editor is None:
                return
            if editor.add_rule(editor.advanced_buffer):
                editor.advanced_buffer = ""
                self.mode = self._exclusion_return_mode
            self.status = editor.status
            event.app.invalidate()

        @kb.add("backspace", filter=advanced)
        def _advanced_exclusion_backspace(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None:
                self.exclusion_editor.advanced_buffer = (
                    self.exclusion_editor.advanced_buffer[:-1]
                )
            event.app.invalidate()

        @kb.add(Keys.Any, filter=advanced)
        def _advanced_exclusion_text(event) -> None:  # type: ignore[no-untyped-def]
            if self.exclusion_editor is not None and event.data.isprintable():
                self.exclusion_editor.advanced_buffer += event.data
                event.app.invalidate()

        return kb

    async def _open_exclusions(self) -> None:
        root = Path(self.active.location.path)
        if self.exclusion_editor is not None and self.exclusion_editor.root == root:
            self.exclusion_loading = False
            self.application.invalidate()
            return
        try:
            self.exclusion_editor = await asyncio.to_thread(BackupExclusionEditor, root)
        except SourceScanError as exc:
            self.status = str(exc)
            self.mode = None
        else:
            self.status = "Temporary exclusion preview; rules are not saved to a job"
        finally:
            self.exclusion_loading = False
            self.application.invalidate()

    def _begin_advanced_exclusion(self) -> None:
        self._exclusion_return_mode = (
            self.mode
            if self.mode in {"exclusions", "exclusion-manager"}
            else "exclusions"
        )
        if self.exclusion_editor is not None:
            self.exclusion_editor.advanced_buffer = ""
        self.mode = "exclusion-advanced"

    async def _discover_remotes(self) -> None:
        try:
            self.known_remotes = set(await self.rclone.list_remotes())
        except (OSError, RcloneError):
            self.known_remotes = set()

    def _sync_pane_endpoint(self, pane: PaneState) -> None:
        endpoint = pane.endpoint
        if isinstance(endpoint, LocalEndpoint):
            pane.endpoint = replace(endpoint, path=Path(pane.location.path))
        elif isinstance(endpoint, RcloneEndpoint):
            pane.endpoint = replace(
                endpoint,
                remote=pane.location.remote or endpoint.remote,
                path=pane.location.path,
            )
        elif isinstance(endpoint, DrimeEndpoint):
            pane.endpoint = replace(endpoint, path=pane.location.path)
        elif isinstance(endpoint, UnboundLegacyDrimeEndpoint):
            return
        elif pane.location.kind == "local":
            pane.endpoint = LocalEndpoint(Path(pane.location.path))
        else:
            pane.endpoint = RcloneEndpoint(
                remote=pane.location.remote or "", path=pane.location.path
            )

    def _set_pane_endpoint(
        self,
        pane: PaneState,
        endpoint: JobEndpoint,
        location: Location,
        *,
        rclone_env: Mapping[str, str] | None = None,
    ) -> None:
        pane.endpoint = endpoint
        pane.location = location
        pane.rclone_env = rclone_env
        pane.entries = []
        pane.cursor = 0
        pane.marked.clear()
        pane.error = None

    async def _reload_panes(self) -> None:
        await asyncio.gather(self._load(self.left), self._load(self.right))

    async def _load(self, pane: PaneState) -> None:
        pane.loading = True
        pane.error = None
        self.application.invalidate()
        try:
            entries = await self.browser.list_entries(
                pane.location, extra_env=pane.rclone_env
            )
            if not self.config.ui.show_hidden:
                entries = [entry for entry in entries if not entry.name.startswith(".")]
            pane.entries = entries
            pane.cursor = min(pane.cursor, max(0, len(pane.entries) - 1))
            pane.marked.intersection_update(entry.name for entry in pane.entries)
            self.status = (
                f"Loaded {len(pane.entries)} entries from " f"{pane.location.display}"
            )
        except (OSError, RcloneError) as exc:
            pane.entries = []
            pane.cursor = 0
            pane.error = str(exc)
            self._set_status(f"Error: {exc}", level="error")
        finally:
            pane.loading = False
            self.application.invalidate()

    async def _execute_pending_copy(self) -> None:
        selected = list(self.pending_entries)
        source_root = self.pending_source
        destination_root = self.pending_destination
        if not selected or source_root is None or destination_root is None:
            self.status = "Copy plan disappeared"
            self.mode = None
            self._clear_pending()
            self.application.invalidate()
            return
        try:
            for index, entry in enumerate(selected, start=1):
                plan = TransferPlan(
                    source=source_root.child(entry.name),
                    destination=destination_root.child(entry.name),
                    is_dir=entry.is_dir,
                )
                self.status = f"[{index}/{len(selected)}] {plan.summary}"
                self.application.invalidate()
                await self.rclone.copy(plan, status_callback=self._set_status)
            self.status = f"Copy completed: {len(selected)} item(s)"
            self.active.marked.clear()
            await self._load(self.other)
        except RcloneError as exc:
            self.status = f"Copy failed: {exc}"
        finally:
            self._clear_pending()
            self.mode = None
            self.application.invalidate()

    def _clear_pending(self) -> None:
        self.pending_entries = []
        self.pending_source = None
        self.pending_destination = None

    def _set_status(self, text: str, *, level: StatusLevel = "info") -> None:
        # rclone's own stats/log line is displayed verbatim; no synthetic ETA/progress.
        self.status_message = StatusMessage(text[-180:], level)
        self.application.invalidate()

    def _active_input_prompt(self) -> InputPrompt | None:
        if self.mode == "go":
            return InputPrompt(
                label="Go to location",
                value=self.go_buffer,
                placeholder="<local path or remote:path>",
                enter_action="open",
                hint="Enter opens this location",
            )

        if self.mode == "settings" and self.settings_input_field is not None:
            label, placeholder = {
                "rclone-executable": ("rclone executable", "<path to rclone>"),
                "rclone-config": ("rclone config path", "<optional config path>"),
                "vaultconfig-dir": (
                    "VaultConfig directory",
                    "<VaultConfig directory>",
                ),
            }[self.settings_input_field]
            return InputPrompt(
                label=label,
                value=self.settings_input,
                placeholder=placeholder,
                enter_action="accept",
                hint="Enter accepts · Esc cancels",
            )

        if (
            self.mode in {"remote-accounts", "remote-account-add"}
            and self.account_input_field is not None
        ):
            label, secret, placeholder, enter_action, hint = {
                "label": (
                    "Account label",
                    False,
                    "<account label>",
                    "continue",
                    "Enter continues · Esc cancels",
                ),
                "env-name": (
                    "Environment variable name",
                    False,
                    "<VARIABLE_NAME>",
                    "continue",
                    "Enter continues · Esc cancels",
                ),
                "token": (
                    "Drime API token",
                    True,
                    "",
                    "continue",
                    "Secret input is not displayed",
                ),
                "passphrase": (
                    "VaultConfig passphrase",
                    True,
                    "",
                    "continue",
                    "Secret input is not displayed",
                ),
                "passphrase-confirm": (
                    "Confirm passphrase",
                    True,
                    "",
                    "continue",
                    "Secret input is not displayed",
                ),
                "test-password": (
                    "VaultConfig passphrase",
                    True,
                    "",
                    "test",
                    "Secret input is not displayed",
                ),
            }[self.account_input_field]
            return InputPrompt(
                label=label,
                value=self.account_input,
                secret=secret,
                placeholder=placeholder,
                enter_action=enter_action,
                hint=hint,
            )

        if self.mode == "endpoint-select" and self.endpoint_input_field is not None:
            label, secret, placeholder, enter_action, hint = {
                "local-path": (
                    "Local directory path",
                    False,
                    "<directory>",
                    "select",
                    "Enter selects this directory · Esc cancels",
                ),
                "rclone-path": (
                    "rclone path",
                    False,
                    "<remote path, blank for root>",
                    "select",
                    "Enter selects this path · Esc cancels",
                ),
                "vault-password": (
                    "VaultConfig passphrase",
                    True,
                    "",
                    "connect",
                    "Secret input is not displayed",
                ),
            }[self.endpoint_input_field]
            return InputPrompt(
                label=label,
                value=self.endpoint_input,
                secret=secret,
                placeholder=placeholder,
                enter_action=enter_action,
                hint=hint,
            )

        if self.mode == "job-library" and self.job_library_input_mode is not None:
            importing = self.job_library_input_mode == "import"
            return InputPrompt(
                label="Import TOML path" if importing else "Export TOML path",
                value=self.job_library_input,
                placeholder="<path/to/job.toml>",
                enter_action="import" if importing else "export",
                hint="Enter accepts this path · Esc cancels",
            )

        if self.mode == "job-builder" and self.job_builder_input_field is not None:
            label, placeholder, enter_action = {
                "name": ("Job name", "<job name>", "continue"),
                "exclude": ("Exclusion pattern", "<pattern>", "add"),
                "transfers": ("rclone transfers", "<blank = default>", "accept"),
                "checkers": ("rclone checkers", "<blank = default>", "accept"),
            }[self.job_builder_input_field]
            return InputPrompt(
                label=label,
                value=self.job_builder_input,
                placeholder=placeholder,
                enter_action=enter_action,
                hint="Enter accepts · Esc cancels",
            )

        if self.mode == "backup-builder" and self.backup_builder is not None:
            if self.backup_builder_path_input:
                return InputPrompt(
                    label="Destination path",
                    value=self.backup_builder_input,
                    placeholder="<destination path>",
                    enter_action="preview path",
                    hint="Enter previews this path · Esc cancels",
                )
            if self.backup_builder.stage is BackupBuilderStage.CREDENTIAL:
                return InputPrompt(
                    label="Credential reference",
                    value=self.backup_builder_input,
                    placeholder="env:NAME or vaultconfig:PROFILE:KEY",
                    enter_action="connect",
                    hint="Enter connects · Esc cancels",
                )

        if self.mode == "exclusion-advanced" and self.exclusion_editor is not None:
            return InputPrompt(
                label="Ignore pattern",
                value=self.exclusion_editor.advanced_buffer,
                placeholder="<pattern>",
                enter_action="add rule",
                hint="Enter adds rule · Esc cancels",
            )
        return None

    def _mode_label(self) -> str:
        if self._active_input_prompt() is not None:
            return "INPUT"
        labels = {
            None: "BROWSE",
            "go": "GO",
            "confirm": "CONFIRM",
            "help": "HELP",
            "settings": "SETTINGS",
            "remote-accounts": "ACCOUNTS",
            "remote-account-add": "ACCOUNTS",
            "endpoint-select": "ENDPOINT",
            "job-builder": "JOB",
            "transfer": "TRANSFER",
            "exclusions": "EXCLUSIONS",
            "exclusion-manager": "EXCLUSIONS",
            "exclusion-advanced": "EXCLUSIONS",
            "job-library": "JOBS",
            "backup-builder": "BACKUP",
            "job-plan": "JOB PLAN",
        }
        return labels.get(self.mode, "BROWSE")

    def _header_fragments(self, width: int) -> list[tuple[str, str]]:
        mode_label = self._mode_label()
        input_active = mode_label == "INPUT"
        badge = f"[{mode_label}]"
        if self.mode is None and self.loaded_job_profile is not None:
            badge += f" JOB {self.loaded_job_profile.name}"
        badge_style = "class:mode-input" if input_active else "class:mode-badge"
        title = f" CloudHopper {__version__}"
        if width <= len(badge) + 1:
            return [(badge_style, self._truncate(badge, width) + "\n")]

        title = self._truncate(title, width - len(badge) - 1)
        spacer = " " * max(1, width - len(title) - len(badge))
        return [
            ("class:app-title", title),
            ("", spacer),
            (badge_style, badge),
            ("", "\n"),
        ]

    def _fit_input_shortcut_help(self, prompt: InputPrompt, width: int) -> str:
        items = [
            f"[Enter] {prompt.enter_action}",
            "[Esc] cancel",
            "[Backspace] delete",
        ]
        while items and len("  ".join(items)) > width:
            items.pop()
        return f"{'  '.join(items)}\n" if items else ""

    def _fit_shortcut_help(self, key_help: str, width: int) -> str:
        items = [item.strip() for item in key_help.strip().split("|") if item.strip()]
        while items and len(" | ".join(items)) > width:
            items.pop()
        return f"{' | '.join(items)}\n" if items else ""

    def _fit_footer_actions(self, actions: list[FooterAction], width: int) -> str:
        items = [
            f"{action.key} {action.label}"
            for action in sorted(
                actions, key=lambda action: action.priority, reverse=True
            )
        ]
        while items and len(" | ".join(items)) > width:
            items.pop()
        return f"{' | '.join(items)}\n" if items else ""

    def _browse_footer_actions(self) -> list[FooterAction]:
        actions = [
            FooterAction("Tab", "pane", 100),
            FooterAction("Enter", "open", 90),
            FooterAction("Space", "mark", 80),
            FooterAction("F5", "copy", 70),
            FooterAction("N", "new job", 60),
            FooterAction("J", "jobs", 50),
        ]
        if self.loaded_job_profile is not None:
            actions.append(FooterAction("P", "plan", 40))
            if (
                self.backup_plan is not None
                and self.backup_plan.can_run
                and not self.backup_plan_loading
                and not self.backup_run_loading
            ):
                actions.append(FooterAction("R", "run", 30))
        actions.append(FooterAction("?", "help", 10))
        return actions

    def _job_plan_footer_actions(self) -> list[FooterAction]:
        if self.job_delete_confirm:
            return [
                FooterAction("Y", "confirm deletions", 100),
                FooterAction("n", "cancel", 90),
                FooterAction("Esc", "cancel", 80),
            ]
        if self.job_run_confirm:
            return [
                FooterAction("Y", "confirm run", 100),
                FooterAction("n", "cancel", 90),
                FooterAction("Esc", "cancel", 80),
            ]
        actions = [FooterAction("P", "replan", 100)]
        if (
            self.backup_plan is not None
            and self.backup_plan.can_run
            and not self.backup_plan_loading
            and not self.backup_run_loading
        ):
            actions.append(FooterAction("R", "run", 90))
        actions.append(FooterAction("Esc", "back", 10))
        return actions

    def _status_fragments(self, width: int) -> list[tuple[str, str]]:
        message = self.status_message
        labels = {"info": "INFO", "success": "OK", "warning": "WARN", "error": "ERROR"}
        styles = {
            "info": "class:status",
            "success": "class:success",
            "warning": "class:warning",
            "error": "class:error",
        }
        prefix = self._truncate(f" {labels[message.level]}  ", width)
        status = self._truncate(message.text, max(0, width - len(prefix)))
        return [(styles[message.level], (prefix + status).ljust(width))]

    def _render_input_prompt(self, width: int) -> list[tuple[str, str]]:
        prompt = self._active_input_prompt()
        if prompt is None:
            return []

        value = "********" if prompt.secret and prompt.value else prompt.value
        display_value = self._truncate_input(
            value or prompt.placeholder, max(0, width - 3)
        )
        value_style = "class:input-field" if value else "class:input-hint"
        fragments = [
            ("class:input-border", "╭─ "),
            ("class:input-label", "INPUT"),
            ("class:input-border", " · "),
            ("class:input-label", prompt.label),
            ("class:input-border", "\n│ "),
            (value_style, display_value),
            ("class:input-caret", "▌"),
            ("class:input-border", "\n╰─ "),
        ]
        if prompt.hint:
            fragments.append(("class:input-hint", prompt.hint))
        fragments.append(("class:input-border", "\n"))
        return fragments

    def _finish_render(
        self,
        fragments: list[tuple[str, str]],
        key_help: str | list[FooterAction],
        width: int,
    ) -> FormattedText:
        fragments.extend(self._render_input_prompt(width))
        fragments.append(("class:separator", "─" * max(1, width) + "\n"))
        prompt = self._active_input_prompt()
        if prompt is not None:
            shortcut_help = self._fit_input_shortcut_help(prompt, width - 1)
        elif isinstance(key_help, str):
            shortcut_help = self._fit_shortcut_help(key_help, width - 1)
        else:
            shortcut_help = self._fit_footer_actions(key_help, width - 1)
        if shortcut_help:
            fragments.append(("", shortcut_help))
        fragments.extend(self._status_fragments(width))
        return FormattedText(fragments)

    def _render(self) -> FormattedText:  # noqa: C901
        width = shutil.get_terminal_size((100, 24)).columns
        narrow = width < 90
        fragments = self._header_fragments(width)
        fragments.append(("class:separator", "─" * max(1, width) + "\n"))
        if self.mode == "exclusions":
            key_help = (
                "j/k move | x toggle exact | E rules | f extension | "
                "b basename | a advanced | Enter done | Esc back\n"
            )
        elif self.mode == "job-library":
            key_help = (
                "Enter load | E edit | i import | e export | "
                "r validate | d remove local | Esc back\n"
                if width >= 90
                else "Enter load | E edit | i/e | r | d | Esc back\n"
            )
        elif self.mode == "exclusion-manager":
            key_help = (
                "j/k select rule | x exact | f extension | b basename | "
                "d remove | a advanced | Esc back\n"
            )
        elif self.mode == "backup-builder":
            if width < 90:
                if (
                    self.backup_builder is not None
                    and self.backup_builder.stage is BackupBuilderStage.PLAN
                ):
                    key_help = "s save | R run | e rules | Esc back\n"
                else:
                    key_help = "j/k | Enter | s select | p/n path | Esc back\n"
            elif (
                self.backup_builder is not None
                and self.backup_builder.stage is BackupBuilderStage.PLAN
            ):
                key_help = "s save | R run | e edit exclusions | Esc back\n"
            else:
                key_help = (
                    "j/k select | Enter continue/browse | s use current | r refresh | "
                    "p/n enter path | e exclusions | Esc back\n"
                )
        elif self.mode == "job-plan":
            key_help = self._job_plan_footer_actions()
        elif self.mode == "exclusion-advanced":
            key_help = "Enter add rule | Esc cancel\n"
            builder = self.job_builder
            if self.job_builder_input_field is not None:
                key_help = "Enter accept | Esc cancel field\n"
            elif builder is not None and builder.stage is JobBuilderStage.REVIEW:
                key_help = "S save job | Esc cancel\n"
            elif builder is not None and builder.stage is JobBuilderStage.EXCLUSIONS:
                if self._job_builder_source_is_local():
                    key_help = (
                        "j/k select | Enter visual editor | S continue | Esc cancel\n"
                    )
                else:
                    key_help = (
                        "j/k select | Enter continue | a add | d remove | "
                        "S continue | Esc cancel\n"
                    )
            elif builder is not None and builder.stage is JobBuilderStage.OPTIONS:
                key_help = "j/k select | Enter toggle/edit | S review | Esc cancel\n"
            else:
                key_help = "j/k select | Enter continue | Esc cancel\n"
        elif self.mode == "endpoint-select":
            key_help = (
                "j/k select | Enter open | S select folder | Enter accept | Esc back\n"
            )
        elif self.mode == "remote-accounts":
            key_help = "j/k select | A add | E edit | T test | D remove | Esc back\n"
        elif self.mode == "remote-account-add":
            key_help = "Enter continue | 1/2/3 storage choice | Esc cancel\n"
        elif self.mode == "settings":
            key_help = (
                "j/k select | Enter edit/toggle | S save | T test rclone | "
                "Esc back\n"
            )
        elif self.mode == "confirm":
            key_help = "y confirm | n/Esc cancel\n"
        elif self.mode == "help":
            key_help = "Any key closes help\n"
        elif self.mode == "transfer":
            key_help = "Ctrl-C exit CloudHopper\n"
        else:
            key_help = self._browse_footer_actions()
        if self.mode == "endpoint-select":
            fragments.extend(self._render_endpoint_select(width))
        elif self.mode == "remote-accounts":
            fragments.extend(self._render_remote_accounts(width))
        elif self.mode == "remote-account-add":
            fragments.extend(self._render_remote_account_add(width))
        elif self.mode == "settings":
            fragments.extend(self._render_settings(width))
        elif self.mode == "job-library":
            fragments.extend(self._render_job_library(width))
        elif self.mode == "job-builder":
            fragments.extend(self._render_job_builder(width))
        elif self.mode == "backup-builder":
            fragments.extend(self._render_backup_builder(width))
        elif self.mode == "job-plan":
            fragments.extend(self._render_loaded_job_plan(width))
        elif self.mode in {
            "exclusions",
            "exclusion-manager",
            "exclusion-advanced",
        }:
            fragments.extend(self._render_exclusion_editor(width))
        elif narrow:
            label = "LEFT" if self.active_index == 0 else "RIGHT"
            fragments.extend(
                self._render_pane(self.active, label, max(24, width - 2), active=True)
            )
            fragments.append(("", f"\nOther: {self.other.location.display}\n"))
        else:
            half = max(32, (width - 3) // 2)
            left_rows = self._pane_rows(self.left, "LEFT", half, self.active_index == 0)
            right_rows = self._pane_rows(
                self.right, "RIGHT", half, self.active_index == 1
            )
            count = max(len(left_rows), len(right_rows))
            for index in range(count):
                left_row = (
                    left_rows[index]
                    if index < len(left_rows)
                    else PaneRow("", " " * half)
                )
                right_row = (
                    right_rows[index]
                    if index < len(right_rows)
                    else PaneRow("", " " * half)
                )
                fragments.append((left_row.style, left_row.text))
                fragments.append(("class:separator", " │ "))
                fragments.append((right_row.style, right_row.text))
                fragments.append(("", "\n"))

        fragments.extend(self._modal_fragments(width))
        return self._finish_render(fragments, key_help, width)

    def _render_loaded_job_plan(self, width: int) -> list[tuple[str, str]]:
        profile = self.loaded_job_profile
        if profile is None:
            lines = ["No portable job is loaded."]
        else:
            source = (
                self.left if profile.operation.source_side == "left" else self.right
            )
            destination = (
                self.left
                if profile.operation.destination_side == "left"
                else self.right
            )
            lines = [
                f"Portable job: {profile.name}",
                (
                    f"Operation: {profile.operation.mode} / "
                    f"{profile.operation.direction}"
                ),
                f"Source: {source.location.display}",
                f"Destination: {destination.location.display}",
                f"Exclusions: {len(profile.filters.exclude)} rule(s)",
            ]
            if self.backup_plan_loading:
                lines.append("Calculating plan. No transfer or deletion is started.")
            elif self.backup_plan is not None:
                lines.extend(self._backup_plan_lines(self.backup_plan))
                if self.backup_plan.sync:
                    lines.append(
                        "Delete candidates, moved to Drime trash after confirmation: "
                        f"{len(self.backup_plan.deletion_candidates)}"
                    )
                    lines.extend(
                        f"Delete candidate: {item.relative_path}"
                        for item in self.backup_plan.deletion_candidates[:5]
                    )
            if self.job_delete_confirm:
                lines.append(
                    "CONFIRM: move reviewed destination-only files to Drime trash?"
                )
                lines.append("Press Y to confirm or n/Esc to cancel.")
            elif self.job_run_confirm:
                lines.append("CONFIRM: run this reviewed plan?")
                lines.append("Press Y to confirm or n/Esc to cancel.")
            if self.backup_run_loading:
                lines.append(
                    "Portable job is running. Progress appears in the status line."
                )
        return [
            (
                self._validation_line_style(line),
                self._truncate(line, width - 1) + "\n",
            )
            for line in lines
        ]

    def _render_backup_builder(self, width: int) -> list[tuple[str, str]]:
        builder = self.backup_builder
        if builder is None:
            return [("", "No backup builder is active.\n")]
        lines = [
            f"Stage: {builder.stage.value}",
            f"Source root: {builder.source}",
            "Contents are copied, not the root directory name itself.",
        ]
        if builder.stage is BackupBuilderStage.PROVIDER:
            lines.extend(["Provider:", "  > Drime"])
        elif builder.stage is BackupBuilderStage.CREDENTIAL:
            lines.extend(
                [
                    "Credential reference (not the secret):",
                    "Enter env:NAME or vaultconfig:PROFILE:KEY in the input block.",
                ]
            )
        elif builder.stage is BackupBuilderStage.WORKSPACE:
            lines.append("Drime workspaces (r refresh):")
            if not builder.workspace_refs:
                lines.append("  [no workspaces]")
            for index, workspace in enumerate(builder.workspace_refs):
                pointer = ">" if index == builder.workspace_index else " "
                lines.append(f"{pointer} {workspace.name}  id={workspace.id}")
        elif builder.stage is BackupBuilderStage.DESTINATION:
            workspace = builder.workspace
            lines.extend(
                [
                    f"Workspace: {workspace.name if workspace else 'not selected'}",
                    f"Destination path: /{builder.destination_path}",
                    f"Browser path: /{builder.current_folder_path}",
                ]
            )
            if builder.destination_create_segments:
                lines.append(
                    "Will create: /" + ", /".join(builder.destination_create_segments)
                )
            for index, folder in enumerate(builder.folder_entries):
                pointer = ">" if index == builder.folder_index else " "
                lines.append(f"{pointer} {folder.name}/")
            if not builder.folder_entries:
                lines.append("  [no folders]")
        elif builder.stage is BackupBuilderStage.EXCLUSIONS:
            lines.append("Exclusions:")
            lines.extend(f"  {rule}" for rule in builder.exclude_rules)
            if not builder.exclude_rules:
                lines.append("  [none]")
        elif builder.stage in {
            BackupBuilderStage.REVIEW,
            BackupBuilderStage.PLAN,
            BackupBuilderStage.RUN,
        }:
            workspace = builder.workspace
            lines.extend(
                [
                    f"Provider: {builder.provider}",
                    f"Credential reference: {builder.credential_ref}",
                    (
                        f"Workspace: {workspace.name} (id={workspace.id})"
                        if workspace
                        else "Workspace: none"
                    ),
                    f"Destination: /{builder.destination_path}",
                    f"Exclusions: {len(builder.exclude_rules)} rule(s)",
                    "delete 0 files",
                ]
            )
            if builder.destination_create_segments:
                lines.append(
                    "Will create: /" + ", /".join(builder.destination_create_segments)
                )
        if builder.stage is BackupBuilderStage.REVIEW:
            lines.append("Press Enter to calculate the hash-aware backup plan.")
        elif builder.stage in {BackupBuilderStage.PLAN, BackupBuilderStage.RUN}:
            lines.extend(self._backup_plan_lines(self.backup_plan))
        if self.backup_plan_loading:
            lines.append("Calculating plan. No destination changes are made.")
        if self.backup_run_loading:
            lines.append("Backup is running. Progress appears in the status line.")
        return [
            (
                "class:selection"
                if line.lstrip().startswith("> ")
                else self._validation_line_style(line),
                self._truncate(line, width - 1) + "\n",
            )
            for line in lines
        ]

    def _validation_line_style(self, line: str) -> str:
        if line.startswith("Run blocked:"):
            return "class:error"
        if line.startswith(("Conflict:", "Issue:", "Warning:", "CONFIRM:")):
            return "class:warning"
        if line.startswith("Result:") and self.backup_result is not None:
            if self.backup_result.status in {"no_op", "completed"}:
                return "class:success"
            if self.backup_result.status == "completed_with_warnings":
                return "class:warning"
            return "class:error"
        return ""

    def _backup_plan_lines(self, plan: BackupPlan | None) -> list[str]:
        if plan is None:
            return ["Plan not available."]
        conflict_count = len(plan.conflicts) + len(plan.conflict_files)
        lines = [
            f"Scan: {plan.source_files} files / {self._human_size(plan.source_bytes)}",
            (
                f"Included: {plan.included_files} files / "
                f"{self._human_size(plan.included_bytes)}"
            ),
            (
                f"Excluded: {plan.excluded_files} files / "
                f"{self._human_size(plan.excluded_bytes)}"
            ),
            (
                f"Server-verified unchanged: {len(plan.skip_files)} files / "
                f"{self._human_size(plan.skip_bytes)}"
            ),
            (
                f"Upload: {len(plan.upload_files)} files / "
                f"{self._human_size(plan.upload_bytes)}"
            ),
            f"Conflicts: {conflict_count}  |  Scan issues: {len(plan.issues)}",
            (
                "Exact SHA-256 verification after transfer: required"
                if plan.profile.comparison.verify_after_upload
                else "Exact SHA-256 verification after transfer: disabled"
            ),
            (
                "Preserve client mtime: yes"
                if plan.profile.comparison.preserve_mtime
                else "Preserve client mtime: no"
            ),
            "Run blocked: resolve conflicts or incomplete scan issues"
            if not plan.can_run
            else (
                "Press R to run this portable sync plan"
                if plan.sync
                else "Press R to run this backup-only plan"
            ),
        ]
        for conflict in plan.conflicts[:5]:
            lines.append(f"Conflict: {conflict.relative_path}: {conflict.reason}")
        for planned in plan.conflict_files[:5]:
            lines.append(f"Conflict: {planned.relative_path}: {planned.reason}")
        for issue in plan.issues[:5]:
            lines.append(
                f"Issue: {issue.relative_path or 'source root'}: {issue.message}"
            )
        if self.backup_result is not None:
            lines.append(f"Result: {self.backup_result.status}")
            lines.extend(
                f"Warning: {warning}" for warning in self.backup_result.warnings
            )
        return lines

    def _render_exclusion_editor(self, width: int) -> list[tuple[str, str]]:
        editor = self.exclusion_editor
        if self.exclusion_loading:
            lines = ["Scanning local source tree..."]
        elif editor is None:
            lines = ["No local source scan is available."]
        elif self.mode == "exclusion-advanced":
            lines = [
                "Ignore-pattern editor",
                (
                    "Type a syncengine ignore pattern. Start with ! to include "
                    "matching paths."
                ),
            ]
        elif self.mode == "exclusion-manager":
            lines = [f"Exclusion rules for {editor.root}"]
            selected_row = editor.selected_row
            if selected_row is not None:
                lines.append(f"Context item: {selected_row.entry.relative_path}")
            impacts = editor.rule_impacts
            if not impacts:
                lines.append("  [no rules]")
            else:
                for impact in impacts:
                    selected = ">" if impact.index == editor.rule_cursor else " "
                    if impact.newly_included_files:
                        result = (
                            f"remove: include {impact.newly_included_files} files / "
                            f"{self._human_size(impact.newly_included_bytes)}"
                        )
                    elif impact.newly_excluded_files:
                        result = (
                            f"remove: exclude {impact.newly_excluded_files} files / "
                            f"{self._human_size(impact.newly_excluded_bytes)}"
                        )
                    else:
                        result = "remove: no net file change"
                    lines.append(
                        self._truncate(
                            f"{selected} {impact.index + 1:>3} "
                            f"{impact.pattern}  {result}",
                            width - 1,
                        )
                    )
        else:
            lines = [f"Source tree: {editor.root}"]
            rows = editor.rows
            visible_rows = max(6, shutil.get_terminal_size((100, 24)).lines - 12)
            if rows:
                editor.cursor = max(0, min(editor.cursor, len(rows) - 1))
                start = max(0, editor.cursor - visible_rows // 2)
                end = min(len(rows), start + visible_rows)
                start = max(0, end - visible_rows)
                for index in range(start, end):
                    row = rows[index]
                    pointer = ">" if index == editor.cursor else " "
                    suffix = "/" if row.entry.is_dir else ""
                    size = (
                        f" {self._human_size(row.entry.size)}"
                        if row.entry.is_file
                        else ""
                    )
                    rule = (
                        f"  excluded by {row.matching_pattern}"
                        if row.matching_pattern
                        else ""
                    )
                    lines.append(
                        self._truncate(
                            f"{pointer}{row.marker} {row.entry.relative_path}{suffix}"
                            f"{size}{rule}",
                            width - 1,
                        )
                    )
            else:
                lines.append("  [empty source]")
            selected_row = editor.selected_row
            if selected_row is not None:
                lines.append(
                    self._truncate(
                        f"Selected: {selected_row.entry.relative_path}"
                        f"  matching rule: {selected_row.matching_pattern or 'none'}",
                        width - 1,
                    )
                )

        if editor is not None:
            summary = editor.summary
            lines.append(
                self._truncate(
                    f"Included: {summary.included_files} files / "
                    f"{self._human_size(summary.included_bytes)}  |  "
                    f"Excluded: {summary.excluded_files} files / "
                    f"{self._human_size(summary.excluded_bytes)}",
                    width - 1,
                )
            )
            lines.append(
                self._truncate(
                    f"Skipped symlinks: {summary.symlinks}  |  "
                    f"Unreadable paths: {summary.unreadable_paths}",
                    width - 1,
                )
            )
        return [
            (
                "class:selection"
                if line.startswith(">")
                else "class:muted"
                if "[~]" in line or "excluded by" in line
                else "",
                line + "\n",
            )
            for line in lines
        ]

    def _modal_fragments(self, width: int) -> list[tuple[str, str]]:
        if self.mode == "confirm":
            destination = (
                self.pending_destination.display if self.pending_destination else "?"
            )
            names = ", ".join(entry.name for entry in self.pending_entries[:5])
            if len(self.pending_entries) > 5:
                names += f", +{len(self.pending_entries) - 5} more"
            return [
                (
                    "class:dialog",
                    self._truncate(f" COPY -> {destination}: {names}", width - 1)
                    + "\n",
                ),
                (
                    "class:warning",
                    self._truncate(
                        " Existing destination files may be overwritten.", width - 1
                    )
                    + "\n",
                ),
                ("", " y=yes | n/Esc=no\n"),
            ]
        if self.mode == "help":
            lines = [
                ("class:title", "Navigation\n"),
                ("", "  j/k, ↑/↓      move\n"),
                ("", "  Enter         open\n"),
                ("", "  h, Backspace  parent\n"),
                ("", "  Tab           switch pane\n"),
                ("", "  Space         mark entry\n"),
                ("", "  g             go to location\n"),
                ("class:title", "\nActions\n"),
                ("", "  c, F5         review and copy\n"),
                ("", "  A             accounts\n"),
                ("", "  E             endpoint\n"),
                ("", "  e             exclusions\n"),
                ("", "  ,             settings\n"),
                ("class:title", "\nJobs\n"),
                ("", "  J             job library\n"),
                ("", "  N             New Job (C alias)\n"),
                ("", "  P             plan loaded job\n"),
            ]
            if (
                self.backup_plan is not None
                and self.backup_plan.can_run
                and not self.backup_plan_loading
                and not self.backup_run_loading
            ):
                lines.append(("", "  R             run reviewed plan\n"))
            lines.extend(
                [
                    ("class:title", "\nApplication\n"),
                    ("", "  ?             help\n"),
                    ("", "  q             quit\n"),
                    ("class:dim", "Any key closes help.\n"),
                ]
            )
            return lines
        if self.mode == "transfer":
            return [
                (
                    "class:dialog",
                    (
                        " Transfer running; rclone status below. "
                        "Ctrl-C exits CloudHopper.\n"
                    ),
                )
            ]
        return []

    def _render_pane(
        self, pane: PaneState, label: str, width: int, active: bool
    ) -> list[tuple[str, str]]:
        return [
            (row.style, row.text + "\n")
            for row in self._pane_rows(pane, label, width, active)
        ]

    def _pane_rows(
        self, pane: PaneState, label: str, width: int, active: bool
    ) -> list[PaneRow]:
        marker = ">" if active else " "
        header = self._truncate(f"{marker} {label}: {pane.location.display}", width)
        rows = [
            PaneRow(
                "class:pane-active-header" if active else "class:pane-inactive-header",
                header.ljust(width),
            )
        ]
        if pane.loading:
            rows.append(PaneRow("class:muted", "  [loading]".ljust(width)))
        if pane.error:
            error = self._truncate(f"  ! {pane.error}", width)
            rows.append(PaneRow("class:error", error.ljust(width)))

        visible_rows = max(6, shutil.get_terminal_size((100, 24)).lines - 9)
        if pane.entries:
            start = max(0, pane.cursor - visible_rows // 2)
            end = min(len(pane.entries), start + visible_rows)
            start = max(0, end - visible_rows)
            for index in range(start, end):
                entry = pane.entries[index]
                selected = index == pane.cursor and active
                marked = entry.name in pane.marked
                cursor = ">" if selected else " "
                mark = "*" if marked else " "
                suffix = "/" if entry.is_dir else ""
                size = (
                    ""
                    if entry.is_dir or entry.size is None
                    else self._human_size(entry.size)
                )
                prefix = f"{cursor}{mark} "
                available_name = max(8, width - len(prefix) - 12)
                name = self._truncate(entry.name + suffix, available_name)
                row = self._truncate(
                    f"{prefix}{name:<{available_name}} {size:>9}", width
                )
                style = (
                    "class:selection"
                    if selected
                    else "class:marked"
                    if marked
                    else "class:directory"
                    if entry.is_dir
                    else ""
                )
                rows.append(PaneRow(style, row.ljust(width)))
        elif not pane.loading and not pane.error:
            rows.append(PaneRow("class:muted", "  [empty]".ljust(width)))
        return rows

    @staticmethod
    def _truncate_input(value: str, width: int) -> str:
        if len(value) <= width:
            return value
        if width <= 0:
            return ""
        if width == 1:
            return value[-1:]
        return "…" + value[-(width - 1) :]

    @staticmethod
    def _truncate(text: str, width: int) -> str:
        if len(text) <= width:
            return text
        if width <= 1:
            return text[:width]
        return text[: width - 1] + "…"

    @staticmethod
    def _human_size(size: int) -> str:
        value = float(size)
        for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
            if value < 1024 or unit == "TiB":
                return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
            value /= 1024
        return str(size)

    async def _run_async(self) -> None:
        await self._discover_remotes()
        await asyncio.gather(self._load(self.left), self._load(self.right))
        await self.application.run_async()

    def run(self) -> None:
        asyncio.run(self._run_async())


def run_tui(config: AppConfig) -> None:
    CloudHopperTUI(config).run()
