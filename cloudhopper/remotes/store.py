"""Atomic persistence for non-secret CloudHopper remote accounts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib

from cloudhopper.persistence import atomic_write_toml
from cloudhopper.remotes.models import RemoteAccount, RemoteAccountValidationError


class RemoteRegistryError(ValueError):
    """The remote-account registry cannot be read safely."""


class RemoteAccountStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()

    def list(self) -> list[RemoteAccount]:
        if not self.path.is_file():
            return []
        try:
            with self.path.open("rb") as handle:
                payload = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError):
            raise RemoteRegistryError("remote registry is not valid TOML") from None
        version = payload.get("schema_version") if isinstance(payload, dict) else None
        if isinstance(version, bool) or version != 1:
            raise RemoteRegistryError("unsupported remote registry schema")
        records = payload.get("remote", [])
        if not isinstance(records, list):
            raise RemoteRegistryError("remote registry entries must be an array")
        accounts = [self._account_from_mapping(record) for record in records]
        if len({account.id for account in accounts}) != len(accounts):
            raise RemoteRegistryError("remote registry contains duplicate account IDs")
        return accounts

    def get(self, account_id: str) -> RemoteAccount | None:
        return next(
            (account for account in self.list() if account.id == account_id), None
        )

    def find_by_credential_ref(self, credential_ref: str) -> RemoteAccount | None:
        matches = [
            account
            for account in self.list()
            if account.credential_ref == credential_ref
        ]
        if len(matches) > 1:
            raise RemoteRegistryError(
                "multiple remote accounts match the credential reference"
            )
        return matches[0] if matches else None

    def save(self, account: RemoteAccount) -> None:
        accounts = self.list()
        if any(existing.id == account.id for existing in accounts):
            raise FileExistsError("remote account ID already exists")
        self._write([*accounts, account])

    def update(self, account: RemoteAccount) -> None:
        accounts = self.list()
        for index, existing in enumerate(accounts):
            if existing.id == account.id:
                accounts[index] = account
                self._write(accounts)
                return
        raise KeyError("remote account does not exist")

    def remove(self, account_id: str) -> bool:
        accounts = self.list()
        remaining = [account for account in accounts if account.id != account_id]
        if len(remaining) == len(accounts):
            return False
        self._write(remaining)
        return True

    @staticmethod
    def _account_from_mapping(value: Any) -> RemoteAccount:
        if not isinstance(value, dict):
            raise RemoteRegistryError("remote registry entry must be a table")
        allowed = {"id", "label", "provider", "credential", "rclone_name", "provision"}
        required = {"id", "label", "provider", "credential"}
        if set(value) - allowed or required - set(value):
            raise RemoteRegistryError("remote registry entry has invalid fields")
        try:
            return RemoteAccount(
                id=value["id"],
                label=value["label"],
                provider=value["provider"],
                credential_ref=value["credential"],
                rclone_name=value.get("rclone_name"),
                provision=value.get("provision"),
            )
        except (RemoteAccountValidationError, TypeError):
            raise RemoteRegistryError("remote registry entry is invalid") from None

    def _write(self, accounts: list[RemoteAccount]) -> None:
        records: list[dict[str, Any]] = []
        for account in accounts:
            record: dict[str, Any] = {
                "id": account.id,
                "label": account.label,
                "provider": account.provider,
                "credential": account.credential_ref,
            }
            if account.rclone_name is not None:
                record["rclone_name"] = account.rclone_name
            if account.provision is not None:
                record["provision"] = account.provision
            records.append(record)
        atomic_write_toml(self.path, {"schema_version": 1, "remote": records})
