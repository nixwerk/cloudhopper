# CloudHopper MVP

CloudHopper is a portable terminal file manager for local paths and rclone remotes. The
base application uses the installed `rclone` executable for transfers and adds optional
native provider adapters instead of forking or modifying rclone.

This repository is intentionally a **first working MVP**, not the complete
synchronization engine described in the design. It implements the M0 foundation and the
safest useful slice of M1: responsive browsing, remote discovery, dual-pane/narrow-pane
navigation, marking, explicit copy-plan confirmation, real rclone output during
transfers, diagnostics, and stable provider/credential extension points.

## Why this architecture

- **rclone stays authoritative for generic transfers.** CloudHopper launches it with an
  argument array (`shell=False` by construction through `create_subprocess_exec`).
- **Native APIs enrich rather than replace generic remotes.** `pydrime` is optional and
  the Drime adapter is deliberately conservative until account/workspace/root binding
  and hash semantics are verified live.
- **VaultConfig remains the owner of secret-at-rest behavior.** CloudHopper stores only
  a credential reference and can resolve either VaultConfig's reversible-obfuscation
  form or a passphrase-encrypted config after VaultConfig unlocks it.
- **syncengine is not used for inter-cloud transfers.** Its current public model has a
  local filesystem source and storage-adapter destination, so generic remote-to-remote
  operations stay with rclone. A future native strategy can use syncengine only for
  supported pairs.

## Requirements

- Python 3.10+
- rclone installed separately and available on `PATH` (or configured explicitly)
- A real terminal/TTY for the full-screen UI

The base install does **not** require PyDrime or VaultConfig.

## Install for development

```bash
python -m venv .venv
# Linux/macOS/Termux:
. .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

python -m pip install -e '.[dev]'
```

Optional integrations:

```bash
python -m pip install -e '.[drime]'
python -m pip install -e '.[vaultconfig]'
python -m pip install -e '.[all]'
```

## Run

```bash
cloudhopper doctor
cloudhopper remotes
cloudhopper
```

Inside the TUI:

```text
Up/Down or j/k   navigate
Enter            open directory
Backspace or h   parent directory
Tab              switch active pane
Space            mark/unmark
 g               go to a local path or remote:path
 c / F5          review and copy selected item(s)
 r               refresh
 ?               help
 q               quit
```

At terminal widths below 90 columns, CloudHopper shows one pane plus the other pane's
location. This is the intended Termux/SSH compact mode.

## Configuration

Print a starter file with:

```bash
cloudhopper config-example
```

Default location is platform-specific via `platformdirs`. You can override it with
`--config`.

Example:

```toml
[app]
left = "."
right = "~"

[rclone]
executable = "rclone"
# config_path = "~/.config/rclone/rclone.conf"

[vaultconfig]
# directory = "~/.config/vaultconfig"
```

Credential references supported by the extension API are:

```text
env:DRIME_API_TOKEN
vaultconfig:drime:token
```

CloudHopper does not write resolved values to its own configuration or history.

## Dynamic versioning

The project uses `setuptools_scm` with a flat package layout (no `src/`). In a Git
checkout, versions derive from tags. A source ZIP without `.git` metadata uses the
declared `0.1.0.dev0` fallback, so the ZIP remains installable.

Suggested release flow:

```bash
git tag v0.1.0
python -m build
```

## Current limitations

This MVP intentionally does **not** implement delete, move, rename, mkdir, mirror,
bisync, saved jobs, automatic conflict resolution, provider account binding,
provider-native transfers, or enhanced inter-cloud reconciliation. Copy is the only
mutating operation. The confirmation dialog is a review boundary, not a transaction.

The TUI relays rclone's own transfer statistics/log output instead of inventing
progress. Cancellation of an in-flight copy from the TUI is not implemented yet; use
this MVP on scratch data until cancellation/reconciliation and integration tests are
expanded.

## Name note

`cloudhopper` is a good metaphor for moving between clouds, but it is not a uniquely
owned term in software. Before a public release, re-check PyPI and consider whether a
more distinctive distribution name is desirable even if the `cloudhopper` import/command
name is retained.
