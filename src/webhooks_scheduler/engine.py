"""Scheduler engine: polls the store, fires due jobs, records outcomes."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from .backoff import BackoffPolicy
from .config import SchedulerConfig
from .models import Attempt, Job, Schedule, parse_schedule, utcnow
from .sender import Sender
from .store import JobStore

logger = logging.getLogger(__name__)


class SchedulerEngine:
    """Runs due webhook jobs from a ``JobStore``.

    ``run_once()`` executes every currently-due enabled job (once each).
    ``start()``/``stop()`` run the polling loop in a background thread.
    """

    def __init__(
        self,
        store: JobStore,
        *,
        sender: Sender | None = None,
        config: SchedulerConfig | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.store = store
        self.config = config or SchedulerConfig.defaults()
        self._sender = sender or Sender(
            secret=self.config.secret,
            backoff=BackoffPolicy(
                base_seconds=self.config.default_backoff_base,
                factor=self.config.default_backoff_factor,
                max_seconds=self.config.default_backoff_max,
                jitter=self.config.default_backoff_jitter,
            ),
            sleep=sleep,
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor = ThreadPoolExecutor(max_workers=self.config.max_workers)

    # -- job management ----------------------------------------------------

    def schedule(
        self,
        url: str,
        schedule_spec: str | Schedule,
        *,
        name: str = "",
        method: str = "POST",
        payload: Any = None,
        headers: dict[str, str] | None = None,
        retries: int | None = None,
        timeout: float | None = None,
        job_id: str | None = None,
    ) -> Job:
        schedule = (
            schedule_spec if isinstance(schedule_spec, Schedule) else parse_schedule(schedule_spec)
        )
        job = Job(
            url=url,
            schedule=schedule,
            name=name,
            method=method,
            payload=payload,
            headers=dict(headers or {}),
            retries=self.config.default_max_attempts - 1 if retries is None else retries,
            timeout=self.config.default_timeout if timeout is None else timeout,
            id=job_id or Job(url=url, schedule=schedule).id,
        )
        self.store.add_job(job)
        return job

    def add_job(self, job: Job) -> Job:
        return self.store.add_job(job)

    def get_job(self, job_id: str) -> Job | None:
        return self.store.get_job(job_id)

    def list_jobs(self) -> list[Job]:
        return self.store.list_jobs()

    def remove_job(self, job_id: str) -> bool:
        return self.store.delete_job(job_id)

    def enable_job(self, job_id: str) -> Job | None:
        job = self.store.get_job(job_id)
        if job is None:
            return None
        job.enabled = True
        job.touch()
        return self.store.update_job(job)

    def disable_job(self, job_id: str) -> Job | None:
        job = self.store.get_job(job_id)
        if job is None:
            return None
        job.enabled = False
        job.touch()
        return self.store.update_job(job)

    # -- execution ---------------------------------------------------------

    def run_due_jobs(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Execute every due enabled job once; return per-job summaries."""
        stamp = now or utcnow()
        due = [j for j in self.store.list_jobs() if j.enabled and j.is_due(stamp)]
        summaries: list[dict[str, Any]] = []

        def _run_one(job: Job) -> dict[str, Any]:
            return self._execute_one(job)

        if self.config.max_workers > 1 and len(due) > 1:
            futures = [self._executor.submit(_run_one, job) for job in due]
            for fut in futures:
                summaries.append(fut.result())
        else:
            for job in due:
                summaries.append(_run_one(job))
        return summaries

    def _execute_one(self, job: Job) -> dict[str, Any]:
        logger.info("firing job %s -> %s", job.id, job.url)
        result = self._sender.deliver(job)
        now = utcnow()
        # Record the final attempt's outcome on the job, then advance the
        # schedule. Intermediate retries remain in the delivery result.
        final_attempt = result.attempts[-1] if result.attempts else Attempt(number=1)
        if final_attempt.finished_at is None:
            final_attempt.finish(
                success=result.success,
                status_code=result.status_code,
                error=result.error,
            )
        job.record_result(final_attempt, now)
        # keep full attempt history (including retries) alongside the summary
        job.attempts.extend(a for a in result.attempts if a is not final_attempt)
        self.store.update_job(job)
        summary = {
            "job_id": job.id,
            "name": job.name,
            "url": job.url,
            "success": result.success,
            "status_code": result.status_code,
            "attempts": len(result.attempts),
            "error": result.error,
            "next_run_at": job.next_run_at.isoformat() if job.next_run_at else None,
        }
        logger.info(
            "job %s %s (status=%s attempts=%d next=%s)",
            job.id,
            "succeeded" if result.success else "failed",
            result.status_code,
            len(result.attempts),
            summary["next_run_at"],
        )
        return summary

    def run_job_now(self, job_id: str) -> dict[str, Any] | None:
        """Fire one job immediately regardless of its schedule."""
        job = self.store.get_job(job_id)
        if job is None:
            return None
        return self._execute_one(job)

    # -- background loop ---------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="webhook-scheduler", daemon=True)
        self._thread.start()
        logger.info("scheduler started (poll every %.1fs)", self.config.poll_interval)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        self._executor.shutdown(wait=True, cancel_futures=False)
        logger.info("scheduler stopped")

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_due_jobs()
            except Exception:  # keep the loop alive on unexpected errors
                logger.exception("scheduler loop error")
            self._stop_event.wait(self.config.poll_interval)

    def stats(self) -> dict[str, Any]:
        return self.store.stats()
