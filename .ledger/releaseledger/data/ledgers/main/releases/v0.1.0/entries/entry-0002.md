---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0002
release_version: v0.1.0
kind: added
summary:
  Added local-to-Drime backup plans with exclusions, SHA-256 comparison, upload
  verification and client-time preservation
status: accepted
audience: null
scopes: []
source_refs:
  - git:6763080278680b8090ab08c90732619a0bb150f2ca51179b2e6529274de431d2
paths:
  - cloudhopper/backends/rclone.py
  - cloudhopper/backends/rclone_config.py
  - cloudhopper/cli.py
  - cloudhopper/config.py
  - cloudhopper/doctor.py
  - cloudhopper/errors.py
  - cloudhopper/executor.py
  - cloudhopper/filters.py
  - cloudhopper/hashing.py
  - cloudhopper/jobs/__init__.py
  - cloudhopper/jobs/models.py
  - cloudhopper/jobs/store.py
  - cloudhopper/planner.py
  - cloudhopper/providers/__init__.py
  - cloudhopper/providers/drime.py
  - cloudhopper/scanner.py
  - cloudhopper/tui/app.py
  - cloudhopper/tui/backup_builder.py
  - cloudhopper/tui/exclusions.py
  - pyproject.toml
  - tests/test_backup_acceptance.py
  - tests/test_backup_builder.py
  - tests/test_cli.py
  - tests/test_config.py
  - tests/test_drime_service.py
  - tests/test_exclusion_editor.py
  - tests/test_executor.py
  - tests/test_filters.py
  - tests/test_hashing.py
  - tests/test_job_models.py
  - tests/test_job_store.py
  - tests/test_planner.py
  - tests/test_rclone.py
  - tests/test_rclone_config.py
  - tests/test_scanner.py
  - tests/test_tui.py
issues: []
prs: []
sources:
  - git:6763080278680b8090ab08c90732619a0bb150f2ca51179b2e6529274de431d2
contributors:
  - "@holgern"
breaking: false
internal: false
order: 2
---
