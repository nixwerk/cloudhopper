---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0006
release_version: v0.1.0
kind: docs
summary:
  Documented jobs, accounts, CLI and safety; added lookup by profile ID, filename stem
  or unique name
status: accepted
audience: null
scopes: []
source_refs:
  - git:48888f943069f842a94c31ae03300db3c2b719628f613db0227bd4bb7d8cdac8
paths:
  - README.md
  - cloudhopper/backends/rclone_config.py
  - cloudhopper/cli.py
  - cloudhopper/config.py
  - cloudhopper/executor.py
  - cloudhopper/jobs/store.py
  - cloudhopper/planner.py
  - cloudhopper/providers/drime.py
  - cloudhopper/tui/app.py
  - docs/accounts.md
  - docs/architecture.md
  - docs/cli.md
  - docs/concepts.md
  - docs/configuration.md
  - docs/getting-started.md
  - docs/index.md
  - docs/jobs.md
  - docs/safety.md
  - docs/troubleshooting.md
  - docs/tui.md
  - tests/test_backup_acceptance.py
  - tests/test_cli.py
  - tests/test_config.py
  - tests/test_drime_service.py
  - tests/test_executor.py
  - tests/test_job_store.py
  - tests/test_planner.py
  - tests/test_rclone_config.py
  - tests/test_remote_store.py
  - tests/test_tui.py
issues: []
prs: []
sources:
  - git:48888f943069f842a94c31ae03300db3c2b719628f613db0227bd4bb7d8cdac8
contributors:
  - "@holgern"
breaking: false
internal: false
order: 6
---
