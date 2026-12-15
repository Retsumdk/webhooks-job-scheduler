"""JSON-backed job store with atomic writes."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from .errors import SchedulerError
from .models import Job

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1


class JobStore:
    """Thread-safe in-memory store persisted to a JSON file on every change."""

    def __init__(self, path: str | Path = "./webhooks_schedule.json") -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._load()

    # -- persistence -----------------------------------------------------

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SchedulerError(f"cannot read job store {self.path}: {exc}") from exc
        if not raw.strip():
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchedulerError(f"job store {self.path} is not valid JSON: {exc}") from exc
        jobs_data = data.get("jobs", []) if isinstance(data, dict) else data
        for item in jobs_data or []:
            try:
                job = Job.from_dict(item)
            except (KeyError, TypeError, ValueError, SchedulerError) as exc:
                logger.warning("skipping invalid stored job %r: %s", item.get("id"), exc)
                continue
            self._jobs[job.id] = job

    def save(self) -> None:
        with self._lock:
            payload = {
                "version": _SCHEMA_VERSION,
                "jobs": [job.to_dict() for job in self._jobs.values()],
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            try:
                tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError as exc:
                raise SchedulerError(f"cannot write job store {self.path}: {exc}") from exc

    # -- CRUD --------------------------------------------------------------

    def add_job(self, job: Job) -> Job:
        with self._lock:
            self._jobs[job.id] = job
            self.save()
        return job

    def get_job(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    def delete_job(self, job_id: str) -> bool:
        with self._lock:
            if job_id not in self._jobs:
                return False
            del self._jobs[job_id]
            self.save()
            return True

    def update_job(self, job: Job) -> Job:
        with self._lock:
            self._jobs[job.id] = job
            self.save()
        return job

    def stats(self) -> dict[str, Any]:
        with self._lock:
            jobs = list(self._jobs.values())
        total_attempts = sum(len(j.attempts) for j in jobs)
        successful = sum(1 for j in jobs for a in j.attempts if a.success)
        return {
            "jobs": len(jobs),
            "enabled": sum(1 for j in jobs if j.enabled),
            "total_runs": sum(j.run_count for j in jobs),
            "attempts": total_attempts,
            "successful_attempts": successful,
            "failed_attempts": total_attempts - successful,
        }
