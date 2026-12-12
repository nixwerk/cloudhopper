"""Credential references and VaultConfig-owned secret persistence."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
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

            try:
                manager = ConfigManager(self.vaultconfig_dir, password=vault_password)
                entry = manager.get_config(profile)
                if entry is None:
                    raise CredentialResolutionError(
                        f"VaultConfig profile not found: {profile}"
                    )
                value = _nested_get(entry.get_all(reveal_secrets=True), key)
            except CredentialResolutionError:
                raise
            except Exception:  # noqa: BLE001
                raise CredentialResolutionError(
                    "VaultConfig credential could not be unlocked"
                ) from None
            if not isinstance(value, str):
                raise CredentialResolutionError(
                    f"VaultConfig value {profile}:{key} is not a string"
                )
            return value

        raise CredentialResolutionError(
            "Unknown credential reference; expected env:NAME or vaultconfig:PROFILE:KEY"
        )


class CredentialStore:
    def __init__(
        self,
        vaultconfig_dir: Path,
        *,
        manager_factory: Callable[..., Any] | None = None,
        schema_factory: Callable[[], Any] | None = None,
        obscurer_factory: Callable[[], Any] | None = None,
        resolver: CredentialResolver | None = None,
    ) -> None:
        self.vaultconfig_dir = Path(vaultconfig_dir)
        self._manager_factory = manager_factory
        self._schema_factory = schema_factory
        self._obscurer_factory = obscurer_factory
        self.resolver = resolver or CredentialResolver(self.vaultconfig_dir)

    @staticmethod
    def drime_profile_name(account_id: str) -> str:
        if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", account_id) is None:
            raise CredentialResolutionError("Drime account ID is invalid")
        return f"cloudhopper-{account_id}"

    def create_drime_vaultconfig(
        self,
        account_id: str,
        token: str,
        *,
        password: str | None = None,
        password_confirmation: str | None = None,
    ) -> str:
        if (
            not isinstance(token, str)
            or not token
            or any(char in token for char in "\r\n\x00")
        ):
            raise CredentialResolutionError("Drime credential is empty or malformed")
        if password is None:
            if password_confirmation is not None:
                raise CredentialResolutionError("VaultConfig passphrases do not match")
        elif not password or password != password_confirmation:
            raise CredentialResolutionError("VaultConfig passphrases do not match")

        profile = self.drime_profile_name(account_id)
        try:
            obscurer = self._obscurer()
            manager = self._manager(password, obscurer)
            if manager.get_config(profile) is not None:
                raise CredentialResolutionError(
                    f"VaultConfig profile already exists: {profile}"
                )
            manager.add_config(
                profile,
                {"token": obscurer.obscure(token)},
                obscure_passwords=True,
            )
        except CredentialResolutionError:
            raise
        except Exception:  # noqa: BLE001
            raise CredentialResolutionError(
                "Could not save Drime credential through VaultConfig"
            ) from None
        return f"vaultconfig:{profile}:token"

    def create_environment_reference(self, name: str) -> str:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
            raise CredentialResolutionError("environment variable name is invalid")
        reference = f"env:{name}"
        self.resolver.resolve(reference)
        return reference

    async def test_reference(
        self,
        reference: str,
        *,
        vault_password: str | None = None,
        service_factory: Callable[[str], Any] | None = None,
    ) -> int:
        token = self.resolver.resolve(reference, vault_password=vault_password)
        return await self.test_drime_token(token, service_factory=service_factory)

    async def test_drime_token(
        self,
        token: str,
        *,
        service_factory: Callable[[str], Any] | None = None,
    ) -> int:
        if not isinstance(token, str) or not token:
            raise CredentialResolutionError("Drime credential is empty or malformed")
        if service_factory is None:
            from cloudhopper.providers.drime import DrimeService

            service_factory = DrimeService
        try:
            workspaces = await service_factory(token).list_workspaces()
        except Exception:  # noqa: BLE001
            raise CredentialResolutionError("Drime authentication failed") from None
        return len(workspaces)

    def _obscurer(self) -> Any:
        if self._obscurer_factory is not None:
            return self._obscurer_factory()
        try:
            from vaultconfig.obscure import Obscurer
        except ImportError as exc:
            raise CredentialResolutionError(
                "VaultConfig support is not installed; use cloudhopper[vaultconfig]"
            ) from exc
        return Obscurer()

    def _manager(self, password: str | None, obscurer: Any) -> Any:
        if self._manager_factory is not None and self._schema_factory is not None:
            return self._manager_factory(
                self.vaultconfig_dir,
                schema=self._schema_factory(),
                password=password,
                obscurer=obscurer,
            )
        try:
            from pydantic import BaseModel, Field
            from vaultconfig import ConfigManager, ConfigSchema
        except ImportError as exc:
            raise CredentialResolutionError(
                "VaultConfig support is not installed; use cloudhopper[vaultconfig]"
            ) from exc

        class DrimeCredentialModel(BaseModel):
            token: str = Field(json_schema_extra={"sensitive": True})

        return ConfigManager(
            self.vaultconfig_dir,
            schema=ConfigSchema(DrimeCredentialModel),
            password=password,
            obscurer=obscurer,
        )
