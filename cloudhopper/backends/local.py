"""Local filesystem browser."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime

from cloudhopper.models import Entry, Location


class LocalBackend:
    async def list_entries(self, location: Location) -> list[Entry]:
        if location.kind != "local":
            raise ValueError("LocalBackend requires a local Location")
        return await asyncio.to_thread(self._list_sync, location.path)

    @staticmethod
    def _list_sync(path: str) -> list[Entry]:
        entries: list[Entry] = []
        with os.scandir(path) as iterator:
            for item in iterator:
                try:
                    stat = item.stat(follow_symlinks=False)
                    modified = datetime.fromtimestamp(stat.st_mtime)
                    size = None if item.is_dir(follow_symlinks=False) else stat.st_size
                except OSError:
                    modified = None
                    size = None
                entries.append(
                    Entry(
                        name=item.name,
                        is_dir=item.is_dir(follow_symlinks=False),
                        size=size,
                        modified=modified,
                    )
                )
        entries.sort(key=lambda entry: (not entry.is_dir, entry.name.casefold()))
        return entries
