"""Core data models: schedules, delivery attempts and jobs."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .cron import CronExpr
from .errors import JobValidationError


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _from_iso(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------


class Schedule:
    """Base schedule: computes the next fire time after a given moment."""

    def next_after(self, after: datetime) -> datetime | None:
        raise NotImplementedError

    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError


@dataclass(frozen=True)
class CronSchedule(Schedule):
    """Fires at times matching a 5-field cron expression (UTC)."""

    expression: str

    def __post_init__(self) -> None:
        if not isinstance(self.expression, str) or not self.expression.strip():
            raise JobValidationError("cron expression must be a non-empty string")
        CronExpr.parse(self.expression)  # validate eagerly

    def next_after(self, after: datetime) -> datetime:
        return CronExpr.parse(self.expression).next_after(after)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "cron", "expression": self.expression}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CronSchedule":
        return cls(str(data.get("expression", "")))


@dataclass(frozen=True)
class IntervalSchedule(Schedule):
    """Fires every `interval_seconds`, anchored at registration/run time."""

    interval_seconds: float

    def __post_init__(self) -> None:
        if self.interval_seconds <= 0:
            raise JobValidationError("interval_seconds must be positive")

    def next_after(self, after: datetime) -> datetime:
        return after + timedelta(seconds=self.interval_seconds)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "interval", "interval_seconds": self.interval_seconds}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IntervalSchedule":
        return cls(float(data.get("interval_seconds", 60.0)))


@dataclass(frozen=True)
class OnceSchedule(Schedule):
    """Fires once at a fixed time."""

    at: datetime

    def next_after(self, after: datetime) -> datetime | None:
        return self.at if self.at > after else None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "once", "at": _to_iso(self.at)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OnceSchedule":
        at = _from_iso(data.get("at"))
        if at is None:
            raise JobValidationError("once schedule requires an 'at' timestamp")
        return cls(at)


def schedule_from_dict(data: dict[str, Any] | None) -> Schedule:
    if not data:
        raise JobValidationError("job requires a schedule")
    kind = str(data.get("kind", "")).lower()
    if kind == "cron":
        return CronSchedule.from_dict(data)
    if kind == "interval":
        return IntervalSchedule.from_dict(data)
    if kind == "once":
        return OnceSchedule.from_dict(data)
    raise JobValidationError(f"unknown schedule kind: {kind!r}")


def parse_schedule(spec: str) -> Schedule:
    """Convenience: build a schedule from a cron string, '30s'/'5m'/'2h'
    interval shorthand, or an ISO timestamp for a one-off job."""
    text = spec.strip()
    if not text:
        raise JobValidationError("empty schedule spec")
    # interval shorthand: e.g. 30s, 5m, 2h, 1d, or a plain number of seconds
    lowered = text.lower()
    for suffix, mult in (("s", 1.0), ("m", 60.0), ("h", 3600.0), ("d", 86400.0)):
        if lowered.endswith(suffix) and lowered[:-1].replace(".", "", 1).isdigit():
            return IntervalSchedule(float(lowered[:-1]) * mult)
    if lowered.replace(".", "", 1).isdigit():
        return IntervalSchedule(float(lowered))
    fields = text.split()
    if len(fields) == 5:
        return CronSchedule(text)
    at = _from_iso(text)
    if at is not None:
        return OnceSchedule(at)
    raise JobValidationError(f"unrecognised schedule spec: {spec!r}")


# ---------------------------------------------------------------------------
# Attempts and jobs
# ---------------------------------------------------------------------------


@dataclass
class Attempt:
    """One HTTP delivery attempt of a job."""

    number: int
    started_at: datetime = field(default_factory=utcnow)
    finished_at: datetime | None = None
    success: bool = False
    status_code: int | None = None
    response_body: str | None = None
    error: str | None = None
    duration_ms: float | None = None
    idempotency_key: str | None = None

    def finish(
        self,
        *,
        success: bool,
        status_code: int | None = None,
        response_body: str | None = None,
        error: str | None = None,
    ) -> None:
        end = utcnow()
        self.finished_at = end
        self.success = success
        self.status_code = status_code
        self.response_body = response_body
        self.error = error
        self.duration_ms = (end - self.started_at).total_seconds() * 1000.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "started_at": _to_iso(self.started_at),
            "finished_at": _to_iso(self.finished_at),
            "success": self.success,
            "status_code": self.status_code,
            "response_body": self.response_body,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "idempotency_key": self.idempotency_key,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Attempt":
        return cls(
            number=int(data.get("number", 1)),
            started_at=_from_iso(data.get("started_at")) or utcnow(),
            finished_at=_from_iso(data.get("finished_at")),
            success=bool(data.get("success", False)),
            status_code=data.get("status_code"),
            response_body=data.get("response_body"),
            error=data.get("error"),
            duration_ms=data.get("duration_ms"),
            idempotency_key=data.get("idempotency_key"),
        )


def _new_id() -> str:
    return f"job_{int(time.time() * 1000):x}_{id(object()):x}"[-24:]


@dataclass
class Job:
    """A scheduled webhook job."""

    url: str
    schedule: Schedule
    name: str = ""
    method: str = "POST"
    payload: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    retries: int = 3
    timeout: float = 10.0
    enabled: bool = True
    id: str = field(default_factory=_new_id)
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)
    next_run_at: datetime | None = None
    last_run_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    run_count: int = 0
    attempts: list[Attempt] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.url, str) or not self.url.strip():
            raise JobValidationError("job url must be a non-empty string")
        if not isinstance(self.schedule, Schedule):
            raise JobValidationError("job schedule must be a Schedule instance")
        self.method = str(self.method).upper()
        if self.method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}:
            raise JobValidationError(f"unsupported HTTP method: {self.method!r}")
        if self.retries < 0:
            raise JobValidationError("retries must be >= 0")
        if self.timeout <= 0:
            raise JobValidationError("timeout must be positive")
        if self.name and not isinstance(self.name, str):
            raise JobValidationError("name must be a string")
        if not self.name:
            self.name = self.url
        if self.next_run_at is None:
            self.next_run_at = self.schedule.next_after(self.created_at)

    # -- state helpers ----------------------------------------------------

    def touch(self) -> None:
        self.updated_at = utcnow()

    def is_due(self, now: datetime | None = None) -> bool:
        if not self.enabled or self.next_run_at is None:
            return False
        return self.next_run_at <= (now or utcnow())

    def advance(self, now: datetime | None = None) -> datetime | None:
        """Move next_run_at forward according to the schedule."""
        base = now or utcnow()
        self.next_run_at = self.schedule.next_after(base)
        return self.next_run_at

    def record_result(self, attempt: Attempt, now: datetime | None = None) -> None:
        stamp = now or utcnow()
        self.last_run_at = stamp
        self.run_count += 1
        self.last_status = "success" if attempt.success else "failed"
        self.last_error = attempt.error
        if not attempt.success and attempt.status_code is not None:
            self.last_error = (
                attempt.error or f"HTTP {attempt.status_code}"
            )
        self.attempts.append(attempt)
        self.advance(stamp)
        self.touch()

    # -- serialisation ----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "endpoint": self.url,
            "method": self.method,
            "payload": self.payload,
            "headers": dict(self.headers),
            "retries": self.retries,
            "timeout": self.timeout,
            "enabled": self.enabled,
            "schedule": self.schedule.to_dict(),
            "created_at": _to_iso(self.created_at),
            "updated_at": _to_iso(self.updated_at),
            "next_run_at": _to_iso(self.next_run_at),
            "last_run_at": _to_iso(self.last_run_at),
            "last_status": self.last_status,
            "last_error": self.last_error,
            "run_count": self.run_count,
            "attempts": [a.to_dict() for a in self.attempts],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        url = data.get("url") or data.get("endpoint") or ""
        job = cls(
            url=str(url),
            schedule=schedule_from_dict(data.get("schedule")),
            name=str(data.get("name", "") or url),
            method=str(data.get("method", "POST")),
            payload=data.get("payload"),
            headers=dict(data.get("headers") or {}),
            retries=int(data.get("retries", 3)),
            timeout=float(data.get("timeout", 10.0)),
            enabled=bool(data.get("enabled", True)),
            id=str(data.get("id") or _new_id()),
            created_at=_from_iso(data.get("created_at")) or utcnow(),
            updated_at=_from_iso(data.get("updated_at")) or utcnow(),
            next_run_at=_from_iso(data.get("next_run_at")),
            last_run_at=_from_iso(data.get("last_run_at")),
            last_status=data.get("last_status"),
            last_error=data.get("last_error"),
            run_count=int(data.get("run_count", 0)),
            attempts=[Attempt.from_dict(a) for a in data.get("attempts", [])],
        )
        return job


def default_payload() -> dict[str, Any]:
    return {"source": "webhooks-job-scheduler"}


def encode_payload(payload: Any) -> bytes:
    if payload is None:
        return b""
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
