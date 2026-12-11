"""Optional PyDrime adapter skeleton for the first native provider enhancement."""

from __future__ import annotations

import asyncio
from typing import Any

from cloudhopper.models import Entry, Location
from cloudhopper.providers.base import ProviderCapabilities


class DrimeEnhancement:
    name = "drime"

    def __init__(self, token: str, workspace_id: int = 0) -> None:
        try:
            from pydrime import DrimeClient
        except ImportError as exc:
            raise RuntimeError(
                "PyDrime is not installed; use cloudhopper[drime]"
            ) from exc
        self._client = DrimeClient(token=token)
        self.workspace_id = workspace_id

    async def capabilities(self, location: Location) -> ProviderCapabilities:
        # Conservative until live account/root binding and hash semantics are verified.
        return ProviderCapabilities(
            metadata=True,
            trash=True,
            restore=True,
            sharing=True,
            history=True,
            workspaces=True,
        )

    async def workspaces(self) -> Any:
        return await asyncio.to_thread(self._client.get_workspaces)

    async def enrich(self, entry: Entry) -> tuple[Entry, dict[str, Any]]:
        # Stable path->provider ID binding is deliberately not guessed in this MVP.
        return entry, {"provider": "drime", "status": "binding-required"}
