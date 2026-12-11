import asyncio

from cloudhopper.backends.local import LocalBackend
from cloudhopper.models import Location


def test_local_listing_directories_first(tmp_path):
    (tmp_path / "z.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "Folder").mkdir()
    entries = asyncio.run(LocalBackend().list_entries(Location.local(tmp_path)))
    assert [entry.name for entry in entries] == ["Folder", "z.txt"]
    assert entries[0].is_dir
    assert entries[1].size == 5
