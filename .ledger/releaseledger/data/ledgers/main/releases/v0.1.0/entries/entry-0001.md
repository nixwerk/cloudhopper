---
schema_version: 2
object_type: release_entry
versioning:
  schema_version: 1
  revision: 1
entry_id: entry-0001
release_version: v0.1.0
kind: added
summary:
  Added a two-pane terminal file manager for local and rclone locations, with reviewed
  copies and live transfer output
status: accepted
audience: null
scopes: []
source_refs:
  - git:3d16e4b7c8136807e38e8b0d645e8983fbdab82978ecf90bf50fbf0f6920c3f8
paths:
  - .codecrate.toml
  - .gitignore
  - .ledger/ledger.toml
  - .ledger/taskledger/.ledger-project.toml
  - .ledger/taskledger/config.toml
  - .pre-commit-config.yaml
  - .prettierrc.yml
  - .ruff.toml
  - DESIGN.md
  - README.md
  - cloudhopper/__init__.py
  - cloudhopper/__main__.py
  - cloudhopper/backends/__init__.py
  - cloudhopper/backends/browser.py
  - cloudhopper/backends/local.py
  - cloudhopper/backends/rclone.py
  - cloudhopper/cli.py
  - cloudhopper/config.py
  - cloudhopper/credentials.py
  - cloudhopper/doctor.py
  - cloudhopper/models.py
  - cloudhopper/providers/__init__.py
  - cloudhopper/providers/base.py
  - cloudhopper/providers/drime.py
  - cloudhopper/tui/__init__.py
  - cloudhopper/tui/app.py
  - pyproject.toml
  - tests/test_config.py
  - tests/test_credentials.py
  - tests/test_local_backend.py
  - tests/test_models.py
  - tests/test_rclone.py
  - tests/test_tui.py
issues: []
prs: []
sources:
  - git:3d16e4b7c8136807e38e8b0d645e8983fbdab82978ecf90bf50fbf0f6920c3f8
contributors:
  - "@holgern"
breaking: false
internal: false
order: 1
---
