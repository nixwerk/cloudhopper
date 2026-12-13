import asyncio
import hashlib
from types import SimpleNamespace

from cloudhopper.errors import HashingError
from cloudhopper.jobs.models import (
    BackupProfile,
    ComparisonSpec,
    DrimeDestination,
    DrimeEndpoint,
    FilterSpec,
    JobProfile,
    LocalEndpoint,
    LocalSource,
    OperationSpec,
)
from cloudhopper.planner import BackupPlanner, PlannedAction
from cloudhopper.providers.drime import (
    RemoteFileRef,
    RemoteIntegrityVerification,
    RemoteInventory,
)
from cloudhopper.scanner import ScanWarning, SourceScan


class FakeDrime:
    def __init__(self, inventory=None, *, existing_paths=None, integrity=None):
        self.inventory = inventory or RemoteInventory((), ())
        self.existing_paths = set(existing_paths or {"backup", "backup/dest"})
        self.integrity = integrity or {}
        self.resolve_calls = []
        self.inventory_calls = []
        self.verification_calls = []

    async def resolve_folder(self, workspace_id, path):
        assert workspace_id == 123
        self.resolve_calls.append(path)
        if not path:
            return SimpleNamespace(id=None, path="")
        if path not in self.existing_paths:
            return None
        return SimpleNamespace(id=77, path=path)

    async def list_inventory_recursive(self, workspace_id, folder_id):
        self.inventory_calls.append((workspace_id, folder_id))
        return self.inventory

    async def verify_integrity(self, entry_id, expected_sha256):
        self.verification_calls.append((entry_id, expected_sha256))
        return self.integrity.get(
            entry_id,
            RemoteIntegrityVerification(
                entry_id, expected_sha256, None, "unverified", "no test result"
            ),
        )


def _profile(root, *, excludes=(), verify=True, destination="backup/dest"):
    return BackupProfile(
        schema_version=1,
        profile_id="profile-1",
        name="nightly",
        source=LocalSource(root),
        destination=DrimeDestination("env:DRIME_TOKEN", 123, "workspace", destination),
        filters=FilterSpec(excludes),
        comparison=ComparisonSpec(verify_after_upload=verify),
    )


def _remote(path, size, digest=None, entry_id=1):
    return RemoteFileRef(entry_id, path, size, digest, None)


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _plan(profile, drime, **kwargs):
    return asyncio.run(BackupPlanner(drime, **kwargs).plan(profile))


def test_job_planning_uses_selected_direction_for_drime_destination(tmp_path):
    (tmp_path / "report.txt").write_text("new report")
    profile = JobProfile(
        schema_version=2,
        profile_id="job-1",
        name="nightly",
        left=DrimeEndpoint("account-1", 123, "workspace", "backup/dest"),
        right=LocalEndpoint(tmp_path),
        operation=OperationSpec(direction="right-to-left"),
    )

    plan = _plan(profile, FakeDrime())

    assert plan.account_id == "account-1"
    assert plan.profile.source.path == tmp_path
    assert plan.profile.destination.workspace_id == 123
    assert plan.profile.destination.path == "backup/dest"
    assert plan.profile.rclone.provision == "ephemeral"
    assert [file.relative_path for file in plan.upload_files] == ["report.txt"]


def test_sync_job_plans_only_nonexcluded_remote_only_deletion_candidates(tmp_path):
    content = b"present"
    (tmp_path / "present.txt").write_bytes(content)
    inventory = RemoteInventory(
        files=(
            _remote("present.txt", len(content), _sha256(content), 1),
            _remote("remote-only.txt", 4, _sha256(b"gone"), 2),
            _remote(".git/config", 6, _sha256(b"config"), 3),
        ),
        folders=(".git",),
    )
    profile = JobProfile(
        schema_version=2,
        profile_id="job-1",
        name="sync",
        left=LocalEndpoint(tmp_path),
        right=DrimeEndpoint("account-1", 123, "workspace", "backup/dest"),
        operation=OperationSpec(mode="sync"),
        filters=FilterSpec(("/.git/",)),
    )

    drime = FakeDrime(
        inventory,
        integrity={
            1: RemoteIntegrityVerification(
                1, _sha256(content), _sha256(content), "verified"
            )
        },
    )
    plan = _plan(profile, drime)

    assert plan.sync
    assert plan.can_run
    assert plan.upload_files == ()
    assert [candidate.relative_path for candidate in plan.deletion_candidates] == [
        "remote-only.txt"
    ]
    assert plan.deletion_candidates[0].remote_entry_id == 2


