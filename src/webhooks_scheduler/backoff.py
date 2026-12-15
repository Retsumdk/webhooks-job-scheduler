"""Retry backoff schedules."""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackoffPolicy:
    """Exponential backoff: `base * factor ** (attempt - 1)`, capped."""

    base_seconds: float = 1.0
    factor: float = 2.0
    max_seconds: float = 300.0
    jitter: float = 0.0  # 0..1 fraction of randomised extra delay

    def __post_init__(self) -> None:
        if self.base_seconds < 0:
            raise ValueError("base_seconds must be >= 0")
        if self.factor < 1:
            raise ValueError("factor must be >= 1")
        if self.max_seconds < 0:
            raise ValueError("max_seconds must be >= 0")
        if not (0.0 <= self.jitter <= 1.0):
            raise ValueError("jitter must be between 0 and 1")

    def delay_for_attempt(self, attempt: int) -> float:
        """Delay (seconds) before retry number `attempt` (1-based)."""
        if attempt <= 1 or self.base_seconds == 0:
            return min(self.base_seconds, self.max_seconds) if attempt == 1 else 0.0
        delay = self.base_seconds * (self.factor ** (attempt - 1))
        delay = min(delay, self.max_seconds)
        if self.jitter > 0:
            delay += random.uniform(0.0, delay * self.jitter)
        return delay

    def sleep_for_attempt(self, attempt: int) -> float:
        delay = self.delay_for_attempt(attempt)
        if delay > 0:
            logger.debug("backoff %.3fs before attempt %d", delay, attempt)
            time.sleep(delay)
        return delay


def exponential_policy(
    base: float = 1.0,
    factor: float = 2.0,
    max_seconds: float = 300.0,
    jitter: float = 0.0,
) -> BackoffPolicy:
    return BackoffPolicy(base_seconds=base, factor=factor, max_seconds=max_seconds, jitter=jitter)


def constant_policy(delay: float = 1.0) -> BackoffPolicy:
    return BackoffPolicy(base_seconds=delay, factor=1.0, max_seconds=delay)
