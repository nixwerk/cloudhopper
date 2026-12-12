"""State for constructing a portable left/right job profile."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from enum import Enum

from cloudhopper.jobs.models import (
    ComparisonSpec,
    FilterSpec,
    JobDirection,
    JobEndpoint,
    JobMode,
    JobProfile,
    OperationSpec,
    RcloneJobSpec,
)


class JobBuilderStage(str, Enum):
    NAME = "NAME"
    OPERATION = "OPERATION"
    DIRECTION = "DIRECTION"
    EXCLUSIONS = "EXCLUSIONS"
    OPTIONS = "OPTIONS"
    REVIEW = "REVIEW"


@dataclass
class JobBuilder:
    left: JobEndpoint
    right: JobEndpoint
    profile_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    name: str = ""
    stage: JobBuilderStage = JobBuilderStage.NAME
    operation: OperationSpec = field(default_factory=OperationSpec)
    exclude_rules: list[str] = field(default_factory=list)
    comparison: ComparisonSpec = field(default_factory=ComparisonSpec)
    transfers: int | None = None
    checkers: int | None = None

    @property
    def source_endpoint(self) -> JobEndpoint:
        return self.left if self.operation.source_side == "left" else self.right

    @property
    def destination_endpoint(self) -> JobEndpoint:
        return self.left if self.operation.destination_side == "left" else self.right

    def set_mode(self, mode: JobMode) -> None:
        self.operation = replace(self.operation, mode=mode)

    def set_direction(self, direction: JobDirection) -> None:
        self.operation = replace(self.operation, direction=direction)

    def toggle_create_destination(self) -> None:
        self.operation = replace(
            self.operation,
            create_destination=not self.operation.create_destination,
        )

    def toggle_verification(self) -> None:
        self.comparison = replace(
            self.comparison,
            verify_after_transfer=not self.comparison.verify_after_transfer,
        )

    def toggle_preserve_mtime(self) -> None:
        self.comparison = replace(
            self.comparison, preserve_mtime=not self.comparison.preserve_mtime
        )

    def set_tuning(self, *, transfers: int | None, checkers: int | None) -> None:
        tuning = RcloneJobSpec(transfers=transfers, checkers=checkers)
        self.transfers = tuning.transfers
        self.checkers = tuning.checkers

    def build_profile(self) -> JobProfile:
        return JobProfile(
            schema_version=2,
            profile_id=self.profile_id,
            name=self.name,
            left=self.left,
            right=self.right,
            operation=self.operation,
            filters=FilterSpec(tuple(self.exclude_rules)),
            comparison=self.comparison,
            rclone=RcloneJobSpec(
                transfers=self.transfers,
                checkers=self.checkers,
            ),
        )
