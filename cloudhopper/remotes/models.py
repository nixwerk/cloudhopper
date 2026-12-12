"""Validated CloudHopper provider-account models."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from cloudhopper.jobs.models import (
    ProfileValidationError,
    validate_credential_reference,
)

_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_RCLONE_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


class RemoteAccountValidationError(ValueError):
    """A CloudHopper remote-account record is invalid."""


@dataclass(frozen=True)
class RemoteAccount:
    id: str
    label: str
    provider: str
    credential_ref: str
    rclone_name: str | None = None
    provision: Literal["ephemeral", "managed-config"] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or _ID.fullmatch(self.id) is None:
            raise RemoteAccountValidationError(
                "remote account ID must be a lowercase slug"
            )
        if not isinstance(self.label, str) or not self.label.strip():
            raise RemoteAccountValidationError("remote account label cannot be empty")
        if not isinstance(self.provider, str) or self.provider != "drime":
            raise RemoteAccountValidationError("unsupported remote account provider")
        try:
            validate_credential_reference(self.credential_ref)
        except ProfileValidationError as exc:
            raise RemoteAccountValidationError("invalid credential reference") from exc
        if self.rclone_name is not None and (
            not isinstance(self.rclone_name, str)
            or _RCLONE_NAME.fullmatch(self.rclone_name) is None
        ):
            raise RemoteAccountValidationError("rclone remote name is invalid")
        if self.provision is not None and (
            not isinstance(self.provision, str)
            or self.provision not in {"ephemeral", "managed-config"}
        ):
            raise RemoteAccountValidationError("invalid rclone provisioning mode")
        object.__setattr__(self, "label", self.label.strip())
