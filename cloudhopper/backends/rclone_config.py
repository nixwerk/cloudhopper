"""Safe ephemeral and explicitly managed rclone remote provisioning."""

from __future__ import annotations

import configparser
import hashlib
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from cloudhopper.backends.rclone import RcloneRunner
from cloudhopper.errors import RcloneProvisioningError
from cloudhopper.jobs.models import BackupProfile, DrimeEndpoint

_REMOTE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


@dataclass(frozen=True)
class ProvisionedRcloneRemote:
    name: str
    destination: str
    extra_env: Mapping[str, str] = field(repr=False)
    config_path: Path | None
    warning: str | None

    @property
    def diagnostic_description(self) -> str:
        mode = (
            "managed config"
            if self.config_path is not None
            else "ephemeral environment"
        )
        description = f"{self.destination} ({mode})"
        if self.config_path is not None:
            description += f" in {self.config_path}"
        return description


class RcloneRemoteProvisioner:
    def __init__(self, runner: RcloneRunner) -> None:
        self.runner = runner

    async def provision(
        self,
        profile: BackupProfile,
        token: str,
        *,
        account_id: str | None = None,
    ) -> ProvisionedRcloneRemote:
        identity = profile.profile_id if account_id is None else account_id
        return await self._provision(
            identity,
            profile.destination.workspace_id,
            profile.destination.path,
            profile.rclone.provision,
            token,
        )

    async def provision_endpoint(
        self,
        endpoint: DrimeEndpoint,
        token: str,
        *,
        provision: str = "ephemeral",
    ) -> ProvisionedRcloneRemote:
        return await self._provision(
            endpoint.account_id,
            endpoint.workspace_id,
            endpoint.path,
            provision,
            token,
        )

    async def _provision(
        self,
        account_id: str,
        workspace_id: int,
        path: str,
        provision: str,
        token: str,
    ) -> ProvisionedRcloneRemote:
        if (
            not isinstance(token, str)
            or not token
            or any(character in token for character in "\r\n\x00")
        ):
            raise RcloneProvisioningError("Drime credential is empty or malformed")

        name = self.remote_name(account_id)
        environment = MappingProxyType(self.environment(name, token, workspace_id))
        destination = f"{name}:{path}"
        if provision == "ephemeral":
            return ProvisionedRcloneRemote(
                name=name,
                destination=destination,
                extra_env=environment,
                config_path=None,
                warning=None,
            )
        if provision != "managed-config":
            raise RcloneProvisioningError("unsupported rclone provisioning mode")

        config_path = await self._managed_config_path(environment)
        self._write_managed_remote(config_path, name, token, workspace_id)
        return ProvisionedRcloneRemote(
            name=name,
            destination=destination,
            extra_env=environment,
            config_path=config_path,
            warning=(
                "Managed-config mode stores the Drime access token in the selected "
                "rclone config file."
            ),
        )

    @staticmethod
    def remote_name(account_id: str) -> str:
        if not isinstance(account_id, str) or not account_id:
            raise RcloneProvisioningError("Drime account ID is invalid")
        suffix = hashlib.sha256(account_id.encode("utf-8")).hexdigest()[:16]
        name = f"cloudhopper_drime_{suffix}"
        if _REMOTE_NAME.fullmatch(name) is None:
            raise RcloneProvisioningError("generated rclone remote name is invalid")
        return name

    @staticmethod
    def environment(name: str, token: str, workspace_id: int) -> dict[str, str]:
        if _REMOTE_NAME.fullmatch(name) is None:
            raise RcloneProvisioningError("rclone remote name is invalid")
        prefix = f"RCLONE_CONFIG_{name.upper()}_"
        return {
            f"{prefix}TYPE": "drime",
            f"{prefix}ACCESS_TOKEN": token,
            f"{prefix}WORKSPACE_ID": str(workspace_id),
        }

    async def _managed_config_path(self, extra_env: Mapping[str, str]) -> Path:
        if self.runner.config_path is not None:
            return self.runner.config_path.expanduser()
        result = await self.runner.run(
            "config", "file", timeout=10, extra_env=extra_env
        )
        if result.returncode != 0:
            raise RcloneProvisioningError("could not locate the rclone config file")
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not lines:
            raise RcloneProvisioningError("rclone did not report a config file path")
        return Path(lines[-1]).expanduser()

    @classmethod
    def _write_managed_remote(
        cls,
        config_path: Path,
        name: str,
        token: str,
        workspace_id: int,
    ) -> None:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str.lower
        try:
            if config_path.is_file():
                parser.read_string(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, configparser.Error) as exc:
            raise RcloneProvisioningError(
                "existing rclone config could not be read safely"
            ) from exc

        existing_name = next(
            (
                section
                for section in parser.sections()
                if section.casefold() == name.casefold()
            ),
            None,
        )
        if existing_name is not None and existing_name != name:
            raise RcloneProvisioningError(
                "refusing to overwrite a differently-cased rclone remote"
            )
        if existing_name is not None:
            section = parser[existing_name]
            if (
                section.get("cloudhopper_managed", "").casefold() != "true"
                or section.get("type", "").casefold() != "drime"
            ):
                raise RcloneProvisioningError(
                    "refusing to overwrite an rclone remote not owned by CloudHopper"
                )
        else:
            parser.add_section(name)

        parser[name]["cloudhopper_managed"] = "true"
        parser[name]["type"] = "drime"
        parser[name]["access_token"] = token
        parser[name]["workspace_id"] = str(workspace_id)
        cls._save_config(config_path, parser)

    @staticmethod
    def _save_config(config_path: Path, parser: configparser.ConfigParser) -> None:
        temporary_path: Path | None = None
        try:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=config_path.parent,
                prefix=".cloudhopper-rclone-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                os.chmod(temporary_path, 0o600)
                parser.write(handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, config_path)
        except OSError as exc:
            raise RcloneProvisioningError(
                "managed rclone config could not be saved"
            ) from exc
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
