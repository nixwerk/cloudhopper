---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0003
release_version: v0.1.0
kind: added
summary:
  Added portable schema-v2 jobs with endpoint bindings, copy and sync operations,
  account references, and import/export
status: accepted
audience: null
scopes: []
source_refs:
  - git:2f69fc807097271ff2fff0d8e00cbb62cc4f91df229b74bc968ab5c201a9dbbb
paths:
  - cloudhopper/backends/browser.py
  - cloudhopper/cli.py
  - cloudhopper/config.py
  - cloudhopper/credentials.py
  - cloudhopper/jobs/__init__.py
  - cloudhopper/jobs/models.py
  - cloudhopper/jobs/store.py
  - cloudhopper/persistence.py
  - cloudhopper/remotes/__init__.py
  - cloudhopper/remotes/models.py
  - cloudhopper/remotes/store.py
  - cloudhopper/tui/app.py
  - cloudhopper/tui/job_builder.py
  - tests/test_cli.py
  - tests/test_config.py
  - tests/test_credentials.py
  - tests/test_job_builder.py
  - tests/test_job_models.py
  - tests/test_job_store.py
  - tests/test_remote_accounts.py
  - tests/test_remote_models.py
  - tests/test_remote_store.py
  - tests/test_tui.py
issues: []
prs: []
sources:
  - git:2f69fc807097271ff2fff0d8e00cbb62cc4f91df229b74bc968ab5c201a9dbbb
contributors:
  - "@holgern"
breaking: false
internal: false
order: 3
---
