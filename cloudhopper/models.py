"""Core immutable models and cross-platform location handling."""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


@dataclass(frozen=True)
class Location:
    kind: Literal["local", "rclone"]
    path: str
    remote: str | None = None

    @classmethod
    def local(cls, path: str | os.PathLike[str]) -> Location:
        expanded = os.path.expandvars(os.path.expanduser(os.fspath(path)))
        return cls(kind="local", path=os.path.abspath(expanded))

    @classmethod
    def remote_path(cls, remote: str, path: str = "") -> Location:
        return cls(kind="rclone", path=path.strip("/"), remote=remote.rstrip(":"))

    @property
    def display(self) -> str:
        if self.kind == "local":
            return self.path
        suffix = self.path
        return f"{self.remote}:{suffix}"

    def as_rclone_arg(self) -> str:
        return self.display

    def child(self, name: str) -> Location:
        if self.kind == "local":
            return Location.local(os.path.join(self.path, name))
        joined = posixpath.join(self.path, name) if self.path else name
        return Location.remote_path(self.remote or "", joined)

    def parent(self) -> Location:
        if self.kind == "local":
            current = Path(self.path)
            parent = current.parent
            return Location.local(parent)
        if not self.path:
            return self
        parent = posixpath.dirname(self.path.rstrip("/"))
        return Location.remote_path(self.remote or "", parent)


def parse_location(text: str, known_remotes: set[str] | None = None) -> Location:
    """Parse user input without confusing Windows drive letters with rclone remotes.

    Remote syntax is accepted when the prefix is a discovered rclone remote. The
    explicit ``rclone:REMOTE:path`` form can be used when discovery is unavailable.
    """

    text = text.strip()
    if not text:
        raise ValueError("Location cannot be empty")

    if text.startswith("local:"):
        return Location.local(text[6:])
    if text.startswith("rclone:"):
        value = text[7:]
        if ":" not in value:
            raise ValueError("Explicit rclone location must be rclone:REMOTE:path")
        remote, path = value.split(":", 1)
        if not remote:
            raise ValueError("Remote name cannot be empty")
        return Location.remote_path(remote, path)

    if _WINDOWS_DRIVE_RE.match(text) or text.startswith("\\\\"):
        return Location.local(text)

    if ":" in text:
        prefix, path = text.split(":", 1)
        if known_remotes and prefix in known_remotes:
            return Location.remote_path(prefix, path)

    return Location.local(text)


@dataclass(frozen=True)
class Entry:
    name: str
    is_dir: bool
    size: int | None = None
    modified: datetime | None = None
    provider_id: str | None = None


@dataclass(frozen=True)
class TransferPlan:
    source: Location
    destination: Location
    is_dir: bool

    @property
    def summary(self) -> str:
        kind = "directory" if self.is_dir else "file"
        return f"Copy {kind}: {self.source.display} -> {self.destination.display}"
