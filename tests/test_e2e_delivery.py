"""End-to-end delivery test: a real HTTP server, a real signed request.

These tests use no mocks: a ``ThreadingHTTPServer`` on loopback plays the
receiver, the package's own ``RequestsTransport`` sends the POST, and the
receiver verifies the HMAC signature with the package's ``verify_signature``.
"""

from __future__ import annotations

import json
import sys
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webhooks_scheduler import (
    IntervalSchedule,
    JobStore,
    SchedulerConfig,
    SchedulerEngine,
    verify_signature,
)
from webhooks_scheduler.models import utcnow
from webhooks_scheduler.sender import Sender

SECRET = "test-secret-abc123"


class _Receiver(BaseHTTPRequestHandler):
    received: ClassVar[list[dict[str, object]]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).received.append(
            {
                "path": self.path,
                "body": body,
                "signature": self.headers.get("X-Webhook-Signature-256", ""),
                "idempotency": self.headers.get("Idempotency-Key", ""),
                "user_agent": self.headers.get("User-Agent", ""),
            }
        )
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"accepted": true}')

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def receiver():
    _Receiver.received = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/hooks/orders", _Receiver
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _engine(tmp_path: Path) -> SchedulerEngine:
    config = SchedulerConfig.defaults(db_path=str(tmp_path / "jobs.json"), secret=SECRET)
    return SchedulerEngine(
        JobStore(config.db_path),
        config=config,
        sender=Sender(secret=SECRET, sleep=lambda _seconds: None),
    )


def test_signed_delivery_reaches_a_real_server(tmp_path, receiver):
    url, recv = receiver
    engine = _engine(tmp_path)
    job = engine.schedule(url, "5m", name="orders", payload={"event": "order.created", "id": 42})

    result = engine.run_job_now(job.id)

    assert result is not None
    assert result["success"] is True
    assert len(recv.received) == 1
    call = recv.received[0]
    assert json.loads(call["body"]) == {"event": "order.created", "id": 42}
    assert verify_signature(call["body"], SECRET, str(call["signature"])) is True
    assert verify_signature(call["body"], "wrong-secret", str(call["signature"])) is False
    assert call["idempotency"]
    assert str(call["user_agent"]).startswith("webhooks-job-scheduler/")

    stored = engine.get_job(job.id)
    assert stored is not None and stored.run_count == 1 and stored.last_status == "success"


def test_due_job_fires_once_and_advances(tmp_path, receiver):
    url, recv = receiver
    engine = _engine(tmp_path)
    job = engine.schedule(url, "5m")

    assert engine.run_due_jobs() == []

    job.next_run_at = utcnow() - timedelta(seconds=1)
    engine.store.update_job(job)
    summaries = engine.run_due_jobs()

    assert len(summaries) == 1
    assert summaries[0]["success"] is True
    assert len(recv.received) == 1

    stored = engine.get_job(job.id)
    assert stored is not None
    assert stored.next_run_at is not None and stored.next_run_at > utcnow()
    assert engine.run_due_jobs() == []


def test_state_survives_a_restart(tmp_path, receiver):
    url, _recv = receiver
    engine = _engine(tmp_path)
    job = engine.schedule(url, "1h", name="nightly")
    engine.run_job_now(job.id)

    reopened = JobStore(str(tmp_path / "jobs.json"))
    restored = reopened.get_job(job.id)
    assert restored is not None
    assert restored.name == "nightly"
    assert isinstance(restored.schedule, IntervalSchedule)
    assert restored.run_count == 1
    assert restored.attempts and restored.attempts[0].idempotency_key
