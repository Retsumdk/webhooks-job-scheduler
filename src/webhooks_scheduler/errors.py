"""Shared exception types for the webhook scheduler."""


class SchedulerError(Exception):
    """Base class for scheduler errors."""


class ConfigError(SchedulerError):
    pass


class JobValidationError(SchedulerError):
    pass


class DeliveryError(SchedulerError):
    pass
