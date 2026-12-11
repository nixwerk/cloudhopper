"""Deterministic local source scanning for backup plans."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cloudhopper.errors import SourceScanError
from cloudhopper.filters import ExclusionMatcher
from cloudhopper.jobs.models import LocalSource


@dataclass(frozen=True)
class ScannedEntry:
    relative_path: str
    path: Path
    is_dir: bool
    size: int
    mtime_ns: int
    ctime_ns: int
    device: int | None
    inode: int | None
    excluded: bool
    matching_pattern: str | None
    is_symlink: bool = False

    @property
    def is_file(self) -> bool:
        return not self.is_dir and not self.is_symlink


@dataclass(frozen=True)
class ScanWarning:
    relative_path: str
    message: str
    kind: Literal["symlink", "unreadable"]
    incomplete: bool


@dataclass(frozen=True)
class SourceScan:
    root: Path
    entries: tuple[ScannedEntry, ...]
    warnings: tuple[ScanWarning, ...]

    @property
    def files(self) -> tuple[ScannedEntry, ...]:
        return tuple(entry for entry in self.entries if entry.is_file)

    @property
    def included_files(self) -> tuple[ScannedEntry, ...]:
        return tuple(entry for entry in self.files if not entry.excluded)

    @property
    def excluded_files(self) -> tuple[ScannedEntry, ...]:
        return tuple(entry for entry in self.files if entry.excluded)

    @property
    def included_bytes(self) -> int:
        return sum(entry.size for entry in self.included_files)

    @property
    def excluded_bytes(self) -> int:
        return sum(entry.size for entry in self.excluded_files)

    @property
    def symlink_count(self) -> int:
        return sum(warning.kind == "symlink" for warning in self.warnings)

    @property
    def complete(self) -> bool:
        return not any(warning.incomplete for warning in self.warnings)


class BackupScanner:
    def __init__(self, matcher: ExclusionMatcher) -> None:
        self.matcher = matcher

    def scan(self, source: LocalSource | Path) -> SourceScan:
        if isinstance(source, LocalSource):
            if source.follow_symlinks:
                raise SourceScanError("following symbolic links is not supported")
            root = source.path
        else:
            root = Path(source)
        if not root.is_absolute():
            raise SourceScanError("backup source root must be absolute")
        try:
            root_stat = root.lstat()
        except OSError as exc:
            raise SourceScanError("backup source root is unavailable") from exc
        if stat.S_ISLNK(root_stat.st_mode):
            raise SourceScanError("backup source root cannot be a symbolic link")
        if not stat.S_ISDIR(root_stat.st_mode):
            raise SourceScanError("backup source root is not a directory")

        entries: list[ScannedEntry] = []
        warnings: list[ScanWarning] = []
        self._scan_directory(root, "", entries, warnings)
        entries.sort(
            key=lambda entry: (entry.relative_path.casefold(), entry.relative_path)
        )
        warnings.sort(
            key=lambda warning: (
                warning.relative_path.casefold(),
                warning.relative_path,
            )
        )
        return SourceScan(root, tuple(entries), tuple(warnings))

    def _scan_directory(
        self,
        directory: Path,
        parent_relative: str,
        entries: list[ScannedEntry],
        warnings: list[ScanWarning],
    ) -> None:
        try:
            with os.scandir(directory) as iterator:
                children = sorted(
                    iterator, key=lambda entry: (entry.name.casefold(), entry.name)
                )
        except OSError as exc:
            warnings.append(
                ScanWarning(
                    parent_relative,
                    f"Cannot read directory: {exc.strerror or 'access denied'}",
                    "unreadable",
                    True,
                )
            )
            return

        for child in children:
            relative_path = (
                f"{parent_relative}/{child.name}" if parent_relative else child.name
            )
            path = Path(child.path)
            try:
                if child.is_symlink():
                    link_stat = child.stat(follow_symlinks=False)
                    entries.append(
                        ScannedEntry(
                            relative_path=relative_path,
                            path=path,
                            is_dir=False,
                            size=0,
                            mtime_ns=link_stat.st_mtime_ns,
                            device=getattr(link_stat, "st_dev", None),
                            ctime_ns=link_stat.st_ctime_ns,
                            inode=getattr(link_stat, "st_ino", None),
                            excluded=self.matcher.is_excluded(relative_path),
                            matching_pattern=self.matcher.matching_pattern(
                                relative_path
                            ),
                            is_symlink=True,
                        )
                    )
                    warnings.append(
                        ScanWarning(
                            relative_path,
                            "Symbolic link skipped",
                            "symlink",
                            False,
                        )
                    )
                    continue

                if child.is_dir(follow_symlinks=False):
                    metadata = child.stat(follow_symlinks=False)
                    entries.append(
                        self._entry(relative_path, path, metadata, is_dir=True)
                    )
                    self._scan_directory(path, relative_path, entries, warnings)
                elif child.is_file(follow_symlinks=False):
                    metadata = child.stat(follow_symlinks=False)
                    entries.append(
                        self._entry(relative_path, path, metadata, is_dir=False)
                    )
            except OSError as exc:
                warnings.append(
                    ScanWarning(
                        relative_path,
                        f"Cannot inspect entry: {exc.strerror or 'access denied'}",
                        "unreadable",
                        True,
                    )
                )

    def _entry(
        self, relative_path: str, path: Path, metadata: os.stat_result, *, is_dir: bool
    ) -> ScannedEntry:
        return ScannedEntry(
            relative_path=relative_path,
            path=path,
            is_dir=is_dir,
            size=metadata.st_size if not is_dir else 0,
            mtime_ns=metadata.st_mtime_ns,
            ctime_ns=metadata.st_ctime_ns,
            device=getattr(metadata, "st_dev", None),
            inode=getattr(metadata, "st_ino", None),
            excluded=self.matcher.is_excluded(relative_path, is_dir=is_dir),
            matching_pattern=self.matcher.matching_pattern(
                relative_path, is_dir=is_dir
            ),
        )
