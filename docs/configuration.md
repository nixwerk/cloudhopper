# Configuration

CloudHopper separates machine-wide settings from pane locations and portable jobs. Its
configuration stores local paths, rclone settings, and interface preferences. It does
not store account tokens or the left and right endpoints for each job.

## Locate and initialize

```bash
cloudhopper config path
cloudhopper config init
```

The default config file is selected with `platformdirs` and varies by operating system.
`config init` creates missing resources without overwriting an existing config file.
Starting the TUI also bootstraps configuration when needed.

The global `--config` option selects a config file and `--data-dir` overrides the
platform data directory. Place these root options before the subcommand:

```bash
cloudhopper --config ./config.toml --data-dir ./data config show
```

## Generated configuration

A generated version-2 config is equivalent to:

```toml
schema_version = 2

[paths]
jobs_dir = "jobs"
remotes_file = "remotes.toml"
vaultconfig_dir = "vaultconfig"

[rclone]
executable = "rclone"
config_path = "rclone.conf"
provision = "ephemeral"

[ui]
confirm_before_run = true
confirm_destructive_sync = true
show_hidden = true
```

The data directory defaults to the `platformdirs` user data directory. Relative paths in
the config are resolved from the config file's directory. A path can also use `~` and
environment-variable expansion.

## Paths and tools

- `paths.jobs_dir` is the directory for saved job files.
- `paths.remotes_file` is CloudHopper's account registry. It is not the rclone config.
- `paths.vaultconfig_dir` is the VaultConfig directory used for credential references.
- `paths.data_dir` optionally sets the platform data directory.
- `rclone.executable` selects the rclone executable. `CLOUDHOPPER_RCLONE` can override
  it for the process.
- `rclone.config_path` selects the rclone config file. By default CloudHopper uses
  `rclone.conf` under the config directory.
- `rclone.provision` is the default Drime provisioning strategy: `ephemeral` or
  `managed-config`.

CloudHopper does not create or populate a user's rclone configuration. Configure rclone
separately, then point CloudHopper at that file if it is not the default.

## Interface and safety

The `[ui]` settings apply to the TUI:

- `show_hidden` controls whether hidden browser entries are shown.
- `confirm_before_run` asks for `Y` before a run that does not already require a
  separate sync-deletion confirmation.
- `confirm_destructive_sync` asks for `Y` before a sync run when the plan has no
  deletion candidates. If candidates exist, CloudHopper always requires a separate
  explicit confirmation, regardless of this setting.

The CLI keeps explicit run flags as safety gates. It does not use these TUI confirmation
preferences to bypass `--create-destination` or `--confirm-deletions`.

## Inspect and validate

```bash
cloudhopper config show
cloudhopper config validate
```

`config show` prints resolved paths, provisioning settings, and all three UI flags.
`config validate` validates the config file and reports an error if it does not exist.
See [Accounts and credentials](accounts.md) for credential references and
[Safety model](safety.md) for run confirmations.
