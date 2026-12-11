import os
from pathlib import Path

import pytest

from cloudhopper.errors import SourceScanError
from cloudhopper.filters import ExclusionMatcher
from cloudhopper.scanner import BackupScanner


def test_scanner_includes_dotfiles_and_preserves_relative_paths(tmp_path):
    root = tmp_path / "source"
    (root / ".config").mkdir(parents=True)
    (root / ".env.example").write_text("env", encoding="utf-8")
    (root / ".gitignore").write_text("node_modules", encoding="utf-8")
    (root / ".config" / "settings").write_text("cfg", encoding="utf-8")

    scan = BackupScanner(ExclusionMatcher()).scan(root)

    assert {entry.relative_path for entry in scan.files} == {
        ".env.example",
        ".gitignore",
        ".config/settings",
    }
    assert all(not entry.excluded for entry in scan.files)
    assert scan.complete


def test_scan_counts_excluded_files_and_bytes_without_hiding_entries(tmp_path):
    root = tmp_path / "source"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_bytes(b"12345")
    (root / "build").mkdir()
    (root / "build" / "object.tmp").write_bytes(b"123")
    (root / "keep.tmp").write_bytes(b"1234567")
    (root / "notes.txt").write_bytes(b"12")
    matcher = ExclusionMatcher(("/.git/", "*.tmp", "!keep.tmp"))

    scan = BackupScanner(matcher).scan(root)

    assert {entry.relative_path for entry in scan.excluded_files} == {
        ".git/config",
        "build/object.tmp",
    }
    assert {entry.relative_path for entry in scan.included_files} == {
        "keep.tmp",
        "notes.txt",
    }
    assert scan.excluded_bytes == 8
    assert scan.included_bytes == 9
    assert any(
        entry.relative_path == ".git" and entry.excluded for entry in scan.entries
    )


def test_scanner_skips_symlinks_without_following_them(tmp_path):
    root = tmp_path / "source"
    target = root / "target"
    target.mkdir(parents=True)
    (target / "data.txt").write_text("payload", encoding="utf-8")
    try:
        (root / "linked-file").symlink_to(target / "data.txt")
        (root / "linked-directory").symlink_to(target, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("symbolic links are not available")

    scan = BackupScanner(ExclusionMatcher()).scan(root)

    assert {entry.relative_path for entry in scan.files} == {"target/data.txt"}
    assert scan.symlink_count == 2
    assert scan.complete
    assert all(warning.kind == "symlink" for warning in scan.warnings)


def test_unreadable_subtree_is_reported_as_incomplete(tmp_path, monkeypatch):
    root = tmp_path / "source"
    unreadable = root / "private"
    unreadable.mkdir(parents=True)
    (unreadable / "hidden.txt").write_text("secret", encoding="utf-8")
    real_scandir = os.scandir

    def scandir(path):
        if Path(path) == unreadable:
            raise PermissionError("access denied")
        return real_scandir(path)

    monkeypatch.setattr("cloudhopper.scanner.os.scandir", scandir)
    scan = BackupScanner(ExclusionMatcher()).scan(root)

    assert not scan.complete
    assert scan.warnings[0].relative_path == "private"
    assert scan.warnings[0].kind == "unreadable"
    assert not scan.files


def test_missing_or_non_directory_source_root_is_rejected(tmp_path):
    scanner = BackupScanner(ExclusionMatcher())

    with pytest.raises(SourceScanError, match="unavailable"):
        scanner.scan(tmp_path / "missing")

    file_path = tmp_path / "file"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(SourceScanError, match="not a directory"):
        scanner.scan(file_path)


def test_symlink_source_root_is_rejected(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("symbolic links are not available")

    with pytest.raises(SourceScanError, match="symbolic link"):
        BackupScanner(ExclusionMatcher()).scan(link)


def test_follow_symlinks_profile_option_is_rejected(tmp_path):
    from cloudhopper.jobs.models import LocalSource

    root = tmp_path / "source"
    root.mkdir()

    with pytest.raises(SourceScanError, match="following symbolic links"):
        BackupScanner(ExclusionMatcher()).scan(LocalSource(root, follow_symlinks=True))
