"""Backend dispatcher."""

from __future__ import annotations

from collections.abc import Mapping

from cloudhopper.backends.local import LocalBackend
from cloudhopper.backends.rclone import RcloneRunner
from cloudhopper.models import Entry, Location


class BrowserService:
    def __init__(self, rclone: RcloneRunner) -> None:
        self.local = LocalBackend()
        self.rclone = rclone

    async def list_entries(
        self,
        location: Location,
        *,
        extra_env: Mapping[str, str] | None = None,
    ) -> list[Entry]:
        if location.kind == "local":
            return await self.local.list_entries(location)
        return await self.rclone.list_entries(location, extra_env=extra_env)
