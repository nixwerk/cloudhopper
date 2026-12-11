# Design decisions for the first MVP

## Scope

The first implementation deliberately stops before synchronization semantics. It proves
the portable packaging, terminal interaction, path model, rclone process boundary,
optional provider boundary, and VaultConfig credential boundary.

## Decisions

1. Python 3.10+ rather than 3.11+: the supplied PyDrime snapshot supports 3.10 and this
   improves the chance of fitting existing Synology Python installations.
2. Flat package layout and `setuptools_scm`, with a source-archive fallback version.
3. `argparse` rather than Typer for the tiny bootstrap CLI, reducing dependencies.
4. `prompt_toolkit` for the TUI, rendered as a single responsive view to keep compact
   SSH and Termux behavior predictable.
5. Local browsing uses Python's filesystem API; remote browsing uses `rclone lsjson`.
6. All generic copies use `rclone copyto`, including remote-to-remote. No shell command
   strings are constructed.
7. No delete/move/sync/bisync in this MVP. The first mutation is copy-only and requires
   an explicit review dialog.
8. PyDrime is optional. Its adapter does not assert content-hash or original-mtime
   capability until live semantics and explicit remote/account/workspace/root binding
   are verified.
9. VaultConfig is optional. CloudHopper resolves references through its public
   ConfigManager and never reimplements obfuscation or encryption.
10. syncengine is reserved for later native local-source workflows; it is not treated as
    an arbitrary inter-cloud engine.

## Next implementation slices

- Add destination existence checks and explicit overwrite/keep-both choices.
- Add cancellable transfer tasks and interruption reconciliation.
- Add mkdir/rename/move with capability checks and review plans.
- Add SQLite run/operation history and overlap locking.
- Add explicit rclone-remote <-> Drime account/workspace/root binding.
- Add Drime metadata enrichment and live tests for hash/mtime semantics.
- Add evidence-aware comparison and verified copy before any destructive
  synchronization.
