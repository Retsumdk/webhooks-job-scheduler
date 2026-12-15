"""webhooks_scheduler - schedule webhook deliveries with cron/interval
scheduling, retries with exponential backoff, HMAC-signed requests and
durable JSON persistence."""

from .backoff import BackoffPolicy, constant_policy, exponential_policy
from .config import SchedulerConfig
from .cron import CronExpr, parse_cron
from .engine import SchedulerEngine
from .errors import ConfigError, DeliveryError, JobValidationError, SchedulerError
from .models import (
    Attempt,
    CronSchedule,
    IntervalSchedule,
    Job,
    OnceSchedule,
    Schedule,
    parse_schedule,
    schedule_from_dict,
)
from .sender import (
    DeliveryResult,
    HttpSender,
    RequestsTransport,
    Response,
    Sender,
    Transport,
    sign_body,
    verify_signature,
)
from .store import JobStore

__version__ = "1.0.0"
__all__ = [
    "Attempt",
    "BackoffPolicy",
    "ConfigError",
    "CronExpr",
    "CronSchedule",
    "DeliveryError",
    "DeliveryResult",
    "HttpSender",
    "IntervalSchedule",
    "Job",
    "JobStore",
    "JobValidationError",
    "OnceSchedule",
    "RequestsTransport",
    "Response",
    "Schedule",
    "SchedulerConfig",
    "SchedulerEngine",
    "SchedulerError",
    "Sender",
    "Transport",
    "constant_policy",
    "exponential_policy",
    "parse_cron",
    "parse_schedule",
    "schedule_from_dict",
    "sign_body",
    "verify_signature",
]
