# CLI reference

The CLI manages machine configuration, accounts, rclone remote discovery, and portable
jobs. Run `cloudhopper` without a subcommand to start the TUI.

## Global options

| Option           | Meaning                               |
| ---------------- | ------------------------------------- |
| `--version`      | Print the CloudHopper version         |
| `--config PATH`  | Select the machine configuration file |
| `--data-dir DIR` | Override the platform data directory  |

Global options are parsed at the root and are safest before the subcommand:

```bash
cloudhopper --config ./config.toml job list
```

## Start and diagnose

```bash
cloudhopper
cloudhopper doctor
```

Starting the TUI bootstraps missing configuration. `doctor` checks Python, terminal
access, rclone, configured paths, and optional integrations. An optional integration
warning is not necessarily fatal if the feature is not used.

## Configuration

```bash
cloudhopper config init
cloudhopper config path
cloudhopper config show
cloudhopper config validate
```

`init` creates missing resources and does not overwrite an existing config file. `show`
prints resolved settings, including the UI flags. `validate` checks an existing config
file. See [Configuration](configuration.md).

## Accounts

Use `account` for CloudHopper-managed provider bindings:

```bash
cloudhopper account list
cloudhopper account add drime-work "Drime Work" \
  --credential-ref env:DRIME_API_TOKEN
cloudhopper account test drime-work
cloudhopper account remove drime-work --yes
```

`account add` accepts a credential reference, not a raw token. `--provision` can select
`ephemeral` or `managed-config`; `--rclone-name` sets an optional name. Removal requires
`--yes` and deletes only the CloudHopper account record, not the credential stored by
VaultConfig. See [Accounts and credentials](accounts.md).

## rclone remotes

Use the explicit namespace to list names from the configured rclone config:

```bash
cloudhopper rclone remote list
```

This lists rclone remotes, not CloudHopper accounts.

## Portable jobs

```bash
cloudhopper job list
cloudhopper job show project-docs
cloudhopper job validate project-docs
cloudhopper job import ./project-docs.toml
cloudhopper job export project-docs ./project-docs.toml
cloudhopper job plan project-docs
cloudhopper job run project-docs
```

`job list` reports name, ID, status, and saved file. `job show` reports the job ID,
name, schema version, endpoints, operation, exclusion count, comparison settings, rclone
tuning, rebind status, and safety details. It does not display credential references or
resolved secrets.

For `show`, `validate`, `export`, `plan`, and `run`, a job locator can be an existing
path, exact profile ID, exact saved filename stem, or exact unique job name, in that
precedence order. Ambiguous matches fail with the matching profile IDs. Existing paths
remain accepted, including external job TOML files.

`job import` validates a portable TOML file. `job export` writes a portable file and
does not export resolved credentials. Both commands support `--overwrite`.

### Planning and running

Planning is read-only. The current portable job execution path requires a local source
and a bound Drime destination. Other endpoint pairs are not supported by this planner.

`job run` plans immediately before execution. If destination folders are missing,
confirm creation with:

```bash
cloudhopper job run project-docs --create-destination
```

If a sync plan has deletion candidates, confirm them with:

```bash
cloudhopper job run project-docs --confirm-deletions
```

Both flags may be required for the same run. Confirmed Drime deletion candidates move to
recoverable trash, not permanent deletion. See [Portable jobs](jobs.md) and
[Safety model](safety.md).

## Compatibility commands and aliases

These commands remain available during the deprecation window:

- `cloudhopper remote ...` aliases `cloudhopper account ...` and prints a replacement
  warning to stderr.
- `cloudhopper remotes` aliases `cloudhopper rclone remote list` and prints a
  replacement warning to stderr.
- `cloudhopper config-example` prints only a deprecation warning to stderr. Use
  `cloudhopper config init` and `cloudhopper config show`.
- `cloudhopper backup plan` and `cloudhopper backup run` are compatibility-only commands
  for schema-v1 backup profiles. Use `cloudhopper job ...` for portable schema-v2 jobs.

For example:

```text
warning: 'cloudhopper remote' is deprecated; use 'cloudhopper account'.
```

## Exit codes

Common CLI results are `0` for success, `1` for execution/environment failure, `2` for
usage, validation, or planning refusal, and `130` for interruption. These are current
conventions, not a normalized compatibility guarantee for every subcommand.
