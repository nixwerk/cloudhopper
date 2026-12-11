"""Optional native provider enhancements."""

from cloudhopper.providers.base import ProviderCapabilities, ProviderEnhancement
from cloudhopper.providers.drime import (
    DrimeEnhancement,
    DrimeService,
    RemoteFileRef,
    RemoteInventory,
    RemoteFolderRef,
    WorkspaceRef,
)

__all__ = [
    "DrimeEnhancement",
    "DrimeService",
    "ProviderCapabilities",
    "ProviderEnhancement",
    "RemoteFileRef",
    "RemoteFolderRef",
    "RemoteInventory",
    "WorkspaceRef",
]