def test_missing_destination_plans_uploads_and_only_missing_folder_segments(tmp_path):
    (tmp_path / "report.txt").write_bytes(b"new report")
    drime = FakeDrime(existing_paths={"backup"})

    plan = _plan(_profile(tmp_path), drime)

    assert plan.destination_create_segments == ("backup/dest",)
    assert [file.action for file in plan.files] == [PlannedAction.UPLOAD]
    assert plan.files[0].local_sha256 == _sha256(b"new report")
    assert drime.inventory_calls == []
    assert plan.can_run


def test_same_size_comparison_ignores_metadata_hashes(tmp_path):
    (tmp_path / "equal.bin").write_bytes(b"same")
    (tmp_path / "changed.bin").write_bytes(b"new!")
    inventory = RemoteInventory(
        files=(
            _remote("equal.bin", 4, _sha256(b"wrong"), 10),
            _remote("changed.bin", 4, _sha256(b"new!"), 11),
        ),
        folders=(),
    )
    drime = FakeDrime(
        inventory,
        integrity={
            10: RemoteIntegrityVerification(
                10, _sha256(b"same"), _sha256(b"same"), "verified"
            ),
            11: RemoteIntegrityVerification(
                11, _sha256(b"new!"), _sha256(b"old!"), "mismatch"
            ),
        },
    )

    plan = _plan(_profile(tmp_path), drime)

    by_path = {file.relative_path: file for file in plan.files}
    assert by_path["equal.bin"].action is PlannedAction.SKIP
    assert by_path["changed.bin"].action is PlannedAction.UPLOAD
    assert by_path["equal.bin"].reason == "server-verified SHA-256 match"
    assert by_path["changed.bin"].reason == "server-verified SHA-256 mismatch"
    assert by_path["equal.bin"].local_sha256 == _sha256(b"same")
    assert by_path["equal.bin"].remote_sha256 == _sha256(b"same")
    assert by_path["changed.bin"].remote_sha256 == _sha256(b"old!")
    assert set(drime.verification_calls) == {
        (10, _sha256(b"same")),
        (11, _sha256(b"new!")),
    }
    assert plan.can_run


def test_unverified_remote_equality_is_a_blocking_conflict(tmp_path):
    content = b"same size"
    (tmp_path / "data.bin").write_bytes(content)
    drime = FakeDrime(
        RemoteInventory(
            files=(_remote("data.bin", len(content), _sha256(content), 42),),
            folders=(),
        ),
        integrity={
            42: RemoteIntegrityVerification(
                42, _sha256(content), None, "unverified", "server hash unavailable"
            )
        },
    )

    plan = _plan(_profile(tmp_path), drime)

    planned = plan.files[0]
    assert planned.action is PlannedAction.CONFLICT
    assert planned.reason == (
        "remote equality could not be verified: server hash unavailable"
    )
    assert planned.local_sha256 == _sha256(content)
    assert planned.remote_sha256 is None
    assert drime.verification_calls == [(42, _sha256(content))]
    assert not plan.can_run


def test_size_mismatch_uploads_without_provider_comparison(tmp_path):
    (tmp_path / "data.bin").write_bytes(b"replacement")
    drime = FakeDrime(
        RemoteInventory(files=(_remote("data.bin", 1, _sha256(b"x"), 8),), folders=())
    )

    plan = _plan(_profile(tmp_path), drime)

    assert plan.files[0].action is PlannedAction.UPLOAD
    assert plan.files[0].reason == "size mismatch"
    assert plan.files[0].local_sha256 == _sha256(b"replacement")
    assert drime.verification_calls == []


