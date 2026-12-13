---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0004
release_version: v0.1.0
kind: added
summary:
  Added Drime account management and confirmed sync deletions to recoverable trash
status: accepted
audience: null
scopes: []
source_refs:
  - git:81f59683a41a9a63b197aea0d858d61f94778fec734a85a62b920c08f6fead4e
paths:
  - README.md
  - cloudhopper/backends/rclone_config.py
  - cloudhopper/cli.py
  - cloudhopper/executor.py
  - cloudhopper/jobs/store.py
  - cloudhopper/planner.py
  - cloudhopper/providers/drime.py
  - cloudhopper/remotes/store.py
  - cloudhopper/tui/app.py
  - cloudhopper/tui/presentation.py
  - cloudhopper/tui/theme.py
  - tests/test_backup_acceptance.py
  - tests/test_cli.py
  - tests/test_drime_service.py
  - tests/test_executor.py
  - tests/test_planner.py
  - tests/test_rclone_config.py
  - tests/test_remote_store.py
  - tests/test_tui.py
issues: []
prs: []
sources:
  - git:81f59683a41a9a63b197aea0d858d61f94778fec734a85a62b920c08f6fead4e
contributors:
  - "@holgern"
breaking: false
internal: false
order: 4
---
