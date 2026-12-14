"""Scheduler configuration: programmatic defaults, YAML/JSON files, and
environment variable overrides (``WEBHOOK_SCHEDULER_*``)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config_validation import validate_config
from .errors import ConfigError

_TRUE = {"1", "true", "yes", "on"}


@dataclass
class SchedulerConfig:
    """Runtime configuration for the scheduler engine."""

    db_path: str = "./webhooks_schedule.json"
    poll_interval: float = 5.0
    max_workers: int = 1
    default_timeout: float = 10.0
    default_max_attempts: int = 4  # 1 initial + 3 retries
    log_level: str = "INFO"
    secret: str | None = None
    default_backoff_base: float = 1.0
    default_backoff_factor: float = 2.0
    default_backoff_max: float = 60.0
    default_backoff_jitter: float = 0.1

    @classmethod
    def defaults(cls, **overrides: Any) -> "SchedulerConfig":
        cfg = cls()
        for key, value in overrides.items():
            if not hasattr(cfg, key):
                raise ConfigError(f"unknown config key: {key!r}")
            setattr(cfg, key, value)
        return validate_config(cfg)

    @classmethod
    def from_file(cls, path: str | Path) -> "SchedulerConfig":
        p = Path(path)
        if not p.exists():
            raise ConfigError(f"config file not found: {p}")
        try:
            text = p.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigError(f"cannot read config file {p}: {exc}") from exc
        if p.suffix == ".json":
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ConfigError(f"invalid JSON in {p}: {exc}") from exc
        else:
            data = _load_yaml(text, p)
        if not isinstance(data, dict):
            raise ConfigError(f"config file {p} must contain a mapping")
        return cls._from_mapping(data)

    @classmethod
    def _from_mapping(cls, data: dict[str, Any]) -> "SchedulerConfig":
        cfg = cls()
        for key, value in data.items():
            if not hasattr(cfg, key):
                raise ConfigError(f"unknown config key: {key!r}")
            setattr(cfg, key, value)
        return validate_config(cfg)

    def apply_env(self) -> "SchedulerConfig":
        prefix = "WEBHOOK_SCHEDULER_"
        bool_fields = set()
        for name in self.__dataclass_fields__:
            env_name = prefix + name.upper()
            if env_name not in os.environ:
                continue
            raw = os.environ[env_name]
            current = getattr(self, name)
            if isinstance(current, bool):
                setattr(self, name, raw.strip().lower() in _TRUE)
            elif isinstance(current, int):
                try:
                    setattr(self, name, int(raw))
                except ValueError as exc:
                    raise ConfigError(f"{env_name} must be an integer, got {raw!r}") from exc
            elif isinstance(current, float):
                try:
                    setattr(self, name, float(raw))
                except ValueError as exc:
                    raise ConfigError(f"{env_name} must be a number, got {raw!r}") from exc
            elif isinstance(current, str):
                setattr(self, name, raw)
            elif current is None:
                setattr(self, name, raw)
        return validate_config(self)

    def to_dict(self) -> dict[str, Any]:
        return {
            "db_path": self.db_path,
            "poll_interval": self.poll_interval,
            "max_workers": self.max_workers,
            "default_timeout": self.default_timeout,
            "default_max_attempts": self.default_max_attempts,
            "log_level": self.log_level,
            "secret_set": self.secret is not None,
            "default_backoff_base": self.default_backoff_base,
            "default_backoff_factor": self.default_backoff_factor,
            "default_backoff_max": self.default_backoff_max,
            "default_backoff_jitter": self.default_backoff_jitter,
        }


def _load_yaml(text: str, path: Path) -> dict[str, Any]:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ConfigError(
            f"PyYAML is required to read YAML config {path}; pip install pyyaml"
        ) from exc
    try:
        data = yaml.safe_load(text)
    except Exception as exc:
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    return data or {}
