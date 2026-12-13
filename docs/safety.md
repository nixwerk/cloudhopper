# Safety model

CloudHopper separates planning from execution and keeps provider secrets outside its own
config, account registry, and portable job files.

## Secrets and local state

CloudHopper stores credential references such as `env:VARIABLE_NAME` or
`vaultconfig:PROFILE:KEY`, not resolved provider tokens. Secret input is masked in the
TUI. VaultConfig owns encryption and obfuscation behavior; obfuscation is reversible and
must not be described as encryption.

An account record refers to a credential. Removing the account record does not delete
the VaultConfig credential. Do not place tokens or VaultConfig passphrases in command
arguments, job files, or logs.

## Planning is read-only

A plan scans and compares the source and destination and reports the intended actions.
Review included and excluded files, conflicts, missing destination folders, and sync
deletion candidates before running.

A plan is not a filesystem transaction. Remote state can change after the plan is
displayed. The TUI runs the plan the user reviewed. The CLI `job run` plans again
immediately before execution.

## Destination creation

Missing destination folders are not silently created by CLI job runs. When required, the
CLI refuses to run without `--create-destination`. The TUI also presents destination
creation for review before it starts a run.

## Sync deletion candidates

For supported Drime sync jobs, destination-only files can become deletion candidates
only after a complete source scan and exclusion evaluation. If candidates exist, a
separate explicit confirmation is mandatory, including in the TUI when confirmation
preferences are disabled. The CLI requires `--confirm-deletions`.

Confirmed candidates are moved to Drime trash and are recoverable. CloudHopper does not
permanently delete them in this workflow.

## Transfer behavior and limits

CloudHopper invokes rclone with an argument array rather than building a shell command
string. rclone moves file bytes; Drime APIs provide provider-specific inventory and
trash behavior.

Portable job planning and execution currently support a local source and a bound Drime
destination. Other endpoint combinations are not supported by this workflow. In-flight
transfer cancellation and reconciliation are not implemented. A run can therefore be
interrupted without transactional rollback.

## Exact content integrity

Drime `file_hash` values are provider metadata, not independent evidence of stored
content. For every existing same-size file, CloudHopper hashes the stable local source
and asks PyDrime to verify the exact remote entry. A verified match is unchanged, a
verified mismatch is uploaded, and an unverified result blocks planning as a conflict.
Metadata does not decide equality.

When `verify_after_transfer = true`, every uploaded file must receive an exact
server-side SHA-256 verification result. A mismatch, unverified result, missing entry,
or provider error fails the run before metadata repair. When it is `false`,
post-transfer verification is explicitly disabled and a transfer can complete without
cryptographic verification. This setting does not disable exact checks for existing
same-size files.
