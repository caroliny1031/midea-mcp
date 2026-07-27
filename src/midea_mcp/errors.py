"""Project-specific errors."""


class MideaMcpError(Exception):
    """Base error for expected application failures."""


class ConfigurationError(MideaMcpError):
    """Configuration is absent or invalid."""


class DeviceNotFoundError(MideaMcpError):
    """A requested internal device ID does not exist."""


class ProviderUnavailableError(MideaMcpError):
    """A provider cannot serve the requested operation."""


class SecretStoreError(MideaMcpError):
    """Encrypted secret storage failed."""


class ValidationError(MideaMcpError):
    """A requested device state is invalid."""

