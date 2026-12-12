# CloudHopper

CloudHopper is a terminal file manager for local paths and rclone remotes. Its existing `prompt_toolkit` TUI provides browsing and job/account management. The CLI provides machine-local configuration and a cautious local-to-Drime copy/sync workflow. rclone remains responsible for moving file bytes.

The job workflow is intentionally scoped: `job plan` and `job run` currently require a local source and a bound Drime destination. Other endpoint types can be selected and stored in jobs, but are not yet supported by that transfer path.

## Why this architecture

- **rclone stays authoritative for generic transfers.** CloudHopper launches it with an
  argument array (`shell=False` by construction through `create_subprocess_exec`).
- **Drime APIs handle provider-specific planning.** `pydrime` is optional. CloudHopper binds operations to a configured account and workspace, uses Drime hashes for conservative comparisons, and sends confirmed sync removals to recoverable trash. rclone transfers the file bytes.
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
cloudhopper config init
cloudhopper doctor
cloudhopper remotes          # list rclone config remotes
cloudhopper remote list      # list CloudHopper Drime accounts
cloudhopper job list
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


Use `C` to create a portable job and `J` to open the job library. In the library,
`Enter` loads a job without transferring data, `E` edits it, and lowercase `e`
exports it. After loading a schema-v2 job, press `P` to review a plan and `R` to
run it. Sync plans with deletion candidates require `Y`; `n` or Escape cancels.
At terminal widths below 90 columns, CloudHopper shows one pane plus the other pane's
location. This is the intended Termux/SSH compact mode.

## Configuration

`cloudhopper config init` creates the machine configuration, jobs directory, and remote-account registry. Defaults use `platformdirs`; override them with `--config` or `--data-dir`. Use `cloudhopper config show` to inspect resolved paths and `cloudhopper config validate` to validate the file.

The global configuration stores machine settings, not pane locations or credentials. Optional path values are resolved relative to the config directory.

```toml
schema_version = 2

[paths]
data_dir = "~/.local/share/cloudhopper"
vaultconfig_dir = "~/.config/vaultconfig"

[rclone]
executable = "rclone"
config_path = "~/.config/rclone/rclone.conf"
provision = "ephemeral"

[ui]
confirm_before_run = true
confirm_destructive_sync = true
show_hidden = true
```

The remote-account registry contains non-secret references. Add an account without passing its token on the command line:

```bash
cloudhopper remote add drime-work "Drime Work" \
  --credential-ref env:DRIME_API_TOKEN --provision ephemeral
cloudhopper remote list
cloudhopper remote test drime-work
cloudhopper remote remove drime-work --yes
```

Supported credential references are `env:VARIABLE_NAME` and `vaultconfig:PROFILE:KEY`. `remote test` prompts for a VaultConfig passphrase when needed. CloudHopper never writes resolved credentials to the job file or its own configuration.

## Portable jobs

Schema-v2 jobs store two endpoints, an operation, filters, comparison settings, and rclone tuning. A job stores a Drime account ID and workspace, not a token. Local paths are machine-specific and may need rebinding after import.

Example local-to-Drime copy job:

```toml
schema_version = 2
profile_id = "project-docs"
name = "Project documents"

[operation]
mode = "copy"
direction = "left-to-right"
create_destination = false

[left]
type = "local"
path = "/home/alice/Documents/project"

[right]
type = "drime"
account = "drime-work"
workspace_id = 123
workspace_name = "Work"
path = "backups/project"

[filters]
exclude = ["/.git/", "*.tmp"]

[comparison]
algorithm = "sha256"
verify_after_transfer = true
preserve_mtime = true

[rclone]
transfers = 4
checkers = 8
```

Manage and run jobs with:

```bash
cloudhopper job list
cloudhopper job validate ~/.config/cloudhopper/jobs/project-docs.toml
cloudhopper job import ./project-docs.toml
cloudhopper job export ~/.config/cloudhopper/jobs/project-docs.toml ./portable.toml
cloudhopper job plan ~/.config/cloudhopper/jobs/project-docs.toml
cloudhopper job run ~/.config/cloudhopper/jobs/project-docs.toml
```

Add `--create-destination` to confirm creating missing Drime folders. Sync plans list remote-only files as deletion candidates only when the paths are not excluded and the local scan is complete. `job run` requires `--confirm-deletions` before moving those files to Drime trash. The operation is recoverable, not a permanent delete.

The CLI currently executes local-source to bound-Drime-destination jobs. The endpoint model can also represent rclone endpoints, but other endpoint pairs are not yet supported by this planning and execution path.

Legacy schema-v1 backup profiles remain supported by `backup plan` and `backup run`. Those commands are compatibility paths; use `job` commands for schema-v2 jobs. `cloudhopper config-example` is deprecated; use `cloudhopper config init`.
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
## Current scope

The generic file manager supports browsing and explicit rclone copy. Portable job planning and execution currently support a local source and a bound Drime destination. Generic remote-to-remote jobs, Drime-source downloads, move, rename, mkdir, bisync, and automatic conflict resolution are not implemented.

Sync deletion candidates are sent to Drime trash only after explicit confirmation. CloudHopper does not permanently delete those files. Plans and confirmations are review boundaries, not transactions. The TUI relays rclone's actual transfer output; cancellation of an in-flight transfer is not implemented.

## Name note

`cloudhopper` is a good metaphor for moving between clouds, but it is not a uniquely
owned term in software. Before a public release, re-check PyPI and consider whether a
more distinctive distribution name is desirable even if the `cloudhopper` import/command
name is retained.
