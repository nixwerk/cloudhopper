# Accounts and credentials

A CloudHopper account is a non-secret provider binding. For Drime, it connects a stable
CloudHopper account ID and label to a credential reference. Portable jobs refer to the
account by ID.

An account is different from an rclone remote. Accounts are stored in CloudHopper's
registry; rclone remotes are defined in the rclone configuration file. Use
`cloudhopper account` for accounts and `cloudhopper rclone remote list` for rclone
remotes.

## Add a Drime account

In the TUI, press `A` to open Accounts and press `A` to add an account. Choose one of
these credential options:

1. VaultConfig, obfuscated;
2. VaultConfig, passphrase encrypted;
3. an environment-variable reference.

For VaultConfig storage, CloudHopper tests the credential before saving it. Obfuscation
is reversible and is not equivalent to passphrase encryption. For an environment
reference, enter the variable name, not the token. Secret fields are masked.

The CLI accepts a reference rather than a raw token:

```bash
cloudhopper account add drime-work "Drime Work" \
  --credential-ref env:DRIME_API_TOKEN
```

The process must have that environment variable set when CloudHopper resolves the
reference. For VaultConfig, use a reference such as `vaultconfig:PROFILE:KEY`;
CloudHopper asks for the passphrase when an encrypted credential must be unlocked.

## Test and list accounts

```bash
cloudhopper account list
cloudhopper account test drime-work
```

Testing resolves the credential in memory and asks Drime for available workspaces. The
token is not printed. Drime support requires the optional `pydrime` integration.

## Remove an account

The CLI requires `--yes`:

```bash
cloudhopper account remove drime-work --yes
```

The TUI requires a separate `Y` confirmation. Removing an account removes only the
CloudHopper account record. It does not delete or alter the VaultConfig credential. Jobs
that refer to the removed account cannot use that binding until it is configured again.

## What CloudHopper stores

CloudHopper stores references such as:

```text
env:DRIME_API_TOKEN
vaultconfig:drime-work:token
```

The resolved token is not written to `config.toml`, the account registry, or portable
job TOML files. Keep environment-variable values and VaultConfig passphrases outside
command arguments and job files.
