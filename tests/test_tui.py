import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from cloudhopper.config import load_config
from cloudhopper.jobs import BackupProfileStore, JobStore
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
    RcloneEndpoint,
    RcloneSpec,
)
from cloudhopper.models import Entry, Location
from cloudhopper.remotes import RemoteAccount, RemoteAccountStore
from cloudhopper.tui.app import CloudHopperTUI
from cloudhopper.tui.backup_builder import BackupBuilder, BackupBuilderStage
from cloudhopper.tui.exclusions import BackupExclusionEditor
from cloudhopper.tui.presentation import InputPrompt
from cloudhopper.tui.theme import build_cloudhopper_style


def _saved_profile(source: Path) -> BackupProfile:
    return BackupProfile(
        schema_version=1,
        profile_id="saved-profile",
        name="saved-job",
        source=LocalSource(source),
        destination=DrimeDestination(
            "env:DRIME_TOKEN", 123, "notebook", "backup/my_pc"
        ),
        filters=FilterSpec(("*.tmp",)),
        comparison=ComparisonSpec(preserve_mtime=False),
        rclone=RcloneSpec(transfers=4, checkers=8),
    )


def _portable_job(
    source: Path, *, mode: str = "copy", direction: str = "left-to-right"
) -> JobProfile:
    local = LocalEndpoint(source)
    drime = DrimeEndpoint("drime-work", 123, "notebook", "backups/project")
    left, right = (local, drime) if direction == "left-to-right" else (drime, local)
    return JobProfile(
        schema_version=2,
        profile_id="portable-job",
        name="portable-job",
        left=left,
        right=right,
        operation=OperationSpec(mode=mode, direction=direction),
        filters=FilterSpec(("*.tmp",)),
    )


def test_tui_installs_color_style_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    app = CloudHopperTUI(load_config(data_dir=tmp_path))

    selection = app.application.style.get_attrs_for_style_str("class:selection")
    assert selection.color is not None
    assert selection.bgcolor is not None
    assert app.application.style.get_attrs_for_style_str("class:app-title").bold


def test_tui_uses_monochrome_style_when_no_color_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    style = app.application.style

    selection = style.get_attrs_for_style_str("class:selection")
    active_pane = style.get_attrs_for_style_str("class:pane-active-header")
    input_field = style.get_attrs_for_style_str("class:input-field")
    assert not selection.color and not selection.bgcolor
    assert selection.bold and selection.reverse
    assert active_pane.bold and active_pane.reverse
    assert input_field.reverse


def test_build_cloudhopper_monochrome_style_keeps_structural_emphasis():
    style = build_cloudhopper_style(color=False)

    assert style.get_attrs_for_style_str("class:selection").reverse
    assert style.get_attrs_for_style_str("class:mode-input").bold
    assert style.get_attrs_for_style_str("class:input-caret").reverse


def test_header_shows_a_width_aware_mode_badge(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))

    wide_header = app._header_fragments(80)
    wide_text = "".join(text for _style, text in wide_header)
    assert len(wide_text.rstrip("\n")) == 80
    assert wide_header[0][0] == "class:app-title"
    assert ("class:mode-badge", "[BROWSE]") in wide_header

    app.mode = "settings"
    narrow_text = "".join(text for _style, text in app._header_fragments(50))
    assert len(narrow_text.rstrip("\n")) <= 50
    assert "[SETTINGS]" in narrow_text
    app.settings_input_field = "rclone-executable"
    input_header = app._header_fragments(50)
    assert ("class:mode-input", "[INPUT]") in input_header
    assert any(
        style == "class:separator" and text.startswith("─")
        for style, text in app._render()
    )


