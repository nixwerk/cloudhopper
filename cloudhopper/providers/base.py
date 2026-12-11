"""Small public interface for optional native provider enhancements."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from cloudhopper.models import Entry, Location


@dataclass(frozen=True)
class ProviderCapabilities:
    metadata: bool = False
    content_hash: bool = False
    original_mtime: bool = False
    trash: bool = False
    restore: bool = False
    sharing: bool = False
    history: bool = False
    workspaces: bool = False


class ProviderEnhancement(Protocol):
    name: str

    async def capabilities(self, location: Location) -> ProviderCapabilities: ...

    async def enrich(self, entry: Entry) -> tuple[Entry, dict[str, Any]]: ...
