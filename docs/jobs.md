# Portable jobs

CloudHopper's primary saved workflow uses portable job schema version 2. A job stores
endpoint and operation settings, not resolved provider credentials.

## Job contents

A job records a stable profile ID, a name, left and right endpoints, and operation
settings. It can also include exclusions, comparison behavior, and rclone transfer
tuning.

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

The Drime endpoint refers to an account ID. The account registry holds a credential
reference; neither it nor the job file contains the resolved token. Local paths are
machine-specific and may require rebinding after import.

## Copy and sync

- `copy` transfers included source files. Destination-only files are not removed.
- `sync` makes the supported destination reflect the source. Destination-only files can
  become deletion candidates.

Exclusion patterns use CloudHopper's syncengine-backed ignore semantics. SHA-256
comparison is used by the current portable planning path.

Drime `file_hash` metadata is not proof of stored content. Every existing same-size file
is compared by hashing the stable local file and asking PyDrime to verify the exact
Drime entry. `VERIFIED` skips the file, `MISMATCH` schedules an upload, and `UNVERIFIED`
blocks the plan as a conflict. This comparison still runs when post-transfer
verification is disabled.

`verify_after_transfer = true` requires exact server-side SHA-256 verification for every
uploaded Drime file. A mismatch, unverified result, missing entry, or verification error
fails the run. When set to `false`, the transfer may complete without cryptographic
verification of uploaded files. This setting controls post-transfer checks only; it does
not disable the same-size comparison above.

## Current execution limits

The endpoint model can represent local paths, rclone remotes, and Drime
account/workspace/path endpoints. However, portable job planning and execution currently
support only a **local source and a bound Drime destination**. Generic remote-to-remote
jobs, Drime-source downloads, move/rename/mkdir operations, bisync, and automatic
conflict resolution are not implemented.

Keep this limit in mind before planning or running a job. A job that uses another
endpoint pair can be stored or browsed but is not runnable through the current plan/run
path.

## Plan before run

Planning is read-only. It scans and compares the source and destination and reports
included/excluded counts, transfer actions, conflicts, missing destination folders, and
sync deletion candidates.

Use the CLI:

```bash
cloudhopper job plan project-docs
```

Or load the job in the TUI and press `P`. Review the plan before running. The TUI runs
the reviewed plan; CLI `job run` builds a fresh plan immediately before execution.

If destination folders need creation, the CLI requires explicit confirmation:

```bash
cloudhopper job run project-docs --create-destination
```

If a sync plan has deletion candidates, the CLI also requires:

```bash
cloudhopper job run project-docs --confirm-deletions
```

When both conditions apply, pass both flags to the same `job run` command.

In the TUI, confirm the applicable prompts. Confirmed Drime sync deletion candidates are
moved to recoverable trash, not permanently deleted. Planning and confirmation are
review boundaries, not transactions; a remote can change between plan and run.

## CLI workflow and locators

List and inspect jobs:

```bash
cloudhopper job list
cloudhopper job show project-docs
cloudhopper job validate project-docs
```

`job show` reports the ID, name, schema version, endpoints, operation, exclusion count,
comparison settings, rclone tuning, rebind status, and relevant safety details. It never
prints credential references or resolved secrets.

For `show`, `validate`, `export`, `plan`, and `run`, a job locator can be:

1. an existing file path;
2. an exact profile ID;
3. an exact saved filename stem;
4. an exact unique job name.

The first matching category wins in that order. Ambiguous profile IDs or names fail
safely and identify the matching profile IDs. Existing paths remain supported, including
external portable TOML files.

Export and import portable files:

```bash
cloudhopper job export project-docs ./project-docs.toml
cloudhopper job import ./project-docs.toml
```

Import validates the job. A local path that is unavailable on this machine can leave the
job in a needs-rebind state rather than preventing import. Rebind endpoints before
planning.

## Legacy schema-v1 profiles

Schema-v1 backup profiles remain readable and supported by the legacy
`cloudhopper backup plan` and `cloudhopper backup run` compatibility commands. New
primary jobs use schema v2. See [CLI reference](cli.md) for the compatibility notice and
command details.