def test_input_shortcut_help_overrides_navigation_and_prioritizes_enter(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = "go"

    fragments = list(app._render())
    help_line = next(text for _style, text in fragments if "[Enter]" in text)
    assert "[Enter] open" in help_line
    assert "[Esc] cancel" in help_line
    assert "[Backspace] delete" in help_line
    assert "Tab pane" not in help_line

    prompt = InputPrompt("Destination path", "", enter_action="preview path")
    narrow_help = app._fit_input_shortcut_help(prompt, 49)
    assert "[Enter] preview path" in narrow_help
    assert "[Esc] cancel" in narrow_help
    assert "[Backspace] delete" not in narrow_help


def test_shortcut_footer_follows_the_screen_body(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    text = "".join(fragment[1] for fragment in app._render())

    assert text.index("LEFT:") < text.index("Tab pane") < text.index("Ready")
    assert "F5 copy" in text


def test_shortcut_footer_drops_rightmost_actions_to_fit(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))

    footer = app._fit_shortcut_help(
        "Tab pane | g go | Space mark | F5 copy | B backup | ? help\n", 40
    )

    assert len(footer.rstrip("\n")) <= 40
    assert "Tab pane" in footer
    assert "F5 copy" in footer
    assert "B backup" not in footer


def test_help_screen_lists_shortcuts_by_category(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = "help"
    text = "".join(fragment[1] for fragment in app._render())

    assert text.index("Navigation") < text.index("Actions") < text.index("Jobs")
    assert text.index("Jobs") < text.index("Application")
    assert "c, F5" in text
    assert "P             plan loaded job" in text
    assert "R             run reviewed plan" not in text
    assert "Any key closes help." in text

    app.backup_plan = SimpleNamespace(can_run=True)
    text = "".join(fragment[1] for fragment in app._render())
    assert "R             run reviewed plan" in text


def test_status_footer_and_separator_fill_terminal_width(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.status = "A" * 100

    fragments = list(app._finish_render([], "", 50))
    separator = next(item for item in fragments if item[0] == "class:separator")
    status = fragments[-1]

    assert len(separator[1].rstrip("\n")) == 50
    assert status[0] == "class:status"
    assert len(status[1]) == 50
    assert status[1].startswith(" INFO  ")
    assert "…" in status[1]


def test_browser_pane_headers_use_full_width_semantic_styles(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    monkeypatch.setattr(
        tui_app.shutil,
        "get_terminal_size",
        lambda *_args: SimpleNamespace(columns=100, lines=24),
    )

    fragments = list(app._render())
    active = next(
        text for style, text in fragments if style == "class:pane-active-header"
    )
    inactive = next(
        text for style, text in fragments if style == "class:pane-inactive-header"
    )
    assert active.startswith("> LEFT:")
    assert inactive.startswith("  RIGHT:")
    assert len(active) == len(inactive) == 48
    assert ("class:separator", " │ ") in fragments

    app.active_index = 1
    fragments = list(app._render())
    active = next(
        text for style, text in fragments if style == "class:pane-active-header"
    )
    inactive = next(
        text for style, text in fragments if style == "class:pane-inactive-header"
    )
    assert active.startswith("> RIGHT:")
    assert inactive.startswith("  LEFT:")

    monkeypatch.setattr(
        tui_app.shutil,
        "get_terminal_size",
        lambda *_args: SimpleNamespace(columns=50, lines=24),
    )
    fragments = list(app._render())
    active = next(
        text for style, text in fragments if style == "class:pane-active-header"
    )
    assert active.startswith("> RIGHT:")
    assert len(active.rstrip("\n")) == 48


def test_browser_rows_use_semantic_entry_and_pane_state_styles(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    monkeypatch.setattr(
        tui_app.shutil,
        "get_terminal_size",
        lambda *_args: SimpleNamespace(columns=100, lines=24),
    )
    app.left.entries = [
        Entry("selected.txt", is_dir=False, size=12),
        Entry("marked.txt", is_dir=False, size=5),
        Entry("folder", is_dir=True),
    ]
    app.left.marked = {"selected.txt", "marked.txt"}

    fragments = list(app._render())
    selected = next(text for style, text in fragments if style == "class:selection")
    marked = next(text for style, text in fragments if style == "class:marked")
    directory = next(text for style, text in fragments if style == "class:directory")
    assert selected.startswith(">* selected.txt")
    assert len(selected) == 48
    assert marked.startswith(" * marked.txt")
    assert len(marked) == 48
    assert directory.startswith("   folder/")
    assert len(directory) == 48

    app.left.entries = []
    app.left.loading = True
    app.left.error = "scan failed"
    fragments = list(app._render())
    assert any(
        style == "class:muted" and "[loading]" in text for style, text in fragments
    )
    error = next(text for style, text in fragments if style == "class:error")
    assert error.startswith("  ! scan failed")

    app.left.loading = False
    app.left.error = None
    fragments = list(app._render())
    assert any(
        style == "class:muted" and "[empty]" in text for style, text in fragments
    )


def test_input_prompt_is_data_only_and_immutable():
    prompt = InputPrompt(
        label="Drime API token",
        value="secret-value",
        secret=True,
        placeholder="<token>",
        enter_action="continue",
        hint="Secret input is not displayed",
    )

    assert (
        prompt.label,
        prompt.value,
        prompt.secret,
        prompt.placeholder,
        prompt.enter_action,
        prompt.hint,
    ) == (
        "Drime API token",
        "secret-value",
        True,
        "<token>",
        "continue",
        "Secret input is not displayed",
    )
    with pytest.raises(AttributeError):
        prompt.value = "changed"


@pytest.mark.parametrize(
    ("mode", "field_attribute", "value_attribute", "field", "value", "expected"),
    [
        (
            "go",
            None,
            "go_buffer",
            None,
            "local:/source",
            InputPrompt(
                "Go to location",
                "local:/source",
                placeholder="<local path or remote:path>",
                enter_action="open",
                hint="Enter opens this location",
            ),
        ),
        (
            "settings",
            "settings_input_field",
            "settings_input",
            "rclone-executable",
            "/usr/bin/rclone",
            InputPrompt(
                "rclone executable",
                "/usr/bin/rclone",
                placeholder="<path to rclone>",
                enter_action="accept",
                hint="Enter accepts · Esc cancels",
            ),
        ),
        (
            "settings",
            "settings_input_field",
            "settings_input",
            "rclone-config",
            "/home/user/rclone.conf",
            InputPrompt(
                "rclone config path",
                "/home/user/rclone.conf",
                placeholder="<optional config path>",
                enter_action="accept",
                hint="Enter accepts · Esc cancels",
            ),
        ),
        (
            "settings",
            "settings_input_field",
            "settings_input",
            "vaultconfig-dir",
            "/home/user/.config/vaultconfig",
            InputPrompt(
                "VaultConfig directory",
                "/home/user/.config/vaultconfig",
                placeholder="<VaultConfig directory>",
                enter_action="accept",
                hint="Enter accepts · Esc cancels",
            ),
        ),
        (
            "remote-account-add",
            "account_input_field",
            "account_input",
            "label",
            "Work",
            InputPrompt(
                "Account label",
                "Work",
                placeholder="<account label>",
                enter_action="continue",
                hint="Enter continues · Esc cancels",
            ),
        ),
        (
            "remote-account-add",
            "account_input_field",
            "account_input",
            "env-name",
            "CLOUDHOPPER_TOKEN",
            InputPrompt(
                "Environment variable name",
                "CLOUDHOPPER_TOKEN",
                placeholder="<VARIABLE_NAME>",
                enter_action="continue",
                hint="Enter continues · Esc cancels",
            ),
        ),
        (
            "remote-account-add",
            "account_input_field",
            "account_input",
            "token",
            "token-value",
            InputPrompt(
                "Drime API token",
                "token-value",
                secret=True,
                enter_action="continue",
                hint="Secret input is not displayed",
            ),
        ),
        (
            "remote-account-add",
            "account_input_field",
            "account_input",
            "passphrase",
            "passphrase-value",
            InputPrompt(
                "VaultConfig passphrase",
                "passphrase-value",
                secret=True,
                enter_action="continue",
                hint="Secret input is not displayed",
            ),
        ),
        (
            "remote-account-add",
            "account_input_field",
            "account_input",
            "passphrase-confirm",
            "passphrase-value",
            InputPrompt(
                "Confirm passphrase",
                "passphrase-value",
                secret=True,
                enter_action="continue",
                hint="Secret input is not displayed",
            ),
        ),
        (
            "remote-accounts",
            "account_input_field",
            "account_input",
            "test-password",
            "password-value",
            InputPrompt(
                "VaultConfig passphrase",
                "password-value",
                secret=True,
                enter_action="test",
                hint="Secret input is not displayed",
            ),
        ),
        (
            "endpoint-select",
            "endpoint_input_field",
            "endpoint_input",
            "local-path",
            "/srv/data",
            InputPrompt(
                "Local directory path",
                "/srv/data",
                placeholder="<directory>",
                enter_action="select",
                hint="Enter selects this directory · Esc cancels",
            ),
        ),
        (
            "endpoint-select",
            "endpoint_input_field",
            "endpoint_input",
            "rclone-path",
            "archive:backups",
            InputPrompt(
                "rclone path",
                "archive:backups",
                placeholder="<remote path, blank for root>",
                enter_action="select",
                hint="Enter selects this path · Esc cancels",
            ),
        ),
        (
            "endpoint-select",
            "endpoint_input_field",
            "endpoint_input",
            "vault-password",
            "password-value",
            InputPrompt(
                "VaultConfig passphrase",
                "password-value",
                secret=True,
                enter_action="connect",
                hint="Secret input is not displayed",
            ),
        ),
        (
            "job-library",
            "job_library_input_mode",
            "job_library_input",
            "import",
            "/tmp/job.toml",
            InputPrompt(
                "Import TOML path",
                "/tmp/job.toml",
                placeholder="<path/to/job.toml>",
                enter_action="import",
                hint="Enter accepts this path · Esc cancels",
            ),
        ),
        (
            "job-library",
            "job_library_input_mode",
            "job_library_input",
            "export",
            "/tmp/job.toml",
            InputPrompt(
                "Export TOML path",
                "/tmp/job.toml",
                placeholder="<path/to/job.toml>",
                enter_action="export",
                hint="Enter accepts this path · Esc cancels",
            ),
        ),
        (
            "job-builder",
            "job_builder_input_field",
            "job_builder_input",
            "name",
            "backup-job",
            InputPrompt(
                "Job name",
                "backup-job",
                placeholder="<job name>",
                enter_action="continue",
                hint="Enter accepts · Esc cancels",
            ),
        ),
        (
            "job-builder",
            "job_builder_input_field",
            "job_builder_input",
            "exclude",
            "*.tmp",
            InputPrompt(
                "Exclusion pattern",
                "*.tmp",
                placeholder="<pattern>",
                enter_action="add",
                hint="Enter accepts · Esc cancels",
            ),
        ),
        (
            "job-builder",
            "job_builder_input_field",
            "job_builder_input",
            "transfers",
            "4",
            InputPrompt(
                "rclone transfers",
                "4",
                placeholder="<blank = default>",
                enter_action="accept",
                hint="Enter accepts · Esc cancels",
            ),
        ),
        (
            "job-builder",
            "job_builder_input_field",
            "job_builder_input",
            "checkers",
            "8",
            InputPrompt(
                "rclone checkers",
                "8",
                placeholder="<blank = default>",
                enter_action="accept",
                hint="Enter accepts · Esc cancels",
            ),
        ),
    ],
)
def test_active_input_prompt_maps_existing_fields(
    tmp_path, mode, field_attribute, value_attribute, field, value, expected
):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = mode
    if field_attribute is not None:
        setattr(app, field_attribute, field)
    setattr(app, value_attribute, value)

    assert app._active_input_prompt() == expected


def test_active_input_prompt_maps_backup_and_exclusion_fields(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = "backup-builder"
    app.backup_builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.CREDENTIAL)
    app.backup_builder_input = "env:DRIME_TOKEN"

    assert app._active_input_prompt() == InputPrompt(
        "Credential reference",
        "env:DRIME_TOKEN",
        placeholder="env:NAME or vaultconfig:PROFILE:KEY",
        enter_action="connect",
        hint="Enter connects · Esc cancels",
    )

    app.backup_builder.stage = BackupBuilderStage.DESTINATION
    app.backup_builder_path_input = True
    app.backup_builder_input = "backups/project"
    assert app._active_input_prompt() == InputPrompt(
        "Destination path",
        "backups/project",
        placeholder="<destination path>",
        enter_action="preview path",
        hint="Enter previews this path · Esc cancels",
    )

    app.mode = "exclusion-advanced"
    app.exclusion_editor = BackupExclusionEditor(tmp_path, ())
    app.exclusion_editor.advanced_buffer = "*.cache"
    assert app._active_input_prompt() == InputPrompt(
        "Ignore pattern",
        "*.cache",
        placeholder="<pattern>",
        enter_action="add rule",
        hint="Enter adds rule · Esc cancels",
    )


def test_pending_input_values_render_only_in_the_shared_prompt_block(tmp_path):
    from cloudhopper.tui.job_builder import JobBuilderStage

    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))

    app.mode = "settings"
    app.settings_input_field = "rclone-executable"
    app.settings_input = "pending-rclone-executable"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.settings_input) == 1
    assert "CloudHopper Settings" in text
    assert "rclone executable:" in text

    app.mode = "remote-account-add"
    app.account_stage = "label"
    app.account_input_field = "label"
    app.account_label = "stored-account-label"
    app.account_input = "pending-account-label"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.account_input) == 1
    assert "Account label: stored-account-label" in text

    app.account_stage = "environment"
    app.account_input_field = "env-name"
    app.account_input = "PENDING_ENVIRONMENT_NAME"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.account_input) == 1
    assert "Environment variable name entry" in text

    app.account_stage = "token"
    app.account_input_field = "token"
    app.account_input = "pending-secret-token"
    text = "".join(fragment[1] for fragment in app._render())
    assert "pending-secret-token" not in text
    assert text.count("********") == 1
    assert "Drime API token entry" in text

    app.mode = "endpoint-select"
    app.endpoint_stage = "local-path"
    app.endpoint_input_field = "local-path"
    app.endpoint_input = "/pending/local/path"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.endpoint_input) == 1
    assert "Local directory path:" in text

    app.mode = "job-library"
    app.job_library_input_mode = "import"
    app.job_library_input = "/pending/import.toml"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.job_library_input) == 1
    assert "Import TOML path" in text
    assert "Import TOML path:" not in text

    source = tmp_path / "source"
    source.mkdir()
    app.left.location = Location.local(source)
    app.left.endpoint = LocalEndpoint(source)
    app.right.location = Location.remote_path("archive", "backups")
    app.right.endpoint = RcloneEndpoint("archive", "backups")
    app._start_job_builder()
    app.job_builder.name = "stored-job-name"
    app.job_builder_input_field = "name"
    app.job_builder_input = "pending-job-name"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.job_builder_input) == 1
    assert "Name: stored-job-name" in text

    app.job_builder.stage = JobBuilderStage.EXCLUSIONS
    app.job_builder.exclude_rules = ["*.stored"]
    app.job_builder_input_field = "exclude"
    app.job_builder_input = "*.pending"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.job_builder_input) == 1
    assert "*.stored" in text
    assert "Pattern: *.pending" not in text

    app.job_builder.stage = JobBuilderStage.OPTIONS
    app.job_builder.transfers = 4
    app.job_builder_index = 3
    app.job_builder_input_field = "transfers"
    app.job_builder_input = "99"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.job_builder_input) == 1
    assert "Rclone transfers: 4" in text

    app.mode = "backup-builder"
    app.backup_builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.CREDENTIAL)
    app.backup_builder_input = "env:PENDING_BACKUP_CREDENTIAL"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.backup_builder_input) == 1
    assert "in the input block" in text

    app.backup_builder.stage = BackupBuilderStage.DESTINATION
    app.backup_builder_path_input = True
    app.backup_builder_input = "backups/pending-destination"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.backup_builder_input) == 1
    assert "Browser path:" in text
    assert "Enter destination path:" not in text

    app.mode = "exclusion-advanced"
    app.exclusion_editor = BackupExclusionEditor(tmp_path, ())
    app.exclusion_editor.advanced_buffer = "pending-ignore-pattern"
    text = "".join(fragment[1] for fragment in app._render())
    assert text.count(app.exclusion_editor.advanced_buffer) == 1
    assert "Ignore-pattern editor" in text
    assert "Advanced exclusion or negation rule:" not in text