def test_empty_remote_directory_and_remote_file_conflicts_are_blocking(tmp_path):
    (tmp_path / "asdir").mkdir()
    (tmp_path / "asdir" / "child.txt").write_text("local child")
    (tmp_path / "asfile").write_text("local file")
    inventory = RemoteInventory(
        files=(_remote("asdir", 4, None, 9),),
        folders=("asfile",),
    )
    drime = FakeDrime(inventory)

    plan = _plan(_profile(tmp_path), drime)

    actions = {file.relative_path: file.action for file in plan.files}
    assert actions == {
        "asdir/child.txt": PlannedAction.CONFLICT,
        "asfile": PlannedAction.CONFLICT,
    }
    assert any(conflict.relative_path == "asdir" for conflict in plan.conflicts)
    assert not plan.can_run


def test_excluded_files_are_counted_but_not_planned(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_bytes(b"12345")
    (tmp_path / "notes.txt").write_bytes(b"12")
    drime = FakeDrime()

    plan = _plan(_profile(tmp_path, excludes=("/.git/",)), drime)

    assert [file.relative_path for file in plan.files] == ["notes.txt"]
    assert plan.excluded_files == 1
    assert plan.excluded_bytes == 5
    assert plan.included_files == 1
    assert plan.included_bytes == 2


def test_incomplete_scan_is_an_explicit_run_blocking_issue(tmp_path):
    scan = SourceScan(
        root=tmp_path,
        entries=(),
        warnings=(ScanWarning("restricted", "permission denied", "unreadable", True),),
    )

    class PartialScanner:
        def scan(self, source):
            return scan

    drime = FakeDrime()
    planner = BackupPlanner(drime, scanner_factory=lambda matcher: PartialScanner())

    plan = asyncio.run(planner.plan(_profile(tmp_path)))

    assert plan.scan_warnings == ("restricted: permission denied",)
    assert plan.issues[0].blocks_run
    assert not plan.can_run


def test_incomplete_sync_scan_suppresses_remote_deletion_candidates(tmp_path):
    scan = SourceScan(
        root=tmp_path,
        entries=(),
        warnings=(ScanWarning("restricted", "permission denied", "unreadable", True),),
    )

    class PartialScanner:
        def scan(self, source):
            return scan

    inventory = RemoteInventory(
        files=(_remote("remote-only.txt", 4, _sha256(b"gone"), 7),),
        folders=(),
    )
    profile = JobProfile(
        schema_version=2,
        profile_id="job-1",
        name="sync",
        left=LocalEndpoint(tmp_path),
        right=DrimeEndpoint("account-1", 123, "workspace", "backup/dest"),
        operation=OperationSpec(mode="sync"),
    )
    planner = BackupPlanner(
        FakeDrime(inventory), scanner_factory=lambda matcher: PartialScanner()
    )

    plan = asyncio.run(planner.plan(profile))

    assert not plan.can_run
    assert plan.deletion_candidates == ()


def test_hash_failure_becomes_a_blocking_path_issue(tmp_path):
    (tmp_path / "unreadable.txt").write_text("content")

    def fail_hash(path):
        raise HashingError("read failed")

    plan = _plan(_profile(tmp_path), FakeDrime(), hasher=fail_hash)

    assert plan.files[0].action is PlannedAction.CONFLICT
    assert plan.files[0].reason == "local file hash unavailable"
    assert plan.issues[0].relative_path == "unreadable.txt"
    assert "read failed" in plan.issues[0].message
    assert not plan.can_run


def test_file_order_is_deterministic_and_remote_only_paths_are_ignored(tmp_path):
    (tmp_path / "z.txt").write_text("z")
    (tmp_path / "a.txt").write_text("a")
    drime = FakeDrime(
        RemoteInventory(files=(_remote("remote-only.txt", 4, None, 77),), folders=())
    )

    plan = _plan(_profile(tmp_path), drime)

    assert [file.relative_path for file in plan.files] == ["a.txt", "z.txt"]
    assert len(plan.upload_files) == 2
    assert plan.source_files == 2
    assert plan.source_bytes == 2
    assert plan.can_run
