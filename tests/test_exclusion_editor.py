from cloudhopper.tui.exclusions import BackupExclusionEditor


def _row(editor, relative_path):
    return next(row for row in editor.rows if row.entry.relative_path == relative_path)


def test_excluded_entries_remain_visible_with_direct_and_inherited_markers(tmp_path):
    root = tmp_path / "source"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "config").write_bytes(b"abc")
    (root / "build").mkdir()
    (root / "build" / "cache.bin").write_bytes(b"12345")

    editor = BackupExclusionEditor(root, ("/.git/", "/build/"))

    assert _row(editor, ".git").marker == "[x]"
    assert _row(editor, ".git/config").marker == "[~]"
    assert _row(editor, "build/cache.bin").marker == "[~]"
    assert editor.summary.excluded_files == 2
    assert editor.summary.excluded_bytes == 8
    assert editor.summary.included_files == 0


def test_exact_toggle_is_reversible_and_updates_preview_totals(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "README.md").write_bytes(b"hello")
    editor = BackupExclusionEditor(root)

    assert editor.toggle_exact("README.md")
    assert editor.rules == ["/README.md"]
    assert _row(editor, "README.md").marker == "[x]"
    assert editor.summary.included_files == 0
    assert editor.summary.excluded_files == 1
    assert editor.summary.excluded_bytes == 5

    assert editor.toggle_exact("README.md")
    assert editor.rules == []
    assert _row(editor, "README.md").marker == "[ ]"
    assert editor.summary.included_files == 1
    assert editor.summary.included_bytes == 5


def test_exact_directory_toggle_excludes_and_restores_its_subtree(tmp_path):
    root = tmp_path / "source"
    nested = root / "node_modules"
    nested.mkdir(parents=True)
    (nested / "package.json").write_bytes(b"abc")
    editor = BackupExclusionEditor(root)

    assert editor.toggle_exact("node_modules")
    assert editor.rules == ["/node_modules/"]
    assert _row(editor, "node_modules").marker == "[x]"
    assert _row(editor, "node_modules/package.json").marker == "[~]"
    assert editor.summary.excluded_files == 1
    assert editor.summary.excluded_bytes == 3

    assert editor.toggle_exact("node_modules")
    assert not editor.rules
    assert editor.summary.included_files == 1


def test_exact_toggle_adds_reversible_negation_for_broad_file_rule(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "keep.log").write_bytes(b"log")
    editor = BackupExclusionEditor(root, ("*.log",))

    assert _row(editor, "keep.log").marker == "[~]"
    assert editor.toggle_exact("keep.log")
    assert editor.rules == ["*.log", "!/keep.log"]
    assert _row(editor, "keep.log").marker == "[ ]"

    assert editor.toggle_exact("keep.log")
    assert editor.rules == ["*.log"]
    assert _row(editor, "keep.log").marker == "[~]"


def test_exact_toggle_refuses_reinclude_beneath_excluded_directory(tmp_path):
    root = tmp_path / "source"
    nested = root / "node_modules"
    nested.mkdir(parents=True)
    (nested / "package.json").write_text("{}", encoding="utf-8")
    editor = BackupExclusionEditor(root, ("/node_modules/",))

    assert not editor.toggle_exact("node_modules/package.json")
    assert editor.rules == ["/node_modules/"]
    assert "remove that rule" in editor.status


def test_rule_manager_impact_and_removal_reclassify_rows(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "one.tmp").write_bytes(b"123")
    (root / "two.tmp").write_bytes(b"12")
    editor = BackupExclusionEditor(root, ("*.tmp",))

    impact = editor.rule_impacts[0]
    assert impact.newly_included_files == 2
    assert impact.newly_included_bytes == 5

    assert editor.remove_rule(0)
    assert not editor.rules
    assert all(row.marker == "[ ]" for row in editor.rows)
    assert editor.summary.included_bytes == 5


def test_advanced_rules_extensions_basenames_and_negations(tmp_path):
    root = tmp_path / "source"
    (root / "a").mkdir(parents=True)
    (root / "a" / "debug.log").write_bytes(b"x")
    editor = BackupExclusionEditor(root)

    editor.cursor = next(
        index
        for index, row in enumerate(editor.rows)
        if row.entry.relative_path == "a/debug.log"
    )
    assert editor.add_selected_extension()
    assert editor.rules == ["*.log"]
    assert editor.add_selected_basename()
    assert editor.rules[-1] == "debug.log"
    assert editor.add_negation("/a/debug.log")
    assert editor.rules[-1] == "!/a/debug.log"
    assert editor.add_rule("/a/other.log")
    assert editor.remove_selected_rule()
    assert editor.rules[-1] == "!/a/debug.log"