def test_render_active_input_prompt_uses_shared_block(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = "go"

    fragments = list(app._render())
    text = "".join(fragment[1] for fragment in fragments)

    assert "╭─ INPUT · Go to location" in text
    assert "<local path or remote:path>▌" in text
    assert "Go to [" not in text
    assert text.index("╭─ INPUT") < text.index("[Enter] open")
    assert ("class:input-caret", "▌") in fragments
    assert any(style == "class:input-border" for style, _text in fragments)
    assert any(style == "class:input-label" for style, _text in fragments)
    assert any(style == "class:input-hint" for style, _text in fragments)

    app.mode = "settings"
    app.settings_input_field = "rclone-executable"
    app.settings_input = "/usr/bin/rclone"
    fragments = list(app._render())
    text = "".join(fragment[1] for fragment in fragments)

    assert "╭─ INPUT · rclone executable" in text
    assert ("class:input-field", "/usr/bin/rclone") in fragments
    assert "Enter accepts · Esc cancels" in text


@pytest.mark.parametrize(
    ("mode", "field_attribute", "field", "value_attribute"),
    [
        ("remote-account-add", "account_input_field", "token", "account_input"),
        ("remote-account-add", "account_input_field", "passphrase", "account_input"),
        (
            "remote-account-add",
            "account_input_field",
            "passphrase-confirm",
            "account_input",
        ),
        ("remote-accounts", "account_input_field", "test-password", "account_input"),
        ("endpoint-select", "endpoint_input_field", "vault-password", "endpoint_input"),
    ],
)
@pytest.mark.parametrize("secret", ["x", "long-secret-value-" * 8])
def test_render_masks_active_secrets_to_fixed_width(
    tmp_path, mode, field_attribute, field, value_attribute, secret
):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = mode
    setattr(app, field_attribute, field)
    setattr(app, value_attribute, secret)
    if field in {"token", "passphrase", "passphrase-confirm"}:
        app.account_stage = field

    fragments = list(app._render())
    text = "".join(fragment[1] for fragment in fragments)

    assert secret not in text
    assert ("class:input-field", "********") in fragments
    assert "********▌" in text


def test_render_empty_secret_shows_only_caret(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = "endpoint-select"
    app.endpoint_input_field = "vault-password"

    fragments = list(app._render())
    text = "".join(fragment[1] for fragment in fragments)

    assert "********" not in text
    assert ("class:input-caret", "▌") in fragments


def test_long_input_keeps_right_edge_and_caret_at_50_columns(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    monkeypatch.setattr(
        tui_app.shutil,
        "get_terminal_size",
        lambda *_args: SimpleNamespace(columns=50, lines=24),
    )
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    app.mode = "go"
    app.go_buffer = "/" + "very-long-directory/" * 8 + "final-file.txt"

    fragments = list(app._render())
    text = "".join(fragment[1] for fragment in fragments)
    expected_value = "…" + app.go_buffer[-46:]
    input_line = next(line for line in text.splitlines() if line.startswith("│ "))

    assert ("class:input-field", expected_value) in fragments
    assert input_line == f"│ {expected_value}▌"
    assert input_line.endswith("final-file.txt▌")
    assert all(len(line) <= 50 for line in text.splitlines())


def test_non_browser_screens_use_semantic_selection_and_validation_styles(tmp_path):
    from cloudhopper.executor import BackupResult
    from cloudhopper.planner import PlanConflict

    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.mode = "settings"
    fragments = list(app._render())
    assert any(
        style == "class:selection" and "> rclone executable:" in text
        for style, text in fragments
    )

    account = RemoteAccount("style-test", "Style Test", "drime", "env:STYLE_TOKEN")
    app.mode = "remote-accounts"
    app.remote_accounts = [account]
    app.remote_account_statuses = {account.id: "credential unavailable"}
    fragments = list(app._render())
    assert any(
        style == "class:selection" and "Style Test" in text for style, text in fragments
    )
    assert any(
        style == "class:warning" and "credential unavailable" in text
        for style, text in fragments
    )

    app.remote_account_statuses[account.id] = "credential available"
    fragments = list(app._render())
    assert any(
        style == "class:success" and "credential available" in text
        for style, text in fragments
    )

    app.mode = "confirm"
    app.pending_destination = Location.remote_path("archive", "backup")
    fragments = app._modal_fragments(80)
    assert any(
        style == "class:dialog" and "COPY ->" in text for style, text in fragments
    )
    assert any(
        style == "class:warning" and "may be overwritten" in text
        for style, text in fragments
    )

    blocked = _review_app(
        tmp_path / "blocked",
        conflicts=(PlanConflict("file.txt", "file", "directory", "type conflict"),),
    )
    fragments = list(blocked._render())
    assert any(
        style == "class:error" and "Run blocked:" in text for style, text in fragments
    )

    completed = _review_app(tmp_path / "completed")
    completed.backup_result = BackupResult("completed", ())
    fragments = list(completed._render())
    assert any(
        style == "class:success" and "Result: completed" in text
        for style, text in fragments
    )


def test_tui_renders_without_running(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    rendered = app._render()
    text = "".join(fragment[1] for fragment in rendered)
    assert "CloudHopper" in text
    assert "LEFT:" in text or "RIGHT:" in text


def test_exclusion_screen_keeps_filtered_entries_visible_and_shows_totals(tmp_path):
    root = tmp_path / "source"
    (root / "vendor").mkdir(parents=True)
    (root / "vendor" / "dep.py").write_bytes(b"abc")
    (root / "README.md").write_bytes(b"hello")
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.exclusion_editor = BackupExclusionEditor(root, ("/vendor/",))
    app.mode = "exclusions"

    text = "".join(fragment[1] for fragment in app._render())

    assert "vendor/dep.py" in text
    assert "[~] vendor/dep.py" in text
    assert "excluded by /vendor/" in text
    assert "README.md" in text
    assert "Excluded: 1 files / 3B" in text


def test_exclusion_manager_renders_rule_impact_and_removal_help(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "scratch.tmp").write_bytes(b"12345")
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.exclusion_editor = BackupExclusionEditor(root, ("*.tmp",))
    app.mode = "exclusion-manager"

    text = "".join(fragment[1] for fragment in app._render())

    assert "*.tmp" in text
    assert "remove: include 1 files / 5B" in text
    assert "d remove" in text


def test_backup_builder_screen_shows_source_contents_semantics(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.backup_builder = BackupBuilder(tmp_path)
    app.mode = "backup-builder"

    text = "".join(fragment[1] for fragment in app._render())

    assert "Stage: SOURCE" in text
    assert f"Source root: {tmp_path}" in text
    assert "Contents are copied, not the root directory name itself." in text


def _review_app(tmp_path, *, conflicts=()):
    from cloudhopper.planner import BackupPlan
    from cloudhopper.providers.drime import WorkspaceRef

    builder = BackupBuilder(tmp_path, stage=BackupBuilderStage.PLAN)
    builder.credential_ref = "env:DRIME_TOKEN"
    builder._resolved_token = "secret-token"
    builder._drime = object()
    builder.workspace_refs = [WorkspaceRef(123, "notebook")]
    builder.destination_path = "backup/my_pc"
    profile = builder.build_profile()
    plan = BackupPlan(
        profile=profile,
        files=(),
        source_files=3,
        source_bytes=30,
        included_files=2,
        included_bytes=20,
        excluded_files=1,
        excluded_bytes=10,
        scan_warnings=(),
        destination_create_segments=(),
        conflicts=tuple(conflicts),
        issues=(),
    )
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.backup_builder = builder
    app.backup_plan = plan
    app.mode = "backup-builder"
    return app


def test_backup_review_shows_totals_and_zero_deletions(tmp_path):
    app = _review_app(tmp_path)

    text = "".join(fragment[1] for fragment in app._render())

    assert "Scan: 3 files / 30B" in text
    assert "Included: 2 files / 20B" in text
    assert "Excluded: 1 files / 10B" in text
    assert "Upload: 0 files / 0B" in text
    assert "delete 0 files" in text
    assert "Press R to run this backup-only plan" in text


def test_reviewed_backup_profile_can_be_saved_without_resolved_token(tmp_path):
    app = _review_app(tmp_path)
    store = BackupProfileStore(tmp_path / "jobs")
    app.profile_store = store
    app.job_store = JobStore(tmp_path / "jobs")
    app.remote_store = RemoteAccountStore(tmp_path / "config" / "remotes.toml")

    app._save_reviewed_backup_job()

    saved_path = app.saved_jobs[0].path
    saved = store.load(saved_path)
    content = saved_path.read_text(encoding="utf-8")
    assert saved == app.backup_plan.profile
    assert "secret-token" not in content
    assert app.saved_jobs[0].profile_id == saved.profile_id
    assert "Saved backup profile" in app.status


def test_conflicting_review_blocks_executor_invocation(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.planner import PlanConflict

    conflict = PlanConflict("file.txt", "file", "directory", "type conflict")
    app = _review_app(tmp_path, conflicts=(conflict,))
    called = []

    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            called.append("constructed")

    monkeypatch.setattr(tui_app, "BackupExecutor", FakeExecutor)
    asyncio.run(app._execute_backup_plan())

    assert called == []
    assert "Run blocked" in app.status


def test_run_uses_executor_and_reports_events(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.executor import BackupEvent, BackupPhase, BackupResult

    app = _review_app(tmp_path)
    calls = []

    class FakeExecutor:
        def __init__(self, drime, rclone, *, credential_resolver, remote_store=None):
            calls.append(("init", drime, rclone))

        async def execute(self, plan, **kwargs):
            calls.append(("execute", plan, kwargs))
            kwargs["on_event"](BackupEvent(BackupPhase.TRANSFERRING, "upload progress"))
            return BackupResult("completed", ())

    monkeypatch.setattr(tui_app, "BackupExecutor", FakeExecutor)
    asyncio.run(app._execute_backup_plan())

    assert calls[1][0] == "execute"
    assert calls[1][2]["create_destination"] is True
    assert calls[1][2]["resolved_token"] == "secret-token"
    assert app.backup_builder.stage.value == "RUN"
    assert app.backup_result.status == "completed"
    assert app.status == "Backup completed"


def test_backup_review_is_usable_in_narrow_terminal(tmp_path, monkeypatch):
    import os

    import cloudhopper.tui.app as tui_app

    app = _review_app(tmp_path)
    monkeypatch.setattr(
        tui_app.shutil, "get_terminal_size", lambda fallback: os.terminal_size((50, 24))
    )

    text = "".join(fragment[1] for fragment in app._render())

    assert "delete 0 files" in text
    assert max(map(len, text.splitlines())) <= 50


def _job_library_app(tmp_path, profile=None):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    store = BackupProfileStore(tmp_path / "jobs")
    if profile is not None:
        store.save(profile)
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "config"))
    app.profile_store = store
    app.job_store = JobStore(tmp_path / "jobs")
    app.remote_store = RemoteAccountStore(tmp_path / "config" / "remotes.toml")
    app._refresh_saved_jobs()
    app.mode = "job-library"
    return app, store


def test_job_library_lists_saved_profiles(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    app, _store = _job_library_app(tmp_path, _saved_profile(source))

    text = "".join(fragment[1] for fragment in app._render())

    assert "saved-job" in text
    assert str(source) in text
    assert "Drime:backup/my_pc" in text
    assert "d remove local" in text


def test_loading_saved_job_prepares_review_without_running(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _saved_profile(source)
    app, _store = _job_library_app(tmp_path, profile)
    app.remote_store.save(
        RemoteAccount(
            id="saved-account",
            label="Saved account",
            provider="drime",
            credential_ref="env:DRIME_TOKEN",
        )
    )
    app._refresh_saved_jobs()

    app._load_selected_saved_job()

    assert app.mode == "backup-builder"
    assert app.backup_builder.stage is BackupBuilderStage.SOURCE
    assert app.backup_builder.profile_template == profile
    assert app.backup_builder.destination_path == "backup/my_pc"
    assert app.backup_builder.exclude_rules == ("*.tmp",)
    assert app.backup_run_loading is False
    assert app.backup_result is None
    assert "no transfer started" in app.status


def test_loading_unmatched_legacy_job_prompts_for_endpoint_rebind(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    app, _store = _job_library_app(tmp_path, _saved_profile(source))

    app._load_selected_saved_job()

    assert app.loaded_job_profile is not None
    assert app.loaded_job_profile.needs_rebind
    assert app.mode is None
    assert "Right endpoint needs rebinding" in app.status
    assert "press E" in app.status
    assert "No transfer started" in app.status
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    endpoint = LocalEndpoint(replacement)
    app.endpoint_target_side = "right"
    app._assign_selected_endpoint(endpoint, Location.local(replacement))

    assert app.loaded_job_profile.right == endpoint
    assert "Both endpoints are ready for review" in app.status


def test_loading_portable_job_restores_both_panes_and_source_focus(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = JobProfile(
        schema_version=2,
        profile_id="portable-job",
        name="portable-job",
        left=LocalEndpoint(source),
        right=RcloneEndpoint("archive", "backups/project"),
        operation=OperationSpec(direction="right-to-left"),
    )
    app, _store = _job_library_app(tmp_path)
    app.job_store.save(profile)
    app._refresh_saved_jobs()

    app._load_selected_saved_job()

    assert app.loaded_job_profile == profile
    assert app.left.endpoint == profile.left
    assert app.left.location == Location.local(source)
    assert app.right.endpoint == profile.right
    assert app.right.location == Location.remote_path("archive", "backups/project")
    assert app.active_index == 1
    assert app.mode is None
    assert "Both endpoints are ready for review" in app.status
    assert "No transfer started" in app.status


def test_loading_portable_job_reports_actionable_missing_endpoint(tmp_path):
    missing_source = tmp_path / "missing-source"
    destination = tmp_path / "destination"
    destination.mkdir()
    profile = JobProfile(
        schema_version=2,
        profile_id="missing-source-job",
        name="missing-source-job",
        left=LocalEndpoint(missing_source),
        right=LocalEndpoint(destination),
    )
    app, _store = _job_library_app(tmp_path)
    app.job_store.save(profile)
    app._refresh_saved_jobs()

    app._load_selected_saved_job()

    assert app.left.location == Location.local(missing_source)
    assert str(missing_source) in app.status
    assert "press E to choose a replacement" in app.status


def test_import_adds_profile_to_library_without_running(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _saved_profile(source)
    external = tmp_path / "portable.toml"
    BackupProfileStore(tmp_path / "external").export_file(profile, external)
    app, store = _job_library_app(tmp_path)

    app._import_saved_job(external)

    assert len(app.saved_jobs) == 1
    assert store.load(app.saved_jobs[0].path) == profile
    assert app.mode == "job-library"
    assert app.backup_builder is None
    assert app.backup_run_loading is False
    assert "not run" in app.status


def test_export_writes_selected_profile(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _saved_profile(source)
    app, _store = _job_library_app(tmp_path, profile)
    target = tmp_path / "exported.toml"

    app._export_selected_saved_job(target)

    assert BackupProfileStore(tmp_path / "other").load(target) == profile
    assert "Exported saved-job" in app.status


def test_removal_deletes_only_local_profile(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    source = tmp_path / "source"
    source.mkdir()
    app, store = _job_library_app(tmp_path, _saved_profile(source))

    class ForbiddenDrime:
        def __init__(self, _token):
            raise AssertionError("local profile removal must not contact Drime")

    monkeypatch.setattr(tui_app, "DrimeService", ForbiddenDrime)
    profile_path = app.saved_jobs[0].path

    app._remove_selected_saved_job()

    assert not profile_path.exists()
    assert store.list() == []
    assert "remote data was not changed" in app.status


def test_revalidate_checks_source_and_remote_binding_without_mutation(
    tmp_path, monkeypatch
):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.providers.drime import RemoteFolderRef, WorkspaceRef

    source = tmp_path / "source"
    source.mkdir()
    app, _store = _job_library_app(tmp_path, _saved_profile(source))
    calls = []

    class FakeDrime:
        async def list_workspaces(self):
            calls.append("workspaces")
            return [WorkspaceRef(123, "notebook")]

        async def resolve_folder(self, workspace_id, path):
            calls.append((workspace_id, path))
            return RemoteFolderRef(7, "my_pc", path, workspace_id)

    class FakeCredentials:
        def resolve(self, reference):
            calls.append(reference)
            return "resolved-token"

    monkeypatch.setattr(tui_app, "DrimeService", lambda token: FakeDrime())
    app.credential_resolver = FakeCredentials()

    asyncio.run(app._revalidate_selected_saved_job())

    assert calls == ["env:DRIME_TOKEN", "workspaces", (123, "backup/my_pc")]
    assert "Revalidated saved-job" in app.status


def test_settings_renders_each_field_label_once(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.mode = "settings"

    text = "".join(fragment[1] for fragment in app._render_settings(100))

    for label in (
        "rclone executable:",
        "rclone config:",
        "VaultConfig directory:",
        "Default provisioning:",
        "Show hidden files:",
        "Confirm before run:",
        "Confirm destructive sync:",
    ):
        assert text.count(label) == 1
    assert "Paths and tools" in text
    assert "Interface and safety" in text


def test_settings_toggle_ui_flags_and_save_them(tmp_path, monkeypatch):
    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(
        app.application,
        "create_background_task",
        lambda coroutine: coroutine.close(),
    )

    for index in (4, 5, 6):
        app.settings_index = index
        app._start_settings_edit()

    assert not app.config.ui.show_hidden
    assert not app.config.ui.confirm_before_run
    assert not app.config.ui.confirm_destructive_sync
    app._save_settings()

    saved = load_config(path=config_file, data_dir=tmp_path / "data")
    assert not saved.ui.show_hidden
    assert not saved.ui.confirm_before_run
    assert not saved.ui.confirm_destructive_sync


def test_run_confirmation_settings_preserve_sync_deletion_gate(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.loaded_job_profile = SimpleNamespace(operation=SimpleNamespace(mode="copy"))
    app.backup_plan = SimpleNamespace(can_run=True, deletion_candidates=())
    app.mode = "job-plan"
    confirmation_tasks = []
    app.application = SimpleNamespace(
        create_background_task=confirmation_tasks.append,
        invalidate=lambda: None,
    )

    app._request_loaded_job_run()
    assert app.job_run_confirm
    assert any(
        action.key == "Y" and action.label == "confirm run"
        for action in app._job_plan_footer_actions()
    )
    app._confirm_loaded_job_run()
    assert not app.job_run_confirm
    assert len(confirmation_tasks) == 1
    confirmation_tasks.pop().close()
    app._cancel_loaded_job_run()

    tasks = []
    app.application = SimpleNamespace(
        create_background_task=tasks.append,
        invalidate=lambda: None,
    )
    app.config = replace(
        app.config,
        ui=replace(app.config.ui, confirm_before_run=False),
    )
    app._request_loaded_job_run()
    assert not app.job_run_confirm
    assert len(tasks) == 1
    tasks.pop().close()

    app.loaded_job_profile = SimpleNamespace(operation=SimpleNamespace(mode="sync"))
    app.config = replace(
        app.config,
        ui=replace(app.config.ui, confirm_destructive_sync=True),
    )
    app._request_loaded_job_run()
    assert app.job_run_confirm
    app._cancel_loaded_job_run()

    app.config = replace(
        app.config,
        ui=replace(
            app.config.ui,
            confirm_before_run=False,
            confirm_destructive_sync=False,
        ),
    )
    app.backup_plan = SimpleNamespace(can_run=True, deletion_candidates=("old.txt",))
    app._request_loaded_job_run()
    assert app.job_delete_confirm
    assert tasks == []


def test_hidden_files_setting_filters_browser_entries(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.config = replace(
        app.config,
        ui=replace(app.config.ui, show_hidden=False),
    )

    class FakeBrowser:
        async def list_entries(self, location, *, extra_env=None):
            return [Entry(".hidden", is_dir=False), Entry("visible", is_dir=False)]

    app.browser = FakeBrowser()
    asyncio.run(app._load(app.left))

    assert [entry.name for entry in app.left.entries] == ["visible"]


def test_account_library_is_management_only_and_job_library_has_one_footer(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.mode = "remote-accounts"
    account_text = "".join(fragment[1] for fragment in app._render())
    assert "Accounts" in account_text
    assert "Enter select" not in account_text

    app.mode = "job-library"
    job_text = "".join(fragment[1] for fragment in app._render())
    assert job_text.count("Enter load") == 1


def test_new_job_uses_schema_v2_key_and_keeps_c_alias(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    binding_keys = {tuple(binding.keys) for binding in app._bindings.bindings}

    assert ("N",) in binding_keys
    assert ("C",) in binding_keys
    assert ("B",) not in binding_keys

    app._start_job_builder()
    app.job_builder.name = "new-portable-job"
    assert app.job_builder.build_profile().schema_version == 2


def test_footer_actions_are_contextual_and_prioritized(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.loaded_job_profile = _portable_job(tmp_path)
    header = "".join(text for _style, text in app._header_fragments(100))
    assert "JOB portable-job" in header

    actions = app._browse_footer_actions()
    fitted = app._fit_footer_actions(actions, 100)
    assert "N new job" in fitted
    assert "P plan" in fitted
    assert "R run" not in fitted

    app.backup_plan = SimpleNamespace(can_run=True)
    fitted = app._fit_footer_actions(app._browse_footer_actions(), 100)
    assert "R run" in fitted
    assert fitted.index("Tab pane") < fitted.index("P plan") < fitted.index("R run")


def test_status_messages_use_severity_prefix_and_style(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app._set_status("Could not load directory", level="error")

    status = app._status_fragments(50)[0]
    assert status[0] == "class:error"
    assert status[1].startswith(" ERROR  ")


def test_settings_screen_shows_machine_settings_without_pane_locations(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    app.mode = "settings"

    text = "".join(fragment[1] for fragment in app._render())

    assert "CloudHopper Settings" in text
    assert "Config directory:" in text
    assert "rclone executable" in text
    assert "rclone config" in text
    assert "VaultConfig directory" in text
    assert "Default provisioning" in text
    assert f"\n  {app.left.location.display}\n" not in text
    assert f"\n  {app.right.location.display}\n" not in text


def test_settings_save_persists_config_relative_paths_without_pane_state(tmp_path):
    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))

    app.settings_input_field = "rclone-executable"
    app.settings_input = "/custom/bin/rclone"
    app._submit_settings_input()
    app.settings_input_field = "rclone-config"
    app.settings_input = "managed/rclone.conf"
    app._submit_settings_input()
    app.settings_input_field = "vaultconfig-dir"
    app.settings_input = "vault"
    app._submit_settings_input()
    app.settings_index = 3
    app._start_settings_edit()
    app._save_settings()

    loaded = load_config(path=config_file)
    content = config_file.read_text(encoding="utf-8")
    assert loaded.rclone.executable == "/custom/bin/rclone"
    assert loaded.rclone.config_path == config_file.parent / "managed/rclone.conf"
    assert loaded.paths.vaultconfig_dir == config_file.parent / "vault"
    assert loaded.rclone.provision == "managed-config"
    assert "left =" not in content
    assert "right =" not in content
    assert "Settings saved" in app.status


def test_settings_rclone_check_uses_read_only_version_command(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    calls = []

    class FakeRunner:
        def __init__(self, executable, config_path):
            calls.append(("init", executable, config_path))

        async def run(self, *args, timeout=None):
            calls.append(("run", args, timeout))
            return SimpleNamespace(returncode=0, stdout="rclone v1.2.3\n", stderr="")

    app = CloudHopperTUI(load_config(data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "RcloneRunner", FakeRunner)

    asyncio.run(app._test_rclone_settings())

    assert calls[-1] == ("run", ("--version",), 10)
    assert "rclone test passed: rclone v1.2.3" == app.status


def test_remote_account_creation_masks_token_and_saves_only_reference(
    tmp_path, monkeypatch
):
    import cloudhopper.tui.app as tui_app

    token = "very-secret-drime-token"
    calls = []
    tasks = []

    class FakeCredentialStore:
        def __init__(self, vaultconfig_dir):
            pass

        async def test_drime_token(self, value):
            calls.append(("test", value))
            return 3

        def create_drime_vaultconfig(self, account_id, value, **kwargs):
            calls.append(("save", account_id, value, kwargs))
            return f"vaultconfig:cloudhopper-{account_id}:token"

    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "CredentialStore", FakeCredentialStore)
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    app._open_remote_accounts()
    app._start_remote_account_add()
    app.account_input = "Drime Personal"
    app._submit_remote_account_input()
    app._select_account_storage("obfuscated")
    app.account_input = token
    screen = "".join(fragment[1] for fragment in app._render())
    assert "********" in screen
    assert token not in screen
    app._submit_remote_account_input()
    assert "Testing account..." in "".join(fragment[1] for fragment in app._render())
    asyncio.run(tasks.pop())

    saved = RemoteAccountStore(config_file.parent / "remotes.toml").list()
    registry = (config_file.parent / "remotes.toml").read_text(encoding="utf-8")
    assert [account.id for account in saved] == ["drime-personal"]
    assert saved[0].credential_ref == "vaultconfig:cloudhopper-drime-personal:token"
    assert calls[0] == ("test", token)
    assert calls[1][0:3] == ("save", "drime-personal", token)
    assert token not in registry
    assert token not in app.status
    assert token not in "".join(fragment[1] for fragment in app._render())
    assert "Authentication OK. 3 workspaces available" in app.status


def test_encrypted_account_creation_masks_token_and_passphrases(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    token = "encrypted-flow-token"
    passphrase = "private-vault-passphrase"
    saved_credentials = []
    tasks = []

    class FakeCredentialStore:
        def __init__(self, vaultconfig_dir):
            pass

        async def test_drime_token(self, value):
            return 1

        def create_drime_vaultconfig(self, account_id, value, **kwargs):
            saved_credentials.append((value, kwargs))
            return f"vaultconfig:cloudhopper-{account_id}:token"

    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "CredentialStore", FakeCredentialStore)
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    app._open_remote_accounts()
    app._start_remote_account_add()
    app.account_input = "Drime Work"
    app._submit_remote_account_input()
    app._select_account_storage("encrypted")
    app.account_input = token
    app._submit_remote_account_input()
    assert app.account_stage == "passphrase"
    app.account_input = passphrase
    assert passphrase not in "".join(fragment[1] for fragment in app._render())
    app._submit_remote_account_input()
    app.account_input = passphrase
    assert passphrase not in "".join(fragment[1] for fragment in app._render())
    app._submit_remote_account_input()
    asyncio.run(tasks.pop())

    assert saved_credentials == [
        (
            token,
            {
                "password": passphrase,
                "password_confirmation": passphrase,
            },
        )
    ]
    saved = RemoteAccountStore(config_file.parent / "remotes.toml").list()
    assert saved[0].credential_ref == "vaultconfig:cloudhopper-drime-work:token"
    assert token not in (config_file.parent / "remotes.toml").read_text()
    assert passphrase not in (config_file.parent / "remotes.toml").read_text()


def test_environment_account_creation_stores_name_reference_only(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    token = "environment-token-secret"
    monkeypatch.setenv("CLOUDHOPPER_TEST_DRIME_TOKEN", token)
    calls = []
    tasks = []

    class FakeCredentialStore:
        def __init__(self, vaultconfig_dir):
            pass

        def create_environment_reference(self, name):
            calls.append(("reference", name))
            return f"env:{name}"

        async def test_drime_token(self, value):
            calls.append(("test", value))
            return 2

    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    monkeypatch.setattr(tui_app, "CredentialStore", FakeCredentialStore)
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    app._open_remote_accounts()
    app._start_remote_account_add()
    app.account_input = "Drime Environment"
    app._submit_remote_account_input()
    app._select_account_storage("environment")
    app.account_input = "CLOUDHOPPER_TEST_DRIME_TOKEN"
    app._submit_remote_account_input()
    asyncio.run(tasks.pop())

    saved = RemoteAccountStore(config_file.parent / "remotes.toml").list()
    registry = (config_file.parent / "remotes.toml").read_text(encoding="utf-8")
    assert calls == [
        ("reference", "CLOUDHOPPER_TEST_DRIME_TOKEN"),
        ("test", token),
    ]
    assert saved[0].credential_ref == "env:CLOUDHOPPER_TEST_DRIME_TOKEN"
    assert token not in registry
    assert token not in app.status


def test_remote_account_manager_edits_and_removes_only_account_record(
    tmp_path, monkeypatch
):
    config_file = tmp_path / "config" / "config.toml"
    config = load_config(path=config_file, data_dir=tmp_path / "data")
    store = RemoteAccountStore(config.paths.remotes_file)
    store.save(
        RemoteAccount(
            id="drime-work",
            label="Drime Work",
            provider="drime",
            credential_ref="env:DRIME_WORK_TOKEN",
        )
    )
    monkeypatch.setenv("DRIME_WORK_TOKEN", "unrendered-secret")
    app = CloudHopperTUI(config)

    app._open_remote_accounts()
    screen = "".join(fragment[1] for fragment in app._render())
    assert "credential available" in screen
    assert "unrendered-secret" not in screen
    app._start_remote_account_edit()
    app.account_input = "Work account"
    app._submit_remote_account_input()
    assert store.list()[0].label == "Work account"
    app._delete_selected_remote_account()

    assert store.list() == []
    assert "Stored credentials were not deleted" in app.status


def test_endpoint_picker_sets_local_and_raw_rclone_on_either_pane(
    tmp_path, monkeypatch
):
    config_file = tmp_path / "config" / "config.toml"
    app = CloudHopperTUI(load_config(path=config_file, data_dir=tmp_path / "data"))
    tasks = []
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    class FakeBrowser:
        async def list_entries(self, location, *, extra_env=None):
            return []

    app.browser = FakeBrowser()

    app._start_endpoint_selection()
    app._endpoint_enter_selected()
    app.endpoint_input = str(tmp_path)
    app._submit_endpoint_input()
    assert app.left.location.path == str(tmp_path)
    asyncio.run(tasks.pop())
    assert app.left.endpoint.path == tmp_path

    async def list_remotes():
        return ["s3-backup"]

    monkeypatch.setattr(app.rclone, "list_remotes", list_remotes)
    app.active_index = 1
    app._start_endpoint_selection()
    app.endpoint_index = 1
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    app._endpoint_enter_selected()
    app.endpoint_input = "archive/notebook"
    app._submit_endpoint_input()
    asyncio.run(tasks.pop())

    assert app.right.location.display == "s3-backup:archive/notebook"
    assert app.right.endpoint.remote == "s3-backup"
    assert app.right.endpoint.path == "archive/notebook"


def test_endpoint_picker_browses_and_assigns_drime_workspace_and_folder(
    tmp_path, monkeypatch
):
    import cloudhopper.tui.app as tui_app
    from cloudhopper.providers.drime import RemoteFolderRef, WorkspaceRef

    token = "drime-endpoint-secret"
    config_file = tmp_path / "config" / "config.toml"
    config = load_config(path=config_file, data_dir=tmp_path / "data")
    RemoteAccountStore(config.paths.remotes_file).save(
        RemoteAccount(
            id="drime-work",
            label="Drime Work",
            provider="drime",
            credential_ref="env:DRIME_ENDPOINT_TOKEN",
        )
    )
    app = CloudHopperTUI(config)
    tasks = []
    provision_calls = []
    browser_calls = []
    app.active_index = 1
    monkeypatch.setattr(
        app.application, "create_background_task", lambda task: tasks.append(task)
    )

    class FakeResolver:
        def resolve(self, reference, *, vault_password=None):
            return token

    class FakeDrime:
        async def list_workspaces(self):
            return [WorkspaceRef(81, "Work")]

        async def list_folders(self, workspace_id, parent_id, *, parent_path=""):
            if parent_id is None:
                return [RemoteFolderRef(22, "backup", "backup", workspace_id)]
            return []

    class FakeBrowser:
        async def list_entries(self, location, *, extra_env=None):
            browser_calls.append((location, extra_env))
            return []

    class FakeProvisioned:
        def __init__(self):
            self.name = "cloudhopper_drime_account"
            self.extra_env = {
                "RCLONE_CONFIG_CLOUDHOPPER_DRIME_ACCOUNT_ACCESS_TOKEN": token
            }
            self.warning = None

    class FakeProvisioner:
        def __init__(self, runner):
            pass

        async def provision(self, profile, secret, *, account_id=None):
            provision_calls.append((profile, secret, account_id))
            return FakeProvisioned()

    app.credential_resolver = FakeResolver()
    app.drime_service_factory = lambda secret: FakeDrime()
    app.browser = FakeBrowser()
    monkeypatch.setattr(tui_app, "RcloneRemoteProvisioner", FakeProvisioner)

    app._start_endpoint_selection()
    app.endpoint_index = 2
    app._endpoint_enter_selected()
    assert app.endpoint_stage == "account-list"
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    assert app.endpoint_stage == "workspace-list"
    app.endpoint_index = 0
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    assert app.endpoint_stage == "folder-list"
    app.endpoint_index = 0
    app._endpoint_enter_selected()
    asyncio.run(tasks.pop())
    assert app.endpoint_builder.current_folder_path == "backup"

    asyncio.run(app._finish_drime_endpoint())

    endpoint = app.right.endpoint
    assert endpoint.account_id == "drime-work"
    assert endpoint.workspace_id == 81
    assert endpoint.workspace_name == "Work"
    assert endpoint.path == "backup"
    assert app.right.location.display == "cloudhopper_drime_account:backup"
    assert (
        app.right.rclone_env["RCLONE_CONFIG_CLOUDHOPPER_DRIME_ACCOUNT_ACCESS_TOKEN"]
        == token
    )
    assert provision_calls[0][0].profile_id == "drime-work"
    assert provision_calls[0][0].destination.workspace_id == 81
    assert provision_calls[0][1] == token
    assert provision_calls[0][2] == "drime-work"
    assert browser_calls[0][1] == app.right.rclone_env
    assert token not in app.status
    assert token not in "".join(fragment[1] for fragment in app._render())


def test_job_builder_visual_exclusions_and_saves_portable_profile(tmp_path):
    source = tmp_path / "source"
    (source / "cache").mkdir(parents=True)
    (source / "cache" / "ignored.tmp").write_text("temporary")
    app = CloudHopperTUI(load_config(path=tmp_path / "config" / "config.toml"))
    app.left.location = Location.local(source)
    app.left.endpoint = LocalEndpoint(source)
    app.right.location = Location.remote_path("archive", "backups/project")
    app.right.endpoint = RcloneEndpoint("archive", "backups/project")

    app._start_job_builder()
    app.job_builder_input = "project-backup"
    app._submit_job_builder_input()
    app._job_builder_enter_selected()
    app._job_builder_enter_selected()
    assert app.job_builder.stage.value == "EXCLUSIONS"

    app.mode = "exclusions"
    app.exclusion_loading = True
    app._exclusion_return_mode = "job-builder"
    asyncio.run(app._load_job_builder_exclusions(source))
    assert app.exclusion_editor is not None
    assert app.exclusion_editor.root == source
    assert app.exclusion_editor.add_rule("/cache/")
    app._finish_job_builder_exclusions()
    app._job_builder_enter_selected()
    app._job_builder_continue()
    app._save_job_builder()

    saved_path = tmp_path / "config" / "jobs" / "project-backup.toml"
    profile = app.job_store.load(saved_path)
    assert profile.name == "project-backup"
    assert profile.filters.exclude == ("/cache/",)
    assert profile.left == LocalEndpoint(source)
    assert profile.right == RcloneEndpoint("archive", "backups/project")
    assert profile.operation.create_destination
    assert "secret" not in saved_path.read_text()


def test_job_builder_remote_source_supports_manual_exclusion_rules(tmp_path):
    app = CloudHopperTUI(load_config(path=tmp_path / "config" / "config.toml"))
    app.left.endpoint = LocalEndpoint(tmp_path / "destination")
    app.left.location = Location.local(tmp_path / "destination")
    app.right.endpoint = RcloneEndpoint("archive", "source")
    app.right.location = Location.remote_path("archive", "source")

    app._start_job_builder()
    app.job_builder_input = "remote-copy"
    app._submit_job_builder_input()
    app._job_builder_enter_selected()
    app.job_builder_index = 1
    app._job_builder_enter_selected()
    assert app.job_builder.source_endpoint == app.right.endpoint
    app.job_builder_input_field = "exclude"
    app.job_builder_input = "*.cache"
    app._submit_job_builder_input()

    assert app.job_builder.exclude_rules == ["*.cache"]
    app._job_builder_continue()
    assert app.job_builder.stage.value == "OPTIONS"


def test_loaded_portable_job_can_be_planned_without_running(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    source = tmp_path / "source"
    source.mkdir()
    app = CloudHopperTUI(load_config(path=tmp_path / "config" / "config.toml"))
    app.loaded_job_profile = _portable_job(source, direction="right-to-left")
    account = RemoteAccount(
        "drime-work", "Work", "drime", "env:DRIME_TOKEN", provision="ephemeral"
    )
    app.remote_store = SimpleNamespace(get=lambda account_id: account)
    app.resolved_remote_tokens[account.id] = "token-for-tests"
    plan = SimpleNamespace(deletion_candidates=(), sync=False)
    calls = []

    class FakeProvisioner:
        def __init__(self, runner):
            calls.append(("provisioner", runner))

        async def provision_endpoint(self, endpoint, token, *, provision):
            calls.append(("provision", endpoint, token, provision))
            return SimpleNamespace(
                name="cloudhopper_drime_drime_work",
                extra_env={"RCLONE_CONFIG_TEST_ACCESS_TOKEN": token},
                warning=None,
            )

    class FakePlanner:
        def __init__(self, drime):
            calls.append(("planner", drime))

        async def plan(self, profile, *, provision):
            calls.append(("plan", profile, provision))
            return plan

    monkeypatch.setattr(tui_app, "RcloneRemoteProvisioner", FakeProvisioner)
    monkeypatch.setattr(tui_app, "BackupPlanner", FakePlanner)
    app.drime_service_factory = lambda token: f"service:{token}"

    asyncio.run(app._create_loaded_job_plan())

    assert calls[1] == (
        "provision",
        app.loaded_job_profile.destination_endpoint,
        "token-for-tests",
        "ephemeral",
    )
    assert calls[-1] == ("plan", app.loaded_job_profile, "ephemeral")
    assert app.backup_plan is plan
    assert app.backup_plan_loading is False
    assert app.backup_run_loading is False
    assert "Plan ready" in app.status
    assert app.left.rclone_env == {"RCLONE_CONFIG_TEST_ACCESS_TOKEN": "token-for-tests"}


def test_sync_job_requires_confirmation_before_executor_runs(tmp_path, monkeypatch):
    import cloudhopper.tui.app as tui_app

    source = tmp_path / "source"
    source.mkdir()
    app = CloudHopperTUI(load_config(path=tmp_path / "config" / "config.toml"))
    app.loaded_job_profile = _portable_job(source, mode="sync")
    account = RemoteAccount(
        "drime-work", "Work", "drime", "env:DRIME_TOKEN", provision="ephemeral"
    )
    app.remote_store = SimpleNamespace(get=lambda account_id: account)
    app.resolved_remote_tokens[account.id] = "token-for-tests"
    plan = SimpleNamespace(
        can_run=True,
        sync=True,
        deletion_candidates=(SimpleNamespace(relative_path="stale.txt"),),
    )
    app.backup_plan = plan
    app.mode = "job-plan"
    tasks = []
    app.application = SimpleNamespace(
        create_background_task=tasks.append,
        invalidate=lambda: None,
    )
    executor_calls = []

    class FakeProvisioner:
        def __init__(self, runner):
            pass

        async def provision_endpoint(self, endpoint, token, *, provision):
            return SimpleNamespace(
                name="cloudhopper_drime_drime_work",
                extra_env={},
                warning=None,
            )

    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            pass

        async def execute(self, received_plan, **kwargs):
            executor_calls.append((received_plan, kwargs))
            return SimpleNamespace(status="completed", warnings=())

    monkeypatch.setattr(tui_app, "RcloneRemoteProvisioner", FakeProvisioner)
    monkeypatch.setattr(tui_app, "BackupExecutor", FakeExecutor)
    app.drime_service_factory = lambda token: f"service:{token}"

    app._request_loaded_job_run()
    assert app.job_delete_confirm is True
    assert tasks == []
    assert executor_calls == []

    app._confirm_loaded_job_deletions()
    assert app.job_delete_confirm is False
    assert len(tasks) == 1
    asyncio.run(tasks.pop())

    assert executor_calls[0][0] is plan
    assert executor_calls[0][1]["confirm_deletions"] is True
    assert executor_calls[0][1]["account_id"] == "drime-work"
    assert app.backup_result.status == "completed"


def test_job_library_edits_existing_portable_job_in_place(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    app, _store = _job_library_app(tmp_path)
    profile = JobProfile(
        schema_version=2,
        profile_id="editable-job-id",
        name="editable-job",
        left=LocalEndpoint(source),
        right=RcloneEndpoint("archive", "backups/project"),
        operation=OperationSpec(mode="sync", direction="right-to-left"),
    )
    path = app.job_store.save(profile)
    app._refresh_saved_jobs()

    app._edit_selected_saved_job()
    assert app.mode == "job-builder"
    assert app.editing_job_path == path
    assert app.job_builder.name == profile.name
    assert app.job_builder.operation == profile.operation
    assert app.job_builder_index == 0
    assert "Edit Job" in "".join(fragment[1] for fragment in app._render())

    app.job_builder_input = "edited-job"
    app._submit_job_builder_input()
    assert app.job_builder_index == 1
    app._job_builder_enter_selected()
    assert app.job_builder_index == 1
    app._job_builder_enter_selected()
    app._job_builder_continue()
    app._job_builder_continue()
    app._save_job_builder()

    updated = app.job_store.load(path)
    assert updated.profile_id == profile.profile_id
    assert updated.name == "edited-job"
    assert updated.operation == profile.operation
    assert app.editing_job_path is None
    assert "Updated job edited-job" in app.status


def test_backup_plan_integrity_wording_distinguishes_post_transfer_setting(tmp_path):
    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    plan = SimpleNamespace(
        profile=_saved_profile(tmp_path),
        source_files=1,
        source_bytes=3,
        included_files=1,
        included_bytes=3,
        excluded_files=0,
        excluded_bytes=0,
        skip_files=(object(),),
        skip_bytes=3,
        upload_files=(),
        upload_bytes=0,
        conflicts=(),
        conflict_files=(),
        issues=(),
        sync=False,
        can_run=True,
    )

    lines = app._backup_plan_lines(plan)

    assert any("Server-verified unchanged:" in line for line in lines)
    assert "Exact SHA-256 verification after transfer: required" in lines

    plan.profile = replace(
        plan.profile,
        comparison=ComparisonSpec(verify_after_transfer=False),
    )
    lines = app._backup_plan_lines(plan)
    assert "Exact SHA-256 verification after transfer: disabled" in lines


def test_job_builder_explains_enabled_post_transfer_verification(tmp_path):
    from cloudhopper.tui.job_builder import JobBuilderStage

    app = CloudHopperTUI(load_config(data_dir=tmp_path))
    source = tmp_path / "source"
    source.mkdir()
    app.left.location = Location.local(source)
    app.left.endpoint = LocalEndpoint(source)
    app.right.location = Location.remote_path("archive", "backups")
    app.right.endpoint = RcloneEndpoint("archive", "backups")
    app._start_job_builder()
    app.job_builder.stage = JobBuilderStage.OPTIONS
    app.job_builder_index = 1

    text = "".join(fragment[1] for fragment in app._render_job_builder(120))

    assert "Enabled requires exact server-side SHA-256" in text
    assert "verification for every transferred Drime file." in text
