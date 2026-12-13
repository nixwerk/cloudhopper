# Getting started

CloudHopper is a keyboard-driven terminal file manager with a portable job workflow. It
browses local paths and rclone remotes, manages provider accounts, and plans supported
Drime transfers before running them.

## Requirements

- Python 3.10 or newer
- rclone installed separately
- A real terminal for the full-screen interface

Drime support is optional and requires `pydrime`. VaultConfig is optional and is needed
only for VaultConfig-backed credentials.

## Install

Install the base application:

```bash
python -m pip install cloudhopper
```

Install optional integrations as needed:

```bash
python -m pip install 'cloudhopper[drime]'
python -m pip install 'cloudhopper[vaultconfig]'
python -m pip install 'cloudhopper[all]'
```

The `all` extra includes both Drime and VaultConfig support.

## Check the environment

```bash
cloudhopper doctor
```

Doctor checks Python, terminal access, rclone, configured paths, and optional
integrations. A warning about an optional integration is not necessarily fatal if you do
not use that feature.

## Start CloudHopper

```bash
cloudhopper
```

On first launch, CloudHopper creates missing machine configuration, job storage, and the
account registry. The configuration location is selected by `platformdirs` and varies by
operating system. See [Configuration](configuration.md) for path and setting details.

## First workflow

1. Press `A` to open Accounts. Press `A` again to add a Drime account, select a
   credential-storage option, then test and save it.
2. Press `E` to configure the active pane endpoint. For Drime, choose an account,
   workspace, and folder.
3. Press `Tab` to switch panes and `E` to configure the other endpoint.
4. Navigate with the arrow keys or `j`/`k`. Use `N` to create one portable job from the
   two pane endpoints. `C` is a temporary alias for `N`.
5. Set the job operation and direction, review its options, then save it.
6. Press `J`, select the saved job, and press `Enter` to load it. Loading does not
   transfer data.
7. Press `P` to build and review a plan. Press `R` only when the plan is runnable.
   Confirm missing destination creation or sync deletion candidates when prompted.

Portable job planning and execution currently require a local source and a bound Drime
destination. Other endpoint pairs can be browsed or represented in jobs, but are not
supported by this plan/run path. Read [Portable jobs](jobs.md) before running a sync.

## Immediate copy versus a saved job

`F5` or `c` starts a reviewed browser copy of the marked entries, or the cursor entry
when nothing is marked. It is not a saved job and does not provide the portable job plan
workflow. Use `N` when you want a reusable job with explicit copy/sync settings.

## CLI quick start

The CLI can manage accounts and jobs without opening the TUI:

```bash
cloudhopper account list
cloudhopper rclone remote list
cloudhopper job list
cloudhopper job show project-docs
cloudhopper job plan project-docs
```

Use a configured account credential reference rather than passing a token in
command-line arguments. See [Accounts and credentials](accounts.md) and the
[CLI reference](cli.md).

## Narrow terminals

Below 90 columns, CloudHopper switches to a single-pane layout and keeps the other
pane's location visible. This compact mode is intentional for SSH and Termux. A mouse is
not required. Set `NO_COLOR=1` if you prefer monochrome output.
