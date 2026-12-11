import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from cloudhopper.backends.rclone import (
    RcloneCancelledError,
    RcloneError,
    RcloneRunner,
)
from cloudhopper.models import Location, TransferPlan


def _fake_rclone(tmp_path: Path) -> Path:
    script = tmp_path / "fake-rclone"
    script.write_text(
        r"""#!/usr/bin/env python3
import json
import os
import signal
import sys
import time
args = sys.argv[1:]
if args and args[0] == "env-check":
    good = (
        os.environ.get("CLOUDHOPPER_TEST_TOKEN") == "extra-secret"
        and os.environ.get("CLOUDHOPPER_TEST_INHERITED") == "inherited-value"
    )
    print("ok" if good else "bad")
    raise SystemExit(0)
if args and args[0] == "leak":
    secret = os.environ.get("CLOUDHOPPER_TOKEN", "")
    print("stdout " + secret)
    print("stderr " + secret, file=sys.stderr)
    raise SystemExit(0)
if args and args[0] in {"wait", "ignore-term"}:
    if args[0] == "wait":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    else:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(args[1], "w", encoding="utf-8") as marker:
        marker.write("ready")
    while True:
        time.sleep(0.05)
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
if args and args[0] == "copy":
    manifest = args[args.index("--files-from0") + 1]
    capture = os.environ["CLOUDHOPPER_TEST_CAPTURE"]
    with open(manifest, "rb") as source:
        data = source.read()
    with open(capture + ".bytes", "wb") as target:
        target.write(data)
    with open(capture + ".manifest", "w", encoding="utf-8") as target:
        target.write(manifest)
    with open(capture + ".argv", "w", encoding="utf-8") as target:
        json.dump(args, target)
    with open(capture + ".mode", "w", encoding="utf-8") as target:
        target.write(str(os.stat(manifest).st_mode & 0o777))
    mode = os.environ.get("CLOUDHOPPER_TEST_MODE", "success")
    if mode == "wait":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        with open(capture + ".ready", "w", encoding="utf-8") as target:
            target.write("ready")
        while True:
            time.sleep(0.05)
    if mode == "fail":
        print("fake copy failure", file=sys.stderr)
        raise SystemExit(2)
    print("Transferred: 3 B / 3 B, 100%", file=sys.stderr)
    raise SystemExit(0)
if args and args[0] == "copyto":
    secret = os.environ.get("CLOUDHOPPER_TOKEN", "")
    print(f"Transferred: 3 B / 3 B, 100% {secret}", file=sys.stderr)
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


def test_run_merges_environment_and_redacts_child_output(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUDHOPPER_TEST_INHERITED", "inherited-value")
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))

    merged = asyncio.run(
        runner.run(
            "env-check",
            extra_env={"CLOUDHOPPER_TEST_TOKEN": "extra-secret"},
        )
    )
    leaked = asyncio.run(
        runner.run("leak", extra_env={"CLOUDHOPPER_TOKEN": "extra-secret"})
    )

    assert merged.stdout.strip() == "ok"
    assert "extra-secret" not in leaked.stdout
    assert "extra-secret" not in leaked.stderr
    assert "[redacted]" in leaked.stdout
    assert "[redacted]" in leaked.stderr


async def _cancel_and_assert(runner, command, marker, grace_period):
    process_task = asyncio.create_task(runner.run(command, str(marker)))
    for _ in range(200):
        if marker.exists():
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("fake rclone process did not start")

    assert runner.active_process is not None
    assert await runner.cancel(grace_period=grace_period)
    with pytest.raises(RcloneCancelledError):
        await process_task
    assert runner.active_process is None


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX process signals")
def test_cancel_terminates_process_and_reports_cancellation(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    asyncio.run(
        _cancel_and_assert(runner, "wait", tmp_path / "ready", grace_period=1.0)
    )


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX process signals")
def test_cancel_escalates_to_kill_when_process_ignores_terminate(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    asyncio.run(
        _cancel_and_assert(
            runner,
            "ignore-term",
            tmp_path / "ready",
            grace_period=0.05,
        )
    )


async def _cancel_task_and_assert(runner, marker):
    process_task = asyncio.create_task(runner.run("wait", str(marker)))
    for _ in range(200):
        if marker.exists():
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("fake rclone process did not start")

    process_task.cancel()
    with pytest.raises(RcloneCancelledError):
        await process_task
    assert runner.active_process is None


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX process signals")
def test_cancelled_run_task_terminates_child_and_reports_cancellation(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    asyncio.run(_cancel_task_and_assert(runner, tmp_path / "ready"))


def test_copy_selected_tree_writes_private_nul_manifest_and_uses_copy_flags(tmp_path):
    source_root = tmp_path / "source"
    source_root.mkdir()
    capture = tmp_path / "captured"
    paths = ("folder/line\nbreak.txt", " leading-and-trailing ")
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))

    result = asyncio.run(
        runner.copy_selected_tree(
            source_root,
            "drime:backup",
            paths,
            extra_env={"CLOUDHOPPER_TEST_CAPTURE": str(capture)},
        )
    )

    assert result.returncode == 0
    assert Path(f"{capture}.bytes").read_bytes() == (
        b"folder/line\nbreak.txt\x00 leading-and-trailing \x00"
    )
    argv = json.loads(Path(f"{capture}.argv").read_text())
    assert argv[0] == "copy"
    assert "--files-from0" in argv
    assert "--ignore-times" in argv
    assert "--stats-one-line" in argv
    assert "sync" not in argv
    manifest = Path(Path(f"{capture}.manifest").read_text())
    assert not manifest.exists()
    if os.name == "posix":
        assert int(Path(f"{capture}.mode").read_text()) == 0o600


def test_copy_selected_tree_cleans_manifest_after_failure(tmp_path):
    source_root = tmp_path / "source"
    source_root.mkdir()
    capture = tmp_path / "failed"
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))

    with pytest.raises(RcloneError, match="fake copy failure"):
        asyncio.run(
            runner.copy_selected_tree(
                source_root,
                "drime:backup",
                ("file.txt",),
                extra_env={
                    "CLOUDHOPPER_TEST_CAPTURE": str(capture),
                    "CLOUDHOPPER_TEST_MODE": "fail",
                },
            )
        )

    manifest = Path(Path(f"{capture}.manifest").read_text())
    assert not manifest.exists()


async def _cancel_selected_tree(runner, source_root, capture):
    transfer = asyncio.create_task(
        runner.copy_selected_tree(
            source_root,
            "drime:backup",
            ("file.txt",),
            extra_env={
                "CLOUDHOPPER_TEST_CAPTURE": str(capture),
                "CLOUDHOPPER_TEST_MODE": "wait",
            },
        )
    )
    ready = Path(f"{capture}.ready")
    for _ in range(200):
        if ready.exists():
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("selected-tree rclone process did not start")

    manifest = Path(Path(f"{capture}.manifest").read_text())
    assert manifest.exists()
    assert await runner.cancel(grace_period=1.0)
    with pytest.raises(RcloneCancelledError):
        await transfer
    assert not manifest.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="requires POSIX process signals")
def test_copy_selected_tree_cleans_manifest_after_cancellation(tmp_path):
    source_root = tmp_path / "source"
    source_root.mkdir()
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    asyncio.run(_cancel_selected_tree(runner, source_root, tmp_path / "cancelled"))


def test_copy_selected_tree_empty_selection_does_not_spawn_rclone(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))

    result = asyncio.run(
        runner.copy_selected_tree(tmp_path, "drime:backup", (), extra_env={})
    )

    assert result.returncode == 0
    assert runner.active_process is None


def test_rclone_copy(tmp_path):
    runner = RcloneRunner(str(_fake_rclone(tmp_path)))
    seen = []
    plan = TransferPlan(
        Location.local(tmp_path / "a.txt"),
        Location.remote_path("drime", "a.txt"),
        False,
    )
    asyncio.run(
        runner.copy(
            plan,
            status_callback=seen.append,
            extra_env={"CLOUDHOPPER_TOKEN": "extra-secret"},
        )
    )

    assert any("Transferred:" in line for line in seen)
    assert all("extra-secret" not in line for line in seen)
