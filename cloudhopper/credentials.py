"""Credential references without storing plaintext secrets in CloudHopper config."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class CredentialResolutionError(RuntimeError):
    pass


def _nested_get(mapping: dict[str, Any], dotted_key: str) -> Any:
    value: Any = mapping
    for part in dotted_key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise CredentialResolutionError(f"VaultConfig key not found: {dotted_key}")
        value = value[part]
    return value


@dataclass(frozen=True)
class CredentialResolver:
    vaultconfig_dir: Path | None = None

    def resolve(self, reference: str, *, vault_password: str | None = None) -> str:
        """Resolve ``env:NAME`` or ``vaultconfig:PROFILE:KEY`` into memory."""

        if reference.startswith("env:"):
            name = reference[4:]
            value = os.environ.get(name)
            if value is None:
                raise CredentialResolutionError(
                    f"Environment variable is not set: {name}"
                )
            return value

        if reference.startswith("vaultconfig:"):
            if self.vaultconfig_dir is None:
                raise CredentialResolutionError(
                    "vaultconfig.directory is not configured"
                )
            parts = reference.split(":", 2)
            if len(parts) != 3 or not all(parts[1:]):
                raise CredentialResolutionError(
                    "VaultConfig reference must be vaultconfig:PROFILE:KEY"
                )
            profile, key = parts[1], parts[2]
            try:
                from vaultconfig import ConfigManager
            except ImportError as exc:
                raise CredentialResolutionError(
                    "VaultConfig support is not installed; use cloudhopper[vaultconfig]"
                ) from exc

            manager = ConfigManager(self.vaultconfig_dir, password=vault_password)
            entry = manager.get_config(profile)
            if entry is None:
                raise CredentialResolutionError(
                    f"VaultConfig profile not found: {profile}"
                )
            # get_all(reveal_secrets=True) covers both ConfigEntry sensitive-field
            # obfuscation and passphrase-encrypted config files once unlocked.
            value = _nested_get(entry.get_all(reveal_secrets=True), key)
            if not isinstance(value, str):
                raise CredentialResolutionError(
                    f"VaultConfig value {profile}:{key} is not a string"
                )
            return value

        raise CredentialResolutionError(
            "Unknown credential reference; expected env:NAME or vaultconfig:PROFILE:KEY"
        )
