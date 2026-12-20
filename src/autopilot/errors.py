class AutopilotError(Exception):
    """Base class for expected failures. The message is safe to show to the owner."""

    public = False  # whether the message may also appear in public CI logs


class ConfigError(AutopilotError):
    """Config or environment is missing or invalid."""

    public = True


class ProviderError(AutopilotError):
    """An external service failed, after any retries."""

    public = True


class PageError(ProviderError):
    """A web page could not be read. The message names the site, which hints at the story."""

    public = False


class LLMError(ProviderError):
    """No usable answer from any model. The message can quote the script."""

    public = False


class QuotaExceeded(ProviderError):
    """The service refuses more work until its quota resets."""
