# CloudHopper

CloudHopper is a keyboard-driven terminal file manager and job runner for local paths,
rclone remotes, and provider-aware cloud workflows. It provides a two-pane TUI,
CloudHopper-managed provider accounts, and portable schema-v2 jobs. Drime is the first
native provider.

## Current scope

The browser can navigate local paths, existing rclone remotes, and Drime
account/workspace/path endpoints. Portable job planning and execution currently require
a local source and a bound Drime destination. Other endpoint pairs can be browsed or
represented in a job, but are not supported by the current plan/run workflow.

## Features

- Keyboard-driven, responsive two-pane terminal interface.
- rclone-based remote browsing and generic file-byte transfer.
- Drime-aware planning, exact-entry SHA-256 integrity checks, and recoverable trash
  handling for confirmed sync candidates.
- Portable schema-v2 jobs with import/export, exclusions, comparison settings, and
  explicit run safeguards.
- Credential references backed by environment variables or optional VaultConfig.

## Requirements

- Python 3.10 or newer.
- rclone installed separately.
- A real terminal for the full-screen interface.

Drime support requires the optional `pydrime` integration with the exact-entry integrity
API. `cloudhopper doctor` reports whether that capability is available. VaultConfig is
optional.

## Install

```bash
python -m pip install cloudhopper
```

Optional integrations:

```bash
python -m pip install 'cloudhopper[drime]'
python -m pip install 'cloudhopper[vaultconfig]'
python -m pip install 'cloudhopper[all]'
```

## Quick start

```bash
cloudhopper doctor
cloudhopper
```

In the TUI:

```text
A  add and test a Drime account
E  configure the active pane endpoint
Tab switch pane
N  create a portable job from the two panes
J  open saved jobs
P  plan the loaded job
R  run a runnable reviewed plan
?  help
```

`C` is a temporary alias for `N`. Use `F5` or `c` for a reviewed browser copy; this does
not create a saved job. Sync deletion candidates always require separate confirmation
and are moved to Drime trash.

The CLI starts with commands such as:

```bash
cloudhopper account list
cloudhopper rclone remote list
cloudhopper job list
cloudhopper job plan JOB
```

Do not pass provider tokens as command-line arguments. CloudHopper stores credential
references, not resolved secrets.

## Documentation

The [CloudHopper manual](docs/index.md) covers getting started, concepts, TUI use, jobs,
accounts, configuration, CLI, safety, troubleshooting, and architecture.

Build the documentation with warnings treated as errors:

```bash
python docs/make.py html
```

## Architecture

CloudHopper uses Python filesystem operations for local browsing, rclone for generic
remote access and file bytes, the optional Drime API integration for provider-specific
planning, and VaultConfig for secret-at-rest behavior. `syncengine` currently supplies
ignore-pattern semantics; it is not the generic inter-cloud transfer engine.

## Development

```bash
python -m pip install -e '.[dev]'
ruff check cloudhopper tests
pytest -q
```

Project versions derive from Git tags through `setuptools_scm`; source archives use a
declared fallback version.
