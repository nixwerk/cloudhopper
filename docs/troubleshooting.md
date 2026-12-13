# Troubleshooting

Start with the diagnostics and resolved settings:

```bash
cloudhopper doctor
cloudhopper config show
```

## rclone is not found

Confirm that rclone is installed and available on `PATH`. Set `rclone.executable` to its
executable name or path, or use `CLOUDHOPPER_RCLONE` for a process-level override. Run
`cloudhopper doctor` again.

## rclone configuration is not found

CloudHopper defaults to `rclone.conf` under its config directory. If rclone uses another
file, set `rclone.config_path` to that path and inspect the resolved value with
`cloudhopper config show`.

## Drime support is unavailable

Install the Drime extra:

```bash
python -m pip install 'cloudhopper[drime]'
```

Then use `cloudhopper account test ACCOUNT_ID` to test the configured account and
credential reference.

## PyDrime integrity API is unavailable

Check `cloudhopper doctor` for the `PyDrime integrity API` result. If PyDrime is not
installed, install the Drime extra. If it is installed but too old or cannot be
imported, use a PyDrime build that exports `IntegrityService`, `IntegrityStatus`, and
`IntegrityVerification`.

Same-size comparison requires this API and blocks planning if exact equality cannot be
established. Disabling `verify_after_transfer` only disables post-transfer verification.
When that setting is enabled, an upload that is mismatched or unverified fails the run.

## VaultConfig is unavailable

Install the VaultConfig extra:

```bash
python -m pip install 'cloudhopper[vaultconfig]'
```

If VaultConfig is not needed, use an existing environment-variable reference such as
`env:DRIME_API_TOKEN`.

## VaultConfig asks for a passphrase

Passphrase-encrypted credentials must be unlocked when used. CloudHopper prompts for the
passphrase and does not save it. Obfuscated storage is reversible and is not equivalent
to passphrase encryption.

## A job needs rebind

Imported local paths can be machine-specific, and legacy Drime bindings may not match a
configured account. In the TUI, open the job library with `J`, select the job, and use
`E` to edit its endpoints. Configure the local path or Drime account/workspace/path,
save the job, then plan it again. `cloudhopper job show JOB` displays rebind status.

## Plan refuses to run

Review the plan output and resolve its blockers. Common causes include:

- unsupported endpoint pair; current job planning requires a local source and bound
  Drime destination;
- incomplete local scan or scan warning;
- conflicts or other plan issues;
- missing or unconfigured Drime account;
- unavailable credential;
- missing destination folders without `--create-destination`;
- sync deletion candidates without `--confirm-deletions`.

The TUI reports the equivalent state and asks for applicable confirmations.

## Colors or terminal display are undesirable

Use a real terminal for the full-screen interface. Disable color with:

```bash
NO_COLOR=1 cloudhopper
```

## Narrow terminal

Below 90 columns, CloudHopper intentionally switches to a single-pane layout. The
inactive pane's location remains visible. This compact mode is intended for SSH and
Termux.
