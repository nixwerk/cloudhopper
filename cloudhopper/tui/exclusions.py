"""State and preview calculations for the backup exclusion editor."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from cloudhopper.filters import ExclusionMatcher
from cloudhopper.scanner import BackupScanner, ScannedEntry, SourceScan


@dataclass(frozen=True)
class ExclusionRow:
    entry: ScannedEntry
    marker: Literal["[ ]", "[x]", "[~]", "[L]"]
    matching_pattern: str | None


@dataclass(frozen=True)
class ExclusionSummary:
    included_files: int
    included_bytes: int
    excluded_files: int
    excluded_bytes: int
    symlinks: int
    unreadable_paths: int


@dataclass(frozen=True)
class ExclusionRuleImpact:
    index: int
    pattern: str
    newly_included_files: int
    newly_included_bytes: int
    newly_excluded_files: int
    newly_excluded_bytes: int


class BackupExclusionEditor:
    def __init__(self, root: Path, patterns: tuple[str, ...] = ()) -> None:
        self.root = Path(root)
        self.rules = list(patterns)
        scanner = BackupScanner(ExclusionMatcher(self.rules))
        self.scan: SourceScan = scanner.scan(self.root)
        self.matcher = ExclusionMatcher(self.rules)
        self.cursor = 0
        self.rule_cursor = 0
        self.mode: Literal["tree", "manager", "advanced"] = "tree"
        self.advanced_buffer = ""
        self.status = ""
        self._rows_cache: tuple[ExclusionRow, ...] | None = None
        self._summary_cache: ExclusionSummary | None = None
        self._rule_impacts_cache: tuple[ExclusionRuleImpact, ...] | None = None

    @property
    def rows(self) -> tuple[ExclusionRow, ...]:
        if self._rows_cache is not None:
            return self._rows_cache
        rows = []
        for entry in self.scan.entries:
            excluded = self.matcher.is_excluded(
                entry.relative_path, is_dir=entry.is_dir
            )
            matching_pattern = self.matcher.matching_pattern(
                entry.relative_path, is_dir=entry.is_dir
            )
            exact_pattern = self._exact_pattern(entry)
            if entry.is_symlink:
                marker: Literal["[ ]", "[x]", "[~]", "[L]"] = "[L]"
            elif not excluded:
                marker = "[ ]"
            elif matching_pattern == exact_pattern and exact_pattern in self.rules:
                marker = "[x]"
            else:
                marker = "[~]"
            rows.append(ExclusionRow(entry, marker, matching_pattern))
        self._rows_cache = tuple(rows)
        return self._rows_cache

    @property
    def selected_row(self) -> ExclusionRow | None:
        if not self.rows:
            return None
        self.cursor = max(0, min(self.cursor, len(self.rows) - 1))
        return self.rows[self.cursor]

    @property
    def summary(self) -> ExclusionSummary:
        if self._summary_cache is not None:
            return self._summary_cache
        included = [
            row.entry for row in self.rows if row.entry.is_file and row.marker == "[ ]"
        ]
        excluded = [
            row.entry
            for row in self.rows
            if row.entry.is_file and row.marker in {"[x]", "[~]"}
        ]
        self._summary_cache = ExclusionSummary(
            included_files=len(included),
            included_bytes=sum(entry.size for entry in included),
            excluded_files=len(excluded),
            excluded_bytes=sum(entry.size for entry in excluded),
            symlinks=self.scan.symlink_count,
            unreadable_paths=sum(warning.incomplete for warning in self.scan.warnings),
        )
        return self._summary_cache

    @property
    def rule_impacts(self) -> tuple[ExclusionRuleImpact, ...]:
        if self._rule_impacts_cache is not None:
            return self._rule_impacts_cache
        impacts = []
        for index, pattern in enumerate(self.rules):
            without_rule = ExclusionMatcher(
                tuple(self.rules[:index] + self.rules[index + 1 :])
            )
            newly_included: list[ScannedEntry] = []
            newly_excluded: list[ScannedEntry] = []
            for entry in self.scan.files:
                currently_excluded = self.matcher.is_excluded(entry.relative_path)
                excluded_without = without_rule.is_excluded(entry.relative_path)
                if currently_excluded and not excluded_without:
                    newly_included.append(entry)
                elif not currently_excluded and excluded_without:
                    newly_excluded.append(entry)
            impacts.append(
                ExclusionRuleImpact(
                    index=index,
                    pattern=pattern,
                    newly_included_files=len(newly_included),
                    newly_included_bytes=sum(entry.size for entry in newly_included),
                    newly_excluded_files=len(newly_excluded),
                    newly_excluded_bytes=sum(entry.size for entry in newly_excluded),
                )
            )
        self._rule_impacts_cache = tuple(impacts)
        return self._rule_impacts_cache

    def move_entry(self, delta: int) -> None:
        if self.rows:
            self.cursor = max(0, min(len(self.rows) - 1, self.cursor + delta))

    def move_rule(self, delta: int) -> None:
        if self.rules:
            self.rule_cursor = max(
                0, min(len(self.rules) - 1, self.rule_cursor + delta)
            )

    def toggle_exact(self, relative_path: str) -> bool:
        entry = next(
            (item for item in self.scan.entries if item.relative_path == relative_path),
            None,
        )
        if entry is None:
            self.status = f"Not present in source scan: {relative_path}"
            return False
        if entry.is_symlink:
            self.status = "Symbolic links are skipped and cannot be excluded"
            return False
        if any(character in relative_path for character in "\\*?[]"):
            self.status = (
                "Exact toggles do not support glob metacharacters in file names"
            )
            return False

        exact = self._exact_pattern(entry)
        include = f"!{exact}"
        existing = [
            index
            for index, rule in enumerate(self.rules)
            if rule.strip() in {exact, include}
        ]
        if existing:
            del self.rules[existing[-1]]
            self._refresh_matcher()
            self.status = f"Removed exact rule for {relative_path}"
            return True

        if self.matcher.is_excluded(relative_path, is_dir=entry.is_dir):
            candidate = ExclusionMatcher(tuple(self.rules + [include]))
            if candidate.is_excluded(relative_path, is_dir=entry.is_dir):
                parent_rule = self.matcher.matching_pattern(
                    relative_path, is_dir=entry.is_dir
                )
                self.status = (
                    f"Still excluded by {parent_rule}; remove that rule in the manager"
                )
                return False
            self.rules.append(include)
            self._refresh_matcher()
            self.status = f"Included exact path: {relative_path}"
            return True

        self.rules.append(exact)
        self._refresh_matcher()
        self.status = f"Excluded exact path: {relative_path}"
        return True

    def add_rule(self, pattern: str) -> bool:
        pattern = pattern.strip()
        if not pattern or pattern.startswith("#") or "\x00" in pattern:
            self.status = "Enter a non-empty exclusion pattern"
            return False
        if "\n" in pattern or "\r" in pattern:
            self.status = "A rule must fit on one line"
            return False
        self.rules.append(pattern)
        self._refresh_matcher()
        self.rule_cursor = len(self.rules) - 1
        self.status = f"Added rule: {pattern}"
        return True

    def add_negation(self, pattern: str) -> bool:
        pattern = pattern.strip()
        return self.add_rule(pattern if pattern.startswith("!") else f"!{pattern}")

    def add_selected_extension(self) -> bool:
        row = self.selected_row
        if row is None or not row.entry.is_file:
            self.status = "Select a regular file with an extension"
            return False
        extension = Path(row.entry.relative_path).suffix
        if not extension:
            self.status = "Selected file has no extension"
            return False
        return self.add_rule(f"*{extension}")

    def add_selected_basename(self) -> bool:
        row = self.selected_row
        if row is None or row.entry.is_symlink:
            self.status = "Select a regular file or directory"
            return False
        pattern = row.entry.path.name + ("/" if row.entry.is_dir else "")
        return self.add_rule(pattern)

    def remove_rule(self, index: int) -> bool:
        if index < 0 or index >= len(self.rules):
            return False
        removed = self.rules.pop(index)
        self._refresh_matcher()
        self.rule_cursor = min(self.rule_cursor, max(0, len(self.rules) - 1))
        self.status = f"Removed rule: {removed}"
        return True

    def remove_selected_rule(self) -> bool:
        return self.remove_rule(self.rule_cursor)

    def _refresh_matcher(self) -> None:
        self.matcher = ExclusionMatcher(self.rules)
        self._rows_cache = None
        self._summary_cache = None
        self._rule_impacts_cache = None

    @staticmethod
    def _exact_pattern(entry: ScannedEntry) -> str:
        suffix = "/" if entry.is_dir else ""
        return f"/{entry.relative_path}{suffix}"
