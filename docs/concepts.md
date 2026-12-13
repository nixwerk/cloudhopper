# Concepts

CloudHopper keeps machine configuration, provider accounts, endpoints, and portable jobs
separate.

## Machine configuration

Machine configuration tells CloudHopper where to find local state and tools: job files,
the account registry, VaultConfig data, and rclone. It also contains interface and
safety preferences. It does not store the left and right endpoints for every job.

Use `cloudhopper config path` to locate the configuration file and
`cloudhopper config show` to inspect resolved settings.

## Endpoint

An endpoint is one side of the browser or a portable job. CloudHopper can represent:

- a local filesystem path;
- an existing rclone remote and path;
- a Drime account, workspace, and path.

The browser can navigate endpoint combinations that the job planner cannot execute.
Portable job planning and execution currently support a local source and a bound Drime
destination. Do not infer that every selectable endpoint pair is runnable.

## Account and rclone remote

A CloudHopper **account** is a non-secret provider binding. A Drime account has a stable
ID, label, provider, credential reference, and optional rclone provisioning settings.
Jobs refer to the account by ID.

An **rclone remote** is a named connection configured in rclone's own configuration
file. It is not a CloudHopper account. The CLI keeps the nouns separate:

```bash
cloudhopper account list
cloudhopper rclone remote list
```

## Credential reference

CloudHopper files store references, not resolved secrets. Supported references include:

```text
env:VARIABLE_NAME
vaultconfig:PROFILE:KEY
```

VaultConfig owns secret-at-rest behavior. Its reversible obfuscation mode is not the
same as passphrase encryption. See [Accounts and credentials](accounts.md).

## Portable job

A schema-v2 job records two endpoints and an operation, including direction,
destination-creation policy, exclusions, comparison behavior, and rclone tuning. It
contains account bindings and credential references, never the resolved provider token.

Local filesystem paths are machine-specific. An imported job can need endpoint rebinding
before it can be planned.

## Browser copy and job operation

`F5` or `c` reviews and copies selected browser entries immediately. It does not create
a saved job.

A saved job has a `copy` or `sync` operation. Copy transfers included source files and
does not remove destination-only files. Sync can produce destination-only deletion
candidates after a complete source scan and exclusion evaluation.

## Plan and run

Planning is a read-only review boundary. It reports source and destination state,
included and excluded files, comparison results, conflicts, missing destination folders,
and sync deletion candidates. A run plans again immediately before execution.

When applicable, running requires explicit confirmation to create destination folders or
apply sync deletion candidates. Confirmed Drime deletion candidates are moved to
recoverable trash, not permanently deleted. These safeguards do not make a plan
transactional: a remote can change between planning and execution.
