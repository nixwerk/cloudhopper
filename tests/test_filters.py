from cloudhopper.filters import ExclusionMatcher


def test_root_anchored_exact_file_excludes_only_source_root_path():
    matcher = ExclusionMatcher(("/secret.txt",))

    assert matcher.is_excluded("secret.txt")
    assert not matcher.is_excluded("nested/secret.txt")


def test_directory_rule_excludes_its_subtree_and_reports_matching_pattern():
    matcher = ExclusionMatcher(("/.git/",))

    assert matcher.is_excluded(".git", is_dir=True)
    assert matcher.is_excluded(".git/config")
    assert matcher.matching_pattern(".git/config") == "/.git/"
    assert not matcher.is_excluded("nested/.git/config")


def test_globs_recursive_patterns_negation_and_later_rule_order():
    matcher = ExclusionMatcher(("*.tmp", "!keep.tmp", "**/cache/**", "*.tmp"))

    assert matcher.is_excluded("nested/file.tmp")
    assert matcher.is_excluded("nested/cache/object.bin")
    assert matcher.is_excluded("keep.tmp")
    assert matcher.matching_pattern("keep.tmp") == "*.tmp"
    assert not ExclusionMatcher(("*.tmp", "!keep.tmp")).is_excluded("keep.tmp")


def test_directory_only_pattern_does_not_match_same_named_file():
    matcher = ExclusionMatcher(("build/",))

    assert matcher.is_excluded("build", is_dir=True)
    assert matcher.is_excluded("build/cache.bin")
    assert not matcher.is_excluded("build", is_dir=False)


def test_dotfiles_are_not_implicitly_excluded():
    matcher = ExclusionMatcher()

    assert not matcher.is_excluded(".env.example")
    assert not matcher.is_excluded(".config/settings")
