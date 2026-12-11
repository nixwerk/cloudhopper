"""One syncengine-backed matcher for backup exclusions."""

from __future__ import annotations

from syncengine.ignore import IgnoreFileManager


class ExclusionMatcher:
    def __init__(self, patterns: tuple[str, ...] | list[str] = ()) -> None:
        self.patterns = tuple(patterns)
        self._manager = IgnoreFileManager()
        baseline_rules = tuple(self._manager.get_effective_rules())
        self._manager.load_cli_patterns(list(self.patterns))
        self._rules = self._manager.get_effective_rules()
        self._rule_patterns = tuple(rule.pattern for rule in baseline_rules) + tuple(
            pattern.strip()
            for pattern in self.patterns
            if pattern.strip() and not pattern.strip().startswith("#")
        )

    def is_excluded(self, relative_path: str, *, is_dir: bool = False) -> bool:
        return self._manager.is_ignored(relative_path, is_dir=is_dir)

    def matching_pattern(
        self, relative_path: str, *, is_dir: bool = False
    ) -> str | None:
        if not self.is_excluded(relative_path, is_dir=is_dir):
            return None

        path = relative_path.replace("\\", "/").strip("/")
        parts = path.split("/")
        for parent_depth in range(1, len(parts)):
            parent = "/".join(parts[:parent_depth])
            ignored, pattern = self._rules_for_path(parent, is_dir=True)
            if ignored:
                return pattern
        _, pattern = self._rules_for_path(path, is_dir=is_dir)
        return pattern

    def _rules_for_path(self, path: str, *, is_dir: bool) -> tuple[bool, str | None]:
        ignored = False
        matching_pattern = None
        for rule, pattern in zip(self._rules, self._rule_patterns, strict=True):
            if rule.matches(path, is_dir=is_dir):
                ignored = not rule.negated
                matching_pattern = pattern if ignored else None
        return ignored, matching_pattern
