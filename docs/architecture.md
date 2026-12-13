# Architecture

CloudHopper separates the terminal browser, machine configuration, portable job model,
provider accounts, and transfer execution.

## TUI and CLI

The `prompt_toolkit` TUI presents a two-pane browser and keyboard-driven account,
endpoint, settings, job-library, and plan workflows. The CLI provides machine
configuration, account management, rclone remote discovery, and non-interactive job
operations.

The browser can represent more endpoint combinations than portable job execution
currently supports. Planning and running jobs requires a local source and a bound Drime
destination.

## Machine configuration and persistence

Machine-wide TOML configuration stores paths, rclone settings, and UI preferences. It
does not contain pane endpoints or credentials. CloudHopper stores account records in a
separate registry; records contain credential references rather than resolved secrets.

Portable jobs use schema version 2 and store endpoint bindings, operation semantics,
exclusions, comparison behavior, and rclone tuning. Schema-v1 backup profiles remain in
a compatibility and migration path. CloudHopper writes files atomically and uses private
file/directory permissions where supported.

## Endpoint and account model

Endpoints represent local paths, existing rclone remote/path pairs, or Drime
account/workspace/path bindings. A job references a Drime account ID. The account
registry resolves that ID to a credential reference and optional provisioning settings.

Local filesystem paths are machine-specific and can need rebinding after import. A
portable job never embeds the resolved provider token.

## Browser and rclone

The local browser uses Python filesystem operations. Generic remote browsing and
file-byte transfer use rclone. CloudHopper constructs argument arrays and starts rclone
without a shell command string.

rclone also moves file bytes for supported Drime jobs after CloudHopper has planned the
provider-specific operation.

## Drime provider service

The optional `pydrime` integration handles Drime-specific authentication checks,
workspace discovery, folder resolution, remote inventory, exact-entry integrity
verification, and recoverable trash operations. Drime may expose `file_hash` metadata,
but CloudHopper does not treat it as independent integrity evidence. For same-size
comparisons, CloudHopper hashes the stable local source and asks PyDrime's
`IntegrityService` to verify the exact Drime entry ID against that SHA-256. Only
`VERIFIED` establishes equality.

## Planning and execution pipeline

For supported jobs, CloudHopper:

1. loads a schema-v2 job and resolves its account binding;
2. scans the local source and evaluates exclusions;
3. reads Drime inventory and uses exact-entry verification for same-size files;
4. builds a plan containing transfers, conflicts, folder creation, issues, and sync
   deletion candidates;
5. requires applicable confirmations;
6. uses rclone for file bytes, verifies uploads with PyDrime when enabled, and uses
   Drime trash operations for confirmed sync candidates.

The CLI `job run` plans immediately before execution. The TUI exposes a plan for review
before the user chooses Run. Plans are review boundaries, not transactions.

## VaultConfig and syncengine

VaultConfig owns credential storage, encryption, and obfuscation. CloudHopper calls its
public API and does not reimplement those storage mechanisms.

CloudHopper uses `syncengine.ignore.IgnoreFileManager` for exclusion semantics.
syncengine is not the generic inter-cloud transfer engine in the current implementation.

## Current execution matrix

Portable job planning and execution currently support a **local source and a bound Drime
destination**. The browser and endpoint model can represent other pairs, but generic
remote-to-remote job planning, Drime-source downloads, move/rename/mkdir operations,
bisync, automatic conflict resolution, transactional plans, and cancellable/reconcilable
in-flight transfers are not implemented.
