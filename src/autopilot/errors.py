class AutopilotError(Exception):
    """Base class for expected failures. The message is safe to show to the user."""


class ConfigError(AutopilotError):
    """Config or environment is missing or invalid."""


class ProviderError(AutopilotError):
    """An external service failed, after any retries."""


class QuotaExceeded(ProviderError):
    """The service refuses more work until its quota resets."""
