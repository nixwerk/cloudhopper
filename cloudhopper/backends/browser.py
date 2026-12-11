"""Backend dispatcher."""

from __future__ import annotations

from cloudhopper.backends.local import LocalBackend
from cloudhopper.backends.rclone import RcloneRunner
from cloudhopper.models import Entry, Location


class BrowserService:
    def __init__(self, rclone: RcloneRunner) -> None:
        self.local = LocalBackend()
        self.rclone = rclone

    async def list_entries(self, location: Location) -> list[Entry]:
        if location.kind == "local":
            return await self.local.list_entries(location)
        return await self.rclone.list_entries(location)
