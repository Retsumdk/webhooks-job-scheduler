"""Config validation rules."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .errors import ConfigError

if TYPE_CHECKING:
    from .config import SchedulerConfig


_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def validate_config(cfg: "SchedulerConfig") -> "SchedulerConfig":
    if not cfg.db_path:
        raise ConfigError("db_path must be non-empty")
    if cfg.poll_interval <= 0:
        raise ConfigError("poll_interval must be > 0")
    if cfg.max_workers < 1:
        raise ConfigError("max_workers must be >= 1")
    if cfg.default_timeout <= 0:
        raise ConfigError("default_timeout must be > 0")
    if cfg.default_max_attempts < 1:
        raise ConfigError("default_max_attempts must be >= 1")
    if cfg.log_level.upper() not in _LOG_LEVELS:
        raise ConfigError(
            f"log_level must be one of {sorted(_LOG_LEVELS)}, got {cfg.log_level!r}"
        )
    # sanity: db_path should look like a file path, not a URL
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", str(cfg.db_path)):
        raise ConfigError("db_path must be a local file path")
    return cfg
