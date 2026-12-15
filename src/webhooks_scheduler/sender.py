"""HTTP delivery of webhook jobs with retries and exponential backoff.

Retryable failures: connection errors/timeouts and 5xx responses (plus 429).
Other 4xx responses are treated as terminal. When a response carries a
`Retry-After` header (seconds or HTTP-date) the backoff policy delay is
overridden by it.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol

import requests

from .backoff import BackoffPolicy, exponential_policy
from .errors import DeliveryError
from .models import Attempt, Job, encode_payload, utcnow

logger = logging.getLogger(__name__)

_SIGNATURE_HEADER = "X-Webhook-Signature-256"
_IDEMPOTENCY_HEADER = "Idempotency-Key"
_RETRYABLE_STATUSES = {408, 425, 429, 500, 502, 503, 504}


@dataclass
class Response:
    status_code: int
    headers: dict[str, str] = field(default_factory=dict)
    text: str = ""

    @classmethod
    def from_requests(cls, resp: requests.Response) -> Response:
        return cls(status_code=resp.status_code, headers=dict(resp.headers), text=resp.text)


class Transport(Protocol):
    """Anything that can perform one HTTP request."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: bytes,
        timeout: float,
    ) -> Response: ...


class RequestsTransport:
    """Default transport backed by `requests`."""

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: bytes,
        timeout: float,
    ) -> Response:
        try:
            resp = self.session.request(method, url, headers=headers, data=data, timeout=timeout)
        except requests.RequestException as exc:
            raise DeliveryError(f"{type(exc).__name__}: {exc}") from exc
        return Response.from_requests(resp)


def sign_body(body: bytes, secret: str) -> str:
    """HMAC-SHA256 signature of a request body, `sha256=<hex>`."""
    mac = hmac.new(secret.encode("utf-8"), body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify_signature(body: bytes, secret: str, signature: str) -> bool:
    expected = sign_body(body, secret)
    return hmac.compare_digest(expected, signature or "")


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Parse a Retry-After header value into seconds."""
    if not value:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        base = now or utcnow()
        return max(0.0, (dt - base).total_seconds())
    return max(0.0, seconds)


@dataclass(frozen=True)
class DeliveryResult:
    success: bool
    attempts: tuple[Attempt, ...] = ()
    status_code: int | None = None
    error: str | None = None


class Sender:
    """Delivers a job's webhook, retrying with backoff.

    `secret` (from config or env) produces an HMAC signature header.
    `transport` is injectable for tests.
    """

    def __init__(
        self,
        transport: Transport | None = None,
        *,
        secret: str | None = None,
        backoff: BackoffPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_response_chars: int = 2000,
    ) -> None:
        self.transport: Transport = transport or RequestsTransport()
        self.secret = secret
        self.backoff = backoff or exponential_policy()
        self._sleep = sleep
        self.max_response_chars = max_response_chars

    # -- request construction --------------------------------------------

    def prepare_headers(self, job: Job, body: bytes) -> dict[str, str]:
        headers = dict(job.headers)
        if body and not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
        if job.payload is not None and not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
        if self.secret:
            headers[_SIGNATURE_HEADER] = sign_body(body, self.secret)
        headers.setdefault("User-Agent", "webhooks-job-scheduler/1.0")
        return headers

    # -- delivery ---------------------------------------------------------

    def deliver(self, job: Job) -> DeliveryResult:
        body = encode_payload(job.payload)
        headers = self.prepare_headers(job, body)
        attempts: list[Attempt] = []
        total = max(1, job.retries + 1)
        last_status: int | None = None
        last_error: str | None = None

        for number in range(1, total + 1):
            attempt = Attempt(number=number, idempotency_key=str(uuid.uuid4()))
            headers[_IDEMPOTENCY_HEADER] = attempt.idempotency_key
            try:
                resp = self.transport.request(
                    job.method, job.url, headers=dict(headers), data=body, timeout=job.timeout
                )
            except DeliveryError as exc:
                last_error = str(exc)
                attempt.finish(success=False, error=last_error)
                attempts.append(attempt)
                logger.warning("job %s attempt %d/%d failed: %s", job.id, number, total, last_error)
                if number < total:
                    self.backoff.sleep_for_attempt(number)
                continue

            last_status = resp.status_code
            body_text = (resp.text or "")[: self.max_response_chars]
            success = 200 <= resp.status_code < 300
            err = None if success else f"HTTP {resp.status_code}"
            attempt.finish(
                success=success, status_code=resp.status_code, response_body=body_text, error=err
            )
            attempts.append(attempt)

            if success:
                return DeliveryResult(
                    success=True, attempts=tuple(attempts), status_code=resp.status_code
                )
            last_error = err
            if resp.status_code not in _RETRYABLE_STATUSES:
                logger.warning(
                    "job %s attempt %d/%d terminal HTTP %d", job.id, number, total, resp.status_code
                )
                break
            logger.warning(
                "job %s attempt %d/%d retryable HTTP %d", job.id, number, total, resp.status_code
            )
            if number < total:
                retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                if retry_after is not None:
                    self._sleep(retry_after)
                else:
                    self.backoff.sleep_for_attempt(number)

        return DeliveryResult(
            success=False, attempts=tuple(attempts), status_code=last_status, error=last_error
        )

    # backwards-compatible alias
    def send(self, job: Job) -> DeliveryResult:
        return self.deliver(job)


# Backwards-compatible alias: the default requests-backed sender.
HttpSender = Sender
