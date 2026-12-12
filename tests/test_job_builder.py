from pathlib import Path

from cloudhopper.jobs import JobStore
from cloudhopper.jobs.models import LocalEndpoint, RcloneEndpoint
from cloudhopper.tui.job_builder import JobBuilder, JobBuilderStage


def test_job_builder_builds_portable_v2_profile(tmp_path: Path):
    builder = JobBuilder(
        LocalEndpoint(tmp_path / "source"),
        RcloneEndpoint("archive", "backups/project"),
    )
    builder.name = "project-backup"
    builder.set_mode("sync")
    builder.set_direction("right-to-left")
    builder.exclude_rules.extend(("*.tmp", "/cache/"))
    builder.toggle_create_destination()
    builder.toggle_verification()
    builder.toggle_preserve_mtime()
    builder.set_tuning(transfers=4, checkers=8)
    builder.stage = JobBuilderStage.REVIEW

    profile = builder.build_profile()

    assert profile.schema_version == 2
    assert profile.operation.mode == "sync"
    assert profile.operation.direction == "right-to-left"
    assert profile.source_endpoint == profile.right
    assert profile.destination_endpoint == profile.left
    assert profile.operation.create_destination
    assert profile.filters.exclude == ("*.tmp", "/cache/")
    assert not profile.comparison.verify_after_transfer
    assert not profile.comparison.preserve_mtime
    assert profile.rclone.transfers == 4
    assert profile.rclone.checkers == 8


def test_job_builder_profile_round_trips_through_job_store(tmp_path: Path):
    builder = JobBuilder(
        LocalEndpoint(tmp_path / "source"),
        RcloneEndpoint("archive", "backups/project"),
    )
    builder.name = "project-backup"
    profile = builder.build_profile()
    store = JobStore(tmp_path / "jobs")

    path = store.save(profile)

    assert store.load(path) == profile
