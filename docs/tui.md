# Terminal interface

CloudHopper uses a keyboard-driven two-pane browser. The active pane is highlighted.
Below 90 columns, the interface shows one pane and keeps the other pane's location
visible.

## Browser keys

| Key               | Action                                          |
| ----------------- | ----------------------------------------------- |
| `↑` / `k`         | Move up                                         |
| `↓` / `j`         | Move down                                       |
| `Enter`           | Open a directory                                |
| `Backspace` / `h` | Go to the parent location                       |
| `Tab`             | Switch active pane                              |
| `Space`           | Mark or unmark the current entry                |
| `g`               | Enter a local path or `remote:path` location    |
| `F5` / `c`        | Review and copy selected entries                |
| `r`               | Refresh the active pane                         |
| `E`               | Configure the active pane endpoint              |
| `e`               | Edit job exclusions                             |
| `A`               | Open Accounts                                   |
| `J`               | Open the job library                            |
| `N`               | Create a New Job from the two pane endpoints    |
| `C`               | Temporary alias for New Job                     |
| `P`               | Plan the loaded job                             |
| `R`               | Run the reviewed plan, only when it is runnable |
| `,`               | Open Settings                                   |
| `?`               | Open help                                       |
| `q`               | Quit                                            |

Keys are context-sensitive. For example, `e` exports from the job library but edits
exclusions in the browser; `E` configures an endpoint in the browser and edits a job in
the library. The on-screen footer and help reflect the current mode.

## Copy now or save a job

`F5` or `c` starts a reviewed copy of marked entries, or the cursor entry when nothing
is marked. The confirmation screen names the destination and warns that existing
destination files may be overwritten.

Use `N` to create a schema-v2 job from the current pane endpoints. The wizard guides you
through its name, operation, direction, exclusions, options, review, and save stages.
Follow the prompts for stage-specific controls.

## Job library and lifecycle

Press `J` to open saved jobs. Select a job with the arrow keys or `j`/`k`.

| Key     | Action                                 |
| ------- | -------------------------------------- |
| `Enter` | Load the job; no transfer starts       |
| `i`     | Import a TOML job file                 |
| `e`     | Export the selected job to a TOML file |
| `E`     | Edit the selected job                  |
| `d`     | Remove the selected saved job          |
| `r`     | Revalidate the selected job            |
| `Esc`   | Return to the browser                  |

After loading, the browser header shows the job name. Press `P` to build a read-only
plan and review its actions. `R` is offered only after a runnable plan exists. A run
confirmation may follow `R`, according to Settings. Any sync plan with deletion
candidates always requires its own `Y` confirmation; this gate cannot be disabled, and
confirmed candidates go to Drime trash.

Portable job planning and execution currently require a local source and a bound Drime
destination. Other endpoint pairs are not supported by this workflow. See
[Portable jobs](jobs.md).

## Accounts

Open Accounts with `A`. Move through the list with the arrow keys or `j`/`k`.

| Key   | Action                                    |
| ----- | ----------------------------------------- |
| `A`   | Add a Drime account                       |
| `E`   | Edit the selected account label           |
| `T`   | Test the selected account                 |
| `D`   | Start removing the account record         |
| `Y`   | Confirm account-record removal            |
| `Esc` | Cancel a removal or return to the browser |

Removing an account record does not delete VaultConfig credentials. Account creation
offers VaultConfig obfuscated storage, VaultConfig passphrase-encrypted storage, or an
environment-variable reference. Secret input is masked and CloudHopper files store only
a credential reference.

## Settings

Press `,` to open Settings. Move with the arrow keys or `j`/`k`, press `Enter` to edit,
`S` to save, `T` to test rclone settings, or `Esc` to return without saving.

Settings are grouped as paths/tools and interface/safety:

- rclone executable and config path;
- VaultConfig directory and default provisioning mode;
- `Show hidden files` filters hidden browser entries.
- `Confirm before run` asks for `Y` before runs that do not already require the separate
  sync-deletion confirmation.
- `Confirm destructive sync` asks for `Y` before sync runs even when no deletion
  candidates exist. If candidates do exist, a separate `Y` confirmation is always
  required regardless of this setting.

Changes are saved only after pressing `S`.

## Input mode

Text prompts display an `[INPUT]` badge, a labeled input box, and contextual
Enter/Escape instructions. `Enter` accepts the field and `Esc` cancels the current
field. Secret fields are masked.

## Narrow terminals

The compact single-pane layout below 90 columns is intentional for SSH and Termux. The
`Other:` location keeps the inactive pane endpoint visible, so copy direction remains
understandable.
