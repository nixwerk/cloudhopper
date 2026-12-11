"""Streaming SHA-256 hashing with source-stability checks."""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from cloudhopper.errors import HashingError

DEFAULT_CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class HashSnapshot:
    sha256: str
    size: int
    mtime_ns: int
    ctime_ns: int
    device: int | None
    inode: int | None


def hash_file(
    path: Path | str, *, chunk_size: int = DEFAULT_CHUNK_SIZE
) -> HashSnapshot:
    if (
        isinstance(chunk_size, bool)
        or not isinstance(chunk_size, int)
        or chunk_size < 1
    ):
        raise ValueError("chunk_size must be a positive integer")

    source = Path(path)
    try:
        source_stat = os.stat(source, follow_symlinks=False)
    except OSError as exc:
        raise HashingError(
            f"cannot inspect source for hashing: {source}: "
            f"{exc.strerror or 'I/O error'}"
        ) from exc
    if not stat.S_ISREG(source_stat.st_mode):
        raise HashingError(f"source is not a regular file: {source}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(source, flags)
    except OSError as exc:
        raise HashingError(
            f"cannot open source for hashing: {source}: {exc.strerror or 'I/O error'}"
        ) from exc

    try:
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise HashingError(f"source is not a regular file: {source}")

            digest = hashlib.sha256()
            size = 0
            while chunk := stream.read(chunk_size):
                digest.update(chunk)
                size += len(chunk)

            after = os.fstat(stream.fileno())
            try:
                current_path = os.stat(source, follow_symlinks=False)
            except OSError as exc:
                raise HashingError(f"source changed while hashing: {source}") from exc

            if (
                not stat.S_ISREG(after.st_mode)
                or _stat_signature(before) != _stat_signature(after)
                or _stat_signature(after) != _stat_signature(current_path)
                or size != after.st_size
            ):
                raise HashingError(f"source changed while hashing: {source}")

            return HashSnapshot(
                sha256=digest.hexdigest(),
                size=size,
                mtime_ns=after.st_mtime_ns,
                ctime_ns=after.st_ctime_ns,
                device=getattr(after, "st_dev", None),
                inode=getattr(after, "st_ino", None),
            )
    except HashingError:
        raise
    except OSError as exc:
        raise HashingError(
            f"cannot read source while hashing: {source}: "
            f"{exc.strerror or 'I/O error'}"
        ) from exc


def _stat_signature(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        metadata.st_mode,
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )
