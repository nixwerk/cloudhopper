from cloudhopper.models import Location, parse_location


def test_parse_known_remote():
    loc = parse_location("drime:Documents", {"drime"})
    assert loc == Location.remote_path("drime", "Documents")


def test_unknown_colon_is_local():
    loc = parse_location("notes:2026", {"drime"})
    assert loc.kind == "local"


def test_windows_drive_is_not_remote(monkeypatch):
    loc = parse_location(r"C:\\Users\\me", {"C"})
    assert loc.kind == "local"


def test_explicit_remote_without_discovery():
    loc = parse_location("rclone:archive:Backups/PC", set())
    assert loc.remote == "archive"
    assert loc.path == "Backups/PC"


def test_remote_parent_and_child():
    loc = Location.remote_path("x", "a/b")
    assert loc.child("c.txt").display == "x:a/b/c.txt"
    assert loc.parent().display == "x:a"
