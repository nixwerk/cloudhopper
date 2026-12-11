import asyncio
from pathlib import Path

from cloudhopper.backends.rclone import RcloneRunner
from cloudhopper.models import Location, TransferPlan


def _fake_rclone(tmp_path: Path) -> Path:
    script = tmp_path / "fake-rclone"
    script.write_text(
        r"""#!/usr/bin/env python3
import json
import sys
args = sys.argv[1:]
if args and args[0] == "version":
    print("rclone v1.99.0-test")
    raise SystemExit(0)
if args[:2] == ["listremotes", "--json"]:
    print(json.dumps([{"Name": "drime:"}, {"Name": "archive:"}]))
    raise SystemExit(0)
if args and args[0] == "listremotes":
    print("drime:\\narchive:")
    raise SystemExit(0)
if args and args[0] == "lsjson":
    print(json.dumps([
        {"Name": "Folder", "IsDir": True, "Size": -1},
        {"Name": "a.txt", "IsDir": False, "Size": 3, "ModTime": "2026-01-02T03:04:05Z"},
    ]))
    raise SystemExit(0)
if args and args[0] == "copyto":
    print("Transferred: 3 B / 3 B, 100%", file=sys.stderr)
    raise SystemExit(0)
print("unexpected", args, file=sys.stderr)
raise SystemExit(2)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_rclone_version_remotes_and_listing(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    assert asyncio.run(runner.version()) == "rclone v1.99.0-test"
    assert asyncio.run(runner.list_remotes()) == ["archive", "drime"]
    entries = asyncio.run(
        runner.list_entries(Location.remote_path("drime", "Documents"))
    )
    assert [entry.name for entry in entries] == ["Folder", "a.txt"]
    assert entries[1].size == 3


def test_rclone_copy(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    seen = []
    plan = TransferPlan(
        Location.local(tmp_path / "a.txt"),
        Location.remote_path("drime", "a.txt"),
        False,
    )
    asyncio.run(runner.copy(plan, status_callback=seen.append))
    assert any("Transferred:" in line for line in seen)
