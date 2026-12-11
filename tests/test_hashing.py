import hashlib
import os

import pytest

from cloudhopper import hashing
from cloudhopper.errors import HashingError
from cloudhopper.hashing import hash_file


def test_hash_file_returns_sha256_and_source_snapshot(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"hello world")

    result = hash_file(path)

    assert result.sha256 == hashlib.sha256(b"hello world").hexdigest()
    assert result.size == 11
    assert result.mtime_ns == path.stat().st_mtime_ns
    assert result.ctime_ns == path.stat().st_ctime_ns
    assert result.device == path.stat().st_dev
    assert result.inode == path.stat().st_ino


def test_empty_file_uses_the_standard_empty_sha256(tmp_path):
    path = tmp_path / "empty"
    path.touch()

    result = hash_file(path)

    assert result.sha256 == (
        "e3b0c44298fc1c149afbf4c8996fb924" "27ae41e4649b934ca495991b7852b855"
    )
    assert result.size == 0


def test_large_file_is_read_in_bounded_chunks(tmp_path, monkeypatch):
    path = tmp_path / "large.bin"
    block = bytes(range(256))
    expected = hashlib.sha256()
    with path.open("wb") as output:
        for _ in range(16_384):
            output.write(block)
            expected.update(block)

    real_fdopen = os.fdopen
    read_sizes = []

    class ReadProbe:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            self.stream.close()

        def fileno(self):
            return self.stream.fileno()

        def read(self, size):
            read_sizes.append(size)
            return self.stream.read(size)

    monkeypatch.setattr(
        hashing.os,
        "fdopen",
        lambda descriptor, mode: ReadProbe(real_fdopen(descriptor, mode)),
    )
    result = hash_file(path, chunk_size=4096)

    assert result.sha256 == expected.hexdigest()
    assert result.size == 4 * 1024 * 1024
    assert read_sizes
    assert max(read_sizes) == 4096


def test_file_mutation_during_hash_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "changing.bin"
    path.write_bytes(b"original content")
    real_fstat = os.fstat
    calls = 0

    def mutate_after_first_stat(descriptor):
        nonlocal calls
        metadata = real_fstat(descriptor)
        calls += 1
        if calls == 1:
            path.write_bytes(b"changed content!")
        return metadata

    monkeypatch.setattr(hashing.os, "fstat", mutate_after_first_stat)

    with pytest.raises(HashingError, match="changed while hashing"):
        hash_file(path, chunk_size=2)


def test_non_regular_files_and_symlinks_are_rejected(tmp_path):
    with pytest.raises(HashingError, match="regular file"):
        hash_file(tmp_path)

    target = tmp_path / "target"
    target.write_bytes(b"data")
    link = tmp_path / "link"
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError):
        pytest.skip("symbolic links are not available")

    with pytest.raises(HashingError, match="link"):
        hash_file(link)


def test_invalid_chunk_size_is_rejected(tmp_path):
    path = tmp_path / "data"
    path.write_bytes(b"data")

    with pytest.raises(ValueError, match="positive integer"):
        hash_file(path, chunk_size=0)

    with pytest.raises(ValueError, match="positive integer"):
        hash_file(path, chunk_size=True)


def test_open_failure_includes_the_source_path(tmp_path):
    missing = tmp_path / "missing.bin"

    with pytest.raises(HashingError, match=str(missing)):
        hash_file(missing)
