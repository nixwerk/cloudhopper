"""Redaction-safe user-facing backup errors."""


class CloudHopperError(RuntimeError):
    """Base class for concise errors safe to display in the TUI."""


class DrimeServiceError(CloudHopperError):
    pass


class DrimeDependencyError(DrimeServiceError):
    pass


class DrimeAuthenticationError(DrimeServiceError):
    pass


class DrimeResponseError(DrimeServiceError):
    pass


class WorkspaceNotFoundError(DrimeServiceError):
    pass


class DestinationResolutionError(DrimeServiceError):
    pass


class ProviderBindingError(CloudHopperError):
    pass


class SourceScanError(CloudHopperError):
    pass


class HashingError(CloudHopperError):
    pass


class BackupConflictError(CloudHopperError):
    pass


class RcloneProvisioningError(CloudHopperError):
    pass


class TransferError(CloudHopperError):
    pass


class VerificationError(CloudHopperError):
    pass


class MetadataRepairError(CloudHopperError):
    pass


class BackupCancelledError(CloudHopperError):
    pass
